"""Privatzonen auf schwenkbaren Kameras: Die Zone bleibt am Fenster, auch während die Kamera fährt oder zoomt.

Die Zone ist in dem Bild gezeichnet, das die Kamera beim Speichern zeigte (Bezugsbild). Ein Tracker folgt der Kamera
Bild für Bild: Er verfolgt markante Punkte im Raum (optischer Fluss) und schätzt daraus, wie sich das Bild verschoben,
gedreht oder vergrößert hat. Bei einer Kamera, die sich um sich selbst dreht und zoomt, ist das eine Homographie.
Punkte in der Zone zählen nicht, denn draußen bewegt sich die Welt unabhängig von der Kamera. Punkte auf Personen auch nicht.

Damit sich kleine Fehler nicht aufsummieren und die Zone nach einem Neustart wiedergefunden wird, gibt es eine Merkmalskarte:
ORB-Merkmale des Raums mit ihrer Lage im Bezugsbild. Gespeichert werden nur diese Merkmale, kein Bild und nichts aus der Zone.
Im Nachtbild sieht der Raum anders aus, deshalb lernt die Karte weitere Merkmale dazu, solange die Verfolgung sicher ist.

Schnelle Fahrten verwischen das Bild, dann greift die Punktverfolgung nicht. Die Lage gilt dann als grob, und sobald die
Kamera wieder steht, wird sie bestätigt: durch einen Vergleich des ersten ruhigen Bildes mit dem letzten ruhigen Bild vor der
Fahrt (beide scharf und gleich belichtet, auch nachts), sonst durch die Merkmalskarte. Gelingt keins, und weiß der Tracker
damit nicht, wo die Zone ist, gibt er None zurück, und das ganze Bild wird weichgezeichnet. Nie bleibt die Zone einfach
an einer alten Stelle im Bild stehen."""

import hashlib
import json
import logging
import os
import threading
import time

import cv2
import numpy as np

from ..config import settings

log = logging.getLogger("ophanim.privacy")

SIZE = 640  # Breite, in der verfolgt wird
MIN_TRACK = 12  # so viele bestätigte Punkte braucht ein Schritt
MIN_ANCHOR = 15  # so viele Übereinstimmungen mit der Karte braucht ein Wiederfinden
STILL_PX = 0.6  # weniger Verschiebung (in Pixeln bei SIZE) gilt als Stillstand, darunter ist es Rauschen
ANCHOR_EVERY = 3.0  # Sekunden zwischen zwei Abgleichen mit der Karte im Stillstand
LEARN_EVERY = 60.0
MAX_SETS = 6
PC_SIZE = (320, 180)  # Größe für die Phasenkorrelation der Kanten
PC_STILL = 0.5  # so eindeutig muss sie sein, um nach einem Aussetzer „Kamera steht“ zu sagen (Licht, Infrarot)
PC_MOVE = 0.3  # so deutlich, um eine verwischte Fahrt grob zu überbrücken
CONFIRM = 3.0  # so lange darf die Lage nach einer Fahrt unbestätigt bleiben, dann wird alles weich
MIN_PAIR = 15  # Übereinstimmungen zwischen dem Bild vor und nach einer Fahrt
MIN_SEED = 100  # so viele Merkmale braucht das Bezugsbild. Ein graues Bild vom Anfang eines Streams hat fast keine.
MAP_VERSION = 2  # Karten älterer Versionen werden verworfen (1.0.0 konnte sie aus einem grauen Startbild anlegen)


def zones_hash(zones) -> str:
    return hashlib.sha256(json.dumps([[[round(x, 4), round(y, 4)] for x, y in z] for z in zones]).encode()).hexdigest()[:16]


def _scale(w: int, h: int) -> np.ndarray:
    return np.array([[w, 0, 0], [0, h, 0], [0, 0, 1]], np.float64)


def transform(zones, H: np.ndarray) -> list[list[tuple[float, float]]]:
    out = []
    for z in zones:
        p = cv2.perspectiveTransform(np.array(z, np.float64).reshape(-1, 1, 2), H).reshape(-1, 2)
        out.append([(float(x), float(y)) for x, y in p])
    return out


def sane(H: np.ndarray | None) -> bool:
    """Eine Homographie, die zu einer schwenkenden und zoomenden Kamera passt: kein Umklappen, keine wilde Verzerrung."""
    if H is None or not np.all(np.isfinite(H)) or abs(H[2, 2]) < 1e-9:
        return False
    sq = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], np.float64).reshape(-1, 1, 2)
    q = cv2.perspectiveTransform(sq, H).reshape(-1, 2)
    area = 0.5 * abs(sum(q[i, 0] * q[(i + 1) % 4, 1] - q[(i + 1) % 4, 0] * q[i, 1] for i in range(4)))
    if not 0.04 < area < 25:
        return False
    def turn(a, b, c):
        return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])

    cross = [turn(q[i], q[(i + 1) % 4], q[(i + 2) % 4]) for i in range(4)]
    return all(c > 0 for c in cross) or all(c < 0 for c in cross)


class Map:
    """Merkmale des Raums mit Lage im Bezugsbild (normiert). Wird je Kamera auf der Platte gehalten."""

    def __init__(self, cam_id: int, zhash: str):
        self.cam_id, self.zhash = cam_id, zhash
        self.pts = np.zeros((0, 2), np.float32)
        self.desc = np.zeros((0, 32), np.uint8)
        self.sets = np.zeros((0,), np.int16)
        self.lock = threading.Lock()

    @property
    def path(self):
        return settings.data_dir / "privacy" / f"cam{self.cam_id}.npz"

    @property
    def empty(self) -> bool:
        return not len(self.pts)

    def load(self) -> bool:
        try:
            with np.load(self.path, allow_pickle=False) as d:
                if "version" not in d.files or int(d["version"]) != MAP_VERSION or str(d["zhash"]) != self.zhash:
                    return False
                self.pts, self.desc, self.sets = d["pts"].astype(np.float32), d["desc"].astype(np.uint8), d["sets"].astype(np.int16)
            return len(self.pts) >= MIN_SEED and self.desc.shape[1:] == (32,) and len(self.desc) == len(self.pts) == len(self.sets)
        except (OSError, KeyError, ValueError):
            return False

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp.npz")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            np.savez(f, zhash=np.array(self.zhash), version=np.array(MAP_VERSION), pts=self.pts, desc=self.desc, sets=self.sets)
        os.replace(tmp, self.path)

    def seed(self, pts: np.ndarray, desc: np.ndarray) -> None:
        """Erste Menge aus dem Bezugsbild. Haupt- und Nebenstream kommen gleichzeitig, nur einer legt sie an."""
        with self.lock:
            if len(self.pts):
                return
        self.add(pts, desc)

    def add(self, pts: np.ndarray, desc: np.ndarray) -> None:
        with self.lock:
            n = int(self.sets.max()) + 1 if len(self.sets) else 0
            if n >= MAX_SETS:
                # Die erste Menge (vom Bezugsbild) bleibt, die älteste dazugelernte geht.
                drop = np.unique(self.sets[self.sets > 0])[:1]
                keep = ~np.isin(self.sets, drop)
                self.pts, self.desc, self.sets = self.pts[keep], self.desc[keep], self.sets[keep]
            self.pts = np.concatenate([self.pts, pts.astype(np.float32)])
            self.desc = np.concatenate([self.desc, desc.astype(np.uint8)])
            self.sets = np.concatenate([self.sets, np.full(len(pts), n, np.int16)])
        try:
            self.save()
        except OSError as e:
            log.warning("Privacy zone map camera %s not saved: %s", self.cam_id, e)


def remove_map(cam_id: int) -> None:
    (settings.data_dir / "privacy" / f"cam{cam_id}.npz").unlink(missing_ok=True)


class Tracker:
    """Folgt einer Kamera Bild für Bild. step() gibt die Zonen im aktuellen Bild zurück, oder None, wenn unklar ist, wo sie sind."""

    def __init__(self, zones, fmap: Map | None, follower: bool = False):
        """follower: Bild-zu-Bild-Verfolgung für den Nebenstream. Die genaue Lage kommt von außen (adopt, siehe privacy.Relay).
        Die Karte liest er nur, wenn von außen nichts kommt, und lernt nie dazu."""
        self.zones, self.map, self.follower = zones, fmap, follower
        self.H: np.ndarray | None = None  # Bezugsbild -> aktuelles Bild, normiert
        self.last_H: np.ndarray | None = None
        self.state = "searching"
        self.moving = False
        self.speed = 0.0  # Pixel pro Bild bei SIZE
        self.blur_speed = 0.0  # davon abgeleitet der Rand der Zone (siehe privacy.Shield.apply_yuv)
        self.rough = False  # Lage nur grob bekannt (nach einem Aussetzer), wird nach der Fahrt bestätigt
        self._rough_at = 0.0  # letzter grober Schritt
        self._unsure_until = 0.0  # bis dahin breiterer Rand: Lage aus der Karte, die in kargen Räumen ungenauer ist
        self._prev: np.ndarray | None = None
        self._pts: np.ndarray | None = None
        self._still_since: float | None = None
        self._settled = False  # gerade zum Stehen gekommen: Lage bestätigen
        self._unsure_since = 0.0
        self._anchored = 0.0
        self._learned: float | None = None
        self._before: tuple | None = None  # letztes ruhiges, sicheres Bild: (Merkmale, Deskriptoren, H, Zeit)
        self._orb = cv2.ORB_create(nfeatures=1500, fastThreshold=7)
        self._matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
        self._hann = cv2.createHanningWindow(PC_SIZE, cv2.CV_32F)

    # ---------------- Hilfen

    def _allowed(self, w: int, h: int, H: np.ndarray | None, people) -> np.ndarray:
        """Wo Merkmale zählen: nicht in der Zone (draußen bewegt sich alles für sich), nicht auf Personen."""
        m = np.full((h, w), 255, np.uint8)
        if H is not None:
            for z in transform(self.zones, H):
                cv2.fillPoly(m, [np.round(np.array(z) * (w, h)).astype(np.int32)], 0)
            m = cv2.erode(m, None, iterations=6)
        for x1, y1, x2, y2 in people:
            m[max(0, int(y1 * h) - 4):int(y2 * h) + 4, max(0, int(x1 * w) - 4):int(x2 * w) + 4] = 0
        return m

    def _features(self, gray: np.ndarray, allowed: np.ndarray) -> np.ndarray | None:
        p = cv2.goodFeaturesToTrack(gray, maxCorners=300, qualityLevel=0.01, minDistance=7, mask=allowed, blockSize=7)
        return p.reshape(-1, 2).astype(np.float32) if p is not None else None

    def _match(self, desc: np.ndarray, kp_pts: np.ndarray, ref_desc: np.ndarray, ref_pts: np.ndarray, need: int) -> tuple[np.ndarray, int] | None:
        """Homographie (in Pixeln) von ref_pts nach kp_pts über ORB-Merkmale, mit Verhältnistest und RANSAC."""
        if desc is None or ref_desc is None or len(desc) < need or len(ref_desc) < need:
            return None
        pairs = self._matcher.knnMatch(desc, ref_desc, k=2)
        good = [m for m in (p for p in pairs if len(p) == 2) if m[0].distance < 0.75 * m[1].distance and m[0].distance < 64]
        if len(good) < need:
            return None
        src = np.array([ref_pts[m[0].trainIdx] for m in good], np.float64)
        dst = np.array([kp_pts[m[0].queryIdx] for m in good], np.float64)
        Hp, inl = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
        if Hp is None or inl is None:
            return None
        n = int(inl.sum())
        return (Hp, n) if n >= need and n >= 0.25 * len(good) else None

    def _orb_of(self, gray: np.ndarray, allowed: np.ndarray):
        kp, desc = self._orb.detectAndCompute(gray, allowed)
        return (np.array([k.pt for k in kp], np.float64) if kp else np.zeros((0, 2))), desc

    def _anchor(self, gray: np.ndarray, allowed: np.ndarray) -> tuple[np.ndarray, int] | None:
        """Lage aus der Merkmalskarte. Gibt die Homographie (normiert) und die Zahl der Treffer zurück."""
        with self.map.lock:
            ref_pts, ref_desc = self.map.pts, self.map.desc
        h, w = gray.shape
        pts, desc = self._orb_of(gray, allowed)
        found = self._match(desc, pts, ref_desc, ref_pts.astype(np.float64) * (w, h), MIN_ANCHOR)
        if not found:
            return None
        S = _scale(w, h)
        H = np.linalg.inv(S) @ found[0] @ S
        return (H, found[1]) if sane(H) else None

    def _remember(self, gray: np.ndarray, allowed: np.ndarray, t: float) -> None:
        """Das aktuelle ruhige Bild als Vergleich für nach der nächsten Fahrt merken. Nur Merkmale, im Arbeitsspeicher."""
        pts, desc = self._orb_of(gray, allowed)
        if desc is not None and len(pts) >= MIN_PAIR:
            self._before = (pts, desc, self.H.copy(), t)

    def _since_before(self, gray: np.ndarray, allowed: np.ndarray) -> np.ndarray | None:
        """Lage aus dem Vergleich mit dem letzten ruhigen Bild vor der Fahrt."""
        if self._before is None:
            return None
        ref_pts, ref_desc, ref_H, _t = self._before
        pts, desc = self._orb_of(gray, allowed)
        found = self._match(desc, pts, ref_desc, ref_pts, MIN_PAIR)
        if not found:
            return None
        h, w = gray.shape
        S = _scale(w, h)
        H = np.linalg.inv(S) @ found[0] @ S @ ref_H
        return H if sane(H) else None

    def _learn(self, gray: np.ndarray, allowed: np.ndarray) -> None:
        """Merkmale dazulernen, wenn die Karte das aktuelle Bild schlecht kennt (Nachtbild, umgestellter Raum)."""
        pts, desc = self._orb_of(gray, allowed)
        if desc is None or len(pts) < 40:
            return
        found = self._anchor(gray, allowed)
        if found and found[1] >= 0.35 * len(pts):
            return
        h, w = gray.shape
        ref = cv2.perspectiveTransform((pts / (w, h)).reshape(-1, 1, 2), np.linalg.inv(self.H)).reshape(-1, 2)
        inside = np.all((ref > -0.5) & (ref < 1.5), axis=1)
        self.map.add(ref[inside], desc[inside])

    def _lose(self, gray: np.ndarray) -> None:
        self.last_H, self.H = self.H if self.H is not None else self.last_H, None
        self.state, self._pts, self._prev, self.moving, self.rough = "searching", None, gray, False, False

    # ---------------- Schritt

    @property
    def gray(self) -> np.ndarray | None:
        """Das zuletzt verarbeitete Bild, klein und grau. Eine eigene Kopie, sie ändert sich nicht mehr."""
        return self._prev

    def adopt(self, H: np.ndarray) -> None:
        """Lage von außen übernehmen (Nebenstream vom Hauptstream). Die verfolgten Punkte bleiben gültig."""
        self.H, self.rough = H.copy(), False
        if self.state == "searching":
            self.state = "ok"
        if self._pts is None and self._prev is not None:
            # Gleich Punkte in diesem Bild suchen, sonst wäre schon der nächste Schritt wieder nur grob.
            h, w = self._prev.shape
            self._pts = self._features(self._prev, self._allowed(w, h, self.H, ()))

    def _follow(self, gray: np.ndarray, people, t: float) -> list | None:
        if self.H is None:
            # Normalerweise kommt die Lage vom Hauptstream. Fehlt sie (Hauptstream startet neu, zu langsam), selbst in der
            # Karte suchen, einmal pro Sekunde. Die Karte bleibt dabei unangetastet.
            found = None
            if self.map is not None and not self.map.empty and t - self._anchored >= 1.0:
                self._anchored = t
                h, w = gray.shape
                found = self._anchor(gray, self._allowed(w, h, self.last_H, people))
            if not found:
                self._prev, self._pts, self.state = gray, None, "searching"
                return None
            self.H, self.rough, self.moving, self.speed = found[0], False, False, 0.0
        if self._prev is not None and self._prev.shape == gray.shape and not self._track(gray, t):
            self._pts = None
            if not self._phase(gray, people, t):
                self._lose(gray)
                return None
        if self.rough and t - self._rough_at > CONFIRM:
            # Der Hauptstream hat die grobe Lage nicht bestätigt: selbst in der Karte suchen.
            self._lose(gray)
            return None
        if self.moving:
            self._settled = False
        self.state = "moving" if self.moving or self.rough else "ok"
        self.blur_speed = self.speed + (20.0 if self.rough else 0.0)
        h, w = gray.shape
        if self._pts is None or len(self._pts) < 60:
            fresh = self._features(gray, self._allowed(w, h, self.H, people))
            if fresh is not None:
                self._pts = fresh if self._pts is None else np.concatenate([self._pts, fresh])[:300]
        self._prev = gray
        return transform(self.zones, self.H)

    def step(self, gray: np.ndarray, people=(), t: float | None = None) -> list[list[tuple[float, float]]] | None:
        t = time.time() if t is None else t
        if self._still_since is None:
            self._still_since = self._learned = t
        # Leicht glätten: Kompressionsblöcke und Rauschen liegen sonst an festen Bildstellen und halten Punkte fest,
        # als stünde die Kamera.
        gray = cv2.GaussianBlur(gray, (5, 5), 0)
        if self.follower:
            return self._follow(gray, people, t)
        h, w = gray.shape
        if self.map.empty:
            # Erstes brauchbares Bild nach dem Speichern der Zone: Es ist das Bezugsbild. Merkmale des Raums merken. Ein
            # Bild ohne Struktur (grau, schwarz, kaputt) taugt nicht dazu, dann bleibt alles weich bis zum nächsten.
            pts, desc = self._orb_of(gray, self._allowed(w, h, np.eye(3), people))
            if desc is None or len(pts) < MIN_SEED:
                self.state, self._prev = "searching", None
                return None
            self.H = np.eye(3)
            self.map.seed((pts / (w, h)).astype(np.float32), desc)
        if self.H is None:
            # Suchen: zuerst im Vergleich mit dem Bild vor der Fahrt, dann in der Karte. Ein paar Mal pro Sekunde reicht.
            if t - self._anchored < 0.3:
                self._prev = gray
                return None
            self._anchored = t
            allowed = self._allowed(w, h, self.last_H, people)
            H = self._since_before(gray, allowed)
            if H is None and (found := self._anchor(gray, allowed)):
                H = found[0]
            if H is None:
                self.state, self._prev = "searching", gray
                return None
            self.H, self._pts, self.rough, self.moving, self.speed = H, None, False, False, 0.0
            self._still_since, self._unsure_until = t, t + 5
        if self._prev is None or self._prev.shape != gray.shape:
            pass  # erstes Bild mit bekannter Lage: nichts zu verfolgen
        elif not self._track(gray, t):
            # Die Punkte greifen nicht mehr: Licht, Infrarot, jemand vor der Linse, oder eine schnelle Fahrt verwischt das
            # Bild. Die Phasenkorrelation der Kanten unterscheidet das.
            self._pts = None
            if not self._phase(gray, people, t):
                self._lose(gray)
                return None
        if self.rough or (self._settled and not self.moving):
            # Nach einer grob verfolgten Fahrt, oder gerade zum Stehen gekommen: Lage bestätigen. Erst mit dem Bild vor der
            # Fahrt, dann mit der Karte. Eine grobe Lage bleibt höchstens CONFIRM Sekunden ohne Bestätigung stehen.
            if self.speed < 3 and t - self._anchored >= 0.3:
                self._anchored = t
                allowed = self._allowed(w, h, self.H, people)
                H = self._since_before(gray, allowed)
                if H is None and (found := self._anchor(gray, allowed)):
                    H = found[0]
                if H is not None:
                    self.H, self.rough, self._settled = H, False, False
                    self._unsure_until = t + 5
                elif not self.rough:
                    self._settled = False  # sauber verfolgte Fahrt, nichts zum Bestätigen gefunden: weiter wie verfolgt
            if self.rough and t - self._rough_at > CONFIRM:
                self._lose(gray)
                return None
        elif not self.moving:
            allowed = None
            if t - self._anchored > ANCHOR_EVERY:
                # Abgleich mit der Karte gegen schleichende Fehler. Nur übernehmen, wenn er deutlich ist oder nah dran.
                self._anchored = t
                allowed = self._allowed(w, h, self.H, people)
                found = self._anchor(gray, allowed)
                if found:
                    shift = np.abs(np.array(transform([[(0.5, 0.5)]], found[0])[0][0]) - transform([[(0.5, 0.5)]], self.H)[0][0]).max()
                    if shift < 0.03 or found[1] >= 25:
                        self.H = found[0]
                # Diese Stellung kennt die Karte schlecht (neuer Blickwinkel, Nachtbild): dazulernen, sobald die Kamera hier
                # ein paar Sekunden sicher steht. So findet Ophanim die Zone auch nach einer Fahrt hierher wieder.
                if (not found or t - self._learned > LEARN_EVERY) and t - self._still_since > 2 and t - self._learned > 5:
                    self._learned = t
                    self._learn(gray, allowed)
            if self._before is None or t - self._before[3] > 1.0:
                # Vergleichsbild für nach der nächsten Fahrt, jede Sekunde erneuert.
                self._remember(gray, allowed if allowed is not None else self._allowed(w, h, self.H, people), t)
        self.state = "moving" if self.moving or self.rough else "ok"
        # Für den Rand der Zone: wie schnell es gerade geht, und ein Zuschlag, solange die Lage frisch aus der Karte kommt.
        self.blur_speed = self.speed + (20.0 if t < self._unsure_until else 0.0)
        self.last_H = self.H
        if self._pts is None or len(self._pts) < 100:
            fresh = self._features(gray, self._allowed(w, h, self.H, people))
            if fresh is not None:
                self._pts = fresh if self._pts is None else np.concatenate([self._pts, fresh])[:400]
        self._prev = gray
        return transform(self.zones, self.H)

    def _track(self, gray: np.ndarray, t: float) -> bool:
        prev, pts = self._prev, self._pts
        if prev is None or prev.shape != gray.shape or pts is None or len(pts) < MIN_TRACK:
            return False
        crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.03)
        nxt, st, _e = cv2.calcOpticalFlowPyrLK(prev, gray, pts.reshape(-1, 1, 2), None, winSize=(21, 21), maxLevel=3, criteria=crit)
        if nxt is None:
            return False
        back, st2, _e = cv2.calcOpticalFlowPyrLK(gray, prev, nxt, None, winSize=(21, 21), maxLevel=3, criteria=crit)
        nxt, back = nxt.reshape(-1, 2), back.reshape(-1, 2)
        good = (st.ravel() == 1) & (st2.ravel() == 1) & (np.linalg.norm(back - pts, axis=1) < 1.0)
        if good.sum() < MIN_TRACK:
            return False
        # Von Bild zu Bild genügt Verschieben, Drehen und Zoomen. Weniger Freiheit als eine volle Homographie, deshalb
        # weniger Zittern, gerade in kargen, verrauschten Bildern. Die Perspektive kommt über die Karte dazu.
        A, inl = cv2.estimateAffinePartial2D(pts[good], nxt[good], method=cv2.RANSAC, ransacReprojThreshold=2.0)
        if A is None or inl is None:
            return False
        Hs = np.vstack([A, [0, 0, 1]])
        inl = inl.ravel().astype(bool)
        if inl.sum() < MIN_TRACK - 2 or inl.mean() < 0.5:
            return False
        h, w = gray.shape
        corners = np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float64).reshape(-1, 1, 2)
        disp = float(np.abs(cv2.perspectiveTransform(corners, Hs) - corners).max())
        S = _scale(w, h)
        if disp < STILL_PX:
            Hs = np.eye(3)  # Rauschen, kein Schwenk. Sonst wandert die Zone im Stillstand langsam weg.
            self._still(t)
        else:
            self._move(t, disp)
        Hn = np.linalg.inv(S) @ Hs @ S @ self.H
        if not sane(Hn):
            return False
        self.H = Hn
        keep = nxt[good][inl]
        inside = (keep[:, 0] >= 0) & (keep[:, 0] < w) & (keep[:, 1] >= 0) & (keep[:, 1] < h)
        self._pts = keep[inside].astype(np.float32)
        return True

    def _still(self, t: float) -> None:
        if self.moving:
            self._still_since, self._settled = t, True
        self.moving, self.speed = False, 0.0

    def _move(self, t: float, disp: float) -> None:
        self.moving, self.speed, self._still_since = True, disp, t

    def _edges(self, gray: np.ndarray, allowed: np.ndarray) -> np.ndarray:
        g = cv2.resize(gray, PC_SIZE, interpolation=cv2.INTER_AREA).astype(np.float32)
        mag = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))
        return mag * (cv2.resize(allowed, PC_SIZE, interpolation=cv2.INTER_NEAREST) > 0)

    def _phase(self, gray: np.ndarray, people, t: float) -> bool:
        """Nach einem Aussetzer: Verschiebung des ganzen Bildes über die Phasenkorrelation der Kanten.
        Eindeutig ohne Verschiebung: Licht oder Infrarot, die Kamera steht. Sonst eine Fahrt, die Lage ist dann nur grob.
        Zwischen einem scharfen und einem verwischten Bild ist das Ergebnis unsicher, deshalb wird es später bestätigt."""
        prev = self._prev
        if prev is None or prev.shape != gray.shape:
            return False
        h, w = gray.shape
        allowed = self._allowed(w, h, self.H, people)
        (dx, dy), resp = cv2.phaseCorrelate(self._edges(prev, allowed), self._edges(gray, allowed), self._hann)
        dx, dy = dx * w / PC_SIZE[0], dy * h / PC_SIZE[1]
        moved = max(abs(dx), abs(dy))
        if moved < 1.0 and resp >= PC_STILL:
            self._still(t)
            return True
        if resp < PC_MOVE or moved > w / 3:
            return False
        S = _scale(w, h)
        Hn = np.linalg.inv(S) @ np.array([[1, 0, dx], [0, 1, dy], [0, 0, 1]], np.float64) @ S @ self.H
        if not sane(Hn):
            return False
        self.H, self.rough, self._rough_at = Hn, True, t
        self._move(t, max(moved, 8.0))  # grob: breiter Rand
        return True
