"""Betrieb ohne Aufsicht.

- Nächtliche Sicherung der Datenbank samt Lageplänen in einen eigenen Ordner, die letzten 14 bleiben.
- Systemmeldungen an alle Administratoren, wenn etwas länger steht: Kamera weg, Aufnahme steht, Platte voll,
  Streaming aus, Sicherung fehlgeschlagen. Und eine Entwarnung, wenn es wieder läuft.
- Nachts Datenbankpflege und Abgleich zwischen Dateien und Datenbank.
- Ein Wachhund beendet den Prozess, wenn er hängt. Docker startet ihn dann neu.
"""

import asyncio
import contextlib
import logging
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psutil
from sqlalchemy import select

from .. import appsettings, audit
from ..config import settings
from ..db import now, session
from ..i18n import _
from ..models import Camera, Event, PushSubscription, Segment, User
from ..restore import write_manifest
from ..security import user_active
from . import schedule

log = logging.getLogger("ophanim.ops")

BACKUP_KEEP = 14
BACKUP_HOUR = 3  # Ortszeit; dann ist am wenigsten los
REPEAT = 24 * 3600  # besteht ein Problem weiter, kommt die Meldung einmal am Tag erneut


# ---------------------------------------------------------------- Wachhund

_beat = time.monotonic()
_watching = False


def alive(limit: float = 60) -> bool:
    """Für /api/health: Läuft die Ereignisschleife noch? Ohne Wachhund (Tests, Entwicklung) immer ja."""
    return not _watching or time.monotonic() - _beat < limit


async def heartbeat() -> None:
    global _beat
    while True:
        _beat = time.monotonic()
        await asyncio.sleep(5)


def start_watchdog(limit: float = 180) -> None:
    """Hängt die Ereignisschleife länger als drei Minuten, ist der Prozess nicht mehr zu retten. Beenden und neu starten ist besser
    als stundenlang nichts aufzunehmen. Docker startet den Container danach selbst."""
    global _watching
    _watching = True

    def watch():
        while True:
            time.sleep(10)
            if time.monotonic() - _beat > limit:
                log.critical("The server has not responded for %s seconds and restarts.", int(time.monotonic() - _beat))
                logging.shutdown()
                os._exit(70)

    threading.Thread(target=watch, name="wachhund", daemon=True).start()


# ---------------------------------------------------------------- Sicherung


def _tz() -> ZoneInfo:
    try:
        return ZoneInfo(appsettings.get("timezone"))
    except Exception:
        return ZoneInfo("UTC")


def backups() -> list[Path]:
    d = settings.backup_dir
    if not d.is_dir():
        return []

    def usable(p: Path) -> bool:
        # Eine eigene Sicherungsplatte hat lost+found, das nur root lesen darf.
        if p.name.startswith(".") or p.name == "lost+found":
            return False
        try:
            return p.is_dir() and (p / "ophanim.db").is_file()
        except OSError:
            return False

    return sorted((p for p in d.iterdir() if usable(p)), key=lambda p: p.name)


def _why(e: Exception) -> str:
    """Fehler so, dass ein Administrator weiß, was zu tun ist."""
    import errno
    if isinstance(e, PermissionError):
        if e.filename:
            return _("Ophanim cannot read or write {path}. Check the folder permissions.", path=e.filename)
        return _("Ophanim cannot read or write the backup folder. Check the folder permissions.")
    if isinstance(e, OSError) and e.errno == errno.ENOSPC:
        return _("The backup folder has no free space left.")
    if isinstance(e, OSError) and e.errno in (errno.EROFS, errno.EIO):
        return _("The backup folder is read-only or the disk reports read errors.")
    if isinstance(e, sqlite3.Error):
        return _("The database could not be copied ({error}).", error=e)
    return str(e)[:300]


def backup_now(reason: str = "nachts") -> dict:
    """Konsistente Kopie während des Betriebs. Erst als fertig geprüfte Kopie bekommt sie ihren Namen."""
    dest = settings.backup_dir
    try:
        dest.mkdir(parents=True, exist_ok=True)
        src_path = settings.data_dir / "ophanim.db"
        free = shutil.disk_usage(dest).free
        if free < src_path.stat().st_size * 3 + 50 * 1024**2:
            raise RuntimeError(_("The backup folder has too little free space ({mb} MB).", mb=free // 1024**2))
        name = datetime.now(_tz()).strftime("%Y-%m-%d_%H%M%S")
        part = dest / f".{name}.teil"
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(mode=0o700)
        src = sqlite3.connect(src_path, timeout=30)
        dst = sqlite3.connect(part / "ophanim.db")
        try:
            with dst:
                src.backup(dst, pages=2048, sleep=0.02)  # in Häppchen, damit der Betrieb nicht wartet
            check = dst.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            dst.close()
            src.close()
        if check != "ok":
            raise RuntimeError(_("The copy is damaged: {detail}", detail=check[:120]))
        os.chmod(part / "ophanim.db", 0o600)
        if settings.plans_dir.is_dir():
            shutil.copytree(settings.plans_dir, part / "plans")
        # Prüfsummen aller Dateien, beglaubigt mit secret.key. restore.py spielt nur zurück, was dazu passt.
        write_manifest(part, name)
        final = dest / name
        part.rename(final)
        try:
            for old in backups()[:-BACKUP_KEEP]:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            log.warning("Old backups could not be cleaned up", exc_info=True)
        size = sum(f.stat().st_size for f in final.rglob("*") if f.is_file())
        status = {"ts": now(), "ok": True, "name": final.name, "size": size, "error": "", "reason": reason}
        log.info("Backup %s created (%s MB)", final.name, size // 1024**2)
    except Exception as e:
        log.exception("Backup failed")
        with contextlib.suppress(Exception):
            shutil.rmtree(part, ignore_errors=True)  # type: ignore[possibly-undefined]
        status = {**(appsettings.get("backup_status") or {}), "failed_at": now(), "ok": False, "error": _why(e), "reason": reason}
    appsettings.update({"backup_status": status})
    audit.log("system", "", "backup" if status["ok"] else "backup_failed", status.get("name", ""), status["error"])
    return status


def backup_due() -> bool:
    """Nachts einmal. War der Server um die Zeit aus, wird nachgeholt, sobald die letzte Sicherung über einen Tag alt ist."""
    st = appsettings.get("backup_status") or {}
    last = max(st.get("ts", 0), st.get("failed_at", 0))
    if now() - last < 3600:
        return False
    if now() - st.get("ts", 0) > 26 * 3600:
        return True
    local = datetime.now(_tz())
    return local.hour == BACKUP_HOUR and datetime.fromtimestamp(st.get("ts", 0), _tz()).date() != local.date()


# ---------------------------------------------------------------- Pflege


def maintain_db() -> None:
    """WAL-Datei zurückschneiden und Statistiken auffrischen. Hält die Datenbank über Jahre schnell."""
    con = sqlite3.connect(settings.data_dir / "ophanim.db", timeout=30)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("PRAGMA optimize")
    finally:
        con.close()


def repair_segments() -> int:
    """Stücke, die länger sind, als die Aufnahme sie je schneidet, stammen aus gesprungenen Zeitstempeln der Kamera.
    Sie würden die Zeitleiste mit Stunden füllen, in denen nichts aufgenommen wurde. Ihr Ende stimmt, der Anfang nicht."""
    from .recorder import SEGMENT_SECONDS

    with session() as db:
        n = db.query(Segment).filter(Segment.origin == "live", Segment.end - Segment.start > SEGMENT_SECONDS * 3).update(
            {Segment.start: Segment.end - SEGMENT_SECONDS}, synchronize_session=False)
    if n:
        log.warning("Corrected %s recording segments with a wrong length", n)
    return n


def reconcile() -> dict:
    """Gleicht Dateien und Datenbank ab.

    Dateien ohne Eintrag (etwa nach einem Absturz zwischen Verschieben und Eintragen, oder nach dem Zurückspielen einer
    älteren Sicherung) würden nie gelöscht. Sie gehen, sobald sie älter sind als die Frist ihrer Kamera, nie vorher.
    Einträge ohne Datei werden entfernt, außer es fehlen auffällig viele: Dann ist eher eine Platte nicht eingehängt."""
    rec = settings.recordings_dir
    out = {"files_removed": 0, "rows_removed": 0, "missing_suspect": False, "repaired": repair_segments()}
    with session() as db:
        known = set(db.scalars(select(Segment.path)))
        horizon = {c.id: max(c.retention_hours, c.event_retention_hours) * 3600 + 86400 for c in db.scalars(select(Camera))}
    t = time.time()
    orphans = []
    for f in rec.glob("*/*/*/*.mp4"):
        rel = f.relative_to(rec).as_posix()
        if rel in known:
            continue
        try:
            cid = int(rel.split("/", 1)[0])
            age = t - f.stat().st_mtime
        except (ValueError, OSError):
            continue
        if age > horizon.get(cid, 86400):
            orphans.append((f, rel))
    if orphans:
        with session() as db:  # nochmals prüfen: Die Aufnahme trägt in genau diesem Moment vielleicht gerade ein
            again = set(db.scalars(select(Segment.path).where(Segment.path.in_([r for _, r in orphans[:5000]]))))
        for f, rel in orphans[:5000]:
            if rel not in again:
                f.unlink(missing_ok=True)
                out["files_removed"] += 1
    with session() as db:
        rows = db.execute(select(Segment.id, Segment.path, Segment.end)).all()
        missing = [i for i, p, end in rows if end < t - 600 and not (rec / p).exists()]
        if missing and (len(missing) > max(20, len(rows) // 100) or not any(rec.iterdir())):
            out["missing_suspect"] = True
            log.error("%s of %s recordings are missing on disk. Is the recordings folder mounted? Nothing is deleted.", len(missing), len(rows))
        elif missing:
            for i in range(0, len(missing), 500):
                db.query(Segment).filter(Segment.id.in_(missing[i:i + 500])).delete(synchronize_session=False)
            out["rows_removed"] = len(missing)
        snaps = {s for s in db.scalars(select(Event.snapshot)) if s}
    for f in settings.snapshots_dir.glob("*/*/*.jpg"):
        rel = f.relative_to(settings.snapshots_dir).as_posix()
        with contextlib.suppress(OSError):
            if rel not in snaps and t - f.stat().st_mtime > 86400:
                f.unlink()
    if out["files_removed"] or out["rows_removed"]:
        log.warning("Reconcile: removed %s orphaned files and %s entries without a file", out["files_removed"], out["rows_removed"])
        audit.log("system", "", "reconcile", detail=_("{files} files, {rows} entries", files=out["files_removed"], rows=out["rows_removed"]))
    return out


# ---------------------------------------------------------------- Systemmeldungen


def recipients() -> tuple[list[int], list[str], int]:
    """Alle aktiven Administratoren. Sie bekommen Push und, wenn hinterlegt, E-Mail."""
    with session() as db:
        admins = [u for u in db.scalars(select(User).where(User.role == "admin")) if user_active(u) and u.password_hash]
        ids = [u.id for u in admins]
        devices = len(list(db.scalars(select(PushSubscription.id).where(PushSubscription.user_id.in_(ids))))) if ids else 0
    return ids, [u.email for u in admins if u.email], devices


def check(manager, slow: bool) -> dict[str, tuple[str, str]]:
    """Was gerade nicht stimmt: Schlüssel → (Titel, Text). Zeitgrenzen gelten im Aufrufer."""
    found: dict[str, tuple[str, str]] = {}
    t = now()
    with session() as db:
        cams = list(db.scalars(select(Camera).where(Camera.enabled.is_(True))))
        for cam in cams:
            if not manager.is_online(cam.id):
                found[f"offline:{cam.id}"] = (_("Camera offline: {name}", name=cam.name),
                                              _("No connection to “{name}”. Nothing is being recorded.", name=cam.name))
                continue
            if cam.record_mode == "off" or not schedule.active(cam.record_schedule or [], t):
                continue
            for r in manager.recorders.get(cam.id, []):
                quality = "HD" if r.stream == "main" else "SD"
                stalled = r.state == "recording" and r.last_segment and t - r.last_segment > 300
                if r.state == "error" or stalled:
                    reason = r.error or _("no new recordings")
                    found[f"rec:{cam.id}:{r.stream}"] = (_("Recording stopped: {name}", name=cam.name),
                                                         _("The {quality} recording of “{name}” is not running ({reason}).",
                                                           quality=quality, name=cam.name, reason=reason))
        if slow:
            from .health import storage

            st = storage(db)
            if st["percent"] > st["limit_percent"] + 3:
                found["disk"] = (_("Disk full"), _("The recording disk is {percent:.0f}% full. The oldest recordings are already being deleted "
                                                   "before their retention period ends.", percent=st["percent"]))
            elif not st["fits"]:
                found["disk"] = (_("Not enough space"), _("There is not enough space for the configured retention periods. Recordings will "
                                                          "soon be deleted before their retention period ends."))
            data = psutil.disk_usage(str(settings.data_dir))
            if data.percent > 92:
                found["disk_data"] = (_("Data disk almost full"),
                                      _("The database disk is {percent:.0f}% full. If it fills up, everything stops.", percent=data.percent))
            if any(c.detect_server for c in cams) and not manager.detector.status()["available"]:
                found["detector"] = (_("Server AI off"), _("Person detection on the server is not running. Check the log."))
    if not manager.go2rtc.running:
        found["streaming"] = (_("Streaming stopped"), _("The streaming service is not running. Without it there is no live view and no recording."))
    bs = appsettings.get("backup_status") or {}
    if bs and not bs.get("ok"):
        found["backup"] = (_("Backup failed"), bs.get("error", ""))
    elif bs.get("ts") and t - bs["ts"] > 3 * 86400:
        found["backup"] = (_("No recent backup"), _("The last backup is more than three days old."))
    return found


# Wie lange ein Problem bestehen muss, bevor jemand geweckt wird. Kurze Aussetzer bleiben still.
GRACE = {"offline": 300, "rec": 600, "streaming": 120}


class Notices:
    def __init__(self):
        self.seen: dict[str, float] = {}  # Schlüssel → seit wann
        self.titles: dict[str, tuple[str, str]] = {}

    async def update(self, found: dict[str, tuple[str, str]], partial: set[str] = frozenset()) -> list[str]:
        """Vergleicht mit dem letzten Stand und meldet Neues und Erledigtes. partial: Schlüsselarten, die diesmal nicht geprüft wurden."""
        t = now()
        # Gemeldetes steht in den Einstellungen, damit nach einem Neustart weder doppelt gemeldet noch die Entwarnung vergessen wird.
        sent: dict[str, dict] = {k: v for k, v in (appsettings.get("notices") or {}).items() if isinstance(v, dict)}
        out = []
        for key, (title, text) in found.items():
            self.seen.setdefault(key, t)
            self.titles[key] = (title, text)
            if t - self.seen[key] < GRACE.get(key.split(":")[0], 0):
                continue
            if t - sent.get(key, {}).get("ts", 0) > REPEAT:
                again = key in sent
                await self._send(_("Still unresolved: {title}", title=title) if again else title, text)
                sent[key] = {"ts": t, "title": title}
                out.append(key)
        for key in [k for k in list(self.seen) if k not in found and k.split(":")[0] not in partial]:
            self.seen.pop(key)
        for key in [k for k in list(sent) if k not in found and k.split(":")[0] not in partial]:
            title = sent[key].get("title") or "Problem"
            await self._send(_("Back to normal: {what}", what=title.split(": ", 1)[-1] if ": " in title else title), _("Resolved: {title}.", title=title))
            sent.pop(key)
            out.append(f"ok:{key}")
        if out:
            appsettings.update({"notices": sent})
        return out

    def open(self) -> list[dict]:
        sent = appsettings.get("notices") or {}
        return [{"key": k, "title": self.titles.get(k, ("", ""))[0], "text": self.titles.get(k, ("", ""))[1], "since": self.seen.get(k), "sent": k in sent}
                for k in self.seen]

    async def _send(self, title: str, text: str) -> None:
        from . import notify

        ids, mails, _devices = await asyncio.to_thread(recipients)
        org = appsettings.get("org_name") or "Ophanim"
        audit.log("system", "", "system_notice", title, text[:300])
        jobs = [notify.push(ids, title, text, f"{settings.public_url}/admin/system", tag=f"sys-{title[:40]}")]
        if mails and appsettings.get("smtp_host"):
            jobs.append(notify.send_mail(mails, f"[{org}] {title}", f"{text}\n\n{settings.public_url}/admin/system\n"))
        for res in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(res, Exception):
                log.warning('System alert "%s" not delivered: %s', title, res)


notices = Notices()


async def loop(manager) -> None:
    """Läuft im Hintergrund. Einmal je Minute prüfen, alle zehn Minuten auch die teuren Dinge, nachts Sicherung und Pflege."""
    await asyncio.sleep(90)  # nach dem Start bekommen Kameras Zeit, sich zu verbinden
    with contextlib.suppress(Exception):
        await asyncio.to_thread(repair_segments)
    n = 0
    last_care = 0.0
    while True:
        try:
            slow = n % 10 == 0
            found = await asyncio.to_thread(check, manager, slow)
            await notices.update(found, set() if slow else {"disk", "disk_data", "detector"})
            if backup_due():
                await asyncio.to_thread(backup_now)
                await notices.update(await asyncio.to_thread(check, manager, False), {"disk", "disk_data", "detector"})
            if slow:
                from . import updates

                await asyncio.to_thread(updates.request_check)  # selbst nur alle 12 Stunden, sonst sofort zurück
            if now() - last_care > 20 * 3600 and datetime.now(_tz()).hour in (BACKUP_HOUR, BACKUP_HOUR + 1):
                last_care = now()
                await asyncio.to_thread(maintain_db)
                await asyncio.to_thread(reconcile)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Operations check")
        n += 1
        await asyncio.sleep(60)
