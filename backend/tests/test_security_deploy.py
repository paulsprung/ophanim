"""Regressionstests zur Prüfung von Betrieb und Auslieferung: Sicherungen tragen eine beglaubigte manifest.json."""

import hashlib
import json
import shutil
import sqlite3

import pytest
from sqlalchemy import select
from test_app import boss, clean  # noqa: F401

from ophanim.config import settings
from ophanim.db import engine, session
from ophanim.models import User
from ophanim.restore import MANIFEST, check_manifest, restore, write_manifest
from ophanim.services import ops


@pytest.fixture(autouse=True)
def fresh_backups():
    shutil.rmtree(settings.backup_dir, ignore_errors=True)
    yield
    shutil.rmtree(settings.backup_dir, ignore_errors=True)
    for p in settings.data_dir.glob("ophanim.db.vorher-*"):
        p.unlink()
    for p in settings.data_dir.glob("plans.vorher-*"):
        shutil.rmtree(p, ignore_errors=True)


@pytest.fixture
def backup(boss):  # noqa: F811
    shutil.rmtree(settings.plans_dir, ignore_errors=True)  # Reste anderer Tests
    settings.plans_dir.mkdir(parents=True)
    (settings.plans_dir / "1.png").write_bytes(b"plan")
    st = ops.backup_now()
    assert st["ok"], st
    yield settings.backup_dir / st["name"]
    (settings.plans_dir / "1.png").unlink(missing_ok=True)


def _db_mtime() -> float:
    return (settings.data_dir / "ophanim.db").stat().st_mtime


def _refused(path, match: str, **kw) -> None:
    before = _db_mtime()
    with pytest.raises(SystemExit, match=match):
        restore(path, **kw)
    assert _db_mtime() == before
    assert not list(settings.data_dir.glob(".restore-*"))  # keine halbe Kopie bleibt liegen


def test_backup_writes_a_keyed_manifest(backup):
    m = json.loads((backup / MANIFEST).read_text())
    assert set(m["files"]) == {"ophanim.db", "plans/1.png"}
    assert m["files"]["plans/1.png"] == hashlib.sha256(b"plan").hexdigest()
    assert m["name"] == backup.name and len(m["mac"]) == 64
    assert check_manifest(backup, backup.name) == ""


def test_untouched_backup_is_restored(backup):
    engine.dispose()
    restore(backup)
    engine.dispose()
    with session() as db:
        assert db.scalar(select(User.username)) == "chef"
    assert (settings.plans_dir / "1.png").read_bytes() == b"plan"


def test_changed_database_is_refused(backup):
    con = sqlite3.connect(backup / "ophanim.db")
    con.execute("UPDATE users SET display_name='Von der NAS'")
    con.commit()
    con.close()
    _refused(backup, "changed after it was made")


@pytest.mark.parametrize("change", ["extra", "missing", "plan"])
def test_added_missing_or_changed_files_are_refused(backup, change):
    if change == "extra":
        (backup / "plans" / "2.png").write_bytes(b"neu")
    elif change == "missing":
        (backup / "plans" / "1.png").unlink()
    else:
        (backup / "plans" / "1.png").write_bytes(b"anders")
    _refused(backup, "changed after it was made")


def test_manifest_cannot_be_recomputed_without_the_key(backup):
    m = json.loads((backup / MANIFEST).read_text())
    (backup / "plans" / "1.png").write_bytes(b"anders")
    m["files"]["plans/1.png"] = hashlib.sha256(b"anders").hexdigest()
    m["mac"] = hashlib.sha256(b"geraten").hexdigest()
    (backup / MANIFEST).write_text(json.dumps(m))
    _refused(backup, "changed after it was made")


def test_backup_under_another_name_is_refused(backup):
    other = backup.with_name("2020-01-01_000000")
    shutil.copytree(backup, other)
    _refused(other, "changed after it was made")


@pytest.mark.parametrize("broken", ["{", "[]", '{"files": [], "mac": 1}'])
def test_broken_manifest_is_refused(backup, broken):
    (backup / MANIFEST).write_text(broken)
    _refused(backup, "changed after it was made")


def test_missing_manifest_needs_force_unsigned(backup):
    (backup / MANIFEST).unlink()
    _refused(backup, "force-unsigned")
    engine.dispose()
    restore(backup, force_unsigned=True)
    engine.dispose()
    with session() as db:
        assert db.scalar(select(User.username)) == "chef"


@pytest.mark.parametrize("force", [False, True])
def test_links_in_a_backup_are_never_followed(backup, force):
    secret = settings.data_dir / "secret.key"
    (backup / "plans" / "1.png").unlink()
    (backup / "plans" / "1.png").symlink_to(secret)
    _refused(backup, "link", force_unsigned=force)
    assert not (settings.plans_dir / "1.png").is_symlink()
    # Auch ein Link als Sicherung selbst
    link = backup.with_name("2020-01-01_000000")
    link.symlink_to(backup)
    _refused(link, "no ophanim.db", force_unsigned=force)


def test_resigned_manifest_matches_digest(backup):
    (backup / "plans" / "1.png").write_bytes(b"anders")
    assert check_manifest(backup, backup.name) == "plans/1.png"
    write_manifest(backup, backup.name)
    assert check_manifest(backup, backup.name) == ""
