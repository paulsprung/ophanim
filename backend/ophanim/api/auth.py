"""Ersteinrichtung, Anmeldung, Zwei-Faktor, Passkeys, eigene Sitzungen."""

import base64
import hmac
import io
import json
import logging
import re
import secrets
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import pyotp
import qrcode
import qrcode.image.svg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from webauthn import (
    generate_authentication_options, generate_registration_options, options_to_json,
    verify_authentication_response, verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement, UserVerificationRequirement,
)

from .. import appsettings, audit, i18n, permissions
from ..config import settings
from ..db import get_db, now
from ..i18n import _
from ..models import AuthSession, Invite, McpToken, Passkey, PushSubscription, User
from ..services import schedule
from ..services.notify import valid_email
from ..security import (
    RESERVED_USERNAMES,
    Ctx, auth_challenges, challenges, check_password_policy, client_ip, consume_second_factor, create_session, ctx, ctx_enrolling, decrypt, encrypt,
    end_session, fresh, generate_recovery_codes, hash_password, known_device, login_limiter, lookup_session, mfa_daily, mfa_limiter, mfa_user_daily,
    needs_enrollment, net_key, pair_failures, reauth_failures, sha256, tickets, user_active, user_failures, verify_password, verify_totp,
    delete_device_cookie, new_device_salt, set_device_cookie,
)

router = APIRouter(prefix="/api/auth")
log = logging.getLogger("ophanim.auth")
_NAME = re.compile(r"[A-Za-z0-9._@-]{1,64}")


def shown_name(name: str) -> str:
    """Benutzername fürs Protokoll. Was kein Name sein kann, wird nicht gespeichert: Das Feld füllt jeder Unangemeldete,
    und sein Inhalt landet später vor Menschen und vor der KI."""
    name = name.strip().lower()
    return name if _NAME.fullmatch(name) else _("(invalid)")


def revoke_everything(db: Session, uid: int) -> None:
    """Nach Sperre oder Zurücksetzen: Sitzungen, Push-Geräte und KI-Schlüssel eines Benutzers entfernen.
    Auch kein Browser gilt danach mehr als bekannt (neues Salz im Gerätenachweis)."""
    for model in (AuthSession, PushSubscription, McpToken):
        db.execute(delete(model).where(model.user_id == uid))
    user = db.get(User, uid)
    if user:
        new_device_salt(user)


def new_user(username: str, **kw) -> User:
    return User(username=username.strip().lower(), webauthn_id=secrets.token_bytes(32), recovery_codes=[], device_salt=secrets.token_hex(8), **kw)


def me_payload(c: Ctx) -> dict:
    u = c.user
    return {
        "id": u.id, "username": u.username, "display_name": u.display_name, "email": u.email, "role": u.role,
        "totp": bool(u.totp_secret), "passkeys": len(u.passkeys), "recovery_left": len(u.recovery_codes or []),
        "enroll_2fa": needs_enrollment(u), "session_id": c.session.id, "org_name": appsettings.get("org_name"),
        "layouts": u.layouts or [], "permissions": permissions.labels(),
        "armed": schedule.system_armed(now()), "armed_by_schedule": schedule.armed_by_schedule(now()), "timezone": appsettings.get("timezone"),
        "four_eyes_export": appsettings.get("four_eyes_export"), "passkeys_possible": settings.passkeys_possible,
        "camera_permissions": {cid: sorted(a.permissions) for cid, a in permissions.access_map(c.db, u).items()},
        "language": u.language or i18n.server_lang(), "language_own": u.language or "", "server_language": i18n.server_lang(),
    }


# ---------------------------------------------------------------- Ersteinrichtung


class SetupIn(BaseModel):
    token: str
    org_name: str = Field("", max_length=120)
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9._@-]+$")
    display_name: str = Field("", max_length=120)
    password: str

    @field_validator("username")
    @classmethod
    def _not_reserved(cls, v: str) -> str:
        # Diese Namen schreibt das System selbst ins Protokoll. Ein Konto mit gleichem Namen wäre dort nicht unterscheidbar.
        if v.strip().lower() in RESERVED_USERNAMES:
            raise ValueError(_("This username is reserved."))
        return v

    timezone: str = Field("", max_length=64)


@router.get("/state")
def state(db: Session = Depends(get_db, scope="function")):
    return {
        "setup_required": db.scalar(select(func.count(User.id))) == 0,
        "org_name": appsettings.get("org_name"),
        # Den Passkey-Knopf gibt es nur, wenn Passkeys hier gehen und mindestens einer eingerichtet ist.
        "passkeys_possible": settings.passkeys_possible and bool(db.scalar(select(func.count(Passkey.id)))),
        "language": i18n.server_lang(),
    }


@router.post("/setup")
def setup(body: SetupIn, request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    login_limiter.check(f"setup:{net_key(client_ip(request))}")
    if db.scalar(select(func.count(User.id))):
        raise HTTPException(409, _("Setup is already complete."))
    if not settings.setup_token or not hmac.compare_digest(body.token.strip().encode(), settings.setup_token.encode()):
        raise HTTPException(403, _("The setup code is wrong. You can find it in the output of install.sh or in the server log."))
    check_password_policy(body.password, body.username)
    user = new_user(body.username, display_name=body.display_name, role="admin", password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    first = {"org_name": body.org_name}
    try:
        if body.timezone:
            ZoneInfo(body.timezone)
            first["timezone"] = body.timezone
    except Exception:
        pass  # unbekannte Zeitzone des Browsers: Die Vorgabe bleibt.
    appsettings.update(first)
    # Der Code ist verbraucht. Ein späterer Neuanfang ohne Datenbank bekommt einen neuen.
    (settings.data_dir / "setup-done").touch()
    (settings.data_dir / "setup-token").unlink(missing_ok=True)
    settings.setup_token = ""
    create_session(db, request, response, user, "password")
    audit.log(user.username, client_ip(request), "setup", user.username)
    return {"ok": True}


# ---------------------------------------------------------------- Anmeldung


class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    ip = client_ip(request)
    login_limiter.check(net_key(ip))
    name = body.username.strip().lower()
    user = db.scalar(select(User).where(User.username == name))
    pair = f"{name}|{net_key(ip)}"
    # Die Sperre des ganzen Kontos gilt nicht für Browser, in denen sich der Benutzer schon angemeldet hat.
    # Je Adresse bleibt es bei fünf Versuchen.
    known = bool(user) and known_device(request, user)
    # Jeder Versuch belegt seinen Platz als Fehlversuch, bevor das Passwort geprüft wird, und gibt ihn zurück, wenn es
    # stimmt. So kommen gleichzeitige Versuche nicht alle an der Sperre vorbei, bevor der erste gezählt ist.
    # Eine Adresse, die schon gesperrt ist, zählt nicht weiter zur Sperre des ganzen Kontos.
    # Sonst könnte jemand von zwei Rechnern aus den echten Besitzer dauerhaft aussperren.
    pair_slot = pair_failures.take(pair)
    user_slot = user_failures.take(name) if pair_slot is not None else None
    locked = pair_slot is None or (user_slot is None and not known)
    ok = verify_password(user.password_hash if user else None, body.password)
    if ok:
        # Ein richtiges Passwort zählt nie als Fehlversuch, auch wenn die Anmeldung gesperrt bleibt.
        pair_failures.give_back(pair, pair_slot)
        user_failures.give_back(name, user_slot)
    if not user or locked or not ok or not user_active(user):
        if not ok and user and not locked:
            user.failed_logins += 1
            user.locked_until = now() + 900 if pair_failures.full(pair) or user_failures.full(user.username) else 0
            db.commit()
        audit.log(shown_name(body.username), ip, "login_failed", detail=_("locked") if locked else "")
        raise HTTPException(401, _("Wrong username or password. After too many attempts, sign-in is blocked for 15 minutes."))
    pair_failures.clear(pair)
    user.locked_until = 0
    db.commit()
    if user.has_2fa:
        methods = (["totp"] if user.totp_secret else []) + (["passkey"] if user.passkeys else [])
        return {"mfa": methods, "ticket": tickets.put(user.id)}
    create_session(db, request, response, user, "password")
    audit.log(user.username, ip, "login", detail=_("Password"))
    return {"ok": True}


class MfaIn(BaseModel):
    ticket: str
    code: str = Field(max_length=32)


@router.post("/login/code")
def login_code(body: MfaIn, request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    """Zweiter Schritt: TOTP oder Wiederherstellungscode."""
    user_id = tickets.get(body.ticket)
    if not user_id:
        raise HTTPException(401, _("The sign-in has expired. Start again."))
    net = net_key(client_ip(request))
    mfa_limiter.check(f"mfa:{user_id}|{net}")
    user = db.get(User, user_id)
    if not user or not user_active(user):
        raise HTTPException(401, _("The sign-in has expired. Start again."))
    mfa_daily.check(f"mfa:{user_id}|{net}")
    mfa_user_daily.check(f"mfa:{user_id}")
    method = consume_second_factor(db, user, body.code)
    if not method:
        audit.log(user.username, client_ip(request), "login_failed", detail=_("Second factor"))
        raise HTTPException(401, _("The code is wrong or has already been used."))
    tickets.pop(body.ticket)
    create_session(db, request, response, user, f"password+{method}")
    label = _("Password + authenticator app") if method == "totp" else _("Password + recovery code")
    audit.log(user.username, client_ip(request), "login", detail=label)
    return {"ok": True}


# ---------------------------------------------------------------- Passkeys


class PasskeyOptionsIn(BaseModel):
    ticket: str = ""


@router.post("/passkey/options")
def passkey_options(body: PasskeyOptionsIn, request: Request, db: Session = Depends(get_db, scope="function")):
    login_limiter.check(net_key(client_ip(request)))
    allow = None
    user_id = tickets.get(body.ticket) if body.ticket else None
    if user_id and (user := db.get(User, user_id)):
        allow = [PublicKeyCredentialDescriptor(id=p.credential_id) for p in user.passkeys]
    opts = generate_authentication_options(
        rp_id=settings.rp_id, allow_credentials=allow, user_verification=UserVerificationRequirement.REQUIRED
    )
    return {"state": auth_challenges.put(("auth", opts.challenge, user_id)), "options": json.loads(options_to_json(opts))}


class PasskeyVerifyIn(BaseModel):
    state: str
    credential: dict


def _verify_assertion(db: Session, body: PasskeyVerifyIn) -> User:
    entry = auth_challenges.pop(body.state)
    if not entry or entry[0] != "auth":
        raise HTTPException(401, _("The passkey request has expired. Try again."))
    try:
        raw_id = base64url_to_bytes(str(body.credential.get("rawId", "")))
    except Exception:
        raise HTTPException(400, _("Invalid passkey response.")) from None
    pk = db.scalar(select(Passkey).where(Passkey.credential_id == raw_id))
    user = db.get(User, pk.user_id) if pk else None
    if not pk or not user or not user_active(user) or (entry[2] and entry[2] != user.id):
        raise HTTPException(401, _("This passkey does not belong to an active account."))
    try:
        res = verify_authentication_response(
            credential=body.credential, expected_challenge=entry[1], expected_rp_id=settings.rp_id,
            expected_origin=settings.public_url, credential_public_key=pk.public_key,
            credential_current_sign_count=pk.sign_count, require_user_verification=True,
        )
    except (WebAuthnException, ValueError, KeyError, TypeError):
        raise HTTPException(401, _("The passkey could not be verified.")) from None
    pk.sign_count = res.new_sign_count
    pk.last_used = now()
    return user


@router.post("/passkey/verify")
def passkey_verify(body: PasskeyVerifyIn, request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    login_limiter.check(net_key(client_ip(request)))
    try:
        user = _verify_assertion(db, body)
    except HTTPException:
        audit.log("?", client_ip(request), "login_failed", detail="Passkey")
        raise
    create_session(db, request, response, user, "passkey")
    audit.log(user.username, client_ip(request), "login", detail="Passkey")
    return {"ok": True}


@router.post("/passkey/register/options")
def register_options(c: Ctx = Depends(fresh)):
    if not settings.passkeys_possible:
        raise HTTPException(400, _("Passkeys only work when Ophanim is opened by host name over HTTPS, not by IP address."))
    u = c.user
    opts = generate_registration_options(
        rp_id=settings.rp_id, rp_name=appsettings.get("org_name") or "Ophanim", user_name=u.username,
        user_id=u.webauthn_id, user_display_name=u.display_name or u.username,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=p.credential_id) for p in u.passkeys],
    )
    return {"state": challenges.put(("reg", opts.challenge, u.id), f"reg{u.id}"), "options": json.loads(options_to_json(opts))}


class RegisterIn(BaseModel):
    state: str
    credential: dict
    name: str = Field("Passkey", max_length=80)


@router.post("/passkey/register")
def register(body: RegisterIn, c: Ctx = Depends(fresh)):
    entry = challenges.pop(body.state)
    if not entry or entry[0] != "reg" or entry[2] != c.user.id:
        raise HTTPException(400, _("The request has expired. Try again."))
    try:
        res = verify_registration_response(
            credential=body.credential, expected_challenge=entry[1], expected_rp_id=settings.rp_id,
            expected_origin=settings.public_url, require_user_verification=True,
        )
    except (WebAuthnException, ValueError, KeyError, TypeError) as e:
        log.warning("Passkey from %s rejected: %s", c.user.username, e)
        raise HTTPException(400, _("The passkey could not be set up. Try again or use another device.")) from None
    first = not c.user.has_2fa
    transports = body.credential.get("response", {}).get("transports") or []
    c.db.add(Passkey(
        user_id=c.user.id, credential_id=res.credential_id, public_key=res.credential_public_key,
        sign_count=res.sign_count, name=body.name.strip() or "Passkey", transports=transports,
    ))
    codes = None
    if first:
        codes, c.user.recovery_codes = generate_recovery_codes()
    c.db.commit()
    audit.by(c, "passkey_added", c.user.username, body.name)
    return {"recovery_codes": codes}


@router.get("/passkeys")
def passkeys(c: Ctx = Depends(ctx_enrolling)):
    return [{"id": p.id, "name": p.name, "created_at": p.created_at, "last_used": p.last_used} for p in c.user.passkeys]


@router.delete("/passkeys/{pid}")
def delete_passkey(pid: int, c: Ctx = Depends(fresh)):
    pk = c.db.get(Passkey, pid)
    if not pk or pk.user_id != c.user.id:
        raise HTTPException(404, _("This passkey does not exist."))
    c.db.delete(pk)
    c.db.commit()
    audit.by(c, "passkey_removed", c.user.username, pk.name)
    return {"ok": True}


# ---------------------------------------------------------------- TOTP


@router.post("/totp/begin")
def totp_begin(c: Ctx = Depends(fresh)):
    secret = pyotp.random_base32()
    issuer = appsettings.get("org_name") or "Ophanim"
    uri = pyotp.TOTP(secret).provisioning_uri(name=c.user.username, issuer_name=issuer)
    buf = io.BytesIO()
    qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=12, border=2).save(buf)
    return {
        "state": challenges.put(("totp", secret, c.user.id), f"totp{c.user.id}"), "secret": secret,
        "qr": "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode(),
    }


class TotpIn(BaseModel):
    state: str
    code: str = Field(max_length=12)


@router.post("/totp/confirm")
def totp_confirm(body: TotpIn, c: Ctx = Depends(fresh)):
    entry = challenges.get(body.state)
    if not entry or entry[0] != "totp" or entry[2] != c.user.id:
        raise HTTPException(400, _("The setup has expired. Start again."))
    mfa_limiter.check(f"mfa:{c.user.id}")
    first = not c.user.has_2fa
    previous = c.user.totp_secret, c.user.totp_last_step
    c.user.totp_secret, c.user.totp_last_step = encrypt(entry[1]), 0
    if not verify_totp(c.user, body.code):
        c.user.totp_secret, c.user.totp_last_step = previous
        raise HTTPException(400, _("The code is wrong. Check that the time on your phone is correct."))
    challenges.pop(body.state)
    codes = None
    if first:
        codes, c.user.recovery_codes = generate_recovery_codes()
    c.db.commit()
    audit.by(c, "totp_enabled", c.user.username)
    return {"recovery_codes": codes}


@router.delete("/totp")
def totp_disable(c: Ctx = Depends(fresh)):
    c.user.totp_secret = None
    c.db.commit()
    audit.by(c, "totp_disabled", c.user.username)
    return {"ok": True}


@router.post("/recovery-codes")
def new_recovery(c: Ctx = Depends(fresh)):
    if not c.user.has_2fa:
        raise HTTPException(400, _("Set up a second factor first."))
    codes, c.user.recovery_codes = generate_recovery_codes()
    c.db.commit()
    audit.by(c, "recovery_codes_new", c.user.username)
    return {"recovery_codes": codes}


# ---------------------------------------------------------------- Identität bestätigen (Step-up)


class ReauthIn(BaseModel):
    password: str = Field("", max_length=256)
    code: str = Field("", max_length=32)
    state: str = ""
    credential: dict | None = None


def _limit_reauth(c: Ctx) -> None:
    mfa_limiter.check(f"reauth:{c.user.id}")
    mfa_user_daily.check(f"reauth:{c.user.id}")


def _wrong_secret(c: Ctx, password: bool) -> None:
    """Fehlversuch in einer offenen Sitzung. Ein falsches Passwort zählt zur Kontosperre wie bei der Anmeldung.
    Nach zehn Fehlversuchen endet die Sitzung: Wer am fremden Rechner rät, fliegt hinaus."""
    if password:
        user_failures.add(c.user.username)
    key = f"session:{c.session.id}"
    reauth_failures.add(key)
    if reauth_failures.full(key):
        reauth_failures.clear(key)
        end_session(c.db, c.session)
        c.db.commit()
        audit.by(c, "session_revoked", c.user.username, _("Too many wrong attempts"))
        raise HTTPException(401, _("Too many wrong attempts. You have been signed out."))


@router.post("/reauth")
def reauth(body: ReauthIn, c: Ctx = Depends(ctx_enrolling)):
    _limit_reauth(c)
    try:
        if body.credential:
            if _verify_assertion(c.db, PasskeyVerifyIn(state=body.state, credential=body.credential)).id != c.user.id:
                raise HTTPException(401, _("This passkey belongs to a different account."))
        else:
            if not verify_password(c.user.password_hash, body.password):
                _wrong_secret(c, password=True)
                raise HTTPException(401, _("The password is wrong."))
            # Wer TOTP hat, muss ihn auch hier angeben, sonst wäre das Passwort allein wieder genug.
            if c.user.totp_secret and not consume_second_factor(c.db, c.user, body.code, recovery=False):
                _wrong_secret(c, password=False)
                raise HTTPException(401, _("The code is wrong or has already been used."))
            if c.user.passkeys and not c.user.totp_secret:
                raise HTTPException(401, _("Confirm with your passkey."))
    except HTTPException:
        audit.by(c, "reauth_failed", c.user.username)
        raise
    c.session.auth_at = now()
    c.db.commit()
    return {"ok": True}


@router.get("/fresh")
def is_fresh(c: Ctx = Depends(fresh)):
    """Für Downloads: löst bei Bedarf zuerst die Rückfrage aus."""
    return {"ok": True}


# ---------------------------------------------------------------- Eigenes Konto


@router.get("/me")
def me(c: Ctx = Depends(ctx_enrolling)):
    return me_payload(c)


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    found = lookup_session(db, request.cookies.get(settings.cookie_name))
    if found:
        end_session(db, found[0])
        db.commit()
        audit.log(found[1].username, client_ip(request), "logout")
    response.delete_cookie(settings.cookie_name, path="/", secure=settings.secure, httponly=True, samesite="strict")
    # Auch der Gerätenachweis verschwindet aus diesem Browser. Ein neues Salz gibt es dafür nicht, das meldete auch alle
    # anderen bekannten Browser des Benutzers ab.
    delete_device_cookie(response)
    # Nichts Gesehenes bleibt im Zwischenspeicher des Browsers liegen, wichtig an geteilten Arbeitsplätzen.
    response.headers["Clear-Site-Data"] = '"cache"'
    return {"ok": True}


class PasswordIn(BaseModel):
    current: str = Field(max_length=256)
    new: str


@router.post("/password")
def change_password(body: PasswordIn, response: Response, c: Ctx = Depends(fresh)):
    """Verlangt eine frische Anmeldung, also auch den zweiten Faktor. Das Passwort allein reicht nicht."""
    _limit_reauth(c)
    if not verify_password(c.user.password_hash, body.current):
        audit.by(c, "reauth_failed", c.user.username, _("Password change"))
        _wrong_secret(c, password=True)
        raise HTTPException(401, _("The current password is wrong."))
    check_password_policy(body.new, c.user.username)
    c.user.password_hash = hash_password(body.new)
    # Wer das alte Passwort kannte, verliert alles, was er damit eingerichtet haben könnte. Nur diese Sitzung bleibt.
    c.db.execute(delete(AuthSession).where(AuthSession.user_id == c.user.id, AuthSession.id != c.session.id))
    c.db.execute(delete(McpToken).where(McpToken.user_id == c.user.id))
    c.db.execute(delete(PushSubscription).where(
        PushSubscription.user_id == c.user.id, (PushSubscription.session_id != c.session.id) | PushSubscription.session_id.is_(None)))
    # Andere Browser gelten nicht mehr als bekannt, dieser bekommt einen neuen Nachweis.
    new_device_salt(c.user)
    c.db.commit()
    set_device_cookie(response, c.user)
    audit.by(c, "password_changed", c.user.username)
    return {"ok": True}


class ProfileIn(BaseModel):
    display_name: str = Field("", max_length=120)
    email: str = Field("", max_length=200)
    language: str | None = Field(None, pattern="^(|en|de)$")


@router.put("/profile")
def profile(body: ProfileIn, c: Ctx = Depends(ctx)):
    if body.email and not valid_email(body.email):
        raise HTTPException(400, _("That is not a valid email address."))
    name = "".join(ch for ch in body.display_name if ch.isprintable()).strip()
    changed = body.email != (c.user.email or "")
    c.user.display_name, c.user.email = name, body.email
    if body.language is not None:
        c.user.language = body.language
    c.db.commit()
    if changed:  # dorthin gehen Alarmbilder
        audit.by(c, "email_changed", c.user.username, body.email)
    return {"ok": True}


class LayoutsIn(BaseModel):
    layouts: list[dict] = Field(max_length=30)


@router.put("/layouts")
def layouts(body: LayoutsIn, c: Ctx = Depends(ctx)):
    c.user.layouts = body.layouts
    c.db.commit()
    return {"ok": True}


@router.get("/sessions")
def sessions(c: Ctx = Depends(ctx_enrolling)):
    rows = c.db.scalars(select(AuthSession).where(AuthSession.user_id == c.user.id).order_by(AuthSession.last_seen.desc()))
    return [{
        "id": s.id, "created_at": s.created_at, "last_seen": s.last_seen, "ip": s.ip, "user_agent": s.user_agent,
        "method": s.method, "current": s.id == c.session.id,
    } for s in rows]


@router.delete("/sessions/{sid}")
def revoke_session(sid: int, c: Ctx = Depends(ctx_enrolling)):
    s = c.db.get(AuthSession, sid)
    if not s or s.user_id != c.user.id:
        raise HTTPException(404, _("This session does not exist."))
    end_session(c.db, s)
    c.db.commit()
    audit.by(c, "session_revoked", c.user.username)
    return {"ok": True}


# ---------------------------------------------------------------- Eigene Push-Geräte


@router.get("/push-devices")
def push_devices(c: Ctx = Depends(ctx_enrolling)):
    """Geräte, an die Alarme gehen. Die Adresse beim Push-Dienst bleibt auf dem Server."""
    agents = dict(c.db.execute(select(AuthSession.id, AuthSession.user_agent).where(AuthSession.user_id == c.user.id)).all())
    rows = c.db.scalars(select(PushSubscription).where(PushSubscription.user_id == c.user.id).order_by(PushSubscription.created_at.desc()))
    return [{
        "id": s.id, "created_at": s.created_at, "service": urlparse(s.endpoint).hostname or "",
        "user_agent": agents.get(s.session_id, ""), "current": s.session_id is not None and s.session_id == c.session.id,
    } for s in rows]


class PushCheckIn(BaseModel):
    endpoint: str = Field(max_length=1000)


@router.post("/push-devices/check")
def push_device_check(body: PushCheckIn, c: Ctx = Depends(ctx_enrolling)):
    """Ob die Push-Anmeldung dieses Browsers zum angemeldeten Benutzer gehört. An geteilten Rechnern kann sie einem anderen gehören."""
    s = c.db.scalar(select(PushSubscription.id).where(PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == c.user.id))
    return {"mine": s is not None}


@router.delete("/push-devices/{pid}")
def delete_push_device(pid: int, c: Ctx = Depends(ctx_enrolling)):
    s = c.db.get(PushSubscription, pid)
    if not s or s.user_id != c.user.id:
        raise HTTPException(404, _("This device does not exist."))
    service = urlparse(s.endpoint).hostname or ""
    c.db.delete(s)
    c.db.commit()
    audit.by(c, "push_device_removed", c.user.username, service)
    return {"ok": True}


# ---------------------------------------------------------------- Einladung


def _invite(db: Session, token: str) -> tuple[Invite, User]:
    inv = db.scalar(select(Invite).where(Invite.token_hash == sha256(token)))
    user = db.get(User, inv.user_id) if inv else None
    if not inv or not user or inv.expires_at < now() or not user_active(user):
        raise HTTPException(404, _("The link has expired or has already been used. Ask an administrator for a new one."))
    return inv, user


@router.get("/invite/{token}")
def invite_info(token: str, request: Request, db: Session = Depends(get_db, scope="function")):
    login_limiter.check(net_key(client_ip(request)))
    _, user = _invite(db, token)
    return {"username": user.username, "display_name": user.display_name}


class InviteIn(BaseModel):
    password: str


@router.post("/invite/{token}")
def accept_invite(token: str, body: InviteIn, request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    login_limiter.check(net_key(client_ip(request)))
    inv, user = _invite(db, token)
    check_password_policy(body.password, user.username)
    user.password_hash = hash_password(body.password)
    user.locked_until = 0
    user.failed_logins = 0
    db.delete(inv)
    revoke_everything(db, user.id)
    db.commit()
    audit.log(user.username, client_ip(request), "invite_accepted", user.username)
    # Ein zurückgesetztes Passwort hebt den zweiten Faktor nicht auf.
    if user.has_2fa:
        return {"ok": True, "login": True}
    create_session(db, request, response, user, "invite")
    return {"ok": True, "login": False}


__all__ = ["router", "new_user", "decrypt"]
