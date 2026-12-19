"""Wochenpläne: Liste aus {days: [0-6, 0 = Montag], start: "HH:MM", end: "HH:MM"}. Leer bedeutet immer."""

import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException

from .. import appsettings
from ..i18n import _

_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$|^24:00$")


def check_timezone(name: str) -> None:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(400, _("This time zone does not exist.")) from None


def validate(entries: list[dict]) -> None:
    for e in entries:
        days, start, end = e.get("days"), e.get("start"), e.get("end")
        if not isinstance(days, list) or not all(isinstance(d, int) and 0 <= d <= 6 for d in days):
            raise HTTPException(400, _("The schedule contains invalid weekdays."))
        if not (isinstance(start, str) and isinstance(end, str) and _TIME.match(start) and _TIME.match(end)):
            raise HTTPException(400, _("The schedule contains invalid times."))


def active(entries: list[dict], ts: float) -> bool:
    if not entries:
        return True
    local = datetime.fromtimestamp(ts, ZoneInfo(appsettings.get("timezone")))
    t = local.strftime("%H:%M")
    day, prev = local.weekday(), (local.weekday() - 1) % 7
    for e in entries:
        start, end, days = e["start"], e["end"], e["days"]
        if start < end:
            if day in days and start <= t < end:
                return True
        # Über Mitternacht: der Wochentag zählt für den Beginn.
        elif (day in days and t >= start) or (prev in days and t < end):
            return True
    return False


def system_armed(ts: float) -> bool:
    """Scharf von Hand oder laut Zeitplan. Wer im Zeitplan-Fenster von Hand unscharf schaltet, bleibt es bis zu dessen Ende."""
    if appsettings.get("armed"):
        return True
    plan = appsettings.get("arm_schedule")
    return bool(plan) and active(plan, ts) and ts >= float(appsettings.get("disarmed_until") or 0)


def armed_by_schedule(ts: float) -> bool:
    return system_armed(ts) and not appsettings.get("armed")


def window_end(entries: list[dict], ts: float) -> float:
    """Wann das gerade laufende Fenster des Plans endet, auf die Minute. Höchstens eine Woche voraus."""
    t = ts - ts % 60 + 60
    for _i in range(7 * 24 * 60 + 1):
        if not active(entries, t):
            return t
        t += 60
    return t
