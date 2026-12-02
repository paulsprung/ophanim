"""Sicherheit rund um Bilder, Einlernen per Handy, Kameras und Aufnahmen. Regressionstests zu den geprüften Befunden."""

import asyncio
import base64
import struct
import subprocess
import threading
import time

import cv2
import httpx
import numpy as np
import pytest
from sqlalchemy import func, select
from test_app import H, URL, add_cam, add_user, boss, clean, client, group  # noqa: F401
from test_faces import engine, jpeg, person, png, sig  # noqa: F401

from ophanim.api import cameras as cameras_api
from ophanim.api import media as media_api
from ophanim.api import people as people_api
from ophanim.config import settings
from ophanim.db import now, session
from ophanim.main import app
from ophanim.models import AlarmRule, AuditEntry, AuthSession, Camera, Event, FaceSample, Person, Segment, User
from ophanim.services import media as media_svc
from ophanim.services import notify, retention
from ophanim.services.manager import manager


@pytest.fixture(autouse=True)
def limits():
    def reset():
        media_api._media_limiter._hits.clear()
        media_api._seen.clear()
        for lim in (people_api.enroll_bad_limiter, people_api.enroll_burst_limiter, people_api.enroll_link_limiter):
            lim._hits.clear()

    reset()
    yield
    reset()


def link(boss, pid) -> str:  # noqa: F811
    return boss.post(f"/api/people/{pid}/enroll-link").json()["url"].rsplit("/", 1)[1]


def frame(phone, tok, value: int):
    return phone.post(f"/api/enroll/{tok}/frame", files={"file": ("f.jpg", jpeg(value), "image/jpeg")})


def audit_rows(action: str) -> list[AuditEntry]:
    with session() as db:
        return list(db.scalars(select(AuditEntry).where(AuditEntry.action == action)))


# ---------------------------------------------------------------- 1. Bildbomben


def bomb(repeats: int, size: int = 64) -> bytes:
    """Progressives JPEG, dessen letzter Scan viele Male wiederholt ist. Wie sec-b/bomb.py, nur klein."""
    img = np.random.default_rng(1).integers(0, 255, (size, size, 3), np.uint8)
    data = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_PROGRESSIVE, 1])[1].tobytes()
    starts = [i for i in range(len(data) - 1) if data[i] == 0xFF and data[i + 1] == 0xDA]
    last = data[starts[-1]:-2]  # letzter Scan bis vor EOI
    return data[:-2] + last * repeats + b"\xff\xd9"


def test_progressive_jpeg_with_many_scans_is_refused():
    plain = cv2.imencode(".jpg", np.full((64, 64, 3), 90, np.uint8))[1].tobytes()
    progressive = bomb(0)
    assert media_svc.jpeg_scans(plain) == 1 and 1 < media_svc.jpeg_scans(progressive) <= 16
    assert media_svc.decode_image(plain) is not None and media_svc.decode_image(progressive) is not None
    evil = bomb(200)
    assert media_svc.jpeg_scans(evil) > media_svc.MAX_SCANS
    assert media_svc.decode_image(evil) is None and media_svc.decode_image(evil, ("jpeg", "png")) is None
    # Abgeschnitten oder ohne Aufbau: auch nichts.
    assert media_svc.decode_image(b"\xff\xd8\xff\xda\x00") is None


def test_bomb_is_refused_on_the_phone_link(boss):  # noqa: F811
    pid = person(boss)
    tok = link(boss, pid)
    phone = client()
    phone.post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": sig()})
    r = phone.post(f"/api/enroll/{tok}/frame", files={"file": ("f.jpg", bomb(200), "image/jpeg")})
    assert r.status_code == 400


def test_phone_images_have_a_smaller_pixel_limit(boss):  # noqa: F811
    assert media_svc.PHONE_PIXELS < media_svc.MAX_PIXELS
    # Eine Unterschrift mit 4200 x 4000 Pixeln (16,8 MP): unter der allgemeinen Grenze, über der für Handys.
    img = np.full((4000, 4200, 3), 255, np.uint8)
    cv2.line(img, (100, 2000), (4100, 2100), (0, 0, 0), 30)
    url = "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 9])[1].tobytes()).decode()
    assert len(url) < 400_000
    pid = boss.post("/api/people", json={"name": "Mara", "sign_on_phone": True}).json()["id"]
    tok = link(boss, pid)
    r = client().post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": url})
    assert r.status_code == 400


def test_untrusted_images_are_decoded_in_their_own_small_pool(monkeypatch):
    seen = []
    real = media_svc.decode_image

    def spy(*a):
        seen.append(threading.current_thread().name)
        return real(*a)

    monkeypatch.setattr(media_svc, "decode_image", spy)
    data = cv2.imencode(".jpg", np.full((32, 32, 3), 90, np.uint8))[1].tobytes()
    assert asyncio.run(media_svc.decode_untrusted(data)) is not None
    assert seen and seen[0].startswith("decode") and media_svc.decode_pool._max_workers <= 4


# ---------------------------------------------------------------- 2. Fremde Gesichter über den Handy-Link


def test_link_holder_cannot_enrol_foreign_faces(boss, monkeypatch, engine):  # noqa: F811
    pid = person(boss, photo=50)  # Paul hat Farbe 50
    tok = link(boss, pid)
    phone = client()
    phone.post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": sig()})
    monkeypatch.setattr(people_api, "pose", lambda _f: "center")
    first = frame(phone, tok, 90).json()
    assert first["accepted"] is False and first["hint"]
    assert frame(phone, tok, 120).json()["accepted"] is False
    # Beim dritten fremden Gesicht ist der Link weg, und das steht im Protokoll.
    assert frame(phone, tok, 150).status_code == 404
    assert phone.get(f"/api/enroll/{tok}").status_code == 404
    rows = audit_rows("enroll_link_revoked")
    assert rows and rows[-1].user == "enroll-link" and rows[-1].target == f"person #{pid}"
    assert engine.identify(np.full((200, 200, 3), 90, np.uint8)) is None
    with session() as db:
        assert db.scalar(select(func.count(FaceSample.id)).where(FaceSample.person_id == pid, FaceSample.source == "phone")) == 0


def test_link_binds_to_the_first_straight_face(boss, monkeypatch):  # noqa: F811
    # Ohne vorhandene Fotos legt das erste Bild geradeaus fest, wessen Gesicht der Link einlernt.
    pid = boss.post("/api/people", json={"name": "Mara", "sign_on_phone": True}).json()["id"]
    tok = link(boss, pid)
    phone = client()
    phone.post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": sig()})
    poses = iter(["left", "center", "left", "left"])
    monkeypatch.setattr(people_api, "pose", lambda _f: next(poses))
    r = frame(phone, tok, 90).json()
    assert r["accepted"] is False and r["poses"] == []  # erst geradeaus
    assert frame(phone, tok, 90).json()["accepted"] is True
    assert frame(phone, tok, 120).json()["accepted"] is False  # anderes Gesicht
    assert frame(phone, tok, 90).json()["accepted"] is True  # dasselbe Gesicht von links


# ---------------------------------------------------------------- 3. Namen erkannter Personen nur für Administratoren


def test_names_of_known_people_only_for_admins(boss):  # noqa: F811
    pid = person(boss, name="Paul Geheim")
    cid = add_cam()
    with session() as db:
        e = Event(camera_id=cid, label="person", sources=["server"], start=now(), person_id=pid, person_score=0.8)
        db.add(e)
        db.flush()
        eid = e.id
    gid = group(boss, "G", [cid])
    u = add_user(boss, "wache", [{"group_id": gid, "permissions": ["live", "playback"]}])
    assert boss.get("/api/events").json()[0]["person"] == {"id": pid, "name": "Paul Geheim"}
    for r in (u.get("/api/events").json()[0], u.get(f"/api/events/{eid}").json()):
        assert r["person"] == {"known": True}
        assert "Paul" not in str(r)
    assert u.get(f"/api/events?person={pid}").status_code == 403
    assert u.get("/api/events?person=unknown").status_code == 200
    assert [r["id"] for r in boss.get(f"/api/events?person={pid}").json()] == [eid]


def test_alarm_titles_name_the_person_only_for_admins(boss, monkeypatch):  # noqa: F811
    pid = person(boss, name="Paul Geheim")
    cid = add_cam()
    gid = group(boss, "G", [cid])
    add_user(boss, "wache", [{"group_id": gid, "permissions": ["live"]}])
    with session() as db:
        ids = {u.username: u.id for u in db.scalars(select(User))}
        for u in db.scalars(select(User)):
            u.email = f"{u.username}@example.test"
        db.add(AlarmRule(name="r", labels=["person"], cooldown=0, user_ids=list(ids.values()), actions={"push": True, "email": True}))
        db.add(Event(camera_id=cid, label="person", sources=["server"], start=now(), person_id=pid, person_score=0.8))
    sent, mails = [], []

    async def fake_push(user_ids, title, *a, **kw):
        sent.append((sorted(user_ids), title))
        return len(user_ids)

    async def fake_mail(to, subject, *a, **kw):
        mails.append((sorted(to), subject))

    monkeypatch.setattr(notify, "push", fake_push)
    monkeypatch.setattr(notify, "send_mail", fake_mail)
    with session() as db:
        r, ev, cam = db.scalar(select(AlarmRule)), db.scalar(select(Event)), db.get(Camera, cid)
        assert ev.person is not None
    asyncio.run(notify.AlarmEngine()._run(r, ev, cam))
    by_user = {tuple(u): t for u, t in sent}
    assert "Paul Geheim" in by_user[(ids["chef"],)]
    assert "Paul" not in by_user[(ids["wache"],)] and "Known person" in by_user[(ids["wache"],)]
    assert any("Paul" in s for to, s in mails if to == ["chef@example.test"])
    assert all("Paul" not in s for to, s in mails if to == ["wache@example.test"])


# ---------------------------------------------------------------- 4. Gleichzeitige Bilder, Bilder nach dem Widerruf


def test_concurrent_frames_never_exceed_max_samples(boss, monkeypatch):  # noqa: F811
    pid = person(boss)
    tok = link(boss, pid)
    client().post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": sig()})
    monkeypatch.setattr(people_api, "pose", lambda _f: "center")
    monkeypatch.setattr(people_api, "MAX_SAMPLES", 3)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, headers=H) as c:
            return await asyncio.gather(*[c.post(f"/api/enroll/{tok}/frame", files={"file": ("f.jpg", jpeg(50), "image/jpeg")}) for _ in range(20)])

    rs = asyncio.run(go())
    accepted = sum(1 for r in rs if r.status_code == 200 and r.json().get("accepted"))
    with session() as db:
        n = db.scalar(select(func.count(FaceSample.id)).where(FaceSample.person_id == pid))
        phone = db.scalar(select(func.count(FaceSample.id)).where(FaceSample.person_id == pid, FaceSample.source == "phone"))
    # Die Richtung "geradeaus" gibt es nur einmal, egal wie viele Bilder gleichzeitig kommen.
    assert accepted == 1 and phone == 1 and n <= 3


def test_frame_in_flight_is_not_stored_after_the_link_is_revoked(boss, monkeypatch, engine):  # noqa: F811
    pid = person(boss)
    tok = link(boss, pid)
    phone = client()
    phone.post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": sig()})
    monkeypatch.setattr(people_api, "pose", lambda _f: "center")
    real = engine.enroll_face

    def slow(img, min_width=80):
        out = real(img, min_width)
        with session() as db:  # der Administrator widerruft, während das Bild noch gerechnet wird
            p = db.get(Person, pid)
            p.enroll_hash, p.enroll_expires = "", 0
        return out

    monkeypatch.setattr(engine, "enroll_face", slow)
    assert frame(phone, tok, 50).status_code == 404
    with session() as db:
        assert not db.scalar(select(func.count(FaceSample.id)).where(FaceSample.person_id == pid, FaceSample.source == "phone"))


# ---------------------------------------------------------------- 5. Antworten der Kamera-API sind begrenzt


def test_camera_http_responses_are_size_capped(monkeypatch):
    from aiohttp import web

    from ophanim.services import reolink

    monkeypatch.setattr(reolink, "MAX_HTTP_BODY", 100_000)

    async def run():
        async def big(_req):
            return web.Response(body=b"\xff\xd8" + b"x" * 300_000, content_type="image/jpeg")

        async def chunked(_req):
            resp = web.StreamResponse()
            await resp.prepare(_req)
            for _ in range(30):
                await resp.write(b"y" * 10_000)
            return resp

        async def small(_req):
            return web.Response(body=b"ok")

        webapp = web.Application()
        webapp.router.add_get("/big", big)
        webapp.router.add_get("/chunked", chunked)
        webapp.router.add_get("/small", small)
        runner = web.AppRunner(webapp)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        host = reolink.make_host("127.0.0.1", "admin", "pw")
        s = host._get_aiohttp_session()
        try:
            assert s._response_class is reolink._CappedResponse
            for path in ("/big", "/chunked"):
                r = await s.get(f"http://127.0.0.1:{port}{path}")
                with pytest.raises(reolink.ReolinkError):
                    await r.read()
            assert await (await s.get(f"http://127.0.0.1:{port}/small")).read() == b"ok"
        finally:
            await s.close()
            await host._aiohttp_session.close()
            await runner.cleanup()

    asyncio.run(run())


# ---------------------------------------------------------------- 6./7. Protokoll beim Handy-Link


def test_phone_link_actions_are_logged_as_the_link_with_ip(boss):  # noqa: F811
    pid = person(boss)
    tok = link(boss, pid)
    client().post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": sig()})
    row = audit_rows("face_consent")[-1]
    assert row.user == "enroll-link" and row.target.startswith("person #") and row.ip


def test_revoking_a_link_needs_fresh_admin_and_is_logged(boss):  # noqa: F811
    pid = person(boss)
    link(boss, pid)
    with session() as db:
        db.query(AuthSession).update({"auth_at": time.time() - 3600})
    assert boss.delete(f"/api/people/{pid}/enroll-link").status_code == 403
    with session() as db:
        db.query(AuthSession).update({"auth_at": time.time()})
    assert boss.delete(f"/api/people/{pid}/enroll-link").status_code == 200
    assert [r.target for r in audit_rows("enroll_link_revoked")] == [f"person #{pid}"]


# ---------------------------------------------------------------- 8. Ratenbegrenzung beim Einlernen


def test_enrol_rate_limits_per_network_for_bad_links_and_per_link_for_good_ones(boss):  # noqa: F811
    pid = person(boss)
    tok = link(boss, pid)
    phone = client()
    for i in range(people_api.enroll_bad_limiter.limit):
        assert phone.get(f"/api/enroll/falsch{i}").status_code == 404
    assert phone.get("/api/enroll/falsch-noch-einer").status_code == 429
    # Wer den gültigen Link hat, ist davon nicht betroffen, auch im selben Netz.
    assert phone.get(f"/api/enroll/{tok}").status_code == 200
    for _ in range(people_api.enroll_burst_limiter.limit - 1):
        assert phone.get(f"/api/enroll/{tok}").status_code == 200
    assert phone.get(f"/api/enroll/{tok}").status_code == 429  # mehr als drei pro Sekunde auf Dauer


# ---------------------------------------------------------------- 9. Größere Uploads nur dort, wo sie hingehören


def test_body_limit_allows_photos_frames_and_signatures(boss):  # noqa: F811
    pid = person(boss)
    tok = link(boss, pid)
    blob = b"\0" * (3 * 1024 * 1024)
    # Administrator: Foto bis 12 MB. Die Datei ist kein Bild, also 400 statt 413.
    assert boss.post(f"/api/people/{pid}/samples", files={"file": ("p.png", blob, "image/png")}).status_code == 400
    phone = client()
    assert phone.post(f"/api/people/{pid}/samples", files={"file": ("p.png", blob, "image/png")}).status_code == 413
    phone.post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": sig()})
    assert phone.post(f"/api/enroll/{tok}/frame", files={"file": ("f.jpg", blob, "image/jpeg")}).status_code == 400
    assert phone.post(f"/api/enroll/{tok}/frame", files={"file": ("f.jpg", blob * 2, "image/jpeg")}).status_code == 413
    assert phone.post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": "a" * 450_000}).status_code == 422
    assert phone.post(f"/api/enroll/{tok}/consent", json={"consent": True, "signature": "a" * 600_000}).status_code == 413


# ---------------------------------------------------------------- 10. Vor- und Nachlauf


def test_configure_only_user_cannot_shrink_what_retention_keeps(boss):  # noqa: F811
    cid = add_cam()
    with session() as db:
        cam = db.get(Camera, cid)
        cam.record_mode, cam.pre_seconds, cam.post_seconds = "events", 120, 120
    gid = group(boss, "T", [cid])
    tech = add_user(boss, "technik", [{"group_id": gid, "permissions": ["live", "configure"]}])
    cam = tech.get(f"/api/cameras/{cid}").json()
    skip = {"id", "status", "info", "permissions", "has_audio", "has_password", "has_main_url", "has_sub_url", "group_ids"}
    body = {k: v for k, v in cam.items() if k not in skip}
    for change in ({"pre_seconds": 0}, {"post_seconds": 0}, {"detect_camera": False}, {"detect_server": False}, {"detect_labels": []},
                   {"detect_motion_events": True}, {"zones": [{"name": "z", "points": [[0, 0], [1, 0], [1, 1]]}]}):
        r = tech.put(f"/api/cameras/{cid}", json={**body, **change})
        assert r.status_code == 403, change
    # Seit Runde 2 auch das Feintuning nicht mehr: ganz hoch eingestellt entsteht kein Ereignis (test_security_round2_media.py).
    assert tech.put(f"/api/cameras/{cid}", json={**body, "detect_threshold": 0.7}).status_code == 403
    assert tech.put(f"/api/cameras/{cid}", json={**body, "location": "Hof"}).status_code == 200


def test_event_keeps_its_own_pre_and_post_roll(boss):  # noqa: F811
    cid = add_cam()
    with session() as db:
        cam = db.get(Camera, cid)
        cam.record_mode, cam.pre_seconds, cam.post_seconds = "events", 120, 120
    eid = manager.events._insert(cid, "person", "server", 0.9, None, "")
    t = time.time()
    ev_start = t - 3600
    with session() as db:
        e = db.get(Event, eid)
        assert (e.pre_seconds, e.post_seconds) == (120, 120)
        e.start, e.end = ev_start, ev_start + 10
        for i in range(-4, 5):
            s = ev_start + i * 30
            (settings.recordings_dir / f"seg{i}.mp4").write_bytes(b"x")
            db.add(Segment(camera_id=cid, stream="main", start=s, end=s + 30, path=f"seg{i}.mp4", size=1, init_size=1, codec="h264"))
    retention.apply_camera(cid)
    with session() as db:
        before = db.query(Segment).count()
        cam = db.get(Camera, cid)
        cam.pre_seconds = cam.post_seconds = 0  # später geändert, auch von einem Administrator
    retention.apply_camera(cid)
    with session() as db:
        assert db.query(Segment).count() == before == 9


# ---------------------------------------------------------------- 11. Rückschau-Grenze bei langen Segmenten


def test_history_limit_holds_for_segments_starting_before_it(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "G", [cid])
    u = add_user(boss, "kurz", [{"group_id": gid, "permissions": ["live", "playback"], "history_hours": 1}])
    t = time.time()
    (settings.recordings_dir / "sd.mp4").write_bytes(b"I" * 10 + b"OLD-FOOTAGE" * 10)
    with session() as db:
        s = Segment(camera_id=cid, stream="main", start=t - 7140, end=t - 3540, path="sd.mp4", size=120, init_size=10, codec="h264", origin="sd")
        db.add(s)
        db.flush()
        sid = s.id
    assert u.get(f"/api/playback/seg/{sid}/data.m4s").status_code == 403
    assert u.get(f"/api/playback/seg/{sid}/init.mp4").status_code == 403
    pl = u.get(f"/api/playback/{cid}/playlist.m3u8?start={t - 3600}&end={t}&q=main")
    assert pl.status_code == 404 and f"/seg/{sid}/" not in pl.text
    assert boss.get(f"/api/playback/seg/{sid}/data.m4s").status_code == 200


class SdLink:
    online = True

    def __init__(self, data: bytes = b"", chunks: int = 0):
        self.data, self.chunks = data, chunks

    async def sd_stream(self, start, end, stream):
        if self.chunks:
            for _ in range(self.chunks):  # eine Kamera, die einfach weitersendet
                yield b"\0" * (1 << 20)
            return
        for i in range(0, len(self.data), 1 << 16):
            yield self.data[i:i + (1 << 16)]


def test_sd_import_is_split_into_short_segments(boss, tmp_path):  # noqa: F811
    src = tmp_path / "sd.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=5", "-t", "70",
                    "-c:v", "libx264", "-g", "10", "-pix_fmt", "yuv420p", str(src)], check=True)
    cid = add_cam()
    gid = group(boss, "G", [cid])
    u = add_user(boss, "kurz", [{"group_id": gid, "permissions": ["live", "playback"], "history_hours": 1}])
    manager.links[cid] = SdLink(src.read_bytes())
    try:
        t = time.time()
        start = t - 3640
        r = boss.post(f"/api/cameras/{cid}/sd/import", json={"start": start, "end": start + 70})
        assert r.status_code == 200, r.text
    finally:
        manager.links.pop(cid, None)
    with session() as db:
        segs = db.scalars(select(Segment).where(Segment.camera_id == cid, Segment.stream == "main").order_by(Segment.start)).all()
        spans = [(s.id, s.start, s.end, s.origin) for s in segs]
    assert len(spans) >= 3 and all(o == "sd" for *_x, o in spans)
    assert all(e - s <= 40 for _i, s, e, _o in spans)
    assert abs(spans[0][1] - start) < 0.01 and abs(spans[-1][2] - (start + 70)) < 0.01
    # Wer nur eine Stunde zurückschauen darf, bekommt nur die Stücke danach.
    pl = u.get(f"/api/playback/{cid}/playlist.m3u8?start={t - 3700}&end={t}&q=main").text
    later = [i for i, s, _e, _o in spans if s >= t - 3590]
    earlier = [i for i, s, _e, _o in spans if s < t - 3600]
    assert later and earlier
    assert all(f"/seg/{i}/data" in pl for i in later) and not any(f"/seg/{i}/data" in pl for i in earlier)
    assert u.get(f"/api/playback/seg/{earlier[0]}/data.m4s").status_code == 403


# ---------------------------------------------------------------- 12. SD-Import: Rechte und Grenzen


def test_sd_import_needs_playback_and_respects_history(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "S", [cid])
    tech = add_user(boss, "tech2", [{"group_id": gid, "permissions": ["configure"]}])
    limited = add_user(boss, "tech3", [{"group_id": gid, "permissions": ["configure", "playback"], "history_hours": 24}])
    manager.links[cid] = SdLink(chunks=1)
    try:
        year_ago = time.time() - 365 * 86400
        assert tech.post(f"/api/cameras/{cid}/sd/import", json={"start": year_ago, "end": year_ago + 60}).status_code == 403
        assert limited.post(f"/api/cameras/{cid}/sd/import", json={"start": year_ago, "end": year_ago + 60}).status_code == 403
        with session() as db:
            db.get(Camera, cid).record_audio = True
        recent = time.time() - 3600
        r = limited.post(f"/api/cameras/{cid}/sd/import", json={"start": recent, "end": recent + 60})
        assert r.status_code == 403 and "audio" in r.text.lower()
    finally:
        manager.links.pop(cid, None)


def test_sd_import_stops_a_camera_that_sends_too_much(boss, monkeypatch):  # noqa: F811
    cid = add_cam()
    monkeypatch.setattr(cameras_api, "SD_IMPORT_MAX_BYTES", 8 << 20)
    probed = []

    async def fake_probe(p, timeout=20):
        probed.append(p)
        return None

    monkeypatch.setattr(cameras_api, "probe", fake_probe)
    manager.links[cid] = SdLink(chunks=50)
    try:
        t = time.time() - 600
        r = boss.post(f"/api/cameras/{cid}/sd/import", json={"start": t, "end": t + 60})
        assert r.status_code == 400 and not probed
    finally:
        manager.links.pop(cid, None)
    assert not list(settings.cache_dir.glob(f"sd-{cid}-*"))


# ---------------------------------------------------------------- 13. Sichern und Freigeben


def test_review_user_cannot_release_events_kept_by_others(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "R", [cid])
    rev = add_user(boss, "rev", [{"group_id": gid, "permissions": ["live", "playback", "review"]}])
    boss_of_exports = add_user(boss, "chefin", [{"group_id": gid, "permissions": ["live", "playback", "review", "approve"]}])
    with session() as db:
        e = Event(camera_id=cid, label="person", sources=["server"], start=time.time() - 60, end=time.time() - 50, locked=True, locked_by="system")
        db.add(e)
        db.flush()
        eid = e.id
    assert rev.patch(f"/api/events/{eid}", json={"locked": False}).status_code == 403
    with session() as db:
        assert db.get(Event, eid).locked is True
    # Freigeben dürfen reicht nicht mehr (Runde 2): Regel-Sicherungen löst nur ein Administrator.
    assert boss_of_exports.patch(f"/api/events/{eid}", json={"locked": False}).status_code == 403
    assert boss.patch(f"/api/events/{eid}", json={"locked": False}).json()["locked"] is False
    # Die eigene Sicherung darf man wieder lösen.
    assert rev.patch(f"/api/events/{eid}", json={"locked": True}).json()["locked"] is True
    assert rev.patch(f"/api/events/{eid}", json={"locked": False}).json()["locked"] is False


def test_locks_per_user_and_camera_are_capped(boss, monkeypatch):  # noqa: F811
    monkeypatch.setattr(media_api, "MAX_LOCKS", 2)
    cid = add_cam()
    gid = group(boss, "R", [cid])
    rev = add_user(boss, "rev", [{"group_id": gid, "permissions": ["live", "playback", "review"]}])
    with session() as db:
        evs = [Event(camera_id=cid, label="person", sources=["server"], start=time.time() - 60 + i, end=time.time() - 50 + i) for i in range(3)]
        db.add_all(evs)
        db.flush()
        ids = [e.id for e in evs]
    assert [rev.patch(f"/api/events/{i}", json={"locked": True}).status_code for i in ids] == [200, 200, 429]
    assert boss.patch(f"/api/events/{ids[2]}", json={"locked": True}).status_code == 200


# ---------------------------------------------------------------- 14. Zwischenspeicher nach Neuvergabe einer Nummer


def test_cached_preview_of_a_deleted_camera_is_never_served(boss):  # noqa: F811
    a, b = add_cam("A"), add_cam("B")
    gid = group(boss, "OnlyB", [b])
    u = add_user(boss, "bonly", [{"group_id": gid, "permissions": ["live", "playback"]}])
    t = time.time()
    with session() as db:
        db.add(Segment(camera_id=b, stream="main", start=t - 300, end=t - 270, path="b1.mp4", size=1, init_size=1, codec="h264"))
        db.add(Segment(camera_id=a, stream="main", start=t - 100, end=t - 70, path="a1.mp4", size=1, init_size=1, codec="h264"))
    with session() as db:
        seg_a = db.scalar(select(Segment).where(Segment.camera_id == a))
        aid = seg_a.id
        # Vorschaubild von Kamera A, wie es jemand mit Recht auf A erzeugt hat; in beiden Namensformen.
        for name in (f"thumb-{aid}-7-240.jpg", f"thumb-{media_api._cache_key(seg_a)}-7-240.jpg"):
            (settings.cache_dir / name).write_bytes(b"\xff\xd8CAMERA-A-IMAGE")
        db.delete(db.get(Camera, a))
    with session() as db:
        s = Segment(camera_id=b, stream="main", start=t - 50, end=t - 20, path="b2.mp4", size=1, init_size=1, codec="h264")
        db.add(s)
        db.flush()
        bid = s.id
    assert bid != aid  # AUTOINCREMENT: keine Neuvergabe
    r = u.get(f"/api/playback/{b}/frame.jpg?t={t - 35}&w=200")
    assert b"CAMERA-A-IMAGE" not in r.content


def test_cache_key_differs_for_reused_ids():
    one = Segment(id=7, camera_id=1, path="1/main/a.mp4")
    two = Segment(id=7, camera_id=2, path="2/main/b.mp4")
    assert media_api._cache_key(one) != media_api._cache_key(two)


# ---------------------------------------------------------------- 15. Fehlertexte der Kamera


def test_camera_state_hides_connection_errors_from_live_only_users(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "L", [cid])
    live = add_user(boss, "live", [{"group_id": gid, "permissions": ["live"]}])
    tech = add_user(boss, "tech", [{"group_id": gid, "permissions": ["live", "configure"]}])

    class L:
        error = "Host 192.168.10.20:443: Cannot connect to host 192.168.10.20:443 ssl:default"
        online = False

        def live_state(self):
            return {"online": False, "error": self.error}

    manager.links[cid] = L()
    try:
        assert "192.168" not in live.get(f"/api/cameras/{cid}/state").text
        assert "192.168" in tech.get(f"/api/cameras/{cid}/state").text
    finally:
        manager.links.pop(cid, None)


def test_png_header_alone_decides_nothing():
    # Ein PNG, das 20 MP behauptet: für Handybilder zu groß, ohne dass etwas ausgepackt wird.
    head = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 5000, 4000) + b"\x08\x02\x00\x00\x00"
    assert media_svc.decode_image(head + b"\0" * 100, ("png",), media_svc.PHONE_PIXELS) is None
