"""Kleine Helfer rund um ffmpeg und MP4-Dateien."""

import asyncio
import concurrent.futures
import contextlib
import re
import struct
from pathlib import Path

from ..config import settings


async def run_ffmpeg(*args: str, timeout: float = 60, stdin: bytes | None = None) -> tuple[int, bytes, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as e:
        return 127, b"", str(e)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, out, err.decode(errors="replace")


async def probe(url: str, timeout: float = 20) -> dict | None:
    """Codec, Auflösung und Ton eines Streams oder einer Datei."""
    args = [settings.ffmpeg_bin, "-hide_banner", "-nostdin"]
    if url.startswith("rtsp"):
        args += ["-rtsp_transport", "tcp", "-timeout", "10000000"]
    proc = await asyncio.create_subprocess_exec(
        *args, "-i", url, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError) as e:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        if isinstance(e, asyncio.CancelledError):
            raise
        return None
    text = err.decode(errors="replace")
    video = re.search(r"Video: (\w+).*?, (\d{2,5})x(\d{2,5})", text)
    if not video:
        return None
    audio = re.search(r"Audio: (\w+)", text)
    fps = re.search(r"([\d.]+) fps", text)
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    return {
        "codec": "h265" if video[1] == "hevc" else video[1], "width": int(video[2]), "height": int(video[3]),
        "audio": audio[1] if audio else None, "fps": float(fps[1]) if fps else None,
        "duration": int(dur[1]) * 3600 + int(dur[2]) * 60 + float(dur[3]) if dur else None,
    }


def init_size(path: Path) -> int:
    """Größe des Initialisierungsteils (alles vor dem ersten moof) einer fragmentierten MP4-Datei, 0 wenn unbrauchbar."""
    pos, seen_moov = 0, False
    size = path.stat().st_size
    with path.open("rb") as f:
        while pos + 8 <= size:
            f.seek(pos)
            length, kind = struct.unpack(">I4s", f.read(8))
            if length == 1:
                length = struct.unpack(">Q", f.read(8))[0]
            if kind == b"moof":
                return pos if seen_moov else 0
            seen_moov = seen_moov or kind == b"moov"
            if length < 8:
                return 0
            pos += length
    return 0


MAX_PIXELS = 40_000_000
# Handybilder und Unterschriften: Kein Handy schickt mehr, und je kleiner die Grenze, desto weniger Rechenzeit pro Bild.
PHONE_PIXELS = 16_000_000
# Ein progressives JPEG kommt mit etwa zehn Durchgängen (Scans) aus. Jeder weitere lässt den Decoder das ganze Bild noch
# einmal bearbeiten: Ein Bild mit Tausenden wiederholter Scans kostet bei wenigen MB über 20 s Rechenzeit. Statt
# progressive JPEGs ganz abzulehnen (manche Handys und Kameras schicken sie), zählt hier jeder Scan.
MAX_SCANS = 64
# Fremde Bilder (Kamera, Handy-Link, KI-Zugang) werden nur hier ausgepackt. Zwei Threads reichen dafür, und ein Angreifer
# mit vielen teuren Bildern belegt höchstens diese zwei, nie den allgemeinen Vorrat für Datenbank, Protokoll und Ereignisse.
decode_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="decode")


def jpeg_scans(data: bytes) -> int | None:
    """Zählt die Scans (SOS-Marker) eines JPEG, ohne es auszupacken. None, wenn der Aufbau nicht stimmt."""
    if data[:2] != b"\xff\xd8":
        return None
    pos, n, size = 2, 0, len(data)
    while pos + 1 < size:
        if data[pos] != 0xFF:
            return None
        marker = data[pos + 1]
        if marker == 0xFF:  # Füllbytes
            pos += 1
            continue
        if marker == 0xD9:  # Ende des Bildes
            return n
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        if pos + 4 > size:
            return None
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if length < 2:
            return None
        pos += 2 + length
        if marker != 0xDA:
            continue
        n += 1
        if n > MAX_SCANS:
            return n
        # Nach dem SOS folgen die komprimierten Daten bis zum nächsten echten Marker (nicht FF00, nicht RSTn).
        while True:
            pos = data.find(b"\xff", pos)
            if pos < 0 or pos + 1 >= size:
                return n
            nxt = data[pos + 1]
            if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                pos += 2
                continue
            if nxt == 0xFF:
                pos += 1
                continue
            break
    return n


def image_size(data: bytes) -> tuple[str, int, int] | None:
    """Art, Breite und Höhe aus dem Kopf eines JPEG oder PNG, ohne das Bild auszupacken."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return "png", w, h
    if data[:2] != b"\xff\xd8":
        return None
    pos = 2
    while pos + 9 < len(data):
        if data[pos] != 0xFF:
            return None
        marker = data[pos + 1]
        if marker == 0xFF:
            pos += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[pos + 5:pos + 9])
            return "jpeg", w, h
        pos += 2 + max(2, length)
    return None


def decode_image(data: bytes | None, kinds: tuple[str, ...] = ("jpeg",), max_pixels: int = MAX_PIXELS):
    """Packt ein fremdes Bild nur aus, wenn Art, Größe und Aufbau stimmen. Sonst None."""
    import cv2
    import numpy as np

    if not data or len(data) > 15 * 1024 * 1024:
        return None
    info = image_size(data)
    if not info or info[0] not in kinds or not 0 < info[1] <= 10000 or not 0 < info[2] <= 10000 or info[1] * info[2] > max_pixels:
        return None
    if info[0] == "jpeg":
        scans = jpeg_scans(data)
        if scans is None or not 0 < scans <= MAX_SCANS:
            return None
    try:
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except cv2.error:
        return None


async def decode_untrusted(data: bytes | None, kinds: tuple[str, ...] = ("jpeg",), max_pixels: int = MAX_PIXELS):
    """decode_image im eigenen kleinen Thread-Vorrat, für alles, was von außen kommt."""
    return await asyncio.get_running_loop().run_in_executor(decode_pool, decode_image, data, kinds, max_pixels)
