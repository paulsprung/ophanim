"""Kryptografie, Passwörter, TOTP, Sitzungen und Ratenbegrenzung."""

import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import appsettings
from .config import settings
from .db import get_db, now
from .i18n import _
from .models import AuthSession, PushSubscription, User

# ---------------------------------------------------------------- Geheimnisse


def _load_key() -> bytes:
    path = settings.data_dir / "secret.key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    return path.read_bytes().strip()


_key = _load_key()
_fernet = Fernet(_key)
# Eigener Schlüssel für Prüfsummen, aus secret.key abgeleitet. Ohne ihn lässt sich nichts nachrechnen oder fälschen.
_mac_key = hashlib.sha256(b"ophanim-mac-v1:" + _key).digest()


def mac(value: str) -> str:
    """Prüfsumme mit Schlüssel. Wer nur die Datenbank hat, kann sie weder erraten noch neu berechnen."""
    return hmac.new(_mac_key, value.encode(), hashlib.sha256).hexdigest()


def encrypt(value: str) -> str:
    return _fernet.encrypt(value.encode()).decode() if value else ""


def decrypt(value: str | None) -> str:
    return _fernet.decrypt(value.encode()).decode() if value else ""


# Namen, die das System selbst als "Benutzer" ins Protokoll schreibt. Kein Konto darf so heißen.
RESERVED_USERNAMES = {"system", "enroll-link"}


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


# ---------------------------------------------------------------- Passwörter

_hasher = PasswordHasher()
# Gleicher Aufwand für unbekannte Benutzer, damit sich Namen nicht über die Antwortzeit erraten lassen.
_dummy_hash = _hasher.hash("dummy")
_COMMON = {"passwort", "password", "12345678", "qwertz", "qwerty", "videoueberwachung", "ophanim", "kamera"}


def hash_password(pw: str) -> str:
    return _hasher.hash(pw)


def verify_password(hash_: str | None, pw: str) -> bool:
    try:
        return _hasher.verify(hash_ or _dummy_hash, pw) and hash_ is not None
    except (VerificationError, InvalidHashError):
        return False


def check_password_policy(pw: str, username: str = "") -> None:
    if len(pw) < 12:
        raise HTTPException(400, _("The password needs at least 12 characters."))
    if len(pw) > 256:
        raise HTTPException(400, _("The password can have at most 256 characters."))
    low = pw.lower()
    if len(set(low)) < 5:
        raise HTTPException(400, _("The password uses too few different characters."))
    stripped = low.rstrip("0123456789!?.-_")
    if stripped in _COMMON or (username and username.lower() in low):
        raise HTTPException(400, _("The password is too easy to guess."))


# ---------------------------------------------------------------- TOTP und Wiederherstellungscodes


# Prüfen und Verbrauchen eines Codes geschieht unter einer Sperre, sonst gälte er bei gleichzeitigen Anfragen mehrfach.
mfa_lock = threading.Lock()


def verify_totp(user: User, code: str) -> bool:
    """Prüft den Code mit ±1 Zeitfenster und verhindert Wiederverwendung. Aufruf über consume_second_factor."""
    if not user.totp_secret:
        return False
    totp = pyotp.TOTP(decrypt(user.totp_secret))
    code = code.replace(" ", "")
    step_now = int(time.time()) // 30
    for step in (step_now - 1, step_now, step_now + 1):
        if hmac.compare_digest(totp.at(step * 30).encode(), code.encode()):
            if step <= user.totp_last_step:
                return False
            user.totp_last_step = step
            return True
    return False


def consume_second_factor(db: Session, user: User, code: str, recovery: bool = True) -> str | None:
    """„totp“ oder „recovery“, wenn der Code gilt. Danach ist er verbraucht und das ist festgeschrieben."""
    with mfa_lock:
        db.refresh(user, ["totp_secret", "totp_last_step", "recovery_codes"])
        kind = "totp" if verify_totp(user, code) else "recovery" if recovery and use_recovery_code(user, code) else None
        if kind:
            db.commit()
        return kind


def generate_recovery_codes() -> tuple[list[str], list[str]]:
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    codes = ["-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(2)) for _ in range(10)]
    return codes, [mac(c) for c in codes]


def use_recovery_code(user: User, code: str) -> bool:
    h = mac(code.strip().upper())
    if h in (user.recovery_codes or []):
        user.recovery_codes = [c for c in user.recovery_codes if c != h]
        return True
    return False


# ---------------------------------------------------------------- Ratenbegrenzung und Kurzzeitspeicher


class RateLimiter:
    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, t: float) -> None:
        """Vergisst abgelaufene Schlüssel, sobald es viele werden. Nur unter self._lock aufrufen."""
        if len(self._hits) > 10000:
            for k in [k for k, q in self._hits.items() if not q or q[-1] < t - self.window]:
                del self._hits[k]

    def check(self, key: str) -> None:
        t = time.monotonic()
        with self._lock:
            self._prune(t)
            q = self._hits[key]
            while q and q[0] < t - self.window:
                q.popleft()
            if len(q) >= self.limit:
                raise HTTPException(429, _("Too many attempts. Wait a few minutes and try again."))
            q.append(t)

    def full(self, key: str) -> bool:
        t = time.monotonic()
        with self._lock:
            return sum(1 for x in self._hits.get(key, ()) if x >= t - self.window) >= self.limit

    def add(self, key: str) -> None:
        try:
            self.check(key)
        except HTTPException:
            pass

    def take(self, key: str) -> float | None:
        """Prüft und belegt einen Platz in einem Schritt. None, wenn keiner mehr frei ist. Wer erst full() fragt und später
        add() ruft, lässt gleichzeitige Anfragen alle durch die Prüfung, bevor die erste zählt."""
        t = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and q[0] < t - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return None
            q.append(t)
            self._prune(t)
            return t

    def give_back(self, key: str, slot: float | None) -> None:
        """Gibt einen mit take() belegten Platz zurück, etwa wenn sich der Versuch als richtig herausstellt."""
        if slot is None:
            return
        with self._lock:
            q = self._hits.get(key)
            if q is not None:
                try:
                    q.remove(slot)
                except ValueError:
                    pass

    def clear(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def clear_prefix(self, prefix: str) -> None:
        with self._lock:
            for k in [k for k in self._hits if k.startswith(prefix)]:
                del self._hits[k]


login_limiter = RateLimiter(20, 300)
# Zweiter Faktor: eng je Benutzer und Adresse, weit je Benutzer. So sperrt niemand mit dem Passwort eines anderen dessen Codes.
mfa_limiter = RateLimiter(8, 300)
mfa_daily = RateLimiter(60, 86400)
mfa_user_daily = RateLimiter(200, 86400)
# Fehlversuche zählen je Benutzer und Adresse. So kann niemand von außen ein fremdes Konto gesperrt halten.
pair_failures = RateLimiter(5, 900)
user_failures = RateLimiter(100, 900)
# Falsche Passwörter in einer offenen Sitzung (Rückfrage, Passwort ändern). Nach zehn endet die Sitzung.
reauth_failures = RateLimiter(10, 900)
talk_limiter = RateLimiter(6, 300)
alarm_limiter = RateLimiter(6, 60)
command_limiter = RateLimiter(120, 60)


class Slots:
    """Begrenzt, wie viele Dinge ein Schlüssel gleichzeitig offen hat (Streams, Kamerabefehle)."""

    def __init__(self, limit: int):
        self.limit = limit
        self._open: dict[str, int] = defaultdict(int)
        self._lock = threading.Lock()

    def take(self, key: str) -> bool:
        with self._lock:
            if self._open[key] >= self.limit:
                return False
            self._open[key] += 1
            return True

    def give(self, key: str) -> None:
        with self._lock:
            self._open[key] -= 1
            if self._open[key] <= 0:
                del self._open[key]


live_slots = Slots(24)
feed_slots = Slots(6)
command_slots = Slots(4)


class EphemeralStore:
    """Einmal verwendbare Werte mit Ablaufzeit (Anmelde-Tickets, WebAuthn-Challenges)."""

    def __init__(self, ttl: float):
        self.ttl = ttl
        self._data: dict[str, tuple[float, Any, str]] = {}
        self._lock = threading.Lock()

    def put(self, value: Any, owner: str = "") -> str:
        """Mit owner bleibt je Besitzer nur der neueste Eintrag. Bei Überlauf fällt der älteste heraus."""
        key = new_token()
        t = time.monotonic()
        with self._lock:
            self._data = {k: v for k, v in self._data.items() if v[0] > t and not (owner and v[2] == owner)}
            while len(self._data) >= 5000:
                del self._data[next(iter(self._data))]
            self._data[key] = (t + self.ttl, value, owner)
        return key

    def get(self, key: str) -> Any | None:
        with self._lock:
            item = self._data.get(key)
        return item[1] if item and item[0] > time.monotonic() else None

    def pop(self, key: str) -> Any | None:
        with self._lock:
            item = self._data.pop(key, None)
        return item[1] if item and item[0] > time.monotonic() else None


tickets = EphemeralStore(300)
challenges = EphemeralStore(300)  # angemeldete Benutzer
auth_challenges = EphemeralStore(300)  # anonyme Passkey-Anmeldung

# ---------------------------------------------------------------- Sitzungen

FRESH_SECONDS = 15 * 60


def client_ip(request) -> str:
    return request.client.host if request.client else ""


def net_key(ip: str) -> str:
    """Schlüssel für Ratenbegrenzung. Bei IPv6 zählt das /64-Netz, sonst hätte ein Angreifer beliebig viele Adressen."""
    if ":" not in ip:
        return ip
    try:
        import ipaddress

        addr = ipaddress.ip_address(ip.split("%")[0])
        if addr.version == 6 and addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False).network_address) + "/64"
    except ValueError:
        return ip


def user_active(user: User) -> bool:
    return user.enabled and (user.expires_at is None or user.expires_at > now())


def needs_enrollment(user: User) -> bool:
    policy = appsettings.get("require_2fa")
    required = policy == "all" or (policy == "admins" and user.role in ("admin", "auditor"))
    return required and not user.has_2fa


DEVICE_DAYS = 180


def device_cookie_name() -> str:
    return "__Host-ophanim_dev" if settings.secure else "ophanim_dev"


def _device_mac(body: str, salt: str) -> str:
    return mac(f"device:{body}:{salt}")


def device_token(user: User, expires: int | None = None) -> str:
    """Gerätenachweis: Nummer, Ablauf und eine Prüfsumme, in die das Salz des Benutzers eingeht. Ein neues Salz
    (Passwortwechsel, Zurücksetzen) macht alle bisherigen Nachweise ungültig."""
    body = f"{user.id}.{expires or int(now() + DEVICE_DAYS * 86400)}"
    return f"{body}.{_device_mac(body, user.device_salt or '')}"


def new_device_salt(user: User) -> None:
    """Kein Browser gilt mehr als bekannt. Nach Passwortwechsel, Zurücksetzen des zweiten Faktors und Notzugang."""
    user.device_salt = secrets.token_hex(8)


def set_device_cookie(response: Response, user: User) -> None:
    response.set_cookie(
        device_cookie_name(), device_token(user), httponly=True, secure=settings.secure, samesite="strict", path="/",
        max_age=DEVICE_DAYS * 86400,
    )


def delete_device_cookie(response: Response) -> None:
    response.delete_cookie(device_cookie_name(), path="/", secure=settings.secure, httponly=True, samesite="strict")


def known_device(request: Request, user: User) -> bool:
    """Ein Browser, in dem sich dieser Benutzer schon einmal angemeldet hat. Für ihn gilt die Sperre des ganzen Kontos
    nicht, sonst könnte jeder im Netz mit ein paar falschen Passwörtern den echten Besitzer aussperren."""
    try:
        uid, exp, sig = request.cookies.get(device_cookie_name(), "").split(".")
        return (int(uid) == user.id and int(exp) > now()
                and hmac.compare_digest(sig, _device_mac(f"{uid}.{exp}", user.device_salt or "")))
    except ValueError:
        return False


def detach_ended_push(db: Session) -> None:
    """Push-Geräte, deren Sitzung abgelaufen ist, bleiben, gehören aber zu keiner Sitzung mehr.
    Sonst träfe ein später wiederverwendeter Sitzungsschlüssel ein fremdes Gerät."""
    db.execute(PushSubscription.__table__.update().where(
        PushSubscription.session_id.is_not(None), PushSubscription.session_id.not_in(select(AuthSession.id))
    ).values(session_id=None))


def end_session(db: Session, sess: AuthSession) -> None:
    """Abmelden oder Sitzung beenden: Push an dieses Gerät endet mit."""
    db.execute(PushSubscription.__table__.delete().where(
        PushSubscription.session_id == sess.id, PushSubscription.user_id == sess.user_id))
    db.delete(sess)


def create_session(db: Session, request: Request, response: Response, user: User, method: str) -> AuthSession:
    token = new_token()
    detach_ended_push(db)
    sess = AuthSession(
        token_hash=sha256(token), user_id=user.id, method=method, ip=client_ip(request),
        user_agent=request.headers.get("user-agent", "")[:300],
    )
    db.add(sess)
    user.failed_logins = 0
    user.last_login = now()
    db.commit()
    response.set_cookie(
        settings.cookie_name, token, httponly=True, secure=settings.secure, samesite="strict", path="/",
        max_age=int(appsettings.get("session_max_hours") * 3600),
    )
    set_device_cookie(response, user)
    return sess


def lookup_session(db: Session, token: str | None, touch: bool = True) -> tuple[AuthSession, User] | None:
    """touch=False für Prüfungen im Hintergrund: Ein offener Tab allein gilt nicht als Tätigkeit."""
    if not token:
        return None
    sess = db.scalar(select(AuthSession).where(AuthSession.token_hash == sha256(token)))
    if not sess:
        return None
    t = now()
    expired = (
        t - sess.created_at > appsettings.get("session_max_hours") * 3600
        or t - sess.last_seen > appsettings.get("session_idle_minutes") * 60
    )
    user = db.get(User, sess.user_id)
    if expired or not user or not user_active(user):
        db.delete(sess)
        db.commit()
        return None
    if touch and t - sess.last_seen > 30:
        sess.last_seen = t
        db.commit()
    return sess, user


@dataclass
class Ctx:
    user: User
    session: AuthSession
    ip: str
    db: Session

    @property
    def is_admin(self) -> bool:
        return self.user.role == "admin"


def ctx_enrolling(request: Request, db: Session = Depends(get_db, scope="function")) -> Ctx:
    """Angemeldet, auch wenn die Pflicht-2FA noch nicht eingerichtet ist."""
    found = lookup_session(db, request.cookies.get(settings.cookie_name))
    if not found:
        raise HTTPException(401, _("Not signed in."))
    return Ctx(user=found[1], session=found[0], ip=client_ip(request), db=db)


def ctx(c: Ctx = Depends(ctx_enrolling)) -> Ctx:
    if needs_enrollment(c.user):
        raise HTTPException(403, {"code": "enroll_2fa", "message": _("Set up a second factor first.")})
    return c


def admin(c: Ctx = Depends(ctx)) -> Ctx:
    if not c.is_admin:
        raise HTTPException(403, _("Only administrators can do this."))
    return c


def auditor(c: Ctx = Depends(ctx)) -> Ctx:
    if c.user.role not in ("admin", "auditor"):
        raise HTTPException(403, _("You do not have permission for this."))
    return c


def check_fresh(c: Ctx) -> None:
    if now() - c.session.auth_at > FRESH_SECONDS:
        raise HTTPException(403, {"code": "reauth", "message": _("Confirm your identity first.")})


def fresh(c: Ctx = Depends(ctx_enrolling)) -> Ctx:
    """Verlangt eine Anmeldung innerhalb der letzten 15 Minuten."""
    check_fresh(c)
    return c


def fresh_admin(c: Ctx = Depends(admin)) -> Ctx:
    check_fresh(c)
    return c
