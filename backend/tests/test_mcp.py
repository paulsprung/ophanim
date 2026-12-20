"""MCP-Zugang, Lagepläne, Bereichssuche, Lesezeichen und Regelvorschau."""

import json
import time

import cv2
import numpy as np
import pytest
from sqlalchemy import select
from test_app import Camera, Event, User, add_cam, add_user, boss, clean, client, enable_totp, group  # noqa: F401

from ophanim import appsettings
from ophanim.db import session
from ophanim.main import app
from ophanim.mcp_server import _fail_limiter, _limiter
from ophanim.models import AuditEntry, McpToken


@pytest.fixture(autouse=True)
def limits():
    _fail_limiter._hits.clear()
    _limiter._hits.clear()


@pytest.fixture
def mcp(boss):  # noqa: F811
    """Echter Server samt Lebenszyklus, weil der MCP-Dienst eine Task-Gruppe braucht."""
    from fastapi.testclient import TestClient

    import ophanim.mcp_server as m

    # Der Session-Manager ist je Instanz nur einmal startbar.
    m.server._session_manager = None
    appsettings.update({"mcp_enabled": True})
    with TestClient(app, base_url="https://nvr.example.test") as c:
        yield c


def key(boss, scopes, **kw) -> str:  # noqa: F811
    r = boss.post("/api/mcp/tokens", json={"name": "Lokale KI", "scopes": scopes, **kw})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def rpc(c, token, method, params=None):
    return c.post("/mcp", headers={
        "authorization": f"Bearer {token}", "accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18",
    }, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def call(c, token, name, **args):
    r = rpc(c, token, "tools/call", {"name": name, "arguments": args})
    assert r.status_code == 200, r.text
    return r.json()


def test_initialize_and_tools_by_scope(mcp, boss):  # noqa: F811
    t = key(boss, ["read"])
    r = rpc(mcp, t, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert r.json()["result"]["serverInfo"]["name"] == "ophanim"
    tools = {x["name"]: x for x in rpc(mcp, t, "tools/list").json()["result"]["tools"]}
    assert "ophanim_get_overview" in tools and "ophanim_list_users" not in tools and "ophanim_reboot_camera" not in tools and "ophanim_camera_snapshot" not in tools
    assert tools["ophanim_get_overview"]["annotations"]["readOnlyHint"] is True
    everything = {x["name"]: x for x in rpc(mcp, key(boss, ["read", "people", "images"]), "tools/list").json()["result"]["tools"]}
    assert "ophanim_get_camera_settings" in everything and "ophanim_camera_snapshot" in everything
    # Die KI liest nur: kein Werkzeug verändert etwas.
    assert all(x["annotations"]["readOnlyHint"] is True and x["annotations"]["destructiveHint"] is False for x in everything.values())
    write = ("review", "set_", "_armed", "reboot", "preset", "delete", "export", "create_user")
    assert not [n for n in everything if any(w in n for w in write)], list(everything)


def test_calls_are_limited_and_logged(mcp, boss):  # noqa: F811
    add_cam("Tor")
    t = key(boss, ["read"])
    res = call(mcp, t, "ophanim_list_cameras")["result"]
    assert json.loads(res["content"][0]["text"])[0]["name"] == "Tor"
    for name, args in (("ophanim_list_users", {}), ("ophanim_camera_snapshot", {"camera_id": 1})):
        assert call(mcp, t, name, **args)["result"]["isError"], name
    assert appsettings.get("armed") is False
    with session() as db:
        rows = [e for e in db.scalars(select(AuditEntry)) if e.action == "mcp_call"]
        assert [e.target for e in rows] == ["ophanim_list_cameras"] and rows[0].user == "KI:Lokale KI"


def test_all_read_tools_run(mcp, boss):  # noqa: F811
    cid = add_cam("Tor")
    with session() as db:
        db.add(Event(camera_id=cid, label="person", sources=["server"], start=time.time() - 60, end=time.time() - 50, score=0.9))
    t = key(boss, ["read", "people"])
    for name, args in (("ophanim_get_overview", {}), ("ophanim_diagnose_camera", {"camera_id": cid}), ("ophanim_search_events", {"label": "person"}), ("ophanim_event_statistics", {}),
                       ("ophanim_recording_coverage", {"camera_id": cid}), ("ophanim_storage_report", {}), ("ophanim_security_check", {}), ("ophanim_list_alarm_rules", {}),
                       ("ophanim_list_users", {}), ("ophanim_search_audit_log", {}), ("ophanim_verify_audit_log", {})):
        res = call(mcp, t, name, **args)["result"]
        assert not res.get("isError"), (name, res)
        text = res["content"][0]["text"]
        json.loads(text)
        assert "argon2" not in text and "rtsp://" not in text and "totp_secret" not in text
    assert call(mcp, t, "ophanim_diagnose_camera", camera_id=999)["result"]["isError"]


def test_lists_come_in_pages(mcp, boss):  # noqa: F811
    cid = add_cam("Tor")
    with session() as db:
        for i in range(5):
            db.add(Event(camera_id=cid, label="person", sources=[], start=time.time() - 60 * i, end=time.time() - 60 * i + 5))
    t = key(boss, ["read", "people"])
    seen, before = [], 0
    while True:
        page = json.loads(call(mcp, t, "ophanim_search_events", limit=2, before_id=before)["result"]["content"][0]["text"])
        seen += [e["id"] for e in page["events"]]
        assert all(e["label_name"] == "Person" for e in page["events"])
        if not page["has_more"]:
            assert page["next_before_id"] is None
            break
        before = page["next_before_id"]
    assert len(seen) == 5 and seen == sorted(seen, reverse=True)
    first = json.loads(call(mcp, t, "ophanim_search_audit_log", limit=1)["result"]["content"][0]["text"])
    assert len(first["entries"]) == 1 and first["has_more"] and first["next_before_id"] == first["entries"][0]["id"]


def test_ai_cannot_review_events(mcp, boss):  # noqa: F811
    cid = add_cam()
    with session() as db:
        e = Event(camera_id=cid, label="person", sources=[], start=time.time(), end=time.time())
        db.add(e)
        db.flush()
        eid = e.id
    r = call(mcp, key(boss, ["read", "people", "images"]), "ophanim_review_event", event_id=eid, note="Katze")
    assert r.get("error") or r["result"].get("isError")
    ev = boss.get(f"/api/events/{eid}").json()
    assert not ev["reviewed_by"] and not ev["note"]


def test_denied(mcp, boss):  # noqa: F811
    t = key(boss, ["read"])
    assert mcp.post("/mcp", json={}).status_code == 401
    assert rpc(mcp, "oph_falsch", "tools/list").status_code == 401
    assert rpc(mcp, key(boss, ["read"], allowed_nets=["10.9.0.0/16"]), "tools/list").status_code == 401
    # Eine angemeldete Browser-Sitzung reicht nicht.
    mcp.cookies.update(boss.cookies)
    assert mcp.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401
    mcp.cookies.clear()
    with session() as db:
        for tok in db.scalars(select(McpToken)):
            tok.expires_at = time.time() - 1
    assert rpc(mcp, t, "tools/list").status_code == 401


def test_off_by_default_and_owner_must_stay_admin(mcp, boss):  # noqa: F811
    t = key(boss, ["read"])
    assert rpc(mcp, t, "tools/list").status_code == 200
    with session() as db:
        db.scalar(select(User).where(User.username == "chef")).role = "user"
    assert rpc(mcp, t, "tools/list").status_code == 401
    with session() as db:
        db.scalar(select(User).where(User.username == "chef")).role = "admin"
    appsettings.update({"mcp_enabled": False})
    # Ausgeschaltet gibt es den Zugang nicht, auch nicht im Protokoll.
    assert rpc(mcp, t, "tools/list").status_code == 404
    assert appsettings.DEFAULTS["mcp_enabled"] is False


def test_dns_rebinding(mcp, boss):  # noqa: F811
    t = key(boss, ["read"])
    h = {"authorization": f"Bearer {t}", "accept": "application/json, text/event-stream"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    assert mcp.post("/mcp", headers={**h, "host": "evil.test"}, json=body).status_code in (403, 421)
    assert mcp.post("/mcp", headers={**h, "origin": "https://evil.test"}, json=body).status_code == 403


def test_only_admins_manage_keys(boss):  # noqa: F811
    u = add_user(boss, "wache")
    assert u.get("/api/mcp/tokens").status_code == 403
    assert u.post("/api/mcp/tokens", json={"name": "x", "scopes": ["read"]}).status_code == 403
    assert boss.post("/api/mcp/tokens", json={"name": "x", "scopes": ["alles"]}).status_code == 400
    # Schreibzugriff für die KI gibt es nicht mehr.
    r = boss.post("/api/mcp/tokens", json={"name": "x", "scopes": ["read", "control"]})
    assert r.status_code == 400 and "only read" in r.text
    assert boss.post("/api/mcp/tokens", json={"name": "x", "scopes": ["read"], "allowed_nets": ["quatsch"]}).status_code == 400
    raw = boss.get("/api/mcp/tokens").text
    key(boss, ["read"])
    assert "token_hash" not in raw


# ---------------------------------------------------------------- Lageplan, Suche, Lesezeichen, Vorschau


def test_site_plan(boss):  # noqa: F811
    tor, lager = add_cam("Tor"), add_cam("Lager")
    png = cv2.imencode(".png", np.zeros((60, 80, 3), np.uint8))[1].tobytes()
    assert boss.post("/api/plans?name=Hof", files={"file": ("x.png", b"<svg onload=alert(1)>", "image/png")}).status_code == 400
    pid = boss.post("/api/plans?name=Hof", files={"file": ("x.png", png, "image/png")}).json()["id"]
    marks = [{"camera_id": tor, "x": 0.2, "y": 0.3}, {"camera_id": lager, "x": 0.8, "y": 0.5}]
    assert boss.put(f"/api/plans/{pid}", json={"name": "Hof", "markers": marks}).status_code == 200
    u = add_user(boss, "wache", [{"group_id": group(boss, "G", [tor]), "permissions": ["live"]}])
    assert [m["camera_id"] for m in u.get("/api/plans").json()[0]["markers"]] == [tor]
    assert u.get(f"/api/plans/{pid}/image").headers["content-type"] == "image/jpeg"
    other = add_user(boss, "fremd")
    assert other.get("/api/plans").json() == [] and other.get(f"/api/plans/{pid}/image").status_code == 404
    assert u.delete(f"/api/plans/{pid}").status_code == 403


def test_area_search(boss):  # noqa: F811
    cid = add_cam()
    with session() as db:
        for box in ([0.0, 0.0, 0.2, 0.2], [0.7, 0.7, 0.9, 0.9], None):
            db.add(Event(camera_id=cid, label="person", sources=[], start=time.time(), end=time.time(), box=box))
    assert len(boss.get("/api/events").json()) == 3
    assert [e["box"][0] for e in boss.get("/api/events?area=0.6,0.6,1,1").json()] == [0.7]
    assert boss.get("/api/events?area=a,b").status_code == 400


def test_bookmark(boss):  # noqa: F811
    cid = add_cam()
    g = group(boss, "G", [cid])
    u = add_user(boss, "anna", [{"group_id": g, "permissions": ["live", "playback", "review"], "history_hours": 1}])
    assert u.post("/api/bookmarks", json={"camera_id": cid, "t": time.time() - 60, "note": "Lieferung"}).json()["label"] == "bookmark"
    assert u.post("/api/bookmarks", json={"camera_id": cid, "t": time.time() - 7200}).status_code == 403


def test_rule_preview_respects_cooldown(boss):  # noqa: F811
    cid = add_cam()
    t = time.time() - 3600
    with session() as db:
        for d in (0, 10, 100):
            db.add(Event(camera_id=cid, label="person", sources=[], start=t + d, end=t + d + 1))
        db.add(Event(camera_id=cid, label="vehicle", sources=[], start=t, end=t + 1))
    r = boss.post("/api/rules/preview", json={"name": "x", "labels": ["person"], "cooldown": 60}).json()
    assert r["count"] == 2 and r["per_day"][-1] == 2


def test_overview(boss):  # noqa: F811
    add_cam()
    o = boss.get("/api/overview").json()
    assert o["cameras"][0]["online"] is False and o["findings"] and o["storage"]["total"] > 0
    u = add_user(boss, "wache")
    o = u.get("/api/overview").json()
    assert o["cameras"] == [] and "findings" not in o and "storage" not in o


_ = (Camera, enable_totp, client, clean)


def test_token_list_shows_owner_display_name(mcp, boss):  # noqa: F811
    key(boss, ["read"])
    assert boss.get("/api/mcp/tokens").json()["tokens"][0]["owner"] == "chef"
    boss.put("/api/auth/profile", json={"display_name": "Paula Chef", "email": ""})
    assert boss.get("/api/mcp/tokens").json()["tokens"][0]["owner"] == "Paula Chef"
