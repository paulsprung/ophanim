"""Sicherheit, zweite Runde: Kameras, Sichern von Ereignissen, Baichuan. Regressionstests zu sec2-b (die Angriffe scheitern)."""

import asyncio
import time

import pytest
from test_app import add_cam, add_user, boss, clean, client, group  # noqa: F401

from ophanim.api import media as media_api
from ophanim.config import settings
from ophanim.db import session
from ophanim.models import Camera, Event, Segment, User
from ophanim.services import notify, reolink, retention
from ophanim.services.manager import manager


@pytest.fixture(autouse=True)
def limits():
    media_api._media_limiter._hits.clear()
    media_api._seen.clear()


# ---------------------------------------------------------------- 1. Baichuan: Puffer begrenzt

from reolink_aio.baichuan.tcp_protocol import BaichuanTcpClientProtocol
from reolink_aio.baichuan.util import HEADER_MAGIC


def bc_header(body_len: int, cmd_id: int = 31, mess_id: int = 0) -> bytes:
    """Moderner 24-Byte-Kopf: Status 200, Klasse 1464, ohne Payload-Offset. Wie sec2-b/baichuan_poc.py."""
    return (bytes.fromhex(HEADER_MAGIC) + cmd_id.to_bytes(4, "little") + body_len.to_bytes(4, "little")
            + mess_id.to_bytes(4, "little") + bytes.fromhex("c8001464") + (0).to_bytes(4, "little"))


async def fake_camera(send) -> tuple[BaichuanTcpClientProtocol, dict]:
    """Startet eine Kamera auf einem freien Port, die send(writer) ausführt, und verbindet reolink_aio damit."""
    state = {"sent": 0, "reset": False}

    async def cam(reader, writer):
        try:
            await send(writer, state)
        except (ConnectionError, OSError):
            state["reset"] = True
        finally:
            writer.close()

    srv = await asyncio.start_server(cam, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    loop = asyncio.get_running_loop()
    got: list[tuple[int, int]] = []
    _tr, proto = await loop.create_connection(
        lambda: BaichuanTcpClientProtocol(loop, "fake-cam", lambda cmd, data, hl, payload: got.append((cmd, len(data) - hl))), "127.0.0.1", port)
    state["got"], state["srv"] = got, srv
    return proto, state


def test_baichuan_huge_announced_length_closes_the_connection():
    total = 12 * 1024 * 1024

    async def send(writer, state):
        writer.write(bc_header(0xFFFFFFF0))
        chunk = b"A" * 65536
        while state["sent"] < total:
            writer.write(chunk)
            state["sent"] += len(chunk)
            await writer.drain()

    async def run():
        proto, state = await fake_camera(send)
        await asyncio.wait_for(proto.close_future, 10)
        await asyncio.sleep(0.1)
        state["srv"].close()
        return proto, state

    t = time.time()
    proto, _state = asyncio.run(run())
    assert time.time() - t < 5
    assert proto._data == b""  # nichts gepuffert
    assert proto._transport.is_closing()


def test_baichuan_growing_buffer_is_capped(monkeypatch):
    """Auch ohne verdächtige Länge im Kopf: Was über die Grenze wächst, wird verworfen."""
    monkeypatch.setattr(reolink, "MAX_BAICHUAN_MESSAGE", 1024 * 1024)

    async def send(writer, state):
        writer.write(bc_header(4 * 1024 * 1024 - 100))  # unter der echten Grenze, über der im Test
        for _i in range(64):
            writer.write(b"B" * 65536)
            await writer.drain()

    async def run():
        proto, state = await fake_camera(send)
        await asyncio.wait_for(proto.close_future, 10)
        state["srv"].close()
        return proto

    proto = asyncio.run(run())
    assert proto._data == b""


def test_baichuan_normal_large_messages_still_arrive():
    """SD-Wiedergabe: viele Nachrichten, auch eine große (6 MB, mehr als ein 4K-Schlüsselbild), stückweise geliefert."""
    sizes = [6 * 1024 * 1024, 1024 * 1024, 64, 40000]

    async def send(writer, state):
        data = b"".join(bc_header(n, cmd_id=5, mess_id=i) + bytes([i]) * n for i, n in enumerate(sizes))
        for i in range(0, len(data), 65536):
            writer.write(data[i:i + 65536])
            await writer.drain()
        await asyncio.sleep(0.2)

    async def run():
        proto, state = await fake_camera(send)
        for _i in range(100):
            if len(state["got"]) == len(sizes):
                break
            await asyncio.sleep(0.05)
        closing = proto._transport.is_closing()
        proto._transport.close()
        state["srv"].close()
        return state["got"], closing

    got, closing = asyncio.run(run())
    assert [n for _c, n in got] == sizes
    assert not closing


# ---------------------------------------------------------------- 2. Wer nur einrichten darf, verhindert keine Aufnahme


def _body(u, cid):
    cam = u.get(f"/api/cameras/{cid}").json()
    skip = {"id", "status", "info", "permissions", "has_audio", "has_password", "has_main_url", "has_sub_url", "group_ids", "created_at"}
    return {k: v for k, v in cam.items() if k not in skip}


def test_configure_user_cannot_change_detection_or_sub_recording(boss):  # noqa: F811
    cid = add_cam()
    with session() as db:
        db.get(Camera, cid).record_mode = "events"
    gid = group(boss, "T", [cid])
    tech = add_user(boss, "technik", [{"group_id": gid, "permissions": ["live", "configure"]}])
    body = _body(tech, cid)
    for patch in ({"detect_threshold": 0.95}, {"motion_sensitivity": 1}, {"record_sub": not body["record_sub"]}):
        r = tech.put(f"/api/cameras/{cid}", json={**body, **patch})
        assert r.status_code == 403, (patch, r.text)
    with session() as db:
        cam = db.get(Camera, cid)
        assert (cam.detect_threshold, cam.motion_sensitivity, cam.record_sub) == (body["detect_threshold"], body["motion_sensitivity"], body["record_sub"])
    # Name und Ort bleiben für sie änderbar.
    assert tech.put(f"/api/cameras/{cid}", json={**body, "location": "Hof"}).status_code == 200
    assert boss.put(f"/api/cameras/{cid}", json={**_body(boss, cid), "detect_threshold": 0.9}).status_code == 200


class FakeLink:
    online = True

    def __init__(self):
        self.calls = []

    async def set_control(self, k, v):
        self.calls.append((k, v))

    def controls(self):
        return []


def test_configure_user_cannot_switch_off_recording_in_the_camera(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "P", [cid])
    tech = add_user(boss, "technik2", [{"group_id": gid, "permissions": ["live", "configure"]}])
    link = FakeLink()
    manager.links[cid] = link
    try:
        for k, v in (("privacy_mode", True), ("sd_recording", False), ("encoding", "h265"), ("bitrate_main", 512), ("fps_main", 1),
                     ("bitrate_sub", 64), ("fps_sub", 1), ("md_sensitivity", 1), ("ai_sens:people", 0), ("ai_delay:people", 8)):
            r = tech.put(f"/api/cameras/{cid}/controls", json={"key": k, "value": v})
            assert r.status_code == 403, k
            assert "administrators" in r.json()["detail"]
        assert link.calls == []
        # Licht, Bild und Einblendungen bleiben für sie schaltbar.
        assert tech.put(f"/api/cameras/{cid}/controls", json={"key": "status_led", "value": False}).status_code == 200
        assert boss.put(f"/api/cameras/{cid}/controls", json={"key": "privacy_mode", "value": False}).status_code == 200
        assert link.calls == [("status_led", False), ("privacy_mode", False)]
    finally:
        manager.links.pop(cid, None)


def test_admin_only_controls_are_marked():
    assert all(reolink.admin_control(k) for k in ("privacy_mode", "sd_recording", "encoding", "fps_sub", "ai_sens:vehicle",
                                                  "privacy_mask", "brightness", "contrast", "ir", "day_night", "exposure"))
    assert not any(reolink.admin_control(k) for k in ("status_led", "osd_time", "cloud_push", "saturation"))


# ---------------------------------------------------------------- 3. und 4. Sicherungen lösen nur Administratoren und wer sie gesetzt hat


def _kept_event(cid, **kw) -> int:
    t = time.time()
    with session() as db:
        e = Event(camera_id=cid, label="person", sources=["server"], start=t - 7200, end=t - 7190, score=0.9, locked=True, **kw)
        db.add(e)
        db.flush()
        return e.id


def test_approver_cannot_release_alarm_lock_and_retention_keeps_it(boss):  # noqa: F811
    cid = add_cam()
    with session() as db:
        cam = db.get(Camera, cid)
        cam.record_mode, cam.retention_hours, cam.event_retention_hours = "continuous", 1, 1
    gid = group(boss, "A", [cid])
    u = add_user(boss, "schicht", [{"group_id": gid, "permissions": ["live", "playback", "review", "approve"]}])
    eid = _kept_event(cid)
    t = time.time()
    with session() as db:
        notify.AlarmEngine()._lock(eid)  # wie eine Alarmregel
        (settings.recordings_dir / "ev.mp4").write_bytes(b"x")
        db.add(Segment(camera_id=cid, stream="main", start=t - 7210, end=t - 7180, path="ev.mp4", size=1, init_size=1, codec="h264"))
    with session() as db:
        e = db.get(Event, eid)
        assert (e.locked_by_rule, e.locked_by_id, e.locked_by) == (True, None, "system")
    r = u.patch(f"/api/events/{eid}", json={"locked": False})
    assert r.status_code == 403
    assert "administrators" in r.json()["detail"]
    retention.apply_camera(cid)
    with session() as db:
        assert db.query(Segment).count() == 1 and db.get(Event, eid).locked is True
    assert boss.patch(f"/api/events/{eid}", json={"locked": False}).json()["locked"] is False


def test_approver_cannot_release_someone_elses_lock(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "B", [cid])
    rev = add_user(boss, "rev", [{"group_id": gid, "permissions": ["live", "playback", "review"]}])
    appr = add_user(boss, "chefin", [{"group_id": gid, "permissions": ["live", "playback", "review", "approve"]}])
    with session() as db:
        e = Event(camera_id=cid, label="person", sources=["server"], start=time.time() - 60, end=time.time() - 50)
        db.add(e)
        db.flush()
        eid = e.id
    assert rev.patch(f"/api/events/{eid}", json={"locked": True}).json()["locked"] is True
    with session() as db:
        e = db.get(Event, eid)
        me = db.query(User).filter_by(username="rev").one()
        assert (e.locked_by_id, e.locked_by_rule, e.locked_by) == (me.id, False, "rev") and e.locked_at
    assert appr.patch(f"/api/events/{eid}", json={"locked": False}).status_code == 403
    assert rev.patch(f"/api/events/{eid}", json={"locked": False}).json()["locked"] is False
    with session() as db:
        e = db.get(Event, eid)
        assert (e.locked_by_id, e.locked_by, e.locked_at) == (None, "", None)


def test_account_named_system_cannot_release_rule_locks(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "R", [cid])
    old = _kept_event(cid, locked_by="system")  # vor diesem Update von einer Regel gesichert
    new = _kept_event(cid)
    notify.AlarmEngine()._lock(new)
    # Neu anlegen lässt sich "system" nicht mehr. Ein Konto von vor dieser Sperre heißt aber vielleicht noch so.
    u = add_user(boss, "altsystem", [{"group_id": gid, "permissions": ["live", "playback", "review", "approve"]}])
    with session() as db:
        db.query(User).filter_by(username="altsystem").one().username = "system"
    for eid in (old, new):
        assert u.patch(f"/api/events/{eid}", json={"locked": False}).status_code == 403
        with session() as db:
            assert db.get(Event, eid).locked is True


def test_a_reused_user_number_does_not_inherit_locks(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "N", [cid])
    rev = add_user(boss, "rev", [{"group_id": gid, "permissions": ["live", "playback", "review"]}])
    with session() as db:
        uid = db.query(User).filter_by(username="rev").one().id
    # Von einem früheren Konto mit derselben Nummer gesichert, bevor es "rev" gab (wie nach Löschen und Neuanlegen).
    eid = _kept_event(cid, locked_by="weg", locked_by_id=uid, locked_at=time.time() - 86400)
    assert rev.patch(f"/api/events/{eid}", json={"locked": False}).status_code == 403
    # Ältere Sicherungen ohne Nummer gehören niemandem, auch nicht dem gleichnamigen Konto.
    eid2 = _kept_event(cid, locked_by="rev")
    assert rev.patch(f"/api/events/{eid2}", json={"locked": False}).status_code == 403


def test_deleting_a_user_orphans_their_locks(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "D", [cid])
    rev = add_user(boss, "rev", [{"group_id": gid, "permissions": ["live", "playback", "review"]}])
    with session() as db:
        e = Event(camera_id=cid, label="person", sources=["server"], start=time.time() - 60, end=time.time() - 50)
        db.add(e)
        db.flush()
        eid = e.id
        uid = db.query(User).filter_by(username="rev").one().id
    assert rev.patch(f"/api/events/{eid}", json={"locked": True}).status_code == 200
    assert boss.delete(f"/api/users/{uid}").status_code == 200
    with session() as db:
        e = db.get(Event, eid)
        assert e.locked is True and e.locked_by_id is None


# ---------------------------------------------------------------- 5. Sichern füllt die Platte nicht


def test_pinned_hours_per_user_and_camera_are_capped(boss, monkeypatch):  # noqa: F811
    monkeypatch.setattr(media_api, "MAX_PINNED_HOURS", 6)
    cid = add_cam()
    gid = group(boss, "H", [cid])
    rev = add_user(boss, "rev", [{"group_id": gid, "permissions": ["live", "playback", "review"]}])
    t = time.time() - 30 * 3600
    with session() as db:
        evs = [Event(camera_id=cid, label="person", sources=["server"], start=t + i * 5 * 3600, end=t + i * 5 * 3600 + 4 * 3600, pre_seconds=5, post_seconds=5)
               for i in range(3)]
        db.add_all(evs)
        db.flush()
        ids = [e.id for e in evs]
    assert rev.patch(f"/api/events/{ids[0]}", json={"locked": True}).status_code == 200
    r = rev.patch(f"/api/events/{ids[1]}", json={"locked": True})
    assert r.status_code == 429 and "6 hours" in r.json()["detail"]
    with session() as db:
        assert db.get(Event, ids[1]).locked is False
        assert 4 * 3600 < retention.pinned_seconds(db, db.get(Camera, cid), db.query(User).filter_by(username="rev").one().id) < 4.1 * 3600
    # Administratoren sind ausgenommen; eine Regel-Sicherung zählt nicht gegen die Person.
    assert boss.patch(f"/api/events/{ids[1]}", json={"locked": True}).status_code == 200
    assert rev.patch(f"/api/events/{ids[0]}", json={"locked": False}).status_code == 200
    assert rev.patch(f"/api/events/{ids[2]}", json={"locked": True}).status_code == 200


def test_pinned_hours_message_in_german(boss, monkeypatch):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "G", [cid])
    rev = add_user(boss, "rev", [{"group_id": gid, "permissions": ["live", "playback", "review"]}])
    with session() as db:
        t = time.time() - 20 * 3600
        e = Event(camera_id=cid, label="person", sources=["server"], start=t, end=t + 7 * 3600)
        db.add(e)
        db.flush()
        eid = e.id
    r = rev.patch(f"/api/events/{eid}", json={"locked": True}, headers={"x-ophanim-lang": "de"})
    assert r.status_code == 429
    assert "Stunden" in r.json()["detail"]
