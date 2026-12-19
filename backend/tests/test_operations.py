"""Dauerbetrieb: Sicherung, Wiederherstellung, Abgleich von Dateien und Datenbank, Systemmeldungen, Gesundheitsprüfung."""

import asyncio
import os
import shutil
import sqlite3
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_app import PW, add_cam, add_user, boss, clean, client, group  # noqa: F401

from ophanim import appsettings
from ophanim.config import settings
from ophanim.db import now, session
from ophanim.models import AuditEntry, Camera, Event, Segment, User
from ophanim.services import notify, ops


@pytest.fixture(autouse=True)
def fresh_dirs():
    shutil.rmtree(settings.backup_dir, ignore_errors=True)
    for d in (settings.recordings_dir, settings.snapshots_dir):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
    ops.notices.seen.clear()
    ops.notices.titles.clear()
    yield
    shutil.rmtree(settings.backup_dir, ignore_errors=True)


# ---------------------------------------------------------------- Sicherung und Wiederherstellung


def test_backup_is_a_checked_copy_and_keeps_fourteen(boss):  # noqa: F811
    for i in range(16):
        (settings.backup_dir / f"2026-01-{i + 1:02d}_031500").mkdir(parents=True)
        sqlite3.connect(settings.backup_dir / f"2026-01-{i + 1:02d}_031500" / "ophanim.db").close()
    st = ops.backup_now()
    assert st["ok"], st
    names = [p.name for p in ops.backups()]
    assert len(names) == ops.BACKUP_KEEP and names[-1] == st["name"] and "2026-01-01_031500" not in names
    con = sqlite3.connect(settings.backup_dir / st["name"] / "ophanim.db")
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert con.execute("SELECT username FROM users").fetchall() == [("chef",)]
    con.close()
    assert not (settings.backup_dir / st["name"] / "secret.key").exists()  # absichtlich nicht dabei
    assert appsettings.get("backup_status")["ok"]


def test_failed_backup_is_reported_and_leaves_no_half_copy(boss, monkeypatch):  # noqa: F811
    monkeypatch.setattr(shutil, "disk_usage", lambda p: SimpleNamespace(total=1, used=1, free=10))
    st = ops.backup_now()
    assert not st["ok"] and "space" in st["error"]
    assert not [p for p in settings.backup_dir.iterdir() if p.name.startswith(".")]
    with session() as db:
        assert db.scalar(select(AuditEntry).where(AuditEntry.action == "backup_failed"))


def test_backup_is_due_once_a_night_and_catches_up():
    appsettings.update({"backup_status": {}})
    assert ops.backup_due()  # noch nie gesichert
    appsettings.update({"backup_status": {"ts": now() - 30 * 3600, "ok": True}})
    assert ops.backup_due()  # Server war nachts aus
    appsettings.update({"backup_status": {"ts": now() - 600, "ok": True}})
    assert not ops.backup_due()
    appsettings.update({"backup_status": {"ts": now() - 5 * 3600, "ok": False, "failed_at": now() - 1200}})
    assert not ops.backup_due()  # nicht im Minutentakt wiederholen


def test_backup_now_needs_a_fresh_admin(boss):  # noqa: F811
    assert boss.post("/api/system/backup-now").status_code == 200
    gid = group(boss, "Hof", [add_cam()])
    user = add_user(boss, "wache", [{"group_id": gid, "permissions": ["live"]}])
    assert user.post("/api/system/backup-now").status_code == 403


def test_restore_roundtrip(boss, capsys):  # noqa: F811
    from ophanim.restore import restore

    st = ops.backup_now()
    backup = settings.backup_dir / st["name"]
    con = sqlite3.connect(backup / "ophanim.db")
    con.execute("UPDATE users SET display_name='Aus der Sicherung'")
    con.commit()
    con.close()
    from ophanim.restore import write_manifest

    write_manifest(backup, backup.name)  # absichtlich geändert, also neu beglaubigen (sonst lehnt restore ab)
    # Der Dienst ist angehalten, wenn restore.sh das aufruft. Hier: alle Verbindungen schließen.
    from ophanim.db import engine

    engine.dispose()
    restore(backup)
    engine.dispose()
    with session() as db:
        assert db.scalar(select(User.display_name)) == "Aus der Sicherung"
    assert list(settings.data_dir.glob("ophanim.db.vorher-*"))
    assert "Restored" in capsys.readouterr().out
    for p in settings.data_dir.glob("ophanim.db.vorher-*"):
        p.unlink()


def test_restore_refuses_broken_backups(tmp_path):
    from ophanim.restore import restore

    (tmp_path / "ophanim.db").write_bytes(b"kein sqlite")
    before = (settings.data_dir / "ophanim.db").stat().st_mtime
    with pytest.raises(Exception):
        restore(tmp_path, force_unsigned=True)  # ohne manifest.json: Hier geht es um die kaputte Datenbank
    assert (settings.data_dir / "ophanim.db").stat().st_mtime == before


# ---------------------------------------------------------------- Abgleich


def _seg(cid, rel, start, end):
    f = settings.recordings_dir / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x" * 100)
    with session() as db:
        db.add(Segment(camera_id=cid, stream="main", start=start, end=end, path=rel, size=100, init_size=10, codec="h264", has_audio=False))
    return f


def _age(f, days):
    t = time.time() - days * 86400
    os.utime(f, (t, t))


def test_reconcile_removes_only_expired_orphans_and_missing_rows(boss):  # noqa: F811
    cid = add_cam()  # Frist 72 Stunden
    kept = _seg(cid, f"{cid}/main/2026-01-01/000000_000.mp4", now() - 7200, now() - 7170)
    old_orphan = settings.recordings_dir / f"{cid}/main/2026-01-01/010000_000.mp4"
    young_orphan = settings.recordings_dir / f"{cid}/main/2026-01-01/020000_000.mp4"
    for f in (old_orphan, young_orphan):
        f.write_bytes(b"x")
    _age(old_orphan, 10)
    _age(young_orphan, 1)  # etwa aus einer zurückgespielten älteren Sicherung: bleibt bis Fristende
    gone = _seg(cid, f"{cid}/main/2026-01-01/030000_000.mp4", now() - 7000, now() - 6970)
    gone.unlink()
    out = ops.reconcile()
    assert out == {"files_removed": 1, "rows_removed": 1, "missing_suspect": False, "repaired": 0}
    assert kept.exists() and young_orphan.exists() and not old_orphan.exists()
    with session() as db:
        assert [s.path for s in db.scalars(select(Segment))] == [kept.relative_to(settings.recordings_dir).as_posix()]


def test_reconcile_deletes_nothing_when_the_disk_seems_unmounted(boss):  # noqa: F811
    cid = add_cam()
    files = [_seg(cid, f"{cid}/main/2026-01-01/{i:06d}_000.mp4", now() - 9000 + i * 30, now() - 8970 + i * 30) for i in range(30)]
    for f in files:
        f.unlink()
    out = ops.reconcile()
    assert out["missing_suspect"] and out["rows_removed"] == 0
    with session() as db:
        assert len(db.scalars(select(Segment)).all()) == 30


def test_db_maintenance_runs(boss):  # noqa: F811
    ops.maintain_db()


# ---------------------------------------------------------------- Systemmeldungen


class FakeManager:
    def __init__(self):
        self.online, self.recorders = {}, {}
        self.go2rtc = SimpleNamespace(running=True)
        self.detector = SimpleNamespace(status=lambda: {"available": True})

    def is_online(self, cid):
        return self.online.get(cid, True)


@pytest.fixture
def outbox(monkeypatch):
    sent = []

    async def fake_push(ids, title, body, url, image="", tag=""):
        sent.append(("push", tuple(ids), title))
        return len(ids)

    async def fake_mail(to, subject, text, image=None):
        sent.append(("mail", tuple(to), subject))

    monkeypatch.setattr(notify, "push", fake_push)
    monkeypatch.setattr(notify, "send_mail", fake_mail)
    return sent


def test_camera_outage_is_reported_once_after_grace_and_cleared(boss, outbox, monkeypatch):  # noqa: F811
    cid = add_cam("Serverraum")
    boss.put("/api/auth/profile", json={"display_name": "Chef", "email": "chef@firma.example"})
    appsettings.update({"smtp_host": "mail.firma.example"})
    m = FakeManager()
    m.online[cid] = False
    clock = [1_000_000.0]
    monkeypatch.setattr(ops, "now", lambda: clock[0])
    run = lambda: asyncio.run(ops.notices.update(ops.check(m, False), {"disk", "disk_data", "detector"}))  # noqa: E731
    assert run() == [] and outbox == []  # kurze Aussetzer bleiben still
    clock[0] += 301
    assert run() == [f"offline:{cid}"]
    assert ("mail", ("chef@firma.example",), "[Firma] Camera offline: Serverraum") in outbox
    assert any(o[0] == "push" and "Serverraum" in o[2] for o in outbox)
    clock[0] += 600
    assert run() == []  # nicht jede Minute erneut
    ops.notices.seen.clear()  # wie nach einem Neustart
    m.online[cid] = True
    assert run() == [f"ok:offline:{cid}"]
    assert ("push", (1,), "Back to normal: Serverraum") in outbox and outbox[-1][2] == "[Firma] Back to normal: Serverraum"


def test_stalled_recording_streaming_and_backup_are_reported(boss):  # noqa: F811
    cid = add_cam()
    m = FakeManager()
    m.recorders[cid] = [SimpleNamespace(stream="main", state="recording", last_segment=now() - 900, error=""),
                        SimpleNamespace(stream="sub", state="error", last_segment=0, error="No image from the camera")]
    m.go2rtc.running = False
    appsettings.update({"backup_status": {"ok": False, "error": "Disk full", "failed_at": now()}})
    found = ops.check(m, False)
    assert {f"rec:{cid}:main", f"rec:{cid}:sub", "streaming", "backup"} <= set(found)
    assert "No image" in found[f"rec:{cid}:sub"][1]


def test_paused_recording_by_schedule_is_not_a_problem(boss):  # noqa: F811
    cid = add_cam()
    with session() as db:
        from ophanim.models import Camera

        db.get(Camera, cid).record_schedule = [{"days": [], "start": "00:00", "end": "00:01"}]
    m = FakeManager()
    m.recorders[cid] = [SimpleNamespace(stream="main", state="error", last_segment=0, error="x")]
    assert not ops.check(m, False)


def test_system_page_shows_backup_and_recipients(boss):  # noqa: F811
    ops.backup_now()
    s = boss.get("/api/system").json()
    assert s["backup"]["ok"] and s["backup"]["count"] == 1 and s["recipients"]["admins"] == 1


def test_unsaved_key_is_a_finding_until_confirmed(boss):  # noqa: F811
    texts = lambda: [f["text"] for f in boss.get("/api/overview").json()["findings"]]  # noqa: E731
    assert any("secret.key" in t for t in texts())
    assert boss.put("/api/settings", json={"key_saved": True}).status_code == 200
    assert not any("secret.key" in t for t in texts())


def test_event_recording_without_a_trigger_is_a_finding(boss):  # noqa: F811
    cid = add_cam("Rampe")
    hits = lambda: [f for f in boss.get("/api/overview").json()["findings"] if "Rampe:" in f["text"]]  # noqa: E731
    assert not hits()  # Daueraufnahme
    with session() as db:
        db.get(Camera, cid).record_mode = "events"
    assert not hits()  # Server-KI mit Personen, Fahrzeugen, Tieren
    with session() as db:
        cam = db.get(Camera, cid)
        cam.detect_labels, cam.detect_motion_events = [], False
    assert hits()[0]["link"] == f"/admin/cameras/{cid}/detection"
    with session() as db:
        cam = db.get(Camera, cid)
        # Kamera-KI zählt nur bei Reolink, diese Kamera ist RTSP.
        cam.detect_labels, cam.detect_server, cam.detect_camera = ["person"], False, True
    assert hits()
    with session() as db:
        db.get(Camera, cid).enabled = False
    assert not hits()


# ---------------------------------------------------------------- Gesundheit und Wachhund


def test_health_says_nothing_about_the_version_and_notices_a_hang(monkeypatch):
    r = client().get("/api/health")
    assert r.status_code == 200 and r.json() == {"ok": True}
    monkeypatch.setattr(ops, "_watching", True)
    monkeypatch.setattr(ops, "_beat", time.monotonic() - 120)
    assert client().get("/api/health").status_code == 503


def test_backups_ignore_lost_and_found():
    # Eine eigene Sicherungsplatte hat lost+found. Das darf weder zählen noch die Systemseite zum Absturz bringen.
    (settings.backup_dir / "lost+found").mkdir(parents=True)
    sqlite3.connect(settings.backup_dir / "lost+found" / "ophanim.db").close()
    assert ops.backups() == []


def test_metrics_need_their_own_key(boss):  # noqa: F811
    from ophanim.api import metrics

    metrics._limit._hits.clear()
    add_cam("Tor \"Nord\"")
    assert boss.get("/api/metrics").status_code == 404  # aus, solange kein Schlüssel angelegt ist
    token = boss.post("/api/system/metrics-key").json()["token"]
    assert "metrics_token" not in boss.get("/api/settings").json() and boss.get("/api/settings").json()["metrics_enabled"]
    assert boss.get("/api/metrics").status_code == 401  # die Anmeldung im Browser reicht nicht
    assert boss.get("/api/metrics", headers={"authorization": "Bearer falsch"}).status_code == 401
    r = boss.get("/api/metrics", headers={"authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert 'ophanim_camera_online{camera="Tor \\"Nord\\"",id="1"} 0' in r.text
    assert "ophanim_backup_ok" in r.text and "ophanim_up 1" in r.text
    assert appsettings.get("metrics_token") != token  # gespeichert ist nur die Prüfsumme
    new = boss.post("/api/system/metrics-key").json()["token"]
    assert boss.get("/api/metrics", headers={"authorization": f"Bearer {token}"}).status_code == 401
    assert boss.get("/api/metrics", headers={"authorization": f"Bearer {new}"}).status_code == 200
    boss.delete("/api/system/metrics-key")
    assert boss.get("/api/metrics", headers={"authorization": f"Bearer {new}"}).status_code == 404


def test_segments_with_jumping_timestamps_are_repaired(boss):  # noqa: F811
    cid = add_cam()
    t = now()
    with session() as db:
        db.add(Segment(camera_id=cid, stream="sub", start=t - 42000, end=t, path="1/sub/x.mp4", size=1, init_size=1, codec="h264"))
        db.add(Segment(camera_id=cid, stream="sub", start=t - 30, end=t, path="1/sub/y.mp4", size=1, init_size=1, codec="h264"))
    assert ops.repair_segments() == 1
    with session() as db:
        assert all(s.end - s.start <= 31 for s in db.scalars(select(Segment)))


def test_notices_use_the_server_language(boss):  # noqa: F811
    cid = add_cam("Serverraum")
    m = FakeManager()
    m.online[cid] = False
    appsettings.update({"language": "de"})
    try:
        assert ops.check(m, False)[f"offline:{cid}"] == ("Kamera ausgefallen: Serverraum", "Keine Verbindung zu „Serverraum“. Es wird nicht aufgenommen.")
    finally:
        appsettings.update({"language": ""})


def _ops_dir(tmp_path, monkeypatch, agent=True):
    import json
    import time

    from ophanim.services import updates

    ops_dir = tmp_path / "ops"
    ops_dir.mkdir()
    monkeypatch.setattr(settings, "ops_dir", ops_dir)
    monkeypatch.setattr(updates, "_checked", {"at": 0.0})
    shutil.rmtree(settings.data_dir / "ops", ignore_errors=True)
    if agent:
        (ops_dir / "agent.ready").write_text("{}")

    def put(name, data):
        (ops_dir / name).write_text(json.dumps({"checked_at": time.time(), **data} if name == "update.available" else data))
    return ops_dir, put


def test_update_needs_the_helper(boss, tmp_path, monkeypatch):  # noqa: F811
    _ops_dir(tmp_path, monkeypatch, agent=False)
    assert boss.get("/api/system/update").json()["agent_installed"] is False
    assert boss.post("/api/system/update").status_code == 409
    assert not (settings.data_dir / "ops" / "update.request").exists()


def test_update_request_progress_and_result(boss, tmp_path, monkeypatch):  # noqa: F811
    import json
    import time

    from ophanim.services import updates

    ops_dir, put = _ops_dir(tmp_path, monkeypatch)
    put("update.available", {"behind": 2, "latest_version": "1.2.0", "commits": [{"commit": "abc1234", "committed_at": 1, "subject": "Fix"}],
                             "repo": "https://github.com/acme/ophanim", "error": ""})
    st = boss.get("/api/system/update").json()
    assert st["available"]["behind"] == 2 and st["available"]["latest"] == "1.2.0"
    assert any(f["where"] == "update" for f in boss.get("/api/overview").json()["findings"])

    st = boss.post("/api/system/update").json()
    req = json.loads((settings.data_dir / "ops" / "update.request").read_text())
    assert req["action"] == "update" and st["pending"] and st["stage"] == "queued"
    assert boss.post("/api/system/update").status_code == 409  # schon angestoßen
    assert updates.request_check(force=True) is False  # nicht dazwischenfunken

    # update.sh hat die Anfrage abgeholt und baut
    (settings.data_dir / "ops" / "update.request").unlink()
    (ops_dir / ".update-log.Ab12").write_text("==> Updating\n    Building …\n", encoding="utf-8")
    put("update.running", {"started_at": time.time() - 30, "stage": "build", "stage_at": time.time(), "log": ".update-log.Ab12"})
    st = boss.get("/api/system/update").json()
    assert st["running"] and st["stage"] == "build" and st["log"][-1].strip() == "Building …"

    # Ein fremder Name für das Log wird nicht gelesen
    put("update.running", {"started_at": time.time(), "stage": "build", "stage_at": time.time(), "log": "../../secret.key"})
    assert boss.get("/api/system/update").json()["log"] == []

    # Ein liegengebliebener Lauf (Server neu gestartet) zählt nicht mehr
    put("update.running", {"started_at": time.time() - 9000, "stage": "build", "stage_at": time.time() - 8000, "log": ""})
    assert boss.get("/api/system/update").json()["running"] is False

    (ops_dir / "update.running").unlink()
    put("update.result", {"finished_at": time.time(), "status": "error", "reason": "verify", "rolled_back": 1, "from_version": "1.1.0", "version": "1.1.0"})
    st = boss.get("/api/system/update").json()
    assert st["last"]["reason"] == "verify" and not st["running"]
    assert any(e["action"] == "update_started" for e in boss.get("/api/audit").json())


def test_update_check_is_throttled(boss, tmp_path, monkeypatch):  # noqa: F811
    import json

    from ophanim.services import updates

    _ops_dir(tmp_path, monkeypatch)
    assert updates.request_check() is True  # noch nie nachgesehen
    req = settings.data_dir / "ops" / "update.request"
    assert json.loads(req.read_text())["action"] == "check"
    req.unlink()
    assert updates.request_check() is False  # ohne force nur alle zwölf Stunden
    assert updates.request_check(force=True) is False  # mit force höchstens alle 20 Sekunden
    assert boss.get("/api/system/update").json()["checking"] is True
    assert boss.post("/api/system/update/check").json()["pending"] is False  # eine Prüfung ist kein Update
