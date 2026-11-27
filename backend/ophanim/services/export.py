"""Exporte: schneidet Aufnahmen zu einer MP4-Datei mit Prüfsumme zusammen."""

import asyncio
import hashlib
import logging
from pathlib import Path

from sqlalchemy import select

from .. import audit
from .. import i18n
from ..config import settings
from ..db import session
from ..i18n import _
from ..models import Export, Segment
from .bus import bus
from .media import run_ffmpeg

log = logging.getLogger("ophanim.export")


def segments(db, cam_id: int, start: float, end: float) -> list[Segment]:
    for stream in ("main", "sub"):
        rows = db.scalars(
            select(Segment).where(Segment.camera_id == cam_id, Segment.stream == stream, Segment.end > start, Segment.start < end)
            .order_by(Segment.start)
        ).all()
        if rows:
            return list(rows)
    return []


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


class ExportWorker:
    def __init__(self):
        self.queue: asyncio.Queue[int] = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        with session() as db:
            for e in db.scalars(select(Export).where(Export.status.in_(("queued", "running")))):
                self.queue.put_nowait(e.id)
        self._task = i18n.detached(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        while True:
            eid = await self.queue.get()
            try:
                await self._export(eid)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("Export %s: %s", eid, e)
                self._finish(eid, "failed", _("The export failed. See the server log for details."))

    def _finish(self, eid: int, status: str, error: str = "", **kw) -> None:
        with session() as db:
            e = db.get(Export, eid)
            if not e:
                return
            e.status, e.error = status, error
            for k, v in kw.items():
                setattr(e, k, v)
            audit.log("system", "", f"export_{status}", e.camera_name, f"Export {eid} {kw.get('sha256', error)}")
            bus.publish({"type": "export", "id": eid, "status": status, "user_id": e.requested_by})

    async def _export(self, eid: int) -> None:
        with session() as db:
            e = db.get(Export, eid)
            if not e or e.status not in ("queued", "running"):
                return
            e.status = "running"
            segs = segments(db, e.camera_id, e.start, e.end) if e.camera_id else []
            start, end, convert, audio = e.start, e.end, e.convert, e.audio
        if not segs:
            return self._finish(eid, "failed", _("There are no recordings in this period."))
        lines = ["ffconcat version 1.0"]
        for s in segs:
            p = settings.recordings_dir / s.path
            if not p.exists():
                continue
            lines.append(f"file '{p.as_posix()}'")
            if s.start < start:
                lines.append(f"inpoint {start - s.start:.3f}")
            if s.end > end:
                lines.append(f"outpoint {end - s.start:.3f}")
        listing = settings.cache_dir / f"export-{eid}.txt"
        listing.write_text("\n".join(lines), encoding="utf-8")
        rel = f"export-{eid}.mp4"
        out = settings.exports_dir / rel
        args = ["-f", "concat", "-safe", "0", "-i", str(listing), "-map", "0:v:0"]
        if audio and all(s.has_audio for s in segs):
            args += ["-map", "0:a:0?", "-c:a", "copy"]
        if convert:
            args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p"]
        else:
            args += ["-c:v", "copy"] + (["-tag:v", "hvc1"] if segs[0].codec == "h265" else [])
        code, _out, err = await run_ffmpeg(*args, "-movflags", "+faststart", str(out), timeout=4 * 3600)
        listing.unlink(missing_ok=True)
        if code or not out.exists():
            out.unlink(missing_ok=True)
            log.error("Export %s failed: %s", eid, err.strip()[-400:])
            return self._finish(eid, "failed", _("The file could not be created. See the server log for details."))
        digest = await asyncio.to_thread(file_hash, out)
        self._finish(eid, "done", path=rel, size=out.stat().st_size, sha256=digest)
