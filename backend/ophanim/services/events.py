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
from .media import decode_image

log = logging.getLogger("ophanim.events")
COOLDOWN = 8.0  # Sekunden ohne Meldung, bis ein Ereignis endet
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


def event_dict(e: Event) -> dict:
    return {
        "id": e.id, "camera_id": e.camera_id, "label": e.label, "sources": e.sources, "start": e.start, "end": e.end,
        "score": round(e.score, 2), "zone": e.zone, "box": e.box, "has_snapshot": bool(e.snapshot),
        "reviewed_by": e.reviewed_by, "locked": e.locked, "note": e.note,
    }


class EventManager:
    def __init__(self):
        self.active: dict[tuple[int, str], Active] = {}
        self._busy: set[tuple[int, str]] = set()
        self._task: asyncio.Task | None = None
        self._jobs: set[asyncio.Task] = set()
        self.on_start = None  # async (event_id)
        self.grab = None  # async (camera_id) -> bytes | None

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
            e = Event(camera_id=cam_id, label=label, sources=[source], start=now(), score=score, box=box, zone=zone, note=note)
            db.add(e)
            db.flush()
            return e.id

    async def _begin(self, key, source, score, box, zone, frame, held=False) -> None:
        cam_id, label = key
        try:
            eid = await asyncio.to_thread(self._insert, cam_id, label, source, score, box, zone)
            a = Active(eid, cam_id, label, now(), now(), score, {source}, {source} if held else set())
            self.active[key] = a
            if frame is not None:
                await asyncio.to_thread(self._update, a, score, box, zone, frame)
            else:
                await self._fetch_snapshot(a)
            self._announce(eid)
        except Exception:
            log.exception("Event could not be created")
        finally:
            self._busy.discard(key)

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
            img = await asyncio.to_thread(decode_image, data)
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
