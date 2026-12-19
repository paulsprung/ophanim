"""Aufbewahrung: löscht Aufnahmen und Ereignisse nach Frist, schützt gesicherte Ereignisse, hält die Platte frei."""

import asyncio
import logging
import time

import psutil
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import appsettings, audit
from ..config import settings
from ..db import now, session
from ..i18n import _
from ..models import AuditEntry, AuthSession, Camera, Event, Export, Invite, Segment

log = logging.getLogger("ophanim.retention")
EVENT_GRACE = 600  # bei reiner Ereignis-Aufnahme so lange alles behalten, damit der Vorlauf da ist


def _merge(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _covered(seg: Segment, spans: list[tuple[float, float]]) -> bool:
    lo, hi = 0, len(spans)
    while lo < hi:
        mid = (lo + hi) // 2
        if spans[mid][1] < seg.start:
            lo = mid + 1
        else:
            hi = mid
    return lo < len(spans) and spans[lo][0] <= seg.end


def _span(cam: Camera, s: float, e: float | None, pre: int | None, post: int | None) -> tuple[float, float]:
    # Vor- und Nachlauf stehen seit dem Entstehen am Ereignis. Eine spätere Änderung an der Kamera verkürzt vergangene
    # Ereignisse nie, sie verlängert sie höchstens. Ältere Ereignisse ohne eigene Werte nehmen die der Kamera.
    return s - max(pre or 0, cam.pre_seconds), (e or now()) + max(post or 0, cam.post_seconds)


def _spans(db: Session, cam: Camera, since: float, locked_only: bool) -> list[tuple[float, float]]:
    q = select(Event.start, Event.end, Event.pre_seconds, Event.post_seconds).where(Event.camera_id == cam.id)
    q = q.where(Event.locked.is_(True)) if locked_only else q.where(Event.start >= since - 1200)
    return _merge([_span(cam, *row) for row in db.execute(q)])


def pinned_seconds(db: Session, cam: Camera, user_id: int, extra: Event | None = None) -> float:
    """Wie viele Sekunden Aufnahme die Sicherungen eines Benutzers an dieser Kamera vor dem Löschen bewahren, mit Vor- und
    Nachlauf, so wie apply_camera rechnet. extra: ein Ereignis, das dazukäme."""
    q = select(Event.start, Event.end, Event.pre_seconds, Event.post_seconds).where(
        Event.camera_id == cam.id, Event.locked.is_(True), Event.locked_by_id == user_id, Event.locked_by_rule.is_(False))
    rows = [tuple(r) for r in db.execute(q)]
    if extra is not None:
        rows.append((extra.start, extra.end, extra.pre_seconds, extra.post_seconds))
    return sum(b - a for a, b in _merge([_span(cam, *r) for r in rows]))


def delete_event(db: Session, cam: Camera, e: Event, recording: bool) -> tuple[int, int]:
    """Löscht ein Ereignis auf Wunsch eines Administrators, mit recording=True auch die Aufnahme dazu: alle Stücke, die
    sein Zeitraum samt Vor- und Nachlauf berührt, außer denen, die ein anderes Ereignis dieser Kamera noch braucht.
    Gibt Anzahl und Größe der gelöschten Stücke zurück."""
    gone: list[Segment] = []
    if recording:
        a, b = _span(cam, e.start, e.end, e.pre_seconds, e.post_seconds)
        q = select(Event.start, Event.end, Event.pre_seconds, Event.post_seconds).where(
            Event.camera_id == cam.id, Event.id != e.id, Event.start < b + 3600, (Event.end.is_(None)) | (Event.end > a - 3600))
        others = _merge([_span(cam, *row) for row in db.execute(q)])
        segs = db.scalars(select(Segment).where(Segment.camera_id == cam.id, Segment.end > a, Segment.start < b)).all()
        gone = [s for s in segs if not _covered(s, others)]
    size = sum(s.size for s in gone)
    _drop(db, gone)
    if e.snapshot:
        (settings.snapshots_dir / e.snapshot).unlink(missing_ok=True)
    db.delete(e)
    return len(gone), size


def _drop(db: Session, segs: list[Segment]) -> int:
    freed = 0
    for seg in segs:
        (settings.recordings_dir / seg.path).unlink(missing_ok=True)
        freed += seg.size
    ids = [s.id for s in segs]
    for i in range(0, len(ids), 500):
        db.execute(delete(Segment).where(Segment.id.in_(ids[i:i + 500])))
    return freed


def apply_camera(cam_id: int) -> int:
    with session() as db:
        cam = db.get(Camera, cam_id)
        if not cam:
            return 0
        t = now()
        keep = t - cam.retention_hours * 3600 if cam.record_mode == "continuous" else t - EVENT_GRACE
        keep_ev = t - max(cam.event_retention_hours * 3600, EVENT_GRACE)
        locked = _spans(db, cam, 0, True)
        events = _spans(db, cam, keep_ev, False)
        old = db.scalars(select(Segment).where(Segment.camera_id == cam_id, Segment.end < keep).order_by(Segment.start).limit(5000)).all()
        gone = [s for s in old if not _covered(s, locked) and not (s.end >= keep_ev and _covered(s, events))]
        _drop(db, gone)
        ev_limit = t - max(cam.retention_hours if cam.record_mode == "continuous" else 0, cam.event_retention_hours) * 3600
        for e in db.scalars(select(Event).where(Event.camera_id == cam_id, Event.locked.is_(False), Event.start < ev_limit).limit(2000)):
            if e.snapshot:
                (settings.snapshots_dir / e.snapshot).unlink(missing_ok=True)
            db.delete(e)
        return len(gone)


def free_space() -> int:
    """Bei voller Platte die ältesten ungeschützten Aufnahmen vor Ablauf ihrer Frist löschen."""
    limit = appsettings.get("max_disk_percent")
    total = 0
    for _i in range(50):
        if psutil.disk_usage(str(settings.media_dir)).percent <= limit:
            break
        with session() as db:
            cams = {c.id: _spans(db, c, 0, True) for c in db.scalars(select(Camera))}
            # Wer am meisten belegt, gibt zuerst ab. Sonst könnte eine Kamera mit riesiger Bitrate die Aufnahmen der anderen verdrängen.
            biggest = db.execute(select(Segment.camera_id).group_by(Segment.camera_id).order_by(func.sum(Segment.size).desc())).scalars().all()
            batch = []
            for cid in biggest:
                batch = db.scalars(select(Segment).where(Segment.camera_id == cid).order_by(Segment.start).limit(2000)).all()
                if any(not _covered(x, cams.get(cid, [])) for x in batch):
                    break
            gone = [s for s in batch if not _covered(s, cams.get(s.camera_id, []))][:200]
            if not gone:
                break
            _drop(db, gone)
            total += len(gone)
    return total


def housekeeping() -> None:
    t = now()
    with session() as db:
        db.execute(delete(AuthSession).where(AuthSession.created_at < t - appsettings.get("session_max_hours") * 3600))
        db.execute(delete(Invite).where(Invite.expires_at < t))
        for e in db.scalars(select(Export).where(Export.created_at < t - appsettings.get("export_days") * 86400, Export.status != "running")):
            if e.path:
                (settings.exports_dir / e.path).unlink(missing_ok=True)
            db.delete(e)
        db.execute(delete(AuditEntry).where(AuditEntry.ts < t - appsettings.get("audit_days") * 86400))
    for f in settings.cache_dir.iterdir():
        if f.is_file() and f.stat().st_mtime < time.time() - 3600:
            f.unlink(missing_ok=True)
    # Reste von Streams, die nicht mehr aufgenommen werden.
    for f in settings.spool_dir.glob("*/*.mp4"):
        if f.stat().st_mtime < time.time() - 3600:
            f.unlink(missing_ok=True)
    for d in settings.recordings_dir.glob("*/*/*"):
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()


def run_once() -> None:
    with session() as db:
        ids = list(db.scalars(select(Camera.id)))
    for cid in ids:
        apply_camera(cid)
    freed = free_space()
    if freed:
        log.warning("Disk almost full: deleted %s segments early", freed)
        audit.log("system", "", "disk_pressure", detail=_("{count} segments deleted before their retention period ended", count=freed))
    housekeeping()


async def loop() -> None:
    while True:
        try:
            await asyncio.to_thread(run_once)
        except Exception:
            log.exception("Retention")
        await asyncio.sleep(120)
