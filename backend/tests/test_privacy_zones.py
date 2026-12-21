"""Privatzonen: Weichzeichnen, Freigabe für Personen im Raum, keine Wege am Weichzeichnen vorbei."""

import asyncio
import re
import subprocess
import time

import cv2
import numpy as np
import pytest
from test_app import Camera, add_cam, boss, clean, client, session  # noqa: F401

from ophanim.config import settings
from ophanim.models import Camera as CameraModel
from ophanim.services import go2rtc, privacy
from ophanim.services.detector import CameraDetector

# Fenster wie im Serverraum: Scheibe oben in der Mitte, darunter Wand und Heizkörper.
WINDOW = [(0.27, 0.10), (0.61, 0.10), (0.61, 0.56), (0.27, 0.56)]
ZONE = {"name": "Fenster", "mode": "privacy", "points": WINDOW, "labels": [], "dwell": 0}


def _cam(**kw) -> Camera:
    return CameraModel(id=7, name="Serverraum", kind="rtsp", enabled=True, zones=[ZONE], **kw)


def test_rule_inside_room_or_behind_the_glass():
    z = [WINDOW]
    # Im Raum vor dem Fenster: reicht weit unter das Fensterbrett.
    assert privacy.in_room((0.35, 0.25, 0.50, 0.95), z)
    # Draußen auf der Straße: klein und ganz in der Scheibe.
    assert not privacy.in_room((0.40, 0.40, 0.42, 0.48), z)
    # Draußen direkt an der Scheibe: die Wand verdeckt den Unterkörper, der Rahmen endet am Fensterbrett.
    assert not privacy.in_room((0.35, 0.20, 0.50, 0.56), z)
    # Knapp darunter reicht nicht, es braucht einen deutlichen Abstand.
    assert not privacy.in_room((0.35, 0.20, 0.50, 0.575), z)
    # Neben dem Fenster: ohnehin im Raum.
    assert privacy.in_room((0.70, 0.30, 0.80, 0.90), z)


def _frame(w=320, h=180) -> np.ndarray:
    rng = np.random.default_rng(1)
    return rng.integers(0, 255, (h, w, 3), np.uint8)


def _detail(img: np.ndarray, x1, y1, x2, y2) -> float:
    h, w = img.shape[:2]
    roi = img[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)].astype(np.float32)
    return float(np.abs(np.diff(roi, axis=1)).mean())


def test_zone_is_blurred_and_rest_untouched():
    s = privacy.Shield([WINDOW])
    raw = _frame()
    out = s.apply(raw.copy(), openings=[])
    assert _detail(out, 0.3, 0.15, 0.58, 0.5) < _detail(raw, 0.3, 0.15, 0.58, 0.5) / 4
    assert np.array_equal(out[150:, :], raw[150:, :])  # unter dem Fenster bleibt alles, wie es ist
    assert np.array_equal(out[:, 260:], raw[:, 260:])


def test_person_in_room_is_sharp_and_hold_expires():
    s = privacy.Shield([WINDOW])
    person = (0.38, 0.25, 0.48, 0.95)
    s.people([person], t=100.0)
    assert s.openings(t=100.5) and not s.openings(t=100.0 + privacy.HOLD + 0.1)
    raw = _frame()
    out = s.apply(raw.copy(), openings=[person])
    assert np.array_equal(out[60:100, 125:150], raw[60:100, 125:150])  # Oberkörper vor der Scheibe: scharf
    assert _detail(out, 0.28, 0.15, 0.32, 0.5) < _detail(raw, 0.28, 0.15, 0.32, 0.5) / 4  # daneben: weich


def test_window_beside_the_person_stays_blurred():
    """Wer draußen direkt neben der Person im Raum vorbeigeht, bleibt unscharf. Frei wird nur eine Ellipse um die Person."""
    s = privacy.Shield([WINDOW])
    raw = _frame()
    out = s.apply(raw.copy(), openings=[(0.38, 0.25, 0.48, 0.95)])
    assert _detail(out, 0.51, 0.2, 0.58, 0.5) < _detail(raw, 0.51, 0.2, 0.58, 0.5) / 4  # rechts neben der Person
    assert not np.array_equal(out[46:52, 122:126], raw[46:52, 122:126])  # Ecke neben dem Kopf


def test_moving_person_leaves_no_sharp_trail():
    s = privacy.Shield([WINDOW])
    s.people([(0.30, 0.25, 0.40, 0.95)], t=10.0)
    s.people([(0.33, 0.25, 0.43, 0.95)], t=10.2)
    assert len(s.openings(t=10.3)) == 1


def test_yuv_relay_frame_blurs_all_planes():
    s = privacy.Shield([WINDOW])
    w, h = 320, 180
    frame = np.random.default_rng(2).integers(0, 255, w * h * 3 // 2, np.uint8)
    before = frame.copy()
    s.apply_yuv(frame, w, h, [])
    y0, y1 = before[:w * h].reshape(h, w), frame[:w * h].reshape(h, w)
    assert np.abs(np.diff(y1[30:90, 100:180].astype(int), axis=1)).mean() < np.abs(np.diff(y0[30:90, 100:180].astype(int), axis=1)).mean() / 4
    u0, u1 = before[w * h:w * h * 5 // 4].reshape(h // 2, w // 2), frame[w * h:w * h * 5 // 4].reshape(h // 2, w // 2)
    assert not np.array_equal(u0[15:45, 50:90], u1[15:45, 50:90])
    assert np.array_equal(y0[150:], y1[150:])


def test_go2rtc_never_serves_the_original_under_the_usual_names():
    cam = _cam(main_url=__import__("ophanim.security", fromlist=["x"]).encrypt("rtsp://user:pw@10.0.0.5/main"))
    g = go2rtc.Go2rtc()
    streams = g._streams_for(cam)
    assert streams["cam7_main"] == go2rtc.NOWHERE and streams["cam7_sub"] == go2rtc.NOWHERE
    assert streams["cam7_main_raw"].startswith("rtsp://user:pw@10.0.0.5")
    assert "raw" not in streams["cam7_h264"] and "ffmpeg" not in streams["cam7_h264"]  # schon H.264: durchreichen, nicht umrechnen
    assert streams["cam7_h264"].endswith("/cam7_main")
    # Die tote Quelle führt wirklich nirgends hin.
    assert go2rtc.NOWHERE.startswith("rtsp://127.0.0.1:1/")
    plain = CameraModel(id=8, name="Tor", kind="rtsp", enabled=True, zones=[{**ZONE, "mode": "ignore"}],
                        main_url=cam.main_url)
    assert set(g._streams_for(plain)) == {"cam8_main", "cam8_sub", "cam8_h264"}


@pytest.mark.parametrize("arrival, n, gap", [
    ("100+N/15+0.03*sin(N*2.3)", 200, 1 / 15),  # Bilder kommen mal früher, mal später an
    ("100+N/2", 100, 1 / 2),  # Kamera mit sehr langer Belichtung bei Nacht
    ("100+N/15-5*gte(N,100)", 200, 1 / 15),  # die Uhr des Servers wird um 5 s zurückgestellt
    ("100+if(lt(N,100),N/15,100/15+(N-100)/5)", 250, 1 / 5),  # Stufe gesenkt: 15 auf 5 Bilder pro Sekunde
])
def test_frame_times_are_even_and_never_run_backwards(arrival, n, gap):
    """Der Zeitglätter, mit echtem ffmpeg und vorgegebenen Ankunftszeiten."""
    r = subprocess.run([settings.ffmpeg_bin, "-hide_banner", "-f", "lavfi", "-i", f"color=s=16x16:r=1000:d={n / 1000},setpts='({arrival})/TB'",
                        "-vf", f"{privacy.smooth_pts(1 / 15)},settb=1/90000,showinfo", "-fps_mode", "passthrough", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=60)
    times = [float(x) for x in re.findall(r"pts_time:\s*(-?[\d.]+)", r.stderr)]
    assert len(times) == n
    steps = np.diff(times)
    assert steps.min() > 0  # rückwärts laufende Zeitstempel brächen den Strom ab
    settled = steps[len(steps) * 3 // 4:]
    assert abs(settled.mean() - gap) < 0.05 * gap and settled.std() < 0.1 * gap


def test_encoder_reads_only_from_the_pipe_and_writes_locally():
    args = privacy.encoder_args(2560, 1440, 20, "rtsp://127.0.0.1:8554/cam7_main", ("rtsp://127.0.0.1:8554/cam7_main_raw?audio", "aac"))
    assert args[args.index("-i") + 1] == "pipe:0"
    assert args[-1] == "rtsp://127.0.0.1:8554/cam7_main"
    assert "-g" in args and args[args.index("-g") + 1] == "60"  # höchstens 15 Bilder pro Sekunde, alle 4 s ein Schlüsselbild
    assert "deblock=0,0" in args[args.index("-x264-params") + 1]  # gegen das Pumpen am Schlüsselbild
    assert args[args.index("-preset") + 1] == "ultrafast"  # ab 1080p die schnellste Stufe
    small = privacy.encoder_args(640, 360, 15, "rtsp://x/y", None)
    assert small[small.index("-preset") + 1] == "veryfast"  # Nebenstream: bessere Qualität, kostet kaum etwas
    big = privacy.encoder_args(3840, 2160, 25, "rtsp://x/y", None)
    assert int(big[big.index("-maxrate") + 1]) <= 10_000_000  # 4K füllt die Platte nicht
    assert int(small[small.index("-maxrate") + 1]) >= 1_500_000  # Nebenstream nicht verhungern lassen
    assert small[small.index("-crf") + 1] < args[args.index("-crf") + 1]  # Nebenstream: bessere Qualitätsstufe
    assert args[args.index("-vf") + 1].startswith("setpts=")  # Zeitstempel geglättet
    assert big[big.index("-preset") + 1] == "ultrafast"  # 4K: schnellste Stufe, sonst kommt der Server nicht hinterher
    assert privacy.encoder_args(640, 360, 15, "rtsp://x/y", None).count("-i") == 1


def test_camera_snapshot_is_blurred():
    privacy.shields[7] = privacy.Shield([WINDOW])
    try:
        ok, jpg = cv2.imencode(".jpg", _frame(640, 360))
        out = asyncio.run(privacy.blur_jpeg(7, jpg.tobytes()))
        img = cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)
        raw = cv2.imdecode(np.frombuffer(jpg.tobytes(), np.uint8), cv2.IMREAD_COLOR)
        assert _detail(img, 0.3, 0.15, 0.58, 0.5) < _detail(raw, 0.3, 0.15, 0.58, 0.5) / 4
        # Unlesbares gibt es nicht ungefiltert zurück.
        assert asyncio.run(privacy.blur_jpeg(7, b"kein bild")) is None
    finally:
        privacy.shields.pop(7, None)
    assert asyncio.run(privacy.blur_jpeg(7, b"egal")) == b"egal"  # ohne Zone unverändert


def _detector(**kw) -> CameraDetector:
    cam = _cam(detect_labels=["person"], detect_threshold=0.5, detect_motion_events=False, motion_sensitivity=50, detect_server=True, **kw)
    reports = []
    shield = privacy.Shield(privacy.zones_of(cam))
    d = CameraDetector(cam, "rtsp://127.0.0.1/cam7_sub_raw", 640, 360, None, lambda *a: reports.append(a), shield)
    d.reports = reports
    return d


def test_detector_frees_people_in_room_and_ignores_people_outside():
    d = _detector()
    size = np.array([d.w, d.h, d.w, d.h], np.float32)
    outside = np.array([0.40, 0.40, 0.42, 0.48]) * size
    inside = np.array([0.35, 0.25, 0.50, 0.95]) * size
    d._free([("person", 0.9, outside)], 50.0)
    assert d.shield.openings(t=50.1) == []
    d._free([("person", 0.9, inside), ("vehicle", 0.9, inside)], 50.0)
    assert len(d.shield.openings(t=50.1)) == 1
    # Ereignisse: draußen zählt nicht, drinnen schon.
    tr = type("T", (), {"label": "person", "zones": {}})()
    assert d._zone(tr, [0.40, 0.40, 0.42, 0.48], 50.0) is None
    assert d._zone(tr, [0.35, 0.25, 0.50, 0.95], 50.0) == ""
    # Bewegung hinter der Scheibe zählt nicht.
    assert d._mask is not None and d._mask[int(0.3 * d.h), int(0.4 * d.w)] == 0 and d._mask[int(0.9 * d.h), int(0.4 * d.w)] == 255


def test_detector_without_server_ai_only_frees():
    d = _detector()
    cam = _cam(detect_labels=["person"], detect_threshold=0.5, detect_motion_events=True, motion_sensitivity=50, detect_server=False)
    d2 = CameraDetector(cam, "x", 640, 360, None, lambda *a: None, privacy.Shield(privacy.zones_of(cam)))
    assert d2.labels == set() and not d2.want_motion and d2.shield is not None
    assert d.labels == {"person"}


def test_privacy_zone_via_api_and_sd_card_is_closed(boss):  # noqa: F811
    cid = add_cam()
    cam = boss.get(f"/api/cameras/{cid}").json()
    base = {k: cam[k] for k in ("name", "location", "kind", "host", "channel", "username", "transport", "enabled", "position", "record_mode",
                                "record_sub", "record_audio", "record_schedule", "retention_hours", "event_retention_hours", "pre_seconds",
                                "post_seconds", "detect_camera", "detect_server", "detect_labels", "detect_motion_events", "detect_threshold",
                                "motion_sensitivity")}
    assert boss.put(f"/api/cameras/{cid}", json={**base, "zones": [{**ZONE, "mode": "peek"}]}).status_code == 422
    r = boss.put(f"/api/cameras/{cid}", json={**base, "zones": [ZONE]})
    assert r.status_code == 200, r.text
    assert boss.get(f"/api/cameras/{cid}").json()["zones"][0]["mode"] == "privacy"
    t = time.time()
    for path in (f"/api/cameras/{cid}/sd?start={t - 600}&end={t}", f"/api/cameras/{cid}/sd/stream?start={t - 600}&end={t - 60}"):
        r = boss.get(path)
        assert r.status_code == 409 and "privacy zone" in r.json()["detail"], path
    r = boss.post(f"/api/cameras/{cid}/sd/import", json={"start": t - 600, "end": t - 60})
    assert r.status_code == 409


# ---------------------------------------------------------------- Schwenkbare Kameras: Die Zone bleibt am Fenster

from ophanim.services import privacy_track  # noqa: E402

_rng = np.random.default_rng(3)
_WORLD = np.full((1100, 3000), 120, np.uint8)
for _ in range(900):  # Raum: Racks, Kanten, Schilder
    _x, _y, _w, _h = (int(v) for v in (_rng.integers(0, 3000), _rng.integers(0, 1100), _rng.integers(8, 90), _rng.integers(8, 90)))
    cv2.rectangle(_WORLD, (_x, _y), (_x + _w, _y + _h), int(_rng.integers(0, 255)), -1)
_WIN = (1300, 250, 1800, 600)  # Fenster in Weltkoordinaten


def _view(cx, cy, zoom, t):
    """Was eine Kamera mit 640 Pixel Breite sieht, die auf (cx, cy) zeigt. Hinter dem Fenster fahren Autos."""
    img = _WORLD.copy()
    out = img[_WIN[1]:_WIN[3], _WIN[0]:_WIN[2]]
    out[:] = 200
    for k in range(6):
        cv2.circle(out, (int((t * 40 + k * 90) % 500), 100 + k * 40), 25, 30 + k * 30, -1)
    w, h = 1280 / zoom, 720 / zoom
    x0, y0 = cx - w / 2, cy - h / 2
    m = np.array([[640 / w, 0, -x0 * 640 / w], [0, 360 / h, -y0 * 360 / h]])
    win = [((_WIN[0] - x0) / w, (_WIN[1] - y0) / h), ((_WIN[2] - x0) / w, (_WIN[1] - y0) / h),
           ((_WIN[2] - x0) / w, (_WIN[3] - y0) / h), ((_WIN[0] - x0) / w, (_WIN[3] - y0) / h)]
    return cv2.warpAffine(img, m, (640, 360), flags=cv2.INTER_AREA), win


def _err(polys, truth) -> float:
    return float(np.abs(np.array(polys[0]) - np.array(truth)).max() * 640)


def _tracker(tmp_path, monkeypatch, start=(1500, 500, 1.0)):
    monkeypatch.setattr(privacy_track.settings, "data_dir", tmp_path)
    g, win = _view(*start, 0)
    fmap = privacy_track.Map(5, privacy_track.zones_hash([win]))
    return privacy_track.Tracker([win], fmap), fmap


def test_zone_follows_pan_and_zoom(tmp_path, monkeypatch):
    tr, _ = _tracker(tmp_path, monkeypatch)
    path, (cx, cy, z) = [], (1500, 500, 1.0)
    path += [(cx, cy, z)] * 10
    for _ in range(60):
        cx += 9
        path.append((cx, cy, z))
    for _ in range(30):
        z *= 1.012
        path.append((cx, cy, z))
    for _ in range(50):
        cx, cy = cx - 14, cy + 2
        path.append((cx, cy, z))
    worst = 0.0
    for i, p in enumerate(path):
        g, win = _view(*p, i / 15)
        polys = tr.step(g, [], t=i / 15)
        assert polys is not None, f"Bild {i}: Zone verloren"
        worst = max(worst, _err(polys, win))
    assert worst < 4, worst  # Pixel bei 640 Breite


def test_still_camera_does_not_drift_when_people_move(tmp_path, monkeypatch):
    tr, _ = _tracker(tmp_path, monkeypatch)
    for i in range(80):
        g, win = _view(1500, 500, 1.0, i / 15)
        x = 50 + i * 7  # jemand läuft dicht vor der Kamera durchs Bild, ohne erkannt zu werden
        cv2.rectangle(g, (x, 40), (x + 220, 360), 60, -1)
        cv2.rectangle(g, (x + 30, 80), (x + 80, 200), 200, -1)
        polys = tr.step(g, [], t=i / 15)
        assert polys is not None and _err(polys, win) < 1.5


def test_light_switch_keeps_the_zone(tmp_path, monkeypatch):
    """Infrarot an, Licht aus: Das Bild sieht plötzlich anders aus, die Kamera hat sich aber nicht bewegt."""
    tr, _ = _tracker(tmp_path, monkeypatch)
    for i in range(80):
        g, win = _view(1500, 500, 1.0, i / 15)
        if i >= 40:
            g = cv2.equalizeHist(255 - g)
        polys = tr.step(g, [], t=i / 15)
        assert polys is not None and _err(polys, win) < 1.5


def test_found_again_after_restart_and_map_holds_no_image(tmp_path, monkeypatch):
    tr, fmap = _tracker(tmp_path, monkeypatch)
    g, _win = _view(1500, 500, 1.0, 0)
    tr.step(g, [], t=0)
    with np.load(fmap.path) as d:
        assert set(d.files) == {"zhash", "version", "pts", "desc", "sets"}  # nur Merkmale, kein Bild
    # Ophanim war aus, jemand hat die Kamera gedreht und gezoomt.
    again = privacy_track.Map(5, fmap.zhash)
    assert again.load()
    tr2 = privacy_track.Tracker(tr.zones, again)
    g, win = _view(1720, 540, 1.25, 3)
    polys = tr2.step(g, [], t=100)
    assert polys is not None and _err(polys, win) < 10
    # Andere Zonen: Die alte Karte gilt nicht mehr.
    assert not privacy_track.Map(5, "anders").load()


def test_unknown_position_blurs_everything_but_people():
    s = privacy.Shield([WINDOW], 9, track=False)
    raw = _frame()
    person = (0.70, 0.30, 0.80, 0.95)
    out = s.apply(raw.copy(), openings=[person], polys=None)
    assert _detail(out, 0.05, 0.05, 0.25, 0.9) < _detail(raw, 0.05, 0.05, 0.25, 0.9) / 4  # ganzes Bild weich
    assert np.array_equal(out[90:150, 230:250], raw[90:150, 230:250])  # die Person bleibt scharf


def test_tracking_shield_without_fresh_position_blurs_everything(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy_track.settings, "data_dir", tmp_path)
    s = privacy.Shield([WINDOW], 9, track=True)
    assert s.current() is None and s.describe()["state"] == "searching"
    s.publish([WINDOW], 0.0, "ok")
    assert s.current() == [WINDOW]
    s.publish([WINDOW], 0.0, "ok", t=time.time() - 10)  # Relay steht seit 10 s
    assert s.current() is None and s.known() == [WINDOW]


def test_fast_blurred_move_never_leaves_the_zone_behind(tmp_path, monkeypatch):
    """Gemeldet von einer echten Reolink: Nach einer schnellen Fahrt blieb die Zone an ihrer alten Bildstelle stehen.
    Jetzt ist sie in jedem Bild entweder am Fenster oder, solange die Lage unklar ist, wird alles weichgezeichnet."""
    tr, _ = _tracker(tmp_path, monkeypatch, start=(1300, 500, 1.0))
    rng = np.random.default_rng(7)

    def shot(cx, smear, t):
        g, win = _view(cx, 500, 1.0, t)
        if smear:
            k = np.full((1, smear), 1 / smear, np.float32)
            g = cv2.filter2D(g, -1, k)  # Bewegungsunschärfe
        g = cv2.add(g, rng.integers(0, 12, g.shape, dtype=np.uint8))  # Rauschen
        g = cv2.imdecode(cv2.imencode(".jpg", g, [cv2.IMWRITE_JPEG_QUALITY, 35])[1], cv2.IMREAD_GRAYSCALE)  # Kompression
        return g, win

    cx, frames = 1300, []
    frames += [(cx, 0)] * 45
    for _ in range(9):  # 0,6 s, 35 Pixel pro Bild, stark verwischt
        cx += 70
        frames.append((cx, 100))
    frames += [(cx, 0)] * 60
    for _ in range(9):
        cx -= 70
        frames.append((cx, 100))
    frames += [(cx, 0)] * 60
    for i, (x, smear) in enumerate(frames):
        g, win = shot(x, smear, i / 15)
        polys = tr.step(g, [], t=i / 15)
        if polys is not None:
            assert _err(polys, win) < 12, f"Bild {i}: Zone {_err(polys, win):.0f} px neben dem Fenster"
    assert polys is not None and _err(polys, win) < 2  # am Ende wieder genau


def test_sub_stream_follower_tracks_without_map_and_adopts_main(tmp_path, monkeypatch):
    """Der Nebenstream folgt der Bewegung selbst (ohne Verzögerung) und übernimmt die genaue Lage vom Hauptstream."""
    monkeypatch.setattr(privacy_track.settings, "data_dir", tmp_path)
    g, win = _view(1500, 500, 1.0, 0)
    f = privacy_track.Tracker([win], None, follower=True)
    assert f.step(g, [], t=0) is None  # ohne Lage vom Hauptstream weiß er nichts
    f.adopt(np.eye(3))
    cx = 1500
    for i in range(1, 50):
        cx += 10
        g, truth = _view(cx, 500, 1.0, i / 15)
        polys = f.step(g, [], t=i / 15)
        assert polys is not None and _err(polys, truth) < 4
    assert not tmp_path.joinpath("privacy").exists()  # der Nebenstream legt keine Karte an


def test_sub_stream_finds_zone_in_map_when_main_is_missing(tmp_path, monkeypatch):
    tr, fmap = _tracker(tmp_path, monkeypatch)
    g, win = _view(1500, 500, 1.0, 0)
    tr.step(g, [], t=0)  # der Hauptstream hat die Karte angelegt, liefert dann aber nichts mehr
    f = privacy_track.Tracker(tr.zones, fmap, follower=True)
    g, win = _view(1620, 520, 1.1, 1)
    polys = f.step(g, [], t=10)
    assert polys is not None and _err(polys, win) < 10
    n = len(fmap.pts)
    for i in range(1, 30):
        f.step(_view(1620, 520, 1.1, i)[0], [], t=10 + i)
    assert len(fmap.pts) == n  # er lernt nicht dazu


def test_grey_start_frame_is_never_the_reference(tmp_path, monkeypatch):
    """go2rtc beginnt den Strom an beliebiger Stelle, die ersten Bilder sind grau. Daraus darf keine Karte entstehen."""
    tr, fmap = _tracker(tmp_path, monkeypatch)
    grey = np.full((360, 640), 128, np.uint8)
    for i in range(5):
        assert tr.step(grey, [], t=i / 15) is None  # nichts bekannt: alles weich
    assert fmap.empty
    g, win = _view(1500, 500, 1.0, 1)
    polys = tr.step(g, [], t=1)
    assert polys is not None and _err(polys, win) < 1 and len(fmap.pts) >= privacy_track.MIN_SEED


def test_map_from_older_version_is_discarded(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy_track.settings, "data_dir", tmp_path)
    m = privacy_track.Map(4, "abc")
    m.path.parent.mkdir(parents=True)
    np.savez(m.path, zhash=np.array("abc"), pts=np.zeros((200, 2), np.float32), desc=np.zeros((200, 32), np.uint8), sets=np.zeros(200, np.int16))
    assert not m.load()  # 1.0.0 schrieb keine Version und konnte aus einem grauen Bild stammen


def test_health_names_the_overload_and_what_to_set(boss):  # noqa: F811
    from ophanim.services import health
    from ophanim.services.manager import manager

    cid = add_cam("vchq01")
    with session() as db:
        db.get(CameraModel, cid).zones = [ZONE]

    class Slow:
        stream_name, state, behind, level, source, out = "main", "running", 0.7, 1, (3840, 2160, 25), (2560, 1440, 15)
        trouble_since, full_res = 0.0, False

    manager.relays[cid] = [Slow()]
    try:
        with session() as db:
            found = [f for f in health.security_findings(db) if "keep up" in f["text"]]
        assert found and "3840×2160" in found[0]["text"] and "at most 15 images" in found[0]["text"]
        assert found[0]["link"].endswith(f"/cameras/{cid}/settings")
        # Volle Auflösung gewählt: Der Hinweis rät, sie auszuschalten.
        Slow.full_res = True
        with session() as db:
            found = [f for f in health.security_findings(db) if "keep up" in f["text"]]
        assert "full resolution" in found[0]["text"] and found[0]["link"].endswith("/detection")
        Slow.full_res = False
        # Nur kurz gehakt (unter einer Minute) und volle Stufe: kein Hinweis.
        Slow.level, Slow.trouble_since = 0, time.time() - 20
        with session() as db:
            assert not [f for f in health.security_findings(db) if "keep up" in f["text"]]
    finally:
        manager.relays.pop(cid, None)


def test_camera_frame_rate_is_lowered_once_when_decoding_is_too_slow(boss):  # noqa: F811
    """Mehr als 15 Bilder pro Sekunde nutzt das Weichzeichnen nicht. Kommt das Dekodieren nicht mit, liefert die Kamera weniger."""
    from sqlalchemy import select as _select

    from ophanim.models import AuditEntry
    from ophanim.services.manager import manager

    cid = add_cam("vchq01")
    calls = []

    class Link:
        online = True

        def controls(self):
            return [{"key": "fps_main", "value": 25, "options": [{"value": v, "label": str(v)} for v in (5, 10, 15, 20, 25)]}]

        async def set_control(self, key, value):
            calls.append((key, value))

    manager.links[cid] = Link()
    manager._fps_lowered.discard(cid)
    try:
        asyncio.run(manager._lower_camera_fps(cid))
        asyncio.run(manager._lower_camera_fps(cid))  # nur einmal
        assert calls == [("fps_main", 15)]
        with session() as db:
            row = db.scalar(_select(AuditEntry).where(AuditEntry.action == "camera_setting"))
        assert row and row.user == "system" and "fps_main=15" in row.detail
    finally:
        manager.links.pop(cid, None)


def test_frame_reader_never_hands_out_a_torn_image_and_keeps_order():
    """Das Dekodieren schreibt in feste Puffer, ohne Kopie. Ein ausgegebenes Bild darf nie halb überschrieben sein."""
    import io

    n = 64 * 1024
    data = b"".join(bytes([i]) * n for i in range(200))

    class Slow(io.BytesIO):
        def readinto(self, b):
            time.sleep(0.0005)
            return super().readinto(b[: n // 4])  # in Stücken, wie aus einer Pipe

    frames = privacy._Frames(Slow(data), n, 1 / 15)
    seen = []
    while (b := frames.get(2)) is not None:
        first = b[0]
        time.sleep(0.003)  # langsames Weichzeichnen, der Leser schreibt derweil weiter
        assert b.count(first) == n, "Bild wurde während der Verarbeitung überschrieben"
        seen.append(first)
    assert seen == sorted(seen) and len(seen) > 10  # in der richtigen Reihenfolge, Überlauf lässt die ältesten weg
    read, dropped = frames.counts()
    assert read == 200 and dropped == 200 - len(seen)


def test_audio_only_when_it_is_recorded():
    """Eine leere Tonspur (Mikrofon aus) ließ HD bei „Connecting“ stehen. Ton nur, wenn er aufgenommen wird."""
    import inspect

    from ophanim.services import manager as mgr

    src = inspect.getsource(mgr.Manager.apply)
    assert 'q == "main" and cam.record_audio' in src
    with_audio = privacy.encoder_args(2560, 1440, 15, "rtsp://x/y", ("rtsp://x/raw?audio", "aac"))
    assert "-max_interleave_delta" in with_audio
    assert "-map" in with_audio and "1:a:0" in with_audio
    assert "1:a:0" not in privacy.encoder_args(2560, 1440, 15, "rtsp://x/y", None)


def test_full_resolution_is_a_camera_setting(boss):  # noqa: F811
    cid = add_cam()
    cam = boss.get(f"/api/cameras/{cid}").json()
    assert cam["privacy_full_res"] is False  # ab Werk höchstens 2560 px
    base = {k: cam[k] for k in ("name", "location", "kind", "host", "channel", "username", "transport", "enabled", "position", "record_mode",
                                "record_sub", "record_audio", "record_schedule", "retention_hours", "event_retention_hours", "pre_seconds",
                                "post_seconds", "detect_camera", "detect_server", "detect_labels", "detect_motion_events", "detect_threshold",
                                "motion_sensitivity")}
    assert boss.put(f"/api/cameras/{cid}", json={**base, "zones": [ZONE], "privacy_full_res": True}).status_code == 200
    assert boss.get(f"/api/cameras/{cid}").json()["privacy_full_res"] is True
    r = privacy.Relay(cid, "main", "rtsp://x", "rtsp://y", False, full_res=True)
    assert r.full_res and r.status()["full_res"]


def _covered(polys, truth) -> float:
    """Wie viel des echten Fensters die Zonen bedecken, 0 bis 1. None heißt: alles weich."""
    if polys is None:
        return 1.0
    a, b = np.zeros((360, 640), np.uint8), np.zeros((360, 640), np.uint8)
    for z in polys:
        cv2.fillPoly(a, [np.round(np.array(z) * (640, 360)).astype(np.int32)], 1)
    cv2.fillPoly(b, [np.round(np.array(truth) * (640, 360)).astype(np.int32)], 1)
    b = cv2.erode(b, np.ones((9, 9), np.uint8))  # der Rand der Zone deckt ein paar Pixel mehr ab
    return float((a & b).sum() / max(1, b.sum()))


@pytest.mark.parametrize("lag", [0, 7, 20])
def test_sub_stream_never_shows_the_window_after_a_sudden_jump(tmp_path, monkeypatch, lag):
    """Gefunden im Dauertest: Stockt die Verbindung während einer Fahrt, springt das Bild. Der Nebenstream verlor die Spur und
    übernahm die Lage des Hauptstreams, der den Sprung noch nicht kannte. Das Fenster war etwa eine halbe Sekunde scharf."""
    monkeypatch.setattr(privacy_track.settings, "data_dir", tmp_path)
    place = lambda i: 1500 if i < 60 else 1250 if i < 150 else 1620  # noqa: E731
    _g, win = _view(1500, 500, 1.0, 0)
    fmap = privacy_track.Map(5, privacy_track.zones_hash([win]))
    main, sub = privacy_track.Tracker([win], fmap), privacy_track.Tracker([win], fmap, follower=True)
    s = privacy.Shield([win], 5, track=True)
    both, blurred = privacy.Combine(s.zones), 0
    for i in range(240):
        t = i / 15
        g, _w = _view(place(max(0, i - lag)), 500, 1.0, t)  # der Hauptstream kommt um lag Bilder später an
        polys = main.step(g, [], t=t)
        s.publish(polys, main.blur_speed, main.state, H=main.H if polys is not None else None, img=main.gray)
        g, truth = _view(place(i), 500, 1.0, t)
        own = sub.step(g, [], t=t)
        got, _speed = both.step(sub, own, *s.main_view(), t=t)
        assert _covered(got, truth) > 0.97, f"Bild {i}: Fenster scharf"
        blurred += got is None
    assert blurred < 3 * (lag + 20)  # danach wieder nur das Fenster, nicht dauerhaft alles
    assert got is not None and _err(got, truth) < 6


def test_stills_are_checked_against_the_view_they_belong_to(tmp_path, monkeypatch):
    """Ereignisbild und Vorschau sind oft neuer als die bekannte Lage. Fährt die Kamera, darf das Fenster nicht scharf sein."""
    monkeypatch.setattr(privacy_track.settings, "data_dir", tmp_path)
    g, win = _view(1500, 500, 1.0, 0)
    s = privacy.Shield([win], 9, track=True)
    s.publish([win], 0.0, "ok", img=g)
    same = s.place(cv2.resize(g, (1280, 720)))
    assert _err(same, win) < 3
    panned, truth = _view(1580, 500, 1.0, 0)
    assert _covered(s.place(panned), truth) > 0.97  # leicht weitergefahren: Zone wandert mit
    assert s.place(_view(2300, 700, 1.0, 0)[0]) is None  # ganz woanders: alles weich
    s.publish([win], 0.0, "ok", img=None)
    assert s.place(g) is None  # ohne Vergleichsbild keine Aussage


def test_people_stay_open_only_briefly_while_the_camera_moves():
    s = privacy.Shield([WINDOW], 9)
    s.people([(0.35, 0.25, 0.50, 0.95)], t=100)
    assert s.openings(t=101) and not s.openings(t=101, hold=privacy.HOLD_MOVING)
