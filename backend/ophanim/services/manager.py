"""Hält alle Dienste zusammen und gleicht sie mit der Kamerakonfiguration ab."""

import asyncio
import logging
import time

from sqlalchemy import select

from .. import appsettings, i18n
from ..config import settings
from ..db import now, session
from ..models import Camera
from . import privacy, retention
from .bus import bus
from .detector import DetectorService
from .events import EventManager
from .export import ExportWorker
from .faces import engine as faces
from .go2rtc import Go2rtc
from .media import image_size
from .notify import AlarmEngine
from .recorder import Recorder
from .reolink import ReolinkLink

log = logging.getLogger("ophanim.manager")
OFFLINE_AFTER = 45


class Manager:
    def __init__(self):
        self.go2rtc = Go2rtc()
        # Eigene Instanz nur für Durchsagen und nur, wenn sie eingeschaltet sind. Siehe go2rtc.py.
        self.talk = Go2rtc(talk=True) if settings.talk_enabled else None
        self.detector = DetectorService()
        self.events = EventManager()
        self.exports = ExportWorker()
        self.alarms = AlarmEngine()
        self.links: dict[int, ReolinkLink] = {}
        self.recorders: dict[int, list[Recorder]] = {}
        self.relays: dict[int, list[privacy.Relay]] = {}
        self._fps_lowered: set[int] = set()
        self._detect_jobs: dict[int, asyncio.Task] = {}
        self._down_since: dict[int, float] = {}
        self._reported: set[int] = set()
        self._labels: dict[int, set[str]] = {}
        self._motion: dict[int, bool] = {}
        self._tasks: list[asyncio.Task] = []
        self._locks: dict[int, asyncio.Lock] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self.started_at = time.time()

    # ---------------- Lebenszyklus

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        bus.attach(self._loop)
        self.events.on_start = self.alarms.handle
        self.events.grab = self.snapshot
        self.events.faces_wanted = self._faces_wanted
        self.events.recognize = self._recognize
        self.events.on_recognized = self.alarms.recognized
        self.alarms.link = self.links.get
        if settings.no_services:
            return
        await asyncio.to_thread(self.detector.model.load)
        await asyncio.to_thread(faces.load)
        self.events.start()
        self.exports.start()
        with session() as db:
            cams = list(db.scalars(select(Camera).where(Camera.enabled.is_(True))))
        for cam in cams:
            self._shield(cam)
        await self.go2rtc.start(cams)
        if self.talk:
            await self.talk.start(cams)
        for cam in cams:
            await self.apply(cam.id)
        from . import ops

        ops.start_watchdog()
        self._tasks = [asyncio.create_task(retention.loop()), asyncio.create_task(self._watch()),
                       asyncio.create_task(ops.heartbeat()), asyncio.create_task(ops.loop(self))]

    async def stop(self) -> None:
        for t in [*self._tasks, *self._detect_jobs.values()]:
            t.cancel()
        self.detector.stop()
        ids = {*self.recorders, *self.links, *self.relays}
        await asyncio.gather(*(self._stop_camera(cid) for cid in ids), return_exceptions=True)
        if not settings.no_services:
            await self.events.stop()
            await self.exports.stop()
            await self.go2rtc.stop()
            if self.talk:
                await self.talk.stop()

    async def apply(self, cam_id: int) -> None:
        """Dienste einer Kamera nach einer Änderung neu aufsetzen."""
        if settings.no_services:
            return
        async with self._locks.setdefault(cam_id, asyncio.Lock()):
            await self._stop_camera(cam_id)
            with session() as db:
                cam = db.get(Camera, cam_id)
            if not cam or not cam.enabled:
                privacy.shields.pop(cam_id, None)
                await self.go2rtc.remove(cam_id)
                if self.talk:
                    await self.talk.remove(cam_id)
                return
            self._labels[cam_id] = set(cam.detect_labels or [])
            self._motion[cam_id] = cam.detect_motion_events
            shielded = self._shield(cam)
            try:
                await self.go2rtc.apply(cam)
                if self.talk:
                    await self.talk.apply(cam)
            except Exception as e:
                log.error("%s: stream could not be set up: %s", cam.name, type(e).__name__)
            if cam.kind == "reolink":
                self.links[cam_id] = ReolinkLink(cam, self._camera_signal, self._camera_state)
            if shielded:
                # Ton nur, wenn er aufgenommen werden soll, und nur im Hauptstream. Ist das Mikrofon aus, schickt manche Kamera
                # eine leere Tonspur. Mit ihr wartete ffmpeg auf Tonpakete und der Browser auf Ton, und HD blieb bei
                # „Connecting“ stehen.
                self.relays[cam_id] = [privacy.Relay(cam_id, q, self.go2rtc.raw_url(cam_id, q), self.go2rtc.publish_url(cam_id, q),
                                                     q == "main" and cam.record_audio, full_res=q == "main" and cam.privacy_full_res)
                                       for q in ("main", "sub")]
                for r in self.relays[cam_id]:
                    r.on_slow = self._privacy_slow
                    r.start()
            if cam.record_mode != "off":
                recs = [Recorder(cam, "main", self.go2rtc.rtsp_url(cam_id, "main", cam.record_audio))]
                # Ohne eigenen Nebenstream wäre die zweite Aufnahme nur eine Kopie.
                if cam.record_sub and (cam.kind == "reolink" or cam.sub_url):
                    recs.append(Recorder(cam, "sub", self.go2rtc.rtsp_url(cam_id, "sub", cam.record_audio)))
                self.recorders[cam_id] = recs
            # Mit Privatzone läuft die Erkennung auch ohne Server-KI für Ereignisse: Nur sie gibt Personen im Raum frei.
            if cam.detect_server or shielded:
                self._detect_jobs[cam_id] = i18n.detached(self._start_detector(cam))

    def _privacy_slow(self, cam_id: int) -> None:
        """Aus dem Relay-Thread: Der Server dekodiert den Hauptstream nicht schnell genug."""
        self._loop.call_soon_threadsafe(lambda: i18n.detached(self._lower_camera_fps(cam_id)))

    async def _lower_camera_fps(self, cam_id: int) -> None:
        """Bildrate des Hauptstreams auf höchstens privacy.MAX_FPS senken. Mehr Bilder verwendet das Weichzeichnen ohnehin
        nicht, sie kosten nur Rechenzeit beim Dekodieren. Einmal je Kamera und Programmstart, und es steht im Protokoll."""
        from .. import audit

        link = self.links.get(cam_id)
        if not link or not link.online or cam_id in self._fps_lowered:
            return
        self._fps_lowered.add(cam_id)
        try:
            ctl = next((c for c in link.controls() if c["key"] == "fps_main"), None)
            if not ctl or not isinstance(ctl.get("value"), int | float):
                return
            target = max((o["value"] for o in ctl.get("options", []) if isinstance(o["value"], int | float) and o["value"] <= privacy.MAX_FPS),
                         default=None)
            if target is None or ctl["value"] <= target:
                return
            await link.set_control("fps_main", target)
        except Exception as e:  # Kamera gerade nicht erreichbar: der Hinweis im Gesundheitscheck bleibt
            log.warning("Camera %s: main stream frame rate could not be lowered: %s", cam_id, type(e).__name__)
            return
        with session() as db:
            cam = db.get(Camera, cam_id)
            name = cam.name if cam else str(cam_id)
        log.warning("%s: the server cannot decode the main stream fast enough for the privacy zone, frame rate lowered from %s to %s",
                    name, ctl["value"], target)
        await asyncio.to_thread(audit.log, "system", "", "camera_setting", name, f"fps_main={target} (privacy zone, was {ctl['value']})")
        # Die Kamera baut ihren Strom neu auf. Danach das Weichzeichnen neu starten, mit der neuen Bildrate und voller Stufe.
        await asyncio.sleep(8)
        await self.apply(cam_id)

    def _shield(self, cam: Camera) -> bool:
        from .privacy_track import remove_map

        zones = privacy.zones_of(cam) if cam.enabled else []
        for q in ("main", "sub"):
            privacy.levels.pop((cam.id, q), None)  # nach dem Speichern wieder mit voller Qualität versuchen
        if zones:
            # Kameras, die schwenken oder zoomen können, bekommen eine mitwandernde Zone. Weiß Ophanim es noch nicht
            # (Reolink vor der ersten Verbindung), sicherheitshalber auch.
            info = cam.info or {}
            track = bool(info.get("ptz") or info.get("zoom")) or (cam.kind == "reolink" and "ptz" not in info)
            privacy.shields[cam.id] = privacy.Shield(zones, cam.id, track)
        else:
            privacy.shields.pop(cam.id, None)
            if cam.enabled:
                remove_map(cam.id)
        return bool(zones)

    async def _stop_camera(self, cam_id: int) -> None:
        if job := self._detect_jobs.pop(cam_id, None):
            job.cancel()
        self.detector.stop_camera(cam_id)
        for r in self.relays.pop(cam_id, []):
            r.stop()
        for r in self.recorders.pop(cam_id, []):
            await r.stop()
        if link := self.links.pop(cam_id, None):
            await link.stop()

    async def remove(self, cam_id: int) -> None:
        await self._stop_camera(cam_id)
        privacy.shields.pop(cam_id, None)
        from .privacy_track import remove_map

        remove_map(cam_id)
        if not settings.no_services:
            await self.go2rtc.remove(cam_id)
            if self.talk:
                await self.talk.remove(cam_id)
        for d in (self._down_since, self._labels, self._motion):
            d.pop(cam_id, None)
        self._reported.discard(cam_id)

    async def _start_detector(self, cam: Camera) -> None:
        from .media import probe

        # Mit Privatzone sieht die Erkennung das Original, sonst könnte sie niemanden vor dem Fenster freigeben.
        shield = privacy.shield(cam.id)
        url = self.go2rtc.raw_url(cam.id, "sub") + "?video" if shield else self.go2rtc.rtsp_url(cam.id, "sub")
        while True:
            info = await probe(url)
            if info:
                self.detector.start_camera(cam, url, info["width"], info["height"], self._server_detection, shield)
                return
            await asyncio.sleep(15)

    # ---------------- Meldungen

    def _server_detection(self, cam_id, label, score, box, zone, frame) -> None:
        # Das Ereignisbild kommt aus dem Original der Erkennung und wird hier, noch im Erkennungs-Thread, weichgezeichnet.
        if frame is not None and (s := privacy.shield(cam_id)):
            frame = s.apply(frame.copy())
        self._loop.call_soon_threadsafe(self.events.detection, cam_id, label, score, box, zone, frame)

    def _faces_wanted(self, cam_id: int) -> bool:
        if not faces.available or not appsettings.get("faces_enabled"):
            return False
        with session() as db:
            cam = db.get(Camera, cam_id)
            return bool(cam and cam.face_recognition)

    async def _recognize(self, cam_id: int, box):
        """Volles Standbild holen und darin nach bekannten Gesichtern suchen. Der Nebenstream wäre für Gesichter zu klein."""
        data = None
        link = self.links.get(cam_id)
        if link and link.online and (raw := await link.snapshot()) and len(raw) < 15 * 1024 * 1024 and (info := image_size(raw)) and info[0] == "jpeg":
            data = raw
        if not data:
            data = await self.go2rtc.frame(cam_id, "main")
        if not data:
            return None
        from .media import decode_untrusted

        img = await decode_untrusted(data)
        if img is None:
            return None
        if s := privacy.shield(cam_id):
            # Gesichter hinter der Scheibe werden nicht erkannt. Frei bleibt nur der Rahmen der Person im Raum.
            if not box:
                return None
            img = await asyncio.to_thread(s.apply, img, [box])
        return await asyncio.to_thread(faces.identify, img, box)

    def _camera_signal(self, cam_id: int, label: str, on: bool) -> None:
        with session() as db:
            cam = db.get(Camera, cam_id)
        if not cam or (on and not cam.detect_camera):
            return
        if on and label == "motion" and not cam.detect_motion_events:
            return
        if on and label in ("person", "vehicle", "animal") and label not in (cam.detect_labels or []):
            return
        self.events.camera_signal(cam_id, label, on)

    def _camera_state(self, cam_id: int, online: bool, info: dict | None) -> None:
        if info:
            with session() as db:
                cam = db.get(Camera, cam_id)
                if cam:
                    keep = {k: v for k, v in (cam.info or {}).items() if k not in info}
                    cam.info = {**keep, **info}
        bus.publish({"type": "camera", "camera_id": cam_id, "online": self.is_online(cam_id)})

    # ---------------- Zustand

    def is_online(self, cam_id: int) -> bool:
        recs = self.recorders.get(cam_id, [])
        if any(r.state == "recording" and now() - r.last_segment < 120 for r in recs):
            return True
        if (d := self.detector.cams.get(cam_id)) and now() - d.last_frame < 15:
            return True
        link = self.links.get(cam_id)
        return bool(link and link.online)

    def camera_status(self, cam_id: int) -> dict:
        link = self.links.get(cam_id)
        d = self.detector.cams.get(cam_id)
        return {
            "online": self.is_online(cam_id),
            "link": {"online": link.online, "error": link.error} if link else None,
            "recorders": [{"stream": r.stream, "state": r.state, "error": r.error, "last_segment": r.last_segment, "probe": r.probe}
                          for r in self.recorders.get(cam_id, [])],
            "detector": {"state": d.state, "fps": round(d.fps, 1), "motion": round(d.motion_level, 4)} if d else None,
            "privacy": [r.status() for r in self.relays.get(cam_id, [])] or None,
            "privacy_view": s.describe() if (s := privacy.shield(cam_id)) else None,
        }

    def status(self) -> dict[int, dict]:
        ids = {*self.recorders, *self.links, *self.detector.cams, *self.relays}
        return {cid: self.camera_status(cid) for cid in ids}

    async def snapshot(self, cam_id: int) -> bytes | None:
        """Aktuelles Standbild: zuerst von der Kamera, dann aus der Erkennung, zuletzt aus dem Stream.
        Bei einer Kamera mit Privatzone werden die ersten beiden weichgezeichnet, der Stream ist es schon."""
        link = self.links.get(cam_id)
        if link and link.online and (data := await link.snapshot()) and len(data) < 15 * 1024 * 1024 and (info := image_size(data)) and info[0] == "jpeg":
            if out := await privacy.blur_jpeg(cam_id, data):
                return out
        d = self.detector.cams.get(cam_id)
        if d and d.frame is not None and now() - d.last_frame < 5:
            import cv2

            s = privacy.shield(cam_id)
            frame = d.frame
            ok, jpg = await asyncio.to_thread(lambda: cv2.imencode(".jpg", s.apply(frame.copy()) if s else frame))
            if ok:
                return jpg.tobytes()
        return await self.go2rtc.frame(cam_id)

    async def _watch(self) -> None:
        """Meldet ausgefallene und wieder erreichbare Kameras."""
        await asyncio.sleep(OFFLINE_AFTER)
        while True:
            try:
                with session() as db:
                    ids = list(db.scalars(select(Camera.id).where(Camera.enabled.is_(True))))
                for cid in ids:
                    if self.is_online(cid):
                        self._down_since.pop(cid, None)
                        if cid in self._reported:
                            self._reported.discard(cid)
                            self.events.camera_signal(cid, "offline", False)
                            bus.publish({"type": "camera", "camera_id": cid, "online": True})
                    else:
                        since = self._down_since.setdefault(cid, now())
                        if now() - since > OFFLINE_AFTER and cid not in self._reported:
                            self._reported.add(cid)
                            self.events.camera_signal(cid, "offline", True)
                            bus.publish({"type": "camera", "camera_id": cid, "online": False})
            except Exception:
                log.exception("Camera watch")
            await asyncio.sleep(10)


manager = Manager()
