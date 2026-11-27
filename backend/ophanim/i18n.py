"""Sprachen auf dem Server. Im Code steht Englisch, das ist auch die Vorgabe.

    raise HTTPException(400, _("That is not a valid email address."))
    _("Camera {name} is offline", name=cam.name)

Die Sprache einer Anfrage schickt die Oberfläche im Kopf x-ophanim-lang mit. Was ohne Anfrage entsteht (E-Mails, Push,
Systemmeldungen, Protokolleinträge des Systems), steht in der Sprache des Servers: Einstellung unter System, sonst die
bei der Installation gewählte (OPHANIM_LANG).
"""

import asyncio
from contextvars import Context, ContextVar

from .locales import PACKS

LANGS = ("en", "de")
_current: ContextVar[str | None] = ContextVar("ophanim_lang", default=None)


def server_lang() -> str:
    from . import appsettings
    from .config import settings

    v = appsettings.get("language") or settings.language
    return v if v in LANGS else "en"


def lang() -> str:
    return _current.get() or server_lang()


def use(value: str | None):
    """Setzt die Sprache für die laufende Anfrage. Unbekanntes wird ignoriert."""
    return _current.set(value if value in LANGS else None)


def reset(token) -> None:
    _current.reset(token)


def _(en: str, **kw) -> str:
    s = PACKS.get(lang(), {}).get(en, en)
    return s.format(**kw) if kw else s


def in_lang(code: str, en: str, **kw) -> str:
    """Übersetzung in eine bestimmte Sprache, etwa für die E-Mail an einen Benutzer mit eigener Sprache."""
    s = PACKS.get(code, {}).get(en, en)
    return s.format(**kw) if kw else s


def detached(coro) -> "asyncio.Task":
    """Hintergrundaufgabe ohne die Sprache der Anfrage, die sie gestartet hat.
    Sonst schriebe eine Aufnahme ihre Fehler in der Sprache dessen, der die Kamera zuletzt gespeichert hat."""
    return asyncio.create_task(coro, context=Context())
