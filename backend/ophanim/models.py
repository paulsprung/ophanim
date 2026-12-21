import secrets

from sqlalchemy import JSON, Boolean, Column, Float, ForeignKey, Index, Integer, LargeBinary, String, Table, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, now


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


# ---------------------------------------------------------------- Benutzer


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)  # immer klein geschrieben
    display_name: Mapped[str] = mapped_column(String(120), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(16), default="user")  # admin | auditor | user
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    totp_secret: Mapped[str | None] = mapped_column(Text, nullable=True)  # verschlüsselt
    totp_last_step: Mapped[int] = mapped_column(Integer, default=0)
    recovery_codes: Mapped[list] = mapped_column(JSON, default=list)  # Hashes
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[float] = mapped_column(Float, default=0)
    webauthn_id: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    last_login: Mapped[float | None] = mapped_column(Float, nullable=True)
    layouts: Mapped[list] = mapped_column(JSON, default=list)
    language: Mapped[str] = mapped_column(String(5), default="")  # leer heißt: Sprache des Servers
    # Geht in den Gerätenachweis ein. Neu ausgewürfelt bei Passwortwechsel und Zurücksetzen: Dann gilt kein alter Browser
    # mehr als bekannt. Ein Benutzer, der die Nummer eines gelöschten erbt, bekommt ohnehin einen eigenen.
    device_salt: Mapped[str] = mapped_column(String(32), default=lambda: secrets.token_hex(8))

    passkeys: Mapped[list["Passkey"]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    grants: Mapped[list["Grant"]] = relationship(cascade="all, delete-orphan", lazy="selectin")

    @property
    def has_2fa(self) -> bool:
        return bool(self.totp_secret) or bool(self.passkeys)


class Passkey(Base):
    __tablename__ = "passkeys"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    credential_id: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    sign_count: Mapped[int] = mapped_column(Integer, default=0)
    transports: Mapped[list] = mapped_column(JSON, default=list)
    name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[float] = mapped_column(Float, default=now)
    last_used: Mapped[float | None] = mapped_column(Float, nullable=True)


class AuthSession(Base):
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    last_seen: Mapped[float] = mapped_column(Float, default=now)
    auth_at: Mapped[float] = mapped_column(Float, default=now)  # letzte volle Anmeldung, für Step-up
    method: Mapped[str] = mapped_column(String(32), default="password")
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(300), default="")


class Invite(Base):
    """Einmal-Link zum Setzen des Passworts (Einladung oder Zurücksetzen)."""

    __tablename__ = "invites"
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[float] = mapped_column(Float)


# ---------------------------------------------------------------- Kameras

camera_group_members = Table(
    "camera_group_members",
    Base.metadata,
    Column("group_id", ForeignKey("camera_groups.id", ondelete="CASCADE"), primary_key=True),
    Column("camera_id", ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True),
)


class Camera(Base):
    __tablename__ = "cameras"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    location: Mapped[str] = mapped_column(String(200), default="")
    kind: Mapped[str] = mapped_column(String(16), default="reolink")  # reolink | rtsp
    host: Mapped[str] = mapped_column(String(255), default="")
    channel: Mapped[int] = mapped_column(Integer, default=0)
    username: Mapped[str] = mapped_column(String(120), default="")
    password: Mapped[str] = mapped_column(Text, default="")  # verschlüsselt
    transport: Mapped[str] = mapped_column(String(8), default="rtsp")  # rtsp | flv (nur Reolink)
    main_url: Mapped[str] = mapped_column(Text, default="")  # verschlüsselt, nur kind=rtsp
    sub_url: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    # Aufnahme
    record_mode: Mapped[str] = mapped_column(String(16), default="continuous")  # continuous | events | off
    record_sub: Mapped[bool] = mapped_column(Boolean, default=True)
    record_audio: Mapped[bool] = mapped_column(Boolean, default=False)  # § 201 StGB: standardmäßig aus
    record_schedule: Mapped[list] = mapped_column(JSON, default=list)
    retention_hours: Mapped[int] = mapped_column(Integer, default=72)
    event_retention_hours: Mapped[int] = mapped_column(Integer, default=72)
    pre_seconds: Mapped[int] = mapped_column(Integer, default=10)
    post_seconds: Mapped[int] = mapped_column(Integer, default=20)
    # Erkennung
    detect_camera: Mapped[bool] = mapped_column(Boolean, default=True)  # KI in der Kamera
    detect_server: Mapped[bool] = mapped_column(Boolean, default=True)  # KI auf dem Server
    detect_labels: Mapped[list] = mapped_column(JSON, default=lambda: ["person", "vehicle", "animal"])
    detect_motion_events: Mapped[bool] = mapped_column(Boolean, default=False)
    detect_threshold: Mapped[float] = mapped_column(Float, default=0.5)
    motion_sensitivity: Mapped[int] = mapped_column(Integer, default=50)
    zones: Mapped[list] = mapped_column(JSON, default=list)
    # Bekannte Personen an ihrem Gesicht erkennen. Aus, bis ein Administrator es je Kamera einschaltet.
    face_recognition: Mapped[bool] = mapped_column(Boolean, default=False)
    # Privatzone: Weichzeichnen und Aufnahme in voller Auflösung statt höchstens 2560 px. Kostet gut doppelt so viel.
    privacy_full_res: Mapped[bool] = mapped_column(Boolean, default=False)
    info: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[float] = mapped_column(Float, default=now)

    groups: Mapped[list["CameraGroup"]] = relationship(secondary=camera_group_members, back_populates="cameras", lazy="selectin")


class CameraGroup(Base):
    __tablename__ = "camera_groups"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    cameras: Mapped[list[Camera]] = relationship(secondary=camera_group_members, back_populates="groups", lazy="selectin")


class Grant(Base):
    """Rechte eines Benutzers auf eine Kameragruppe."""

    __tablename__ = "grants"
    __table_args__ = (UniqueConstraint("user_id", "group_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("camera_groups.id", ondelete="CASCADE"))
    permissions: Mapped[list] = mapped_column(JSON, default=list)
    history_hours: Mapped[int] = mapped_column(Integer, default=0)  # 0 = unbegrenzt


# ---------------------------------------------------------------- Aufnahmen und Ereignisse


class Segment(Base):
    __tablename__ = "segments"
    # AUTOINCREMENT: Die Nummer eines gelöschten Segments wird nie neu vergeben, sonst passten zwischengespeicherte
    # Vorschaubilder und tonlose Kopien plötzlich zu einer anderen Aufnahme. Gilt nur für neu angelegte Datenbanken,
    # deshalb tragen die Namen im Zwischenspeicher zusätzlich Kamera und Pfad (api/media.py).
    __table_args__ = (Index("ix_seg_lookup", "camera_id", "stream", "start"), Index("ix_seg_start", "start"), {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(primary_key=True)
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"))
    stream: Mapped[str] = mapped_column(String(8))  # main | sub
    start: Mapped[float] = mapped_column(Float)
    end: Mapped[float] = mapped_column(Float)
    path: Mapped[str] = mapped_column(String(300))  # relativ zu recordings_dir
    size: Mapped[int] = mapped_column(Integer)
    init_size: Mapped[int] = mapped_column(Integer)
    codec: Mapped[str] = mapped_column(String(16))
    has_audio: Mapped[bool] = mapped_column(Boolean, default=False)
    origin: Mapped[str] = mapped_column(String(8), default="live")  # live | sd


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (Index("ix_event_cam", "camera_id", "start"), Index("ix_event_start", "start"), {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(primary_key=True)
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(String(24))
    sources: Mapped[list] = mapped_column(JSON, default=list)  # camera | server | manual
    start: Mapped[float] = mapped_column(Float)
    end: Mapped[float | None] = mapped_column(Float, nullable=True)
    score: Mapped[float] = mapped_column(Float, default=0)
    zone: Mapped[str] = mapped_column(String(80), default="")
    box: Mapped[list | None] = mapped_column(JSON, nullable=True)
    snapshot: Mapped[str] = mapped_column(String(200), default="")
    reviewed_by: Mapped[str] = mapped_column(String(64), default="")
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    # Wer gesichert hat, nur zur Anzeige: Benutzername, "system" für Alarmregeln. Leer bei älteren Ereignissen.
    locked_by: Mapped[str] = mapped_column(String(64), default="")
    # Wer gesichert hat, für die Rechte (api/media.py, _check_lock): die Nummer des Benutzers und wann, oder eine Alarmregel.
    # Nie der Name: Ein später angelegtes Konto gleichen Namens (auch "system") dürfte die Sicherung sonst lösen.
    # Ältere Ereignisse mit locked_by "system" gelten als von einer Regel gesichert.
    locked_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    locked_by_rule: Mapped[bool] = mapped_column(Boolean, default=False)
    locked_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    # Vor- und Nachlauf der Kamera beim Entstehen des Ereignisses. Die Aufbewahrung rechnet damit, damit spätere
    # Änderungen an der Kamera vergangene Ereignisse nie verkürzen. Leer bei älteren Ereignissen: dann gilt die Kamera.
    pre_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    post_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Erkannte bekannte Person. Leer heißt: niemand erkannt oder Gesichtserkennung aus.
    person_id: Mapped[int | None] = mapped_column(ForeignKey("people.id", ondelete="SET NULL"), nullable=True)
    person_score: Mapped[float] = mapped_column(Float, default=0)

    person: Mapped["Person | None"] = relationship(lazy="joined")


class Export(Base):
    __tablename__ = "exports"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    camera_id: Mapped[int | None] = mapped_column(ForeignKey("cameras.id", ondelete="SET NULL"), nullable=True)
    camera_name: Mapped[str] = mapped_column(String(120))
    requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    requested_by_name: Mapped[str] = mapped_column(String(64))
    approved_by_name: Mapped[str] = mapped_column(String(64), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    start: Mapped[float] = mapped_column(Float)
    end: Mapped[float] = mapped_column(Float)
    convert: Mapped[bool] = mapped_column(Boolean, default=False)
    audio: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # pending | queued | running | done | failed | rejected
    error: Mapped[str] = mapped_column(Text, default="")
    path: Mapped[str] = mapped_column(String(200), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[float] = mapped_column(Float, default=now)


class AlarmRule(Base):
    __tablename__ = "alarm_rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    camera_ids: Mapped[list] = mapped_column(JSON, default=list)  # leer = alle
    labels: Mapped[list] = mapped_column(JSON, default=list)
    zone: Mapped[str] = mapped_column(String(80), default="")
    schedule: Mapped[list] = mapped_column(JSON, default=list)  # leer = immer
    only_armed: Mapped[bool] = mapped_column(Boolean, default=True)
    cooldown: Mapped[int] = mapped_column(Integer, default=60)
    user_ids: Mapped[list] = mapped_column(JSON, default=list)
    actions: Mapped[dict] = mapped_column(JSON, default=dict)  # push, email, webhook, siren, spotlight, preset, lock
    people: Mapped[str] = mapped_column(String(8), default="")  # leer = alle Personen | known | unknown


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    data: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    # Sitzung, in der das Gerät angemeldet wurde. Abmelden oder Beenden dieser Sitzung entfernt es.
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)


class McpToken(Base):
    """Zugangsschlüssel für eine lokale KI."""

    __tablename__ = "mcp_tokens"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(40))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    hint: Mapped[str] = mapped_column(String(12))
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    allowed_nets: Mapped[list] = mapped_column(JSON, default=list)
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, default=now)
    last_used: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_ip: Mapped[str] = mapped_column(String(64), default="")
    calls: Mapped[int] = mapped_column(Integer, default=0)


class SitePlan(Base):
    """Lageplan: Bild mit eingezeichneten Kameras."""

    __tablename__ = "site_plans"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    image: Mapped[str] = mapped_column(String(80))
    position: Mapped[int] = mapped_column(Integer, default=0)
    markers: Mapped[list] = mapped_column(JSON, default=list)  # {camera_id, x, y, angle, spread, reach}


# ---------------------------------------------------------------- Bekannte Personen
# Gespeichert wird nur, wer ausdrücklich eingewilligt hat. Gesichter Unbekannter werden verglichen und sofort verworfen.


class Person(Base):
    __tablename__ = "people"
    # Das Protokoll nennt Personen nur mit Nummer. Eine neue Person soll nie die Nummer einer gelöschten erben
    # (gilt für neu angelegte Datenbanken; die Oberfläche löst ältere Nummern zusätzlich nur ab dem Anlegen auf).
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    consent_at: Mapped[float] = mapped_column(Float, default=now)  # wann die Einwilligung bestätigt wurde
    consent_by: Mapped[str] = mapped_column(String(64), default="")  # welcher Administrator sie bestätigt hat
    consent_note: Mapped[str] = mapped_column(String(300), default="")  # wie sie vorliegt, etwa "schriftlich, Ordner Datenschutz"
    created_at: Mapped[float] = mapped_column(Float, default=now)
    last_seen: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_camera: Mapped[str] = mapped_column(String(120), default="")
    # Einlernen mit dem Handy: Einmal-Link (nur die Prüfsumme liegt hier), gültig bis, schon erfasste Blickrichtungen.
    enroll_hash: Mapped[str] = mapped_column(String(64), default="")
    enroll_expires: Mapped[float] = mapped_column(Float, default=0)
    enroll_poses: Mapped[list] = mapped_column(JSON, default=list)
    # Das erste Bild geradeaus dieses Links (Merkmalsvektor). Jedes weitere Handybild muss dasselbe Gesicht zeigen.
    enroll_anchor: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    enroll_mismatches: Mapped[int] = mapped_column(Integer, default=0)  # Bilder mit fremdem Gesicht; bei drei endet der Link
    self_consent_at: Mapped[float | None] = mapped_column(Float, nullable=True)  # Einwilligung von der Person selbst bestätigt
    # Einwilligung per Handy: Die Person unterschreibt selbst. Bis dahin gibt es weder Fotos noch Erkennung.
    consent_pending: Mapped[bool] = mapped_column(Boolean, default=False)
    signature: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)  # PNG, mit dem Finger auf dem Handy

    samples: Mapped[list["FaceSample"]] = relationship(cascade="all, delete-orphan", lazy="selectin", order_by="FaceSample.id")


class FaceSample(Base):
    """Ein eingelerntes Gesicht: Merkmalsvektor zum Vergleichen und ein kleines Bild, damit man sieht, was gelernt wurde."""

    __tablename__ = "face_samples"
    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id", ondelete="CASCADE"), index=True)
    embedding: Mapped[bytes] = mapped_column(LargeBinary)  # float32, normiert
    thumb: Mapped[bytes] = mapped_column(LargeBinary)  # JPEG, ausgerichtetes Gesicht 112 x 112
    source: Mapped[str] = mapped_column(String(16), default="upload")  # upload | event | phone
    created_at: Mapped[float] = mapped_column(Float, default=now)
    # Fotos vom Handy-Link zählen erst, wenn ein Administrator sie freigegeben hat. Wer den Link in die Hände bekommt,
    # kann sonst bei einer Person ohne Fotos sein eigenes Gesicht unter ihrem Namen hinterlegen.
    approved: Mapped[bool] = mapped_column(Boolean, default=True)


class AuditEntry(Base):
    """Nur-Anhängen-Protokoll. Jede Zeile enthält den Hash der vorigen."""

    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[float] = mapped_column(Float, index=True)
    user: Mapped[str] = mapped_column(String(64))
    ip: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(Text)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
