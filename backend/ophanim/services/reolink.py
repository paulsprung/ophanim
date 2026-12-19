"""Lokale Anbindung an Reolink-Kameras über deren HTTP-API und das Baichuan-Protokoll (Port 9000).

Alles läuft direkt zwischen Server und Kamera. Die Reolink-Cloud wird nicht benutzt."""

import asyncio
import contextlib
import ipaddress
import logging
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

import aiohttp
from reolink_aio.api import SSL_CONTEXT as REOLINK_SSL
from reolink_aio.api import Host
from reolink_aio.baichuan.base_protocol import BaichuanBaseClientProtocol
from reolink_aio.baichuan.udp_protocol import MAGIC_UDP_BC, MAGICS_UDP, BaichuanUdpClientProtocol
from reolink_aio.baichuan.util import HEADER_MAGIC
from reolink_aio.enums import (
    AntiFlickerEnum, DayNightEnum, ExposureEnum, HDREnum, SpotlightModeEnum, TrackMethodEnum,
)
from reolink_aio.exceptions import (
    CredentialsInvalidError,
    InvalidParameterError,
    LoginError,
    LoginPrivacyModeError,
    NotSupportedError,
    ReolinkError,
    ReolinkTimeoutError,
)

from .. import i18n
from ..config import settings
from ..i18n import _
from ..models import Camera
from ..security import decrypt
from .go2rtc import valid_path

log = logging.getLogger("ophanim.reolink")

AI_LABELS = {"people": "person", "person": "person", "vehicle": "vehicle", "dog_cat": "animal", "pet": "animal",
             "animal": "animal", "face": "face", "package": "package", "cry": "cry"}
SMART_LABELS = {"crossline": "line", "intrusion": "intrusion", "loitering": "loitering", "linger": "loitering",
                "legacy": "left_item", "forgotten_item": "left_item", "loss": "taken_item", "taken_item": "taken_item"}
PTZ_MOVES = {"left": "Left", "right": "Right", "up": "Up", "down": "Down", "leftup": "LeftUp", "leftdown": "LeftDown",
             "rightup": "RightUp", "rightdown": "RightDown", "zoomin": "ZoomInc", "zoomout": "ZoomDec", "stop": "Stop"}

SignalFn = Callable[[int, str, bool], None]


@dataclass
class Control:
    """Eine Kameraeinstellung, wie sie die Oberfläche darstellt."""

    key: str
    section: str
    label: str
    kind: str  # switch | range | select
    supported: Callable[[Host, int], bool]
    get: Callable[[Host, int], Any]
    set: Callable[[Host, int, Any], Any]
    lo: int = 0
    hi: int = 100
    options: Callable[[Host, int], list] | None = None
    hint: str = ""
    unit: str = ""  # Einheit hinter dem Wert eines Reglers, etwa " s"


def _sup(*caps: str) -> Callable[[Host, int], bool]:
    return lambda h, ch: all(h.supported(ch, c) for c in caps)


def _bsup(cap: str) -> Callable[[Host, int], bool]:
    return lambda h, ch: h.baichuan.supported(ch, cap) or h.supported(ch, cap)


def _slug(section: str) -> str:
    """Feste Sprungmarke für einen Abschnitt, unabhängig von der Sprache: "Privacy and sharing" wird privacy-and-sharing."""
    return re.sub(r"[^a-z0-9]+", "-", section.lower()).strip("-")


def _enum(e) -> Callable[[Host, int], list]:
    return lambda h, ch: [{"value": x.value, "label": _(_OPT.get(x.value, _OPT.get(x.name, str(x.value))))} for x in e]


# Anzeigenamen der Kamerawerte, englisch. Übersetzt wird beim Aufbau der Liste für die Oberfläche.
_OPT = {
    "Auto": "Auto", "Color": "Color", "Black&White": "Black and white", "LowNoise": "Low noise",
    "Anti-Smearing": "Less motion blur", "Manual": "Manual", "Off": "Off", "Other": "Outdoor", "50HZ": "50 Hz",
    "60HZ": "60 Hz", "off": "Off", "on": "On", "auto": "Auto", "onatnight": "On at night", "schedule": "By schedule",
    "autoadaptive": "Auto, adaptive", "adaptive": "Adaptive", "digital": "Digital", "digitalfirst": "Digital first",
    "pantiltfirst": "Pan first", "KeepOff": "Always off", "On": "On at night", "Always": "Always on", "KeepOn": "Always on",
    "DynamicRangeControl": "Boost contrast", "BackLightControl": "Backlight compensation",
}


async def _whiteled(h: Host, ch: int, **kw) -> None:
    await h.set_whiteled(ch, **kw)


# Einblendung im Bild. Reolink kennt nur diese Plätze und diese Datumsformate, Punkte als Trenner gibt es nicht.
_OSD_POS = [("Off", "Off"), ("Upper Left", "Top left"), ("Top Center", "Top center"), ("Upper Right", "Top right"),
            ("Lower Left", "Bottom left"), ("Bottom Center", "Bottom center"), ("Lower Right", "Bottom right")]
_DATE_FMT = [("DD/MM/YYYY", "27/11/2026"), ("YYYY/MM/DD", "2026/11/27"), ("MM/DD/YYYY", "11/27/2026")]


def _osd(h: Host, ch: int, part: str) -> str:
    o = h._osd_settings[ch]["Osd"][part]
    return o["pos"] if o.get("enable") else "Off"


def _osd_sup(h: Host, ch: int) -> bool:
    return bool(getattr(h, "_osd_settings", {}).get(ch))


def _time_sup(h: Host, ch: int) -> bool:
    return getattr(h, "_time_settings", None) is not None


def _ints(values) -> list:
    return [{"value": v, "label": str(v)} for v in values]


# Ausrichtung des Bildes. Reolink speichert sie in den ISP-Einstellungen: "mirroring" spiegelt links und rechts,
# "rotation" stellt das Bild auf den Kopf. Beides zusammen dreht es um 180 Grad, etwa wenn die Kamera kopfüber hängt.
# Die Kamera dreht selbst, also gilt es für Live-Bild, Aufnahmen und Server-KI gleichermaßen und kostet keine Rechenzeit.
_ORIENT = {"normal": (0, 0), "rotate": (1, 1), "mirror": (0, 1), "flip": (1, 0)}
_ORIENT_LABELS = (("normal", "Normal"), ("rotate", "Rotated 180°"), ("mirror", "Mirrored (left and right)"),
                  ("flip", "Upside down (top and bottom)"))


def _isp(h: Host, ch: int) -> dict:
    return getattr(h, "_isp_settings", {}).get(ch) or {}


def _orient_sup(h: Host, ch: int) -> bool:
    isp = _isp(h, ch)
    return "rotation" in isp and "mirroring" in isp


def _orient(h: Host, ch: int) -> str | None:
    isp = _isp(h, ch)
    pair = (int(isp.get("rotation") or 0), int(isp.get("mirroring") or 0))
    return next((k for k, v in _ORIENT.items() if v == pair), None)


async def _set_orient(h: Host, ch: int, value: str) -> None:
    if value not in _ORIENT:
        raise InvalidParameterError(f"orientation {value!r} unknown")
    await h.get_state(cmd="GetIsp", ch=ch)  # frisch lesen, damit keine andere Bildeinstellung zurückspringt
    isp = dict(_isp(h, ch))
    if "rotation" not in isp or "mirroring" not in isp:
        raise NotSupportedError("orientation is not available on this camera")
    isp["rotation"], isp["mirroring"] = _ORIENT[value]
    await h.send_setting([{"cmd": "SetIsp", "action": 0, "param": {"Isp": isp}}])


def _osd_options(h: Host, ch: int) -> list:
    return [{"value": v, "label": _(label)} for v, label in _OSD_POS]


CONTROLS: list[Control] = [
    # Verfolgung
    Control("auto_track", "Tracking", "Auto-tracking", "switch", _sup("auto_track"), lambda h, c: h.auto_track_enabled(c),
            lambda h, c, v: h.set_auto_tracking(c, enable=v)),
    Control("auto_track_method", "Tracking", "Method", "select", _sup("auto_track_method"), lambda h, c: h.auto_track_method(c),
            lambda h, c, v: h.set_auto_tracking(c, method=v), options=_enum(TrackMethodEnum)),
    Control("auto_track_disappear", "Tracking", "Return after target is lost", "range", _sup("auto_track_disappear_time"),
            lambda h, c: h.auto_track_disappear_time(c), lambda h, c, v: h.set_auto_tracking(c, disappear_time=v), 1, 60, unit=" s"),
    Control("auto_track_stop", "Tracking", "Return after target stops", "range", _sup("auto_track_stop_time"),
            lambda h, c: h.auto_track_stop_time(c), lambda h, c, v: h.set_auto_tracking(c, stop_time=v), 1, 60, unit=" s"),
    Control("track_left", "Tracking", "Left limit (-1 = none)", "range", _sup("auto_track_limit"),
            lambda h, c: h.auto_track_limit_left(c), lambda h, c, v: h.set_auto_track_limit(c, left=v), -1, 2700),
    Control("track_right", "Tracking", "Right limit (-1 = none)", "range", _sup("auto_track_limit"),
            lambda h, c: h.auto_track_limit_right(c), lambda h, c, v: h.set_auto_track_limit(c, right=v), -1, 2700),
    Control("guard", "Tracking", "Return to home position", "switch", _sup("ptz_guard"), lambda h, c: h.ptz_guard_enabled(c),
            lambda h, c, v: h.set_ptz_guard(c, enable=v)),
    Control("guard_time", "Tracking", "Return after", "range", _sup("ptz_guard"), lambda h, c: h.ptz_guard_time(c),
            lambda h, c, v: h.set_ptz_guard(c, time=v), 10, 300, unit=" s"),
    # Licht und Alarm
    Control("spotlight_mode", "Light and alarm", "Spotlight mode", "select", _sup("floodLight"), lambda h, c: h.whiteled_mode(c),
            lambda h, c, v: h.set_whiteled(c, mode=v),
            options=lambda h, c: [{"value": SpotlightModeEnum[n].value, "label": _(_OPT.get(n, n))} for n in h.whiteled_mode_list(c)]),
    Control("spotlight_brightness", "Light and alarm", "Spotlight brightness", "range", _sup("floodLight"),
            lambda h, c: h.whiteled_brightness(c), lambda h, c, v: h.set_whiteled(c, brightness=v), 1, 100),
    Control("ir", "Light and alarm", "Automatic infrared light", "switch", _sup("ir_lights"), lambda h, c: h.ir_enabled(c),
            lambda h, c, v: h.set_ir_lights(c, v)),
    Control("status_led", "Light and alarm", "Status LED", "switch", _sup("status_led"), lambda h, c: h.status_led_enabled(c),
            lambda h, c, v: h.set_status_led(c, v)),
    Control("audio_alarm", "Light and alarm", "Siren on detection", "switch", _sup("siren"), lambda h, c: h.audio_alarm_enabled(c),
            lambda h, c, v: h.set_audio_alarm(c, v), hint="The camera triggers it by itself, even when the server is off."),
    Control("volume", "Light and alarm", "Siren volume", "range", _sup("volume"), lambda h, c: h.volume(c),
            lambda h, c, v: h.set_volume(c, volume=v), 0, 100),
    Control("volume_speak", "Light and alarm", "Talk volume", "range", _sup("volume_speak"), lambda h, c: h.volume_speak(c),
            lambda h, c, v: h.set_volume(c, volume_speak=v), 0, 100),
    # Ton: die Oberfläche zeigt das Mikrofon im Reiter Aufnahme neben "Ton aufnehmen", mit einem gemeinsamen Rechtshinweis.
    Control("audio", "Sound", "Camera microphone", "switch", _sup("audio"), lambda h, c: h.audio_record(c),
            lambda h, c, v: h.set_audio(c, v), hint="Needed for sound in the live view and in recordings."),
    # Bild
    Control("orientation", "Image", "Orientation", "select", _orient_sup, _orient, _set_orient,
            options=lambda h, c: [{"value": v, "label": _(label)} for v, label in _ORIENT_LABELS],
            hint="The camera turns the picture itself, for live view, recordings and detection. Draw zones again afterwards."),
    Control("day_night", "Image", "Day/night", "select", _sup("dayNight"), lambda h, c: h.daynight_state(c),
            lambda h, c, v: h.set_daynight(c, v), options=_enum(DayNightEnum)),
    Control("hdr", "Image", "HDR", "select", _sup("HDR"), lambda h, c: h.HDR_state(c), lambda h, c, v: h.set_HDR(c, v), options=_enum(HDREnum)),
    Control("exposure", "Image", "Exposure", "select", _sup("exposure"), lambda h, c: h.exposure(c),
            lambda h, c, v: h.set_exposure(c, v), options=_enum(ExposureEnum)),
    Control("backlight", "Image", "Backlight", "select", _sup("backLight"), lambda h, c: h.backlight_state(c),
            lambda h, c, v: h.set_backlight(c, v),
            options=lambda h, c: [{"value": v, "label": _(_OPT[v])} for v in ("Off", "BackLightControl", "DynamicRangeControl")]),
    Control("flicker", "Image", "Anti-flicker", "select", _sup("anti_flicker"), lambda h, c: h.anti_flicker_mode(c),
            lambda h, c, v: h.set_anti_flicker(c, v), options=_enum(AntiFlickerEnum)),
    Control("brightness", "Image", "Brightness", "range", _sup("isp_bright"), lambda h, c: h.image_brightness(c),
            lambda h, c, v: h.set_image(c, bright=v), 0, 255),
    Control("contrast", "Image", "Contrast", "range", _sup("isp_contrast"), lambda h, c: h.image_contrast(c),
            lambda h, c, v: h.set_image(c, contrast=v), 0, 255),
    Control("saturation", "Image", "Saturation", "range", _sup("isp_satruation"), lambda h, c: h.image_saturation(c),
            lambda h, c, v: h.set_image(c, saturation=v), 0, 255),
    Control("sharpness", "Image", "Sharpness", "range", _sup("isp_sharpen"), lambda h, c: h.image_sharpness(c),
            lambda h, c, v: h.set_image(c, sharpen=v), 0, 255),
    # Stream
    Control("encoding", "Stream", "Main stream codec", "select", _sup("encoding"), lambda h, c: h.encoding(c, "main"),
            lambda h, c, v: h.set_encoding(c, v, "main"), options=lambda h, c: [{"value": "h264", "label": "H.264"}, {"value": "h265", "label": "H.265"}]),
    Control("bitrate_main", "Stream", "Main stream bitrate (kbit/s)", "select", _sup("bit_rate"), lambda h, c: h.bit_rate(c, "main"),
            lambda h, c, v: h.set_bit_rate(c, v, "main"), options=lambda h, c: _ints(h.bit_rate_list(c, "main"))),
    Control("fps_main", "Stream", "Main stream frames per second", "select", _sup("frame_rate"), lambda h, c: h.frame_rate(c, "main"),
            lambda h, c, v: h.set_frame_rate(c, v, "main"), options=lambda h, c: _ints(h.frame_rate_list(c, "main"))),
    Control("bitrate_sub", "Stream", "Sub stream bitrate (kbit/s)", "select", _sup("bit_rate"), lambda h, c: h.bit_rate(c, "sub"),
            lambda h, c, v: h.set_bit_rate(c, v, "sub"), options=lambda h, c: _ints(h.bit_rate_list(c, "sub"))),
    Control("fps_sub", "Stream", "Sub stream frames per second", "select", _sup("frame_rate"), lambda h, c: h.frame_rate(c, "sub"),
            lambda h, c, v: h.set_frame_rate(c, v, "sub"), options=lambda h, c: _ints(h.frame_rate_list(c, "sub"))),
    # Erkennung in der Kamera. Die Oberfläche zeigt sie im Reiter Erkennung unter "Kamera-KI nutzen".
    Control("md_sensitivity", "Camera AI", "Motion sensitivity", "range", _sup("md_sensitivity"),
            lambda h, c: int(h.md_sensitivity(c)), lambda h, c, v: h.set_md_sensitivity(c, v), 1, 50),
    # Datenschutz und Speicher
    Control("privacy_mode", "Privacy and sharing", "Privacy mode", "switch", _bsup("privacy_mode"),
            lambda h, c: bool(h.baichuan.privacy_mode(c)), lambda h, c, v: h.baichuan.set_privacy_mode(c, v),
            hint="The camera sends no image, so nothing is recorded."),
    Control("privacy_mask", "Privacy and sharing", "Black out privacy zones", "switch", _sup("privacy_mask"),
            lambda h, c: h.privacy_mask_enabled(c), lambda h, c, v: h.set_privacy_mask(c, v),
            hint="Draw the zones in the Reolink app. They are also blacked out in recordings."),
    Control("osd_time", "Overlay", "Date and time", "select", _osd_sup, lambda h, c: _osd(h, c, "osdTime"),
            lambda h, c, v: h.set_osd(c, datePos=v), options=_osd_options),
    Control("osd_name", "Overlay", "Camera name", "select", _osd_sup, lambda h, c: _osd(h, c, "osdChannel"),
            lambda h, c, v: h.set_osd(c, namePos=v), options=_osd_options),
    Control("osd_24h", "Overlay", "24-hour clock", "switch", _time_sup, lambda h, c: h._time_settings["Time"].get("hourFmt") == 0,
            lambda h, c, v: h.set_time(hours24=v)),
    Control("osd_date", "Overlay", "Date format", "select", _time_sup, lambda h, c: h._time_settings["Time"].get("timeFmt"),
            lambda h, c, v: h.set_time(dateFmt=v), options=lambda h, c: [{"value": v, "label": l} for v, l in _DATE_FMT]),
    # Steht in der Oberfläche oben im Reiter SD-Karte.
    Control("sd_recording", "SD card", "Also record to SD card", "switch", _sup("recording"),
            lambda h, c: h.recording_enabled(c), lambda h, c, v: h.set_recording(c, v)),
    Control("cloud_push", "Privacy and sharing", "Push via Reolink cloud", "switch", _sup("push"), lambda h, c: h.push_enabled(c),
            lambda h, c, v: h.set_push(c, v), hint="Not needed, Ophanim sends its own notifications."),
    Control("cam_email", "Privacy and sharing", "Email from the camera", "switch", _sup("email"), lambda h, c: h.email_enabled(c),
            lambda h, c, v: h.set_email(c, v)),
    Control("cam_ftp", "Privacy and sharing", "FTP upload from the camera", "switch", _sup("ftp"), lambda h, c: h.ftp_enabled(c),
            lambda h, c, v: h.set_ftp(c, v)),
]

# Damit ließe sich verhindern, dass überhaupt etwas aufgezeichnet wird: Privatmodus, SD-Aufnahme, Stream-Einstellungen,
# die die Aufnahme abbrechen oder unbrauchbar machen, und die Erkennung der Kamera, von der Ereignisaufnahmen abhängen.
# Dazu alles, was das Bild schwarz oder unbrauchbar macht: Privatzonen, Helligkeit, Kontrast, Infrarot, Tag/Nacht, Belichtung.
# Das schaltet wie die entsprechenden Felder der Kamera (api/cameras.py, ADMIN_FIELDS) nur ein Administrator.
ADMIN_CONTROLS = {"privacy_mode", "sd_recording", "encoding", "bitrate_main", "fps_main", "bitrate_sub", "fps_sub", "md_sensitivity",
                  "privacy_mask", "brightness", "contrast", "ir", "day_night", "exposure", "orientation"}
_ADMIN_CONTROL_PREFIXES = ("ai_sens:", "ai_delay:")


def admin_control(key: str) -> bool:
    return key in ADMIN_CONTROLS or key.startswith(_ADMIN_CONTROL_PREFIXES)


_AI_NAMES = {"person": "People", "vehicle": "Vehicles", "animal": "Animals", "face": "Faces", "package": "Packages"}


def _ai_controls(h: Host, ch: int) -> list[Control]:
    out = []
    for t in h.ai_supported_types(ch):
        name = _(_AI_NAMES.get(AI_LABELS.get(t, ""), t))
        if h.supported(ch, "ai_sensitivity"):
            out.append(Control(f"ai_sens:{t}", "Camera AI", _("{name} sensitivity", name=name), "range", lambda *_: True,
                               lambda h, c, t=t: h.ai_sensitivity(c, t), lambda h, c, v, t=t: h.set_ai_sensitivity(c, v, t), 0, 100))
        if h.supported(ch, "ai_delay"):
            out.append(Control(f"ai_delay:{t}", "Camera AI", _("{name} delay", name=name), "range", lambda *_: True,
                               lambda h, c, t=t: h.ai_delay(c, t), lambda h, c, v, t=t: h.set_ai_delay(c, v, t), 0, 8, unit=" s"))
    return out


# Größte Antwort, die Ophanim von der HTTP-API einer Kamera liest (Standbilder, JSON). Ohne Grenze läse reolink_aio
# alles in den Speicher, was eine manipulierte Kamera schickt, bevor irgendeine Größenprüfung greift.
MAX_HTTP_BODY = 16 * 1024 * 1024


class _CappedResponse(aiohttp.ClientResponse):
    """Liest den Antwortinhalt stückweise und bricht ab, sobald er MAX_HTTP_BODY überschreitet.
    Downloads von der SD-Karte lesen reolink_aio und ffmpeg selbst stückweise, sie kommen hier nicht vorbei."""

    async def read(self) -> bytes:
        if self._body is None:
            if (self.content_length or 0) > MAX_HTTP_BODY:
                self.close()
                raise ReolinkError(_("The camera sent a response that is too large."))
            buf = bytearray()
            try:
                while chunk := await self.content.read(256 * 1024):
                    buf += chunk
                    if len(buf) > MAX_HTTP_BODY:
                        raise ReolinkError(_("The camera sent a response that is too large."))
            except BaseException:
                self.close()
                raise
            self._body = bytes(buf)
        return await super().read()


# Größte Nachricht, die Ophanim über Baichuan (Port 9000) annimmt. reolink_aio glaubt der Länge im Kopf jeder Nachricht
# (bis 4 GB) und hängt bis dahin alles an einen Puffer an, auf der Ereignisschleife des ganzen Servers. Eine manipulierte
# Kamera könnte so Speicher und Rechenzeit aufzehren. Echte Nachrichten sind klein: Befehle und Antworten sind XML von
# wenigen KB, Aufnahmen von der SD-Karte kommen als Folge vieler Nachrichten mit je einem Stück des Datenstroms. Selbst
# ein ganzes Schlüsselbild einer 4K-Kamera (1 bis 3 MB) passt mit Abstand hinein, deshalb 8 MB statt knapper 4 MB.
MAX_BAICHUAN_MESSAGE = 8 * 1024 * 1024
_BC_MAGIC = bytes.fromhex(HEADER_MAGIC)
_bc_warned: set[str] = set()


def _cap_baichuan() -> None:
    """Begrenzt den Empfangspuffer von reolink_aio. Wird beim Laden einmal eingesetzt und gilt für TCP und UDP."""
    orig = BaichuanBaseClientProtocol.bc_data_received
    if getattr(orig, "_ophanim_capped", False):
        return

    def bc_data_received(self, data: bytes) -> None:
        fresh = data[:4] == _BC_MAGIC  # eine neue Nachricht ersetzt bei reolink_aio den Puffer
        size = len(data) if fresh else len(self._data) + len(data)
        head = data[:12] if fresh else (self._data[:12] + data[:12])[:12]
        announced = int.from_bytes(head[8:12], "little") if len(head) >= 12 and head[:4] == _BC_MAGIC else 0
        if size <= MAX_BAICHUAN_MESSAGE and announced <= MAX_BAICHUAN_MESSAGE:
            orig(self, data)
            return
        self._data = b""
        if self._host not in _bc_warned:
            _bc_warned.add(self._host)
            log.warning("Camera %s announced or sent a Baichuan message over %d MB, connection closed", self._host, MAX_BAICHUAN_MESSAGE >> 20)
        # Wartende Anfragen bekommen über connection_lost einen Fehler, reolink_aio verbindet sich später neu.
        if self._transport is not None:
            self._transport.close()

    bc_data_received._ophanim_capped = True  # type: ignore[attr-defined]
    BaichuanBaseClientProtocol.bc_data_received = bc_data_received  # type: ignore[method-assign]


# UDP hat in reolink_aio eigene Puffer vor dem obigen: Stücke einer Nachricht werden bis zur angekündigten Länge
# aneinandergehängt, Pakete außer der Reihe ohne Grenze aufbewahrt. Der UDP-Socket ist nicht verbunden und nähme
# Pakete von jedem Gerät im Netz an. Echte Pakete sind kleiner als ein Ethernet-Rahmen, 1 MB ist reichlich.
MAX_BAICHUAN_UDP = 1024 * 1024
# So viele Pakete außer der Reihe hebt Ophanim auf. Eine Kamera schickt nur wenige, bevor sie auf die Bestätigung wartet.
MAX_BAICHUAN_UDP_PENDING = 256
_UDP_MAGICS = {bytes.fromhex(m) for m in MAGICS_UDP}
_UDP_BC = bytes.fromhex(MAGIC_UDP_BC)


def _same_host(addr: str, host: str) -> bool:
    """Kommt das Paket von der Kamera? Ist die Kamera per Name eingetragen, lässt sich das hier nicht prüfen."""
    try:
        a, h = ipaddress.ip_address(addr.split("%")[0]), ipaddress.ip_address(host.strip("[]").split("%")[0])
    except ValueError:
        return True
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a == h


def _cap_baichuan_udp() -> None:
    orig = BaichuanUdpClientProtocol.datagram_received
    if getattr(orig, "_ophanim_capped", False):
        return

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        if not _same_host(str(addr[0]), self._host):
            return  # fremdes Gerät
        fresh = data[:4] in _UDP_MAGICS  # eine neue Nachricht ersetzt bei reolink_aio den Puffer
        size = len(data) if fresh else len(self._udp_data) + len(data)
        head = data[:20] if fresh else (self._udp_data[:20] + data[:20])[:20]
        announced = int.from_bytes(head[16:20], "little") if len(head) >= 20 and head[:4] == _UDP_BC else 0
        if size > MAX_BAICHUAN_UDP or announced > MAX_BAICHUAN_UDP:
            self._udp_data = b""
            _drop(self, "UDP message over %d KB" % (MAX_BAICHUAN_UDP >> 10))
            return
        orig(self, data, addr)
        if len(self._seq_data) > MAX_BAICHUAN_UDP_PENDING:
            self._seq_data.clear()
            self._udp_data = b""
            _drop(self, "more than %d UDP packets out of order" % MAX_BAICHUAN_UDP_PENDING)

    datagram_received._ophanim_capped = True  # type: ignore[attr-defined]
    BaichuanUdpClientProtocol.datagram_received = datagram_received  # type: ignore[method-assign]


def _drop(proto, why: str) -> None:
    if proto._host not in _bc_warned:
        _bc_warned.add(proto._host)
        log.warning("Camera %s sent %s over Baichuan, connection closed", proto._host, why)
    if proto._transport is not None:
        proto._transport.close()


_cap_baichuan()
_cap_baichuan_udp()


def make_host(host: str, username: str, password: str) -> Host:
    timeout = 20
    client_timeout = aiohttp.ClientTimeout(total=timeout, connect=timeout, sock_connect=min(timeout, 10), sock_read=timeout)
    h = Host(host, username, password, timeout=timeout, aiohttp_get_session_callback=lambda: aiohttp.ClientSession(
        timeout=client_timeout, connector=aiohttp.TCPConnector(ssl=REOLINK_SSL), response_class=_CappedResponse))
    # Eigene Sitzung wie die von reolink_aio, nur mit Größengrenze. reolink_aio soll sie trotzdem selbst schließen.
    h._aiohttp_session_internall = True
    return h


async def test_connection(host: str, username: str, password: str, channel: int = 0) -> dict:
    """Meldet sich an und liest Modell, Fähigkeiten und Streams aus."""
    h = make_host(host, username, password)
    try:
        await asyncio.wait_for(h.get_host_data(), 45)
        if h.rtsp_enabled is False:
            # Neuere Firmware liefert die Kamera mit abgeschaltetem RTSP aus.
            with contextlib.suppress(ReolinkError):
                await h.set_net_port(enable_rtsp=True)
        return await host_info(h, channel)
    finally:
        with contextlib.suppress(Exception):
            await h.logout()


async def host_info(h: Host, ch: int) -> dict:
    info = {
        "model": h.camera_model(ch) or h.model, "name": h.camera_name(ch), "firmware": h.camera_sw_version(ch) or h.sw_version,
        "hardware": h.hardware_version, "mac": h.mac_address, "ai_types": h.ai_supported_types(ch),
        "ptz": h.supported(ch, "ptz"), "zoom": h.supported(ch, "zoom") or h.supported(ch, "zoom_basic"),
        "two_way_audio": h.supported(ch, "two_way_audio"), "siren": h.supported(ch, "siren_play"),
        "spotlight": h.supported(ch, "floodLight"), "auto_track": h.supported(ch, "auto_track"),
        "patrol": h.supported(ch, "ptz_patrol"), "guard": h.supported(ch, "ptz_guard"),
        "encoding": h.encoding(ch, "main"), "rtsp_port": h.rtsp_port if isinstance(h.rtsp_port, int) else 554, "is_nvr": h.is_nvr, "channels": h.channels,
    }
    paths = {}
    for s in ("main", "sub"):
        with contextlib.suppress(Exception):
            url = await asyncio.wait_for(h.get_rtsp_stream_source(ch, s, check=True), 12)
            if url:
                p = urlparse(url)
                path = p.path + (f"?{p.query}" if p.query else "")
                if valid_path(path):
                    paths[s] = path
    if paths:
        info["rtsp_paths"] = paths
    return info


class ReolinkLink:
    """Dauerverbindung zu einer Kamera: empfängt Ereignisse und führt Befehle aus."""

    def __init__(self, cam: Camera, on_signal: SignalFn, on_state: Callable[[int, bool, dict | None], None]):
        self.cam_id, self.ch, self.name = cam.id, cam.channel, cam.name
        self._host_args = (cam.host, cam.username, decrypt(cam.password))
        self.host: Host | None = None
        self.online = False
        self.error = ""
        self._signal, self._on_state = on_signal, on_state
        self._last: dict[str, bool] = {}
        self._lock = asyncio.Lock()
        self._synced = 0.0
        self._task = i18n.detached(self._run())

    async def stop(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task

    async def _run(self) -> None:
        delay = 5
        while True:
            h = make_host(*self._host_args)
            try:
                await asyncio.wait_for(h.get_host_data(), 60)
                await asyncio.wait_for(h.get_states(), 60)
                h.baichuan.register_callback(f"ophanim-{self.cam_id}", self._push)
                await h.baichuan.subscribe_events()
                self.host, self.online, self.error, delay = h, True, "", 5
                self._on_state(self.cam_id, True, await host_info(h, self.ch))
                log.info("%s: connected (%s, %s)", self.name, h.model, h.sw_version)
                await self._watch(h)
            except asyncio.CancelledError:
                await self._close(h)
                raise
            except Exception as e:
                self.error = h.hide_password(str(e)[:300]) or type(e).__name__
                log.warning("%s: %s", self.name, self.error)
            self.online, self.host = False, None
            self._clear()
            self._on_state(self.cam_id, False, None)
            await self._close(h)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 120)

    async def _close(self, h: Host) -> None:
        with contextlib.suppress(Exception):
            h.baichuan.unregister_callback(f"ophanim-{self.cam_id}")
            await asyncio.wait_for(h.baichuan.unsubscribe_events(), 5)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(h.logout(), 5)

    async def _watch(self, h: Host) -> None:
        failures = 0
        loop = asyncio.get_running_loop()
        while True:
            # Kein NTP ohne Internet: Uhrzeit der Kamera einmal täglich vom Server stellen.
            if loop.time() - self._synced > 86400 or not self._synced:
                self._synced = loop.time()
                with contextlib.suppress(Exception):
                    await h.baichuan.synchronize_time()
            for _i in range(20):
                await asyncio.sleep(3)
                if not h.baichuan.events_active and not h.baichuan.session_active:
                    break
                if not h.baichuan.events_active:
                    # Rückfallebene: Zustände abfragen, wenn keine Push-Meldungen kommen.
                    with contextlib.suppress(ReolinkError):
                        await h.get_all_motion_states(self.ch)
                        self._push()
            try:
                async with self._lock:
                    await asyncio.wait_for(h.get_states(), 45)
                    await h.baichuan.check_subscribe_events()
                failures = 0
            except (ReolinkError, TimeoutError) as e:
                failures += 1
                if failures >= 2:
                    raise RuntimeError(_("The camera is not responding: {error}", error=e)) from e

    def _flags(self, h: Host) -> dict[str, bool]:
        flags = {"motion": bool(h.motion_detected(self.ch))}
        for t in h.ai_supported_types(self.ch):
            if label := AI_LABELS.get(t):
                flags[label] = flags.get(label, False) or bool(h.ai_detected(self.ch, t))
        with contextlib.suppress(Exception):
            for st in h.baichuan.smart_type_list(self.ch):
                if label := SMART_LABELS.get(st):
                    for loc in h.baichuan.smart_location_list(self.ch, st):
                        flags[label] = flags.get(label, False) or bool(h.baichuan.smart_ai_state(self.ch, st, loc))
        if h.is_doorbell(self.ch):
            flags["visitor"] = bool(h.visitor_detected(self.ch))
        return flags

    def _push(self) -> None:
        if not self.host:
            return
        for label, on in self._flags(self.host).items():
            if on != self._last.get(label, False):
                self._last[label] = on
                self._signal(self.cam_id, label, on)

    def _clear(self) -> None:
        for label, on in self._last.items():
            if on:
                self._signal(self.cam_id, label, False)
        self._last = {}

    def _require(self) -> Host:
        if not self.host:
            raise ReolinkError(_("The camera cannot be reached right now."))
        return self.host

    # ---------------- Befehle

    async def ptz(self, move: str, speed: int | None = None) -> None:
        h = self._require()
        kw = {"speed": speed} if speed and move != "stop" and h.supported(self.ch, "ptz_speed") else {}
        await h.set_ptz_command(self.ch, command=PTZ_MOVES[move], **kw)

    async def goto_preset(self, preset_id: int) -> None:
        await self._require().set_ptz_command(self.ch, preset=preset_id)

    async def save_preset(self, preset_id: int, name: str) -> None:
        h = self._require()
        await h.send_setting([{"cmd": "SetPtzPreset", "action": 0,
                               "param": {"PtzPreset": {"channel": self.ch, "enable": 1, "id": preset_id, "name": name}}}])
        with contextlib.suppress(ReolinkError):
            await h.get_states()

    async def delete_preset(self, preset_id: int) -> None:
        h = self._require()
        await h.send_setting([{"cmd": "SetPtzPreset", "action": 0, "param": {"PtzPreset": {"channel": self.ch, "enable": 0, "id": preset_id}}}])

    async def patrol(self, on: bool) -> None:
        await self._require().ctrl_ptz_patrol(self.ch, on)

    async def guard(self, command: str) -> None:
        await self._require().set_ptz_guard(self.ch, command="setPos" if command == "set" else "toPos")

    async def calibrate(self) -> None:
        await self._require().ptz_callibrate(self.ch)

    async def siren(self, on: bool, seconds: int | None = None) -> None:
        # Die Kamera zählt in Wiederholungen von rund fünf Sekunden.
        await self._require().set_siren(self.ch, on, max(1, seconds // 5) if seconds else None)

    async def spotlight(self, on: bool) -> None:
        # Zuerst nur ein- oder ausschalten, wie die Reolink-App. set_spotlight stellt zusätzlich Zeitplan und Modus 3 ein,
        # das lehnen manche Kameras ab (E1 Outdoor Pro: SetWhiteLed -13, "set config failed").
        h = self._require()
        try:
            await h.set_whiteled(self.ch, state=on)
        except ReolinkError as e:
            log.info("Spotlight: switching alone was refused (%s), trying with schedule and mode", e)
            await h.set_spotlight(self.ch, on)

    async def reboot(self) -> None:
        await self._require().reboot(self.ch)

    async def snapshot(self) -> bytes | None:
        if not self.host:
            return None
        with contextlib.suppress(Exception):
            return await asyncio.wait_for(self.host.get_snapshot(self.ch, "main"), 12)
        return None

    def live_state(self) -> dict:
        h = self.host
        if not h:
            return {"online": False, "error": self.error}
        ch = self.ch
        out: dict[str, Any] = {"online": True, "flags": self._last}
        with contextlib.suppress(Exception):
            out["presets"] = [{"id": i, "name": n} for n, i in h.ptz_presets(ch).items()] if h.supported(ch, "ptz_presets") else []
            out["spotlight_on"] = h.whiteled_state(ch) if h.supported(ch, "floodLight") else None
            out["auto_track"] = h.auto_track_enabled(ch) if h.supported(ch, "auto_track") else None
            out["wifi_signal"] = h.wifi_signal(ch)
            out["siren_on"] = h.baichuan.siren_state(ch)
            out["pan"], out["tilt"] = h.ptz_pan_position(ch), h.ptz_tilt_position(ch)
        return out

    def controls(self) -> list[dict]:
        h = self._require()
        out = []
        for c in [*CONTROLS, *_ai_controls(h, self.ch)]:
            try:
                if not c.supported(h, self.ch):
                    continue
                # Beschriftungen stehen englisch in CONTROLS und werden erst hier übersetzt.
                item = {"key": c.key, "section": _(c.section), "group": _slug(c.section), "label": _(c.label), "kind": c.kind, "value": c.get(h, self.ch),
                        "hint": _(c.hint) if c.hint else "", "admin": admin_control(c.key)}
                if c.kind == "range":
                    item |= {"min": c.lo, "max": c.hi, "unit": c.unit}
                if c.options:
                    item["options"] = c.options(h, self.ch)
                    if not item["options"]:
                        continue
                out.append(item)
            except Exception as e:  # Eine unlesbare Einstellung darf die anderen nicht verstecken.
                log.debug("Setting %s not readable: %s", c.key, e)
        return out

    async def set_control(self, key: str, value: Any) -> None:
        h = self._require()
        c = next((x for x in [*CONTROLS, *_ai_controls(h, self.ch)] if x.key == key), None)
        if not c or not c.supported(h, self.ch):
            raise ReolinkError(_("The camera does not support this setting."))
        if c.kind == "switch":
            value = bool(value)
        elif c.kind == "range":
            value = int(value)
            if not c.lo <= value <= c.hi:
                raise ReolinkError(_("The value must be between {min} and {max}.", min=c.lo, max=c.hi))
        elif value not in [o["value"] for o in c.options(h, self.ch)]:
            raise ReolinkError(_("The camera does not support this value."))
        await c.set(h, self.ch, value)

    # ---------------- SD-Karte

    async def sd_files(self, start: float, end: float, stream: str = "sub") -> list[dict]:
        h = self._require()
        tz = h.timezone()
        s, e = (datetime.fromtimestamp(x, tz).replace(tzinfo=None) for x in (start, end))
        _, files = await h.request_vod_files(self.ch, s, e, stream=stream)
        out = []
        for f in files:
            trig = []
            with contextlib.suppress(Exception):
                trig = [t.name.lower() for t in type(f.triggers) if t in f.triggers and t.name not in ("NONE", "TIMER")]
            out.append({"start": f.start_time.timestamp(), "end": f.end_time.timestamp(), "size": f.size, "triggers": trig})
        return sorted(out, key=lambda x: x["start"])

    async def sd_stream(self, start: float, end: float, stream: str) -> AsyncIterator[bytes]:
        h = self._require()
        tz = h.timezone()
        s, e = (datetime.fromtimestamp(x, tz).replace(tzinfo=None) for x in (start, end))
        async for chunk in h.baichuan.stream_mp4(self.ch, s, e, stream, settings.ffmpeg_bin):
            yield chunk


__all__ = ["ReolinkLink", "ReolinkError", "test_connection"]


def _code(e: Exception) -> int | None:
    """Antwortcode der Kamera (rspCode), etwa -12. reolink_aio legt ihn nicht immer am Fehler ab, dann steht er im Text."""
    code = getattr(e, "rspCode", None)
    if isinstance(code, int):
        return code
    m = re.search(r"response code (-\d+)", str(e))
    return int(m.group(1)) if m else None


def refusal(e: Exception) -> str:
    """Übersetzt die Fehlercodes der Kamera in einen Satz, mit dem man etwas anfangen kann.
    Der Originaltext landet im Log, damit man sieht, was die Kamera wirklich gesagt hat."""
    text = str(e)
    code = _code(e)
    log.warning("Camera refused (%s, code %s): %s", type(e).__name__, code, text[:300])
    if "locked" in text.lower():
        return _("The camera has locked the sign-in for a while after too many wrong passwords. "
                 "Check whether another device (Reolink app, an old server) still uses an old password.")
    if isinstance(e, CredentialsInvalidError):
        return _("The camera rejected the sign-in. Check the username and password under Camera, General.")
    if isinstance(e, LoginPrivacyModeError):
        return _("Privacy mode is on in the camera. Turn it off to control the camera.")
    if code == -5 or "max session" in text.lower():
        return _("The camera has too many open connections. Close the Reolink app or other programs that are connected to it, then try again.")
    if code == -26 or "ability error" in text:
        return _("The camera account Ophanim signs in with is not allowed to do this. Make it an administrator in the camera.")
    if code == -9 or isinstance(e, NotSupportedError) or "not support" in text.lower():
        return _("This camera does not support this function.")
    if code in (-12, -13, -17):
        return _("The camera could not apply this right now. Try again in a moment.")
    if isinstance(e, ReolinkTimeoutError):
        return _("The camera did not respond in time.")
    if isinstance(e, LoginError):
        return _("The connection to the camera was lost. Ophanim reconnects by itself; try again in a moment.")
    return _("The camera refused ({reason}).", reason=text[:120])
