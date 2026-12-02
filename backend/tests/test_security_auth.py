"""Regressionstests zur Prüfung von Anmeldung, Verwaltung und KI-Zugang. Jeder Test ist nach dem Angriff benannt, den er abwehrt."""

import json
import sys
import time

import pyotp
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_app import PW, URL, add_cam, add_user, boss, clean, client, enable_totp, group  # noqa: F401
from test_mcp import call, key, limits, mcp, rpc  # noqa: F401

from ophanim import appsettings, security
from ophanim.db import now, session
from ophanim.main import app
from ophanim.models import AuditEntry, AuthSession, Camera, Event, McpToken, Person, PushSubscription, User
from ophanim.services.manager import manager

PUSH = "https://fcm.googleapis.com/fcm/send/"


def _stale(c=None) -> None:
    with session() as db:
        db.query(AuthSession).update({"auth_at": now() - 3600})


def _audit_count(action: str | None = None) -> int:
    with session() as db:
        q = select(func.count(AuditEntry.id))
        return db.scalar(q.where(AuditEntry.action == action) if action else q)


# ---------------------------------------------------------------- 1. Kontosperre als Waffe


def test_lockout_dos_from_20_addresses(boss, monkeypatch):  # noqa: F811
    ip = {"v": "192.168.1.10"}
    monkeypatch.setattr("ophanim.api.auth.client_ip", lambda r: ip["v"])
    owner = client()
    assert owner.post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 200
    cookie = owner.cookies.get(security.device_cookie_name())
    assert cookie and cookie.startswith("1.")
    for n in range(20):
        ip["v"] = f"192.168.1.{100 + n}"
        for _ in range(5):
            client().post("/api/auth/login", json={"username": "chef", "password": "falsch"})
    assert security.user_failures.full("chef")
    # Der echte Besitzer kommt aus seinem bekannten Browser trotzdem hinein, auch von einer neuen Adresse.
    ip["v"] = "192.168.1.11"
    assert owner.post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 200
    # Ein fremder Browser bleibt gesperrt, ebenso ein gefälschter oder fremder Gerätenachweis.
    assert client().post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 401
    forged = client()
    forged.cookies.set(security.device_cookie_name(), f"1.{int(now()) + 999}.{'0' * 64}")
    assert forged.post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 401
    expired = client()
    with session() as db:
        expired.cookies.set(security.device_cookie_name(), security.device_token(db.get(User, 1), int(now()) - 1))
    assert expired.post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 401
    # Die Sperre je Adresse gilt auch mit Gerätenachweis.
    ip["v"] = "192.168.1.100"
    assert owner.post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 401


def test_device_cookie_is_host_only_httponly_and_strict(boss):  # noqa: F811
    r = client().post("/api/auth/login", json={"username": "chef", "password": PW})
    dev = [h for h in r.headers.get_list("set-cookie") if h.startswith("__Host-ophanim_dev=")]
    assert dev and "HttpOnly" in dev[0] and "Secure" in dev[0] and "SameSite=strict" in dev[0] and "Path=/" in dev[0]
    one, two = User(id=1, device_salt="a" * 16), User(id=2, device_salt="a" * 16)
    assert security.device_token(two) != security.device_token(one) and not security.device_token(one).startswith("2.")


def test_admin_can_lift_a_lockout(boss, monkeypatch):  # noqa: F811
    ip = {"v": ""}
    monkeypatch.setattr("ophanim.api.auth.client_ip", lambda r: ip["v"])
    add_user(boss, "opfer")
    for n in range(20):
        ip["v"] = f"10.1.0.{n}"
        for _ in range(5):
            client().post("/api/auth/login", json={"username": "opfer", "password": "falsch"})
    ip["v"] = "10.1.0.200"
    assert client().post("/api/auth/login", json={"username": "opfer", "password": PW}).status_code == 401
    uid = next(u["id"] for u in boss.get("/api/users").json() if u["username"] == "opfer")
    assert next(u for u in boss.get("/api/users").json() if u["id"] == uid)["locked"] is True
    _stale()
    assert boss.post(f"/api/users/{uid}/unlock").json()["detail"]["code"] == "reauth"
    assert boss.post("/api/auth/reauth", json={"password": PW}).status_code == 200
    assert boss.post(f"/api/users/{uid}/unlock").status_code == 200
    assert client().post("/api/auth/login", json={"username": "opfer", "password": PW}).status_code == 200
    ip["v"] = "10.1.0.3"  # auch die Sperren je Adresse sind aufgehoben
    assert client().post("/api/auth/login", json={"username": "opfer", "password": PW}).status_code == 200
    assert _audit_count("user_unlocked") == 1
    user = add_user(boss, "kein-admin")
    assert user.post(f"/api/users/{uid}/unlock").status_code == 403


# ---------------------------------------------------------------- 2. Passwort ändern ohne zweiten Faktor


def test_password_change_needs_no_second_factor_and_no_fresh(boss):  # noqa: F811
    other = client()
    assert other.post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 200
    assert other.post("/api/push/subscribe", json={"endpoint": PUSH + "anderes", "keys": {}}).status_code == 200
    assert boss.post("/api/push/subscribe", json={"endpoint": PUSH + "dieses", "keys": {}}).status_code == 200
    with session() as db:  # ein Push-Gerät aus einer längst abgelaufenen Sitzung
        db.add(PushSubscription(user_id=1, endpoint=PUSH + "alt", data={}, session_id=None))
    assert boss.post("/api/mcp/tokens", json={"name": "KI", "scopes": ["read"]}).status_code == 200
    secret, _ = enable_totp(boss)
    _stale()  # unbeaufsichtigter Arbeitsplatz
    r = boss.post("/api/auth/password", json={"current": PW, "new": "Ganz-Neues-Passwort-99"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "reauth"
    assert boss.post("/api/auth/reauth", json={"password": PW}).status_code == 401  # ohne Code geht es nicht
    with session() as db:
        db.query(User).update({"totp_last_step": 0})
    assert boss.post("/api/auth/reauth", json={"password": PW, "code": pyotp.TOTP(secret).now()}).status_code == 200
    assert boss.post("/api/auth/password", json={"current": PW, "new": "Ganz-Neues-Passwort-99"}).status_code == 200
    # Alles, was jemand mit dem alten Passwort eingerichtet haben könnte, ist weg. Nur diese Sitzung und ihr Gerät bleiben.
    assert other.get("/api/auth/me").status_code == 401
    assert boss.get("/api/auth/me").status_code == 200
    with session() as db:
        assert db.query(AuthSession).count() == 1 and db.query(McpToken).count() == 0
        assert [s.endpoint for s in db.scalars(select(PushSubscription))] == [PUSH + "dieses"]


# ---------------------------------------------------------------- 3. Notzugang lässt das alte Passwort gelten


def test_reset_admin_leaves_old_password_valid_without_2fa(boss, monkeypatch, capsys):  # noqa: F811
    enable_totp(boss)
    appsettings.update({"require_2fa": "all"})
    monkeypatch.setattr(sys, "argv", ["reset_admin", "chef"])
    from ophanim import reset_admin

    reset_admin.main()
    link = capsys.readouterr().out.strip().rsplit("/", 1)[1]
    r = client().post("/api/auth/login", json={"username": "chef", "password": PW})
    assert r.status_code == 401
    with session() as db:
        u = db.scalar(select(User))
        assert u.password_hash is None and not u.has_2fa
    c = client()
    assert c.post(f"/api/auth/invite/{link}", json={"password": "Neues-Passwort-fuer-Notfall-1"}).status_code == 200
    assert c.get("/api/auth/me").json()["enroll_2fa"] is True


def test_admin_2fa_reset_also_clears_the_password(boss):  # noqa: F811
    u = add_user(boss, "zweiter")
    enable_totp(u)
    uid = u.get("/api/auth/me").json()["id"]
    r = boss.post(f"/api/users/{uid}/reset-2fa")
    assert r.status_code == 200 and "/invite/" in r.json()["invite"]
    assert u.get("/api/auth/me").status_code == 401
    assert client().post("/api/auth/login", json={"username": "zweiter", "password": PW}).status_code == 401
    assert next(x for x in boss.get("/api/users").json() if x["id"] == uid)["pending"] is True
    c = client()
    assert c.post("/api/auth/invite/" + r.json()["invite"].rsplit("/", 1)[1], json={"password": "Neu-und-sicher-2026"}).json() == {"ok": True, "login": False}
    assert c.get("/api/auth/me").json()["totp"] is False


# ---------------------------------------------------------------- 4. Raten in einer offenen Sitzung


def test_reauth_password_guessing_not_counted(boss):  # noqa: F811
    for _ in range(8):
        assert boss.post("/api/auth/reauth", json={"password": "falsch"}).status_code == 401
    assert boss.post("/api/auth/reauth", json={"password": "falsch"}).status_code == 429
    # Die Fehlversuche zählen zur Kontosperre und zur Tagesgrenze.
    assert len(security.user_failures._hits["chef"]) == 8
    assert "reauth:1" in security.mfa_user_daily._hits
    security.mfa_limiter._hits.clear()  # die Viertelstunde ist noch nicht um, die Fünf-Minuten-Grenze schon
    assert boss.post("/api/auth/reauth", json={"password": "falsch"}).status_code == 401
    r = boss.post("/api/auth/password", json={"current": "falsch", "new": "Ganz-Neues-Passwort-99"})
    # Der zehnte Fehlversuch beendet die Sitzung.
    assert r.status_code == 401 and "signed out" in r.text
    assert boss.get("/api/auth/me").status_code == 401
    assert _audit_count("session_revoked") == 1


# ---------------------------------------------------------------- 5. Protokoll fluten über den KI-Zugang


def _rotating(prefix: str) -> TestClient:
    n = {"i": 0}

    async def asgi(scope, receive, send):
        n["i"] += 1
        return await app({**scope, "client": (f"{prefix}{n['i']:x}", 1234)}, receive, send)

    return TestClient(asgi, base_url=URL)


def test_mcp_denials_flood_audit_by_ipv6_rotation(boss):  # noqa: F811
    from ophanim.mcp_server import _denial_logged

    _denial_logged._hits.clear()
    c = _rotating("2001:db8:1:2::")
    before = _audit_count()
    # Ausgeschaltet: nicht vorhanden, kein Eintrag.
    codes = {c.post("/mcp", json={}, headers={"authorization": "Bearer x"}).status_code for _ in range(50)}
    assert codes == {404} and _audit_count() == before
    appsettings.update({"mcp_enabled": True})
    codes = [c.post("/mcp", json={}, headers={"authorization": "Bearer x"}).status_code for _ in range(300)]
    # Ein /64-Netz zählt als eine Adresse, und dieselbe Abweisung steht nur einmal im Protokoll.
    assert codes[:20] == [401] * 20 and set(codes[20:]) == {429}
    assert _audit_count("mcp_denied") == 1


# ---------------------------------------------------------------- 6. Ganze Anlage mit dem Recht an einer Kamera


def test_arm_on_one_camera_cannot_disarm_the_whole_system(boss):  # noqa: F811
    a, b = add_cam("A"), add_cam("B")
    ga, gb = group(boss, "GA", [a]), group(boss, "GB", [b])
    one = add_user(boss, "einer", [{"group_id": ga, "permissions": ["live", "arm"]}, {"group_id": gb, "permissions": ["live"]}])
    both = add_user(boss, "beide", [{"group_id": ga, "permissions": ["arm"]}, {"group_id": gb, "permissions": ["arm"]}])
    assert boss.post("/api/arm", json={"armed": True}).status_code == 200
    r = one.post("/api/arm", json={"armed": False})
    assert r.status_code == 403 and "every active camera" in r.json()["detail"]
    r = one.post("/api/arm", json={"armed": False}, headers={"x-ophanim-lang": "de"})
    assert "jede aktive Kamera" in r.json()["detail"]
    assert appsettings.get("armed") is True
    assert both.post("/api/arm", json={"armed": False}).status_code == 200
    # Eine abgeschaltete Kamera zählt nicht mit.
    with session() as db:
        db.get(Camera, b).enabled = False
    assert one.post("/api/arm", json={"armed": True}).status_code == 200


# ---------------------------------------------------------------- 7. KI blendet eine Kamera


class FakeLink:
    online = True

    def __init__(self):
        self.calls = []

    async def set_control(self, k, v):
        self.calls.append((k, v))

    async def reboot(self):
        self.calls.append(("reboot", None))

    async def goto_preset(self, p):
        self.calls.append(("preset", p))

    def controls(self):
        return [{"key": "brightness", "value": 50}]


def test_ai_control_key_can_blank_the_image(mcp, boss):  # noqa: F811
    t = key(boss, ["read"])
    with session() as db:  # Schlüssel aus einer früheren Version, nur mit „control“
        db.scalar(select(McpToken)).scopes = ["control"]
    cid = add_cam()
    link = FakeLink()
    manager.links[cid] = link
    try:
        assert rpc(mcp, t, "tools/list").json()["result"]["tools"] == []
        for k, v in (("brightness", 0), ("contrast", 0), ("ir", False), ("md_sensitivity", 1), ("osd_time", "Off"), ("privacy_mode", True)):
            r = call(mcp, t, "ophanim_set_camera_setting", camera_id=cid, key=k, value=v)
            assert r.get("error") or r["result"].get("isError"), k
        assert link.calls == []
        # Lesen geht mit „read“, ändern nie.
        t2 = key(boss, ["read"])
        res = call(mcp, t2, "ophanim_get_camera_settings", camera_id=cid)["result"]
        assert not res.get("isError") and json.loads(res["content"][0]["text"])[0]["key"] == "brightness"
    finally:
        manager.links.pop(cid, None)


# ---------------------------------------------------------------- 8. KI erfährt erkannte Personen


def test_ai_read_scope_sees_face_identities(mcp, boss):  # noqa: F811
    cid = add_cam()
    with session() as db:
        p = Person(name="Erika Mustermann", consent_by="chef", consent_note="")
        db.add(p)
        db.flush()
        db.add(Event(camera_id=cid, label="person", sources=["server"], start=time.time() - 60, end=time.time() - 50, score=0.9,
                     person_id=p.id, person_score=0.8, note="geheime Notiz", reviewed_by="chef"))
    text = call(mcp, key(boss, ["read"]), "ophanim_search_events")["result"]["content"][0]["text"]
    ev = json.loads(text)["events"][0]
    assert "Erika" not in text and "geheime" not in text and '"chef"' not in text
    assert ev["person"] == {"known": True} and "person_score" not in ev and ev["reviewed_by"] == "yes"
    text = call(mcp, key(boss, ["read"]), "ophanim_get_overview")["result"]["content"][0]["text"]
    assert "Erika" not in text
    # Auch mit „people“ erfährt die KI keinen Namen: Den sehen nur Administratoren selbst.
    text = call(mcp, key(boss, ["read", "people"]), "ophanim_search_events")["result"]["content"][0]["text"]
    assert "Erika" not in text and json.loads(text)["events"][0]["person"] == {"known": True}


# ---------------------------------------------------------------- 9. Push überlebt das Ende der Sitzung


def test_push_survives_end_of_session_and_shows_on_for_another_user(boss):  # noqa: F811
    other = client()
    assert other.post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 200
    assert other.post("/api/push/subscribe", json={"endpoint": PUSH + "tablet", "keys": {}}).status_code == 200
    assert boss.post("/api/push/subscribe", json={"endpoint": PUSH + "laptop", "keys": {}}).status_code == 200
    devices = boss.get("/api/auth/push-devices").json()
    assert {d["service"] for d in devices} == {"fcm.googleapis.com"} and [d["current"] for d in devices] == [True, False]
    assert "endpoint" not in json.dumps(devices) and "tablet" not in json.dumps(devices)
    # „Sitzung beenden“ nimmt das Gerät mit.
    sid = next(s["id"] for s in boss.get("/api/auth/sessions").json() if not s["current"])
    assert boss.delete(f"/api/auth/sessions/{sid}").status_code == 200
    assert len(boss.get("/api/auth/push-devices").json()) == 1
    # Abmelden ebenso.
    third = client()
    third.post("/api/auth/login", json={"username": "chef", "password": PW})
    third.post("/api/push/subscribe", json={"endpoint": PUSH + "kiosk", "keys": {}})
    assert len(boss.get("/api/auth/push-devices").json()) == 2
    third.post("/api/auth/logout")
    assert len(boss.get("/api/auth/push-devices").json()) == 1
    # An einem geteilten Rechner gehört die Push-Anmeldung des Browsers womöglich jemand anderem.
    mitarbeiter = add_user(boss, "mitarbeiter")
    assert mitarbeiter.post("/api/auth/push-devices/check", json={"endpoint": PUSH + "laptop"}).json() == {"mine": False}
    assert boss.post("/api/auth/push-devices/check", json={"endpoint": PUSH + "laptop"}).json() == {"mine": True}
    # Fremde Geräte lassen sich nicht entfernen, eigene schon.
    pid = boss.get("/api/auth/push-devices").json()[0]["id"]
    assert mitarbeiter.delete(f"/api/auth/push-devices/{pid}").status_code == 404
    assert boss.delete(f"/api/auth/push-devices/{pid}").status_code == 200
    assert boss.get("/api/auth/push-devices").json() == [] and _audit_count("push_device_removed") == 1


def test_expired_session_detaches_push_instead_of_hitting_a_reused_session(boss):  # noqa: F811
    """Alarme kommen weiter, wenn die Sitzung nur abläuft. Ein später neu vergebener Sitzungsschlüssel trifft das Gerät aber nicht."""
    boss.post("/api/push/subscribe", json={"endpoint": PUSH + "handy", "keys": {}})
    with session() as db:
        db.query(AuthSession).delete()  # Aufräumen abgelaufener Sitzungen
    c = client()
    c.post("/api/auth/login", json={"username": "chef", "password": PW})
    with session() as db:
        sub = db.scalar(select(PushSubscription))
        assert sub and sub.session_id is None
    c.post("/api/auth/logout")
    with session() as db:
        assert db.query(PushSubscription).count() == 1
