"""Bewegungs- und Objekterkennung auf dem Server.

Pro Kamera liest ein Thread den Nebenstream, sucht Bewegung und lässt nur dann das YOLOX-Netz rechnen.
Ein Objekt wird erst gemeldet, wenn es über mehrere Bilder verfolgt wurde und sich bewegt hat."""

import logging
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import cv2
import numpy as np

from ..config import settings
from ..i18n import _
from ..models import Camera
from . import privacy

log = logging.getLogger("ophanim.detector")

FPS = 5
# COCO-Klassen auf unsere drei Arten abgebildet.
CLASSES = {0: "person", 1: "vehicle", 2: "vehicle", 3: "vehicle", 5: "vehicle", 7: "vehicle",
           14: "animal", 15: "animal", 16: "animal", 17: "animal", 18: "animal", 19: "animal"}


@dataclass
class Detection:
    label: str
    score: float
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 normiert


class Model:
    """YOLOX über ONNX Runtime, gemeinsam für alle Kameras."""

    def __init__(self):
        self.session = None
        self.error = ""
        self.inference_ms: deque[float] = deque(maxlen=50)
        self._gate = threading.Semaphore(2)

    def load(self) -> None:
        if not settings.model_path.exists():
            self.error = _("Model missing: {name}", name=settings.model_path.name)
            log.warning("Model missing: %s, object detection on the server is off", settings.model_path.name)
            return
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = settings.detector_threads
        providers = [p for p in ("CUDAExecutionProvider", "OpenVINOExecutionProvider", "CPUExecutionProvider")
                     if p in ort.get_available_providers()]
        try:
            self.session = ort.InferenceSession(str(settings.model_path), opts, providers=providers)
        except Exception as e:
            self.error = str(e)
            log.error("Model could not be loaded: %s", e)
            return
        inp = self.session.get_inputs()[0]
        self.input_name, self.size = inp.name, int(inp.shape[2])
        grids, strides = [], []
        for s in (8, 16, 32):
            n = self.size // s
            yy, xx = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
            grids.append(np.stack((xx, yy), 2).reshape(-1, 2))
            strides.append(np.full((n * n, 1), s))
        self.grid, self.stride = np.concatenate(grids), np.concatenate(strides)

    def detect(self, img: np.ndarray, min_score: float) -> list[tuple[str, float, np.ndarray]]:
        """Erkennt in einem BGR-Bild, Kästen in Pixeln."""
        if self.session is None:
            return []
        h, w = img.shape[:2]
        r = min(self.size / h, self.size / w)
        nh, nw = int(h * r), int(w * r)
        canvas = np.full((self.size, self.size, 3), 114, np.float32)
        canvas[:nh, :nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = canvas.transpose(2, 0, 1)[None]
        with self._gate:
            t = time.perf_counter()
            out = self.session.run(None, {self.input_name: blob})[0][0]
            self.inference_ms.append((time.perf_counter() - t) * 1000)
        ids = list(CLASSES)
        scores = out[:, 4:5] * out[:, 5:][:, ids]
        best = scores.max(1)
        keep = best > min_score
        if not keep.any():
            return []
        cls = scores[keep].argmax(1)
        best = best[keep]
        raw = out[keep]
        xy = (raw[:, :2] + self.grid[keep]) * self.stride[keep]
        wh = np.exp(np.clip(raw[:, 2:4], -10, 10)) * self.stride[keep]
        boxes = np.concatenate((xy - wh / 2, xy + wh / 2), 1) / r
        boxes[:, 0::2] = boxes[:, 0::2].clip(0, w)
        boxes[:, 1::2] = boxes[:, 1::2].clip(0, h)
        result = []
        labels = np.array([CLASSES[ids[c]] for c in cls])
        for label in set(labels):
            idx = np.where(labels == label)[0]
            order = idx[np.argsort(-best[idx])]
            while len(order):
                i, rest = order[0], order[1:]
                result.append((str(label), float(best[i]), boxes[i]))
                order = rest[_iou(boxes[i], boxes[rest]) < 0.5] if len(rest) else rest
        return result


def _iou(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    tl = np.maximum(a[:2], b[:, :2])
    br = np.minimum(a[2:], b[:, 2:])
    inter = np.prod(np.clip(br - tl, 0, None), 1)
    return inter / (np.prod(a[2:] - a[:2]) + np.prod(b[:, 2:] - b[:, :2], 1) - inter + 1e-9)


@dataclass
class Track:
    label: str
    box: np.ndarray
    score: float
    first_center: tuple[float, float]
    hits: int = 1
    last: float = 0
    moved_at: float = 0
    anchor: tuple[float, float] = (0, 0)
    zones: dict[str, float] = field(default_factory=dict)  # Zone -> seit wann darin
    confirmed: bool = False


def in_polygon(x: float, y: float, pts: list) -> bool:
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


# cam_id, label, score, box, zone, frame
Report = Callable[[int, str, float, list[float] | None, str, np.ndarray | None], None]


class CameraDetector(threading.Thread):
    def __init__(self, cam: Camera, url: str, width: int, height: int, model: Model, report: Report, shield: "privacy.Shield | None" = None):
        super().__init__(daemon=True, name=f"detector-{cam.id}")
        self.cam_id, self.url, self.model, self.report = cam.id, url, model, report
        # Mit Privatzone läuft die Erkennung auch ohne Server-KI, dann aber nur, um Personen im Raum freizugeben.
        events = cam.detect_server
        self.shield = shield
        self.labels = set(cam.detect_labels or []) if events else set()
        self.threshold = cam.detect_threshold
        self.want_motion = cam.detect_motion_events and events
        self.sensitivity = max(1, min(100, cam.motion_sensitivity))
        self.zones = [z for z in (cam.zones or []) if len(z.get("points", [])) >= 3 and z.get("mode") != "privacy"]
        self._mask_key = None
        self.w = 640
        # Kameras können jede Bildgröße behaupten, deshalb begrenzt.
        self.h = min(1280, max(160, int(round(640 * height / max(width, 1) / 2)) * 2))
        self.state = "starting"
        self.fps = 0.0
        self.motion_level = 0.0
        self.last_frame = 0.0
        self.frame: np.ndarray | None = None
        self._halt = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._bg: np.ndarray | None = None
        self._tracks: list[Track] = []
        self._last_motion = 0.0
        self._settle_until = 0.0
        self._mask = self._build_mask()
        self._tick = 0
        self._room_seen = 0.0

    @property
    def privacy(self) -> list:
        """Privatzonen, wie sie jetzt im Bild liegen. Fährt eine schwenkbare Kamera und die Lage ist gerade unklar,
        gilt die zuletzt sichere Lage. Das betrifft nur, wer als im Raum gilt, weichgezeichnet wird dann ohnehin alles."""
        if not self.shield:
            return []
        return self.shield.current() or self.shield.known()

    def _build_mask(self) -> np.ndarray | None:
        # Bewegung hinter einer Privatzone (Bäume, Autos draußen) zählt nicht, wie in einer Zone zum Ignorieren.
        ignore = [z["points"] for z in self.zones if z.get("mode") == "ignore"] + self.privacy
        if not ignore:
            return None
        mask = np.full((self.h, self.w), 255, np.uint8)
        for points in ignore:
            pts = np.array([[int(x * self.w), int(y * self.h)] for x, y in points], np.int32)
            cv2.fillPoly(mask, [pts], 0)
        return mask

    def stop(self) -> None:
        self._halt.set()
        if self._proc:
            self._proc.kill()

    def run(self) -> None:
        delay = 2
        while not self._halt.is_set():
            begun = time.time()
            try:
                self._loop()
            except Exception as e:
                log.warning("Detection camera %s: %s", self.cam_id, e)
            self.state = "error"
            delay = 2 if time.time() - begun > 60 else min(delay * 2, 60)
            self._halt.wait(delay)

    def _loop(self) -> None:
        self._proc = proc = subprocess.Popen(
            [settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-rtsp_transport", "tcp",
             "-timeout", "15000000", "-fflags", "nobuffer", "-flags", "low_delay", "-i", self.url, "-an",
             "-vf", f"fps={FPS},scale={self.w}:{self.h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=self.w * self.h * 3 * 2,
        )
        n = self.w * self.h * 3
        self._bg, self._tracks = None, []
        stamps: deque[float] = deque(maxlen=25)
        try:
            while not self._halt.is_set():
                buf = proc.stdout.read(n)
                if len(buf) < n:
                    return
                frame = np.frombuffer(buf, np.uint8).reshape(self.h, self.w, 3)
                t = time.time()
                stamps.append(t)
                if len(stamps) > 2:
                    self.fps = (len(stamps) - 1) / max(stamps[-1] - stamps[0], 1e-3)
                self.state, self.last_frame, self.frame = "running", t, frame
                self._process(frame, t)
        finally:
            proc.kill()
            proc.stdout.close()
            proc.wait()

    # ---------------- Bewegung

    def _motion(self, frame: np.ndarray, t: float) -> tuple[int, int, int, int] | None:
        gray = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(frame, (320, self.h // 2)), cv2.COLOR_BGR2GRAY), (9, 9), 0)
        gf = gray.astype(np.float32)
        if self._bg is None:
            self._bg = gf
            self._settle_until = t + 2
            return None
        diff = cv2.absdiff(gf, self._bg)
        cv2.accumulateWeighted(gf, self._bg, 0.06)
        thr = 34 - 0.24 * self.sensitivity  # 10 bis 34 Graustufen
        fg = (diff > thr).astype(np.uint8) * 255
        if self.shield and self.shield.track:
            # Die Privatzone wandert mit der Kamera, die Maske mit ihr.
            key = tuple(round(v * 200) for z in self.privacy for p in z for v in p)
            if key != self._mask_key:
                self._mask_key, self._mask = key, self._build_mask()
        if self._mask is not None:
            fg = cv2.bitwise_and(fg, cv2.resize(self._mask, (fg.shape[1], fg.shape[0]), interpolation=cv2.INTER_NEAREST))
        fg = cv2.dilate(fg, None, iterations=2)
        ratio = float(np.count_nonzero(fg)) / fg.size
        self.motion_level = ratio
        if ratio > 0.6:
            # Kameraschwenk, Lichtwechsel oder IR-Umschaltung: Hintergrund neu lernen.
            self._bg = gf
            self._settle_until = t + 2
            return None
        if t < self._settle_until:
            return None
        contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_area = fg.size * (0.004 - 0.000035 * self.sensitivity)
        rects = [cv2.boundingRect(c) for c in contours if cv2.contourArea(c) >= min_area]
        if not rects:
            return None
        x1, y1 = min(r[0] for r in rects), min(r[1] for r in rects)
        x2, y2 = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
        return x1 * 2, y1 * 2, x2 * 2, y2 * 2

    # ---------------- Objekte

    def _process(self, frame: np.ndarray, t: float) -> None:
        region = self._motion(frame, t)
        if region:
            self._last_motion = t
            if self.want_motion:
                box = [region[0] / self.w, region[1] / self.h, region[2] / self.w, region[3] / self.h]
                self.report(self.cam_id, "motion", min(1.0, self.motion_level * 10), box, "", frame)
        if not (self.labels or self.shield) or self.model.session is None:
            return
        # Wer vor dem Fenster still steht, macht keine Bewegung mehr. Solange jemand freigegeben ist, wird weiter gesucht.
        if t - self._last_motion > 3 and not any(t - tr.last < 2 and tr.confirmed for tr in self._tracks) and t - self._room_seen > 3:
            self._tracks = []
            return
        self._tick += 1
        # 2,5 Durchläufe pro Sekunde reichen für Ereignisse. Für die Freigabe vor einer Privatzone jedes Bild.
        if self._tick % 2 and not self.shield:
            return
        dets = self._infer(frame, region)
        if self.shield:
            self._free(dets, t)
        self._update_tracks(dets, frame, t)

    def _free(self, dets, t: float) -> None:
        """Personen im Raum für das Weichzeichnen freigeben. Wer ganz in einer Privatzone liegt, ist draußen."""
        size = np.array([self.w, self.h, self.w, self.h], np.float32)
        zones = self.privacy
        room = [b / size for label, _s, b in dets if label == "person" and privacy.in_room(b / size, zones)]
        if room:
            self._room_seen = t
            self.shield.people(room, t)

    def _infer(self, frame: np.ndarray, region) -> list[tuple[str, float, np.ndarray]]:
        # Kleine, entfernte Objekte: in den bewegten Ausschnitt hineinzoomen, abwechselnd mit dem ganzen Bild.
        if region and self._tick % 4 == 2:
            x1, y1, x2, y2 = region
            side = min(max(int(max(x2 - x1, y2 - y1) * 1.5), 260), self.h)
            if side < self.w * 0.75:
                cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                ox = int(np.clip(cx - side // 2, 0, self.w - side))
                oy = int(np.clip(cy - side // 2, 0, self.h - side))
                crop = frame[oy:oy + side, ox:ox + side]
                return [(l, s, b + np.array([ox, oy, ox, oy])) for l, s, b in self.model.detect(crop, self.threshold)]
        return self.model.detect(frame, self.threshold)

    def _update_tracks(self, dets, frame: np.ndarray, t: float) -> None:
        free = [d for d in dets if d[0] in self.labels]
        for tr in self._tracks:
            best, best_q = None, 0.0
            tw, th = tr.box[2] - tr.box[0], tr.box[3] - tr.box[1]
            tc = (tr.box[:2] + tr.box[2:]) / 2
            for d in free:
                if d[0] != tr.label:
                    continue
                iou = float(_iou(tr.box, d[2][None])[0])
                dist = float(np.linalg.norm((d[2][:2] + d[2][2:]) / 2 - tc)) / max(tw, th, 1)
                q = iou + max(0.0, 1 - dist) * 0.5
                if q > best_q and (iou > 0.1 or dist < 1):
                    best, best_q = d, q
            if best is not None:
                free = [d for d in free if d is not best]
                tr.box, tr.last, tr.hits = best[2], t, tr.hits + 1
                tr.score = max(tr.score * 0.9, best[1])
        for label, score, box in free:
            c = ((box[0] + box[2]) / 2 / self.w, (box[1] + box[3]) / 2 / self.h)
            self._tracks.append(Track(label, box, score, c, last=t, moved_at=t, anchor=c))
        self._tracks = [tr for tr in self._tracks if t - tr.last < 4]
        for tr in self._tracks:
            if tr.last == t:
                self._evaluate(tr, frame, t)

    def _evaluate(self, tr: Track, frame: np.ndarray, t: float) -> None:
        box = [float(tr.box[0] / self.w), float(tr.box[1] / self.h), float(tr.box[2] / self.w), float(tr.box[3] / self.h)]
        c = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        if abs(c[0] - tr.anchor[0]) + abs(c[1] - tr.anchor[1]) > 0.025:
            tr.anchor, tr.moved_at = c, t
        travelled = abs(c[0] - tr.first_center[0]) + abs(c[1] - tr.first_center[1])
        if not tr.confirmed:
            # Parkende Autos und falsche Treffer an festen Gegenständen bleiben außen vor.
            tr.confirmed = tr.hits >= 3 and (travelled > 0.02 or tr.moved_at > t - 1 and tr.hits >= 6)
        if not tr.confirmed or t - tr.moved_at > (30 if tr.label == "person" else 8):
            return
        zone = self._zone(tr, box, t)
        if zone is None:
            return
        self.report(self.cam_id, tr.label, tr.score, box, zone, frame)

    def _zone(self, tr: Track, box: list[float], t: float) -> str | None:
        """Zonenname, "" ohne Zonen, None wenn das Objekt nicht zählt. Maßgeblich ist der Fußpunkt."""
        fx, fy = (box[0] + box[2]) / 2, min(box[3], 0.999)
        if any(z.get("mode") == "ignore" and in_polygon(fx, fy, z["points"]) for z in self.zones):
            return None
        # Draußen hinter der Scheibe: kein Ereignis, keine Gesichtserkennung, keine Meldung.
        if self.shield and not privacy.in_room(box, self.privacy):
            return None
        include = [z for z in self.zones if z.get("mode") != "ignore"]
        if not include:
            return ""
        for z in include:
            name = z.get("name", "")
            if (z.get("labels") and tr.label not in z["labels"]) or not in_polygon(fx, fy, z["points"]):
                tr.zones.pop(name, None)
                continue
            since = tr.zones.setdefault(name, t)
            if t - since >= float(z.get("dwell") or 0):
                return name
        return None


class DetectorService:
    def __init__(self):
        self.model = Model()
        self.cams: dict[int, CameraDetector] = {}

    def start_camera(self, cam: Camera, url: str, width: int, height: int, report: Report, shield=None) -> None:
        self.stop_camera(cam.id)
        if self.model.session is None and not (cam.detect_motion_events and cam.detect_server):
            return
        d = CameraDetector(cam, url, width, height, self.model, report, shield)
        self.cams[cam.id] = d
        d.start()

    def stop_camera(self, cam_id: int) -> None:
        if d := self.cams.pop(cam_id, None):
            d.stop()

    def stop(self) -> None:
        for cid in list(self.cams):
            self.stop_camera(cid)

    def status(self) -> dict:
        ms = self.model.inference_ms
        return {
            "available": self.model.session is not None, "error": self.model.error,
            "provider": self.model.session.get_providers()[0] if self.model.session else "",
            "inference_ms": round(sum(ms) / len(ms), 1) if ms else None,
            "cameras": {cid: {"state": d.state, "fps": round(d.fps, 1), "motion": round(d.motion_level, 4)} for cid, d in self.cams.items()},
        }
