"""Führt Meldungen aus Kamera-KI und Server-KI zu Ereignissen zusammen.

Alle Methoden laufen im Event-Loop, Meldungen aus Threads kommen über call_soon_threadsafe."""

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .. import i18n
from ..config import settings
from ..db import now, session
from ..models import Event
from .bus import bus
from .media import decode_untrusted

log = logging.getLogger("ophanim.events")
COOLDOWN = 8.0  # Sekunden ohne Meldung, bis ein Ereignis endet
# Gesichtserkennung: so lange nach dem Beginn eines Personen-Ereignisses wird versucht, ein Gesicht zu erkennen.
# Wer erst später zur Kamera schaut, wird so noch erfasst. Die Abstände in Sekunden zwischen den Versuchen:
FACE_TRIES = (0.0, 1.5, 2.0, 3.0, 4.0)
MAX_DURATION = 600.0  # danach beginnt ein neues, sonst gäbe es endlose Ereignisse


@dataclass
class Active:
    event_id: int
    camera_id: int
    label: str
    start: float
    last_seen: float
    score: float
    sources: set[str] = field(default_factory=set)
    held: set[str] = field(default_factory=set)  # Quellen, die „an“ gemeldet haben
    has_snapshot: bool = False
    box: list[float] | None = None  # letzter Personenrahmen der Server-KI, hilft der Gesichtserkennung


def person_dict(e: Event, names: bool) -> dict | None:
    """Wer erkannt wurde. Den Namen sehen nur Administratoren, so verspricht es die Einwilligungsseite auf dem Handy.
    Alle anderen erfahren nur, dass es eine bekannte Person war."""
    if not e.person:
        return None
    return {"id": e.person.id, "name": e.person.name} if names else {"known": True}


def event_dict(e: Event, names: bool = False) -> dict:
    """names=True nur für Administratoren. Was über den Nachrichtenkanal geht, trägt nie einen Namen."""
    return {
        "id": e.id, "camera_id": e.camera_id, "label": e.label, "sources": e.sources, "start": e.start, "end": e.end,
        "score": round(e.score, 2), "zone": e.zone, "box": e.box, "has_snapshot": bool(e.snapshot),
        "reviewed_by": e.reviewed_by, "locked": e.locked, "note": e.note,
        "person": person_dict(e, names),
        "person_score": round(e.person_score, 2) if e.person else None,
    }


def keep_spans(db, cam_id: int) -> tuple[int | None, int | None]:
    """Vor- und Nachlauf der Kamera, wie sie beim Entstehen eines Ereignisses gelten. Sie werden am Ereignis gespeichert."""
    from ..models import Camera

    cam = db.get(Camera, cam_id)
    return (cam.pre_seconds, cam.post_seconds) if cam else (None, None)


class EventManager:
    def __init__(self):
        self.active: dict[tuple[int, str], Active] = {}
        self._busy: set[tuple[int, str]] = set()
        self._task: asyncio.Task | None = None
        self._jobs: set[asyncio.Task] = set()
        self.on_start = None  # async (event_id)
        self.grab = None  # async (camera_id) -> bytes | None
        # Gesichtserkennung, vom Manager gesetzt:
        self.faces_wanted = None  # (camera_id) -> bool, ob an dieser Kamera erkannt wird
        self.recognize = None  # async (camera_id, box) -> Match | None
        self.on_recognized = None  # async (event_id), wenn feststeht, ob jemand Bekanntes da war

    def start(self) -> None:
        with session() as db:
            # Offene Ereignisse aus einem Absturz schließen.
            for e in db.query(Event).filter(Event.end.is_(None)):
                e.end = e.start + 1
        self._task = i18n.detached(self._sweep())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        for key in list(self.active):
            await self._finish(key)

    def _spawn(self, coro) -> None:
        t = i18n.detached(coro)
        self._jobs.add(t)
        t.add_done_callback(self._jobs.discard)

    def camera_signal(self, cam_id: int, label: str, on: bool) -> None:
        """Zustandswechsel aus der Kamera."""
        key = (cam_id, label)
        a = self.active.get(key)
        if not on:
            if a:
                a.held.discard("camera")
                a.last_seen = now()
            return
        if a:
            a.held.add("camera")
            a.sources.add("camera")
            a.last_seen = now()
        elif key not in self._busy:
            self._busy.add(key)
            self._spawn(self._begin(key, "camera", 0.0, None, "", None, held=True))

    def detection(self, cam_id: int, label: str, score: float, box, zone: str, frame: np.ndarray | None) -> None:
        """Einzelner Treffer der Server-KI."""
        key = (cam_id, label)
        a = self.active.get(key)
        if a is None:
            if key not in self._busy:
                self._busy.add(key)
                self._spawn(self._begin(key, "server", score, box, zone, frame))
            return
        a.last_seen = now()
        if box is not None:
            a.box = [float(v) for v in box]
        new_source = "server" not in a.sources
        a.sources.add("server")
        if frame is not None and (score > a.score + 0.08 or new_source):
            a.score = max(a.score, score)
            a.has_snapshot = True
            self._spawn(asyncio.to_thread(self._update, a, score, box, zone, frame))

    async def manual(self, cam_id: int, label: str, note: str) -> int:
        key = (cam_id, label)
        eid = await asyncio.to_thread(self._insert, cam_id, label, "manual", 1.0, None, "", note)
        a = Active(eid, cam_id, label, now(), now(), 1.0, {"manual"})
        self.active.setdefault(key, a)
        self._announce(eid)
        self._spawn(self._fetch_snapshot(a))
        return eid

    def _insert(self, cam_id, label, source, score, box, zone, note="") -> int:
        with session() as db:
            pre, post = keep_spans(db, cam_id)
            e = Event(camera_id=cam_id, label=label, sources=[source], start=now(), score=score, box=box, zone=zone, note=note,
                      pre_seconds=pre, post_seconds=post)
            db.add(e)
            db.flush()
            return e.id

    async def _begin(self, key, source, score, box, zone, frame, held=False) -> None:
        cam_id, label = key
        try:
            eid = await asyncio.to_thread(self._insert, cam_id, label, source, score, box, zone)
            a = Active(eid, cam_id, label, now(), now(), score, {source}, {source} if held else set())
            a.box = [float(v) for v in box] if box is not None else None
            self.active[key] = a
            if frame is not None:
                await asyncio.to_thread(self._update, a, score, box, zone, frame)
            else:
                await self._fetch_snapshot(a)
            self._announce(eid)
            if label == "person":
                self._spawn(self._recognize(a))
        except Exception:
            log.exception("Event could not be created")
        finally:
            self._busy.discard(key)

    async def _recognize(self, a: Active) -> None:
        """Versucht mehrmals, die Person zu erkennen, solange das Ereignis läuft. Meldet danach das Ergebnis den Alarmregeln."""
        found = None
        try:
            if self.faces_wanted and self.recognize and self.faces_wanted(a.camera_id):
                for pause in FACE_TRIES:
                    await asyncio.sleep(pause)
                    if self.active.get((a.camera_id, a.label)) is not a:
                        break
                    found = await self.recognize(a.camera_id, a.box)
                    if found:
                        break
            if found:
                data = await asyncio.to_thread(self._identified, a, found)
                if data:
                    bus.publish({"type": "event_update", "camera_id": a.camera_id, "event": data})
        except Exception:
            log.exception("Face recognition for event %s", a.event_id)
        # Auch ohne Treffer: Regeln für "nur unbekannte Personen" warten genau auf diesen Moment.
        if self.on_recognized:
            self._spawn(self.on_recognized(a.event_id))

    def _identified(self, a: Active, found) -> dict | None:
        from .. import audit
        from ..models import Camera, Person

        with session() as db:
            e, p = db.get(Event, a.event_id), db.get(Person, found.person_id)
            if not e or not p:
                return None
            cam = db.get(Camera, a.camera_id)
            e.person_id, e.person_score = p.id, found.score
            p.last_seen, p.last_camera = now(), cam.name if cam else ""
            db.flush()
            data = event_dict(e)
            pid, cam_name = p.id, p.last_camera
        # Nur die Nummer der Person: Das Protokoll lesen auch Prüfer und die KI, und es überdauert den Widerruf.
        audit.log("system", "", "face_recognized", cam_name, i18n._("person #{pid}, event {id}, {score} % match", pid=pid, id=a.event_id,
                                                                     score=round(found.score * 100)))
        return data

    def _announce(self, eid: int) -> None:
        with session() as db:
            e = db.get(Event, eid)
            if not e:
                return
            bus.publish({"type": "event_start", "camera_id": e.camera_id, "event": event_dict(e)})
        if self.on_start:
            self._spawn(self.on_start(eid))

    async def _fetch_snapshot(self, a: Active) -> None:
        if not self.grab or a.has_snapshot or a.label == "offline":
            return
        data = await self.grab(a.camera_id)
        if data and not a.has_snapshot:
            img = await decode_untrusted(data)
            if img is not None:
                a.has_snapshot = True
                await asyncio.to_thread(self._update, a, a.score, None, None, img)

    def _update(self, a: Active, score, box, zone, frame: np.ndarray) -> None:
        h, w = frame.shape[:2]
        if w > 1280:
            frame = cv2.resize(frame, (1280, int(h * 1280 / w)), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        rel = f"{a.camera_id}/{a.event_id}.jpg"
        path: Path = settings.snapshots_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if ok:
            path.write_bytes(jpg.tobytes())
        with session() as db:
            e = db.get(Event, a.event_id)
            if not e:
                return
            e.snapshot = rel if ok else e.snapshot
            e.sources = sorted(a.sources)
            e.score = max(e.score, score)
            if box is not None:
                e.box = [round(float(v), 4) for v in box]
            if zone:
                e.zone = zone

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(1)
            t = now()
            for key, a in list(self.active.items()):
                idle = not a.held and t - a.last_seen > COOLDOWN
                if idle or t - a.start > MAX_DURATION:
                    await self._finish(key)

    async def _finish(self, key) -> None:
        a = self.active.pop(key, None)
        if not a:
            return

        def close():
            with session() as db:
                e = db.get(Event, a.event_id)
                if e:
                    e.end = max(a.last_seen, e.start + 1) if not a.held else now()
                    e.sources = sorted(a.sources)
                    return event_dict(e)

        try:
            data = await asyncio.to_thread(close)
        except Exception:
            log.exception("Event could not be finished")
            return
        if data:
            bus.publish({"type": "event_end", "camera_id": a.camera_id, "event": data})
