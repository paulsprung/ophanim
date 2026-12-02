"""Regressionstests zur Prüfung von Betrieb und Auslieferung: Sicherungen tragen eine beglaubigte manifest.json."""

import hashlib
import json
import os
import shutil
import sqlite3
import stat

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
    assert set(m["files"]) == {"ophanim.db", "plans/", "plans/1.png"}
    assert m["files"]["plans/1.png"] == hashlib.sha256(b"plan").hexdigest()
    assert m["files"]["plans/"] == "dir" and m["version"] == 2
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


def test_added_empty_folder_is_refused(backup):
    # Eine Sicherung ohne Lagepläne: Ein leerer plans/ von der NAS hätte die Pläne auf dem Server ersetzt.
    shutil.rmtree(backup / "plans")
    write_manifest(backup, backup.name)
    (backup / "plans").mkdir()
    _refused(backup, "changed after it was made")
    assert (settings.plans_dir / "1.png").read_bytes() == b"plan"
    (backup / "plans").rmdir()
    (backup / "leer").mkdir()
    _refused(backup, "changed after it was made")


def test_manifest_of_version_1_is_refused(backup):
    m = json.loads((backup / MANIFEST).read_text())
    m["version"] = 1
    (backup / MANIFEST).write_text(json.dumps(m))
    _refused(backup, "changed after it was made")


@pytest.mark.parametrize("force", [False, True])
def test_special_files_are_never_read(backup, force, monkeypatch):
    read = []
    real_read = os.read
    monkeypatch.setattr(os, "read", lambda fd, n: read.append(os.fstat(fd).st_mode) or real_read(fd, n))
    os.mkfifo(backup / "plans" / "pipe")  # eine Röhre ohne Schreiber: Lesen bliebe hängen
    _refused(backup, "special file", force_unsigned=force)
    (backup / "plans" / "pipe").unlink()
    if os.geteuid() == 0:
        os.mknod(backup / "plans" / "zero", 0o644 | stat.S_IFCHR, os.makedev(1, 5))  # /dev/zero
        _refused(backup, "special file", force_unsigned=force)
    assert all(stat.S_ISREG(m) for m in read)


def test_copy_is_capped(backup, monkeypatch):
    from ophanim import restore as r

    monkeypatch.setattr(r, "MAX_COPY", 1000)
    _refused(backup, "could not be copied")


def test_names_from_the_backup_are_printed_escaped(backup):
    name = "\x1b]0;PWNED\x07\x1b[2J.png"
    (backup / "plans" / name).write_bytes(b"x")
    with pytest.raises(SystemExit) as e:
        restore(backup)
    assert "\\x1b" in str(e.value) and not any(ord(c) < 32 for c in str(e.value))
    (backup / "plans" / name).unlink()
    (backup / "plans" / name).symlink_to("/etc/passwd")
    with pytest.raises(SystemExit) as e:
        restore(backup, force_unsigned=True)
    assert "link" in str(e.value) and not any(ord(c) < 32 for c in str(e.value))
