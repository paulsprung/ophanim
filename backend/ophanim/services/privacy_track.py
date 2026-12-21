"""Privatzonen auf schwenkbaren Kameras: Die Zone bleibt am Fenster, auch während die Kamera fährt oder zoomt.

Die Zone ist in dem Bild gezeichnet, das die Kamera beim Speichern zeigte (Bezugsbild). Ein Tracker folgt der Kamera
Bild für Bild: Er verfolgt markante Punkte im Raum (optischer Fluss) und schätzt daraus, wie sich das Bild verschoben,
gedreht oder vergrößert hat. Bei einer Kamera, die sich um sich selbst dreht und zoomt, ist das eine Homographie.
Punkte in der Zone zählen nicht, denn draußen bewegt sich die Welt unabhängig von der Kamera. Punkte auf Personen auch nicht.

Damit sich kleine Fehler nicht aufsummieren und die Zone nach einem Neustart wiedergefunden wird, gibt es eine Merkmalskarte:
ORB-Merkmale des Raums mit ihrer Lage im Bezugsbild. Gespeichert werden nur diese Merkmale, kein Bild und nichts aus der Zone.
Im Nachtbild sieht der Raum anders aus, deshalb lernt die Karte weitere Merkmale dazu, solange die Verfolgung sicher ist.

Weiß der Tracker nicht, wo die Zone ist, gibt er None zurück, und das ganze Bild wird weichgezeichnet."""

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
STILL_PX = 0.25  # weniger Verschiebung (in Pixeln bei SIZE) gilt als Stillstand
HOLD_STILL = 2.0  # so lange darf die Verfolgung aussetzen, wenn die Kamera vorher stillstand (Infrarot, jemand vor der Linse)
ANCHOR_EVERY = 3.0  # Sekunden zwischen zwei Abgleichen mit der Karte im Stillstand
LEARN_EVERY = 60.0
MAX_SETS = 6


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
                if str(d["zhash"]) != self.zhash:
                    return False
                self.pts, self.desc, self.sets = d["pts"].astype(np.float32), d["desc"].astype(np.uint8), d["sets"].astype(np.int16)
            return len(self.pts) >= MIN_ANCHOR and self.desc.shape[1:] == (32,) and len(self.desc) == len(self.pts) == len(self.sets)
        except (OSError, KeyError, ValueError):
            return False

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp.npz")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            np.savez(f, zhash=np.array(self.zhash), pts=self.pts, desc=self.desc, sets=self.sets)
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

    def __init__(self, zones, fmap: Map):
        self.zones, self.map = zones, fmap
        self.H: np.ndarray | None = None  # Bezugsbild -> aktuelles Bild, normiert
        self.last_H: np.ndarray | None = None
        self.state = "searching"
        self.moving = False
        self.speed = 0.0  # Pixel pro Bild bei SIZE, für den Rand der Zone während der Fahrt
        self._prev: np.ndarray | None = None
        self._pts: np.ndarray | None = None
        self._still_since: float | None = None  # gesetzt beim ersten Bild
        self._fail_since = 0.0
        self._anchored = 0.0
        self._learned: float | None = None
        self._orb = cv2.ORB_create(nfeatures=1200, fastThreshold=12)
        self._matcher = cv2.BFMatcher(cv2.NORM_HAMMING)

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

    def _anchor(self, gray: np.ndarray, allowed: np.ndarray) -> tuple[np.ndarray, int] | None:
        """Lage aus der Merkmalskarte bestimmen. Gibt die Homographie (normiert) und die Zahl der Treffer zurück."""
        with self.map.lock:
            ref_pts, ref_desc = self.map.pts, self.map.desc
        if len(ref_desc) < MIN_ANCHOR:
            return None
        kp, desc = self._orb.detectAndCompute(gray, allowed)
        if desc is None or len(kp) < MIN_ANCHOR:
            return None
        pairs = self._matcher.knnMatch(desc, ref_desc, k=2)
        good = [m for m in (p for p in pairs if len(p) == 2) if m[0].distance < 0.75 * m[1].distance and m[0].distance < 64]
        if len(good) < MIN_ANCHOR:
            return None
        h, w = gray.shape
        src = np.array([ref_pts[m[0].trainIdx] for m in good], np.float64) * (w, h)
        dst = np.array([kp[m[0].queryIdx].pt for m in good], np.float64)
        Hp, inl = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
        if Hp is None or inl is None:
            return None
        n = int(inl.sum())
        if n < MIN_ANCHOR or n < 0.25 * len(good):
            return None
        S = _scale(w, h)
        H = np.linalg.inv(S) @ Hp @ S
        return (H, n) if sane(H) else None

    def _learn(self, gray: np.ndarray, allowed: np.ndarray) -> None:
        """Merkmale dazulernen, wenn die Karte das aktuelle Bild schlecht kennt (Nachtbild, umgestellter Raum)."""
        kp, desc = self._orb.detectAndCompute(gray, allowed)
        if desc is None or len(kp) < 40:
            return
        found = self._anchor(gray, allowed)
        if found and found[1] >= 0.35 * len(kp):
            return
        h, w = gray.shape
        cur = np.array([k.pt for k in kp], np.float64).reshape(-1, 1, 2) / (w, h)
        ref = cv2.perspectiveTransform(cur, np.linalg.inv(self.H)).reshape(-1, 2)
        inside = np.all((ref > -0.5) & (ref < 1.5), axis=1)
        self.map.add(ref[inside], desc[inside])

    # ---------------- Schritt

    def step(self, gray: np.ndarray, people=(), t: float | None = None) -> list[list[tuple[float, float]]] | None:
        t = time.time() if t is None else t
        if self._still_since is None:
            self._still_since = self._learned = t
        h, w = gray.shape
        if self.map.empty:
            # Erstes Bild nach dem Speichern der Zone: Es ist das Bezugsbild. Merkmale des Raums merken.
            self.H = np.eye(3)
            kp, desc = self._orb.detectAndCompute(gray, self._allowed(w, h, self.H, people))
            if desc is not None and len(kp) >= MIN_ANCHOR:
                self.map.seed(np.array([k.pt for k in kp], np.float32) / (w, h), desc)
        if self.H is None:
            found = self._anchor(gray, self._allowed(w, h, self.last_H, people))
            if not found:
                self.state = "searching"
                self._prev = gray
                return None
            self.H, self._anchored, self._pts = found[0], t, None
            self._fail_since = 0.0
        ok = self._track(gray, people, t)
        if not ok:
            self._pts = None  # neu aufsetzen, die alten Punkte passen nicht mehr
            found = self._anchor(gray, self._allowed(w, h, self.H, people))
            if found:
                self.H, self._anchored, ok = found[0], t, True
            elif t - self._still_since > HOLD_STILL and (self._fail_since == 0 or t - self._fail_since < HOLD_STILL):
                # Die Kamera stand still, und jetzt passt plötzlich nichts mehr: Licht, Infrarot oder jemand direkt vor der
                # Linse. Bewegt hat sie sich dabei nicht. Kurz die letzte Lage behalten.
                self._fail_since = self._fail_since or t
                ok = True
            else:
                self.last_H, self.H = self.H, None
                self.state, self._pts, self._prev = "searching", None, gray
                return None
        else:
            self._fail_since = 0.0
            if not self.moving and t - self._anchored > ANCHOR_EVERY:
                # Abgleich mit der Karte gegen schleichende Fehler. Nur übernehmen, wenn er stark ist oder nah dran.
                self._anchored = t
                found = self._anchor(gray, self._allowed(w, h, self.H, people))
                if found:
                    shift = np.abs(np.array(transform([[(0.5, 0.5)]], found[0])[0][0]) - transform([[(0.5, 0.5)]], self.H)[0][0]).max()
                    if shift < 0.03 or found[1] >= 40:
                        self.H = found[0]
            if not self.moving and t - self._learned > LEARN_EVERY:
                self._learned = t
                self._learn(gray, self._allowed(w, h, self.H, people))
        self.state = "moving" if self.moving else "ok"
        self.last_H = self.H
        if self._pts is None or len(self._pts) < 100:
            fresh = self._features(gray, self._allowed(w, h, self.H, people))
            if fresh is not None:
                self._pts = fresh if self._pts is None else np.concatenate([self._pts, fresh])[:400]
        self._prev = gray
        return transform(self.zones, self.H)

    def _track(self, gray: np.ndarray, people, t: float) -> bool:
        prev, pts = self._prev, self._pts
        if prev is None or prev.shape != gray.shape:
            return False
        if pts is None or len(pts) < MIN_TRACK:
            # Kaum Punkte (kahle Wand, stark gezoomt): nur weitermachen, wenn sich das Bild kaum verändert hat.
            return self._same(prev, gray)
        crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.03)
        nxt, st, _e = cv2.calcOpticalFlowPyrLK(prev, gray, pts.reshape(-1, 1, 2), None, winSize=(21, 21), maxLevel=3, criteria=crit)
        if nxt is None:
            return False
        back, st2, _e = cv2.calcOpticalFlowPyrLK(gray, prev, nxt, None, winSize=(21, 21), maxLevel=3, criteria=crit)
        nxt, back = nxt.reshape(-1, 2), back.reshape(-1, 2)
        good = (st.ravel() == 1) & (st2.ravel() == 1) & (np.linalg.norm(back - pts, axis=1) < 1.0)
        if good.sum() < MIN_TRACK:
            return False
        Hs, inl = cv2.findHomography(pts[good], nxt[good], cv2.RANSAC, 2.0)
        if Hs is None or inl is None:
            return False
        inl = inl.ravel().astype(bool)
        if inl.sum() < MIN_TRACK - 2 or inl.mean() < 0.5:
            return False
        h, w = gray.shape
        corners = np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float64).reshape(-1, 1, 2)
        disp = float(np.abs(cv2.perspectiveTransform(corners, Hs) - corners).max())
        S = _scale(w, h)
        self.speed = 0.0 if disp < STILL_PX else disp
        if disp < STILL_PX:
            Hs = np.eye(3)  # Rauschen, kein Schwenk. Sonst wandert die Zone im Stillstand langsam weg.
            if self.moving:
                self._still_since = t
            self.moving = False
        else:
            self.moving = True
            self._still_since = t
        Hn = np.linalg.inv(S) @ Hs @ S @ self.H
        if not sane(Hn):
            return False
        self.H = Hn
        keep = nxt[good][inl]
        inside = (keep[:, 0] >= 0) & (keep[:, 0] < w) & (keep[:, 1] >= 0) & (keep[:, 1] < h)
        self._pts = keep[inside].astype(np.float32)
        return True

    @staticmethod
    def _same(a: np.ndarray, b: np.ndarray) -> bool:
        return float(cv2.absdiff(cv2.resize(a, (80, 45)), cv2.resize(b, (80, 45))).mean()) < 6
