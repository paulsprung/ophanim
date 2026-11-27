"""Aufnahme: kopiert die Streams ohne Neukodierung in kurze, einzeln abspielbare MP4-Segmente."""

import asyncio
import contextlib
import logging
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

from .. import i18n
from ..config import settings
from ..db import now, session
from ..i18n import _
from ..models import Camera, Segment
from . import schedule
from .bus import bus
from .media import init_size, probe

log = logging.getLogger("ophanim.recorder")
SEGMENT_SECONDS = 30


def store_segment(cam_id: int, stream: str, src: Path, start: float, end: float, codec: str, audio: bool, origin: str = "live") -> int | None:
    """Verschiebt eine fertige Datei in die Ablage und trägt sie ein."""
    init = init_size(src)
    if not init or end - start < 0.2:
        src.unlink(missing_ok=True)
        return None
    day = datetime.fromtimestamp(start, UTC)
    rel = Path(str(cam_id)) / stream / day.strftime("%Y-%m-%d") / f"{day.strftime('%H%M%S')}_{int(start * 1000) % 1000:03d}{'_sd' if origin == 'sd' else ''}.mp4"
    dst = settings.recordings_dir / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    size = src.stat().st_size
    shutil.move(src, dst)
    try:
        with session() as db:
            seg = Segment(camera_id=cam_id, stream=stream, start=start, end=end, path=rel.as_posix(), size=size,
                          init_size=init, codec=codec, has_audio=audio, origin=origin)
            db.add(seg)
            db.flush()
            return seg.id
    except Exception:
        # Ohne Eintrag wäre die Datei unsichtbar und würde nie aufgeräumt. Zurück in die Warteschlange damit.
        with contextlib.suppress(OSError):
            shutil.move(dst, src)
        raise


class Recorder:
    """Ein Aufnahmeprozess für einen Stream einer Kamera."""

    def __init__(self, cam: Camera, stream: str, url: str):
        self.cam_id, self.stream, self.url = cam.id, stream, url
        self.audio = cam.record_audio
        self.schedule = list(cam.record_schedule or [])
        self.state = "starting"  # starting | recording | paused | error
        self.error = ""
        self.last_segment: float = 0
        self.probe: dict | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._task = i18n.detached(self._run())

    async def stop(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task

    def _set(self, state: str, error: str = "") -> None:
        if state != self.state:
            bus.publish({"type": "recorder", "camera_id": self.cam_id, "stream": self.stream, "state": state})
        self.state, self.error = state, error

    async def _run(self) -> None:
        delay = 2
        while True:
            if not schedule.active(self.schedule, now()):
                self._set("paused")
                await asyncio.sleep(15)
                continue
            begun = now()
            try:
                self.probe = await probe(self.url)
                if not self.probe:
                    raise RuntimeError(_("No image from the camera"))
                await self._record()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._set("error", str(e))
                log.warning("Camera %s (%s): %s", self.cam_id, self.stream, e)
            delay = 2 if now() - begun > 120 else min(delay * 2, 60)
            await asyncio.sleep(delay)

    async def _record(self) -> None:
        spool = settings.spool_dir / f"{self.cam_id}_{self.stream}"
        spool.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self._recover, spool)
        p = self.probe
        has_audio = bool(self.audio and p["audio"])
        args = ["-rtsp_transport", "tcp", "-timeout", "15000000", "-i", self.url, "-map", "0:v:0", "-c:v", "copy"]
        if p["codec"] == "h265":
            args += ["-tag:v", "hvc1"]  # sonst spielt Safari die Datei nicht ab
        if has_audio:
            args += ["-map", "0:a:0", "-c:a", "copy" if p["audio"] == "aac" else "aac"]
        args += [
            "-f", "segment", "-segment_time", str(SEGMENT_SECONDS), "-segment_atclocktime", "1", "-reset_timestamps", "1",
            "-strftime", "1", "-segment_format", "mp4",
            "-segment_format_options", "movflags=frag_keyframe+empty_moov+default_base_moof",
            "-segment_list", "pipe:1", "-segment_list_type", "csv",
            str(spool / "%Y%m%dT%H%M%S.mp4"),
        ]
        env = {**os.environ, "TZ": "UTC0"}
        self._proc = proc = await asyncio.create_subprocess_exec(
            settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", *args,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
        )
        err_task = asyncio.create_task(proc.stderr.read())
        self._set("recording")
        last = began = now()
        prev_end = 0.0
        try:
            while True:
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), 15)
                except TimeoutError:
                    if now() - last > SEGMENT_SECONDS * 4:
                        raise RuntimeError(_("The stream stopped sending data")) from None
                    if not schedule.active(self.schedule, now()):
                        return
                    continue
                if not line:
                    break
                parts = line.decode(errors="replace").strip().split(",")
                if len(parts) < 3:
                    continue
                path = spool / Path(parts[0]).name
                duration = float(parts[2]) - float(parts[1])
                # Die Zeile erscheint, sobald das nächste Schlüsselbild da ist, also genau am Ende des Segments.
                last = now()
                start = last - duration
                # Manche Kameras lassen ihre Zeitstempel springen (Reolink im SD-Stream). Dann käme ein Stück heraus,
                # das Stunden vor dem Start der Aufnahme beginnt. Früher als das vorige Stück oder der Start geht nicht.
                floor = prev_end or began
                if duration <= 0 or start < floor - 1.5:
                    start = floor
                # Kleine Schwankungen ausgleichen, damit aufeinanderfolgende Segmente lückenlos anschließen.
                if abs(start - prev_end) < 1.5:
                    start = prev_end
                prev_end = max(start + 0.2, min(start + duration, last))
                seg = await asyncio.to_thread(store_segment, self.cam_id, self.stream, path, start, prev_end, p["codec"], has_audio)
                if seg:
                    self.last_segment = last
                if not schedule.active(self.schedule, now()):
                    return
            err = (await err_task).decode(errors="replace").strip().splitlines()
            raise RuntimeError(err[-1][-200:] if err else _("Recording interrupted"))
        finally:
            if proc.returncode is None:
                # Sauber beenden, damit das laufende Segment vollständig ist.
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(proc.wait(), 4)
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
            err_task.cancel()
            await asyncio.to_thread(self._recover, spool)

    def _recover(self, spool: Path) -> None:
        """Übernimmt Reste aus einem Absturz oder Neustart."""
        for f in spool.glob("*.mp4"):
            try:
                start = datetime.strptime(f.stem, "%Y%m%dT%H%M%S").replace(tzinfo=UTC).timestamp()
                end = min(f.stat().st_mtime, start + SEGMENT_SECONDS * 3)
                codec = self.probe["codec"] if self.probe else "h264"
                store_segment(self.cam_id, self.stream, f, start, end, codec, bool(self.audio and self.probe and self.probe["audio"]))
            except (ValueError, OSError) as e:
                log.warning("Leftover %s not taken over: %s", f.name, e)
