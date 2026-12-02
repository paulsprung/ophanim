"""Regressionstests zur dritten Sicherheitsprüfung: Baichuan über UDP, Bildregler nur für Administratoren, alte Namen im
Protokoll, Speicher der Anmeldebremse. Jeder Test ist nach dem Angriff benannt, den er abwehrt."""

import asyncio
import time

from test_app import add_cam, add_user, boss, clean, client, group  # noqa: F401
from test_mcp import call, key, limits, mcp  # noqa: F401

from ophanim import audit, security
from ophanim.services import reolink
from ophanim.services.manager import manager

# ---------------------------------------------------------------- 1. Baichuan über UDP: Puffer begrenzt


def _udp_proto(host="10.0.0.9"):
    from reolink_aio.baichuan.udp_protocol import BaichuanUdpClientProtocol

    loop = asyncio.new_event_loop()

    async def nop():
        pass

    coro = nop()
    p = BaichuanUdpClientProtocol(loop, host, coro, lambda *a: None)
    coro.close()
    p.client_id = 12345
    closed = []

    class T:
        def close(self):
            closed.append(True)

        def sendto(self, *a):
            pass

    p._transport = T()
    return p, closed, loop


def _bc_header(seq: int, size: int) -> bytes:
    from reolink_aio.baichuan.udp_protocol import MAGIC_UDP_BC
    return bytes.fromhex(MAGIC_UDP_BC) + (12345).to_bytes(4, "little") + bytes(4) + seq.to_bytes(4, "little") + size.to_bytes(4, "little")


def test_udp_huge_announced_length_closes_the_connection():
    p, closed, loop = _udp_proto()
    try:
        p.datagram_received(_bc_header(0, 0xFFFFFFF0) + b"A" * 1000, ("10.0.0.9", 2018))
        t = time.perf_counter()
        for _ in range(3000):
            p.datagram_received(b"B" * 60000, ("10.0.0.9", 2018))
        assert len(p._udp_data) <= reolink.MAX_BAICHUAN_UDP
        assert closed
        assert time.perf_counter() - t < 5
    finally:
        loop.close()


def test_udp_growing_buffer_is_capped():
    p, closed, loop = _udp_proto()
    try:
        p.datagram_received(_bc_header(0, 1000) + b"A" * 10, ("10.0.0.9", 2018))  # wartet auf den Rest
        for _ in range(100):
            p.datagram_received(b"B" * 60000, ("10.0.0.9", 2018))
        assert len(p._udp_data) <= reolink.MAX_BAICHUAN_UDP
    finally:
        loop.close()


def test_udp_datagrams_from_other_hosts_are_ignored():
    p, closed, loop = _udp_proto()
    try:
        p.datagram_received(_bc_header(0, 50000) + b"A" * 100, ("10.0.0.66", 2018))
        assert p._udp_data == b"" and not closed
        assert reolink._same_host("::ffff:10.0.0.9", "10.0.0.9")
        assert not reolink._same_host("10.0.0.66", "10.0.0.9")
        assert reolink._same_host("10.0.0.66", "kamera.local")  # per Name eingetragen: nicht prüfbar, Grenze gilt trotzdem
    finally:
        loop.close()


def test_udp_out_of_order_store_is_capped():
    p, closed, loop = _udp_proto()
    try:
        p._recv_seq_id = 0
        for s in range(2, 2000):
            p._udp_data = b""
            p.datagram_received(_bc_header(s * 7, 1000) + b"C" * 1000, ("10.0.0.9", 2018))
        assert len(p._seq_data) <= reolink.MAX_BAICHUAN_UDP_PENDING
        assert closed
    finally:
        loop.close()


# ---------------------------------------------------------------- 2. Bild schwärzen nur als Administrator


class FakeLink:
    online = True

    def __init__(self):
        self.calls = []

    async def set_control(self, k, v):
        self.calls.append((k, v))

    def controls(self):
        return []


def test_configure_user_cannot_blank_recordings(boss):  # noqa: F811
    cid = add_cam()
    gid = group(boss, "T", [cid])
    tech = add_user(boss, "technik", [{"group_id": gid, "permissions": ["live", "configure"]}])
    link = FakeLink()
    manager.links[cid] = link
    try:
        for k, v in (("privacy_mask", True), ("brightness", 0), ("contrast", 0), ("ir", False), ("day_night", "Color"), ("exposure", "Manual")):
            r = tech.put(f"/api/cameras/{cid}/controls", json={"key": k, "value": v})
            assert r.status_code == 403, (k, r.text)
        assert link.calls == []
        assert boss.put(f"/api/cameras/{cid}/controls", json={"key": "brightness", "value": 128}).status_code == 200
    finally:
        manager.links.pop(cid, None)


# ---------------------------------------------------------------- 3. Namen aus der Zeit vor dem Update


def test_legacy_audit_names_hidden_from_auditors_and_ai(boss, mcp):  # noqa: F811
    aud = add_user(boss, "dsb", [], role="auditor")
    # So schrieb die Version vor dem Update: Name als Ziel, im Detail und vom Handy als Benutzer.
    audit.log("system", "", "face_recognized", "Tor", "Paul, Geheim, event 7, 91 % match")
    audit.log("chef", "", "person_created", "Paul Geheim", "Consent: x")
    audit.log("Paul Geheim", "", "face_consent", "Paul Geheim", "Signed on their own device")
    audit.log("Paul Geheim", "", "face_added", "Paul Geheim", "Phone, 5 directions")
    for r in (aud.get("/api/audit"), aud.get("/api/audit.csv")):
        assert r.status_code == 200
        assert "Geheim" not in r.text
    rows = {e["action"]: e for e in aud.get("/api/audit").json()}
    assert rows["face_recognized"]["detail"] == "person, event 7, 91 % match"
    assert rows["face_recognized"]["target"] == "Tor"
    assert rows["person_created"]["target"] == "person" and rows["person_created"]["user"] == "chef"
    assert rows["face_consent"]["user"] == "enroll-link"
    assert "Geheim" not in str(call(mcp, key(boss, ["read", "people"]), "ophanim_search_audit_log"))
    # Administratoren sehen das Protokoll wie geschrieben.
    assert "Paul Geheim" in boss.get("/api/audit").text
    # Neue Einträge bleiben, wie sie sind.
    assert audit.redact("chef", "person_updated", "person #4", "") == ("chef", "person #4", "")
    assert audit.redact("system", "face_recognized", "Tor", "person #4, event 1, 90 % match")[2] == "person #4, event 1, 90 % match"
    assert audit.redact("chef", "group_created", "Paul Geheim", "") == ("chef", "Paul Geheim", "")


# ---------------------------------------------------------------- 6. Anmeldebremse vergisst alte Namen


def test_ratelimiter_take_prunes_expired_keys():
    lim = security.RateLimiter(5, 0.001)
    for i in range(20000):
        lim.take(f"k{i}")
    time.sleep(0.01)
    lim.take("again")
    assert len(lim._hits) < 10000
