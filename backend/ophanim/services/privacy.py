"""Privatzonen: Fenster und ähnliche Flächen werden weichgezeichnet, bevor ein Bild gespeichert oder gezeigt wird.

Wer im Raum vor dem Fenster steht, wird wieder scharf. Die Regel dafür kommt ohne Füße aus: Wer draußen ist, liegt im
Bild ganz innerhalb der Scheibe, denn darunter sind Wand und Heizkörper. Wer im Raum steht, reicht nach unten über das
Fensterbrett hinaus. Maßgeblich ist der untere Rand des Personenrahmens.

Für eine Kamera mit Privatzone heißen die Streams der Kamera in go2rtc cam<id>_main_raw und cam<id>_sub_raw. Ein Relay
liest sie, zeichnet weich und schreibt das Ergebnis als cam<id>_main und cam<id>_sub zurück. Aufnahme, Livebild,
Standbilder und Export lesen wie immer cam<id>_main und cam<id>_sub und sehen das Original nie. Läuft das Relay nicht,
gibt es für diese Kamera kein Bild: lieber eine Lücke als ein Blick durchs Fenster.

Nur die Erkennung liest das Original, im Arbeitsspeicher und ohne es abzulegen. Sie muss die Person sehen, um sie
freizugeben. Was sie als Ereignisbild weitergibt, ist ebenfalls weichgezeichnet."""

import asyncio
import contextlib
import logging
import subprocess
import threading
import time
from collections import deque

import cv2
import numpy as np

from ..config import settings
from ..i18n import _

log = logging.getLogger("ophanim.privacy")

# So lange bleibt eine Person nach dem letzten Treffer frei. Die Erkennung sieht 5 Bilder pro Sekunde, das überbrückt Aussetzer.
HOLD = 1.5
# So weit muss der Personenrahmen unter die Zone reichen (Anteil der Bildhöhe), damit die Person als im Raum gilt.
ROOM_MARGIN = 0.03
# Frei wird eine Ellipse um den Personenrahmen, nicht das ganze Rechteck: Neben Kopf und Schultern liegt sonst Fenster, und
# dort ginge draußen jemand scharf vorbei. Die Ellipse reicht seitlich und oben etwas über den Rahmen, damit die Person
# zwischen zwei Erkennungen (5 pro Sekunde) nicht halb im Unscharfen steht. Der Rand dafür ist bewusst klein.
PAD_X, PAD_TOP = 0.05, 0.05
ELLIPSE = 1.1
# Feinheit der Weichzeichnung: das Bild wird auf 1/48 der Breite verkleinert und wieder vergrößert. Ein Gesicht hinter der
# Scheibe wird so zu wenigen Farbflecken. Die Verkleinerung ist nicht umkehrbar.
BLOCKS = 48


def zones_of(cam) -> list[list[tuple[float, float]]]:
    return [[(float(x), float(y)) for x, y in z["points"]] for z in (cam.zones or [])
            if z.get("mode") == "privacy" and len(z.get("points") or []) >= 3]


def _inside(x: float, y: float, pts) -> bool:
    inside, j = False, len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def in_room(box, zones) -> bool:
    """Steht die Person im Raum? Der Fußpunkt und ein Punkt knapp darüber müssen außerhalb jeder Privatzone liegen."""
    fx, fy = (box[0] + box[2]) / 2, min(float(box[3]), 0.999)
    return not any(_inside(fx, fy, z) or _inside(fx, fy - ROOM_MARGIN, z) for z in zones)


def _pad(box) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = (float(v) for v in box)
    w, h = x2 - x1, y2 - y1
    return max(0.0, x1 - w * PAD_X), max(0.0, y1 - h * PAD_TOP), min(1.0, x2 + w * PAD_X), min(1.0, y2)


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class Shield:
    """Zonen und freigegebene Personen einer Kamera. Die Erkennung schreibt, Relays und Standbilder lesen."""

    def __init__(self, zones: list[list[tuple[float, float]]]):
        self.zones = zones
        self._open: list[tuple[tuple[float, float, float, float], float]] = []
        self._lock = threading.Lock()
        self._masks: dict[tuple, tuple[np.ndarray, tuple[int, int, int, int]]] = {}

    def people(self, boxes, t: float | None = None) -> None:
        """Personen im Raum (normierte Rahmen). Ein neuer Rahmen ersetzt einen alten, der sich mit ihm überschneidet,
        damit eine laufende Person keine scharfe Spur hinter sich herzieht."""
        t = time.time() if t is None else t
        with self._lock:
            keep = [(b, s) for b, s in self._open if t - s < HOLD]
            for raw in boxes:
                b = _pad(raw)
                keep = [(o, s) for o, s in keep if not _overlap(o, b)]
                keep.append((b, t))
            self._open = keep

    def openings(self, t: float | None = None) -> list[tuple[float, float, float, float]]:
        t = time.time() if t is None else t
        with self._lock:
            return [b for b, s in self._open if t - s < HOLD]

    def _zone_mask(self, w: int, h: int) -> tuple[np.ndarray, tuple[int, int, int, int]]:
        key = (w, h)
        if key not in self._masks:
            m = np.zeros((h, w), np.uint8)
            for z in self.zones:
                cv2.fillPoly(m, [np.array([[round(x * w), round(y * h)] for x, y in z], np.int32)], 255)
            # Etwas über den gezeichneten Rand hinaus, damit am Fensterrahmen kein scharfer Streifen bleibt.
            m = cv2.dilate(m, None, iterations=max(1, w // 400))
            if len(self._masks) > 8:
                self._masks.clear()
            ys, xs = np.nonzero(m)
            rect = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1) if len(xs) else (0, 0, 0, 0)
            self._masks[key] = (m, rect)
        return self._masks[key]

    def mask(self, w: int, h: int, openings) -> tuple[np.ndarray, tuple[int, int, int, int]]:
        """Maske in Bildgröße: 255 = weichzeichnen. Dazu das umschließende Rechteck, damit nur dort gerechnet wird."""
        base, rect = self._zone_mask(w, h)
        if not openings:
            return base, rect
        m = base.copy()
        for x1, y1, x2, y2 in openings:
            center = (round((x1 + x2) / 2 * w), round((y1 + y2) / 2 * h))
            axes = (max(1, round((x2 - x1) / 2 * w * ELLIPSE)), max(1, round((y2 - y1) / 2 * h * ELLIPSE)))
            cv2.ellipse(m, center, axes, 0, 0, 360, 0, -1)
        return m, rect

    def apply(self, img: np.ndarray, openings=None) -> np.ndarray:
        """Zeichnet ein Bild (Graustufen oder BGR) an Ort und Stelle weich und gibt es zurück."""
        h, w = img.shape[:2]
        m, rect = self.mask(w, h, self.openings() if openings is None else [_pad(b) for b in openings])
        _blur(img, m, rect)
        return img

    def apply_yuv(self, frame: np.ndarray, w: int, h: int, openings) -> None:
        """Ein Bild im Format yuv420p (flach, w*h*3/2 Bytes) an Ort und Stelle weichzeichnen."""
        y = frame[:w * h].reshape(h, w)
        u = frame[w * h:w * h * 5 // 4].reshape(h // 2, w // 2)
        v = frame[w * h * 5 // 4:].reshape(h // 2, w // 2)
        m, rect = self.mask(w, h, openings)
        _blur(y, m, rect)
        mc, rc = self.mask(w // 2, h // 2, openings)
        _blur(u, mc, rc)
        _blur(v, mc, rc)


def _blur(plane: np.ndarray, mask: np.ndarray, rect) -> None:
    x1, y1, x2, y2 = rect
    if x2 <= x1 or y2 <= y1:
        return
    roi = plane[y1:y2, x1:x2]
    # Gleich grob in Haupt- und Nebenstream und in den halb so großen Farbebenen: gemessen an der Breite der Ebene.
    f = max(4.0, plane.shape[1] / BLOCKS)
    small = cv2.resize(roi, (max(1, round((x2 - x1) / f)), max(1, round((y2 - y1) / f))), interpolation=cv2.INTER_AREA)
    soft = cv2.resize(small, (x2 - x1, y2 - y1), interpolation=cv2.INTER_LINEAR)
    sel = mask[y1:y2, x1:x2] > 0
    if roi.ndim == 3:
        sel = sel[..., None]
    np.copyto(roi, soft, where=sel)


shields: dict[int, Shield] = {}


def shield(cam_id: int) -> Shield | None:
    return shields.get(cam_id)


async def blur_jpeg(cam_id: int, data: bytes | None) -> bytes | None:
    """Ein Standbild von der Kamera oder aus der Erkennung weichzeichnen. Lässt es sich nicht lesen, gibt es keins."""
    s = shields.get(cam_id)
    if s is None or not data:
        return data
    from .media import decode_untrusted

    img = await decode_untrusted(data)
    if img is None:
        return None

    def work() -> bytes | None:
        ok, out = cv2.imencode(".jpg", s.apply(img), [cv2.IMWRITE_JPEG_QUALITY, 88])
        return out.tobytes() if ok else None

    return await asyncio.to_thread(work)


# ---------------------------------------------------------------- Relay


def encoder_args(w: int, h: int, fps: float, dst: str, audio: tuple[str, str] | None) -> list[str]:
    """ffmpeg-Aufruf, der weichgezeichnete Rohbilder kodiert und an go2rtc schickt. audio = (Adresse, Codec) oder None."""
    gop = max(10, round((fps or 15) * 2))
    rate = max(500_000, w * h * 2)  # etwa 7 Mbit/s bei 4 MP, 0,5 Mbit/s im Nebenstream
    args = [settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{w}x{h}", "-use_wallclock_as_timestamps", "1", "-i", "pipe:0"]
    if audio:
        args += ["-rtsp_transport", "tcp", "-timeout", "15000000", "-use_wallclock_as_timestamps", "1", "-i", audio[0]]
    args += ["-map", "0:v:0", "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-crf", "23",
             "-maxrate", str(rate), "-bufsize", str(rate * 2), "-g", str(gop), "-pix_fmt", "yuv420p", "-fps_mode", "passthrough"]
    if audio:
        args += ["-map", "1:a:0", "-c:a", "copy" if audio[1] == "aac" else "aac"]
    return args + ["-f", "rtsp", "-rtsp_transport", "tcp", dst]


class Relay(threading.Thread):
    """Liest einen Originalstream, zeichnet die Privatzonen weich und schreibt ihn unter dem gewohnten Namen zurück."""

    def __init__(self, cam_id: int, quality: str, src: str, dst: str, audio: bool):
        """src ist die go2rtc-Adresse des Originals ohne Parameter, audio, ob der Ton mit durchgereicht wird."""
        super().__init__(daemon=True, name=f"privacy-{cam_id}-{quality}")
        self.cam_id, self.quality, self.src, self.dst, self.audio = cam_id, quality, src, dst, audio
        self.state, self.error, self.fps = "starting", "", 0.0
        self.frame_ms: deque[float] = deque(maxlen=50)
        self._halt = threading.Event()
        self._procs: list[subprocess.Popen] = []

    def stop(self) -> None:
        self._halt.set()
        for p in self._procs:
            with contextlib.suppress(OSError):
                p.kill()

    def run(self) -> None:
        delay = 2
        while not self._halt.is_set():
            begun = time.time()
            try:
                self._loop()
                if not self._halt.is_set():
                    raise RuntimeError(_("The camera stream ended"))
            except Exception as e:
                if not self._halt.is_set():
                    self.state, self.error = "error", str(e)[:200]
                    log.warning("Privacy zone camera %s (%s): %s", self.cam_id, self.quality, e)
            delay = 2 if time.time() - begun > 60 else min(delay * 2, 30)
            self._halt.wait(delay)

    def _probe(self) -> dict | None:
        from .media import probe

        return asyncio.run(probe(self.src + ("?video&audio" if self.audio else "?video")))

    def _loop(self) -> None:
        info = self._probe()
        if not info:
            raise RuntimeError(_("No image from the camera"))
        # Kameras können jede Bildgröße behaupten, deshalb begrenzt. yuv420p braucht gerade Kantenlängen.
        w = min(7680, max(16, info["width"] // 2 * 2))
        h = min(4320, max(16, info["height"] // 2 * 2))
        if self.quality == "sub" and w > 1280:
            # Kameras ohne eigenen Nebenstream liefern hier das volle Bild. Für Kacheln reicht 1280 px, das spart Rechenzeit.
            w, h = 1280, max(16, round(h * 1280 / w / 2) * 2)
        audio = (self.src + "?audio", info["audio"]) if self.audio and info.get("audio") else None
        dec = subprocess.Popen(
            [settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-rtsp_transport", "tcp", "-timeout", "15000000",
             "-fflags", "nobuffer", "-i", self.src + "?video", "-an", "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=w * h * 3,
        )
        enc = subprocess.Popen(encoder_args(w, h, info.get("fps") or 15, self.dst, audio),
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, bufsize=w * h * 3)
        self._procs = [dec, enc]
        n = w * h * 3 // 2
        stamps: deque[float] = deque(maxlen=25)
        try:
            while not self._halt.is_set():
                buf = dec.stdout.read(n)
                if len(buf) < n:
                    return
                t0 = time.perf_counter()
                frame = np.frombuffer(buf, np.uint8).copy()
                s = shields.get(self.cam_id)
                if s is None:
                    return  # Zone gerade entfernt: nichts Ungefiltertes mehr durchreichen, der Manager baut neu auf
                s.apply_yuv(frame, w, h, s.openings())
                self.frame_ms.append((time.perf_counter() - t0) * 1000)
                try:
                    enc.stdin.write(frame.data)
                except (BrokenPipeError, ValueError):
                    err = enc.stderr.read().decode(errors="replace").strip().splitlines() if enc.stderr else []
                    raise RuntimeError(err[-1][-200:] if err else _("The encoder stopped")) from None
                now = time.time()
                stamps.append(now)
                if len(stamps) > 2:
                    self.fps = (len(stamps) - 1) / max(stamps[-1] - stamps[0], 1e-3)
                self.state, self.error = "running", ""
        finally:
            for p in (dec, enc):
                with contextlib.suppress(OSError):
                    p.kill()
            for p in (dec, enc):
                with contextlib.suppress(Exception):
                    p.wait(5)
            for f in (dec.stdout, enc.stdin, enc.stderr):
                with contextlib.suppress(Exception):
                    f.close()

    def status(self) -> dict:
        ms = self.frame_ms
        return {"stream": self.quality, "state": self.state, "error": self.error, "fps": round(self.fps, 1),
                "frame_ms": round(sum(ms) / len(ms), 1) if ms else None}

