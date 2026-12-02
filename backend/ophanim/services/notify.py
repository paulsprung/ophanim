"""Alarmregeln und Benachrichtigungen: Web-Push, E-Mail, Webhook, Aktionen an Kameras."""

import asyncio
import concurrent.futures
import base64
import hashlib
import hmac
import json
import logging
import re
import smtplib
import ssl
import time
from datetime import datetime
from urllib.parse import urlparse
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import httpx
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException, webpush
from sqlalchemy import select

from .. import appsettings, audit, permissions
from ..i18n import _
from ..config import settings
from ..db import now, session
from ..models import AlarmRule, Camera, Event, PushSubscription, User
from ..security import decrypt, encrypt, user_active
from . import schedule

log = logging.getLogger("ophanim.notify")

# Englisch; übersetzt wird erst bei der Verwendung (label_name), weil die Sprache beim Import noch nicht feststeht.
LABELS = {
    "motion": "Motion", "person": "Person", "vehicle": "Vehicle", "animal": "Animal", "face": "Face", "package": "Package",
    "line": "Line crossed", "intrusion": "Area entered", "loitering": "Loitering", "left_item": "Item left behind",
    "taken_item": "Item removed", "visitor": "Doorbell", "cry": "Crying", "offline": "Camera offline",
    "alarm": "Manual alarm", "bookmark": "Bookmark",
}


def label_name(label: str) -> str:
    return _(LABELS[label]) if label in LABELS else label


def vapid_public_key() -> str:
    if not appsettings.get("vapid_public"):
        key = ec.generate_private_key(ec.SECP256R1())
        raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        priv = key.private_numbers().private_value.to_bytes(32, "big")
        b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
        appsettings.update({"vapid_public": b64(raw), "vapid_private": encrypt(b64(priv))})
    return appsettings.get("vapid_public")


# Vorschaubilder in Push-Nachrichten lädt der Browser ohne Anmeldung, daher ein kurzlebiger, signierter Link.
def _sig(event_id: int, exp: int) -> str:
    key = hashlib.sha256((settings.data_dir / "secret.key").read_bytes() + b"push-image").digest()
    return hmac.new(key, f"{event_id}.{exp}".encode(), hashlib.sha256).hexdigest()


def image_token(event_id: int, ttl: int = 3600) -> str:
    exp = int(time.time()) + ttl
    return f"{event_id}.{exp}.{_sig(event_id, exp)}"


def check_image_token(token: str) -> int | None:
    try:
        eid, exp, sig = token.split(".")
        if int(exp) > time.time() and hmac.compare_digest(sig, _sig(int(eid), int(exp))):
            return int(eid)
    except ValueError:
        pass
    return None


# Nur die Push-Dienste der Browser-Hersteller. Sonst könnte jeder Benutzer den Server beliebige Adressen aufrufen lassen.
_PUSH_HOSTS = ("fcm.googleapis.com", "push.services.mozilla.com", "push.apple.com", "notify.windows.com")
# Eigener Vorrat an Threads, damit langsame Gegenstellen nie die Aufnahme ausbremsen.
_push_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="push")


def valid_push_endpoint(url: str) -> bool:
    p = urlparse(url)
    host = (p.hostname or "").lower()
    try:
        port_ok = p.port in (None, 443)
    except ValueError:
        return False
    return p.scheme == "https" and port_ok and "@" not in p.netloc and any(host == h or host.endswith("." + h) for h in _PUSH_HOSTS)


class _NoRedirect(requests.Session):
    """Folgt keinen Weiterleitungen und liest keine Antwortinhalte."""

    def request(self, method, url, **kw):
        kw["allow_redirects"] = False
        kw["stream"] = True
        with super().request(method, url, **kw) as r:
            r._content = b""
            return r


def _push_one(sub_id: int, data: dict, payload: str) -> None:
    if not valid_push_endpoint(data.get("endpoint", "")):
        return
    session_ = _NoRedirect()
    session_.trust_env = False
    try:
        webpush(data, payload, vapid_private_key=decrypt(appsettings.get("vapid_private")),
                vapid_claims={"sub": settings.public_url if settings.secure else "mailto:admin@localhost"}, ttl=600, timeout=8, requests_session=session_,
                headers={"Urgency": "high"})
    except WebPushException as e:
        if e.response is not None and e.response.status_code in (404, 410):
            with session() as db:
                if s := db.get(PushSubscription, sub_id):
                    db.delete(s)
        else:
            log.warning("Push failed: %s", e)
    except Exception as e:
        log.warning("Push failed: %s", e)


async def push(user_ids: list[int], title: str, body: str, url: str, image: str = "", tag: str = "") -> int:
    with session() as db:
        subs = [(s.id, s.data) for s in db.scalars(select(PushSubscription).where(PushSubscription.user_id.in_(user_ids)))]
    payload = json.dumps({"title": title, "body": body, "url": url, "image": image, "tag": tag})
    loop = asyncio.get_running_loop()
    await asyncio.gather(*(loop.run_in_executor(_push_pool, _push_one, i, d, payload) for i, d in subs))
    return len(subs)


def valid_email(addr: str) -> bool:
    return bool(re.fullmatch(r"[^\s@<>,;:\"\\]{1,64}@[A-Za-z0-9.-]{1,190}", addr))


def _send_mail(to: list[str], subject: str, text: str, image: bytes | None) -> None:
    cfg = appsettings.all_settings()
    if not cfg["smtp_host"]:
        raise RuntimeError(_("No mail server is set up."))
    messages = []
    for addr in to:
        if not valid_email(addr):
            continue
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, cfg["smtp_from"] or cfg["smtp_user"], addr
        msg.set_content(text)
        if image:
            msg.add_attachment(image, maintype="image", subtype="jpeg", filename=_("event.jpg"))
        messages.append(msg)
    if not messages:
        raise RuntimeError(_("No valid recipient address."))
    tls = ssl.create_default_context()
    if cfg["smtp_security"] == "tls":
        srv = smtplib.SMTP_SSL(cfg["smtp_host"], cfg["smtp_port"], timeout=15, context=tls)
    else:
        srv = smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], timeout=15)
    with srv:
        if cfg["smtp_security"] == "starttls":
            srv.starttls(context=tls)
        if cfg["smtp_user"]:
            srv.login(cfg["smtp_user"], decrypt(cfg["smtp_password"]))
        for msg in messages:
            try:
                srv.send_message(msg)
            except smtplib.SMTPRecipientsRefused as e:
                log.warning("Mail not delivered: %s", e)


async def send_mail(to: list[str], subject: str, text: str, image: bytes | None = None) -> None:
    await asyncio.to_thread(_send_mail, to, subject, text, image)


class AlarmEngine:
    def __init__(self):
        self._last: dict[tuple[int, int], float] = {}
        self.link = None  # Callable[[camera_id], ReolinkLink | None]

    async def handle(self, event_id: int, recognized: bool = False) -> None:
        """Prüft die Regeln für ein neues Ereignis. Regeln mit Personenfilter ("nur bekannte" oder "nur unbekannte")
        warten bei Personen, bis die Gesichtserkennung fertig ist; dann kommt dieser Aufruf ein zweites Mal mit recognized."""
        with session() as db:
            ev = db.get(Event, event_id)
            cam = db.get(Camera, ev.camera_id) if ev else None
            rules = list(db.scalars(select(AlarmRule).where(AlarmRule.enabled.is_(True)))) if cam else []
        if not cam:
            return
        armed = schedule.system_armed(now())
        for r in rules:
            if (r.camera_ids and cam.id not in r.camera_ids) or (r.labels and ev.label not in r.labels):
                continue
            waits = ev.label == "person" and r.people in ("known", "unknown")
            if waits != recognized:
                continue
            if waits and (r.people == "known") != (ev.person_id is not None):
                continue
            # Ausfälle werden immer gemeldet, auch unscharf.
            if r.only_armed and not armed and ev.label not in ("offline", "alarm"):
                continue
            if (r.zone and r.zone != ev.zone) or not schedule.active(r.schedule or [], now()):
                continue
            key = (r.id, cam.id)
            if now() - self._last.get(key, 0) < r.cooldown:
                continue
            self._last[key] = now()
            try:
                await self._run(r, ev, cam)
            except Exception:
                log.exception("Alarm rule %s", r.name)

    async def recognized(self, event_id: int) -> None:
        await self.handle(event_id, recognized=True)

    async def _run(self, r: AlarmRule, ev: Event, cam: Camera) -> None:
        acts = r.actions or {}
        when = datetime.fromtimestamp(ev.start, ZoneInfo(appsettings.get("timezone"))).strftime(_("%d/%m/%Y %H:%M:%S"))
        # Namen erkannter Personen sehen nur Administratoren, so steht es auf der Einwilligungsseite. Alle anderen
        # Empfänger lesen "Bekannte Person". Den Webhook richtet ein Administrator ein, er bekommt den Namen.
        named = None
        if ev.label == "person" and ev.person:
            named = f"{ev.person.name}: {cam.name}"
            title = f"{_('Known person')}: {cam.name}"
        elif ev.label == "person" and r.people == "unknown":
            title = f"{_('Unknown person')}: {cam.name}"
        else:
            title = f"{label_name(ev.label)}: {cam.name}"
        body = _("{time}, zone {zone}", time=when, zone=ev.zone) if ev.zone else when
        url = f"{settings.public_url}/live?k={cam.id}&t={int(ev.start)}"
        with session() as db:
            users = [u for u in db.scalars(select(User).where(User.id.in_(r.user_ids or []))) if user_active(u)]
            # Niemand bekommt Bilder von Kameras, die er nicht sehen darf.
            users = [u for u in users if permissions.has(db, u, cam.id, "live")]
            fresh = db.get(Event, ev.id)
            snap = settings.snapshots_dir / fresh.snapshot if fresh and fresh.snapshot else None
        image = snap.read_bytes() if snap and snap.exists() else None
        jobs = []
        # Zwei Gruppen, falls es einen Namen gibt: Administratoren mit Namen, alle anderen ohne.
        audiences = [([u for u in users if u.role == "admin"], named), ([u for u in users if u.role != "admin"], title)] if named else [(users, title)]
        if acts.get("push"):
            img = f"{settings.public_url}/api/push-image/{image_token(ev.id)}" if image else ""
            for group, text in audiences:
                if group:
                    jobs.append(push([u.id for u in group], text, body, url, img, f"ev-{ev.id}"))
        if acts.get("email"):
            for group, text in audiences:
                if to := [u.email for u in group if u.email]:
                    jobs.append(send_mail(to, f"[Ophanim] {text}", f"{text}\n{body}\n\n{url}\n", image))
        if acts.get("webhook") and appsettings.get("webhook_url"):
            jobs.append(self._webhook(r, ev, cam, named or title, body, url))
        if acts.get("lock"):
            jobs.append(asyncio.to_thread(self._lock, ev.id))
        link = self.link(cam.id) if self.link else None
        if link and link.online:
            if acts.get("siren"):
                jobs.append(link.siren(True, int(acts.get("siren_seconds") or 10)))
            if acts.get("spotlight"):
                jobs.append(self._light(link, int(acts.get("spotlight_seconds") or 60)))
            if isinstance(acts.get("preset"), int):
                jobs.append(link.goto_preset(acts["preset"]))
        for res in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(res, Exception):
                log.warning("Alarm rule %s: %s", r.name, res)
        audit.log("system", "", "alarm", cam.name, _("Rule “{rule}”, {label}, event {id}", rule=r.name, label=label_name(ev.label), id=ev.id))

    async def _light(self, link, seconds: int) -> None:
        await link.spotlight(True)

        async def off():
            await asyncio.sleep(seconds)
            await link.spotlight(False)

        asyncio.get_running_loop().create_task(off())

    async def _webhook(self, r, ev, cam, title, body, url) -> None:
        async with httpx.AsyncClient(timeout=10) as cl:
            res = await cl.post(appsettings.get("webhook_url"), json={
                "text": f"{title} ({body})", "title": title, "rule": r.name, "event_id": ev.id, "label": ev.label,
                "camera_id": cam.id, "camera": cam.name, "zone": ev.zone, "start": ev.start, "url": url,
                "person": ev.person.name if ev.person else None,
            })
            res.raise_for_status()

    def _lock(self, eid: int) -> None:
        with session() as db:
            if e := db.get(Event, eid):
                # Von einer Regel gesichert: Entsperren dürfen nur Administratoren (api/media.py, _check_lock).
                e.locked, e.locked_by, e.locked_by_rule, e.locked_by_id, e.locked_at = True, "system", True, None, now()
