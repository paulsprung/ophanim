"""Gesichtserkennung bekannter Personen.

YuNet findet Gesichter, SFace rechnet jedes in einen Merkmalsvektor mit 128 Zahlen um. Zwei Gesichter derselben Person
haben ähnliche Vektoren, gemessen als Kosinus-Ähnlichkeit. Beide Modelle stammen aus dem OpenCV Model Zoo und laufen auf
der CPU, eine Grafikkarte braucht es nicht.

Datenschutz ist eingebaut, nicht nachgerüstet:
- Gespeichert werden nur Gesichter von Personen, deren Einwilligung ein Administrator bestätigt hat.
- Fotos vom Handy-Link erkennen erst, wenn ein Administrator sie freigegeben hat.
- Von allen anderen entsteht der Vektor nur im Arbeitsspeicher, wird mit den bekannten verglichen und sofort verworfen.
- Erkannt wird nur, wenn die Funktion unter Bekannte Personen und zusätzlich an der Kamera eingeschaltet ist.
"""

import logging
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np
from sqlalchemy import select

from ..config import settings
from ..db import session
from ..i18n import _
from ..models import FaceSample

log = logging.getLogger("ophanim.faces")

# Ab dieser Kosinus-Ähnlichkeit gilt ein Gesicht als erkannt. OpenCV nennt 0,363 für SFace; etwas strenger heißt
# seltener eine falsche Person, dafür öfter "nicht erkannt". Bei einer Überwachungsanlage ist das die bessere Wahl.
MATCH = 0.42
# Kleinere Gesichter enthalten zu wenig Merkmale. Unter dieser Breite in Pixeln wird gar nicht erst verglichen.
MIN_FACE = 40
# Gesichter für das Einlernen müssen größer sein, sonst lernt das System ein unscharfes Bild.
MIN_ENROLL = 64
# Größere Bilder werden vor der Suche verkleinert, das spart Rechenzeit ohne Gesichter zu verlieren.
MAX_SIDE = 1920


# Blickrichtungen beim Einlernen mit dem Handy, wie der Ring bei Face ID. Geradeaus muss dabei sein.
POSES = ("center", "left", "right", "up", "down")


def pose(face: np.ndarray) -> str | None:
    """Grobe Kopfhaltung aus den fünf Punkten von YuNet (Augen, Nase, Mundwinkel). None, wenn sie zwischen zwei Richtungen liegt.

    Seitlich: Wie weit liegt die Nasenspitze neben der Mitte zwischen den Augen, gemessen am Augenabstand.
    Hoch und runter: Wo liegt die Nase zwischen Augenlinie und Mund. Wer nach oben schaut, rückt die Nase optisch zu den Augen."""
    re, le, nose = face[4:6], face[6:8], face[8:10]
    mouth = (face[10:12] + face[12:14]) / 2
    eyes = (re + le) / 2
    span = float(np.linalg.norm(le - re))
    down = float(mouth[1] - eyes[1])
    if span < 1 or down < 1:
        return None
    yaw = float(nose[0] - eyes[0]) / span
    pitch = float(nose[1] - eyes[1]) / down
    if abs(yaw) >= 0.28:
        return "left" if yaw > 0 else "right"
    if abs(yaw) > 0.14:
        return None
    if pitch <= 0.38:
        return "up"
    if pitch >= 0.72:
        return "down"
    return "center" if 0.45 <= pitch <= 0.65 else None


class FaceError(Exception):
    """Ein Bild taugt nicht zum Einlernen. Der Text erklärt, warum."""


@dataclass
class Match:
    person_id: int
    score: float


class FaceEngine:
    def __init__(self):
        self.detector = None
        self.recognizer = None
        self.error = ""
        self._lock = threading.Lock()  # die OpenCV-Objekte sind nicht threadsicher
        self._ids = np.zeros(0, np.int64)
        self._vecs = np.zeros((0, 128), np.float32)
        self.compare_ms = 0.0

    @property
    def available(self) -> bool:
        return self.detector is not None and self.recognizer is not None

    def load(self) -> None:
        missing = [p.name for p in (settings.face_detector_path, settings.face_recognizer_path) if not p.exists()]
        if missing:
            self.error = _("Model missing: {name}", name=", ".join(missing))
            log.info("Face models missing (%s), face recognition is off", ", ".join(missing))
            return
        try:
            self.detector = cv2.FaceDetectorYN.create(str(settings.face_detector_path), "", (320, 320), 0.8, 0.3, 50)
            self.recognizer = cv2.FaceRecognizerSF.create(str(settings.face_recognizer_path), "")
        except cv2.error as e:
            self.detector = self.recognizer = None
            self.error = str(e)[:300]
            log.error("Face models could not be loaded: %s", e)
            return
        self.error = ""
        self.reload()

    def reload(self) -> None:
        """Liest die eingelernten Gesichter neu ein, nach jeder Änderung an Personen. Fotos vom Handy, die noch auf die
        Freigabe durch einen Administrator warten, zählen nicht."""
        with session() as db:
            rows = db.execute(select(FaceSample.person_id, FaceSample.embedding).where(FaceSample.approved.is_(True))).all()
        ids = np.array([r[0] for r in rows], np.int64)
        vecs = np.stack([np.frombuffer(r[1], np.float32) for r in rows]) if rows else np.zeros((0, 128), np.float32)
        with self._lock:
            self._ids, self._vecs = ids, vecs

    # ---------------- Bausteine

    def _faces(self, img: np.ndarray) -> list[np.ndarray]:
        """Gesichter als Zeilen von YuNet (x, y, b, h, fünf Punkte, Wert), das größte zuerst."""
        h, w = img.shape[:2]
        self.detector.setInputSize((w, h))
        _ok, found = self.detector.detect(img)
        if found is None:
            return []
        return sorted(found, key=lambda f: -float(f[2] * f[3]))

    def _vector(self, img: np.ndarray, face: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        aligned = self.recognizer.alignCrop(img, face)
        vec = self.recognizer.feature(aligned).reshape(-1).astype(np.float32)
        return vec / (np.linalg.norm(vec) + 1e-9), aligned

    @staticmethod
    def _shrink(img: np.ndarray) -> np.ndarray:
        h, w = img.shape[:2]
        side = max(h, w)
        if side <= MAX_SIDE:
            return img
        f = MAX_SIDE / side
        return cv2.resize(img, (int(w * f), int(h * f)), interpolation=cv2.INTER_AREA)

    # ---------------- Erkennen

    def identify(self, img: np.ndarray, box: list[float] | None = None) -> Match | None:
        """Sucht im Bild nach einer bekannten Person. box ist der Personenrahmen (normiert), falls die Server-KI ihn kennt."""
        if not self.available or not len(self._ids):
            return None
        t = time.perf_counter()
        regions = []
        if box:
            # Der Kopf steckt im oberen Teil des Personenrahmens. Bis das Standbild da ist, kann die Person weitergegangen
            # sein, deshalb großzügig erweitert.
            h, w = img.shape[:2]
            x1, y1, x2, y2 = box
            bw, bh = x2 - x1, y2 - y1
            cx1, cx2 = max(0.0, x1 - bw * 0.4), min(1.0, x2 + bw * 0.4)
            cy1, cy2 = max(0.0, y1 - bh * 0.2), min(1.0, y1 + bh * 0.7)
            crop = img[int(cy1 * h):int(cy2 * h), int(cx1 * w):int(cx2 * w)]
            if crop.size and min(crop.shape[:2]) >= MIN_FACE:
                # Auch der Ausschnitt wird verkleinert: Bei einem großen Rahmen ist er fast das ganze Standbild, und eine
                # Kamera mit 40 Megapixeln ließe YuNet sonst pro Versuch Gigabytes belegen.
                regions.append(self._shrink(crop))
        regions.append(self._shrink(img))
        best: Match | None = None
        with self._lock:
            ids, vecs = self._ids, self._vecs
            for region in regions:
                for face in self._faces(region)[:5]:
                    if face[2] < MIN_FACE:
                        continue
                    vec, _aligned = self._vector(region, face)
                    sims = vecs @ vec
                    i = int(np.argmax(sims))
                    if sims[i] >= MATCH and (best is None or sims[i] > best.score):
                        best = Match(int(ids[i]), float(sims[i]))
                    # vec und aligned gehen hier verloren: Gesichter Unbekannter werden nirgends abgelegt.
                if best:
                    break
        self.compare_ms = (time.perf_counter() - t) * 1000
        return best

    # ---------------- Einlernen

    def enroll(self, img: np.ndarray) -> tuple[bytes, bytes]:
        """Merkmalsvektor und Vorschaubild für das größte Gesicht im Bild. Wirft FaceError mit einem lesbaren Grund."""
        vec, thumb, _face = self.enroll_face(img)
        return vec, thumb

    def enroll_face(self, img: np.ndarray, min_width: int = MIN_ENROLL) -> tuple[bytes, bytes, np.ndarray]:
        """Wie enroll, liefert zusätzlich die Zeile von YuNet mit den fünf Gesichtspunkten."""
        if not self.available:
            raise FaceError(self.error or _("Face recognition is not available on this server."))
        img = self._shrink(img)
        with self._lock:
            faces = self._faces(img)
            if not faces:
                raise FaceError(_("No face found in this image. Use a photo where the face is clearly visible."))
            face = faces[0]
            if face[2] < min_width:
                raise FaceError(_("The face is too small ({px} pixels wide). Use a closer photo, at least {min} pixels.",
                                  px=int(face[2]), min=min_width))
            vec, aligned = self._vector(img, face)
        ok, jpg = cv2.imencode(".jpg", aligned, [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not ok:
            raise FaceError(_("The face could not be saved."))
        return vec.astype(np.float32).tobytes(), jpg.tobytes(), face

    def status(self) -> dict:
        return {"available": self.available, "error": self.error, "samples": int(len(self._ids)),
                "people": int(len(set(self._ids.tolist()))), "compare_ms": round(self.compare_ms, 1) or None}


engine = FaceEngine()
