"""Protokoll mit Prüfkette: Ändern, Löschen am Ende und Neuberechnen fallen bei der Prüfung auf.

Jeder Eintrag trägt eine Prüfsumme über sich und seinen Vorgänger. Die Prüfsumme braucht einen Schlüssel aus secret.key.
Wer nur die Datenbank ändern kann, kann die Kette also nicht neu berechnen. Der Stand des letzten Eintrags wird
zusätzlich festgehalten, damit abgeschnittene Einträge auffallen. Wer Root auf dem Server hat, hat auch den Schlüssel."""

import re
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from . import appsettings
from .db import now, session
from .models import AuditEntry, Setting
from .security import Ctx, mac

_lock = threading.Lock()


def _digest(e: AuditEntry) -> str:
    raw = "\x1f".join([e.prev_hash, f"{e.ts:.3f}", e.user, e.ip, e.action, e.target, e.detail])
    return mac(raw)


def _head(e: AuditEntry) -> dict:
    return {"id": e.id, "hash": e.hash, "mac": mac(f"head\x1f{e.id}\x1f{e.hash}")}


def log(user: str, ip: str, action: str, target: str = "", detail: str = "") -> None:
    with _lock, session() as db:
        last = db.scalar(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(1))
        e = AuditEntry(
            ts=round(now(), 3), user=user, ip=ip, action=action, target=target[:200], detail=detail[:2000],
            prev_hash=last.hash if last else "0" * 64, hash="",
        )
        e.hash = _digest(e)
        db.add(e)
        db.flush()
        head = db.get(Setting, "audit_head")
        if head:
            head.value = _head(e)
        else:
            db.add(Setting(key="audit_head", value=_head(e)))


def when(ts: float) -> str:
    """Zeitpunkt lesbar in der eingestellten Zeitzone."""
    return datetime.fromtimestamp(ts, ZoneInfo(appsettings.get("timezone"))).strftime("%d.%m.%Y %H:%M:%S")


def by(c: Ctx, action: str, target: str = "", detail: str = "") -> None:
    log(c.user.username, c.ip, action, target, detail)


def verify() -> dict:
    """Prüft die gesamte Kette. Der älteste vorhandene Eintrag ist der Anker, weil die Aufbewahrung alte Einträge löscht."""
    prev = None
    count = 0
    last = None
    with _lock, session() as db:
        for e in db.scalars(select(AuditEntry).order_by(AuditEntry.id)).yield_per(1000):
            if (prev is not None and e.prev_hash != prev) or _digest(e) != e.hash:
                return {"ok": False, "count": count, "broken_at": e.id, "reason": "changed"}
            prev = e.hash
            count += 1
            last = e
        head = db.get(Setting, "audit_head")
        h = head.value if head else None
        if h and mac(f"head\x1f{h.get('id')}\x1f{h.get('hash')}") != h.get("mac"):
            return {"ok": False, "count": count, "broken_at": h.get("id"), "reason": "head"}
        # Fehlen die neuesten Einträge, zeigt der festgehaltene Stand auf etwas, das es nicht mehr gibt.
        if (h or last) and (not h or not last or (h["id"], h["hash"]) != (last.id, last.hash)):
            return {"ok": False, "count": count, "broken_at": (last.id if last else 0), "reason": "truncated"}
    return {"ok": True, "count": count, "broken_at": None, "reason": ""}


# ---------------------------------------------------------------- Namen bekannter Personen

PERSON_ACTIONS = ("person_", "face_", "faces_", "enroll_link_")
_REF = re.compile(r"person #\d+")


def redact(user: str, action: str, target: str, detail: str) -> tuple[str, str, str]:
    """Blendet Namen bekannter Personen aus Einträgen aus, die vor dem Update geschrieben wurden. Damals standen Namen im
    Protokoll, heute nur die Nummer. Umschreiben lässt sich das alte Protokoll nicht, ohne die Hash-Kette zu brechen.
    Gilt für alle außer Administratoren: Prüfer, Export, KI-Schlüssel."""
    if not action.startswith(PERSON_ACTIONS):
        return user, target, detail
    if action == "face_recognized":
        # Früher "Name, event 12, 91 % match". Hinten stehen immer Ereignis und Wert, alles davor ist der Name.
        if not _REF.match(detail):
            parts = detail.rsplit(", ", 2)
            detail = ", ".join(["person", *parts[1:]]) if len(parts) == 3 else ""
        return user, target, detail
    if not _REF.fullmatch(target):
        target = "person"
    # Vom Handy kamen Einträge früher unter dem Namen der Person statt unter "enroll-link".
    if action == "face_consent" or (action == "face_added" and detail.startswith(("Phone", "Handy"))):
        user = "enroll-link"
    return user, target, detail
