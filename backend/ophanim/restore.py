"""Spielt eine Sicherung zurück. Nur bei angehaltenem Dienst aufrufen, am einfachsten über restore.sh.

    python -m ophanim.restore [--force-unsigned] /backup/2026-11-26_031500

Die bisherige Datenbank bleibt daneben liegen (ophanim.db.vorher-<Zeit>). Aufnahmen bleiben, wo sie sind:
Was nach der Sicherung aufgenommen wurde, steht nicht in der zurückgespielten Datenbank und wird erst nach Ablauf
seiner Frist aufgeräumt.

Jede Sicherung trägt eine manifest.json: Prüfsummen aller Dateien, mit einem Schlüssel aus secret.key beglaubigt.
Wer nur an die Sicherungsplatte (etwa ein NAS) kommt, kann so nichts unterschieben. Fehlt sie oder stimmt sie nicht,
wird nichts zurückgespielt. Ältere Sicherungen ohne manifest.json nur mit --force-unsigned. Links gibt es nie.
"""

import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from .config import settings
from .i18n import in_lang

MANIFEST = "manifest.json"
FORCE = "--force-unsigned"

# Bis die Sätze in locales/de_core.py stehen.
_DE = {
    "The backup contains a link or a special file ({path}). Nothing was restored.":
        "Die Sicherung enthält einen Link oder eine Sonderdatei ({path}). Es wurde nichts zurückgespielt.",
    "The backup has no manifest.json, so it cannot be checked (made by an older version, or altered). If you trust it, restore it with --force-unsigned.":
        "Die Sicherung hat keine manifest.json und lässt sich nicht prüfen (von einer älteren Version, oder verändert). Wer ihr vertraut, spielt sie mit --force-unsigned zurück.",
    "The backup was changed after it was made, or it was made with a different secret.key ({detail}). Nothing was restored.":
        "Die Sicherung wurde nach dem Anlegen verändert oder stammt von einer anderen secret.key ({detail}). Es wurde nichts zurückgespielt.",
    "Restoring without checking the manifest (--force-unsigned).": "Zurückspielen ohne Prüfung der manifest.json (--force-unsigned).",
    "The backup could not be copied ({error}). Nothing was restored.":
        "Die Sicherung ließ sich nicht kopieren ({error}). Es wurde nichts zurückgespielt.",
}


def _(en: str, **kw) -> str:
    # Bei angehaltenem Dienst, womöglich ohne Datenbank: die Sprache der Installation, nicht die Einstellung unter System.
    if settings.language == "de" and en in _DE:
        return _DE[en].format(**kw) if kw else _DE[en]
    return in_lang(settings.language, en, **kw)


class Unsafe(ValueError):
    """Ein Link oder eine Sonderdatei in der Sicherung."""


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def digest(folder: Path) -> dict[str, str]:
    """SHA-256 jeder Datei unter folder außer manifest.json. Links und Sonderdateien sind nie erlaubt."""
    files = {}
    for root, dirs, names in os.walk(folder):
        for n in dirs + names:
            p = Path(root, n)
            rel = p.relative_to(folder).as_posix()
            if p.is_symlink() or not (p.is_dir() or p.is_file()):
                raise Unsafe(rel)
            if p.is_file() and rel != MANIFEST:
                files[rel] = _sha256(p)
    return files


def _signed(name: str, files: dict[str, str]) -> str:
    from .security import mac  # erst hier: lädt secret.key

    return mac("ophanim-backup-v1\n" + name + "\n" + json.dumps(files, sort_keys=True, separators=(",", ":")))


def write_manifest(folder: Path, name: str) -> None:
    """Für backup_now: name ist der Name, unter dem die Sicherung gleich liegen wird."""
    files = digest(folder)
    (folder / MANIFEST).write_text(json.dumps({"version": 1, "name": name, "files": files, "mac": _signed(name, files)}, indent=1))


def check_manifest(folder: Path, name: str) -> str:
    """Leer, wenn manifest.json zu allen Dateien passt, sonst der Grund."""
    try:
        m = json.loads((folder / MANIFEST).read_text())
        files, given = m["files"], m["mac"]
        if not isinstance(files, dict) or not isinstance(given, str):
            return "manifest.json"
    except (OSError, ValueError, KeyError, TypeError):
        return "manifest.json"
    if not hmac.compare_digest(given, _signed(name, files)):
        return "manifest.json"
    have = digest(folder)
    for rel in sorted(set(files) | set(have)):
        if files.get(rel) != have.get(rel):
            return rel
    return ""


def restore(src: Path, force_unsigned: bool = False) -> Path:
    db = src / "ophanim.db"
    if src.is_symlink() or not db.is_file():
        raise SystemExit(_("There is no ophanim.db in {src}.", src=src))
    if not (settings.data_dir / "secret.key").is_file():
        raise SystemExit(_("secret.key is missing from the data folder. Put the backed-up secret.key there first, otherwise camera passwords and app codes are lost."))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    # Erst eine eigene Kopie, dann prüfen: Was danach auf der Sicherungsplatte geändert wird, kommt nicht mehr an.
    # Links werden als Links kopiert (nie verfolgt) und dann abgelehnt.
    stage = settings.data_dir / f".restore-{stamp}"
    shutil.rmtree(stage, ignore_errors=True)
    try:
        try:
            shutil.copytree(src, stage, symlinks=True)
        except (shutil.Error, OSError) as e:
            raise SystemExit(_("The backup could not be copied ({error}). Nothing was restored.", error=e))
        try:
            bad = "" if force_unsigned else check_manifest(stage, src.name)
            digest(stage)
        except Unsafe as e:
            raise SystemExit(_("The backup contains a link or a special file ({path}). Nothing was restored.", path=e))
        if not force_unsigned and not (stage / MANIFEST).is_file():
            raise SystemExit(_("The backup has no manifest.json, so it cannot be checked (made by an older version, or altered). If you trust it, restore it with --force-unsigned."))
        if bad:
            raise SystemExit(_("The backup was changed after it was made, or it was made with a different secret.key ({detail}). Nothing was restored.", detail=bad))
        if force_unsigned:
            print(_("Restoring without checking the manifest (--force-unsigned)."))
        return _apply(stage, src.name, stamp)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _apply(stage: Path, name: str, stamp: str) -> Path:
    db = stage / "ophanim.db"
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        check = con.execute("PRAGMA integrity_check").fetchone()[0]
        users = con.execute("SELECT count(*) FROM users").fetchone()[0]
    finally:
        con.close()
    if check != "ok":
        raise SystemExit(_("The backup is damaged: {check}", check=check))
    target = settings.data_dir / "ophanim.db"
    # Erst daneben legen, dann umbenennen: Scheitert etwas, bleibt die bisherige Datenbank unangetastet.
    part = target.with_name("ophanim.db.neu")
    db.replace(part)
    part.chmod(0o600)
    if target.exists():
        # Die bisherige Datenbank mit allem, was noch im WAL steht, als eine Datei aufheben.
        old = sqlite3.connect(target)
        try:
            old.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            old.close()
        target.rename(target.with_name(f"ophanim.db.vorher-{stamp}"))
    for suffix in ("-wal", "-shm"):
        target.with_name("ophanim.db" + suffix).unlink(missing_ok=True)
    part.replace(target)
    if (stage / "plans").is_dir():
        if settings.plans_dir.exists():
            settings.plans_dir.rename(settings.plans_dir.with_name(f"plans.vorher-{stamp}"))
        (stage / "plans").rename(settings.plans_dir)
    print(_("Restored: {name} ({users} users). The previous database is kept next to it as {old}.",
            name=name, users=users, old=f"ophanim.db.vorher-{stamp}"))
    return target


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != FORCE]
    if len(args) != 1:
        raise SystemExit(__doc__)
    restore(Path(args[0]), force_unsigned=FORCE in sys.argv[1:])
