"""Regressionstests zur zweiten Sicherheitsprüfung: Namen erkannter Personen, Freigabe von Handyfotos, Gerätenachweis,
Anmelderennen. Jeder Test ist nach dem Angriff benannt, den er abwehrt."""

import asyncio
import base64

import cv2
import httpx
import numpy as np
from sqlalchemy import select
from test_app import PW, URL, H, add_cam, add_user, boss, clean, client  # noqa: F401
from test_faces import engine, jpeg, person, png  # noqa: F401
from test_mcp import call, key, limits, mcp  # noqa: F401

from ophanim import security
from ophanim.api import people as people_api
from ophanim.config import settings
from ophanim.db import now, session
from ophanim.main import app
from ophanim.models import AuditEntry, Event, FaceSample
from ophanim.services import events as events_mod
from ophanim.services import faces as faces_mod
from ophanim.services.faces import Match


def sig() -> str:
    img = np.full((200, 600, 3), 255, np.uint8)
    cv2.line(img, (20, 100), (580, 120), (0, 0, 0), 6)
    return "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", img)[1].tobytes()).decode()


def link(boss, pid) -> str:  # noqa: F811
    r = boss.post(f"/api/people/{pid}/enroll-link")
    assert r.status_code == 200, r.text
    return r.json()["url"].rsplit("/", 1)[1]


def recognise(pid: int, cid: int) -> int:
    with session() as db:
        e = Event(camera_id=cid, label="person", sources=["server"], start=now())
        db.add(e)
        db.flush()
        eid = e.id
    a = events_mod.Active(eid, cid, "person", now(), now(), 0.9, {"server"})
    events_mod.EventManager()._identified(a, Match(pid, 0.9))
    return eid


def audit_text() -> str:
    with session() as db:
        return "\n".join(f"{e.target}|{e.detail}" for e in db.scalars(select(AuditEntry)))


def enrol_by_phone(boss, pid, value=90):  # noqa: F811
    tok = link(boss, pid)
    phone = client()
    assert phone.post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": sig()}).status_code == 200
    return [phone.post(f"/api/enroll/{tok}/frame", files={"file": ("f.jpg", jpeg(value), "image/jpeg")}).json() for _ in range(5)]


# ---------------------------------------------------------------- 1. Namen im Protokoll


def test_auditor_cannot_read_recognised_names_from_audit(boss):  # noqa: F811
    cid = add_cam()
    aud = add_user(boss, "dsb", role="auditor")
    pid = person(boss, name="Paul Geheim")
    eid = recognise(pid, cid)
    boss.put(f"/api/people/{pid}", json={"name": "Paul Geheimer", "consent_note": ""})
    rows = aud.get("/api/audit").json()
    assert not [r for r in rows if "Paul" in r["target"] + r["detail"]]
    assert "Paul" not in aud.get("/api/audit.csv").text
    hit = next(r for r in rows if r["action"] == "face_recognized")
    assert f"#{pid}" in hit["detail"] and str(eid) in hit["detail"]
    assert {r["target"] for r in rows if r["action"] in ("person_created", "face_added", "person_updated")} == {f"person #{pid}"}


def test_names_do_not_survive_withdrawal_in_the_audit_log(boss):  # noqa: F811
    cid = add_cam()
    pid = person(boss, name="Paul Geheim")
    recognise(pid, cid)
    tok = link(boss, pid)
    client().post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": sig()})
    boss.delete(f"/api/people/{pid}/enroll-link")
    assert boss.delete(f"/api/people/{pid}").status_code == 200
    assert "Paul" not in audit_text()


# ---------------------------------------------------------------- 3. KI mit „people“


def test_mcp_people_scope_gets_no_recognised_names(mcp, boss):  # noqa: F811
    cid = add_cam()
    pid = person(boss, name="Paul Geheim")
    recognise(pid, cid)
    t = key(boss, ["read", "people"])
    assert "Paul" not in str(call(mcp, t, "ophanim_search_events"))
    assert "Paul" not in str(call(mcp, t, "ophanim_search_audit_log", action="face_recognized"))
    assert "Paul" not in str(call(mcp, t, "ophanim_get_overview"))
    assert "never names" in boss.get("/api/mcp/tokens").json()["scopes"]["people"]


# ---------------------------------------------------------------- 4. Handyfotos erst nach Freigabe


def test_link_holder_cannot_enrol_own_face_for_a_person_without_samples(boss, monkeypatch, engine):  # noqa: F811
    pid = boss.post("/api/people", json={"name": "Paul", "consent": True, "consent_note": "Ordner"}).json()["id"]
    poses = iter(["center", "left", "right", "up", "down"])
    monkeypatch.setattr(people_api, "pose", lambda _f: next(poses))
    rs = enrol_by_phone(boss, pid)
    assert all(r["accepted"] for r in rs) and rs[-1]["done"]
    # Fünf Fotos liegen bei der Person, erkannt wird damit noch niemand.
    assert engine.identify(np.full((200, 200, 3), 90, np.uint8)) is None
    p = next(x for x in boss.get("/api/people").json()["people"] if x["id"] == pid)
    assert len(p["samples"]) == 5 and not any(s["approved"] for s in p["samples"])
    # Ablehnen ist Löschen; der Rest wird freigegeben.
    first = p["samples"][0]["id"]
    assert boss.delete(f"/api/people/{pid}/samples/{first}").status_code == 200
    r = boss.post(f"/api/people/{pid}/samples/approve", json={"ids": [p["samples"][1]["id"]]})
    assert r.status_code == 200 and sum(s["approved"] for s in r.json()["samples"]) == 1
    m = engine.identify(np.full((200, 200, 3), 90, np.uint8))
    assert m and m.person_id == pid
    r = boss.post(f"/api/people/{pid}/samples/approve", json={})
    assert r.status_code == 200 and all(s["approved"] for s in r.json()["samples"])
    assert boss.post(f"/api/people/{pid}/samples/approve", json={}).status_code == 400
    assert boss.post(f"/api/people/{pid}/samples/approve", json={"ids": [first]}).status_code == 404
    with session() as db:
        row = db.scalar(select(AuditEntry).where(AuditEntry.action == "faces_approved").order_by(AuditEntry.id.desc()))
        assert row.target == f"person #{pid}"


def test_approving_phone_photos_needs_a_fresh_admin(boss, monkeypatch, engine):  # noqa: F811
    from ophanim.models import AuthSession

    pid = boss.post("/api/people", json={"name": "Paul", "consent": True}).json()["id"]
    poses = iter(["center", "left", "right", "up", "down"])
    monkeypatch.setattr(people_api, "pose", lambda _f: next(poses))
    enrol_by_phone(boss, pid)
    other = add_user(boss, "wache")
    assert other.post(f"/api/people/{pid}/samples/approve", json={}).status_code == 403
    with session() as db:
        db.query(AuthSession).update({"auth_at": now() - 3600})
    assert boss.post(f"/api/people/{pid}/samples/approve", json={}).status_code == 403


# ---------------------------------------------------------------- 5. Fremdes Gesicht über Foto oder Ereignis


def test_add_from_event_refuses_a_foreign_face(boss, engine):  # noqa: F811
    pid = person(boss, name="Paul", photo=50)
    cid = add_cam()
    (settings.snapshots_dir / str(cid)).mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(settings.snapshots_dir / f"{cid}/1.jpg"), np.full((200, 200, 3), 150, np.uint8))
    with session() as db:
        db.add(Event(id=1, camera_id=cid, label="person", sources=["server"], start=now(), snapshot=f"{cid}/1.jpg"))
    r = boss.post(f"/api/people/{pid}/samples/from-event/1")
    assert r.status_code == 400 and "does not match" in r.json()["detail"]
    assert engine.identify(np.full((200, 200, 3), 150, np.uint8)) is None
    r = boss.post(f"/api/people/{pid}/samples", files={"file": ("p.png", png(150), "image/png")})
    assert r.status_code == 400
    # Dasselbe Gesicht geht weiter.
    assert boss.post(f"/api/people/{pid}/samples", files={"file": ("p.png", png(50), "image/png")}).status_code == 200


# ---------------------------------------------------------------- 6. Gleichzeitige Anmeldeversuche


def test_concurrent_guesses_cannot_exceed_pair_limit(boss):  # noqa: F811
    async def run():
        tr = httpx.ASGITransport(app=app, client=("192.168.1.77", 1234))
        async with httpx.AsyncClient(transport=tr, base_url=URL, headers=H) as c:
            async def late():
                await asyncio.sleep(0.03)
                return await c.post("/api/auth/login", json={"username": "chef", "password": PW})
            wrong = [c.post("/api/auth/login", json={"username": "chef", "password": f"falsch-{i}"}) for i in range(19)]
            return await asyncio.gather(*wrong, late())

    rs = asyncio.run(run())
    assert rs[-1].status_code == 401
    assert len(security.pair_failures._hits.get("chef|192.168.1.77", [])) <= security.pair_failures.limit


def test_correct_password_does_not_use_up_a_failure_slot(boss):  # noqa: F811
    for _ in range(10):
        assert client().post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 200
    assert not security.pair_failures._hits.get("chef|testclient") and not security.user_failures._hits.get("chef")


# ---------------------------------------------------------------- 7. Gerätenachweis


def _lock(name: str) -> None:
    for _ in range(security.user_failures.limit):
        security.user_failures.add(name)


def test_device_cookie_dies_with_password_reset_and_2fa_reset(boss):  # noqa: F811
    u = add_user(boss, "otto")
    dev = u.cookies.get(security.device_cookie_name())
    uid = next(x for x in boss.get("/api/users").json() if x["username"] == "otto")["id"]
    tok = boss.post(f"/api/users/{uid}/reset-2fa").json()["invite"].rsplit("/", 1)[1]
    assert client().post(f"/api/auth/invite/{tok}", json={"password": "Ganz-Anderes-Pw-123"}).status_code == 200
    _lock("otto")
    c = client()
    c.cookies.set(security.device_cookie_name(), dev)
    assert c.post("/api/auth/login", json={"username": "otto", "password": "Ganz-Anderes-Pw-123"}).status_code == 401


def test_device_cookie_dies_with_own_password_change_but_this_browser_gets_a_new_one(boss):  # noqa: F811
    other = client()
    assert other.post("/api/auth/login", json={"username": "chef", "password": PW}).status_code == 200
    old = other.cookies.get(security.device_cookie_name())
    assert boss.post("/api/auth/password", json={"current": PW, "new": "Ganz-Neues-Passwort-99"}).status_code == 200
    new = boss.cookies.get(security.device_cookie_name())
    assert new and new != old
    _lock("chef")
    stale = client()
    stale.cookies.set(security.device_cookie_name(), old)
    assert stale.post("/api/auth/login", json={"username": "chef", "password": "Ganz-Neues-Passwort-99"}).status_code == 401
    fresh_dev = client()
    fresh_dev.cookies.set(security.device_cookie_name(), new)
    assert fresh_dev.post("/api/auth/login", json={"username": "chef", "password": "Ganz-Neues-Passwort-99"}).status_code == 200


def test_device_cookie_of_a_deleted_user_does_not_fit_the_next_one(boss):  # noqa: F811
    u = add_user(boss, "otto")
    dev = u.cookies.get(security.device_cookie_name())
    uid = next(x for x in boss.get("/api/users").json() if x["username"] == "otto")["id"]
    assert boss.delete(f"/api/users/{uid}").status_code == 200
    add_user(boss, "otto")
    _lock("otto")
    c = client()
    c.cookies.set(security.device_cookie_name(), dev)
    assert c.post("/api/auth/login", json={"username": "otto", "password": PW}).status_code == 401


def test_logout_removes_the_device_cookie_from_this_browser(boss):  # noqa: F811
    r = boss.post("/api/auth/logout")
    assert any(h.startswith(security.device_cookie_name() + "=") and "Max-Age=0" in h for h in r.headers.get_list("set-cookie"))


# ---------------------------------------------------------------- 8. Sicherheitsprüfung über die KI


def test_mcp_security_check_names_no_users_without_people_scope(mcp, boss):  # noqa: F811
    add_user(boss, "geheimer.benutzer")
    out = str(call(mcp, key(boss, ["read"]), "ophanim_security_check"))
    assert "geheimer.benutzer" not in out and "second factor" in out
    assert "geheimer.benutzer" in str(call(mcp, key(boss, ["read", "people"]), "ophanim_security_check"))


# ---------------------------------------------------------------- 9. Riesiges Standbild einer Kamera


def test_identify_shrinks_the_person_crop(engine, monkeypatch):  # noqa: F811
    sizes = []
    real = engine.detector.setInputSize
    monkeypatch.setattr(engine.detector, "setInputSize", lambda s: (sizes.append(s), real(s)))
    with session() as db:
        db.add(FaceSample(person_id=1, embedding=np.eye(128, dtype=np.float32)[90].tobytes(), thumb=b"", approved=True))
        from ophanim.models import Person
        db.add(Person(id=1, name="Paul"))
    engine.reload()
    big = np.full((3000, 5000, 3), 90, np.uint8)
    m = engine.identify(big, [0.0, 0.0, 1.0, 1.0])
    assert m and m.person_id == 1
    assert sizes and max(max(s) for s in sizes) <= faces_mod.MAX_SIDE


def test_system_usernames_are_reserved(boss):  # noqa: F811
    """"system" und "enroll-link" schreibt Ophanim selbst ins Protokoll. Kein Konto darf so heißen."""
    for name in ("system", "System", "enroll-link"):
        assert boss.post("/api/users", json={"username": name}).status_code == 422, name
    assert boss.post("/api/users", json={"username": "systemadmin"}).status_code == 200
