"""Livebild, Wiedergabe, Ereignisse, Exporte und Push-Anmeldung."""

import asyncio
import contextlib
import json
import logging
import math
import re
import threading
import time
from collections import defaultdict

import psutil
import websockets
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from starlette.background import BackgroundTask

from .. import appsettings, audit, permissions
from ..config import settings
from ..db import SessionLocal, now
from ..i18n import _
from ..models import Camera, Event, Export, PushSubscription, Segment, User
from ..security import Ctx, RateLimiter, alarm_limiter, ctx, feed_slots, fresh_admin, live_slots, lookup_session, needs_enrollment, talk_limiter
from ..services import notify, retention
from ..services.bus import bus
from ..services.events import event_dict, person_dict
from ..services.export import segments as export_segments
from ..services.manager import manager
from ..services.media import run_ffmpeg

router = APIRouter(prefix="/api")
log = logging.getLogger("ophanim.media")
# Aufnahmen und Vorschaubilder bleiben nie im Zwischenspeicher des Browsers liegen.
NO_STORE = {"Cache-Control": "no-store"}


def finite(*values: float) -> None:
    """NaN und Unendlich hebeln jeden Größenvergleich aus und haben in Zeitangaben nichts verloren."""
    if not all(math.isfinite(v) for v in values):
        raise HTTPException(400, _("Invalid time."))

# Ansehen wird protokolliert, aber höchstens einmal pro Zeitfenster, Sitzung und Kamera.
_seen: dict[tuple, float] = {}
_seen_lock = threading.Lock()


def _log_once(user: str, ip: str, action: str, cam: str, window: float, detail: str = "") -> None:
    key = (user, ip, action, cam, detail)
    with _seen_lock:
        t = now()
        if len(_seen) > 5000:
            for k in [k for k, v in _seen.items() if t - v > 3600]:
                del _seen[k]
        if t - _seen.get(key, 0) < window:
            return
        _seen[key] = t
    audit.log(user, ip, action, cam, detail)


# ---------------------------------------------------------------- Live


# Genau die Namen, die go2rtc kennt. Bei jedem anderen Namen nähme go2rtc stillschweigend seine Vorgabe samt Ton.
_VIDEO = {"avc1.640029", "hvc1.1.6.L153.B0"}
_AUDIO = {"mp4a.40.2", "flac", "opus"}
_DIRS = {"sendrecv", "sendonly", "recvonly", "inactive"}


def mse_codecs(value: str, audio: bool) -> str:
    """Nur bekannte Codecs. Leer ist verboten, go2rtc würde sonst seine Vorgabe samt Ton nehmen."""
    parts = dict.fromkeys(v.strip() for v in value.split(",")[:40])
    out = [v for v in parts if v in _VIDEO or (audio and v in _AUDIO)]
    return ",".join(out) if any(v in _VIDEO for v in out) else ""


def _directions(lines: list[str]) -> list[str]:
    """Richtungsangaben einer SDP. Es zählt der Name des Attributs, wie bei go2rtc, nicht die ganze Zeile."""
    return [k for ln in lines if ln.lower().startswith("a=") for k in [ln[2:].split(":", 1)[0].strip().lower()] if k in _DIRS]


def talk_sdp(sdp: str) -> str | None:
    """Lässt nur ein reines Sprechangebot durch: genau eine Tonspur, nur senden, kein Bild. Sonst None."""
    if len(sdp) > 20_000:
        return None
    lines = sdp.split("\r\n")
    # Auch einzelne \r oder \n und Leerraum am Rand, die Parser verschieden auslegen.
    if any(not ln.isprintable() or ln != ln.strip() for ln in lines):
        return None
    media = [i for i, ln in enumerate(lines) if ln.lower().startswith("m=")]
    if len(media) != 1 or not lines[media[0]].startswith("m=audio "):
        return None
    if _directions(lines) != ["sendonly"] or _directions(lines[media[0]:]) != ["sendonly"]:
        return None
    return "\r\n".join(lines)


def talk_answer_ok(sdp: str) -> bool:
    """Zweite Prüfung an der Antwort von go2rtc: Es darf nur empfangen, nie Ton der Kamera senden."""
    dirs = _directions(sdp.replace("\r\n", "\n").split("\n"))
    return bool(dirs) and all(d in ("recvonly", "inactive") for d in dirs)


_talking: set[int] = set()
_media_limiter = RateLimiter(600, 60)
_snap_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_snaps: dict[int, tuple[float, bytes | None]] = {}
_ffmpeg_gate = asyncio.Semaphore(4)
_downloads: dict[int, dict[int, float]] = defaultdict(dict)
MAX_DOWNLOADS = 8
_push_limiter = RateLimiter(5, 300)


@router.websocket("/live/{cid}")
async def live(ws: WebSocket, cid: int, q: str = "sub"):
    # WebSockets unterliegen nicht der Same-Origin-Policy, daher hier selbst prüfen.
    # Eigene Abbruchcodes, damit der Browser den echten Grund zeigt und das Log ihn festhält:
    # 4400 falsche Adresse, 4401 Sitzung vorbei, 4403 kein Recht, 4415 kein passendes Videoformat.
    origin = ws.headers.get("origin")
    if origin != settings.public_url or q not in ("sub", "main", "h264", "talk"):
        log.warning("Live view camera %s refused: opened via %s, Ophanim expects %s", cid, origin, settings.public_url)
        await ws.close(4400)
        return
    token = ws.cookies.get(settings.cookie_name)
    talk = q == "talk"
    source = manager.talk if talk else manager.go2rtc
    if source is None:  # Durchsagen sind auf diesem Server nicht eingeschaltet
        await ws.close(4404)
        return

    def check(perm: str, touch: bool) -> tuple[User, int, str, set[str]] | int:
        with SessionLocal() as db:
            found = lookup_session(db, token, touch=touch)
            if not found or needs_enrollment(found[1]):
                return 4401
            a = permissions.access_map(db, found[1]).get(cid)
            cam = db.get(Camera, cid)
            if not a or perm not in a.permissions or not cam or not cam.enabled:
                log.info("Live view camera %s refused for %s: %s", cid, found[1].username,
                         "camera disabled" if cam and not cam.enabled else "no permission")
                return 4403
            return found[1], found[0].id, cam.name, a.permissions

    ok = await asyncio.to_thread(check, "live", True)
    # Prüfen und Belegen ohne await dazwischen, damit nicht zwei gleichzeitig sprechen.
    if isinstance(ok, int):
        await ws.close(ok)
        return
    if talk and ("talk" not in ok[3] or cid in _talking):
        await ws.close(4403 if "talk" not in ok[3] else 4409)
        return
    user, sid, cam_name, perms = ok
    slot = f"s{sid}"
    if not live_slots.take(slot):
        await ws.close(4429)
        return
    if talk:
        _talking.add(cid)
    ip = ws.client.host if ws.client else ""
    upstream = None
    try:
        if talk:
            talk_limiter.check(str(user.id))
        await ws.accept()
        if talk:
            await asyncio.to_thread(audit.log, user.username, ip, "talk", cam_name)
        else:
            await asyncio.to_thread(_log_once, user.username, ip, "live_view", cam_name, 1800)
        upstream = await websockets.connect(source.ws_url(cid, q), max_size=32 * 1024 * 1024, proxy=None, additional_headers=source.ws_headers)
    except Exception as e:
        log.warning("Live view camera %s/%s for %s not started: %s", cid, q, user.username, type(e).__name__ + (f": {e}"[:160] if not isinstance(e, HTTPException) else ""))
        live_slots.give(slot)
        if talk:
            _talking.discard(cid)
        with contextlib.suppress(Exception):
            await ws.close(1013)
        return

    stats = {"bytes": 0, "frames": 0, "asked": "", "format": "", "began": now()}

    async def client_to_server():
        while True:
            msg = await ws.receive_text()
            if len(msg) > 100_000:
                return
            data = json.loads(msg)
            kind, value = data.get("type"), data.get("value", "")
            if not isinstance(value, str):
                return
            if kind == "mse" and not talk:
                stats["asked"] = value[:120]
                value = mse_codecs(value, "audio" in perms)
            elif kind == "webrtc/offer" and talk:
                value = talk_sdp(value)
            elif not (kind == "webrtc/candidate" and talk and value.isprintable()):
                value = None
            if not value:
                log.warning("Live view camera %s: browser offers no suitable format (%s)", cid, str(data.get("value", ""))[:120])
                await ws.close(4415)
                return
            await upstream.send(json.dumps({"type": kind, "value": value}))

    async def server_to_client():
        async for msg in upstream:
            if isinstance(msg, bytes):
                await ws.send_bytes(msg)
                stats["bytes"] += len(msg)
                stats["frames"] += 1
                continue
            try:
                data = json.loads(msg)
            except ValueError:
                continue
            if data.get("type") == "error":
                # Die Meldung von go2rtc kann Adressen enthalten. Der Browser bekommt nur, dass es nicht geht.
                log.warning("Stream %s/%s: %s", cid, q, str(data.get("value"))[:200])
                await ws.send_text(json.dumps({"type": "error", "value": _("The stream is not available right now.")}))
                continue
            if data.get("type") == "mse":
                stats["format"] = str(data.get("value", ""))[:120]
            if talk and data.get("type") == "webrtc/answer" and not talk_answer_ok(str(data.get("value", ""))):
                log.error("Talk to camera %s stopped: go2rtc tried to send audio", cid)
                await ws.close(4403)
                return
            await ws.send_text(msg)

    async def recheck():
        # Entzogene Rechte und beendete Sitzungen wirken auch auf laufende Streams.
        # Ein laufendes Livebild zählt als Tätigkeit, eine reine Durchsage nicht.
        while True:
            await asyncio.sleep(10)
            again = await asyncio.to_thread(check, "live", not talk)
            if isinstance(again, int) or perms - again[3]:
                with contextlib.suppress(RuntimeError):
                    await ws.close(again if isinstance(again, int) else 4403)
                return

    tasks = [asyncio.create_task(f()) for f in (client_to_server, server_to_client, recheck)]
    try:
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        why = []
        for t in done:
            e = t.exception()
            name = ("browser" if t is tasks[0] else "stream" if t is tasks[1] else "permission check")
            why.append(f"{name}: {type(e).__name__} {getattr(e, 'code', '') or ''}".strip() if e else f"{name} ended")
        # Ohne diese Zeile sähe man bei "Kein Signal" nie, an welchem Schritt es hing.
        log.info("Live view camera %s/%s for %s ended after %.0f s, %s packets, %s KB, format %s (requested %s). %s",
                 cid, q, user.username, now() - stats["began"], stats["frames"], stats["bytes"] // 1024, stats["format"] or "none",
                 stats["asked"] or "nothing", ", ".join(why))
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await upstream.close()
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await ws.close()
        live_slots.give(slot)
        if talk:
            # Erst wenn die Verbindung wirklich weg ist, darf die nächste Person sprechen.
            try:
                await source.drop_talk(cid)
            finally:
                _talking.discard(cid)


@router.get("/cameras/{cid}/snapshot.jpg")
async def snapshot(cid: int, c: Ctx = Depends(ctx)):
    cam, _acc = permissions.get_camera(c.db, c.user, cid, "live")
    _media_limiter.check(str(c.user.id))
    name = cam.name
    c.db.close()  # die Datenbank nicht festhalten, während auf die Kamera gewartet wird
    await asyncio.to_thread(_log_once, c.user.username, c.ip, "live_view", name, 1800)
    # Gleichzeitige Anfragen teilen sich ein Bild, das höchstens zwei Sekunden alt ist.
    async with _snap_locks[cid]:
        ts, data = _snaps.get(cid, (0.0, None))
        if now() - ts > 2:
            data = await manager.snapshot(cid)
            _snaps[cid] = (now(), data)
    if not data:
        raise HTTPException(503, _("No image is available right now."))
    return Response(data, media_type="image/jpeg", headers=NO_STORE)


# ---------------------------------------------------------------- Wiedergabe


def _ranges(rows, gap: float = 3.0) -> list[list[float]]:
    out: list[list[float]] = []
    for s, e in rows:
        if out and s - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


@router.get("/timeline")
def timeline(start: float, end: float, cameras: str = "", c: Ctx = Depends(ctx)):
    """Aufnahmezeiten und Ereignisse mehrerer Kameras für die Zeitleiste."""
    finite(start, end)
    if end <= start or end - start > 32 * 86400:
        raise HTTPException(400, _("This period is too long."))
    acc = permissions.cameras_with(c.db, c.user, "playback")
    wanted = {int(x) for x in cameras.split(",") if x.isdigit()} or set(acc)
    out = {}
    gap = max(3.0, (end - start) / 1500)
    for cid in wanted & set(acc):
        s = max(start, acc[cid].earliest())
        rows = c.db.execute(
            select(Segment.start, Segment.end).where(Segment.camera_id == cid, Segment.end > s, Segment.start < end).order_by(Segment.start)
        )
        evs = c.db.scalars(
            select(Event).where(Event.camera_id == cid, Event.start < end, Event.start >= s).order_by(Event.start).limit(3000)
        )
        out[cid] = {
            "ranges": _ranges(rows, gap),
            "events": [{"id": e.id, "label": e.label, "start": e.start, "end": e.end, "locked": e.locked} for e in evs if (e.end or now()) >= s],
        }
    return out


@router.get("/playback/{cid}/playlist.m3u8")
def playlist(cid: int, start: float, end: float, q: str = "sub", c: Ctx = Depends(ctx)):
    finite(start, end)
    cam, a = permissions.get_camera(c.db, c.user, cid, "playback")
    earliest = a.earliest()
    start = max(start, earliest)
    if q not in ("sub", "main") or end - start > 6 * 3600:
        raise HTTPException(400, _("This period is too long."))
    # Ein Segment, das vor der erlaubten Rückschau beginnt, gibt es nur ganz oder gar nicht. Also gar nicht.
    segs = c.db.scalars(
        select(Segment).where(Segment.camera_id == cid, Segment.stream == q, Segment.end > start, Segment.start < end,
                              Segment.start >= earliest).order_by(Segment.start)
    ).all()
    if not segs and q == "sub":
        segs = c.db.scalars(
            select(Segment).where(Segment.camera_id == cid, Segment.stream == "main", Segment.end > start, Segment.start < end,
                                  Segment.start >= earliest).order_by(Segment.start)
        ).all()
    # Nachträglich übernommene Segmente können sich mit anderen überschneiden.
    clean: list[Segment] = []
    for s in segs:
        if not clean or s.start >= clean[-1].end - 1.5:
            clean.append(s)
    if not clean:
        raise HTTPException(404, _("There are no recordings in this period."))
    _log_once(c.user.username, c.ip, "playback", cam.name, 600, _("from {time}", time=audit.when(int(start) // 3600 * 3600)))
    target = int(max(s.end - s.start for s in clean)) + 1
    lines = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{target}", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS"]
    for s in clean:
        ms = int(s.start * 1000)
        lines += [
            "#EXT-X-DISCONTINUITY",
            f'#EXT-X-MAP:URI="/api/playback/seg/{s.id}/init.mp4"',
            f"#EXT-X-PROGRAM-DATE-TIME:{_iso(ms)}",
            f"#EXTINF:{s.end - s.start:.3f},",
            f"/api/playback/seg/{s.id}/data.m4s",
        ]
    lines.append("#EXT-X-ENDLIST")
    return Response("\n".join(lines) + "\n", media_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})


def _iso(ms: int) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{ms % 1000:03d}Z"


_variant_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


MUTE_CACHE_BYTES = 2 * 1024**3


def _trim_mute_cache() -> None:
    """Hält die tonlosen Kopien unter einer festen Größe. Sonst könnte jemand mit Wiedergaberecht die Platte füllen,
    bis die Aufbewahrung echte Aufnahmen löscht."""
    files = sorted(((p.stat().st_mtime, p.stat().st_size, p) for p in settings.cache_dir.glob("mute-*.mp4")), key=lambda x: x[0])
    total = sum(x[1] for x in files)
    for _mtime, size, p in files:
        if total <= MUTE_CACHE_BYTES:
            break
        p.unlink(missing_ok=True)
        total -= size


def _cache_key(seg: Segment) -> str:
    """Name im Zwischenspeicher. Nummer allein reicht nicht: Ältere Datenbanken vergeben die Nummer eines gelöschten
    Segments neu, dann gehörte ein altes Vorschaubild plötzlich zu einer anderen Kamera."""
    import hashlib

    return f"{seg.camera_id}-{seg.id}-{hashlib.sha256(seg.path.encode()).hexdigest()[:16]}"


async def _segment_file(sid: int, c: Ctx):
    seg = c.db.get(Segment, sid)
    if not seg:
        raise HTTPException(404)
    a = permissions.require(c.db, c.user, seg.camera_id, "playback")
    # Das ganze Segment muss in der erlaubten Rückschau liegen. Sonst brächte ein langes Segment (SD-Import), das kurz
    # nach der Grenze endet, beliebig ältere Aufnahmen mit.
    if seg.start < a.earliest():
        raise HTTPException(403, _("You are not allowed to look back this far."))
    _media_limiter.check(str(c.user.id))
    cam_name = c.db.get(Camera, seg.camera_id).name
    path, init, start, codec = settings.recordings_dir / seg.path, seg.init_size, seg.start, seg.codec
    mute = seg.has_audio and "audio" not in a.permissions
    key = _cache_key(seg)
    c.db.close()  # die Datenbank nicht festhalten, während ffmpeg arbeitet oder der Empfänger langsam liest
    await asyncio.to_thread(_log_once, c.user.username, c.ip, "playback", cam_name, 600, _("from {time}", time=audit.when(int(start) // 3600 * 3600)))
    if mute:
        # Ohne Tonrecht wird die Tonspur entfernt, nicht nur stumm geschaltet.
        muted = settings.cache_dir / f"mute-{key}.mp4"
        async with _variant_locks[f"m{sid}"]:
            if not muted.exists():
                await asyncio.to_thread(_trim_mute_cache)
                tag = ["-tag:v", "hvc1"] if codec == "h265" else []
                part = muted.with_suffix(".part.mp4")
                async with _ffmpeg_gate:
                    code, _out, _err = await run_ffmpeg("-i", str(path), "-map", "0:v:0", "-c", "copy", *tag, "-movflags",
                                                  "frag_keyframe+empty_moov+default_base_moof", "-y", str(part))
                if code:
                    part.unlink(missing_ok=True)
                    raise HTTPException(500)
                part.replace(muted)  # erst die fertige Datei bekommt den endgültigen Namen
        _variant_locks.pop(f"m{sid}", None)
        from ..services.media import init_size

        path, init = muted, init_size(muted)
    if not path.exists():
        raise HTTPException(404, _("This recording no longer exists."))
    return path, init


def _read(path, offset: int, length: int = -1) -> bytes:
    with path.open("rb") as f:
        f.seek(offset)
        return f.read(length)


@router.get("/playback/seg/{sid}/init.mp4")
async def seg_init(sid: int, c: Ctx = Depends(ctx)):
    path, init = await _segment_file(sid, c)
    return Response(await asyncio.to_thread(_read, path, 0, init), media_type="video/mp4", headers=NO_STORE)


@router.get("/playback/seg/{sid}/data.m4s")
async def seg_data(sid: int, c: Ctx = Depends(ctx)):
    path, init = await _segment_file(sid, c)
    size = path.stat().st_size - init

    async def chunks():
        # Stückweise, damit langsame Empfänger nicht ganze Segmente im Speicher halten.
        with path.open("rb") as f:
            f.seek(init)
            while data := await asyncio.to_thread(f.read, 256 * 1024):
                yield data

    return StreamingResponse(chunks(), media_type="video/iso.segment", headers={**NO_STORE, "Content-Length": str(size)})


@router.get("/playback/{cid}/frame.jpg")
async def frame(cid: int, t: float, w: int = 320, c: Ctx = Depends(ctx)):
    """Vorschaubild zu einem Zeitpunkt, für die Zeitleiste."""
    finite(t)
    cam, a = permissions.get_camera(c.db, c.user, cid, "playback")
    if not a.earliest() <= t <= now():
        raise HTTPException(403)
    _media_limiter.check(str(c.user.id))
    w = 240 if w <= 240 else 640
    seg = c.db.scalar(
        select(Segment).where(Segment.camera_id == cid, Segment.start <= t, Segment.end > t).order_by(Segment.stream.desc()).limit(1)
    )
    if not seg:
        raise HTTPException(404)
    off = max(0.0, min(t, seg.end - 0.5) - seg.start)
    cache = settings.cache_dir / f"thumb-{_cache_key(seg)}-{int(off / 2)}-{w}.jpg"
    source, cam_name = settings.recordings_dir / seg.path, cam.name
    c.db.close()
    await asyncio.to_thread(_log_once, c.user.username, c.ip, "playback", cam_name, 600, _("Preview images"))
    if not cache.exists():
        async with _ffmpeg_gate:
            code, out, _err = await run_ffmpeg("-ss", f"{off:.2f}", "-i", str(source), "-frames:v", "1",
                                            "-vf", f"scale={w}:-2", "-q:v", "5", "-f", "mjpeg", "pipe:1", timeout=15)
        if code or not out:
            raise HTTPException(404, _("There is no image at this time."))
        cache.write_bytes(out)
    return FileResponse(cache, media_type="image/jpeg", headers=NO_STORE)


# ---------------------------------------------------------------- Ereignisse


@router.get("/events")
def events(cameras: str = "", labels: str = "", start: float = 0, end: float = 0, before: int = 0, locked: bool = False,
           unreviewed: bool = False, zone: str = "", area: str = "", min_score: float = 0, limit: int = 60, person: str = "",
           c: Ctx = Depends(ctx)):
    acc = permissions.cameras_with(c.db, c.user, "playback")
    ids = {int(x) for x in cameras.split(",") if x.isdigit()}
    ids = (ids & set(acc)) if ids else set(acc)
    q = select(Event).where(Event.camera_id.in_(ids)).order_by(Event.id.desc())
    if labels:
        q = q.where(Event.label.in_(labels.split(",")))
    if start:
        q = q.where(Event.start >= start)
    if end:
        q = q.where(Event.start <= end)
    if before:
        q = q.where(Event.id < before)
    if locked:
        q = q.where(Event.locked.is_(True))
    if unreviewed:
        q = q.where(Event.reviewed_by == "")
    if zone:
        q = q.where(Event.zone == zone)
    if min_score:
        q = q.where(Event.score >= min_score)
    # person: "unknown" für Personen, die niemand erkannt hat, sonst Nummern bekannter Personen mit Komma.
    # Nach einer bestimmten Person suchen darf nur ein Administrator: Wer erkannt wurde, sehen nur sie.
    if person == "unknown":
        q = q.where(Event.label == "person", Event.person_id.is_(None))
    elif person:
        if not c.is_admin:
            raise HTTPException(403, _("Only administrators can search for known people."))
        q = q.where(Event.person_id.in_({int(x) for x in person.split(",") if x.isdigit()}))
    limit = max(1, min(limit, 200))
    rect = None
    if area:
        try:
            x1, y1, x2, y2 = (float(v) for v in area.split(","))
            rect = (x1, y1, x2, y2)
        except ValueError:
            raise HTTPException(400, _("The image area is invalid.")) from None
    out = []
    # Der Bildbereich wird in Python geprüft, deshalb weiter lesen, bis genug Treffer da sind.
    for e in c.db.scalars(q.limit(5000 if rect else limit)):
        if e.start < acc[e.camera_id].earliest() or (rect and not _touches(e.box, rect)):
            continue
        out.append(event_dict(e, c.is_admin))
        if len(out) >= limit:
            break
    return out


def _touches(box, r) -> bool:
    return bool(box) and box[0] < r[2] and box[2] > r[0] and box[1] < r[3] and box[3] > r[1]


class BookmarkIn(BaseModel):
    camera_id: int
    t: float = Field(allow_inf_nan=False)
    note: str = Field("", max_length=2000)


@router.post("/bookmarks")
def bookmark(body: BookmarkIn, c: Ctx = Depends(ctx)):
    """Lesezeichen an einer Stelle der Aufnahme. Erscheint auf dem Zeitband und in der Suche."""
    cam, a = permissions.get_camera(c.db, c.user, body.camera_id, "review")
    if "playback" not in a.permissions or body.t < a.earliest() or body.t > now() + 5:
        raise HTTPException(403, _("This time is not available."))
    alarm_limiter.check(f"mark{c.user.id}")
    e = Event(camera_id=cam.id, label="bookmark", sources=["manual"], start=body.t, end=body.t + 1, note=body.note, reviewed_by=c.user.username,
              pre_seconds=cam.pre_seconds, post_seconds=cam.post_seconds)
    c.db.add(e)
    c.db.commit()
    audit.by(c, "bookmark", cam.name, f"{audit.when(body.t)} {body.note}")
    data = event_dict(e)
    bus.publish({"type": "event_end", "camera_id": cam.id, "event": data})
    return data


def _event(c: Ctx, eid: int, perm: str) -> Event:
    e = c.db.get(Event, eid)
    if not e:
        raise HTTPException(404, _("This event does not exist."))
    a = permissions.require(c.db, c.user, e.camera_id, "playback")
    if e.start < a.earliest():
        raise HTTPException(404, _("This event does not exist."))
    if perm != "playback":
        permissions.require(c.db, c.user, e.camera_id, perm)
    return e


@router.get("/events/stream")
async def event_stream(request: Request, c: Ctx = Depends(ctx)):
    """Server-Sent Events. Jede Meldung wird gegen die aktuellen Rechte geprüft."""
    token = request.cookies.get(settings.cookie_name)
    uid = c.user.id
    slot = f"s{c.session.id}"
    c.db.close()
    if not feed_slots.take(slot):
        raise HTTPException(429, _("Too many open connections. Close other tabs."))

    admin_now = {"v": c.is_admin}

    def rights() -> dict[int, permissions.CamAccess] | None:
        with SessionLocal() as db:
            # Der Meldungskanal ist in jedem Tab offen. Er allein hält die Sitzung nicht am Leben.
            found = lookup_session(db, token, touch=False)
            if not found or needs_enrollment(found[1]):
                return None
            admin_now["v"] = found[1].role == "admin"
            return permissions.access_map(db, found[1])

    async def gen():
        sub = bus.subscribe()
        try:
            acc = await asyncio.to_thread(rights)
            checked = now()
            yield "retry: 3000\n\n"
            while acc is not None:
                try:
                    msg = await asyncio.wait_for(sub.get(), 15)
                except TimeoutError:
                    msg = None
                if now() - checked > 10:
                    acc, checked = await asyncio.to_thread(rights), now()
                    if acc is None:
                        break
                if msg is None:
                    yield ": ping\n\n"
                    continue
                cid = msg.get("camera_id")
                if cid is not None:
                    need = "playback" if msg["type"].startswith("event") else "live"
                    a = acc.get(cid)
                    if not a or need not in a.permissions or ("event" in msg and msg["event"]["start"] < a.earliest()):
                        continue
                if "user_id" in msg and msg["user_id"] != uid:
                    continue
                # Meldungen tragen nie den Namen einer erkannten Person. Ein Administrator bekommt ihn hier nachgereicht.
                ev = msg.get("event")
                if admin_now["v"] and isinstance(ev, dict) and isinstance(ev.get("person"), dict) and ev["person"].get("known"):
                    msg = {**msg, "event": {**ev, "person": await asyncio.to_thread(_named_person, ev["id"])}}
                yield f"data: {json.dumps(msg)}\n\n"
        finally:
            bus.unsubscribe(sub)
            feed_slots.give(slot)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _named_person(eid: int) -> dict:
    with SessionLocal() as db:
        e = db.get(Event, eid)
        return (person_dict(e, True) if e else None) or {"known": True}


@router.get("/events/{eid}")
def get_event(eid: int, c: Ctx = Depends(ctx)):
    return event_dict(_event(c, eid, "playback"), c.is_admin)


@router.get("/events/{eid}/snapshot.jpg")
def event_snapshot(eid: int, c: Ctx = Depends(ctx)):
    e = _event(c, eid, "playback")
    _log_once(c.user.username, c.ip, "playback", c.db.get(Camera, e.camera_id).name, 600, _("Event images"))
    path = settings.snapshots_dir / e.snapshot
    if not e.snapshot or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers=NO_STORE)


@router.get("/push-image/{token}")
def push_image(token: str):
    eid = notify.check_image_token(token)
    if not eid:
        raise HTTPException(404)
    with SessionLocal() as db:
        e = db.get(Event, eid)
        path = settings.snapshots_dir / e.snapshot if e and e.snapshot else None
    if not path or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg")


MAX_LOCKS = 200  # gesicherte Ereignisse je Person und Kamera; gesichert heißt: die Aufbewahrung löscht nie
MAX_PINNED_HOURS = 6  # so viele Stunden Aufnahme darf eine Person je Kamera mit ihren Sicherungen festhalten


def _own_lock(c: Ctx, e: Event) -> bool:
    """Hat dieser Benutzer die Sicherung selbst gesetzt? Über die Nummer, nie den Namen, und nur, wenn das Konto beim
    Sichern schon bestand: Eine neu vergebene Nummer erbt so keine fremden Sicherungen. Regeln gehören niemandem."""
    if e.locked_by_rule or (e.locked_by_id is None and e.locked_by == "system"):
        return False
    return e.locked_by_id == c.user.id and (e.locked_at or 0) >= (c.user.created_at or 0)


def _check_lock(c: Ctx, e: Event, lock: bool) -> None:
    """Sichern schützt Beweise vor dem Löschen. Wer kein Administrator ist, löst deshalb nur eigene Sicherungen wieder,
    nie die einer Alarmregel oder eines anderen, auch nicht mit dem Recht, Exporte freizugeben. Und niemand außer
    Administratoren sichert beliebig viel, sonst liefe die Platte mit dauerhaft geschützten Aufnahmen voll."""
    if c.is_admin:
        return
    if not lock:
        if not _own_lock(c, e):
            raise HTTPException(403, _("Only administrators can release events kept by someone else or by an alarm rule."))
        return
    n = c.db.scalar(select(func.count(Event.id)).where(
        Event.camera_id == e.camera_id, Event.locked.is_(True), Event.locked_by_id == c.user.id, Event.locked_by_rule.is_(False)))
    if n >= MAX_LOCKS:
        raise HTTPException(429, _("You are already keeping {n} events of this camera. Release some first or ask an administrator.", n=MAX_LOCKS))
    if retention.pinned_seconds(c.db, c.db.get(Camera, e.camera_id), c.user.id, e) > MAX_PINNED_HOURS * 3600:
        raise HTTPException(429, _("The events you keep would protect more than {hours} hours of recordings of this camera. "
                                   "Release some first or ask an administrator.", hours=MAX_PINNED_HOURS))


class EventPatch(BaseModel):
    reviewed: bool | None = None
    locked: bool | None = None
    note: str | None = Field(None, max_length=2000)


@router.patch("/events/{eid}")
def patch_event(eid: int, body: EventPatch, c: Ctx = Depends(ctx)):
    e = _event(c, eid, "review")
    if body.locked is not None and body.locked != e.locked:
        _check_lock(c, e, body.locked)
        e.locked, e.locked_by = body.locked, c.user.username if body.locked else ""
        e.locked_by_id, e.locked_by_rule, e.locked_at = (c.user.id, False, now()) if body.locked else (None, False, None)
    if body.reviewed is not None:
        e.reviewed_by = c.user.username if body.reviewed else ""
    if body.note is not None:
        e.note = body.note
    c.db.commit()
    cam = c.db.get(Camera, e.camera_id)
    audit.by(c, "event_updated", cam.name, _("Event {id}: {changes}", id=eid, changes=json.dumps(body.model_dump(exclude_none=True), ensure_ascii=False)))
    data = event_dict(e)
    bus.publish({"type": "event_update", "camera_id": e.camera_id, "event": data})
    return event_dict(e, c.is_admin)


class EventDeleteIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    recording: bool = True


@router.delete("/events/{eid}")
def delete_event(eid: int, body: EventDeleteIn, c: Ctx = Depends(fresh_admin)):
    """Nur Administratoren, mit frischer Anmeldung und Grund: etwa wenn jemand nach DSGVO die Löschung verlangt oder eine
    Aufnahme versehentlich etwas zeigt, das sie nicht zeigen darf. Gesicherte Ereignisse erst freigeben."""
    e = c.db.get(Event, eid)
    if not e:
        raise HTTPException(404, _("This event does not exist."))
    if e.locked:
        raise HTTPException(409, _("This event is kept. Choose Stop keeping first."))
    if e.end is None:
        raise HTTPException(409, _("This event is still in progress. Delete it once it has ended."))
    cam = c.db.get(Camera, e.camera_id)
    n, size = retention.delete_event(c.db, cam, e, body.recording)
    c.db.commit()
    audit.by(c, "event_deleted", cam.name, _("Event {id}, {n} recording pieces ({mb} MB). Reason: {reason}", id=eid, n=n,
                                              mb=round(size / 1e6, 1), reason=body.reason.strip()))
    bus.publish({"type": "event_deleted", "camera_id": cam.id, "id": eid})
    return {"ok": True, "pieces": n, "bytes": size}


class ReviewIn(BaseModel):
    ids: list[int] = Field(max_length=500)


@router.post("/events/review")
def review_many(body: ReviewIn, c: Ctx = Depends(ctx)):
    acc = permissions.cameras_with(c.db, c.user, "review")
    n = 0
    for e in c.db.scalars(select(Event).where(Event.id.in_(body.ids), Event.camera_id.in_(acc))):
        a = acc[e.camera_id]
        if "playback" not in a.permissions or e.start < a.earliest():
            continue  # was jemand nicht ansehen darf, kann er auch nicht abhaken
        e.reviewed_by = c.user.username
        n += 1
    c.db.commit()
    audit.by(c, "events_reviewed", detail=_("{n} events", n=n))
    return {"count": n}


# ---------------------------------------------------------------- Exporte


class ExportIn(BaseModel):
    camera_id: int
    start: float = Field(allow_inf_nan=False)
    end: float = Field(allow_inf_nan=False)
    reason: str = Field("", max_length=1000)
    convert: bool = False
    audio: bool = False


def _export_dict(e: Export, c: Ctx, approve: dict, names: dict | None = None) -> dict:
    mine = e.requested_by == c.user.id
    names = names or {}
    return {
        "id": e.id, "camera_id": e.camera_id, "camera_name": e.camera_name, "requested_by": e.requested_by_name,
        "approved_by": e.approved_by_name, "requested_by_display": names.get(e.requested_by_name, ""),
        "approved_by_display": names.get(e.approved_by_name, ""), "reason": e.reason, "start": e.start, "end": e.end, "status": e.status, "error": e.error,
        "size": e.size, "sha256": e.sha256, "created_at": e.created_at, "mine": mine,
        "can_approve": e.status == "pending" and not mine and e.camera_id in approve,
    }


@router.get("/exports")
def list_exports(c: Ctx = Depends(ctx)):
    approve = permissions.cameras_with(c.db, c.user, "approve")
    q = select(Export).order_by(Export.id.desc()).limit(200)
    if not c.is_admin:
        q = q.where((Export.requested_by == c.user.id) | Export.camera_id.in_(approve))
    rows = list(c.db.scalars(q))
    # Wer angefragt und freigegeben hat, mit dem Namen aus dem Benutzerkonto. Gespeichert ist der Benutzername.
    names = dict(c.db.execute(select(User.username, User.display_name).where(
        User.username.in_({e.requested_by_name for e in rows} | {e.approved_by_name for e in rows}), User.display_name != "")).all())
    return [_export_dict(e, c, approve, names) for e in rows]


@router.post("/exports")
def create_export(body: ExportIn, c: Ctx = Depends(ctx)):
    cam, a = permissions.get_camera(c.db, c.user, body.camera_id, "export")
    if "playback" not in a.permissions:
        raise HTTPException(403, _("You do not have permission to view recordings of this camera."))
    if body.end - body.start < 1 or body.end - body.start > 12 * 3600:
        raise HTTPException(400, _("An export can be between one second and twelve hours long."))
    if body.start < a.earliest():
        raise HTTPException(403, _("You are not allowed to look back this far."))
    if body.audio and "audio" not in a.permissions:
        raise HTTPException(403, _("You do not have permission to export audio."))
    if body.convert and body.end - body.start > 3600:
        raise HTTPException(400, _("Converting to H.264 works for at most one hour. Export longer periods in the original format."))
    mine = list(c.db.scalars(select(Export).where(Export.requested_by == c.user.id, Export.status.in_(("pending", "queued", "running", "done")))))
    estimate = sum(x.size * max(0.0, min(x.end, body.end) - max(x.start, body.start)) / max(x.end - x.start, 0.1) for x in export_segments(c.db, cam.id, body.start, body.end))
    if len([x for x in mine if x.status != "done"]) >= 5:
        raise HTTPException(429, _("Five of your exports are already queued. Wait until they finish."))
    if sum(x.size for x in mine) + estimate > appsettings.get("export_quota_gb") * 1e9:
        raise HTTPException(400, _("Your exports can use at most {gb} GB in total. Delete older ones.", gb=appsettings.get("export_quota_gb")))
    disk = psutil.disk_usage(str(settings.media_dir))
    if disk.used + estimate > disk.total * appsettings.get("max_disk_percent") / 100:
        raise HTTPException(400, _("There is not enough free space for this export."))
    four_eyes = appsettings.get("four_eyes_export")
    if four_eyes and len(body.reason.strip()) < 5:
        raise HTTPException(400, _("Enter a reason. It is recorded in the audit log."))
    e = Export(camera_id=cam.id, camera_name=cam.name, requested_by=c.user.id, requested_by_name=c.user.username, reason=body.reason,
               start=body.start, end=body.end, convert=body.convert, audio=body.audio, status="pending" if four_eyes else "queued",
               size=int(estimate))  # zählt schon vor der Fertigstellung zum Kontingent
    c.db.add(e)
    c.db.commit()
    audit.by(c, "export_requested", cam.name, _("Export {id}, {start} to {end}. Reason: {reason}", id=e.id, start=audit.when(body.start), end=audit.when(body.end),
                                                      reason=body.reason))
    if not four_eyes:
        _enqueue(e.id)
    return {"id": e.id, "status": e.status}


def _enqueue(eid: int) -> None:
    if manager._loop:
        manager._loop.call_soon_threadsafe(manager.exports.queue.put_nowait, eid)


class DecideIn(BaseModel):
    approve: bool


@router.post("/exports/{eid}/decide")
def decide(eid: int, body: DecideIn, c: Ctx = Depends(ctx)):
    e = c.db.get(Export, eid)
    if not e or e.status != "pending" or not e.camera_id:
        raise HTTPException(404, _("This export is not waiting for approval."))
    permissions.require(c.db, c.user, e.camera_id, "approve")
    if e.requested_by == c.user.id:
        raise HTTPException(403, _("Two-person approval: someone else must approve your export."))
    e.status = "queued" if body.approve else "rejected"
    e.approved_by_name = c.user.username
    c.db.commit()
    audit.by(c, "export_approved" if body.approve else "export_rejected", e.camera_name, _("Export {id} by {user}", id=eid, user=e.requested_by_name))
    if body.approve:
        _enqueue(eid)
    return {"ok": True}


def _own_export(c: Ctx, eid: int) -> Export:
    e = c.db.get(Export, eid)
    if not e or (e.requested_by != c.user.id and not c.is_admin):
        raise HTTPException(404, _("This export does not exist."))
    return e


def limited_download(uid: int, path, name: str) -> FileResponse:
    # Abgebrochene Downloads melden sich nicht immer ab. Nach einer Stunde zählen sie nicht mehr.
    mine = _downloads[uid]
    for k in [k for k, t in mine.items() if time.monotonic() - t > 3600]:
        del mine[k]
    if len(mine) >= MAX_DOWNLOADS:
        raise HTTPException(429, _("Too many downloads are already running."))
    key = time.monotonic_ns()
    mine[key] = time.monotonic()

    def release():
        mine.pop(key, None)

    return FileResponse(path, media_type="video/mp4", filename=name, background=BackgroundTask(release))


@router.get("/exports/{eid}/file")
def download_export(eid: int, c: Ctx = Depends(ctx)):
    e = _own_export(c, eid)
    path = settings.exports_dir / e.path
    if e.status != "done" or not path.exists():
        raise HTTPException(404, _("The file no longer exists."))
    # Entzogene Rechte gelten auch für fertige Exporte.
    if e.camera_id:
        a = permissions.require(c.db, c.user, e.camera_id, "export")
        if e.audio and "audio" not in a.permissions:
            raise HTTPException(403, _("You do not have permission to listen to audio."))
        if not c.is_admin and e.start < a.earliest():
            raise HTTPException(403, _("This export goes back further than you are now allowed to see."))
    elif not c.is_admin:
        raise HTTPException(403, _("The camera no longer exists. Contact an administrator."))
    audit.by(c, "export_downloaded", e.camera_name, f"Export {eid}")
    safe = re.sub(r"[^\w\-]+", "_", e.camera_name)
    return limited_download(c.user.id, path, f"{safe}_{int(e.start)}.mp4")


@router.delete("/exports/{eid}")
def delete_export(eid: int, c: Ctx = Depends(ctx)):
    e = _own_export(c, eid)
    if e.status == "running":
        raise HTTPException(409, _("This export is still in progress."))
    if e.path:
        (settings.exports_dir / e.path).unlink(missing_ok=True)
    c.db.delete(e)
    c.db.commit()
    audit.by(c, "export_deleted", e.camera_name, f"Export {eid}")
    return {"ok": True}


# ---------------------------------------------------------------- Push


@router.get("/push/key")
def push_key(c: Ctx = Depends(ctx)):
    return {"key": notify.vapid_public_key()}


class PushIn(BaseModel):
    endpoint: str = Field(max_length=1000, pattern=r"^https://")
    keys: dict[str, str]


@router.post("/push/subscribe")
def push_subscribe(body: PushIn, c: Ctx = Depends(ctx)):
    if not notify.valid_push_endpoint(body.endpoint):
        raise HTTPException(400, _("This push service is not supported."))
    s = c.db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if not s and c.db.scalar(select(func.count(PushSubscription.id)).where(PushSubscription.user_id == c.user.id)) >= 10:
        raise HTTPException(400, _("Ten devices are already registered. Remove one under Account first."))
    data = {"endpoint": body.endpoint, "keys": {k: body.keys.get(k, "") for k in ("p256dh", "auth")}}
    # Das Gerät hängt an dieser Sitzung: Abmelden oder Beenden der Sitzung entfernt es wieder.
    if s:
        s.user_id, s.data, s.session_id = c.user.id, data, c.session.id
    else:
        c.db.add(PushSubscription(user_id=c.user.id, endpoint=body.endpoint, data=data, session_id=c.session.id))
    c.db.commit()
    if not s:  # dorthin gehen ab jetzt Alarmbilder
        from urllib.parse import urlparse

        audit.by(c, "push_device_added", c.user.username, urlparse(body.endpoint).hostname or "")
    return {"ok": True}


@router.post("/push/unsubscribe")
def push_unsubscribe(body: PushIn, c: Ctx = Depends(ctx)):
    s = c.db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == c.user.id))
    if s:
        c.db.delete(s)
        c.db.commit()
    return {"ok": True}


@router.post("/push/test")
async def push_test(c: Ctx = Depends(ctx)):
    _push_limiter.check(str(c.user.id))
    n = await notify.push([c.user.id], "Ophanim", _("Notifications work."), settings.public_url)
    return {"devices": n}
