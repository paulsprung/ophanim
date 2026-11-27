"""Hinweis auf neue Versionen. Fragt GitHub nach dem neuesten Release, zweimal am Tag und auf Knopfdruck.

Gesendet wird nichts außer der Anfrage selbst. Aktualisiert wird nicht von hier aus: Ophanim läuft im Container und darf
den Server nicht umbauen. Der Hinweis führt zur Release-Seite, das Update macht ein Administrator mit install.sh.

OPHANIM_UPDATE_REPO   "besitzer/name" auf GitHub, leer schaltet die Prüfung ab
OPHANIM_UPDATE_TOKEN  nur für private Repositories: ein Token, das Releases lesen darf
"""

import logging
import re

import requests

from .. import __version__, appsettings
from ..config import settings
from ..db import now

log = logging.getLogger(__name__)
EVERY = 12 * 3600


def _ver(v: str) -> tuple[int, ...]:
    """'v1.12.0' → (1, 12, 0). Unlesbares zählt als 0, damit nie fälschlich ein Update gemeldet wird."""
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def status() -> dict:
    st = appsettings.get("update_status") or {}
    latest = st.get("latest", "")
    return {
        "enabled": bool(settings.update_repo), "current": __version__, "latest": latest,
        "available": bool(latest) and _ver(latest) > _ver(__version__),
        "url": st.get("url") or (f"https://github.com/{settings.update_repo}/releases" if settings.update_repo else ""),
        "checked_at": st.get("checked_at", 0), "error": st.get("error", ""),
    }


def check(force: bool = False) -> dict:
    """Blockiert bis zu 10 Sekunden. Im Hintergrund oder per to_thread aufrufen."""
    repo = settings.update_repo
    st = appsettings.get("update_status") or {}
    if not repo or (not force and now() - st.get("checked_at", 0) < EVERY):
        return status()
    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"Ophanim/{__version__}"}
    if settings.update_token:
        headers["Authorization"] = f"Bearer {settings.update_token}"
    try:
        r = requests.get(f"https://api.github.com/repos/{repo}/releases/latest", headers=headers, timeout=10)
        if r.status_code == 404:
            raise RuntimeError("No release found. Is the repository private? Then set OPHANIM_UPDATE_TOKEN.")
        r.raise_for_status()
        data = r.json()
        new = {"latest": str(data.get("tag_name", ""))[:40], "url": str(data.get("html_url", ""))[:300], "checked_at": now(), "error": ""}
        if not new["url"].startswith("https://github.com/"):
            new["url"] = f"https://github.com/{repo}/releases"
    except Exception as e:  # Ohne Internet oder bei Ausfall von GitHub bleibt der letzte Stand stehen.
        log.info("Update check failed: %s", e)
        new = {**st, "checked_at": now(), "error": str(e)[:200]}
    appsettings.update({"update_status": new})
    return status()
