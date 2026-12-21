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
import os
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable

import cv2
import numpy as np

from ..config import settings
from ..i18n import _

log = logging.getLogger("ophanim.privacy")

# So lange bleibt eine Person nach dem letzten Treffer frei. Die Erkennung sieht 5 Bilder pro Sekunde, das überbrückt Aussetzer.
HOLD = 1.5
# Fährt die Kamera, nur so lange: Der freigegebene Ausschnitt steht fest im Bild, und das Fenster könnte darunter wandern.
HOLD_MOVING = 0.5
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


_CURRENT = object()

# Vergleich zweier Bilder derselben Kamera: Zeigen sie dieselbe Ansicht? Haupt- und Nebenstream und Standbilder kommen
# unterschiedlich verzögert an. Nach einem Schwenk gilt die Lage aus dem einen Bild für das andere erst, wenn beide
# dasselbe zeigen. An echten Nachtbildern gemessen: gleiche Ansicht 0,93 bis 0,96 bei unter 0,3 % Versatz.
VIEW_SIZE = (320, 180)
VIEW_RESP = 0.4  # so eindeutig muss der Vergleich sein
VIEW_SAME = 0.008  # höchstens so viel Versatz, als Anteil der Bildgröße
LAG = 3.0  # weiter liegen die Streams nicht auseinander
_hann = cv2.createHanningWindow(VIEW_SIZE, cv2.CV_32F)


def _edges(img: np.ndarray) -> np.ndarray:
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    g = cv2.GaussianBlur(cv2.resize(g, (640, 360), interpolation=cv2.INTER_AREA), (5, 5), 0)
    g = cv2.resize(g, VIEW_SIZE, interpolation=cv2.INTER_AREA).astype(np.float32)
    return cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))


def view_shift(a: np.ndarray, b: np.ndarray) -> tuple[float, float] | None:
    """Um wie viel b gegenüber a verschoben ist (Anteil der Bildgröße), None, wenn sie nicht zusammenpassen."""
    (dx, dy), resp = cv2.phaseCorrelate(_edges(a), _edges(b), _hann)
    return (dx / VIEW_SIZE[0], dy / VIEW_SIZE[1]) if resp >= VIEW_RESP else None


def same_view(a: np.ndarray | None, b: np.ndarray | None) -> bool:
    if a is None or b is None:
        return False
    d = view_shift(a, b)
    return d is not None and max(abs(d[0]), abs(d[1])) <= VIEW_SAME


class Shield:
    """Zonen und freigegebene Personen einer Kamera. Die Erkennung schreibt Personen, die Relays schreiben, wo die Zonen
    gerade liegen, und Standbilder lesen beides.

    zones liegen im Bezugsbild. Bei einer festen Kamera ist das immer das aktuelle Bild. Bei einer schwenkbaren folgt ein
    Tracker (privacy_track.py) der Kamera, und current() sagt, wo die Zonen jetzt sind, oder None, wenn das unklar ist."""

    def __init__(self, zones: list[list[tuple[float, float]]], cam_id: int = 0, track: bool = False):
        self.zones, self.cam_id, self.track = zones, cam_id, track
        self.map = None
        if track:
            from .privacy_track import Map, zones_hash

            self.map = Map(cam_id, zones_hash(zones))
            if not self.map.load():
                self.map = Map(cam_id, zones_hash(zones))  # leer: das erste Bild wird zum Bezugsbild
        self._open: list[tuple[tuple[float, float, float, float], float]] = []
        self._lock = threading.Lock()
        self._masks: dict[tuple, tuple[np.ndarray, tuple[int, int, int, int]]] = {}
        self._view: tuple[list | None, float, float, str] = (None, 0.0, 0.0, "searching")
        self._H = None
        self._img: np.ndarray | None = None  # das Bild zu dieser Lage, klein und grau, nur im Arbeitsspeicher
        self._known = zones

    # ---------------- Personen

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

    def openings(self, t: float | None = None, hold: float = HOLD) -> list[tuple[float, float, float, float]]:
        t = time.time() if t is None else t
        with self._lock:
            return [b for b, s in self._open if t - s < hold]

    # ---------------- Lage der Zonen

    def publish(self, polys, speed: float, state: str, t: float | None = None, H=None, img: np.ndarray | None = None) -> None:
        """img: das Bild (klein, grau), für das diese Lage gilt. Es wird nicht kopiert und darf sich nicht mehr ändern."""
        with self._lock:
            self._img = img
            self._view = (polys, speed, time.time() if t is None else t, state)
            self._H = None if H is None else H.copy()
            if polys is not None:
                self._known = polys

    def main_view(self):
        """Lage aus dem Hauptstream für den Nebenstream: (H, Zustand, Tempo, Bild dazu), H None wenn unklar oder veraltet."""
        with self._lock:
            _polys, speed, t, state = self._view
            H, img = self._H, self._img
        return (H if time.time() - t < 3 else None), state, speed, img

    def place(self, img: np.ndarray) -> list | None:
        """Wo die Zonen in einem beliebigen Bild dieser Kamera liegen, etwa einem Standbild. Es ist womöglich ein paar
        Zehntelsekunden älter oder neuer als die bekannte Lage, und die Kamera kann dazwischen gefahren sein. Deshalb wird
        es mit dem Bild verglichen, zu dem die Lage gehört. None: passt nicht zusammen, dann wird alles weich."""
        if not self.track:
            return self.zones
        with self._lock:
            polys, _speed, t, _state = self._view
            ref = self._img
        if polys is None or ref is None or time.time() - t >= 3:
            return None
        d = view_shift(ref, img)
        return None if d is None else [[(x + d[0], y + d[1]) for x, y in z] for z in polys]

    def current(self) -> list | None:
        """Wo die Zonen jetzt liegen. None: unklar, dann wird das ganze Bild weichgezeichnet."""
        if not self.track:
            return self.zones
        with self._lock:
            polys, _speed, t, _state = self._view
        return polys if time.time() - t < 3 else None  # Relay steht: lieber alles weich

    def speed(self) -> float:
        with self._lock:
            return self._view[1]

    def known(self) -> list:
        """Zuletzt sichere Lage. Nur für die Frage, ob jemand im Raum steht, nie fürs Weichzeichnen."""
        with self._lock:
            return self._known

    def describe(self) -> dict:
        with self._lock:
            polys, _speed, t, state = self._view
        if not self.track:
            return {"tracking": False, "state": "static", "zones": self.zones}
        fresh = time.time() - t < 3
        return {"tracking": True, "state": state if fresh else "searching", "zones": polys if fresh else None}

    # ---------------- Weichzeichnen

    def mask(self, w: int, h: int, openings, polys, pad: float = 0.0) -> tuple[np.ndarray, tuple[int, int, int, int]]:
        """Maske in Bildgröße: 255 = weichzeichnen, dazu das umschließende Rechteck. polys None: das ganze Bild."""
        # Der Rand wächst mit dem Tempo der Kamera, aber höchstens um 4 % der Bildbreite. Sonst könnte ein einzelner falscher
        # Schritt die Zone über das ganze Bild ziehen.
        grow = max(1, w // 400) + min(round(pad), w // 25)
        key = (w, h, grow, None if polys is None else tuple(round(v * 2000) for z in polys for p in z for v in p), tuple(openings))
        hit = self._masks.get(key)
        if hit is not None:
            return hit
        if polys is None:
            m, rect = np.full((h, w), 255, np.uint8), (0, 0, w, h)
        else:
            m = np.zeros((h, w), np.uint8)
            pts = [np.round(np.array(z, np.float64) * (w, h)).astype(np.int32) for z in polys]
            for p in pts:
                cv2.fillPoly(m, [p], 255)
                # Etwas über den gezeichneten Rand hinaus, damit am Fensterrahmen kein scharfer Streifen bleibt.
                cv2.polylines(m, [p], True, 255, 2 * grow + 1)
            allp = np.concatenate(pts)
            x1, y1 = np.clip(allp.min(0) - grow - 1, 0, (w, h))
            x2, y2 = np.clip(allp.max(0) + grow + 2, 0, (w, h))
            rect = (int(x1), int(y1), int(x2), int(y2))
        if openings:
            m = m.copy()
            for x1, y1, x2, y2 in openings:
                center = (round((x1 + x2) / 2 * w), round((y1 + y2) / 2 * h))
                axes = (max(1, round((x2 - x1) / 2 * w * ELLIPSE)), max(1, round((y2 - y1) / 2 * h * ELLIPSE)))
                cv2.ellipse(m, center, axes, 0, 0, 360, 0, -1)
        if len(self._masks) > 8:
            self._masks.clear()
        self._masks[key] = (m, rect)
        return m, rect

    def apply(self, img: np.ndarray, openings=None, polys=_CURRENT) -> np.ndarray:
        """Zeichnet ein Bild (Graustufen oder BGR) an Ort und Stelle weich und gibt es zurück."""
        h, w = img.shape[:2]
        polys = self.place(img) if polys is _CURRENT else polys
        opened = self.openings() if openings is None else [_pad(b) for b in openings]
        m, rect = self.mask(w, h, opened, polys, 0 if polys is None or not self.track else w / 160)
        _blur(img, m, rect)
        return img

    def apply_yuv(self, frame: np.ndarray, w: int, h: int, openings, polys=_CURRENT, speed: float = 0.0) -> None:
        """Ein Bild im Format yuv420p (flach, w*h*3/2 Bytes) an Ort und Stelle weichzeichnen.
        speed: wie schnell die Kamera gerade fährt (Pixel pro Bild bei 640 Breite). Der Rand wächst damit mit."""
        polys = self.current() if polys is _CURRENT else polys
        y = frame[:w * h].reshape(h, w)
        u = frame[w * h:w * h * 5 // 4].reshape(h // 2, w // 2)
        v = frame[w * h * 5 // 4:].reshape(h // 2, w // 2)
        pad = speed * 0.5 * w / 640
        m, rect = self.mask(w, h, openings, polys, pad)
        _blur(y, m, rect)
        mc, rc = self.mask(w // 2, h // 2, openings, polys, pad / 2)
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


# Höchstens so viele Bilder pro Sekunde gehen durch das Weichzeichnen. Für Überwachung
# reicht das, und eine Kamera mit 4K und 25 Bildern pro Sekunde wäre sonst für viele Server zu viel.
MAX_FPS = 15
# Ab dieser Bildgröße die schnellste Stufe von x264: etwa doppelt so schnell, dafür etwas größere Dateien (die Obergrenze
# der Datenrate bleibt). Ab 1080p: Auf älteren Xeons war schon 1440p mit "veryfast" der Engpass.
FAST_PIXELS = 1280 * 720
# Kommt der Server mit dem Weichzeichnen nicht hinterher, gehen stufenweise weniger Bilder pro Sekunde durch. Nur die
# Bildrate sinkt, nicht die Auflösung: Dafür startet nur das Dekodieren neu, der Kodierer und damit Livebild und
# Aufnahme laufen ohne Unterbrechung weiter.
LEVELS = [MAX_FPS, 10, 7, 5]
MAX_SIDE = 2560  # längste Seite des weichgezeichneten Hauptstreams
levels: dict[tuple[int, str], int] = {}  # (Kamera, Stream) -> Stufe, gilt bis zum Neustart oder neuen Zonen


# Ein Schlüsselbild alle 4 Sekunden. An jedem springt die Bildqualität sichtbar, besonders im verrauschten Nachtbild.
# Ein neuer Zuschauer wartet dafür höchstens 4 Sekunden auf das erste Bild.
KEY_EVERY = 4
# Rauschminderung vor dem Weichzeichnen und Kodieren. Rauschen kostet die meisten Bits; ohne es reicht die Datenrate für ein
# gleichmäßiges Bild, und das Pumpen am Schlüsselbild wird schwächer. Nur leicht: Stärker verschmiert es im Nachtbild feine
# Kanten und zieht Schlieren hinter Bewegungen. Im Nebenstream noch schwächer, das Verkleinern mittelt dort schon viel Rauschen
# weg. Etwa 10 ms je Bild bei 1440p.
DENOISE = {"main": "hqdn3d=3:2:7:5", "sub": "hqdn3d=1.5:1:4:3"}


def smooth_pts(gap: float) -> str:
    """Filter, der die Zeitstempel des Kodierers glättet. Er stempelt jedes Bild mit der Ankunftszeit; kommt ein Bild ein paar
    Millisekunden früher oder später, weil der Server gerade etwas anderes tut, ruckelt das Bild sichtbar. Der Filter schätzt
    den Bildabstand (Register 1) und setzt jedes Bild auf die Vorhersage, nur zu 15 % zur echten Ankunft hin verschoben. So
    bleiben die Abstände gleichmäßig und das Bild läuft trotzdem nicht der Uhr davon. Bei einer Lücke von über einer Sekunde
    gilt wieder die echte Zeit. Springt die Uhr des Servers zurück, läuft das Bild im eigenen Takt weiter: Rückwärts laufende
    Zeitstempel brächen den Strom ab. Der geschätzte Abstand hat Grenzen, damit ihn ein Schub schnell nacheinander
    ankommender Bilder nicht auf null drückt; nach oben reicht er für Kameras, die nachts nur 1 bis 2 Bilder je Sekunde liefern."""
    off = "(T-ld(0)-ld(1))"  # Abweichung der Ankunft von der Vorhersage
    smooth = (f"st(2,ld(0)+ld(1))*0+st(1,clip(ld(1)+0.05*{off},{0.8 / MAX_FPS:.4f},1))*0"
              "+st(0,max(ld(2)+0.15*(T-ld(2)),ld(0)+0.5*ld(1)))")
    return (f"setpts='if(eq(N,0),st(1,{gap:.5f})*0+st(0,T),if(gt({off},1),st(0,T),if(lt({off},-1),st(0,ld(0)+ld(1)),{smooth})))/TB'")


def encoder_args(w: int, h: int, fps: float, dst: str, audio: tuple[str, str] | None) -> list[str]:
    """ffmpeg-Aufruf, der weichgezeichnete Rohbilder kodiert und an go2rtc schickt. audio = (Adresse, Codec) oder None.
    Schlüsselbilder kommen nach der Uhr, nicht nach Bildanzahl: Schafft der Server nur wenige Bilder pro Sekunde, müsste der
    Browser sonst lange auf das erste Bild warten."""
    # Obergrenze der Datenrate: etwa 4 Mbit/s bei 1080p, 7 bei 1440p, höchstens 10 bei 4K, mindestens 1,5 im Nebenstream.
    # Das Bild ist schon einmal von der Kamera komprimiert; ein zweites Mal mit knapper Rate verliert sichtbar Feinheiten,
    # besonders im verrauschten Nachtbild. Meist bleibt die Rate weit darunter, die Grenze greift vor allem bei Bewegung.
    rate = min(10_000_000, max(1_500_000, round(w * h * 2)))
    small = w * h <= FAST_PIXELS
    args = [settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "0",
            # Zeitbasis 1 ms: Ohne Angabe nimmt ffmpeg für Rohvideo 25 Bilder pro Sekunde an und rundet jeden Zeitstempel auf
            # 40 ms. 15 Bilder pro Sekunde passen nicht in dieses Raster, die Abstände sprängen zwischen 40 und 80 ms, und
            # das Bild ruckelte.
            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{w}x{h}", "-framerate", "1000", "-use_wallclock_as_timestamps", "1",
            "-i", "pipe:0"]
    if audio:
        args += ["-rtsp_transport", "tcp", "-timeout", "15000000", "-use_wallclock_as_timestamps", "1", "-i", audio[0]]
    preset = "veryfast" if small else "ultrafast"
    # Kein "-tune zerolatency": Das teilt jedes Bild in Streifen statt mehrere Bilder parallel zu kodieren und nutzt viele
    # Kerne schlecht. Ohne B-Bilder und ohne Vorausschau bleibt die Verzögerung trotzdem klein (ein paar Bilder). Den
    # Entblockungsfilter schaltet "ultrafast" ab, er kostet wenig und glättet den Sprung an jedem Schlüsselbild.
    params = "bframes=0:rc-lookahead=0:sync-lookahead=0" + (":deblock=0,0" if preset == "ultrafast" else "")
    # Qualitätsstufe: im Nebenstream kostet bessere Qualität kaum Rechenzeit und wenig Platz.
    args += ["-map", "0:v:0", "-vf", smooth_pts(1 / max(1, min(fps or MAX_FPS, MAX_FPS))), "-c:v", "libx264", "-preset", preset,
             "-x264-params", params, "-crf", "20" if small else "22",
             # Zeitbasis des Kodierers wie bei RTSP: Ohne Angabe rät ffmpeg eine Bildrate aus den ersten Bildern und rundet alle
             # Zeitstempel auf dieses Raster, etwa 33 ms. Dann sprängen die Abstände wieder.
             "-enc_time_base", "1/90000",
             "-maxrate", str(rate), "-bufsize", str(rate * 2), "-g", str(max(10, round(min(fps or MAX_FPS, MAX_FPS) * KEY_EVERY))),
             "-force_key_frames", f"expr:gte(t,n_forced*{KEY_EVERY})", "-pix_fmt", "yuv420p", "-fps_mode", "passthrough"]
    if audio:
        # Nicht auf Tonpakete warten: Kommt der Ton stockend, ginge sonst auch das Bild nur stoßweise hinaus.
        args += ["-map", "1:a:0", "-c:a", "copy" if audio[1] == "aac" else "aac", "-max_interleave_delta", "0"]
    return args + ["-f", "rtsp", "-rtsp_transport", "tcp", dst]


def _gap(a: np.ndarray, b: np.ndarray) -> float:
    """Wie weit zwei Lagen auseinanderliegen: größte Abweichung der Bildecken, als Anteil der Bildgröße."""
    from .privacy_track import transform

    sq = [[(0, 0), (1, 0), (1, 1), (0, 1)]]
    return float(np.abs(np.array(transform(sq, a)) - np.array(transform(sq, b))).max())


class Combine:
    """Lage im Nebenstream aus der eigenen Verfolgung und der des Hauptstreams."""

    def __init__(self, zones):
        self.zones = zones
        self.apart = 0.0  # seit wann beide bei stehender Kamera uneins sind
        self.lost = 0.0  # seit wann die eigene Spur fehlt oder nur grob ist
        self.steady: tuple | None = None  # (Lage des Hauptstreams, seit wann sie unverändert ist)

    def step(self, tracker, polys, main_H, main_state: str, main_speed: float, main_img, t: float | None = None):
        """polys kommt aus tracker.step. Gibt (Zonen oder None für alles weich, Tempo) zurück."""
        from .privacy_track import transform

        t = time.time() if t is None else t
        unsure = polys is None or tracker.rough
        self.lost = (self.lost or t) if unsure else 0.0
        if main_H is None:
            self.apart, self.steady = 0.0, None
            return (None if unsure else polys), tracker.blur_speed
        if main_state != "ok" or self.steady is None or _gap(self.steady[0], main_H) > 0.01:
            self.steady = (main_H, t)
        if unsure:
            self.apart = 0.0
            # Im Ausnahmefall (Bilder nicht vergleichbar, etwa verschiedene Bildausschnitte) entscheidet die Zeit: Steht der
            # Hauptstream, seit die Spur hier verloren ging, länger still, als die Streams auseinanderliegen können, stimmt
            # seine Lage auch hier.
            if not (same_view(main_img, tracker.gray) or t - max(self.steady[1], self.lost) > LAG):
                return None, tracker.blur_speed
            tracker.adopt(main_H)
            return transform(self.zones, main_H), max(main_speed, 20.0)
        # Übernehmen, wenn beide stehen und fast übereinstimmen (schleichende Fehler). Weichen sie stark ab, hat meist einer
        # von beiden die Fahrt noch nicht gesehen: dann beide Flächen weich, bis das Bild oder die Zeit entscheidet.
        gap = _gap(tracker.H, main_H)
        still = main_state == "ok" and not tracker.moving
        self.apart = (self.apart or t) if still and gap >= 0.01 else 0.0
        if still and (gap < 0.01 or (t - self.apart > 1 and same_view(main_img, tracker.gray)) or t - self.apart > LAG):
            tracker.adopt(main_H)
            polys = transform(self.zones, main_H)
        # Eigene Schätzung und die des Hauptstreams zusammen weichzeichnen: Die eine kommt ohne Verzögerung, die andere ist
        # sicher. Steht die Kamera, ist es dieselbe Fläche.
        main, speed = transform(self.zones, main_H), tracker.blur_speed
        if max(abs(a - b) for z1, z2 in zip(polys, main) for p1, p2 in zip(z1, z2) for a, b in zip(p1, p2)) > 0.004:
            polys, speed = polys + main, max(speed, main_speed)
        return polys, speed


class _Speed(threading.Thread):
    """Liest die Fortschrittsmeldungen von ffmpeg (-progress) und merkt sich das aktuelle Tempo gegenüber Echtzeit."""

    def __init__(self, stream):
        super().__init__(daemon=True, name="privacy-speed")
        self.stream, self.value = stream, None
        self.errors, self.last_error = 0, ""
        self.start()

    def run(self) -> None:
        # ffmpegs eigenes "speed=" ist ein Durchschnitt seit dem Start, samt Verbindungsaufbau. Gebraucht wird das Tempo
        # jetzt: wie viel Videozeit seit der letzten Meldung verarbeitet wurde, geteilt durch die vergangene Uhrzeit.
        last: tuple[float, int] | None = None
        with contextlib.suppress(OSError, ValueError):
            for raw in self.stream:
                line = raw.decode(errors="replace").strip()
                # Meldung des Decoders: beschädigte oder fehlende Daten im Strom der Kamera. Doppelte Zeitstempel am Ausgang
                # sind harmlos (die Bildauswahl behält sie bei) und zählen nicht.
                if line.startswith("[") and "non monotonically increasing dts" not in line:
                    self.errors += 1
                    self.last_error = line[:160]
                    continue
                if not line.startswith("out_time_us="):
                    continue
                with contextlib.suppress(ValueError):
                    us, now = int(line[12:]), time.monotonic()
                    if last and now - last[0] > 1:
                        self.value = (us - last[1]) / 1e6 / (now - last[0])
                    last = (now, us)


class _Frames(threading.Thread):
    """Liest Rohbilder aus einer Pipe in eine kurze Warteschlange (Jitter-Puffer). Der Decoder liefert schubweise, mehrere
    Bilder kurz nacheinander und dann eine Pause. Aus der Warteschlange gibt das Relay sie im gleichmäßigen Takt weiter.
    Läuft sie über, weil das Weichzeichnen nicht mitkommt, fällt das älteste Bild weg."""

    QUEUE = 4

    def __init__(self, stream, n: int, interval: float):
        super().__init__(daemon=True, name="privacy-read")
        self.stream, self.n = stream, n
        self.count = self.dropped = 0
        self.interval = interval  # mittlerer Abstand zwischen zwei Bildern, gleitend gemessen
        self._queue: deque[bytearray] = deque()
        self._held: bytearray | None = None
        self._done = False
        self._last = 0.0
        self._cond = threading.Condition()
        self.start()

    def run(self) -> None:
        # Puffer im Wechsel, direkt hinein gelesen: keine Kopie je Bild. Einer wird gelesen, bis zu QUEUE warten, einer ist
        # gerade beim Weichzeichnen.
        bufs = [bytearray(self.n) for _ in range(self.QUEUE + 2)]
        try:
            while True:
                with self._cond:
                    b = next(x for x in bufs if x is not self._held and all(x is not q for q in self._queue))
                view, got = memoryview(b), 0
                while got < self.n:
                    k = self.stream.readinto(view[got:])
                    if not k:
                        return
                    got += k
                now = time.monotonic()
                with self._cond:
                    self.count += 1
                    if self._last:
                        self.interval += 0.05 * (min(now - self._last, 1.0) - self.interval)
                    self._last = now
                    if len(self._queue) >= self.QUEUE:
                        self._queue.popleft()
                        self.dropped += 1
                    self._queue.append(b)
                    self._cond.notify()
        except (OSError, ValueError):
            return
        finally:
            with self._cond:
                self._done = True
                self._cond.notify()

    def counts(self) -> tuple[int, int]:
        """Gelesene und ausgelassene Bilder seit dem letzten Aufruf."""
        with self._cond:
            c, d = self.count, self.dropped
            self.count = self.dropped = 0
            return c, d

    @property
    def backlog(self) -> int:
        with self._cond:
            return len(self._queue)

    def get(self, timeout: float) -> bytearray | None:
        """Das älteste wartende Bild. Es gehört dem Aufrufer bis zum nächsten get()."""
        with self._cond:
            self._cond.wait_for(lambda: self._queue or self._done, timeout)
            b = self._queue.popleft() if self._queue else None
            self._held = b
            return b


class Relay(threading.Thread):
    """Liest einen Originalstream, zeichnet die Privatzonen weich und schreibt ihn unter dem gewohnten Namen zurück."""

    def __init__(self, cam_id: int, quality: str, src: str, dst: str, audio: bool, full_res: bool = False):
        """src ist die go2rtc-Adresse des Originals ohne Parameter, audio, ob der Ton mit durchgereicht wird."""
        super().__init__(daemon=True, name=f"privacy-{cam_id}-{quality}")
        self.cam_id, self.quality, self.src, self.dst, self.audio = cam_id, quality, src, dst, audio
        self.stream_name = quality
        self.full_res = full_res  # Hauptstream in voller Auflösung statt höchstens MAX_SIDE
        self.on_slow: Callable[[int], None] | None = None  # Dekodieren kommt nicht mit: der Manager senkt die Bildrate der Kamera
        self.state, self.error, self.fps = "starting", "", 0.0
        self.view = "static"  # bei schwenkbaren Kameras: searching, ok oder moving
        self.dropped = self.decoded = 0  # Bilder, die das Weichzeichnen nicht geschafft hat, und alle dekodierten
        self.expected = self.decode_fps = 0.0  # Bilder pro Sekunde, die das Dekodieren liefern sollte und liefert
        self.speed: float | None = None  # Tempo des Dekodierens gegenüber Echtzeit (1,0 = kommt mit)
        self.trouble_since = 0.0  # seit wann es hakt (0 = gerade nicht)
        self.full = self.large = 0  # Bilder ganz weich (Lage unklar) und mit sehr großer Zone, seit der letzten Logzeile
        self.level, self.source, self.out = 0, (0, 0, 0), (0, 0, 0)  # Stufe, Kamerabild und weichgezeichnetes Bild (B, H, fps)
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
        self.source = (w, h, info.get("fps") or 0)
        level = min(levels.get((self.cam_id, self.quality), 0), len(LEVELS) - 1)
        fps_cap = LEVELS[level] if self.quality == "main" else MAX_FPS
        # Nebenstream: Kameras ohne eigenen liefern hier das volle Bild, für Kacheln reichen 1280 px. Hauptstream: höchstens
        # 2560 px. 4K weichzuzeichnen und neu zu kodieren kostet mehr als doppelt so viel und überfordert viele Server. Wer
        # die volle Auflösung will, schaltet sie je Kamera ein (privacy_full_res).
        side = 1280 if self.quality == "sub" else None if self.full_res else MAX_SIDE
        if side and max(w, h) > side:
            k = side / max(w, h)
            w, h = max(16, round(w * k / 2) * 2), max(16, round(h * k / 2) * 2)
        self.level, self.out = level, (w, h, fps_cap)
        audio = (self.src + "?audio", info["audio"]) if self.audio and info.get("audio") else None
        # Höchstens MAX_FPS Bilder, schon beim Dekodieren ausgewählt. Kaputte Pakete werden verworfen statt als graue
        # Blöcke weitergereicht.
        # Und erst ab dem ersten Schlüsselbild: Davor liefert der Decoder graue Blöcke, denn go2rtc beginnt den Strom an
        # beliebiger Stelle. Solche Bilder würden weitergereicht und verwirrten die Verfolgung.
        def decoder(cap: int):
            # Fester Takt statt Mindestabstand: Mit Zeitzittern im Netz fiel sonst fast jedes zweite Bild heraus. Bild
            # nehmen, sobald der nächste Takt erreicht ist (Register 0), und erst ab dem ersten Schlüsselbild (Register 1).
            step = 0.95 / cap
            pick = (f"select='gt(st(1,ld(1)+key),0)*if(gte(t,ld(0)),st(0,max(ld(0)+{step:.5f},t-{step / 2:.5f}))*0+1,0)'")
            return subprocess.Popen(
                [settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-rtsp_transport", "tcp", "-timeout", "15000000",
                 "-fflags", "nobuffer+discardcorrupt", "-i", self.src + "?video", "-an", "-vf", f"{pick},scale={w}:{h}:flags=area,{DENOISE[self.quality]}",
                 "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-progress", "pipe:2", "-stats_period", "5",
                 "pipe:1"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=w * h * 3,
            )

        dec = decoder(fps_cap)
        pace = _Speed(dec.stderr)
        # Kodieren mit niedriger Priorität: Ist der Server knapp, soll das Dekodieren Vorrang haben. Sonst verwirft go2rtc
        # Pakete, und es entstehen kaputte Bilder. Ein langsames Kodieren lässt dagegen nur ganze Bilder aus.
        # Ungepuffert (bufsize=0): Mit einem Puffer von mehr als einem Bild lag jedes zweite Bild im Puffer und ging erst mit
        # dem nächsten hinaus. Der Kodierer stempelt nach Ankunft, die Abstände sprangen, und das Bild ruckelte.
        enc = subprocess.Popen(encoder_args(w, h, fps_cap, self.dst, audio), preexec_fn=lambda: os.nice(10),
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, bufsize=0)
        self._procs = [dec, enc]
        n = w * h * 3 // 2
        # Das Dekodieren liest immer mit voller Geschwindigkeit, auch wenn das Weichzeichnen hinterherhinkt. Sonst verwirft
        # go2rtc Pakete, und im Bild stehen graue Blöcke. Ist das Weichzeichnen zu langsam, fällt ein ganzes Bild weg.
        latest = _Frames(dec.stdout, n, 1 / fps_cap)
        next_at = 0.0  # wann das nächste Bild an den Kodierer geht
        # So viele Bilder pro Sekunde muss das Dekodieren liefern, wenn es mitkommt (die Auswahl oben lässt jedes k-te durch).
        cam_fps = info.get("fps") or 0

        def expected(cap: int) -> float:
            return min(cam_fps, cap) if cam_fps else 0.0

        self.expected = expected(fps_cap)
        self.dropped = self.decoded = 0
        self.decode_fps = 0.0
        rate_t = began = time.time()
        asked, calm, reported = False, 0.0, 0.0
        stamps: deque[float] = deque(maxlen=25)
        first = shields.get(self.cam_id)
        tracker = None
        both = None
        # Die genaue Lage bestimmt der Hauptstream: Er ist scharf und gut kodiert. Der Nebenstream folgt der Bewegung
        # selbst von Bild zu Bild, denn beide Streams kommen mit unterschiedlicher Verzögerung an, und bei einer schnellen
        # Fahrt läge die Lage des Hauptstreams ein paar Bilder daneben. Steht die Kamera, übernimmt er die Lage des
        # Hauptstreams. Verliert er die Spur, gilt die Lage des Hauptstreams erst, wenn dessen Bild dieselbe Ansicht zeigt.
        # Bis dahin wird alles weich: Der Hauptstream kennt den Schwenk vielleicht noch nicht, und seine alte Lage ließe
        # das Fenster scharf.
        if first is not None and first.track:
            from .privacy_track import SIZE, Tracker

            tracker = Tracker(first.zones, first.map, follower=self.quality != "main")
            both = Combine(first.zones)
            small = (SIZE, max(2, round(h * SIZE / w))) if w > SIZE else None
        try:
            while not self._halt.is_set():
                buf = latest.get(20)
                if buf is None:
                    return
                if time.time() - rate_t >= 10:
                    # Kommt schon das Dekodieren nicht mit, verwirft go2rtc Pakete, und es entstehen kaputte Bilder.
                    self.decoded, self.dropped = latest.counts()  # je Messung neu: nur das Jetzt zählt
                    self.decode_fps, rate_t = self.decoded / (time.time() - rate_t), time.time()
                    # Ob das Dekodieren mitkommt, sagt ffmpeg selbst: verarbeitete Videozeit je Sekunde Uhrzeit. Bei einem
                    # Livestrom 1,0. Die Bildrate der Kamera taugt dafür nicht: Nachts belichten viele Kameras länger und
                    # liefern weniger Bilder, als sie angeben.
                    self.speed = pace.value
                    # Für den Hinweis: erst, wenn es mindestens eine Minute anhält. Kurz nach einem Neustart hakt es immer.
                    if self.behind > 0.3:
                        self.trouble_since = self.trouble_since or time.time()
                    elif self.behind < 0.2:
                        self.trouble_since = 0.0
                    if self.quality == "main" and time.time() - began > 25:
                        decode_slow = self.speed is not None and self.speed < 0.9
                        if decode_slow and self.on_slow and not asked:
                            # Schon das Dekodieren kommt nicht mit. Auf unserer Seite hilft dagegen nichts, jedes Bild der
                            # Kamera muss entpackt werden. Die Kamera soll weniger liefern.
                            asked = True
                            self.on_slow(self.cam_id)
                        new = level
                        if not decode_slow and self.behind > 0.3 and level + 1 < len(LEVELS):
                            # Das Weichzeichnen oder Kodieren ist zu langsam: weniger Bilder pro Sekunde.
                            new, calm = level + 1, 0.0
                        elif self.behind < 0.1 and level and time.time() - (calm := calm or time.time()) > 120:
                            # Seit zwei Minuten ruhig (mehr Kerne, Kamera umgestellt): wieder eine Stufe hoch.
                            new, calm = level - 1, 0.0
                        elif self.behind >= 0.1:
                            calm = 0.0
                        if new != level:
                            # Nur das Dekodieren startet neu, der Kodierer läuft weiter: Livebild und Aufnahme reißen nicht ab.
                            level, fps_cap = new, LEVELS[new]
                            levels[(self.cam_id, self.quality)] = level
                            log.warning("Privacy zone camera %s: continuing at %s images per second", self.cam_id, fps_cap)
                            dec.kill()
                            dec.wait()
                            for f in (dec.stdout, dec.stderr):
                                with contextlib.suppress(Exception):
                                    f.close()
                            dec = decoder(fps_cap)
                            self._procs = [dec, enc]
                            latest, pace = _Frames(dec.stdout, n, 1 / fps_cap), _Speed(dec.stderr)
                            self.level, self.out, self.expected = level, (w, h, fps_cap), expected(fps_cap)
                            began = rate_t = time.time()
                    if time.time() - reported > 60 and (self.behind > 0.3 or level or self.full or self.large or pace.errors):
                        # Damit sich aus dem Log ablesen lässt, was hakt: Dekodieren, Weichzeichnen, Verfolgung oder der Strom.
                        reported = time.time()
                        ms = self.frame_ms
                        log.info("Privacy zone camera %s (%s): camera %sx%s at %s/s, decoding at %s x real time, %.1f images/s, "
                                 "blurred %.1f/s, %.0f ms per image, skipped %d of %d, level %s, whole image blurred %d, "
                                 "large zone %d, decoder errors %d%s", self.cam_id, self.quality, *self.source,
                                 None if self.speed is None else round(self.speed, 2), self.decode_fps, self.fps,
                                 sum(ms) / len(ms) if ms else 0, self.dropped, self.decoded, level, self.full, self.large,
                                 pace.errors, f" (last: {pace.last_error})" if pace.errors else "")
                        self.full = self.large = pace.errors = 0
                t0 = time.perf_counter()
                frame = np.frombuffer(buf, np.uint8)  # beschreibbar, keine Kopie (siehe _Frames)
                s = shields.get(self.cam_id)
                if s is not first:
                    return  # Zone geändert oder entfernt: nichts mehr durchreichen, der Manager baut neu auf
                openings = s.openings()
                if tracker and not tracker.follower:
                    y = frame[:w * h].reshape(h, w)
                    polys = tracker.step(cv2.resize(y, small, interpolation=cv2.INTER_AREA) if small else y, openings)
                    s.publish(polys, tracker.blur_speed, tracker.state, H=tracker.H if polys is not None else None, img=tracker.gray)
                    if (tracker.state == "searching") != (self.view == "searching"):
                        log.info("Privacy zone camera %s: %s", self.cam_id,
                                 "position unclear, whole image blurred" if tracker.state == "searching" else "zone found, following the camera")
                    self.view = tracker.state
                    self._count(polys)
                    s.apply_yuv(frame, w, h, openings if polys is not None and not tracker.moving else s.openings(hold=HOLD_MOVING),
                                polys, tracker.blur_speed)
                elif tracker:
                    y = frame[:w * h].reshape(h, w)
                    polys = tracker.step(cv2.resize(y, small, interpolation=cv2.INTER_AREA) if small else y, openings)
                    polys, speed = both.step(tracker, polys, *s.main_view())
                    self.view = tracker.state if polys is not None else "searching"
                    self._count(polys)
                    s.apply_yuv(frame, w, h, openings if polys is not None and not tracker.moving else s.openings(hold=HOLD_MOVING),
                                polys, speed)
                else:
                    s.apply_yuv(frame, w, h, openings, s.zones)
                self.frame_ms.append((time.perf_counter() - t0) * 1000)
                # Gleichmäßiger Takt: Der Kodierer stempelt jedes Bild mit der Uhrzeit, zu der es ankommt. Kämen sie im Schub,
                # spielte der Browser ruckelnd ab. Wartet mehr als ein Bild, etwas schneller, damit die Verzögerung klein bleibt.
                gap, now = latest.interval, time.monotonic()
                if next_at < now - 2 * gap:
                    next_at = now  # nach einer Pause oder einem Aussetzer neu ansetzen, nicht hinterherhetzen
                wait = next_at - now
                if wait > 0:
                    self._halt.wait(min(wait, gap * 2))
                # Fester Fahrplan: das nächste Bild einen Abstand später. Wartet mehr als eins, etwas früher.
                next_at += gap * (0.8 if latest.backlog > 1 else 1.0)
                try:
                    view, off = memoryview(frame).cast("B"), 0
                    while off < len(view):  # ungepuffert schreibt ein Aufruf womöglich nur einen Teil
                        off += enc.stdin.write(view[off:]) or 0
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
            for f in (dec.stdout, dec.stderr, enc.stdin, enc.stderr):
                with contextlib.suppress(Exception):
                    f.close()

    def _count(self, polys) -> None:
        """Für die Diagnose: Bilder, die ganz oder fast ganz weichgezeichnet wurden."""
        if polys is None:
            self.full += 1
        elif polys:
            xs = [x for z in polys for x, _y in z]
            ys = [y for z in polys for _x, y in z]
            if (min(max(xs), 1) - max(min(xs), 0)) * (min(max(ys), 1) - max(min(ys), 0)) > 0.6:
                self.large += 1

    @property
    def behind(self) -> float:
        """Wie weit der Server hinterherhinkt, 0 bis 1: Bilder, die das Weichzeichnen auslassen musste, oder wie weit das
        Dekodieren hinter der Echtzeit liegt, in den letzten 10 Sekunden. Ab etwa 0,3 leidet das Bild."""
        skipped = self.dropped / self.decoded if self.decoded > 30 else 0.0
        slow = 1 - self.speed if self.speed is not None else 0.0
        return max(0.0, skipped, slow)

    def status(self) -> dict:
        ms = self.frame_ms
        return {"stream": self.quality, "state": self.state, "error": self.error, "fps": round(self.fps, 1), "view": self.view,
                "behind": round(self.behind, 2), "level": self.level, "full_res": self.full_res, "speed": self.speed, "decode_fps": round(self.decode_fps, 1), "source": list(self.source), "out": list(self.out),
                "frame_ms": round(sum(ms) / len(ms), 1) if ms else None}

