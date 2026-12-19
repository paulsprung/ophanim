"""Systemweite Einstellungen mit Standardwerten, im Speicher gehalten."""

import threading
from typing import Any

from .db import session
from .models import Setting

DEFAULTS: dict[str, Any] = {
    "org_name": "",
    "language": "",
    "update_status": {},  # letzte Prüfung auf eine neue Version  # leer heißt: wie bei der Installation gewählt (OPHANIM_LANG)
    "timezone": "Europe/Berlin",
    "require_2fa": "all",  # off | admins | all
    "session_idle_minutes": 60,
    "session_max_hours": 12,
    "four_eyes_export": False,
    "export_quota_gb": 50,
    "export_days": 14,
    "max_disk_percent": 90,
    "audit_days": 365,
    "armed": False,
    "arm_schedule": [],  # überschreibt "armed" nicht, sondern schärft zusätzlich
    "disarmed_until": 0.0,  # von Hand unscharf, obwohl der Zeitplan gerade scharf schaltet: gilt bis zum Ende dieses Fensters
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_security": "starttls",  # starttls | tls | none
    "smtp_user": "",
    "smtp_password": "",  # verschlüsselt
    "smtp_from": "",
    "webhook_url": "",
    "mcp_enabled": False,
    "vapid_private": "",  # verschlüsselt
    "vapid_public": "",
    "backup_status": {},  # letzte nächtliche Sicherung
    "notices": {},  # gemeldete Systemprobleme, damit nach einem Neustart nichts doppelt kommt
    "key_saved": False,  # secret.key liegt getrennt gesichert
    "metrics_token": "",
    "faces_enabled": False,  # Gesichtserkennung bekannter Personen, zusätzlich je Kamera einzuschalten  # Prüfsumme des Schlüssels für /api/metrics, leer heißt aus
}
SECRET = {"smtp_password", "vapid_private"}

_cache: dict[str, Any] | None = None
_lock = threading.Lock()


def _load() -> dict[str, Any]:
    global _cache
    with _lock:
        if _cache is None:
            with session() as db:
                row = db.get(Setting, "app")
                _cache = {**DEFAULTS, **(row.value if row else {})}
        return _cache


def get(key: str) -> Any:
    return _load()[key]


def all_settings() -> dict[str, Any]:
    return dict(_load())


def update(values: dict[str, Any]) -> None:
    global _cache
    _load()
    with _lock:
        merged = {**(_cache or DEFAULTS), **values}
        with session() as db:
            row = db.get(Setting, "app")
            if row:
                row.value = merged
            else:
                db.add(Setting(key="app", value=merged))
        _cache = merged
