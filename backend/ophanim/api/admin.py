"""Benutzer, Kameragruppen, Einstellungen, Protokoll, Systemstatus."""

import asyncio
import csv
import io
import ipaddress
import secrets
import sqlite3
import tempfile
from pathlib import Path

import psutil
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, select
from starlette.background import BackgroundTask

from .. import __version__, appsettings, audit, permissions
from ..config import settings
from ..db import now
from ..i18n import _
from ..models import AlarmRule, AuditEntry, Camera, CameraGroup, Event, Grant, Invite, McpToken, Segment, SitePlan, User
from ..security import RESERVED_USERNAMES, Ctx, admin, auditor, check_fresh, ctx, encrypt, fresh_admin, new_token, pair_failures, sha256, user_failures
from ..services import health, schedule, updates
from ..services.events import event_dict
from ..services.faces import engine as faces
from ..services.notify import valid_email
from .auth import new_user, revoke_everything

router = APIRouter(prefix="/api")

# ---------------------------------------------------------------- Benutzer


class GrantIn(BaseModel):
    group_id: int
    permissions: list[str]
    history_hours: int = Field(0, ge=0, le=24 * 365)


class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9._@-]+$")
    display_name: str = Field("", max_length=120)
    email: str = Field("", max_length=200)
    role: str = Field("user", pattern="^(admin|auditor|user)$")
    enabled: bool = True
    expires_at: float | None = None
    grants: list[GrantIn] = []

    @field_validator("username")
    @classmethod
    def _not_reserved(cls, v: str) -> str:
        # Diese Namen schreibt das System selbst ins Protokoll. Ein Konto mit gleichem Namen wäre dort nicht unterscheidbar.
        if v.strip().lower() in RESERVED_USERNAMES:
            raise ValueError(_("This username is reserved."))
        return v


def user_out(u: User) -> dict:
    return {
        "id": u.id, "username": u.username, "display_name": u.display_name, "email": u.email, "role": u.role,
        "enabled": u.enabled, "expires_at": u.expires_at, "last_login": u.last_login, "totp": bool(u.totp_secret),
        "passkeys": len(u.passkeys), "pending": u.password_hash is None, "locked": u.locked_until > now(),
        "grants": [{"group_id": g.group_id, "permissions": g.permissions, "history_hours": g.history_hours} for g in u.grants],
    }


def _apply_grants(c: Ctx, u: User, grants: list[GrantIn]) -> str:
    c.db.execute(delete(Grant).where(Grant.user_id == u.id))
    c.db.flush()
    seen: set[int] = set()
    parts = []
    for g in grants:
        group = c.db.get(CameraGroup, g.group_id)
        perms = [p for p in permissions.PERMISSIONS if p in g.permissions]
        if not group or group.id in seen or not perms:
            continue
        seen.add(group.id)
        c.db.add(Grant(user_id=u.id, group_id=group.id, permissions=perms, history_hours=g.history_hours))
        parts.append(f"{group.name}: {', '.join(perms)}" + (f" (max. {g.history_hours} h)" if g.history_hours else ""))
    return "; ".join(parts)


def _other_admins(c: Ctx, uid: int) -> int:
    return c.db.scalar(select(func.count(User.id)).where(
        User.role == "admin", User.enabled.is_(True), User.id != uid, User.password_hash.is_not(None), User.expires_at.is_(None)))


def _invite_link(c: Ctx, u: User, request: Request) -> str:
    c.db.execute(delete(Invite).where(Invite.user_id == u.id))
    token = new_token()
    c.db.add(Invite(token_hash=sha256(token), user_id=u.id, expires_at=now() + 72 * 3600))
    return f"{settings.public_url}/invite/{token}"


@router.get("/users")
def users(c: Ctx = Depends(admin)):
    return [user_out(u) for u in c.db.scalars(select(User).order_by(User.username))]


@router.post("/users")
def create_user(body: UserIn, request: Request, c: Ctx = Depends(fresh_admin)):
    if c.db.scalar(select(User).where(User.username == body.username.lower())):
        raise HTTPException(409, _("This username already exists."))
    if body.email and not valid_email(body.email):
        raise HTTPException(400, _("That is not a valid email address."))
    u = new_user(body.username, display_name=body.display_name, email=body.email, role=body.role,
                 enabled=body.enabled, expires_at=body.expires_at)
    c.db.add(u)
    c.db.flush()
    detail = _apply_grants(c, u, body.grants)
    link = _invite_link(c, u, request)
    c.db.commit()
    audit.by(c, "user_created", u.username, _("Role {role}. {grants}", role=u.role, grants=detail))
    return {"id": u.id, "invite": link}


@router.put("/users/{uid}")
def update_user(uid: int, body: UserIn, c: Ctx = Depends(fresh_admin)):
    u = c.db.get(User, uid)
    if not u:
        raise HTTPException(404, _("This user does not exist."))
    name = body.username.lower()
    if name != u.username and c.db.scalar(select(User).where(User.username == name)):
        raise HTTPException(409, _("This username already exists."))
    loses_admin = u.role == "admin" and (body.role != "admin" or not body.enabled or body.expires_at)
    if loses_admin and not _other_admins(c, uid):
        raise HTTPException(400, _("This is the last administrator. Create another one first."))
    if u.id == c.user.id and not body.enabled:
        raise HTTPException(400, _("You cannot disable your own account."))
    if body.email and body.email != u.email and not valid_email(body.email):
        raise HTTPException(400, _("That is not a valid email address."))
    old_role = u.role
    u.username, u.display_name, u.email = name, body.display_name, body.email
    u.role, u.enabled, u.expires_at = body.role, body.enabled, body.expires_at
    detail = _apply_grants(c, u, body.grants)
    if not body.enabled or (old_role == "admin" and u.role != "admin"):
        revoke_everything(c.db, uid)
    c.db.commit()
    audit.by(c, "user_updated", u.username, _("Role {old} → {new}, {state}. {grants}", old=old_role, new=u.role,
                                                     state=_("active") if u.enabled else _("disabled"), grants=detail))
    return {"ok": True}


@router.delete("/users/{uid}")
def delete_user(uid: int, c: Ctx = Depends(fresh_admin)):
    u = c.db.get(User, uid)
    if not u:
        raise HTTPException(404, _("This user does not exist."))
    if u.id == c.user.id:
        raise HTTPException(400, _("You cannot delete your own account."))
    if u.role == "admin" and not _other_admins(c, uid):
        raise HTTPException(400, _("This is the last administrator."))
    name = u.username
    c.db.delete(u)
    c.db.commit()
    audit.by(c, "user_deleted", name)
    return {"ok": True}


@router.post("/users/{uid}/reset")
def reset_user(uid: int, request: Request, c: Ctx = Depends(fresh_admin)):
    """Neuer Einmal-Link, mit dem der Benutzer ein neues Passwort setzt."""
    u = c.db.get(User, uid)
    if not u:
        raise HTTPException(404, _("This user does not exist."))
    link = _invite_link(c, u, request)
    c.db.commit()
    audit.by(c, "password_reset_link", u.username)
    return {"invite": link}


@router.post("/users/{uid}/reset-2fa")
def reset_2fa(uid: int, request: Request, c: Ctx = Depends(fresh_admin)):
    """Entfernt zweiten Faktor und Passwort. Ein neues Passwort setzt die Person mit dem Einmal-Link,
    sonst käme, wer das alte Passwort kennt, ohne zweiten Faktor hinein."""
    u = c.db.get(User, uid)
    if not u:
        raise HTTPException(404, _("This user does not exist."))
    if u.id == c.user.id:
        raise HTTPException(400, _("Change your own second factor under “Account”."))
    u.totp_secret, u.recovery_codes, u.password_hash = None, [], None
    u.passkeys.clear()
    revoke_everything(c.db, uid)
    link = _invite_link(c, u, request)
    c.db.commit()
    audit.by(c, "2fa_reset", u.username)
    return {"ok": True, "invite": link}


@router.post("/users/{uid}/unlock")
def unlock_user(uid: int, c: Ctx = Depends(fresh_admin)):
    """Hebt die Sperre nach zu vielen Fehlversuchen auf, für das Konto und alle Adressen."""
    u = c.db.get(User, uid)
    if not u:
        raise HTTPException(404, _("This user does not exist."))
    user_failures.clear(u.username)
    pair_failures.clear_prefix(f"{u.username}|")
    u.locked_until, u.failed_logins = 0, 0
    c.db.commit()
    audit.by(c, "user_unlocked", u.username)
    return {"ok": True}


# ---------------------------------------------------------------- Kameragruppen


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=300)
    camera_ids: list[int] = []


@router.get("/groups")
def groups(c: Ctx = Depends(ctx)):
    visible = permissions.access_map(c.db, c.user)
    out = []
    for g in c.db.scalars(select(CameraGroup).order_by(CameraGroup.name)):
        ids = [cam.id for cam in g.cameras if cam.id in visible]
        if ids or c.is_admin:
            out.append({"id": g.id, "name": g.name, "description": g.description, "camera_ids": ids})
    return out


def _save_group(c: Ctx, g: CameraGroup, body: GroupIn) -> None:
    dup = c.db.scalar(select(CameraGroup).where(CameraGroup.name == body.name.strip(), CameraGroup.id != (g.id or 0)))
    if dup:
        raise HTTPException(409, _("A group with this name already exists."))
    g.name, g.description = body.name.strip(), body.description
    g.cameras = list(c.db.scalars(select(Camera).where(Camera.id.in_(body.camera_ids))))


@router.post("/groups")
def create_group(body: GroupIn, c: Ctx = Depends(fresh_admin)):
    g = CameraGroup(name="", description="")
    _save_group(c, g, body)
    c.db.add(g)
    c.db.commit()
    audit.by(c, "group_created", g.name, ", ".join(x.name for x in g.cameras))
    return {"id": g.id}


@router.put("/groups/{gid}")
def update_group(gid: int, body: GroupIn, c: Ctx = Depends(fresh_admin)):
    g = c.db.get(CameraGroup, gid)
    if not g:
        raise HTTPException(404, _("This group does not exist."))
    _save_group(c, g, body)
    c.db.commit()
    audit.by(c, "group_updated", g.name, ", ".join(x.name for x in g.cameras))
    return {"ok": True}


@router.delete("/groups/{gid}")
def delete_group(gid: int, c: Ctx = Depends(fresh_admin)):
    g = c.db.get(CameraGroup, gid)
    if not g:
        raise HTTPException(404, _("This group does not exist."))
    name = g.name
    c.db.execute(delete(Grant).where(Grant.group_id == gid))
    c.db.delete(g)
    c.db.commit()
    audit.by(c, "group_deleted", name)
    return {"ok": True}


# ---------------------------------------------------------------- Alarmregeln


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    camera_ids: list[int] = []
    labels: list[str] = []
    zone: str = Field("", max_length=80)
    schedule: list[dict] = []
    only_armed: bool = True
    cooldown: int = Field(60, ge=0, le=86400)
    user_ids: list[int] = []
    actions: dict = {}
    people: str = Field("", pattern="^(|known|unknown)$")


RULE_FIELDS = list(RuleIn.model_fields)


@router.get("/rules")
def rules(c: Ctx = Depends(admin)):
    return [{"id": r.id, **{f: getattr(r, f) for f in RULE_FIELDS}} for r in c.db.scalars(select(AlarmRule).order_by(AlarmRule.name))]


@router.post("/rules")
def create_rule(body: RuleIn, c: Ctx = Depends(fresh_admin)):
    schedule.validate(body.schedule)
    r = AlarmRule(**body.model_dump())
    c.db.add(r)
    c.db.commit()
    audit.by(c, "rule_created", r.name)
    return {"id": r.id}


@router.put("/rules/{rid}")
def update_rule(rid: int, body: RuleIn, c: Ctx = Depends(fresh_admin)):
    schedule.validate(body.schedule)
    r = c.db.get(AlarmRule, rid)
    if not r:
        raise HTTPException(404, _("This rule does not exist."))
    for k, v in body.model_dump().items():
        setattr(r, k, v)
    c.db.commit()
    audit.by(c, "rule_updated", r.name)
    return {"ok": True}


@router.delete("/rules/{rid}")
def delete_rule(rid: int, c: Ctx = Depends(fresh_admin)):
    r = c.db.get(AlarmRule, rid)
    if not r:
        raise HTTPException(404, _("This rule does not exist."))
    c.db.delete(r)
    c.db.commit()
    audit.by(c, "rule_deleted", r.name)
    return {"ok": True}


@router.post("/rules/preview")
def preview_rule(body: RuleIn, c: Ctx = Depends(admin)):
    """Was die Regel in den letzten 7 Tagen ausgelöst hätte, mit Zeitplan und Wartezeit, unabhängig von scharf oder unscharf."""
    schedule.validate(body.schedule)
    q = select(Event).where(Event.start > now() - 7 * 86400).order_by(Event.start)
    if body.camera_ids:
        q = q.where(Event.camera_id.in_(body.camera_ids))
    if body.labels:
        q = q.where(Event.label.in_(body.labels))
    if body.zone:
        q = q.where(Event.zone == body.zone)
    last: dict[int, float] = {}
    hits = []
    for e in c.db.scalars(q):
        if e.start - last.get(e.camera_id, 0) < body.cooldown or not schedule.active(body.schedule, e.start):
            continue
        if body.people and e.label == "person" and (body.people == "known") != (e.person_id is not None):
            continue
        last[e.camera_id] = e.start
        hits.append(e)
    days = [0] * 7
    for e in hits:
        days[min(6, int((now() - e.start) // 86400))] += 1
    return {"count": len(hits), "per_day": days[::-1], "recent": [event_dict(e, names=True) for e in hits[-6:]][::-1]}


# ---------------------------------------------------------------- Lagepläne


class Marker(BaseModel):
    camera_id: int
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    angle: float = 0
    spread: float = Field(70, ge=10, le=360)
    reach: float = Field(0.18, ge=0.03, le=0.8)


class PlanIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    markers: list[Marker] = Field(default=[], max_length=200)


def _live_ids(c: Ctx) -> set[int]:
    return {k for k, a in permissions.access_map(c.db, c.user).items() if "live" in a.permissions}


@router.get("/plans")
def plans(c: Ctx = Depends(ctx)):
    visible = _live_ids(c)
    out = []
    for p in c.db.scalars(select(SitePlan).order_by(SitePlan.position, SitePlan.id)):
        marks = [m for m in p.markers if m["camera_id"] in visible]
        if marks or c.is_admin:
            out.append({"id": p.id, "name": p.name, "markers": marks, "v": p.image[:8]})
    return out


@router.get("/plans/{pid}/image")
def plan_image(pid: int, c: Ctx = Depends(ctx)):
    p = c.db.get(SitePlan, pid)
    if not p or not (c.is_admin or any(m["camera_id"] in _live_ids(c) for m in p.markers)):
        raise HTTPException(404, _("This plan does not exist."))
    return FileResponse(settings.plans_dir / p.image, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=600"})


@router.post("/plans")
async def create_plan(name: str, file: UploadFile, c: Ctx = Depends(admin)):
    import cv2

    raw = await file.read(12 * 1024 * 1024 + 1)
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(400, _("The image can be at most 12 MB."))
    # Neu kodieren: so landet nie etwas anderes als ein Bild auf der Platte.
    from ..services.media import decode_image

    img = await asyncio.to_thread(decode_image, raw, ("jpeg", "png"))
    if img is None:
        raise HTTPException(400, _("The file is not a readable image. PNG and JPEG are allowed."))
    if img.shape[1] > 2400:
        img = cv2.resize(img, (2400, int(img.shape[0] * 2400 / img.shape[1])), interpolation=cv2.INTER_AREA)
    fname = f"{secrets.token_hex(8)}.jpg"
    (settings.plans_dir / fname).write_bytes(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes())
    p = SitePlan(name=name.strip()[:120] or _("Site plan"), image=fname, markers=[])
    c.db.add(p)
    c.db.commit()
    audit.by(c, "plan_created", p.name)
    return {"id": p.id}


@router.put("/plans/{pid}")
def update_plan(pid: int, body: PlanIn, c: Ctx = Depends(admin)):
    p = c.db.get(SitePlan, pid)
    if not p:
        raise HTTPException(404, _("This plan does not exist."))
    p.name, p.markers = body.name, [m.model_dump() for m in body.markers]
    c.db.commit()
    audit.by(c, "plan_updated", p.name)
    return {"ok": True}


@router.delete("/plans/{pid}")
def delete_plan(pid: int, c: Ctx = Depends(admin)):
    p = c.db.get(SitePlan, pid)
    if not p:
        raise HTTPException(404, _("This plan does not exist."))
    (settings.plans_dir / p.image).unlink(missing_ok=True)
    name = p.name
    c.db.delete(p)
    c.db.commit()
    audit.by(c, "plan_deleted", name)
    return {"ok": True}


# ---------------------------------------------------------------- KI-Zugang (MCP)


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    scopes: list[str]
    allowed_nets: list[str] = Field(default=[], max_length=20)
    days: int = Field(90, ge=0, le=3650)


@router.get("/mcp/tokens")
def mcp_tokens(c: Ctx = Depends(admin)):
    from ..mcp_server import SCOPES, valid_scopes

    owners = {i: d or u for i, u, d in c.db.execute(select(User.id, User.username, User.display_name)).all()}
    return {
        "enabled": appsettings.get("mcp_enabled"), "url": f"{settings.public_url}/mcp", "scopes": {k: _(v) for k, v in SCOPES.items()},
        "tokens": [{
            "id": t.id, "name": t.name, "hint": t.hint, "owner": owners.get(t.user_id, "?"), "scopes": valid_scopes(t.scopes), "allowed_nets": t.allowed_nets,
            "expires_at": t.expires_at, "created_at": t.created_at, "last_used": t.last_used, "last_ip": t.last_ip, "calls": t.calls,
        } for t in c.db.scalars(select(McpToken).order_by(McpToken.id))],
    }


@router.post("/mcp/tokens")
def create_mcp_token(body: TokenIn, c: Ctx = Depends(fresh_admin)):
    from ..mcp_server import RETIRED_SCOPES, valid_scopes

    if RETIRED_SCOPES & set(body.scopes):
        raise HTTPException(400, _("AI keys can only read. Changing anything is not possible through AI access."))
    scopes = valid_scopes(body.scopes)
    if not scopes:
        raise HTTPException(400, _("Choose at least one scope."))
    nets = []
    for n in body.allowed_nets:
        try:
            nets.append(str(ipaddress.ip_network(n.strip(), strict=False)))
        except ValueError:
            raise HTTPException(400, _("“{value}” is not a valid address or network.", value=n)) from None
    token = "oph_" + new_token()
    c.db.add(McpToken(user_id=c.user.id, name=body.name.strip(), token_hash=sha256(token), hint=token[:8], scopes=scopes, allowed_nets=nets,
                      expires_at=now() + body.days * 86400 if body.days else None))
    c.db.commit()
    audit.by(c, "mcp_token_created", body.name, _("Scopes {scopes}; networks {nets}", scopes=", ".join(scopes), nets=", ".join(nets) or _("all")))
    return {"token": token}


@router.delete("/mcp/tokens/{tid}")
def delete_mcp_token(tid: int, c: Ctx = Depends(admin)):
    t = c.db.get(McpToken, tid)
    if not t:
        raise HTTPException(404, _("This key does not exist."))
    name = t.name
    c.db.delete(t)
    c.db.commit()
    audit.by(c, "mcp_token_deleted", name)
    return {"ok": True}


# ---------------------------------------------------------------- Einstellungen


class SettingsIn(BaseModel):
    org_name: str | None = Field(None, max_length=120)
    language: str | None = Field(None, pattern="^(|en|de)$")
    timezone: str | None = None
    require_2fa: str | None = Field(None, pattern="^(off|admins|all)$")
    session_idle_minutes: int | None = Field(None, ge=5, le=10080)
    session_max_hours: int | None = Field(None, ge=1, le=720)
    four_eyes_export: bool | None = None
    export_quota_gb: int | None = Field(None, ge=1, le=2000)
    export_days: int | None = Field(None, ge=1, le=365)
    max_disk_percent: int | None = Field(None, ge=50, le=98)
    audit_days: int | None = Field(None, ge=30, le=3650)
    arm_schedule: list[dict] | None = None
    smtp_host: str | None = None
    smtp_port: int | None = Field(None, ge=1, le=65535)
    smtp_security: str | None = Field(None, pattern="^(starttls|tls|none)$")
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    webhook_url: str | None = None
    mcp_enabled: bool | None = None
    key_saved: bool | None = None
    faces_enabled: bool | None = None


@router.get("/settings")
def get_settings(c: Ctx = Depends(admin)):
    vals = appsettings.all_settings()
    out = {k: v for k, v in vals.items() if k not in appsettings.SECRET and k not in ("vapid_public", "metrics_token")}
    return {**out, "smtp_password_set": bool(vals["smtp_password"]), "metrics_enabled": bool(vals["metrics_token"])}


@router.put("/settings")
def put_settings(body: SettingsIn, c: Ctx = Depends(fresh_admin)):
    vals = body.model_dump(exclude_unset=True, exclude_none=True)
    if "timezone" in vals:
        schedule.check_timezone(vals["timezone"])
    if "arm_schedule" in vals:
        schedule.validate(vals["arm_schedule"])
    if vals.get("webhook_url") and not vals["webhook_url"].startswith(("https://", "http://")):
        raise HTTPException(400, _("The webhook address must start with http:// or https://."))
    if vals.get("require_2fa") in ("admins", "all") and not c.user.has_2fa:
        raise HTTPException(400, _("Set up a second factor for yourself first, or you will lock yourself out."))
    # Das gespeicherte Passwort geht nie an einen anderen Mailserver.
    if "smtp_host" in vals and vals["smtp_host"] != appsettings.get("smtp_host") and not vals.get("smtp_password"):
        vals["smtp_password"] = ""
    if "smtp_password" in vals:
        vals["smtp_password"] = encrypt(vals["smtp_password"])
    appsettings.update(vals)
    # Geheimes und Adressen mit Zugangsdaten stehen nicht im Klartext im Protokoll, aber dass sie geändert wurden, schon.
    hidden = {*appsettings.SECRET, "webhook_url"}
    changed = _("(changed)")
    audit.by(c, "settings_changed", detail=", ".join(f"{k}={changed}" if k in hidden else f"{k}={v}" for k, v in vals.items()))
    return {"ok": True}


class ArmIn(BaseModel):
    armed: bool


@router.post("/arm")
def arm(body: ArmIn, c: Ctx = Depends(ctx)):
    # Scharf und unscharf gelten für die ganze Anlage. Wer das darf, braucht das Recht an jeder aktiven Kamera.
    if not c.is_admin:
        own = set(permissions.cameras_with(c.db, c.user, "arm"))
        active = set(c.db.scalars(select(Camera.id).where(Camera.enabled.is_(True))))
        if not own or not active <= own:
            raise HTTPException(403, _("Arming and disarming affect all cameras. You need the “{perm}” permission for every active camera.",
                                       perm=_(permissions.PERMISSIONS["arm"])))
    if not body.armed:
        # Unscharf heißt: Keine Regel löst mehr aus. Dafür muss sich die Person gerade erst ausgewiesen haben.
        check_fresh(c)
    # Unscharf mitten in einem Zeitplan-Fenster gilt bis zu dessen Ende, sonst bliebe die Anlage trotz Schalter scharf.
    plan, t = appsettings.get("arm_schedule"), now()
    until = schedule.window_end(plan, t) if not body.armed and plan and schedule.active(plan, t) else 0.0
    appsettings.update({"armed": body.armed, "disarmed_until": until})
    audit.by(c, "armed" if body.armed else "disarmed", detail=_("until {time}", time=audit.when(until)) if until else "")
    from ..services.bus import bus

    bus.publish({"type": "armed", "armed": body.armed})
    return {"ok": True}


@router.post("/settings/test-mail")
async def test_mail(c: Ctx = Depends(admin)):
    from ..services import notify

    if not c.user.email:
        raise HTTPException(400, _("Add an email address under “Account” first."))
    try:
        await notify.send_mail([c.user.email], _("Ophanim: test message"), _("Email delivery works."))
    except Exception as e:
        raise HTTPException(400, _("Sending failed: {error}", error=e)) from None
    return {"ok": True}


# ---------------------------------------------------------------- Protokoll


def _audit_query(user: str, action: str, start: float, end: float):
    q = select(AuditEntry).order_by(AuditEntry.id.desc())
    if user:
        q = q.where(AuditEntry.user == user)
    if action:
        q = q.where(AuditEntry.action == action)
    if start:
        q = q.where(AuditEntry.ts >= start)
    if end:
        q = q.where(AuditEntry.ts <= end)
    return q


@router.get("/audit")
def audit_list(user: str = "", action: str = "", start: float = 0, end: float = 0, before: int = 0, c: Ctx = Depends(auditor)):
    q = _audit_query(user, action, start, end)
    if before:
        q = q.where(AuditEntry.id < before)
    rows = c.db.scalars(q.limit(100)).all()
    # Angezeigt wird der Name aus dem Benutzerkonto, gefiltert und exportiert weiter nach Benutzername. Einträge von vor dem
    # Anlegen gehören zu einem gelöschten Konto, das den Benutzernamen früher hatte, und bekommen keinen Namen.
    names = {n: (d, since) for n, d, since in c.db.execute(
        select(User.username, User.display_name, User.created_at).where(User.username.in_({e.user for e in rows}), User.display_name != ""))}
    out = []
    for e in rows:
        user_, target, detail = (e.user, e.target, e.detail) if c.is_admin else audit.redact(e.user, e.action, e.target, e.detail)
        name, since = names.get(user_, ("", 0))
        out.append({"id": e.id, "ts": e.ts, "user": user_, "user_name": name if e.ts >= since - 5 else "", "ip": e.ip, "action": e.action,
                    "target": target, "detail": detail})
    return out


@router.get("/audit/verify")
def audit_verify(c: Ctx = Depends(auditor)):
    return audit.verify()


def _csv_safe(v) -> str:
    # Verhindert, dass Tabellenprogramme Zellinhalte als Formel ausführen.
    s = str(v)
    return "'" + s if s[:1] in "=+-@\t\r" and s else s


@router.get("/audit.csv")
def audit_csv(user: str = "", action: str = "", start: float = 0, end: float = 0, c: Ctx = Depends(auditor)):
    audit.by(c, "audit_exported")
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["id", _("time_unix"), _("user"), "ip", _("action"), _("target"), "detail", "hash"])
    for e in c.db.scalars(_audit_query(user, action, start, end)):
        user_, target, detail = (e.user, e.target, e.detail) if c.is_admin else audit.redact(e.user, e.action, e.target, e.detail)
        w.writerow([e.id, e.ts, _csv_safe(user_), e.ip, e.action, _csv_safe(target), _csv_safe(detail), e.hash])
    return StreamingResponse(iter(["﻿" + buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=" + _("ophanim-audit-log.csv")})


# ---------------------------------------------------------------- System


@router.get("/overview")
def overview(c: Ctx = Depends(ctx)):
    acc = permissions.access_map(c.db, c.user)
    cams = list(c.db.scalars(select(Camera).where(Camera.id.in_(acc)).order_by(Camera.position, Camera.name)))
    out = health.overview(c.db, cams)
    if c.is_admin:
        st = health.storage(c.db)
        out["storage"] = {k: v for k, v in st.items() if k != "per_camera"}
        out["findings"] = health.security_findings(c.db)
    return out


@router.get("/system/update")
def update_status(c: Ctx = Depends(admin)):
    return updates.status()


@router.post("/system/update/check")
def update_check(c: Ctx = Depends(admin)):
    updates.request_check(force=True)
    return updates.status()


@router.post("/system/update")
def update_start(c: Ctx = Depends(fresh_admin)):
    st = updates.request_update()
    if st.get("error") == "no_agent":
        raise HTTPException(409, _("The update helper is not set up on this server. Run sudo ./install.sh on the server once."))
    if st.get("error") == "running":
        raise HTTPException(409, _("An update is already running."))
    audit.by(c, "update_started", st["version"], st["available"].get("latest") or "")
    return st


@router.get("/system")
def system(c: Ctx = Depends(admin)):
    from ..services.manager import manager

    disk = psutil.disk_usage(str(settings.media_dir))
    usage = {
        cid: {"bytes": size or 0, "oldest": oldest}
        for cid, size, oldest in c.db.execute(
            select(Segment.camera_id, func.sum(Segment.size), func.min(Segment.start)).group_by(Segment.camera_id)
        )
    }
    return {
        "version": __version__, "cpu": psutil.cpu_percent(), "memory": psutil.virtual_memory().percent,
        "faces": {**faces.status(), "enabled": bool(appsettings.get("faces_enabled"))},
        "disk": {"total": disk.total, "used": disk.used, "percent": disk.percent},
        "recordings_bytes": sum(u["bytes"] for u in usage.values()), "usage": usage,
        "events": c.db.scalar(select(func.count(Event.id))), "go2rtc": manager.go2rtc.running,
        "detector": manager.detector.status(), "cameras": manager.status(), "public_url": settings.public_url,
        "started_at": manager.started_at, **_ops_status(),
    }


def _ops_status() -> dict:
    from ..services import ops

    ids, mails, devices = ops.recipients()
    return {
        "backup": {**(appsettings.get("backup_status") or {}), "dir": str(settings.backup_dir), "keep": ops.BACKUP_KEEP,
                   "count": len(ops.backups()), "hour": ops.BACKUP_HOUR},
        "notices": ops.notices.open(),
        "recipients": {"admins": len(ids), "mails": len(mails), "devices": devices, "smtp": bool(appsettings.get("smtp_host"))},
    }


@router.post("/system/backup-now")
async def backup_now(c: Ctx = Depends(fresh_admin)):
    from ..services import ops

    c.db.close()
    st = await asyncio.to_thread(ops.backup_now, _("manual, {user}", user=c.user.username))
    if not st["ok"]:
        raise HTTPException(500, _("The backup failed: {error}", error=st["error"]))
    return st


@router.post("/system/metrics-key")
def metrics_key(c: Ctx = Depends(fresh_admin)):
    """Neuer Schlüssel für die Metrik-Adresse. Ein alter gilt sofort nicht mehr. Er wird nur dieses eine Mal gezeigt."""
    from .metrics import token_mac

    token = new_token()
    renewed = bool(appsettings.get("metrics_token"))
    appsettings.update({"metrics_token": token_mac(token)})
    audit.by(c, "metrics_key_created", detail=_("replaces the old one") if renewed else "")
    return {"token": token}


@router.delete("/system/metrics-key")
def metrics_off(c: Ctx = Depends(fresh_admin)):
    appsettings.update({"metrics_token": ""})
    audit.by(c, "metrics_disabled")
    return {"ok": True}


@router.get("/system/backup")
def backup(c: Ctx = Depends(fresh_admin)):
    """Konsistente Kopie der Datenbank. Geheimnisse darin bleiben mit secret.key verschlüsselt."""
    tmp = Path(tempfile.mkdtemp()) / "ophanim-backup.db"
    src = sqlite3.connect(settings.data_dir / "ophanim.db")
    dst = sqlite3.connect(tmp)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    audit.by(c, "backup_downloaded")

    def cleanup():
        tmp.unlink(missing_ok=True)
        tmp.parent.rmdir()

    return FileResponse(tmp, filename="ophanim-backup.db", background=BackgroundTask(cleanup))
