"""Gesichtserkennung bekannter Personen: Einwilligung, Einlernen, Erkennen, Alarmregeln, Löschen.

Die echten Modelle (YuNet, SFace) sind hier nicht nötig. Ein Ersatz behandelt ein einfarbiges Bild als Gesicht, dessen
Merkmal von der Farbe abhängt: gleiche Farbe heißt gleiche Person. So prüfen die Tests die ganze Logik drumherum."""

import asyncio

import cv2
import numpy as np
import pytest
from sqlalchemy import func, select
from test_app import add_cam, add_user, boss, clean, client, group  # noqa: F401

from ophanim import appsettings
from ophanim.config import settings
from ophanim.db import now, session
from ophanim.models import AlarmRule, AuditEntry, Event, FaceSample, Person
from ophanim.services import faces as faces_mod
from ophanim.services.notify import AlarmEngine


class FakeDetector:
    def setInputSize(self, size):
        self.size = size

    def detect(self, img):
        """Das Gesicht ist die nicht schwarze Fläche im Bild."""
        ys, xs = np.nonzero(img.max(axis=2) >= 10)
        if not len(xs):
            return 1, None
        x, y = float(xs.min()), float(ys.min())
        row = np.array([[x, y, xs.max() - x + 1, ys.max() - y + 1, *([0.0] * 10), 0.99]], np.float32)
        return 1, row


class FakeRecognizer:
    def alignCrop(self, img, face):
        x, y, w, h = (int(v) for v in face[:4])
        return cv2.resize(img[y:y + h, x:x + w], (112, 112))

    def feature(self, aligned):
        v = np.zeros((1, 128), np.float32)
        v[0, int(aligned.mean()) % 128] = 1.0
        return v


@pytest.fixture(autouse=True)
def engine():
    e = faces_mod.engine
    e.detector, e.recognizer, e.error = FakeDetector(), FakeRecognizer(), ""
    e.reload()
    yield e
    e.detector = e.recognizer = None


def face(value: int, size: int = 200) -> np.ndarray:
    return np.full((size, size, 3), value, np.uint8)


def png(value: int, size: int = 200) -> bytes:
    return cv2.imencode(".png", face(value, size))[1].tobytes()


def person(boss, name="Paul", photo=50) -> int:  # noqa: F811
    r = boss.post("/api/people", json={"name": name, "consent": True, "consent_note": "schriftlich, Ordner Datenschutz"})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = boss.post(f"/api/people/{pid}/samples", files={"file": ("p.png", png(photo), "image/png")})
    assert r.status_code == 200, r.text
    return pid


def actions(name: str) -> list[str]:
    with session() as db:
        return list(db.scalars(select(AuditEntry.detail).where(AuditEntry.action == name)))


# ---------------------------------------------------------------- Einwilligung und Einlernen


def test_no_person_without_consent(boss):  # noqa: F811
    r = boss.post("/api/people", json={"name": "Paul"})
    assert r.status_code == 400
    with session() as db:
        assert db.scalar(select(func.count()).select_from(Person)) == 0


def test_consent_is_recorded_with_who_and_how(boss):  # noqa: F811
    pid = person(boss)
    data = boss.get("/api/people").json()
    p = next(x for x in data["people"] if x["id"] == pid)
    assert p["consent_by"] == "chef" and p["consent_note"].startswith("schriftlich") and len(p["samples"]) == 1
    assert actions("person_created") and actions("face_added")
    boss.put("/api/auth/profile", json={"display_name": "Paula Chef", "email": ""})
    p = next(x for x in boss.get("/api/people").json()["people"] if x["id"] == pid)
    assert p["consent_by"] == "chef" and p["consent_by_display"] == "Paula Chef"


def test_photo_without_face_or_too_small_is_rejected(boss):  # noqa: F811
    pid = person(boss)
    r = boss.post(f"/api/people/{pid}/samples", files={"file": ("x.png", png(0), "image/png")})
    assert r.status_code == 400 and "face" in r.json()["detail"].lower()
    r = boss.post(f"/api/people/{pid}/samples", files={"file": ("x.png", png(50, 60), "image/png")})
    assert r.status_code == 400 and "small" in r.json()["detail"].lower()


def test_only_admins_manage_people_and_see_faces(boss):  # noqa: F811
    pid = person(boss)
    sid = boss.get("/api/people").json()["people"][0]["samples"][0]["id"]
    img = boss.get(f"/api/people/{pid}/samples/{sid}.jpg")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    cid = add_cam()
    u = add_user(boss, "wache", [{"group_id": group(boss, "Alle", [cid]), "permissions": ["live", "playback"]}])
    assert u.get("/api/people").status_code == 403
    assert u.get(f"/api/people/{pid}/samples/{sid}.jpg").status_code == 403
    assert u.post("/api/people", json={"name": "X", "consent": True}).status_code == 403


# ---------------------------------------------------------------- Erkennen


def test_known_face_is_recognized_unknown_face_is_not_kept(engine):
    with session() as db:
        p = Person(name="Paul", consent_by="chef")
        db.add(p)
        db.flush()
        vec, thumb = engine.enroll(face(50))
        db.add(FaceSample(person_id=p.id, embedding=vec, thumb=thumb))
        pid = p.id
    engine.reload()
    hit = engine.identify(face(50, 400))
    assert hit and hit.person_id == pid and hit.score > 0.9
    assert engine.identify(face(90, 400)) is None
    # Das unbekannte Gesicht hat keine Spur hinterlassen.
    with session() as db:
        assert db.scalar(select(func.count()).select_from(FaceSample)) == 1


def test_person_box_narrows_the_search(engine):
    """Mit Personenrahmen wird zuerst nur im oberen Teil des Rahmens gesucht."""
    with session() as db:
        p = Person(name="Paul")
        db.add(p)
        db.flush()
        vec, thumb = engine.enroll(face(50))
        db.add(FaceSample(person_id=p.id, embedding=vec, thumb=thumb))
    engine.reload()
    img = np.zeros((720, 1280, 3), np.uint8)
    img[100:400, 500:800] = 50
    assert engine.identify(img, [0.39, 0.13, 0.63, 0.9])


def test_nothing_is_compared_without_known_people(engine):
    engine.reload()
    assert engine.identify(face(50)) is None


# ---------------------------------------------------------------- Ereignisse und Regeln


def make_event(cid: int, person_id: int | None = None) -> int:
    with session() as db:
        e = Event(camera_id=cid, label="person", sources=["server"], start=now(), person_id=person_id, person_score=0.8 if person_id else 0)
        db.add(e)
        db.flush()
        return e.id


def test_event_shows_name_and_search_filters_by_person(boss):  # noqa: F811
    pid = person(boss)
    cid = add_cam()
    known, unknown = make_event(cid, pid), make_event(cid)
    rows = boss.get("/api/events").json()
    by_id = {r["id"]: r for r in rows}
    assert by_id[known]["person"] == {"id": pid, "name": "Paul"} and by_id[unknown]["person"] is None
    assert [r["id"] for r in boss.get(f"/api/events?person={pid}").json()] == [known]
    assert [r["id"] for r in boss.get("/api/events?person=unknown").json()] == [unknown]


def run_rules(eid: int, recognized: bool) -> list[str]:
    fired = []
    eng = AlarmEngine()

    async def fake_run(r, ev, cam):
        fired.append(r.name)

    eng._run = fake_run
    asyncio.run(eng.handle(eid, recognized=recognized))
    return fired


def test_rules_with_person_filter_wait_for_recognition(boss):  # noqa: F811
    pid = person(boss)
    cid = add_cam()
    appsettings.update({"armed": True})
    with session() as db:
        db.add_all([AlarmRule(name="alle", labels=["person"], people="", cooldown=0),
                    AlarmRule(name="fremd", labels=["person"], people="unknown", cooldown=0),
                    AlarmRule(name="bekannt", labels=["person"], people="known", cooldown=0)])
    stranger = make_event(cid)
    # Sofort: nur die Regel ohne Personenfilter. Nach der Erkennung: die passende mit Filter.
    assert run_rules(stranger, False) == ["alle"]
    assert run_rules(stranger, True) == ["fremd"]
    friend = make_event(cid, pid)
    assert run_rules(friend, True) == ["bekannt"]


def test_rule_preview_respects_person_filter(boss):  # noqa: F811
    pid = person(boss)
    cid = add_cam()
    make_event(cid, pid)
    make_event(cid)
    body = {"name": "x", "labels": ["person"], "cooldown": 0, "only_armed": False}
    assert boss.post("/api/rules/preview", json={**body, "people": "unknown"}).json()["count"] == 1
    assert boss.post("/api/rules/preview", json={**body, "people": "known"}).json()["count"] == 1
    assert boss.post("/api/rules/preview", json={**body, "people": "nobody"}).status_code == 422


# ---------------------------------------------------------------- Widerruf und Rechte an der Kamera


def test_deleting_a_person_removes_faces_and_names_in_events(boss, engine):  # noqa: F811
    pid = person(boss)
    eid = make_event(add_cam(), pid)
    assert boss.delete(f"/api/people/{pid}").status_code == 200
    with session() as db:
        assert db.scalar(select(func.count()).select_from(FaceSample)) == 0
        assert db.get(Event, eid).person_id is None
    assert engine.identify(face(50)) is None
    assert actions("person_deleted")


def test_only_admins_switch_face_recognition_on_a_camera(boss):  # noqa: F811
    cid = add_cam()
    g = group(boss, "Technik", [cid])
    tech = add_user(boss, "technik", [{"group_id": g, "permissions": ["live", "configure"]}])
    cam = tech.get(f"/api/cameras/{cid}").json()
    body = {k: cam[k] for k in ("name", "kind", "location", "detect_labels", "record_mode", "retention_hours", "event_retention_hours")}
    r = tech.put(f"/api/cameras/{cid}", json={**body, "face_recognition": True})
    assert r.status_code == 403
    assert boss.put(f"/api/cameras/{cid}", json={**body, "face_recognition": True}).status_code == 200
    assert boss.get(f"/api/cameras/{cid}").json()["face_recognition"] is True


def test_recognition_needs_global_switch_and_camera_switch(boss):  # noqa: F811
    from ophanim.services.manager import manager

    cid = add_cam()
    assert manager._faces_wanted(cid) is False
    appsettings.update({"faces_enabled": True})
    assert manager._faces_wanted(cid) is False
    with session() as db:
        from ophanim.models import Camera

        db.get(Camera, cid).face_recognition = True
    assert manager._faces_wanted(cid) is True


def test_event_from_snapshot_can_teach_a_face(boss):  # noqa: F811
    pid = person(boss)
    cid = add_cam()
    eid = make_event(cid)
    rel = f"{cid}/{eid}.jpg"
    path = settings.snapshots_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(cv2.imencode(".jpg", face(50, 300))[1].tobytes())
    with session() as db:
        db.get(Event, eid).snapshot = rel
    r = boss.post(f"/api/people/{pid}/samples/from-event/{eid}")
    assert r.status_code == 200, r.text
    assert [s["source"] for s in r.json()["samples"]] == ["upload", "event"]


def test_event_flow_tries_again_and_then_tells_the_rules(boss, monkeypatch):  # noqa: F811
    """Erster Versuch ohne Gesicht, zweiter erkennt Paul. Erst danach laufen die wartenden Regeln."""
    from ophanim.services import events as events_mod
    from ophanim.services.faces import Match

    pid = person(boss)
    cid = add_cam()
    eid = make_event(cid)
    monkeypatch.setattr(events_mod, "FACE_TRIES", (0.0, 0.0, 0.0))
    mgr = events_mod.EventManager()
    tries, told = [], []

    async def recognize(cam_id, box):
        tries.append(box)
        return Match(pid, 0.71) if len(tries) == 2 else None

    async def recognized(event_id):
        told.append(event_id)

    mgr.faces_wanted, mgr.recognize, mgr.on_recognized = (lambda _cid: True), recognize, recognized
    a = events_mod.Active(eid, cid, "person", now(), now(), 0.9, {"server"}, box=[0.1, 0.1, 0.3, 0.8])
    mgr.active[(cid, "person")] = a

    async def go():
        await mgr._recognize(a)
        await asyncio.gather(*mgr._jobs)

    asyncio.run(go())
    assert len(tries) == 2 and tries[0] == [0.1, 0.1, 0.3, 0.8]
    assert told == [eid]
    with session() as db:
        e = db.get(Event, eid)
        assert e.person_id == pid and round(e.person_score, 2) == 0.71
        assert db.get(Person, pid).last_seen
    assert any("71 %" in d for d in actions("face_recognized"))


def test_rules_still_run_when_recognition_is_off(boss):  # noqa: F811
    """Ist die Erkennung aus, gilt jede Person als unbekannt: "nur Unbekannte" meldet weiter, "nur Bekannte" nie."""
    from ophanim.services import events as events_mod

    cid = add_cam()
    eid = make_event(cid)
    mgr = events_mod.EventManager()
    told = []

    async def recognized(event_id):
        told.append(event_id)

    mgr.faces_wanted, mgr.on_recognized = (lambda _cid: False), recognized
    a = events_mod.Active(eid, cid, "person", now(), now(), 0.9, {"camera"})

    async def go():
        await mgr._recognize(a)
        await asyncio.gather(*mgr._jobs)

    asyncio.run(go())
    assert told == [eid]


# ---------------------------------------------------------------- Einlernen mit dem Handy

# Die fünf Punkte eines Gesichts, das geradeaus schaut (Vorlage aus ArcFace, 112 x 112 Pixel).
STRAIGHT = np.array([0, 0, 112, 112, 38.3, 51.7, 73.5, 51.5, 56.0, 71.7, 41.5, 92.4, 70.7, 92.2, 0.99], np.float32)


def turned(dx=0.0, dy=0.0) -> np.ndarray:
    f = STRAIGHT.copy()
    f[8] += dx
    f[9] += dy
    return f


def test_head_pose_from_five_points():
    assert faces_mod.pose(STRAIGHT) == "center"
    assert faces_mod.pose(turned(dx=14)) == "left" and faces_mod.pose(turned(dx=-14)) == "right"
    assert faces_mod.pose(turned(dy=-6)) == "up" and faces_mod.pose(turned(dy=10)) == "down"
    # Halb gedreht zählt nicht, so landet kein unklares Bild in einer Richtung.
    assert faces_mod.pose(turned(dx=7)) is None


def sig(ink: bool = True) -> str:
    """Eine Unterschrift wie vom Handy: dunkler Strich auf weißem Grund, als PNG-Data-URL."""
    import base64

    img = np.full((150, 400, 3), 255, np.uint8)
    if ink:
        cv2.polylines(img, [np.array([[20, 100], [80, 40], [140, 110], [220, 50], [300, 120], [380, 60]], np.int32)], False, (20, 20, 20), 4)
    return "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", img)[1].tobytes()).decode()


def jpeg(value: int) -> bytes:
    return cv2.imencode(".jpg", face(value, 300))[1].tobytes()


def test_phone_enrollment_flow(boss, monkeypatch):  # noqa: F811
    from ophanim.api import people as people_api

    pid = person(boss)
    link = boss.post(f"/api/people/{pid}/enroll-link").json()
    assert link["qr"].startswith("data:image/svg+xml") and "/enroll/" in link["url"]
    token = link["url"].rsplit("/", 1)[1]
    phone = client()  # ohne Anmeldung
    info = phone.get(f"/api/enroll/{token}").json()
    assert info["name"] == "Paul" and info["consented"] is False and info["needed"] == ["center", "left", "right", "up", "down"]
    assert phone.post(f"/api/enroll/{token}/frame", files={"file": ("f.jpg", jpeg(50), "image/jpeg")}).status_code == 403
    assert phone.post(f"/api/enroll/{token}/consent", json={"consent": False}).status_code == 400
    assert phone.post(f"/api/enroll/{token}/consent", json={"consent": True, "signature": sig()}).json()["consented"] is True
    sequence = iter(["center", "center", "left", "right", "up", "down"])
    monkeypatch.setattr(people_api, "pose", lambda _face: next(sequence))
    results = [phone.post(f"/api/enroll/{token}/frame", files={"file": ("f.jpg", jpeg(50), "image/jpeg")}).json() for _ in range(6)]
    assert [r["accepted"] for r in results] == [True, False, True, True, True, True]
    assert results[-1]["done"] is True
    # Der Link ist verbraucht, die Fotos sind da, die Einwilligung der Person steht im Protokoll.
    assert phone.get(f"/api/enroll/{token}").status_code == 404
    p = next(x for x in boss.get("/api/people").json()["people"] if x["id"] == pid)
    assert [s["source"] for s in p["samples"]].count("phone") == 5 and p["self_consent_at"] and p["enroll"] is None
    assert actions("face_consent") and actions("enroll_link_created")


def test_phone_enrollment_can_finish_after_three_directions(boss, monkeypatch):  # noqa: F811
    from ophanim.api import people as people_api

    pid = person(boss)
    token = boss.post(f"/api/people/{pid}/enroll-link").json()["url"].rsplit("/", 1)[1]
    phone = client()
    phone.post(f"/api/enroll/{token}/consent", json={"consent": True, "signature": sig()})
    sequence = iter(["center", "left", "right"])
    monkeypatch.setattr(people_api, "pose", lambda _face: next(sequence))
    phone.post(f"/api/enroll/{token}/frame", files={"file": ("f.jpg", jpeg(50), "image/jpeg")})
    assert phone.post(f"/api/enroll/{token}/finish").status_code == 400  # erst geradeaus und beide Seiten
    for _ in range(2):
        phone.post(f"/api/enroll/{token}/frame", files={"file": ("f.jpg", jpeg(50), "image/jpeg")})
    assert phone.post(f"/api/enroll/{token}/finish").json() == {"done": True}
    assert phone.get(f"/api/enroll/{token}").status_code == 404


def test_enrollment_links_expire_and_are_replaced(boss):  # noqa: F811
    pid = person(boss)
    old = boss.post(f"/api/people/{pid}/enroll-link").json()["url"].rsplit("/", 1)[1]
    new = boss.post(f"/api/people/{pid}/enroll-link").json()["url"].rsplit("/", 1)[1]
    assert client().get(f"/api/enroll/{old}").status_code == 404
    with session() as db:
        db.get(Person, pid).enroll_expires = now() - 1
    assert client().get(f"/api/enroll/{new}").status_code == 404
    assert client().get("/api/enroll/quatsch").status_code == 404


def test_page_may_use_the_camera_only_itself(boss):  # noqa: F811
    policy = boss.get("/api/health").headers["permissions-policy"]
    assert "camera=(self)" in policy and "geolocation=()" in policy


def test_person_signs_consent_on_the_phone(boss, monkeypatch):  # noqa: F811
    """Ohne Bestätigung durch den Administrator: Die Person unterschreibt selbst, vorher gibt es keine Fotos."""
    from ophanim.api import people as people_api

    r = boss.post("/api/people", json={"name": "Mara", "sign_on_phone": True})
    assert r.status_code == 200 and r.json()["consent_pending"] is True and r.json()["consent_by"] == ""
    pid = r.json()["id"]
    assert boss.post(f"/api/people/{pid}/samples", files={"file": ("p.png", png(50), "image/png")}).status_code == 409
    assert boss.get(f"/api/people/{pid}/signature.png").status_code == 404
    token = boss.post(f"/api/people/{pid}/enroll-link").json()["url"].rsplit("/", 1)[1]
    phone = client()
    # Ohne Unterschrift, mit leerem Feld oder mit etwas anderem als PNG geht es nicht weiter.
    assert phone.post(f"/api/enroll/{token}/consent", json={"consent": True}).status_code == 400
    assert phone.post(f"/api/enroll/{token}/consent", json={"consent": True, "signature": sig(ink=False)}).status_code == 400
    assert phone.post(f"/api/enroll/{token}/consent", json={"consent": True, "signature": "data:image/png;base64,AAAA"}).status_code == 400
    # Ein Antippen: ein dicker Punkt, auch auf einem Bild in hoher Auflösung.
    import base64

    dot = np.full((60, 60, 3), 255, np.uint8)
    cv2.circle(dot, (30, 30), 12, (20, 20, 20), -1)
    tap = "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", dot)[1].tobytes()).decode()
    assert phone.post(f"/api/enroll/{token}/consent", json={"consent": True, "signature": tap}).status_code == 400
    assert phone.post(f"/api/enroll/{token}/consent", json={"consent": True, "signature": sig()}).json()["consented"] is True
    p = next(x for x in boss.get("/api/people").json()["people"] if x["id"] == pid)
    assert p["consent_pending"] is False and p["signed"] is True and p["consent_at"] and p["self_consent_at"]
    img = boss.get(f"/api/people/{pid}/signature.png")
    assert img.status_code == 200 and img.content[:8] == b"\x89PNG\r\n\x1a\n"
    monkeypatch.setattr(people_api, "pose", lambda _face: "center")
    assert phone.post(f"/api/enroll/{token}/frame", files={"file": ("f.jpg", jpeg(50), "image/jpeg")}).json()["accepted"] is True
    assert any("Signed" in d for d in actions("face_consent"))


def test_signature_is_only_for_admins(boss):  # noqa: F811
    pid = boss.post("/api/people", json={"name": "Mara", "sign_on_phone": True}).json()["id"]
    token = boss.post(f"/api/people/{pid}/enroll-link").json()["url"].rsplit("/", 1)[1]
    client().post(f"/api/enroll/{token}/consent", json={"consent": True, "signature": sig()})
    cid = add_cam()
    u = add_user(boss, "wache", [{"group_id": group(boss, "Alle", [cid]), "permissions": ["live"]}])
    assert u.get(f"/api/people/{pid}/signature.png").status_code == 403
    assert client().get(f"/api/people/{pid}/signature.png").status_code in (401, 403)
