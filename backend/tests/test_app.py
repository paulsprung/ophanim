"""Tests für Anmeldung, Rechte, Export-Freigabe, Protokoll und Aufbewahrung. Ohne Kamera, ohne ffmpeg."""

import base64
import hashlib
import json
import os
import struct
import tempfile
import time

_tmp = tempfile.mkdtemp()
os.environ.update(
    OPHANIM_DATA_DIR=f"{_tmp}/data", OPHANIM_MEDIA_DIR=f"{_tmp}/media", OPHANIM_RUN_DIR=f"{_tmp}/run",
    OPHANIM_PUBLIC_URL="https://nvr.example.test", OPHANIM_SETUP_TOKEN="geheim123", OPHANIM_NO_SERVICES="1",
)

import cbor2  # noqa: E402
import pyotp  # noqa: E402
import pytest  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from ophanim import appsettings, audit, security  # noqa: E402
from ophanim.config import settings  # noqa: E402
from ophanim.db import Base, engine, init_db, session  # noqa: E402
from ophanim.main import app  # noqa: E402
from ophanim.models import AuthSession, Camera, Event, Segment, User  # noqa: E402
from ophanim.services import retention, schedule  # noqa: E402
from ophanim.services.go2rtc import sources, valid_host, valid_stream_url  # noqa: E402

URL = settings.public_url
H = {"x-ophanim": "1", "origin": URL}
PW = "Korrekt-Pferd-Batterie-7"


@pytest.fixture(autouse=True)
def clean():
    Base.metadata.drop_all(engine)
    init_db()
    appsettings._cache = None
    for obj in vars(security).values():
        if isinstance(obj, security.RateLimiter):
            obj._hits.clear()
        if isinstance(obj, security.Slots):
            obj._open.clear()
    # Der Einrichtungscode gilt nur einmal. Jeder Test beginnt mit einem frischen Server.
    settings.setup_token = "geheim123"
    (settings.data_dir / "setup-done").unlink(missing_ok=True)


def client() -> TestClient:
    return TestClient(app, base_url=URL, headers=H)


@pytest.fixture
def boss() -> TestClient:
    c = client()
    r = c.post("/api/auth/setup", json={"token": "geheim123", "username": "Chef", "password": PW, "org_name": "Firma"})
    assert r.status_code == 200, r.text
    # Standard ist 2FA-Pflicht für Administratoren; hier ausgeschaltet, damit die Tests ohne Einrichtung laufen.
    appsettings.update({"require_2fa": "off"})
    return c


def add_cam(name="Tor") -> int:
    with session() as db:
        cam = Camera(name=name, kind="rtsp", info={}, main_url=security.encrypt("rtsp://x/1"))
        db.add(cam)
        db.flush()
        return cam.id


def add_user(boss, name, grants=(), role="user") -> TestClient:
    r = boss.post("/api/users", json={"username": name, "role": role, "grants": list(grants)})
    assert r.status_code == 200, r.text
    token = r.json()["invite"].rsplit("/", 1)[1]
    c = client()
    assert c.post(f"/api/auth/invite/{token}", json={"password": PW}).status_code == 200
    # Der Link gilt nur einmal.
    assert client().post(f"/api/auth/invite/{token}", json={"password": PW}).status_code == 404
    return c


def group(boss, name, ids) -> int:
    return boss.post("/api/groups", json={"name": name, "camera_ids": ids}).json()["id"]


# ---------------------------------------------------------------- Anmeldung


def test_setup_needs_token_and_runs_once(boss):
    assert client().post("/api/auth/setup", json={"token": "geheim123", "username": "x2", "password": PW}).status_code == 409


def test_setup_wrong_token():
    assert client().post("/api/auth/setup", json={"token": "falsch", "username": "xx", "password": PW}).status_code == 403


def test_admin_must_enroll_by_default():
    c = client()
    c.post("/api/auth/setup", json={"token": "geheim123", "username": "chef", "password": PW})
    assert c.get("/api/auth/me").json()["enroll_2fa"] is True
    assert c.get("/api/users").status_code == 403
    enable_totp(c)
    assert c.get("/api/users").status_code == 200


def test_cookie_flags(boss):
    r = client().post("/api/auth/login", json={"username": "chef", "password": PW})
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("__Host-oph_session=") and "HttpOnly" in cookie and "Secure" in cookie and "SameSite=strict" in cookie


def test_csrf_rejected(boss):
    assert boss.post("/api/auth/logout", headers={"x-ophanim": "", "origin": URL}).status_code == 403
    assert boss.post("/api/auth/logout", headers={"x-ophanim": "1", "origin": "https://evil.test"}).status_code == 403


def test_anonymous_gets_nothing(boss):
    add_cam()
    c = client()
    for path in ("/api/cameras", "/api/users", "/api/events", "/api/exports", "/api/audit", "/api/system", "/api/settings",
                 "/api/timeline?start=0&end=10", "/api/playback/seg/1/data.m4s", "/api/cameras/1/snapshot.jpg", "/api/groups", "/api/rules"):
        assert c.get(path).status_code == 401, path


def test_lockout(boss):
    for _ in range(5):
        assert client().post("/api/auth/login", json={"username": "chef", "password": "falsch"}).status_code == 401
    assert client().post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 401


def test_weak_passwords(boss):
    for pw in ("kurz", "aaaaaaaaaaaaaaaa", "Chef-ist-toll-2026"):
        assert boss.post("/api/auth/password", json={"current": PW, "new": pw}).status_code == 400, pw


def enable_totp(c) -> tuple[str, list[str]]:
    b = c.post("/api/auth/totp/begin").json()
    r = c.post("/api/auth/totp/confirm", json={"state": b["state"], "code": pyotp.TOTP(b["secret"]).now()})
    assert r.status_code == 200, r.text
    return b["secret"], r.json()["recovery_codes"]


def test_totp_login_replay_and_recovery(boss):
    secret, codes = enable_totp(boss)
    assert len(codes) == 10
    c = client()
    r = c.post("/api/auth/login", json={"username": "chef", "password": PW}).json()
    assert r["mfa"] == ["totp"]
    assert c.get("/api/auth/me").status_code == 401
    # Der eben benutzte Code gilt nicht noch einmal.
    assert c.post("/api/auth/login/code", json={"ticket": r["ticket"], "code": pyotp.TOTP(secret).now()}).status_code == 401
    nxt = pyotp.TOTP(secret).at(int(time.time()) + 30)
    assert c.post("/api/auth/login/code", json={"ticket": r["ticket"], "code": nxt}).status_code == 200
    assert c.get("/api/auth/me").json()["totp"] is True
    c2 = client()
    t = c2.post("/api/auth/login", json={"username": "chef", "password": PW}).json()["ticket"]
    assert c2.post("/api/auth/login/code", json={"ticket": t, "code": codes[0].lower()}).status_code == 200
    t = c2.post("/api/auth/login", json={"username": "chef", "password": PW}).json()["ticket"]
    assert c2.post("/api/auth/login/code", json={"ticket": t, "code": codes[0]}).status_code == 401


def test_2fa_policy_blocks_until_enrolled(boss):
    u = add_user(boss, "erna")
    enable_totp(boss)
    assert boss.put("/api/settings", json={"require_2fa": "all"}).status_code == 200
    r = u.get("/api/cameras")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "enroll_2fa"
    enable_totp(u)
    assert u.get("/api/cameras").status_code == 200


def test_cannot_lock_self_out_with_policy(boss):
    assert boss.put("/api/settings", json={"require_2fa": "all"}).status_code == 400


def test_step_up(boss):
    with session() as db:
        db.query(AuthSession).update({"auth_at": time.time() - 3600})
    r = boss.post("/api/users", json={"username": "neu"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "reauth"
    assert boss.post("/api/auth/reauth", json={"password": "falsch"}).status_code == 401
    assert boss.post("/api/auth/reauth", json={"password": PW}).status_code == 200
    assert boss.post("/api/users", json={"username": "neu"}).status_code == 200


def test_logout_and_revoke(boss):
    other = client()
    other.post("/api/auth/login", json={"username": "chef", "password": PW})
    sid = other.get("/api/auth/me").json()["session_id"]
    assert boss.delete(f"/api/auth/sessions/{sid}").status_code == 200
    assert other.get("/api/auth/me").status_code == 401


# ---------------------------------------------------------------- Passkeys mit nachgebautem Authenticator


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class Authenticator:
    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cid = os.urandom(32)
        self.count = 0

    def _auth_data(self, rp: str, uv: bool, attested: bool) -> bytes:
        flags = 0x01 | (0x04 if uv else 0) | (0x40 if attested else 0)
        self.count += 1
        d = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count)
        if attested:
            n = self.key.public_key().public_numbers()
            cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
            d += b"\0" * 16 + struct.pack(">H", len(self.cid)) + self.cid + cose
        return d

    def create(self, opts, origin=URL):
        cd = json.dumps({"type": "webauthn.create", "challenge": opts["challenge"], "origin": origin}).encode()
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": self._auth_data(opts["rp"]["id"], True, True)})
        return {"id": b64(self.cid), "rawId": b64(self.cid), "type": "public-key", "clientExtensionResults": {},
                "response": {"clientDataJSON": b64(cd), "attestationObject": b64(att)}}

    def get(self, opts, origin=URL, uv=True):
        cd = json.dumps({"type": "webauthn.get", "challenge": opts["challenge"], "origin": origin}).encode()
        ad = self._auth_data(opts["rpId"], uv, False)
        sig = self.key.sign(ad + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64(self.cid), "rawId": b64(self.cid), "type": "public-key", "clientExtensionResults": {},
                "response": {"clientDataJSON": b64(cd), "authenticatorData": b64(ad), "signature": b64(sig), "userHandle": None}}


def test_passkey_flow(boss):
    a = Authenticator()
    o = boss.post("/api/auth/passkey/register/options").json()
    r = boss.post("/api/auth/passkey/register", json={"state": o["state"], "credential": a.create(o["options"]), "name": "YubiKey"})
    assert r.status_code == 200, r.text
    assert len(r.json()["recovery_codes"]) == 10

    def login(**kw):
        c = client()
        o = c.post("/api/auth/passkey/options", json={}).json()
        return c, o, c.post("/api/auth/passkey/verify", json={"state": o["state"], "credential": a.get(o["options"], **kw)})

    c, o, r = login()
    assert r.status_code == 200, r.text
    assert c.get("/api/auth/me").json()["username"] == "chef"
    # Challenge ist verbraucht, fremde Herkunft und fehlende Benutzerprüfung werden abgelehnt.
    assert c.post("/api/auth/passkey/verify", json={"state": o["state"], "credential": a.get(o["options"])}).status_code == 401
    assert login(origin="https://evil.test")[2].status_code == 401
    assert login(uv=False)[2].status_code == 401
    # Mit Passkey reicht das Passwort allein nicht mehr.
    r = client().post("/api/auth/login", json={"username": "chef", "password": PW}).json()
    assert r["mfa"] == ["passkey"]
    a.key = ec.generate_private_key(ec.SECP256R1())
    assert login()[2].status_code == 401


# ---------------------------------------------------------------- Rechte


def test_group_isolation(boss):
    tor, lager = add_cam("Tor"), add_cam("Lager")
    g = group(boss, "Außen", [tor])
    u = add_user(boss, "wache", [{"group_id": g, "permissions": ["live", "playback"]}])
    assert [c["id"] for c in u.get("/api/cameras").json()] == [tor]
    assert u.get(f"/api/cameras/{lager}").status_code == 404
    assert u.get(f"/api/cameras/{lager}/snapshot.jpg").status_code == 404
    assert u.get(f"/api/playback/{lager}/playlist.m3u8?start=0&end=10").status_code == 404
    assert u.post(f"/api/cameras/{tor}/ptz", json={"move": "left"}).status_code == 403
    assert u.post("/api/exports", json={"camera_id": tor, "start": 1, "end": 5}).status_code == 403
    assert u.put(f"/api/cameras/{tor}", json={"name": "x", "kind": "rtsp"}).status_code == 403
    for path in ("/api/users", "/api/settings", "/api/system", "/api/audit", "/api/rules"):
        assert u.get(path).status_code == 403, path
    assert u.post("/api/groups", json={"name": "x"}).status_code == 403
    # Entzug wirkt sofort.
    uid = next(x["id"] for x in boss.get("/api/users").json() if x["username"] == "wache")
    boss.put(f"/api/users/{uid}", json={"username": "wache", "grants": []})
    assert u.get("/api/cameras").json() == []


def test_history_limit(boss):
    cam = add_cam()
    t = time.time()
    with session() as db:
        old = Segment(camera_id=cam, stream="sub", start=t - 7200, end=t - 7170, path="a.mp4", size=1, init_size=1, codec="h264")
        new = Segment(camera_id=cam, stream="sub", start=t - 60, end=t - 30, path="b.mp4", size=1, init_size=1, codec="h264")
        ev = Event(camera_id=cam, label="person", sources=[], start=t - 7200, end=t - 7190)
        db.add_all([old, new, ev])
        db.flush()
        old_id, ev_id = old.id, ev.id
    g = group(boss, "G", [cam])
    u = add_user(boss, "kurz1", [{"group_id": g, "permissions": ["live", "playback", "export"], "history_hours": 1}])
    pl = u.get(f"/api/playback/{cam}/playlist.m3u8?start={t - 9000}&end={t}").text
    assert pl.count("#EXTINF") == 1
    assert u.get(f"/api/playback/seg/{old_id}/data.m4s").status_code == 403
    assert u.get(f"/api/events/{ev_id}").status_code == 404
    assert u.get("/api/events").json() == []
    assert u.post("/api/exports", json={"camera_id": cam, "start": t - 7200, "end": t - 7100}).status_code == 403
    assert len(boss.get("/api/events").json()) == 1


def test_auditor_sees_only_log(boss):
    add_cam()
    u = add_user(boss, "dsb", role="auditor")
    assert u.get("/api/audit").status_code == 200
    assert u.get("/api/cameras").json() == []
    assert u.get("/api/users").status_code == 403


def test_last_admin_protected(boss):
    uid = boss.get("/api/auth/me").json()["id"]
    assert boss.put(f"/api/users/{uid}", json={"username": "chef", "role": "user"}).status_code == 400
    assert boss.delete(f"/api/users/{uid}").status_code == 400


def test_disabled_user_loses_session(boss):
    u = add_user(boss, "weg")
    uid = next(x["id"] for x in boss.get("/api/users").json() if x["username"] == "weg")
    boss.put(f"/api/users/{uid}", json={"username": "weg", "enabled": False})
    assert u.get("/api/auth/me").status_code == 401


def test_configure_cannot_redirect_credentials(boss):
    with session() as db:
        cam = Camera(name="R", kind="reolink", host="10.0.0.9", username="admin", password=security.encrypt("pw"), info={})
        db.add(cam)
        db.flush()
        cid = cam.id
    g = group(boss, "G", [cid])
    u = add_user(boss, "technik", [{"group_id": g, "permissions": ["live", "configure"]}])
    body = {"name": "R", "kind": "reolink", "host": "evil.test", "username": "admin"}
    assert u.put(f"/api/cameras/{cid}", json=body).status_code == 403
    assert boss.put(f"/api/cameras/{cid}", json=body).status_code == 400
    r = u.get(f"/api/cameras/{cid}").json()
    assert "password" not in r and r["has_password"]
    # Gruppenzugehörigkeit bleibt Sache der Administratoren.
    u.put(f"/api/cameras/{cid}", json={**body, "host": "10.0.0.9", "group_ids": []})
    assert len(u.get("/api/cameras").json()) == 1


def test_websocket_checks(boss):
    cam = add_cam()
    c = client()
    cookies = {settings.cookie_name: boss.cookies.get(settings.cookie_name)}
    for hdr, ck in (({"origin": "https://evil.test"}, cookies), ({"origin": URL}, {})):
        c.cookies.clear()
        c.cookies.update(ck)
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect(f"wss://nvr.example.test/api/live/{cam}", headers=hdr):
                pass


# ---------------------------------------------------------------- Export und Protokoll


def test_four_eyes(boss):
    cam = add_cam()
    g = group(boss, "G", [cam])
    boss.put("/api/settings", json={"four_eyes_export": True})
    perms = ["live", "playback", "export", "approve"]
    u = add_user(boss, "anna", [{"group_id": g, "permissions": perms}])
    t = time.time()
    assert u.post("/api/exports", json={"camera_id": cam, "start": t - 60, "end": t}).status_code == 400
    r = u.post("/api/exports", json={"camera_id": cam, "start": t - 60, "end": t, "reason": "Diebstahl Fall 12"}).json()
    assert r["status"] == "pending"
    assert u.post(f"/api/exports/{r['id']}/decide", json={"approve": True}).status_code == 403
    assert u.get(f"/api/exports/{r['id']}/file").status_code == 404
    assert boss.post(f"/api/exports/{r['id']}/decide", json={"approve": True}).status_code == 200
    e = u.get("/api/exports").json()[0]
    assert e["status"] == "queued" and e["approved_by"] == "chef"


def test_audit_chain_detects_tampering(boss):
    for i in range(5):
        audit.log("x", "", "test", str(i))
    assert boss.get("/api/audit/verify").json()["ok"]
    with engine.begin() as conn:
        conn.execute(text("UPDATE audit SET detail='gefälscht' WHERE id=3"))
    r = boss.get("/api/audit/verify").json()
    assert not r["ok"] and r["broken_at"] == 3


def test_csv_formula_injection(boss):
    audit.log("=cmd()", "", "test")
    assert "'=cmd()" in boss.get("/api/audit.csv").text


# ---------------------------------------------------------------- Dienste


@pytest.mark.parametrize("url", ["exec:rm -rf /", "ffmpeg:x#video=h264", "echo:ls", "rtsp://h/a#exec", "rtsp://h/a b", "expr:1", "file:///etc/passwd", "rtsp:///x", ""])
def test_dangerous_stream_urls(url):
    assert not valid_stream_url(url)


def test_good_stream_urls_and_hosts():
    assert valid_stream_url("rtsp://user:pa%23ss@10.0.0.2:554/h264Preview_01_main?x=1")
    assert valid_host("192.168.1.20") and valid_host("cam-1.firma.local")
    assert not valid_host("10.0.0.1/../x") and not valid_host("a@b") and not valid_host("x:80")


def test_reolink_password_is_escaped():
    cam = Camera(id=1, kind="reolink", host="10.0.0.5", channel=0, username="admin", password=security.encrypt("a#b@c/ d"), transport="rtsp", info={})
    assert sources(cam)["main"] == "rtsp://admin:a%23b%40c%2F%20d@10.0.0.5:554/Preview_01_main"


def test_schedule_over_midnight():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    plan = [{"days": [4], "start": "22:00", "end": "06:00"}]  # Freitagnacht
    at = lambda d, h: datetime(2026, 11, d, h, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()  # noqa: E731
    assert schedule.active(plan, at(27, 23)) and schedule.active(plan, at(28, 5))
    assert not schedule.active(plan, at(28, 7)) and not schedule.active(plan, at(27, 5)) and not schedule.active(plan, at(28, 23))


def test_retention_keeps_locked_and_event_footage():
    cam = add_cam()
    t = time.time()
    with session() as db:
        c = db.get(Camera, cam)
        c.retention_hours, c.event_retention_hours = 24, 48
        for name, age in (("alt", 100), ("gesichert", 60), ("ereignis", 30), ("leer", 31), ("frisch", 1)):
            p = settings.recordings_dir / f"{name}.mp4"
            p.write_bytes(b"x")
            s = t - age * 3600
            db.add(Segment(camera_id=cam, stream="main", start=s, end=s + 30, path=p.name, size=1, init_size=1, codec="h264"))
        db.add(Event(camera_id=cam, label="person", sources=[], start=t - 60 * 3600 + 5, end=t - 60 * 3600 + 9, locked=True))
        db.add(Event(camera_id=cam, label="person", sources=[], start=t - 30 * 3600 + 5, end=t - 30 * 3600 + 9))
        db.add(Event(camera_id=cam, label="person", sources=[], start=t - 100 * 3600, end=t - 100 * 3600 + 9))
    retention.apply_camera(cam)
    with session() as db:
        left = {s.path for s in db.query(Segment)}
        assert left == {"gesichert.mp4", "ereignis.mp4", "frisch.mp4"}
        assert db.query(Event).count() == 2
    assert not (settings.recordings_dir / "alt.mp4").exists()


def test_secrets_not_in_plaintext(boss):
    add_cam()
    boss.put("/api/settings", json={"smtp_password": "supergeheim"})
    raw = (settings.data_dir / "ophanim.db").read_bytes() + b"".join(p.read_bytes() for p in settings.data_dir.glob("ophanim.db-wal"))
    assert b"supergeheim" not in raw and b"rtsp://x/1" not in raw and PW.encode() not in raw
    with session() as db:
        assert db.query(User).first().password_hash.startswith("$argon2id$")
