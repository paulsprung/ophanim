"""Scharf und unscharf zusammen mit dem Zeitplan: Von Hand unscharf gilt bis zum Ende des laufenden Fensters."""

import time

from test_app import boss, clean  # noqa: F401

from ophanim import appsettings
from ophanim.services import schedule



def test_manual_disarm_beats_the_running_schedule_window(boss):  # noqa: F811
    appsettings.update({"arm_schedule": [{"days": [0, 1, 2, 3, 4, 5, 6], "start": "00:00", "end": "23:59"}], "armed": False})
    t = time.time()
    if not schedule.active(appsettings.get("arm_schedule"), t):
        appsettings.update({"arm_schedule": [{"days": [0, 1, 2, 3, 4, 5, 6], "start": "23:59", "end": "00:00"}]})
    assert schedule.system_armed(time.time())
    me = boss.get("/api/auth/me").json()
    assert me["armed"] is True and me["armed_by_schedule"] is True

    assert boss.post("/api/arm", json={"armed": False}).status_code == 200
    until = appsettings.get("disarmed_until")
    assert until > time.time()
    assert not schedule.system_armed(time.time())
    assert schedule.system_armed(until + 1) is schedule.active(appsettings.get("arm_schedule"), until + 1)
    assert boss.get("/api/auth/me").json()["armed"] is False

    assert boss.post("/api/arm", json={"armed": True}).status_code == 200
    assert appsettings.get("disarmed_until") == 0
    me = boss.get("/api/auth/me").json()
    assert me["armed"] is True and me["armed_by_schedule"] is False


def test_disarm_without_schedule_sets_no_override(boss):  # noqa: F811
    appsettings.update({"arm_schedule": [], "armed": True})
    assert boss.post("/api/arm", json={"armed": False}).status_code == 200
    assert appsettings.get("disarmed_until") == 0 and not schedule.system_armed(time.time())


def test_window_end_finds_the_end_of_the_period():
    appsettings.update({"timezone": "UTC"})
    plan = [{"days": [0, 1, 2, 3, 4, 5, 6], "start": "00:00", "end": "12:00"}]
    t = 1767225600 + 3600  # 1. Januar 2026, 01:00 UTC
    assert schedule.window_end(plan, t) == 1767225600 + 12 * 3600
