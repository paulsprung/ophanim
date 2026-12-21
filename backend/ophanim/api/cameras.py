"""Kameras verwalten und bedienen."""

import asyncio
import copy
import math
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from reolink_aio.exceptions import CredentialsInvalidError, LoginError, ReolinkError
from sqlalchemy import func, select

from .. import audit, i18n, permissions
from ..config import settings
from ..db import now
from ..i18n import _
from ..models import Camera, CameraGroup, Segment
from ..security import Ctx, Slots, admin, alarm_limiter, check_fresh, command_limiter, command_slots, ctx, decrypt, encrypt, fresh_admin
from ..services import privacy, reolink, schedule
from ..services.go2rtc import valid_host, valid_stream_url
from ..services.manager import manager
from ..services.media import probe, run_ffmpeg
from ..services.recorder import store_segment

router = APIRouter(prefix="/api/cameras")


class Zone(BaseModel):
    name: str = Field(max_length=80)
    # privacy: Fenster und Ähnliches, wird vor dem Speichern weichgezeichnet. Siehe services/privacy.py.
    mode: str = Field("include", pattern="^(include|ignore|privacy)$")
    points: list[tuple[float, float]] = Field(min_length=3, max_length=40)
    labels: list[str] = []
    dwell: float = Field(0, ge=0, le=600)


class CameraIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    location: str = Field("", max_length=200)
    kind: str = Field("reolink", pattern="^(reolink|rtsp)$")
    host: str = Field("", max_length=255)
    channel: int = Field(0, ge=0, le=63)
    username: str = Field("", max_length=120)
    password: str | None = None  # None = unverändert
    transport: str = Field("rtsp", pattern="^(rtsp|flv)$")
    main_url: str | None = None
    sub_url: str | None = None
    enabled: bool = True
    position: int = 0
    record_mode: str = Field("continuous", pattern="^(continuous|events|off)$")
    record_sub: bool = True
    record_audio: bool = False
    record_schedule: list[dict] = []
    retention_hours: int = Field(72, ge=1, le=24 * 365)
    event_retention_hours: int = Field(72, ge=1, le=24 * 365)
    pre_seconds: int = Field(10, ge=0, le=120)
    post_seconds: int = Field(20, ge=0, le=300)
    detect_camera: bool = True
    detect_server: bool = True
    face_recognition: bool = False
    privacy_full_res: bool = False
    detect_labels: list[str] = ["person", "vehicle", "animal"]
    detect_motion_events: bool = False
    detect_threshold: float = Field(0.5, ge=0.2, le=0.95)
    motion_sensitivity: int = Field(50, ge=1, le=100)
    zones: list[Zone] = []
    group_ids: list[int] | None = None


SECRET_FIELDS = {"password", "main_url", "sub_url"}
# Wer das ändert, kann Aufnahmen verhindern, vorzeitig löschen lassen oder Ton mitschneiden. Das bleibt Administratoren vorbehalten.
# Gesichtserkennung verarbeitet biometrische Daten, auch sie schaltet nur ein Administrator ein.
# Vor- und Nachlauf und die Erkennung bestimmen, welche Aufnahmen bei reiner Ereignis-Aufnahme überhaupt bleiben. Dazu
# gehören auch Mindestsicherheit und Bewegungsempfindlichkeit: ganz hoch bzw. ganz niedrig, und es entsteht kein Ereignis mehr.
ADMIN_FIELDS = {"enabled", "record_mode", "record_audio", "record_schedule", "retention_hours", "event_retention_hours", "face_recognition",
                "privacy_full_res",
                "pre_seconds", "post_seconds", "detect_camera", "detect_server", "detect_labels", "detect_motion_events", "zones",
                "detect_threshold", "motion_sensitivity", "record_sub"}
LONG_FIELDS = {"zones", "record_schedule", "detect_labels"}
_import_slots = Slots(1)


def validate(body: CameraIn) -> None:
    schedule.validate(body.record_schedule)
    # Namen landen in Mails, Protokoll und beim KI-Zugang. Steuerzeichen und Zeilenumbrüche haben dort nichts verloren.
    if not body.name.isprintable() or not body.location.isprintable() or not body.name.strip():
        raise HTTPException(400, _("Name and location must not contain control characters or line breaks."))
    if body.kind == "reolink":
        if not valid_host(body.host):
            raise HTTPException(400, _("Enter the camera's IP address or host name, without http://."))
        if not body.username:
            raise HTTPException(400, _("Enter the camera's username."))
    else:
        for url in (body.main_url, body.sub_url):
            if url and not valid_stream_url(url):
                raise HTTPException(400, _("The stream address must start with rtsp://, rtmp:// or http:// and must not contain spaces or #."))


def _public(cam: Camera, access: permissions.CamAccess, full: bool) -> dict:
    d = {
        "id": cam.id, "name": cam.name, "location": cam.location, "kind": cam.kind, "enabled": cam.enabled, "position": cam.position,
        "group_ids": [g.id for g in cam.groups], "permissions": sorted(access.permissions), "record_mode": cam.record_mode,
        "has_audio": cam.record_audio, "status": manager.camera_status(cam.id),
        "info": {k: v for k, v in (cam.info or {}).items() if k in (
            "model", "ptz", "zoom", "two_way_audio", "siren", "spotlight", "auto_track", "patrol", "guard")},
    }
    if not full:
        # Fehlertexte nennen Adressen und Pfade. Die sieht nur, wer die Kamera einrichten darf.
        st = d["status"] = copy.deepcopy(d["status"])
        for part in [st.get("link"), st.get("detector"), *(st.get("recorders") or [])]:
            if isinstance(part, dict) and part.get("error"):
                part["error"] = _("Fault")
    if full:
        skip = {"password", "main_url", "sub_url", "info", "created_at"}
        d |= {c.name: getattr(cam, c.name) for c in Camera.__table__.columns if c.name not in skip}
        d["info"] = dict(cam.info or {})
        d["has_password"] = bool(cam.password)
        d["has_main_url"], d["has_sub_url"] = bool(cam.main_url), bool(cam.sub_url)
    # Durchsagen gibt es nur, wenn der Server sie eingeschaltet hat.
    d["info"]["two_way_audio"] = bool(d["info"].get("two_way_audio")) and settings.talk_enabled
    return d


@router.get("")
def list_cameras(c: Ctx = Depends(ctx)):
    acc = permissions.access_map(c.db, c.user)
    cams = c.db.scalars(select(Camera).where(Camera.id.in_(acc)).order_by(Camera.position, Camera.name))
    return [_public(cam, acc[cam.id], False) for cam in cams if cam.enabled or "configure" in acc[cam.id].permissions]


@router.get("/{cid}")
def get_camera(cid: int, c: Ctx = Depends(ctx)):
    cam, a = permissions.get_camera(c.db, c.user, cid, "live")
    return _public(cam, a, "configure" in a.permissions)


def _write(c: Ctx, cam: Camera, body: CameraIn) -> None:
    data = body.model_dump(exclude={"group_ids", *SECRET_FIELDS})
    for k, v in data.items():
        setattr(cam, k, v)
    for f in SECRET_FIELDS:
        v = getattr(body, f)
        if v is not None:
            setattr(cam, f, encrypt(v))
    # Gruppen bestimmen, wer die Kamera sieht. Das dürfen nur Administratoren ändern.
    if body.group_ids is not None and c.is_admin:
        cam.groups = list(c.db.scalars(select(CameraGroup).where(CameraGroup.id.in_(body.group_ids))))


@router.post("")
async def create_camera(body: CameraIn, c: Ctx = Depends(fresh_admin)):
    validate(body)
    if body.kind == "rtsp" and not body.main_url:
        raise HTTPException(400, _("Enter the address of the main stream."))
    cam = Camera(info={})
    _write(c, cam, body)
    c.db.add(cam)
    c.db.commit()
    audit.by(c, "camera_created", cam.name, body.host)
    if cam.kind == "reolink":
        # Holt Modell, Stream-Pfade und schaltet RTSP frei. Scheitert das, verbindet sich der Dienst später selbst.
        try:
            cam.info = await reolink.test_connection(cam.host, cam.username, decrypt(cam.password), cam.channel)
            c.db.commit()
        except (ReolinkError, TimeoutError):
            pass
    await manager.apply(cam.id)
    return {"id": cam.id}


@router.put("/{cid}")
async def update_camera(cid: int, body: CameraIn, c: Ctx = Depends(ctx)):
    cam, _acc = permissions.get_camera(c.db, c.user, cid, "configure")
    validate(body)
    connection = any([
        body.kind != cam.kind, body.host != cam.host, body.username != cam.username, body.channel != cam.channel,
        body.transport != cam.transport, body.password is not None, body.main_url is not None, body.sub_url is not None,
    ])
    if connection and not c.is_admin:
        raise HTTPException(403, _("Only administrators can change the camera connection."))
    new = body.model_dump(exclude={"group_ids", *SECRET_FIELDS})
    sensitive = sorted(k for k in ADMIN_FIELDS if getattr(cam, k) != new[k])
    if sensitive and not c.is_admin:
        raise HTTPException(403, _("Only administrators can turn the camera on or off and change recording mode, schedule, retention, "
                                   "pre- and post-event time, detection, zones, audio and face recognition."))
    if connection or sensitive:
        check_fresh(c)
    # Sonst könnte man das gespeicherte Passwort an einen fremden Host schicken lassen.
    if body.kind == "reolink" and body.host != cam.host and body.password is None:
        raise HTTPException(400, _("If you change the address, enter the camera password again."))
    if body.kind != cam.kind:
        # Zugangsdaten der alten Verbindungsart nicht liegen lassen.
        cam.password = cam.main_url = cam.sub_url = ""
        cam.info = {}
        if (body.kind == "reolink" and not body.password) or (body.kind == "rtsp" and not body.main_url):
            raise HTTPException(400, _("If you change the camera type, enter the credentials again."))
    changed = [k for k, v in new.items() if getattr(cam, k) != v]
    # Das Protokoll hält fest, was vorher galt und was jetzt gilt.
    detail = ", ".join(k if k in LONG_FIELDS else f"{k}: {getattr(cam, k)} → {new[k]}" for k in changed)
    if body.password is not None or body.main_url is not None or body.sub_url is not None:
        detail = (detail + ", " if detail else "") + _("credentials")
    _write(c, cam, body)
    c.db.commit()
    audit.by(c, "camera_updated", cam.name, detail)
    if set(changed) - {"name", "location", "position"} or connection:
        await manager.apply(cid)
    return {"ok": True}


@router.delete("/{cid}")
async def delete_camera(cid: int, c: Ctx = Depends(fresh_admin)):
    cam = c.db.get(Camera, cid)
    if not cam:
        raise HTTPException(404, _("This camera does not exist."))
    name = cam.name
    await manager.remove(cid)
    c.db.delete(cam)
    c.db.commit()
    for d in (settings.recordings_dir / str(cid), settings.snapshots_dir / str(cid)):
        await asyncio.to_thread(shutil.rmtree, d, True)
    audit.by(c, "camera_deleted", name)
    return {"ok": True}


class OrderIn(BaseModel):
    ids: list[int]


@router.post("/order")
def order(body: OrderIn, c: Ctx = Depends(admin)):
    for i, cid in enumerate(body.ids):
        if cam := c.db.get(Camera, cid):
            cam.position = i
    c.db.commit()
    return {"ok": True}


UNREACHABLE = "The camera is not responding. Is it turned on and reachable from the server (ports 9000 and 554, plus 80 or 443)?"  # übersetzt beim Auslösen


class TestIn(BaseModel):
    kind: str = "reolink"
    host: str = ""
    username: str = ""
    password: str = ""
    channel: int = 0
    main_url: str = ""


@router.post("/test")
async def test(body: TestIn, c: Ctx = Depends(fresh_admin)):
    """Der Server verbindet sich mit einer frei gewählten Adresse. Deshalb nur für Administratoren, die sich gerade ausgewiesen haben."""
    command_limiter.check(f"test{c.user.id}")
    c.db.close()
    if body.kind == "rtsp":
        if not valid_stream_url(body.main_url):
            raise HTTPException(400, _("The stream address is invalid."))
        if settings.no_services or not manager.go2rtc.running:
            raise HTTPException(503, _("The streaming service is not running. Check the server log."))
        # Über go2rtc prüfen: So steht das Kamerapasswort nie in der Befehlszeile eines Prozesses.
        try:
            name = await manager.go2rtc.temp_stream(body.main_url)
        except Exception:
            raise HTTPException(400, _("The stream address is invalid.")) from None
        try:
            info = await probe(manager.go2rtc.temp_url(name))
        finally:
            await manager.go2rtc.drop_stream(name)
        if not info:
            raise HTTPException(400, _("No video is coming from this address. Check the address, username and password."))
        return info
    if not valid_host(body.host):
        raise HTTPException(400, _("Enter the camera's IP address or host name, without http://."))
    try:
        return await reolink.test_connection(body.host, body.username, body.password, body.channel)
    except CredentialsInvalidError:
        raise HTTPException(400, _("The camera rejects the username or password.")) from None
    except LoginError as e:
        if "connect" in str(e).lower() or "timeout" in str(e).lower():
            raise HTTPException(400, _(UNREACHABLE)) from None
        raise HTTPException(400, _("Could not sign in to the camera: {error}", error=str(e)[:160])) from None
    except (ReolinkError, TimeoutError, OSError):
        raise HTTPException(400, _(UNREACHABLE)) from None


# ---------------------------------------------------------------- Bedienung


def _no_privacy_zone(cam: Camera) -> None:
    """Die SD-Karte nimmt das Original auf. Bei einer Kamera mit Privatzone zeigt Ophanim es deshalb nicht."""
    if privacy.zones_of(cam):
        raise HTTPException(409, _("This camera has a privacy zone. The SD card records it without the blur, so Ophanim does not show or import it."))


def _link(cid: int) -> reolink.ReolinkLink:
    link = manager.links.get(cid)
    if not link:
        raise HTTPException(409, _("This camera cannot be controlled remotely."))
    if not link.online:
        raise HTTPException(503, _("The camera is not reachable right now."))
    return link


async def _do(coro):
    try:
        return await asyncio.wait_for(coro, 30)
    except ReolinkError as e:
        raise HTTPException(502, reolink.refusal(e)) from None
    except TimeoutError:
        raise HTTPException(504, _("The camera did not respond in time.")) from None


async def _cmd(c: Ctx, make):
    """Ein Befehl an die Kamera: je Person begrenzt, und ohne die Datenbankverbindung festzuhalten, während die Kamera überlegt."""
    key = str(c.user.id)
    command_limiter.check(key)
    if not command_slots.take(key):
        raise HTTPException(429, _("Several camera commands are already running. Wait a moment."))
    c.db.close()
    try:
        return await _do(make())
    finally:
        command_slots.give(key)


def _finite(*values: float) -> None:
    if not all(math.isfinite(v) for v in values):
        raise HTTPException(400, _("Invalid time."))


@router.get("/{cid}/state")
def cam_state(cid: int, c: Ctx = Depends(ctx)):
    a = permissions.require(c.db, c.user, cid, "live")
    link = manager.links.get(cid)
    state = link.live_state() if link else {"online": manager.is_online(cid)}
    # Fehlertexte nennen Adressen und Ports. Die sieht nur, wer die Kamera einrichten darf, wie in _public.
    if state.get("error") and "configure" not in a.permissions:
        state = {**state, "error": _("Fault")}
    return state


class PtzIn(BaseModel):
    move: str = Field(pattern="^(left|right|up|down|leftup|leftdown|rightup|rightdown|zoomin|zoomout|stop)$")
    speed: int | None = Field(None, ge=1, le=64)


@router.post("/{cid}/ptz")
async def ptz(cid: int, body: PtzIn, c: Ctx = Depends(ctx)):
    permissions.require(c.db, c.user, cid, "ptz")
    link = _link(cid)
    await _cmd(c, lambda: link.ptz(body.move, body.speed))
    return {"ok": True}


class PresetIn(BaseModel):
    id: int = Field(ge=0, le=63)
    name: str = Field("", max_length=30, pattern=r"^[\w äöüÄÖÜß.\-]*$")


@router.post("/{cid}/preset/goto")
async def preset_goto(cid: int, body: PresetIn, c: Ctx = Depends(ctx)):
    permissions.require(c.db, c.user, cid, "ptz")
    link = _link(cid)
    await _cmd(c, lambda: link.goto_preset(body.id))
    return {"ok": True}


@router.post("/{cid}/preset/save")
async def preset_save(cid: int, body: PresetIn, c: Ctx = Depends(ctx)):
    cam, _acc = permissions.get_camera(c.db, c.user, cid, "configure")
    link = _link(cid)
    await _cmd(c, lambda: link.save_preset(body.id, body.name or f"Position {body.id}"))
    audit.by(c, "preset_saved", cam.name, body.name)
    return {"ok": True}


@router.post("/{cid}/preset/delete")
async def preset_delete(cid: int, body: PresetIn, c: Ctx = Depends(ctx)):
    cam, _acc = permissions.get_camera(c.db, c.user, cid, "configure")
    link = _link(cid)
    await _cmd(c, lambda: link.delete_preset(body.id))
    audit.by(c, "preset_deleted", cam.name, str(body.id))
    return {"ok": True}


class ActionIn(BaseModel):
    action: str = Field(pattern="^(siren_on|siren_off|light_on|light_off|patrol_on|patrol_off|guard_goto|guard_set|calibrate|track_on|track_off|reboot|alarm)$")


ACTION_PERM = {"siren_on": "control", "siren_off": "control", "light_on": "control", "light_off": "control", "alarm": "control",
               "patrol_on": "ptz", "patrol_off": "ptz", "guard_goto": "ptz", "track_on": "ptz", "track_off": "ptz",
               "guard_set": "configure", "calibrate": "configure", "reboot": "configure"}


@router.post("/{cid}/action")
async def action(cid: int, body: ActionIn, c: Ctx = Depends(ctx)):
    cam, _acc = permissions.get_camera(c.db, c.user, cid, ACTION_PERM[body.action])
    a = body.action
    if a == "alarm":
        # Ein Handalarm löst Sirenen, Mails und Push aus. Dauerfeuer wäre ein eigener Angriff.
        alarm_limiter.check(f"alarm{c.user.id}")
        c.db.close()
        eid = await manager.events.manual(cid, "alarm", _("Triggered by {user}", user=c.user.username))
        audit.by(c, "manual_alarm", cam.name)
        return {"ok": True, "event_id": eid}
    if a == "reboot":
        check_fresh(c)  # ein Neustart bedeutet eine Minute ohne Bild
    link = _link(cid)
    make = {
        "siren_on": lambda: link.siren(True, 30), "siren_off": lambda: link.siren(False),
        "light_on": lambda: link.spotlight(True), "light_off": lambda: link.spotlight(False),
        "patrol_on": lambda: link.patrol(True), "patrol_off": lambda: link.patrol(False),
        "guard_goto": lambda: link.guard("goto"), "guard_set": lambda: link.guard("set"),
        "calibrate": link.calibrate, "reboot": link.reboot,
        "track_on": lambda: link.set_control("auto_track", True), "track_off": lambda: link.set_control("auto_track", False),
    }[a]
    await _cmd(c, make)
    audit.by(c, "camera_action", cam.name, a)
    return {"ok": True}


@router.get("/{cid}/controls")
async def controls(cid: int, c: Ctx = Depends(ctx)):
    permissions.require(c.db, c.user, cid, "configure")
    return _link(cid).controls()


# Einstellungen, nach denen die Kamera ihren Videostrom neu aufbaut.
STREAM_CONTROLS = {"encoding", "bitrate_main", "fps_main", "bitrate_sub", "fps_sub"}


class ControlIn(BaseModel):
    key: str = Field(max_length=60)
    value: bool | int | str


@router.put("/{cid}/controls")
async def set_control(cid: int, body: ControlIn, c: Ctx = Depends(ctx)):
    cam, _acc = permissions.get_camera(c.db, c.user, cid, "configure")
    # Privatmodus, SD-Aufnahme, Stream und Kamera-Erkennung können Aufnahmen verhindern: nur für Administratoren.
    if reolink.admin_control(body.key) and not c.is_admin:
        raise HTTPException(403, _("Only administrators can change privacy mode, recording to the SD card, the stream settings and the camera's detection."))
    # Hier lassen sich Privatmodus, Mikrofon und Cloud-Dienste der Kamera schalten. Das verlangt eine frische Anmeldung.
    check_fresh(c)
    link = _link(cid)
    await _cmd(c, lambda: link.set_control(body.key, body.value))
    audit.by(c, "camera_setting", cam.name, f"{body.key}={body.value}")
    out = link.controls()
    if body.key in STREAM_CONTROLS and privacy.zones_of(cam):
        # Die Kamera startet ihren Strom neu. Das Weichzeichnen danach auch: mit den neuen Werten und wieder voller Stufe.
        async def again():
            await asyncio.sleep(8)
            await manager.apply(cid)

        i18n.detached(again())
    return out


# ---------------------------------------------------------------- SD-Karte


@router.get("/{cid}/sd")
async def sd_list(cid: int, start: float, end: float, c: Ctx = Depends(ctx)):
    _finite(start, end)
    a = permissions.require(c.db, c.user, cid, "playback")
    _no_privacy_zone(c.db.get(Camera, cid))
    start = max(start, a.earliest())
    if end <= start or end - start > 2 * 86400:
        raise HTTPException(400, _("Choose a period of at most two days."))
    link = _link(cid)
    return await _cmd(c, lambda: link.sd_files(start, end))


# Kamera → Beginn der laufenden Übertragung. Nach zwei Stunden gilt sie als beendet, falls das Ende nie gemeldet wurde.
_sd_busy: dict[int, float] = {}
SD_PREVIEW_SECONDS = 1800


@router.get("/{cid}/sd/stream")
async def sd_stream(cid: int, start: float, end: float, c: Ctx = Depends(ctx)):
    _finite(start, end)
    cam, a = permissions.get_camera(c.db, c.user, cid, "playback")
    # Ansehen ist kein Export: höchstens eine halbe Stunde am Stück. Längeres geht über den Export mit seiner Freigabe.
    _no_privacy_zone(cam)
    if start < a.earliest() or end <= start or end - start > SD_PREVIEW_SECONDS:
        raise HTTPException(400, _("You can view at most 30 minutes of the SD card at a time."))
    if "audio" not in a.permissions:
        raise HTTPException(403, _("Recordings on the SD card can contain audio. You do not have the “Listen to audio” permission."))
    if now() - _sd_busy.get(cid, 0) < 7200:
        raise HTTPException(429, _("An SD recording is already being transferred from this camera."))
    command_limiter.check(str(c.user.id))
    link = _link(cid)
    _sd_busy[cid] = now()  # belegen, bevor irgendetwas wartet
    audit.by(c, "sd_playback", cam.name, _("{start} to {end}", start=audit.when(start), end=audit.when(end)))
    c.db.close()

    async def stream():
        try:
            async for chunk in link.sd_stream(start, end, "sub"):
                yield chunk
        finally:
            _sd_busy.pop(cid, None)

    return StreamingResponse(stream(), media_type="video/mp4", headers={"Cache-Control": "no-store"})


class SdImportIn(BaseModel):
    start: float = Field(allow_inf_nan=False)
    end: float = Field(allow_inf_nan=False)


# Grenzen für die Übernahme von der SD-Karte. Eine manipulierte Kamera könnte sonst endlos senden und die Platte füllen,
# bis die Aufbewahrung echte Aufnahmen löscht.
SD_IMPORT_MAX_BYTES = 4 * 1024**3
SD_IMPORT_BYTES_PER_SECOND = 4 * 1024 * 1024  # 32 Mbit/s, großzügig über jeder Kamera-Bitrate
SD_IMPORT_SEGMENT = 30  # Sekunden, wie die laufende Aufnahme. So greift die Rückschau-Grenze auch für Übernommenes.


def sd_import_cap(seconds: float) -> int:
    return min(SD_IMPORT_MAX_BYTES, int(seconds * SD_IMPORT_BYTES_PER_SECOND) + 64 * 1024 * 1024)


@router.post("/{cid}/sd/import")
async def sd_import(cid: int, body: SdImportIn, c: Ctx = Depends(ctx)):
    """Übernimmt eine Aufnahme der SD-Karte in das Archiv, zum Beispiel nach einem Serverausfall."""
    cam, a = permissions.get_camera(c.db, c.user, cid, "configure")
    _no_privacy_zone(cam)
    # Wer übernimmt, holt alte Aufnahmen ins Archiv. Das darf nur, wer sie auch ansehen (und hören) darf.
    if "playback" not in a.permissions:
        raise HTTPException(403, _("You do not have permission to view recordings of this camera."))
    if cam.record_audio and "audio" not in a.permissions:
        raise HTTPException(403, _("Recordings on the SD card can contain audio. You do not have the “Listen to audio” permission."))
    if body.end <= body.start or body.end - body.start > 3600:
        raise HTTPException(400, _("You can import at most 60 minutes at a time."))
    if body.start < a.earliest() or body.end > now() + 60:
        raise HTTPException(403, _("You are not allowed to look back this far."))
    # Rohdatei und fertige Stücke liegen kurz gleichzeitig auf der Platte.
    if shutil.disk_usage(settings.media_dir).free < 2 * sd_import_cap(body.end - body.start):
        raise HTTPException(400, _("There is not enough free space for this import."))
    link = _link(cid)
    command_limiter.check(f"sd{c.user.id}")
    if not _import_slots.take(str(cid)):
        raise HTTPException(429, _("An import from this camera is already running."))
    try:
        return await _sd_import(cid, body, c, cam, link)
    finally:
        _import_slots.give(str(cid))


def _pieces(listing: str, start: float, end: float) -> list[tuple[str, float, float]]:
    """Liste der Stücke von ffmpeg (Datei, Beginn, Ende in Sekunden) auf die angefragte Zeit verteilt.
    Die Zeitstempel der SD-Karte springen manchmal. Maßgeblich sind deshalb nur die Längen der Stücke, nicht ihre Lage."""
    rows = []
    for line in listing.splitlines():
        parts = line.strip().split(",")
        if len(parts) >= 3:
            try:
                rows.append((parts[0], float(parts[2]) - float(parts[1])))
            except ValueError:
                continue
    if not rows:
        return []
    lengths = [d if math.isfinite(d) and d > 0 else 0.0 for _n, d in rows]
    total = sum(lengths)
    if total <= 0:
        lengths, total = [1.0] * len(rows), float(len(rows))
    out, t = [], start
    for (name, _d), length in zip(rows, lengths, strict=True):
        piece_end = min(end, t + (end - start) * length / total)
        out.append((name, t, piece_end))
        t = piece_end
    return out


async def _fetch_sd(link, body: SdImportIn, stream: str, raw) -> None:
    """Lädt die Aufnahme herunter, höchstens so viel, wie die Zeitspanne enthalten kann, und nicht beliebig lange."""
    seconds = body.end - body.start
    cap, got = sd_import_cap(seconds), 0
    try:
        async with asyncio.timeout(2 * seconds + 300):
            with raw.open("wb") as f:
                async for chunk in link.sd_stream(body.start, body.end, stream):
                    got += len(chunk)
                    if got > cap:
                        raise HTTPException(400, _("The camera sends more data than this period can contain. The import was stopped."))
                    f.write(chunk)
    except TimeoutError:
        raise HTTPException(504, _("The camera did not deliver the recording in time.")) from None


async def _sd_import(cid: int, body: SdImportIn, c: Ctx, cam: Camera, link) -> dict:
    have = {
        stream: c.db.scalar(select(func.count(Segment.id)).where(
            Segment.camera_id == cid, Segment.stream == stream, Segment.start < body.end - 2, Segment.end > body.start + 2))
        for stream in ("main", "sub")
    }
    c.db.close()  # die Übertragung dauert Minuten
    done = 0
    for stream in ("main", "sub"):
        if have[stream]:
            continue
        raw = settings.cache_dir / f"sd-{cid}-{stream}-{int(now() * 1000)}.mp4"
        parts = raw.with_suffix(".parts")
        try:
            await _fetch_sd(link, body, stream, raw)
            info = await probe(str(raw))
            if not info:
                continue
            parts.mkdir()
            args = ["-i", str(raw), "-map", "0:v:0", "-c", "copy"] + (["-tag:v", "hvc1"] if info["codec"] == "h265" else [])
            if cam.record_audio:
                args += ["-map", "0:a:0?"]
            # In Stücke wie die laufende Aufnahme: Ein Stück von einer Stunde gäbe es für Benutzer mit begrenzter
            # Rückschau nur ganz oder gar nicht.
            args += ["-f", "segment", "-segment_time", str(SD_IMPORT_SEGMENT), "-reset_timestamps", "1", "-segment_format", "mp4",
                     "-segment_format_options", "movflags=frag_keyframe+empty_moov+default_base_moof",
                     "-segment_list", str(parts / "list.csv"), "-segment_list_type", "csv", str(parts / "%05d.mp4")]
            code, _out, _err = await run_ffmpeg(*args, timeout=300)
            listing = (parts / "list.csv").read_text() if (parts / "list.csv").exists() else ""
            if code != 0:
                continue
            for name, start, end in _pieces(listing, body.start, body.end):
                piece = parts / Path(name).name
                if piece.exists() and end - start >= 0.2:
                    sid = await asyncio.to_thread(store_segment, cid, stream, piece, start, end, info["codec"],
                                                  bool(cam.record_audio and info["audio"]), "sd")
                    done += bool(sid)
        except ReolinkError as e:
            raise HTTPException(502, reolink.refusal(e)) from None
        finally:
            raw.unlink(missing_ok=True)
            await asyncio.to_thread(shutil.rmtree, parts, True)
    if not done:
        raise HTTPException(409, _("The server already has recordings for this period, or the SD card returns nothing."))
    audit.by(c, "sd_import", cam.name, _("{start} to {end}", start=audit.when(body.start), end=audit.when(body.end)))
    return {"ok": True}
