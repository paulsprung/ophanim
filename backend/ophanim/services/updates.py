"""Updates per Knopfdruck. Die App baut den Server nicht selbst um, sie läuft im Container und darf das nicht.

Ein Administrator drückt unter System auf Aktualisieren. Die App legt dann /data/ops/update.request an, auf dem Server
sieht systemd die Datei (ophanim-upgrade.path) und startet update.sh als root. update.sh schreibt Fortschritt, Log und
Ergebnis nach /ops, das die App nur lesen kann:

  agent.ready       der Helfer ist eingerichtet (install.sh)
  update.available  zuletzt nachgesehen: wie viele Änderungen warten, welche Version
  update.running    läuft gerade, mit Schritt (download, backup, build, restart, verify, rollback)
  update.log        Log des letzten Updates, während des Laufs .update-log.XXXXXX
  update.result     Ergebnis des letzten Updates

{"action": "check"} sieht nur nach, ob es eine neue Version gibt.
"""

import json
import os
import re
import tempfile
import time
from pathlib import Path

from .. import __version__
from ..config import settings

REQUEST = "update.request"
STALE = 3600  # länger ohne neuen Schritt: Der Lauf ist abgebrochen (Server neu gestartet), nicht mehr anzeigen
AUTO_CHECK = 12 * 3600
_LOG_NAME = re.compile(r"^\.update-log\.[A-Za-z0-9]+$")
_checked = {"at": 0.0}


def _ops() -> Path:
    return settings.ops_dir


def _inbox() -> Path:
    return settings.data_dir / "ops"


def agent_installed() -> bool:
    return (_ops() / "agent.ready").is_file()


def _read(name: str) -> dict | None:
    try:
        with open(_ops() / name, encoding="utf-8") as f:
            data = json.loads(f.read(256 * 1024))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _tail(name: str, lines: int = 80) -> list[str]:
    try:
        with open(_ops() / name, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 64 * 1024))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [line.rstrip()[:400] for line in text.splitlines()[-lines:]]


def _request() -> dict | None:
    try:
        with open(_inbox() / REQUEST, encoding="utf-8") as f:
            data = json.loads(f.read(4096))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or time.time() - float(data.get("requested_at") or 0) > STALE:
        return None
    return data


def _write_request(payload: dict) -> None:
    box = _inbox()
    box.mkdir(mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=box, prefix=".req.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, box / REQUEST)


def _running() -> dict | None:
    run = _read("update.running")
    if run and time.time() - float(run.get("stage_at") or run.get("started_at") or 0) > STALE:
        return None
    return run


def _pending_update() -> dict | None:
    req = _request()
    return req if req and req.get("action") != "check" else None


def request_update() -> dict:
    """Stößt das Update an. Gibt den neuen Stand zurück oder einen Grund, warum es nicht geht."""
    if not agent_installed():
        return {**status(), "error": "no_agent"}
    if _running() or _pending_update():
        return {**status(), "error": "running"}
    _write_request({"action": "update", "requested_at": int(time.time()), "from_version": __version__})
    return status()


def request_check(force: bool = False) -> bool:
    """Bittet update.sh, nachzusehen. Ohne force höchstens alle zwölf Stunden, mit force höchstens alle 20 Sekunden."""
    if not agent_installed() or _running() or _request():
        return False
    now = time.time()
    last = max(_checked["at"], float((_read("update.available") or {}).get("checked_at") or 0))
    if now - last < (20 if force else AUTO_CHECK):
        return False
    try:
        _write_request({"action": "check", "requested_at": int(now)})
    except OSError:
        return False
    _checked["at"] = now
    return True


def _build(avail: dict | None) -> dict | None:
    """Commit und Datum des Stands auf dem Server, für "build abc1234 · 27. Nov." auf der Seite.
    Nur wenn update.sh zuletzt dieselbe Version gesehen hat, die läuft."""
    if not avail or avail.get("current_version") != __version__:
        return None
    commit = str(avail.get("current") or "")
    if not re.fullmatch(r"[0-9a-f]{4,40}", commit):
        return None
    try:
        at = int(avail.get("current_at") or 0)
    except (TypeError, ValueError):
        at = 0
    return {"commit": commit[:7], "at": at or None}


def status() -> dict:
    run, pending = _running(), _pending_update()
    avail = _read("update.available")
    result = _read("update.result")
    log_name = str((run or {}).get("log") or "")
    log = _tail(log_name) if run and _LOG_NAME.match(log_name) else _tail("update.log")
    checked_at = float((avail or {}).get("checked_at") or 0)
    behind = int((avail or {}).get("behind") or 0) if avail and not avail.get("error") else 0
    return {
        "version": __version__,
        "agent_installed": agent_installed(),
        "running": bool(run),
        "pending": bool(pending) and not run,
        "stage": str((run or {}).get("stage") or ("queued" if pending else "")),
        "started_at": (run or {}).get("started_at") or (pending or {}).get("requested_at"),
        "checking": bool(_checked["at"]) and time.time() - _checked["at"] < 90 and checked_at < _checked["at"],
        "available": {
            "checked_at": int(checked_at) or None,
            "behind": behind,
            "latest": str((avail or {}).get("latest_version") or ""),
            "commits": [c for c in (avail or {}).get("commits") or [] if isinstance(c, dict)][:20],
            "repo": str((avail or {}).get("repo") or "") if str((avail or {}).get("repo") or "").startswith("https://github.com/") else "",
            "error": str((avail or {}).get("error") or ""),
            "detail": str((avail or {}).get("detail") or "")[:300],
        },
        "build": _build(avail),
        "last": result,
        "log": log,
        "server_time": int(time.time()),
    }
