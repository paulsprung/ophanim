"""Regressionstests zu den Befunden der Sicherheitsprüfung."""

import struct
import threading
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pyotp
import pytest
from sqlalchemy import select
from test_app import H, PW, URL, add_cam, add_user, boss, clean, client, enable_totp, group  # noqa: F401

from ophanim import security
from ophanim.api import media
from ophanim.db import engine, session
from ophanim.models import AuditEntry, Camera, Export, McpToken, PushSubscription, Segment, User
from ophanim.services import notify
from ophanim.services.go2rtc import sources, valid_path
from ophanim.services.media import decode_image


@pytest.fixture(autouse=True)
def limits():
    for lim in (security.pair_failures, security.user_failures, security.mfa_daily, media._media_limiter, media._push_limiter):
        lim._hits.clear()
    media._seen.clear()
    media._snaps.clear()


# ---------------------------------------------------------------- C1


@pytest.mark.parametrize("url", [
    "https://evil.test/x", "https://127.0.0.1/x", "https://fcm.googleapis.com.evil.test/x", "https://fcm.googleapis.com@evil.test/",
    "http://fcm.googleapis.com/x", "https://fcm.googleapis.com:8443/x", "https://evilpush.apple.com.test/", "https://xfcm.googleapis.com/",
])
def test_push_only_to_known_services(boss, url):  # noqa: F811
    assert not notify.valid_push_endpoint(url)
    assert boss.post("/api/push/subscribe", json={"endpoint": url, "keys": {}}).status_code in (400, 422)


def test_push_real_services_and_limits(boss):  # noqa: F811
    for i in range(10):
        assert boss.post("/api/push/subscribe", json={"endpoint": f"https://fcm.googleapis.com/fcm/send/{i}", "keys": {}}).status_code == 200
    assert boss.post("/api/push/subscribe", json={"endpoint": "https://web.push.apple.com/x", "keys": {}}).status_code == 400
    assert notify.valid_push_endpoint("https://updates.push.services.mozilla.com/wpush/v2/x")
    assert notify.valid_push_endpoint("https://wns2-am3p.notify.windows.com/w/?token=x")


def test_push_session_never_redirects(monkeypatch):
    seen = {}

    class R:
        _content = None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(notify.requests.Session, "request", lambda self, m, u, **kw: seen.update(kw) or R())
    notify._NoRedirect().post("https://fcm.googleapis.com/x", data=b"")
    assert seen["allow_redirects"] is False


# ---------------------------------------------------------------- H1, H2


def test_mse_filter():
    assert media.mse_codecs("avc1.640029,mp4a.40.2,opus", False) == "avc1.640029"
    assert media.mse_codecs("avc1.640029,mp4a.40.2", True) == "avc1.640029,mp4a.40.2"
    for bad in ("", "mp4a.40.2", "opus", ",", "x", "AVC1.640029", "avc1.64&src=cam2"):
        assert media.mse_codecs(bad, False) == ""


OK_SDP = "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=sendonly\r\n"


def test_talk_sdp():
    assert media.talk_sdp(OK_SDP) == OK_SDP
    for bad in (
        OK_SDP.replace("sendonly", "sendrecv"), OK_SDP.replace("sendonly", "recvonly"), OK_SDP.replace("a=sendonly\r\n", ""),
        OK_SDP + "m=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n", OK_SDP + "m=audio 9 UDP/TLS/RTP/SAVPF 0\r\na=sendonly\r\n",
        OK_SDP + "\n\rm=audio 9 X 0\r\na=sendrecv\r\n", OK_SDP + "\rm=video 9 X 0\r\n", OK_SDP.replace("\r\n", "\n"),
        OK_SDP + "a=recvonly\r\n", OK_SDP.replace("t=0 0\r\n", "t=0 0\r\na=recvonly\r\n"), "v=0\r\n", "", "x" * 30000, OK_SDP + " m=video 9 X 0\r\n",
    ):
        assert media.talk_sdp(bad) is None, bad


# ---------------------------------------------------------------- H4, H5


def test_huge_bodies_refused():
    c = client()
    assert c.post("/api/auth/login", content=b"x" * (1024 * 1024 + 10), headers={**H, "content-type": "application/json"}).status_code == 413

    def endless():
        for _ in range(40):
            yield b"x" * 100_000

    assert c.post("/api/auth/login", content=endless(), headers={**H, "content-type": "application/json"}).status_code == 413
    assert c.post("/mcp", content=b"x" * (2 * 1024 * 1024)).status_code == 413


def test_db_connection_is_returned_before_the_response_is_sent(boss):  # noqa: F811
    cam = add_cam()
    p = media.settings.exports_dir / "x.mp4"
    p.write_bytes(b"0" * 5_000_000)
    with session() as db:
        uid = db.scalar(select(User.id))
        db.add(Export(camera_id=cam, camera_name="Tor", requested_by=uid, requested_by_name="chef", start=1, end=2, status="done", path="x.mp4", size=5_000_000))
    before = engine.pool.checkedout()
    with boss.stream("GET", "/api/exports/1/file") as r:
        assert r.status_code == 200
        assert engine.pool.checkedout() <= before
        next(r.iter_bytes())


# ---------------------------------------------------------------- M1 bis M11


def test_sd_stream_needs_audio_right_even_when_recording_sound(boss):  # noqa: F811
    cam = add_cam()
    with session() as db:
        db.get(Camera, cam).record_audio = True
    u = add_user(boss, "ohneton", [{"group_id": group(boss, "G", [cam]), "permissions": ["live", "playback"]}])
    t = time.time()
    assert u.get(f"/api/cameras/{cam}/sd/stream?start={t - 60}&end={t}").status_code == 403


def test_image_bombs_rejected():
    ok = cv2.imencode(".jpg", np.zeros((40, 60, 3), np.uint8))[1].tobytes()
    assert decode_image(ok).shape == (40, 60, 3)
    png = cv2.imencode(".png", np.zeros((40, 60, 3), np.uint8))[1].tobytes()
    assert decode_image(png) is None  # Kameras liefern JPEG
    assert decode_image(png, ("jpeg", "png")) is not None
    bomb = png[:16] + struct.pack(">II", 32000, 32000) + png[24:]
    assert decode_image(bomb, ("jpeg", "png")) is None
    for bad in (b"", None, b"\xff\xd8", b"RIFFxxxxWEBP", b"\xff\xd8\xff" + b"\x00" * 50, ok[:20]):
        assert decode_image(bad) is None


def test_hostile_camera_cannot_redirect_its_stream():
    assert valid_path("/Preview_01_main") and valid_path("/h264Preview_01_main?a=1&b=2")
    for bad in ("@127.0.0.1:18554/cam2_main", "/x@127.0.0.1/y", "/a b", "/a\nb", "//x#y", None, 5, "/ä"):
        assert not valid_path(bad)
    cam = Camera(id=1, kind="reolink", host="10.0.0.5", channel=0, username="u", password=security.encrypt("p"), transport="rtsp",
                 info={"rtsp_paths": {"main": "@127.0.0.1:18554/cam2_main"}, "rtsp_port": "554@evil"})
    assert sources(cam)["main"] == "rtsp://u:p@10.0.0.5:554/Preview_01_main"


def test_lockout_is_per_address(boss, monkeypatch):  # noqa: F811
    ip = {"v": "203.0.113.9"}
    monkeypatch.setattr("ophanim.api.auth.client_ip", lambda r: ip["v"])
    for _ in range(6):
        assert client().post("/api/auth/login", json={"username": "chef", "password": "falsch"}).status_code == 401
    assert client().post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 401
    ip["v"] = "10.0.0.7"
    assert client().post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 200


def test_totp_code_works_once_even_in_parallel(boss):  # noqa: F811
    secret, codes = enable_totp(boss)
    for code in (pyotp.TOTP(secret).at(int(time.time()) + 30), codes[0]):
        tickets = [client().post("/api/auth/login", json={"username": "chef", "password": PW}).json()["ticket"] for _ in range(5)]
        results, gate = [], threading.Barrier(5)

        def go(t, code=code, results=results, gate=gate):
            c = client()
            gate.wait()
            results.append(c.post("/api/auth/login/code", json={"ticket": t, "code": code}).status_code)

        th = [threading.Thread(target=go, args=(t,)) for t in tickets]
        [x.start() for x in th]
        [x.join() for x in th]
        assert results.count(200) == 1, results


def test_viewing_is_logged_everywhere(boss):  # noqa: F811
    cam = add_cam("Tor")
    t = time.time()
    (media.settings.recordings_dir / "s.mp4").write_bytes(b"i" * 10 + b"d" * 90)
    with session() as db:
        db.add(Segment(camera_id=cam, stream="sub", start=t - 60, end=t - 30, path="s.mp4", size=100, init_size=10, codec="h264"))
    r = boss.get("/api/playback/seg/1/data.m4s")
    assert r.content == b"d" * 90 and r.headers["content-length"] == "90"
    boss.get(f"/api/playback/{cam}/frame.jpg?t={t - 50}")
    boss.get(f"/api/cameras/{cam}/snapshot.jpg")
    with session() as db:
        log = [(e.action, e.target) for e in db.scalars(select(AuditEntry))]
    assert ("playback", "Tor") in log and ("live_view", "Tor") in log


def test_email_is_validated_and_sent_individually(boss, monkeypatch):  # noqa: F811
    for bad in ("a\nb", "a@b\r\nBcc: x@y", "x", "a@b,c@d", "Name <a@b>"):
        assert boss.put("/api/auth/profile", json={"email": bad}).status_code == 400, bad
    sent = []

    class Smtp:
        def __init__(self, *a, **k): ...
        def __enter__(self):
            return self

        def __exit__(self, *a): ...
        def send_message(self, m):
            sent.append(m["To"])

    monkeypatch.setattr(notify.smtplib, "SMTP", Smtp)
    monkeypatch.setattr(notify.appsettings, "all_settings", lambda: {"smtp_host": "x", "smtp_port": 25, "smtp_security": "none", "smtp_user": "", "smtp_from": "a@b.test"})
    notify._send_mail(["kaputt\nx", "gut@firma.test", "auch@firma.test"], "S", "T", None)
    assert sent == ["gut@firma.test", "auch@firma.test"]


def test_pending_challenges_do_not_block_others(boss):  # noqa: F811
    for _ in range(30):
        boss.post("/api/auth/totp/begin")
    assert sum(1 for v in security.challenges._data.values() if v[2].startswith("totp")) == 1
    store = security.EphemeralStore(60)
    for i in range(5100):
        last = store.put(i)
    assert store.get(last) == 5099 and len(store._data) <= 5000


def test_arm_needs_its_own_right(boss):  # noqa: F811
    g = group(boss, "G", [add_cam()])
    assert add_user(boss, "licht", [{"group_id": g, "permissions": ["live", "control"]}]).post("/api/arm", json={"armed": True}).status_code == 403
    assert add_user(boss, "wache", [{"group_id": g, "permissions": ["live", "arm"]}]).post("/api/arm", json={"armed": True}).status_code == 200


def test_export_limits(boss, monkeypatch):  # noqa: F811
    cam = add_cam()
    t = time.time()
    with session() as db:
        db.add(Segment(camera_id=cam, stream="main", start=t - 100, end=t - 40, path="a", size=60 * 10**9, init_size=1, codec="h264"))
    r = boss.post("/api/exports", json={"camera_id": cam, "start": t - 100, "end": t - 40})
    assert r.status_code == 400 and "GB" in r.text
    monkeypatch.setattr(media.psutil, "disk_usage", lambda p: SimpleNamespace(total=100, used=95, percent=95))
    with session() as db:
        db.query(Segment).update({"size": 10})
    assert boss.post("/api/exports", json={"camera_id": cam, "start": t - 100, "end": t - 40}).status_code == 400


def test_disabling_removes_keys_and_devices(boss):  # noqa: F811
    r = boss.post("/api/users", json={"username": "zweiter", "role": "admin"}).json()
    c = client()
    c.post("/api/auth/invite/" + r["invite"].rsplit("/", 1)[1], json={"password": PW})
    c.post("/api/mcp/tokens", json={"name": "x", "scopes": ["read"]})
    c.post("/api/push/subscribe", json={"endpoint": "https://fcm.googleapis.com/y", "keys": {}})
    with session() as db:
        assert db.query(McpToken).count() == 1 and db.query(PushSubscription).count() == 1
    boss.put(f"/api/users/{r['id']}", json={"username": "zweiter", "role": "user"})
    with session() as db:
        assert db.query(McpToken).count() == 0 and db.query(PushSubscription).count() == 0


def test_invited_admin_does_not_count_as_backup(boss):  # noqa: F811
    boss.post("/api/users", json={"username": "nochnicht", "role": "admin"})
    uid = boss.get("/api/auth/me").json()["id"]
    assert boss.put(f"/api/users/{uid}", json={"username": "chef", "role": "user"}).status_code == 400


def test_mail_password_not_sent_to_new_server(boss):  # noqa: F811
    boss.put("/api/settings", json={"smtp_host": "mail.firma.test", "smtp_password": "geheim"})
    assert boss.get("/api/settings").json()["smtp_password_set"]
    boss.put("/api/settings", json={"smtp_host": "evil.test", "webhook_url": "https://hook.test/SECRET"})
    assert not boss.get("/api/settings").json()["smtp_password_set"]
    with session() as db:
        assert not any("SECRET" in e.detail for e in db.scalars(select(AuditEntry)))


_ = URL
