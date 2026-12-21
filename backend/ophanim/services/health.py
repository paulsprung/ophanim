"""Zustand, Lücken, Speicherprognose und Sicherheitsprüfung. Grundlage für Übersicht und KI-Zugang."""

import psutil
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import __version__, appsettings
from ..config import settings
from ..db import now
from ..i18n import _
from ..models import Camera, Segment, User
from ..security import user_active
from . import privacy, schedule
from .manager import manager


def coverage(db: Session, cam: Camera, start: float, end: float, min_gap: float = 5.0) -> dict:
    """Wie vollständig ein Zeitraum aufgenommen ist, samt Lücken."""
    start = max(start, cam.created_at)
    if end <= start:
        return {"percent": None, "gaps": []}
    rows = db.execute(
        select(Segment.start, Segment.end).where(Segment.camera_id == cam.id, Segment.end > start, Segment.start < end).order_by(Segment.start)
    )
    pos, covered, gaps = start, 0.0, []
    for s, e in rows:
        if s - pos > min_gap:
            gaps.append([pos, s])
        a, b = max(s, pos), min(e, end)
        covered += max(0.0, b - a)
        pos = max(pos, e)
    # Das laufende Segment ist noch nicht eingetragen.
    if end - pos > 75:
        gaps.append([pos, end])
    else:
        covered += max(0.0, end - pos)
    return {"percent": round(min(100.0, covered / (end - start) * 100), 2), "gaps": gaps[-50:]}


def camera_problems(cam: Camera) -> list[str]:
    if not cam.enabled:
        return []
    st = manager.camera_status(cam.id)
    out = []
    if not st["online"]:
        out.append(_("No connection"))
    for r in st["recorders"]:
        if r["state"] == "error":
            out.append(_("{quality} recording stopped: {error}", quality="HD" if r["stream"] == "main" else "SD", error=r["error"]))
    if st["link"] and not st["link"]["online"] and st["online"]:
        out.append(_("Video is running, but control and camera AI cannot be reached"))
    return out


def storage(db: Session) -> dict:
    disk = psutil.disk_usage(str(settings.media_dir))
    t = now()
    per_cam = {
        cid: {"bytes": b or 0, "oldest": o, "last_day_bytes": 0}
        for cid, b, o in db.execute(select(Segment.camera_id, func.sum(Segment.size), func.min(Segment.start)).group_by(Segment.camera_id))
    }
    for cid, b in db.execute(select(Segment.camera_id, func.sum(Segment.size)).where(Segment.start > t - 86400).group_by(Segment.camera_id)):
        per_cam[cid]["last_day_bytes"] = b or 0
    oldest = min((p["oldest"] for p in per_cam.values()), default=t)
    daily = sum(p["last_day_bytes"] for p in per_cam.values()) / max(min(1.0, (t - oldest) / 86400), 1 / 24)
    free = disk.total * appsettings.get("max_disk_percent") / 100 - disk.used
    need = 0.0
    for cam in db.scalars(select(Camera)):
        p = per_cam.get(cam.id)
        if p and cam.record_mode == "continuous" and p["oldest"]:
            age = max(1 / 24, min(1.0, (t - p["oldest"]) / 86400))
            need += p["last_day_bytes"] / age * cam.retention_hours / 24
    return {
        "total": disk.total, "used": disk.used, "percent": disk.percent, "limit_percent": appsettings.get("max_disk_percent"),
        "recordings": sum(p["bytes"] for p in per_cam.values()), "per_camera": per_cam, "daily_estimate": daily,
        "needed_for_retention": need, "fits": need <= max(0.0, free) + sum(p["bytes"] for p in per_cam.values()),
    }


def security_findings(db: Session, names: bool = True) -> list[dict]:
    """Was ein Admin sich ansehen sollte. severity: high | medium | low.
    names=False zählt betroffene Benutzer nur, statt sie aufzuzählen (KI-Schlüssel ohne den Bereich „people“)."""
    out: list[dict] = []
    add = lambda sev, text, where="": out.append({"severity": sev, "text": text, "where": where})  # noqa: E731
    conf = appsettings.all_settings()
    if conf["require_2fa"] == "off":
        add("high", _("A second factor is not required to sign in."), "system")
    elif conf["require_2fa"] == "admins":
        add("low", _("A second factor is only required for administrators."), "system")
    if not conf["four_eyes_export"]:
        add("low", _("Exports do not need two-person approval."), "system")
    if not settings.secure:
        add("high", _("The web interface is not using HTTPS."), "system")
    from . import updates

    up = updates.status()["available"]  # nur der Stand von update.sh, hier wird nichts abgefragt
    if up["behind"]:
        add("medium", _("Version {version} is available.", version=up["latest"] or "?") if up["latest"] and up["latest"] != __version__
            else _("An update is available."), "update")
    bs = conf.get("backup_status") or {}
    if bs and not bs.get("ok"):
        add("high", _("Backup failed. {error}", error=bs.get("error", "")), "system")
    if not conf.get("key_saved"):
        add("medium", _("secret.key has not been backed up separately."), "system")
    users = list(db.scalars(select(User)))
    # Im Text steht der Name, unter dem man die Person kennt. Der Benutzername ist nur der Schlüssel fürs Anmelden.
    shown = lambda u: (u.display_name or "").strip() or u.username  # noqa: E731
    missing = [shown(u) for u in users if user_active(u) and u.password_hash and not u.has_2fa]
    if missing and not names:
        add("medium", _("1 user has no second factor.") if len(missing) == 1 else _("{n} users have no second factor.", n=len(missing)), "users")
    elif missing:
        who = ", ".join(missing)
        add("medium", _("{names} has no second factor.", names=who) if len(missing) == 1 else _("{names} have no second factor.", names=who), "users")
    stale = [shown(u) for u in users if user_active(u) and u.last_login and now() - u.last_login > 90 * 86400]
    if stale:
        add("medium", _("Not signed in for 90 days: {names}.", names=", ".join(stale)) if names
            else _("Not signed in for 90 days: {n} users.", n=len(stale)), "users")
    admins = [u for u in users if u.role == "admin" and user_active(u)]
    if len(admins) == 1:
        add("medium", _("There is only one administrator."), "users")
    for cam in db.scalars(select(Camera)):
        if cam.record_audio:
            add("high", _("Sound is being recorded (in Germany, check § 201 StGB)."), cam.name)
        hours = max(cam.retention_hours if cam.record_mode == "continuous" else 0, cam.event_retention_hours)
        if cam.record_mode != "off" and hours > 72:
            add("medium", _("Recordings are kept for {hours} hours. The usual maximum is 72.", hours=hours), cam.name)
        if not cam.groups:
            add("low", _("The camera is not in any group."), cam.name)
        # Im Ereignismodus wird nur aufgenommen, was ein Ereignis auslöst. Ohne KI oder ohne Auslöser also nichts.
        if cam.enabled and cam.record_mode == "events":
            ai = (cam.kind == "reolink" and cam.detect_camera) or cam.detect_server
            if not ai or (not cam.detect_labels and not cam.detect_motion_events):
                add("medium", _("{name}: event recording is on, but nothing triggers an event.", name=cam.name), cam.name)
                out[-1]["link"] = f"/admin/cameras/{cam.id}/detection"
        shielded = cam.enabled and bool(privacy.zones_of(cam))
        if shielded:
            if any(r.state == "error" for r in manager.relays.get(cam.id, [])):
                add("high", _("{name}: the privacy zone cannot be applied, so there is no picture.", name=cam.name), cam.name)
            main = next((r for r in manager.relays.get(cam.id, []) if r.stream_name == "main"), None)
            stuck = main and main.trouble_since and now() - main.trouble_since > 60
            if main and main.source[0] and (stuck or main.level):
                w, h, _fps = main.source
                if main.full_res:
                    # Wer volle Auflösung gewählt hat, kommt mit 1440p am schnellsten wieder ins Lot.
                    add("medium", _("{name}: the server cannot keep up with the privacy zone at full resolution ({w}×{h}). "
                                    "Ophanim uses {ofps} images per second for now. Turn off full resolution for the privacy zone, "
                                    "or give the server more CPU cores.", name=cam.name, w=w, h=h, ofps=main.out[2]), cam.name)
                    out[-1]["link"] = f"/admin/cameras/{cam.id}/detection"
                else:
                    add("medium", _("{name}: the server cannot keep up with the privacy zone ({w}×{h} from the camera). "
                                    "Ophanim uses {ofps} images per second for now. Set the camera's main stream to at most 15 "
                                    "images per second and 2560×1440, or give the server more CPU cores.",
                                    name=cam.name, w=w, h=h, ofps=main.out[2]), cam.name)
                    out[-1]["link"] = f"/admin/cameras/{cam.id}/settings"
            if manager.detector.model.session is None:
                add("medium", _("{name}: without the server AI, people in front of the privacy zone stay blurred.", name=cam.name), cam.name)
        link = manager.links.get(cam.id)
        if link and link.host:
            try:
                if link.host.supported(cam.channel, "push") and link.host.push_enabled(cam.channel):
                    add("medium", _("Push via the Reolink cloud is on."), cam.name)
                if shielded and link.host.supported(cam.channel, "recording") and link.host.recording_enabled(cam.channel):
                    add("medium", _("{name}: the SD card records the privacy zone without the blur.", name=cam.name), cam.name)
                    out[-1]["link"] = f"/admin/cameras/{cam.id}/sd"
            except Exception:  # Zustand gerade nicht lesbar
                pass
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(out, key=lambda f: order[f["severity"]])


def overview(db: Session, cams: list[Camera]) -> dict:
    t = now()
    return {
        "armed": schedule.system_armed(t),
        "cameras": [{
            "id": c.id, "name": c.name, "enabled": c.enabled, "online": manager.is_online(c.id), "problems": camera_problems(c),
            "coverage_24h": coverage(db, c, t - 86400, t)["percent"] if c.enabled and c.record_mode == "continuous" and not c.record_schedule else None,
        } for c in cams],
    }
