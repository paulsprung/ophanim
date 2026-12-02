"""Einstiegspunkt: python -m ophanim.main"""

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from http.cookies import CookieError, SimpleCookie

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func, select

from . import __version__, i18n
from .config import settings
from .db import init_db, session
from .i18n import _
from .models import User

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("reolink_aio").setLevel(logging.ERROR)
log = logging.getLogger("ophanim")

init_db()

from .api import admin, auth, cameras, media, metrics, people  # noqa: E402  (braucht die angelegte Datenbank)
from .mcp_server import gate as mcp_gate  # noqa: E402
from .services.manager import manager  # noqa: E402


def _setup_token() -> None:
    """Schützt die Ersteinrichtung: Nur wer den Server betreut, kann den ersten Administrator anlegen."""
    with session() as db:
        if db.scalar(select(func.count(User.id))):
            return
    path = settings.data_dir / "setup-token"
    # Nach einer abgeschlossenen Einrichtung gilt der alte Code nie wieder, auch nicht, wenn die Datenbank verloren geht.
    if (settings.data_dir / "setup-done").exists() or not settings.setup_token:
        if not path.exists():
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
                fh.write(secrets.token_hex(8))
        settings.setup_token = path.read_text().strip()
    log.warning("First-time setup: open %s, setup code: %s", settings.public_url, settings.setup_token)


@asynccontextmanager
async def lifespan(_: FastAPI):
    _setup_token()
    starter = asyncio.create_task(manager.start())
    async with mcp_gate.prepare():
        yield
    if not starter.done():
        starter.cancel()
    await manager.stop()


app = FastAPI(title="Ophanim", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

# Stile nur aus eigenen Dateien. Einzelne style-Attribute setzt die Oberfläche selbst, eingeschleuste <style>-Blöcke laufen nicht.
CSP = (
    "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self'; style-src-attr 'unsafe-inline'; "
    "connect-src 'self'; worker-src 'self' blob:; manifest-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"content-security-policy", CSP.encode()),
    (b"x-frame-options", b"DENY"),
    (b"cross-origin-opener-policy", b"same-origin"),
    # Andere Seiten im selben Firmennetz dürfen weder Bilder noch Video von hier einbetten.
    (b"cross-origin-resource-policy", b"same-origin"),
    # Kamera nur für die eigene Seite: Damit lernt eine Person ihr Gesicht mit der Frontkamera ihres Handys ein.
    (b"permissions-policy", b"camera=(self), geolocation=(), microphone=(self), publickey-credentials-get=(self), publickey-credentials-create=(self)"),
    *([(b"strict-transport-security", b"max-age=31536000")] if settings.secure else []),
]


@app.middleware("http")
async def guard(request: Request, call_next):
    # Die Oberfläche schickt ihre Sprache mit. Fehlermeldungen dieser Anfrage kommen dann in dieser Sprache.
    lang_token = i18n.use(request.headers.get("x-ophanim-lang"))
    try:
        return await _guarded(request, call_next)
    finally:
        i18n.reset(lang_token)


async def _guarded(request: Request, call_next):
    # Schreibende Anfragen nur von der eigenen Seite. Der eigene Header erzwingt bei Fremdseiten einen CORS-Preflight.
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if (origin and origin != settings.public_url) or request.headers.get("x-ophanim") != "1":
            return JSONResponse({"detail": _("Request refused. Open Ophanim at {url}.", url=settings.public_url)}, 403)
    resp = await call_next(request)
    if request.url.path.startswith("/api/") and "cache-control" not in resp.headers:
        resp.headers["Cache-Control"] = "no-store"
    return resp


app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(cameras.router)
app.include_router(media.router)
app.include_router(metrics.router)
app.include_router(people.router)
app.include_router(people.enroll_router)


@app.get("/api/health")
def health():
    """Für Docker und Überwachung. Prüft, ob der Server arbeitet und die Datenbank antwortet. Verrät keine Version."""
    from sqlalchemy import text

    from .services import ops

    try:
        with session() as db:
            db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse({"ok": False, "reason": _("database")}, 503)
    if not ops.alive():
        return JSONResponse({"ok": False, "reason": _("stalled")}, 503)
    return {"ok": True}


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    if path.startswith("api/"):
        raise HTTPException(404, _("Not found."))
    root = settings.static_dir
    target = (root / path).resolve()
    if path and target.is_relative_to(root) and target.is_file():
        cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
        return FileResponse(target, headers={"Cache-Control": cache})
    index = root / "index.html"
    if not index.exists():
        raise HTTPException(503, _("The web interface has not been built (frontend/dist is missing)."))
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


_PEOPLE_SAMPLES = re.compile(r"/api/people/\d+/samples")
_ENROLL_FRAME = re.compile(r"/api/enroll/[A-Za-z0-9_\-]{1,200}/frame")
_ENROLL_CONSENT = re.compile(r"/api/enroll/[A-Za-z0-9_\-]{1,200}/consent")


class BodyLimit:
    """Bricht zu große Anfragen ab, bevor sie im Speicher landen."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        limit = 1024 * 1024
        path, method = scope["path"], scope["method"]
        # Große Uploads gibt es nur für Lagepläne und Fotos bekannter Personen, und nur für angemeldete Administratoren.
        # Alle anderen scheitern vor dem Einlesen.
        if method == "POST" and (path == "/api/plans" or _PEOPLE_SAMPLES.fullmatch(path)) and await asyncio.to_thread(_is_admin, scope):
            limit = 13 * 1024 * 1024
        # Einlernen mit dem Handy: ohne Anmeldung, nur mit dem Link. Jedes Bild höchstens 4 MB, die Unterschrift 512 kB.
        elif method == "POST" and _ENROLL_FRAME.fullmatch(path):
            limit = 4 * 1024 * 1024 + 64 * 1024  # Bild plus Rahmen des Formulars
        elif method == "POST" and _ENROLL_CONSENT.fullmatch(path):
            limit = 512 * 1024
        length = dict(scope["headers"]).get(b"content-length", b"0")
        if not length.isdigit() or int(length) > limit:
            return await self._refuse(scope, send)
        seen, refused, started = 0, False, False

        async def limited():
            nonlocal seen, refused
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > limit:
                    refused = True
                    return {"type": "http.disconnect"}
            return msg

        async def tracked(msg):
            nonlocal started
            if refused and not started:
                return
            started = True
            await send(msg)

        try:
            await self.inner(scope, limited, tracked)
        except Exception:
            if not refused:
                raise
        if refused and not started:
            await self._refuse(scope, send)

    async def _refuse(self, scope, send):
        # Diese Schicht liegt vor guard(), die Sprache der Anfrage kommt deshalb hier direkt aus dem Kopf.
        token = i18n.use(dict(scope["headers"]).get(b"x-ophanim-lang", b"").decode("latin-1") or None)
        try:
            body = json.dumps({"detail": _("The request is too large.")}).encode()
        finally:
            i18n.reset(token)
        await send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json"), (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})


def _is_admin(scope) -> bool:
    from .security import lookup_session

    try:
        jar = SimpleCookie(dict(scope["headers"]).get(b"cookie", b"").decode("latin-1"))
    except CookieError:
        return False
    morsel = jar.get(settings.cookie_name)
    if not morsel:
        return False
    with session() as db:
        found = lookup_session(db, morsel.value, touch=False)
        return bool(found and found[1].role == "admin")


class SecurityHeaders:
    """Setzt die Schutz-Kopfzeilen auf jede Antwort, auch auf Abweisungen und den KI-Zugang."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)

        async def wrapped(msg):
            if msg["type"] == "http.response.start":
                have = {k.lower() for k, _ in msg.get("headers", [])}
                msg = {**msg, "headers": [*msg.get("headers", []), *[h for h in SECURITY_HEADERS if h[0] not in have]]}
            await send(msg)

        await self.inner(scope, receive, wrapped)


class McpRoute:
    """Leitet /mcp vor allen anderen Schichten an den KI-Zugang weiter."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp":
            return await mcp_gate(scope, receive, send)
        await self.inner(scope, receive, send)


app.add_middleware(McpRoute)
app.add_middleware(BodyLimit)
app.add_middleware(SecurityHeaders)


def run() -> None:
    uvicorn.run(app, host=settings.host, port=settings.port, proxy_headers=True, forwarded_allow_ips=settings.trusted_proxies,
                access_log=False, server_header=False, ws_max_size=1024 * 1024, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    run()
