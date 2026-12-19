"""Prüft jeden Aufruf gegen die echten Signaturen von reolink_aio (ohne Kamera)."""

import asyncio
import logging
from unittest.mock import create_autospec

import pytest
import test_app  # noqa: F401  (setzt die Umgebung)
from reolink_aio.api import Host
from reolink_aio.baichuan import Baichuan
from reolink_aio.enums import SpotlightModeEnum

from ophanim.models import Camera
from ophanim.security import encrypt
from ophanim.services import reolink
from ophanim.services.reolink import CONTROLS, ReolinkLink, _ai_controls

# Diese Fähigkeiten legt die Bibliothek wirklich an, abgefragte Namen müssen darin vorkommen.
import pathlib
import re

import reolink_aio

SRC = "".join(p.read_text(encoding="utf-8") for p in pathlib.Path(reolink_aio.__file__).parent.rglob("*.py"))
KNOWN = set(re.findall(r'_add_capability(?:_once)?\(\s*f?"(\w+)"', SRC))


def host():
    h = create_autospec(Host, instance=True)
    h.baichuan = create_autospec(Baichuan, instance=True)
    h.supported.return_value = True
    h.baichuan.supported.return_value = True
    h.ai_supported_types.return_value = ["people", "vehicle", "dog_cat"]
    h.whiteled_mode_list.return_value = [e.name for e in SpotlightModeEnum]
    h.bit_rate_list.return_value = [4096, 5120]
    h.frame_rate_list.return_value = [10, 15]
    h.md_sensitivity.return_value = 20
    h.ptz_presets.return_value = {"Tor": 1}
    h.is_doorbell.return_value = False
    h.motion_detected.return_value = False
    h.ai_detected.return_value = False
    h.baichuan.smart_type_list.return_value = []
    h._osd_settings = {0: {"Osd": {"osdTime": {"enable": 1, "pos": "Upper Left"}, "osdChannel": {"enable": 0, "pos": "Lower Right"}}}}
    h._time_settings = {"Time": {"hourFmt": 1, "timeFmt": "DD/MM/YYYY"}}
    h._isp_settings = {0: {"rotation": 0, "mirroring": 0, "dayNight": "Auto"}}
    return h


@pytest.fixture
def link(monkeypatch):
    async def idle(self):
        await asyncio.sleep(3600)

    monkeypatch.setattr(ReolinkLink, "_run", idle)
    signals = []

    def make():
        cam = Camera(id=1, name="E1", host="10.0.0.5", channel=0, username="admin", password=encrypt("x"))
        ln = ReolinkLink(cam, lambda c, label, on: signals.append((label, on)), lambda *a: None)
        ln.host, ln.online = host(), True
        return ln

    make.signals = signals
    return make


def test_all_controls_readable_and_writable(link, caplog):
    caplog.set_level(logging.DEBUG, "ophanim.reolink")

    async def run():
        ln = link()
        items = ln.controls()
        assert len(items) == len(CONTROLS) + len(_ai_controls(ln.host, 0))
        for it in items:
            v = True if it["kind"] == "switch" else it["min"] if it["kind"] == "range" else it["options"][0]["value"]
            await ln.set_control(it["key"], v)
        with pytest.raises(reolink.ReolinkError):
            await ln.set_control("volume", 101)
        with pytest.raises(reolink.ReolinkError):
            await ln.set_control("gibtsnicht", 1)

    asyncio.run(run())
    assert not [r for r in caplog.records if "not readable" in r.message]


def test_commands(link):
    async def run():
        ln = link()
        for m in reolink.PTZ_MOVES:
            await ln.ptz(m, 20)
        await ln.goto_preset(1)
        await ln.save_preset(2, "Hof")
        await ln.delete_preset(2)
        for on in (True, False):
            await ln.patrol(on)
            await ln.siren(on, 10)
            await ln.spotlight(on)
        await ln.guard("set")
        await ln.guard("goto")
        await ln.calibrate()
        await ln.reboot()
        await ln.snapshot()
        st = ln.live_state()
        assert st["presets"] == [{"id": 1, "name": "Tor"}]
        assert (await reolink.host_info(ln.host, 0))["ptz"] is True

    asyncio.run(run())


def test_push_becomes_signal_only_on_change(link):
    async def run():
        ln = link()
        ln.host.ai_detected.side_effect = lambda ch, t: t == "people"
        ln._push()
        ln._push()
        ln.host.ai_detected.side_effect = lambda ch, t: False
        ln._push()

    asyncio.run(run())
    assert link.signals == [("person", True), ("person", False)]


def test_lost_connection_ends_open_detections(link):
    async def run():
        ln = link()
        ln.host.motion_detected.return_value = True
        ln._push()
        ln._clear()

    asyncio.run(run())
    assert link.signals == [("motion", True), ("motion", False)]


def test_capability_names_exist():
    src = pathlib.Path(reolink.__file__).read_text(encoding="utf-8")
    used = set(re.findall(r'supported\(\w+(?:\.\w+)?, "(\w+)"\)', src)) | set(re.findall(r'_b?sup\("(\w+)"\)', src))
    assert len(used) > 25
    assert not {u for u in used if u not in KNOWN and f'"{u}"' not in SRC}


def test_controls_speak_the_language_of_the_request(link):
    from ophanim import i18n

    async def run():
        ln = link()
        token = i18n.use("de")
        try:
            items = {it["key"]: it for it in ln.controls()}
        finally:
            i18n.reset(token)
        assert items["auto_track"]["section"] == "Verfolgung" and items["auto_track"]["label"] == "Auto-Tracking"
        assert items["ai_sens:people"]["label"] == "Empfindlichkeit für Personen"
        assert {"value": "Upper Left", "label": "Oben links"} in items["osd_time"]["options"]
        assert items["backlight"]["options"][1]["label"] == "Gegenlichtausgleich"
        en = {it["key"]: it for it in ln.controls()}
        assert en["auto_track"]["section"] == "Tracking" and en["ai_sens:people"]["label"] == "People sensitivity"
        # Die Oberfläche stellt diese Gruppen neben ihre Partner (Erkennung, SD-Karte, Aufnahme): Sprungmarken bleiben fest.
        assert en["ai_sens:people"]["group"] == "camera-ai" and items["ai_sens:people"]["group"] == "camera-ai"
        assert en["sd_recording"]["group"] == "sd-card" and en["audio"]["group"] == "sound"

    asyncio.run(run())
