"""Spielt eine Sicherung zurück. Nur bei angehaltenem Dienst aufrufen, am einfachsten über restore.sh.

    python -m ophanim.restore /backup/2026-11-26_031500

Die bisherige Datenbank bleibt daneben liegen (ophanim.db.vorher-<Zeit>). Aufnahmen bleiben, wo sie sind:
Was nach der Sicherung aufgenommen wurde, steht nicht in der zurückgespielten Datenbank und wird erst nach Ablauf
seiner Frist aufgeräumt.
"""

import shutil
import sqlite3
import sys
import time
from pathlib import Path

from .config import settings
from .i18n import in_lang


def _(en: str, **kw) -> str:
    # Bei angehaltenem Dienst, womöglich ohne Datenbank: die Sprache der Installation, nicht die Einstellung unter System.
    return in_lang(settings.language, en, **kw)


def restore(src: Path) -> Path:
    db = src / "ophanim.db"
    if not db.is_file():
        raise SystemExit(_("There is no ophanim.db in {src}.", src=src))
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        check = con.execute("PRAGMA integrity_check").fetchone()[0]
        users = con.execute("SELECT count(*) FROM users").fetchone()[0]
    finally:
        con.close()
    if check != "ok":
        raise SystemExit(_("The backup is damaged: {check}", check=check))
    if not (settings.data_dir / "secret.key").is_file():
        raise SystemExit(_("secret.key is missing from the data folder. Put the backed-up secret.key there first, otherwise camera passwords and app codes are lost."))
    target = settings.data_dir / "ophanim.db"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    # Erst kopieren, dann umbenennen: Scheitert die Kopie, bleibt die bisherige Datenbank unangetastet.
    part = target.with_name("ophanim.db.neu")
    shutil.copyfile(db, part)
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
    if (src / "plans").is_dir():
        if settings.plans_dir.exists():
            settings.plans_dir.rename(settings.plans_dir.with_name(f"plans.vorher-{stamp}"))
        shutil.copytree(src / "plans", settings.plans_dir)
    print(_("Restored: {name} ({users} users). The previous database is kept next to it as {old}.",
            name=src.name, users=users, old=f"ophanim.db.vorher-{stamp}"))
    return target


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    restore(Path(sys.argv[1]))
