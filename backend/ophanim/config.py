"""Laufzeitkonfiguration. Alles kommt aus Umgebungsvariablen, siehe .env.example."""

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


def _env(name: str, default: str = "") -> str:
    return os.environ.get(f"OPHANIM_{name}", "").strip() or default


@dataclass
class Settings:
    public_url: str = field(default_factory=lambda: _env("PUBLIC_URL", "http://localhost:8080").rstrip("/"))
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "./data")).resolve())
    media_dir: Path = field(default_factory=lambda: Path(_env("MEDIA_DIR", "./media")).resolve())
    run_dir: Path = field(default_factory=lambda: Path(_env("RUN_DIR", "./run")).resolve())
    # Nächtliche Sicherungen. Gehört auf eine andere Platte als DATA_DIR, sonst hilft sie beim Plattenausfall nicht.
    backup_dir: Path = field(default_factory=lambda: Path(_env("BACKUP_DIR", "./backup")).resolve())
    static_dir: Path = field(default_factory=lambda: Path(_env("STATIC_DIR", "../frontend/dist")).resolve())
    model_path: Path = field(default_factory=lambda: Path(_env("MODEL_PATH", "./models/yolox_tiny.onnx")).resolve())
    # Gesichtserkennung: YuNet findet Gesichter, SFace rechnet sie in vergleichbare Merkmale um (OpenCV Model Zoo).
    face_detector_path: Path = field(default_factory=lambda: Path(_env("FACE_DETECTOR_PATH", "./models/face_detection_yunet_2023mar.onnx")).resolve())
    face_recognizer_path: Path = field(default_factory=lambda: Path(_env("FACE_RECOGNIZER_PATH", "./models/face_recognition_sface_2021dec.onnx")).resolve())
    host: str = field(default_factory=lambda: _env("HOST", "127.0.0.1"))
    # Sprache des Servers, bei der Installation gewählt. Unter System lässt sie sich ändern.
    language: str = field(default_factory=lambda: _env("LANG", "en"))
    # Hier schreibt update.sh auf dem Server Fortschritt und Ergebnis hin. Die App liest nur.
    ops_dir: Path = field(default_factory=lambda: Path(_env("OPS_DIR", "./ops")).resolve())
    port: int = field(default_factory=lambda: int(_env("PORT", "8080")))
    trusted_proxies: str = field(default_factory=lambda: _env("TRUSTED_PROXIES", "127.0.0.1"))
    go2rtc_bin: str = field(default_factory=lambda: _env("GO2RTC_BIN") or shutil.which("go2rtc") or "go2rtc")
    ffmpeg_bin: str = field(default_factory=lambda: _env("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg")
    go2rtc_api_port: int = field(default_factory=lambda: int(_env("GO2RTC_API_PORT", "11984")))
    go2rtc_rtsp_port: int = field(default_factory=lambda: int(_env("GO2RTC_RTSP_PORT", "18554")))
    webrtc_port: int = field(default_factory=lambda: int(_env("WEBRTC_PORT", "8555")))
    webrtc_candidates: list[str] = field(
        default_factory=lambda: [c.strip() for c in _env("WEBRTC_CANDIDATES").split(",") if c.strip()]
    )
    # Durchsagen über die Kamera brauchen einen offenen WebRTC-Port. Deshalb sind sie nur auf Wunsch an.
    talk_enabled: bool = field(default_factory=lambda: _env("TALK") == "1")
    setup_token: str = field(default_factory=lambda: _env("SETUP_TOKEN"))
    detector_threads: int = field(default_factory=lambda: int(_env("DETECTOR_THREADS", "2")))
    # Nur für Tests: startet weder go2rtc noch Aufnahme oder Erkennung.
    no_services: bool = field(default_factory=lambda: _env("NO_SERVICES") == "1")

    @property
    def secure(self) -> bool:
        return self.public_url.startswith("https://")

    @property
    def passkeys_possible(self) -> bool:
        """Passkeys verlangen einen Namen und HTTPS. Unter einer IP-Adresse lehnen Browser sie grundsätzlich ab."""
        import ipaddress

        host = self.rp_id
        try:
            ipaddress.ip_address(host.strip("[]"))
            return False
        except ValueError:
            return self.secure or host == "localhost"

    @property
    def rp_id(self) -> str:
        return urlparse(self.public_url).hostname or "localhost"

    @property
    def cookie_name(self) -> str:
        # Das __Host-Präfix verlangt Secure, Path=/ und keine Domain. Der Browser erzwingt das.
        return "__Host-oph_session" if self.secure else "oph_session"

    @property
    def recordings_dir(self) -> Path:
        return self.media_dir / "recordings"

    @property
    def spool_dir(self) -> Path:
        return self.media_dir / "spool"

    @property
    def snapshots_dir(self) -> Path:
        return self.media_dir / "snapshots"

    @property
    def exports_dir(self) -> Path:
        return self.media_dir / "exports"

    @property
    def plans_dir(self) -> Path:
        return self.data_dir / "plans"

    @property
    def cache_dir(self) -> Path:
        return self.media_dir / "cache"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.run_dir, self.recordings_dir, self.spool_dir,
                  self.snapshots_dir, self.exports_dir, self.cache_dir, self.plans_dir):
            d.mkdir(parents=True, exist_ok=True)


settings = Settings()
