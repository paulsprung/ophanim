"""Metriken im Prometheus-Format für Grafana, Zabbix und andere Überwachung.

Abfragen nur mit eigenem Schlüssel (Authorization: Bearer ...). Gespeichert ist nur eine Prüfsumme mit secret.key,
wer die Datenbank hat, kennt den Schlüssel also nicht. Kameranamen stehen drin, Bilder und Ereignisinhalte nicht.
"""

import hmac

import psutil
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select

from .. import __version__, appsettings
from ..config import settings
from ..db import now, session
from ..i18n import _
from ..models import Camera, Event, Segment
from ..security import RateLimiter, client_ip, mac, net_key
from ..services import schedule

router = APIRouter(prefix="/api")
_limit = RateLimiter(120, 60)  # Prometheus fragt alle 15 bis 60 Sekunden, mehrere Server dürfen gleichzeitig


def token_mac(token: str) -> str:
    return mac(f"metrics:{token}")


def _authorized(request: Request) -> bool:
    want = appsettings.get("metrics_token")
    head = request.headers.get("authorization", "")
    token = head[7:].strip() if head[:7].lower() == "bearer " else ""
    return bool(want and token) and hmac.compare_digest(token_mac(token), want)


def _label(v: object) -> str:
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class _Out:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def metric(self, name: str, help: str, samples: list[tuple[dict, float]] | float, kind: str = "gauge") -> None:
        self.lines += [f"# HELP ophanim_{name} {help}", f"# TYPE ophanim_{name} {kind}"]
        for labels, value in samples if isinstance(samples, list) else [({}, samples)]:
            lbl = "{" + ",".join(f'{k}="{_label(v)}"' for k, v in labels.items()) + "}" if labels else ""
            self.lines.append(f"ophanim_{name}{lbl} {float(value):g}")


@router.get("/metrics", include_in_schema=False)
def metrics(request: Request):
    _limit.check(net_key(client_ip(request)))
    if not appsettings.get("metrics_token"):
        raise HTTPException(404)
    if not _authorized(request):
        raise HTTPException(401, _("The key is missing or wrong."), headers={"WWW-Authenticate": "Bearer"})

    from ..services import ops
    from ..services.manager import manager

    t = now()
    o = _Out()
    o.metric("info", _("Ophanim version."), [({"version": __version__}, 1)])
    o.metric("start_time_seconds", _("Start time of the service (Unix time)."), manager.started_at)
    o.metric("armed", _("1 if the alarm system is armed."), int(schedule.system_armed(t)))
    o.metric("streaming_up", _("1 if the streaming service is running. Without it there is no live view and no recording."), int(manager.go2rtc.running))
    o.metric("detector_up", _("1 if person detection on the server is ready."), int(bool(manager.detector.status().get("available"))))
    o.metric("notices_open", _("Open system alerts (outages, full disk, backup)."), len(ops.notices.open()))

    # volume: media = Aufnahmen, data = Datenbank, backup = Sicherungen. Liegen sie auf einer Platte, sind die Werte gleich.
    disks = []
    for name, path in (("media", settings.media_dir), ("data", settings.data_dir), ("backup", settings.backup_dir)):
        try:
            disks.append(({"volume": name}, psutil.disk_usage(str(path))))
        except OSError:
            continue
    o.metric("disk_size_bytes", _("Disk size."), [(lbl, d.total) for lbl, d in disks])
    o.metric("disk_used_bytes", _("Used disk space."), [(lbl, d.used) for lbl, d in disks])
    o.metric("disk_used_ratio", _("Used disk space, 0 to 1."), [(lbl, d.used / max(d.total, 1)) for lbl, d in disks])
    o.metric("disk_limit_ratio", _("At this usage, Ophanim starts deleting the oldest recordings."), appsettings.get("max_disk_percent") / 100)

    bs = appsettings.get("backup_status") or {}
    o.metric("backup_last_success_timestamp_seconds", _("Time of the last successful backup (Unix time), 0 if none."), bs.get("ts", 0))
    o.metric("backup_ok", _("1 if the last backup attempt succeeded."), int(bool(bs.get("ok"))) if bs else 0)
    o.metric("backups", _("Existing backups."), len(ops.backups()))

    with session() as db:
        cams = list(db.scalars(select(Camera).order_by(Camera.position, Camera.name)))
        sizes = dict(db.execute(select(Segment.camera_id, func.sum(Segment.size)).group_by(Segment.camera_id)).all())
        events = dict(db.execute(select(Event.camera_id, func.count(Event.id)).where(Event.start > t - 86400).group_by(Event.camera_id)).all())
    rows: dict[str, list] = {}
    help = {
        "camera_enabled": _("1 if the camera is enabled in Ophanim."),
        "camera_online": _("1 if video is coming from the camera."),
        "camera_control_online": _("1 if the camera control is reachable (pan, camera AI, settings)."),
        "camera_recording": _("1 if it is recording right now (last segment less than 2 minutes old)."),
        "camera_recording_error": _("1 if a recording of the camera stopped with an error."),
        "camera_last_segment_timestamp_seconds": _("End of the last recorded segment (Unix time), 0 if none."),
        "camera_recordings_bytes": _("Space used by the camera's recordings."),
        "camera_events_24h": _("Events in the last 24 hours."),
    }
    for c in cams:
        st = manager.camera_status(c.id)
        recs = st["recorders"]
        lbl = {"camera": c.name, "id": c.id}
        last = max((r["last_segment"] or 0 for r in recs), default=0)
        values = {
            "camera_enabled": int(c.enabled),
            "camera_online": int(c.enabled and st["online"]),
            "camera_control_online": int(bool(st["link"] and st["link"]["online"])),
            "camera_recording": int(any(r["state"] == "recording" and t - (r["last_segment"] or 0) < 120 for r in recs)),
            "camera_recording_error": int(any(r["state"] == "error" for r in recs)),
            "camera_last_segment_timestamp_seconds": last,
            "camera_recordings_bytes": sizes.get(c.id) or 0,
            "camera_events_24h": events.get(c.id, 0),
        }
        for k, v in values.items():
            rows.setdefault(k, []).append((lbl, v))
    for k, samples in rows.items():
        o.metric(k, help[k], samples)
    o.metric("up", _("1 as long as Ophanim responds."), 1)
    return PlainTextResponse("\n".join(o.lines) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8", headers={"Cache-Control": "no-store"})
