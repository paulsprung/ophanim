"""Ereignisse löschen (nur Administratoren, mit Grund) und Bild drehen über die Kamera."""

import time

from sqlalchemy import select
from test_app import add_cam, add_user, boss, clean, client, group  # noqa: F401

from ophanim.config import settings
from ophanim.db import session
from ophanim.models import AuditEntry, Camera, Event, Segment
from ophanim.services import reolink


def _seg(cid, rel, start):
    f = settings.recordings_dir / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x" * 100)
    with session() as db:
        db.add(Segment(camera_id=cid, stream="main", start=start, end=start + 30, path=rel, size=100, init_size=10, codec="h264", has_audio=False))
    return f


def _event(cid, start, end, **kw) -> int:
    with session() as db:
        e = Event(camera_id=cid, label="person", sources=["server"], start=start, end=end, score=0.9, pre_seconds=0, post_seconds=0, **kw)
        db.add(e)
        db.flush()
        return e.id


def _setup():
    cid = add_cam()
    with session() as db:
        cam = db.get(Camera, cid)
        cam.pre_seconds = cam.post_seconds = 0
    t = time.time() - 3600
    files = [_seg(cid, f"d/{i}.mp4", t + i * 30) for i in range(6)]  # 3 Minuten Aufnahme
    return cid, t, files


def test_admin_deletes_event_and_only_its_recording(boss):  # noqa: F811
    cid, t, files = _setup()
    eid = _event(cid, t + 35, t + 70)         # berührt Stück 1 und 2
    other = _event(cid, t + 65, t + 80)       # braucht Stück 2 noch
    r = boss.request("DELETE", f"/api/events/{eid}", json={"reason": "DSGVO-Antrag 12"})
    assert r.status_code == 200, r.text
    assert r.json()["pieces"] == 1
    assert not files[1].exists() and files[2].exists() and files[0].exists()
    with session() as db:
        assert db.get(Event, eid) is None and db.get(Event, other) is not None
        assert db.scalar(select(Segment).where(Segment.path == "d/1.mp4")) is None
        a = db.scalars(select(AuditEntry).where(AuditEntry.action == "event_deleted")).one()
        assert "DSGVO-Antrag 12" in a.detail


def test_non_admins_cannot_delete_events(boss):  # noqa: F811
    cid, t, files = _setup()
    eid = _event(cid, t + 35, t + 70)
    gid = group(boss, "G", [cid])
    u = add_user(boss, "otto", [{"group_id": gid, "permissions": ["live", "playback", "review", "configure", "approve", "export"]}])
    assert u.request("DELETE", f"/api/events/{eid}", json={"reason": "weg damit"}).status_code == 403
    assert client().request("DELETE", f"/api/events/{eid}", json={"reason": "weg damit"}).status_code == 401
    assert all(f.exists() for f in files)


def test_kept_or_running_events_and_missing_reason_are_refused(boss):  # noqa: F811
    cid, t, files = _setup()
    kept = _event(cid, t + 35, t + 70, locked=True)
    running = _event(cid, t + 100, None)
    assert boss.request("DELETE", f"/api/events/{kept}", json={"reason": "weg damit"}).status_code == 409
    assert boss.request("DELETE", f"/api/events/{running}", json={"reason": "weg damit"}).status_code == 409
    free = _event(cid, t + 130, t + 140)
    assert boss.request("DELETE", f"/api/events/{free}", json={"reason": ""}).status_code == 422
    assert all(f.exists() for f in files)


# ---------------------------------------------------------------- Ausrichtung


class FakeHost:
    def __init__(self, isp):
        self._isp_settings = {0: dict(isp)}
        self.sent = []

    async def get_state(self, cmd, ch):
        pass

    async def send_setting(self, body):
        self.sent.append(body)
        self._isp_settings[0] = body[0]["param"]["Isp"]


def test_orientation_maps_to_rotation_and_mirroring():
    import asyncio
    h = FakeHost({"rotation": 0, "mirroring": 0, "dayNight": "Auto"})
    assert reolink._orient_sup(h, 0) and reolink._orient(h, 0) == "normal"
    asyncio.run(reolink._set_orient(h, 0, "rotate"))
    isp = h.sent[-1][0]["param"]["Isp"]
    assert (isp["rotation"], isp["mirroring"], isp["dayNight"]) == (1, 1, "Auto")
    assert reolink._orient(h, 0) == "rotate"
    assert not reolink._orient_sup(FakeHost({"dayNight": "Auto"}), 0)
    assert reolink.admin_control("orientation")
