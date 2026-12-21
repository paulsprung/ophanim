"""Startet und überwacht go2rtc. Nur go2rtc spricht mit den Kameras, alle anderen lesen von ihm."""

import asyncio
import json
import logging
import os
import re
import secrets
from urllib.parse import quote, urlparse

import httpx

from .. import i18n
from ..config import settings
from ..i18n import _
from ..models import Camera
from ..security import decrypt

log = logging.getLogger("ophanim.go2rtc")

_HOST = re.compile(r"^[A-Za-z0-9.\-]{1,253}$|^\[[0-9A-Fa-f:]+\]$")
_SCHEMES = {"rtsp", "rtsps", "rtmp", "http", "https"}


def valid_host(host: str) -> bool:
    return bool(_HOST.fullmatch(host))


def valid_stream_url(url: str) -> bool:
    """go2rtc kennt auch exec: und ähnliche Quellen. Erlaubt sind hier nur reine Netzwerk-Streams."""
    if not url or any(ch in url for ch in "#\r\n\t \"'`{}") or not url.isprintable():
        return False
    p = urlparse(url)
    return p.scheme in _SCHEMES and bool(p.hostname)


def valid_path(path) -> bool:
    return isinstance(path, str) and bool(re.fullmatch(r"/[\w./?=&-]{0,200}", path, re.ASCII))


def sources(cam: Camera) -> dict[str, str]:
    """Quell-Adressen für Haupt- und Nebenstream."""
    if cam.kind == "rtsp":
        main = decrypt(cam.main_url)
        return {"main": main, "sub": decrypt(cam.sub_url) or main}
    user, pw = quote(cam.username, safe=""), quote(decrypt(cam.password), safe="")
    if cam.transport == "flv":
        # Kein %-Format: Benutzer und Passwort sind schon prozentkodiert und würden es zerlegen.
        return {s: f"http://{cam.host}/flv?port=1935&app=bcs&stream=channel{cam.channel}_{s}.bcs&user={user}&password={pw}" for s in ("main", "sub")}
    paths = {k: v for k, v in ((cam.info or {}).get("rtsp_paths") or {}).items() if valid_path(v)}
    port = (cam.info or {}).get("rtsp_port")
    port = port if isinstance(port, int) and 1 <= port <= 65535 else 554
    return {s: f"rtsp://{user}:{pw}@{cam.host}:{port}{paths.get(s) or f'/Preview_{cam.channel + 1:02d}_{s}'}" for s in ("main", "sub")}


def stream_name(cam_id: int, quality: str) -> str:
    return f"cam{cam_id}_{quality}"


# Quelle der Ziel-Streams einer Kamera mit Privatzone. go2rtc nimmt eingespeiste Bilder nur unter einem Namen an, den es
# kennt, und ein Stream braucht eine Quelle. Diese führt absichtlich ins Leere: Läuft das Weichzeichnen nicht, gibt es
# kein Bild, und go2rtc greift nie auf das Original zurück.
NOWHERE = "rtsp://127.0.0.1:1/ophanim-privacy"


def redact(text: str) -> str:
    """Zugangsdaten aus Stream-Adressen gehören nicht ins Log."""
    text = re.sub(r"//[^/@\s]+@", "//***@", text)
    return re.sub(r"(password|user)=[^&\s\"]+", r"\1=***", text)


class Go2rtc:
    """Eine go2rtc-Instanz. Die Hauptinstanz liefert Bild und Aufnahme und hat kein WebRTC.
    Durchsagen laufen in einer zweiten Instanz (talk=True): Nur sie öffnet den WebRTC-Port,
    und nur sie wird neu gestartet, wenn eine Sprechverbindung hängen bleibt. Die Aufnahme merkt davon nichts."""

    def __init__(self, talk: bool = False):
        self.talk = talk
        self.proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None
        self._streams: dict[str, str] = {}
        self._stopping = False
        self._port = settings.go2rtc_api_port + (1 if talk else 0)
        self._api = f"http://127.0.0.1:{self._port}"
        self._lock = asyncio.Lock()
        # Auch lokale Prozesse brauchen Zugangsdaten, damit eine umgeleitete Anfrage nichts steuern kann.
        self._auth = ("ophanim", secrets.token_urlsafe(24))

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def rtsp_url(self, cam_id: int, quality: str, audio: bool = False) -> str:
        return f"rtsp://127.0.0.1:{settings.go2rtc_rtsp_port}/{stream_name(cam_id, quality)}?video" + ("&audio" if audio else "")

    def publish_url(self, cam_id: int, quality: str) -> str:
        return f"rtsp://127.0.0.1:{settings.go2rtc_rtsp_port}/{stream_name(cam_id, quality)}"

    def raw_url(self, cam_id: int, quality: str) -> str:
        """Original einer Kamera mit Privatzone, ohne Parameter. Nur das Weichzeichnen und die Erkennung lesen es."""
        return f"rtsp://127.0.0.1:{settings.go2rtc_rtsp_port}/{stream_name(cam_id, quality + '_raw')}"

    def ws_url(self, cam_id: int, quality: str) -> str:
        return f"ws://127.0.0.1:{self._port}/api/ws?src={stream_name(cam_id, quality)}"

    @property
    def ws_headers(self) -> dict[str, str]:
        import base64

        return {"Authorization": "Basic " + base64.b64encode(":".join(self._auth).encode()).decode()}

    async def drop_talk(self, cam_id: int) -> None:
        """Beendet eine Durchsage sicher. go2rtc hält die WebRTC-Verbindung sonst offen, auch wenn der Steuerkanal zu ist."""
        await asyncio.sleep(2)
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False, auth=self._auth) as cl:
                r = await cl.get(f"{self._api}/api/streams", params={"src": stream_name(cam_id, "talk")})
                busy = r.status_code == 200 and bool(r.json().get("consumers"))
        except (httpx.HTTPError, ValueError):
            busy = True
        if busy and self.running and self.talk:
            log.warning("Talk to camera %s was not ended, restarting the talk instance", cam_id)
            self.proc.terminate()

    def _streams_for(self, cam: Camera) -> dict[str, str]:
        src = sources(cam)
        if self.talk:
            return {stream_name(cam.id, "talk"): src["sub"]}
        from .privacy import zones_of

        if zones_of(cam):
            # Originale unter eigenem Namen, die gewohnten Namen bekommen das weichgezeichnete Bild. Siehe privacy.py.
            return {
                stream_name(cam.id, "main_raw"): src["main"],
                stream_name(cam.id, "sub_raw"): src["sub"],
                stream_name(cam.id, "main"): NOWHERE,
                stream_name(cam.id, "sub"): NOWHERE,
                # Der weichgezeichnete Hauptstream ist schon H.264. Nur durchreichen: Ein Umrechnen hieße, das ganze Bild
                # ein zweites Mal zu dekodieren und zu kodieren, und der Browser bliebe bei „Connecting“ stehen.
                stream_name(cam.id, "h264"): f"rtsp://127.0.0.1:{settings.go2rtc_rtsp_port}/{stream_name(cam.id, 'main')}",
            }
        return {
            stream_name(cam.id, "main"): src["main"],
            stream_name(cam.id, "sub"): src["sub"],
            # Wird erst gestartet, wenn ein Browser kein H.265 kann.
            stream_name(cam.id, "h264"): f"ffmpeg:{stream_name(cam.id, 'main')}#video=h264#height=1080",
        }

    def _write_config(self) -> str:
        api = {
            "listen": f"127.0.0.1:{self._port}",
            "username": self._auth[0],
            "password": self._auth[1],
            "local_auth": True,
            "allow_paths": ["/api", "/api/streams", "/api/ws", "/api/frame.jpeg"],
        }
        if self.talk:
            cfg = {
                "app": {"modules": ["api", "ws", "http", "rtsp", "rtmp", "webrtc"]},
                "log": {"level": "warn", "format": "text"},
                "api": api,
                "rtsp": {"listen": ""},
                "rtmp": {"listen": ""},
                "webrtc": {"listen": f":{settings.webrtc_port}", "candidates": settings.webrtc_candidates, "ice_servers": []},
                "streams": self._streams,
            }
        else:
            cfg = {
                "app": {"modules": ["api", "ws", "http", "rtsp", "rtmp", "mp4", "mjpeg", "ffmpeg", "exec"]},
                "log": {"level": "warn", "format": "text"},
                "api": api,
                "rtsp": {"listen": f"127.0.0.1:{settings.go2rtc_rtsp_port}"},
                "rtmp": {"listen": ""},
                "ffmpeg": {"bin": settings.ffmpeg_bin},
                "exec": {"allow_paths": [settings.ffmpeg_bin]},
                "streams": self._streams,
            }
        # go2rtc ergänzt die Datei selbst und braucht dafür Blockstil. Die Werte sind JSON und damit sicher maskiert.
        lines = []
        for section, value in cfg.items():
            lines.append(f"{section}:")
            lines += [f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in value.items()]
        path = settings.run_dir / ("go2rtc-talk.yaml" if self.talk else "go2rtc.yaml")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return str(path)

    async def start(self, cameras: list[Camera]) -> None:
        for cam in cameras:
            try:
                self._streams.update(self._streams_for(cam))
            except Exception:  # eine kaputt eingerichtete Kamera darf die anderen nicht mitreißen
                log.exception("Camera %s has no usable stream address and stays off", cam.id)
        self._task = i18n.detached(self._supervise())
        for _i in range(50):
            if await self._alive():
                await self._check_locked()
                return
            await asyncio.sleep(0.1)
        log.error("go2rtc does not respond, %s", "talk is not available" if self.talk else "live view and recording are not available")

    async def _check_locked(self) -> None:
        """Ältere go2rtc-Versionen kennen local_auth nicht und wären lokal ohne Passwort steuerbar. So eine Version läuft hier nicht."""
        try:
            async with httpx.AsyncClient(timeout=2, trust_env=False) as cl:
                code = (await cl.get(f"{self._api}/api/streams")).status_code
        except httpx.HTTPError:
            return
        if code != 401:
            log.critical("go2rtc accepts requests without credentials (status %s). This version is too old and is stopped.", code)
            await self.stop()

    async def _alive(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2, trust_env=False, auth=self._auth) as cl:
                return (await cl.get(f"{self._api}/api")).status_code == 200
        except httpx.HTTPError:
            return False

    async def _supervise(self) -> None:
        delay = 1
        while not self._stopping:
            try:
                self.proc = await asyncio.create_subprocess_exec(
                    settings.go2rtc_bin, "-config", self._write_config(),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                )
            except OSError as e:
                log.error("go2rtc could not be started: %s", e)
                await asyncio.sleep(30)
                continue
            started = asyncio.get_running_loop().time()
            async for line in self.proc.stdout:
                log.info("%s", redact(line.decode(errors="replace").rstrip()))
            await self.proc.wait()
            if self._stopping:
                return
            delay = 1 if asyncio.get_running_loop().time() - started > 60 else min(delay * 2, 30)
            log.warning("go2rtc exited (code %s), restarting in %ss", self.proc.returncode, delay)
            await asyncio.sleep(delay)

    async def stop(self) -> None:
        self._stopping = True
        if self.running:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except TimeoutError:
                self.proc.kill()
        if self._task:
            self._task.cancel()

    async def apply(self, cam: Camera) -> None:
        """Streams einer Kamera anlegen oder ersetzen, ohne die anderen zu unterbrechen."""
        wanted = self._streams_for(cam)
        async with self._lock:
            async with httpx.AsyncClient(timeout=5, trust_env=False, auth=self._auth) as cl:
                # Privatzone entfernt: die Originale unter eigenem Namen verschwinden.
                for q in ("main_raw", "sub_raw"):
                    name = stream_name(cam.id, q)
                    if name not in wanted and self._streams.pop(name, None):
                        await cl.delete(f"{self._api}/api/streams", params={"src": name})
                for name, src in wanted.items():
                    if self._streams.get(name) == src:
                        continue
                    if name in self._streams:
                        await cl.delete(f"{self._api}/api/streams", params={"src": name})
                    r = await cl.put(f"{self._api}/api/streams", params={"name": name, "src": src})
                    if r.status_code >= 400:
                        log.error("Stream %s was rejected: %s", name, redact(r.text[:200]))
                    self._streams[name] = src

    async def remove(self, cam_id: int) -> None:
        async with self._lock:
            async with httpx.AsyncClient(timeout=5, trust_env=False, auth=self._auth) as cl:
                for q in (("talk",) if self.talk else ("h264", "main", "sub", "main_raw", "sub_raw")):
                    name = stream_name(cam_id, q)
                    if self._streams.pop(name, None):
                        await cl.delete(f"{self._api}/api/streams", params={"src": name})

    async def frame(self, cam_id: int, quality: str = "sub") -> bytes | None:
        try:
            async with httpx.AsyncClient(timeout=12, trust_env=False, auth=self._auth) as cl:
                r = await cl.get(f"{self._api}/api/frame.jpeg", params={"src": stream_name(cam_id, quality)})
                return r.content if r.status_code == 200 and r.content else None
        except httpx.HTTPError:
            return None

    async def temp_stream(self, url: str) -> str:
        """Legt einen kurzlebigen Stream an und gibt seinen Namen zurück.
        So prüft ffprobe eine neue Kamera über go2rtc, und ihr Passwort steht nie in einer Befehlszeile."""
        name = "test_" + secrets.token_hex(8)
        async with httpx.AsyncClient(timeout=5, trust_env=False, auth=self._auth) as cl:
            r = await cl.put(f"{self._api}/api/streams", params={"name": name, "src": url})
            if r.status_code >= 400:
                raise ValueError(_("The address was rejected."))
        return name

    async def drop_stream(self, name: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False, auth=self._auth) as cl:
                await cl.delete(f"{self._api}/api/streams", params={"src": name})
        except httpx.HTTPError:
            pass

    def temp_url(self, name: str) -> str:
        return f"rtsp://127.0.0.1:{settings.go2rtc_rtsp_port}/{name}"
