"""Tests for WSM02 v104 authenticated UDP calibration protocol and isolated streaming."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import struct
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

from custom_components.openthings.calibration import (
    OP_CAPTURE_BASELINE,
    OP_RESET_CALIB,
    OP_SET_CALIB,
    OP_START,
    OP_STOP,
    TELEM_FMT,
    TELEM_MAGIC,
    compute_spot_recommendation,
    decode_telemetry_packet,
    derive_live_key,
    encode_control_packet,
    siphash24,
)
from custom_components.openthings.const import (
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_SECRET,
    DOMAIN,
    MODEL_WSM02,
)
from custom_components.openthings.hub import OpenThingsHub
from async_helpers import until
from custom_components.openthings.websocket_api import (
    ws_calibration_command,
    ws_subscribe_calibration,
)

TEST_MAC = "00:24:e4:aa:bb:44"
TEST_SECRET = "0123456789abcdef0123456789abcdef"


def _build_telem_packet(
    key: bytes,
    *,
    tx_seq: int = 1,
    uptime_ms: int = 1000,
    press_mmhg100: int = 3850,
    p_dc: int = 3850,
    base_p: int = 3420,
    delta_p: int = 430,
    bcg_amp: int = 235,
    hr2: int = 124,
    dp_norm: int = 210,
    p_forest: int = 890,
    mic_rms: int = 380,
    dp_enter_min: int = 250,
    p_forest_enter: int = 580,
    exit_empty_ticks: int = 15,
    calib_rev: int = 1,
    flags: int = 0x45,
    echo_seq: int = 0,
) -> bytes:
    body = struct.pack(
        TELEM_FMT[:-1],
        TELEM_MAGIC,
        1,
        flags,
        calib_rev & 0xFF,
        exit_empty_ticks & 0xFF,
        tx_seq,
        uptime_ms,
        press_mmhg100,
        p_dc,
        base_p,
        delta_p,
        bcg_amp,
        hr2,
        dp_norm,
        p_forest,
        mic_rms,
        dp_enter_min,
        p_forest_enter,
        echo_seq,
    )
    tag = siphash24(key, body)
    return body + struct.pack("<Q", tag)


class _MockMatUdpServer(asyncio.DatagramProtocol):
    """Minimal UDP emulator of WSM02 v104 OTL1/OTT1 packet exchange."""

    def __init__(self, key: bytes) -> None:
        self.key = key
        self.transport: asyncio.DatagramTransport | None = None
        self.rx_ctrls: list[tuple[int, int, int, int, int]] = []
        self.tx_seq = 1
        self.calib_rev = 0
        self.dp_enter_min = 0
        self.p_forest_enter = 0
        self.exit_empty_ticks = 0
        self.cal_enabled = False
        self.cal_anchor_active = False
        self.base_p = 3400
        self.p_dc = 3400
        self.reply_target: tuple[str, int] | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.DatagramTransport)
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) < 36 or data[:4] != b"OTL1":
            return
        expected_tag = siphash24(self.key, data[:28])
        got_tag = struct.unpack_from("<Q", data, 28)[0]
        if expected_tag != got_tag:
            return
        (_magic, op, rate_hz, ttl_s, _flags, seq, dp_enter, pf_enter, exit_ticks, cal_flags, reply_port, _pad) = (
            struct.unpack_from("<4sBBBBIHHBBH8s", data, 0)
        )
        self.rx_ctrls.append((op, rate_hz, ttl_s, seq, reply_port))
        peer = (addr[0], reply_port or addr[1])
        self.reply_target = peer
        if op == OP_CAPTURE_BASELINE:
            self.cal_anchor_active = True
            self.base_p = self.p_dc
            self.calib_rev += 1
        elif op == OP_SET_CALIB:
            self.dp_enter_min = dp_enter
            self.p_forest_enter = pf_enter
            self.exit_empty_ticks = exit_ticks
            self.cal_enabled = bool(cal_flags & 1)
            self.calib_rev += 1
        elif op == OP_RESET_CALIB:
            self.dp_enter_min = 0
            self.p_forest_enter = 0
            self.exit_empty_ticks = 0
            self.cal_enabled = False
            self.cal_anchor_active = False
            self.calib_rev += 1

        self.send_frame(echo_seq=seq, live_active=(op != OP_STOP))

    def send_frame(self, *, echo_seq: int = 0, live_active: bool = True) -> None:
        if self.transport is None or self.reply_target is None:
            return
        flags = (
            0x01
            | 0x04
            | (0x08 if self.cal_enabled else 0)
            | (0x20 if self.cal_anchor_active else 0)
            | (0x40 if live_active else 0)
        )
        pkt = _build_telem_packet(
            self.key,
            tx_seq=self.tx_seq,
            uptime_ms=5000 + self.tx_seq * 200,
            press_mmhg100=3850,
            p_dc=3850,
            base_p=self.base_p,
            delta_p=3850 - self.base_p,
            bcg_amp=230,
            p_forest=860,
            dp_enter_min=self.dp_enter_min,
            p_forest_enter=self.p_forest_enter,
            exit_empty_ticks=self.exit_empty_ticks,
            calib_rev=self.calib_rev,
            flags=flags,
            echo_seq=echo_seq,
        )
        self.tx_seq += 1
        self.transport.sendto(pkt, self.reply_target)


def test_siphash_vectors_codec_and_spot_physics() -> None:
    ref_key = bytes(range(16))
    assert siphash24(ref_key, b"") == 0x726FDB47DD0E0E31
    assert siphash24(ref_key, bytes(range(15))) == 0xA129CA6149BE45E5

    live_key = derive_live_key(TEST_MAC, TEST_SECRET)
    assert len(live_key) == 16
    assert live_key == derive_live_key("00:24:E4:AA:BB:44", TEST_SECRET)

    ctrl = encode_control_packet(
        live_key,
        op=OP_SET_CALIB,
        seq=77,
        rate_hz=10,
        ttl_s=12,
        dp_enter_min=220,
        p_forest_enter=560,
        exit_empty_ticks=18,
        calib_flags=1,
        reply_port=8446,
    )
    assert len(ctrl) == 36
    assert ctrl[:4] == b"OTL1"

    pkt = _build_telem_packet(live_key, tx_seq=9, echo_seq=77, press_mmhg100=4125)
    decoded = decode_telemetry_packet(pkt, live_key)
    assert decoded is not None
    assert decoded["tx_seq"] == 9
    assert decoded["echo_seq"] == 77
    assert decoded["press_mmhg"] == 41.25
    assert decoded["ml_pct"] == 87

    # Forged tag, wrong key, or truncated packet fail authentication cleanly
    bad_tag = pkt[:-1] + bytes([pkt[-1] ^ 0xFF])
    assert decode_telemetry_packet(bad_tag, live_key) is None
    assert decode_telemetry_packet(pkt, b"\x00" * 16) is None
    assert decode_telemetry_packet(pkt[:63], live_key) is None

    # Spot recommendation adapts to mattress attenuation without material presets
    plush = compute_spot_recommendation(
        22.0,
        [{"press_mmhg": 24.0, "bcg_amp": 115, "ml_pct": 55} for _ in range(5)],
    )
    assert plush["recommended_dp_enter_min_mmhg"] <= 1.6
    assert plush["recommended_p_forest_enter"] == 520

    balanced = compute_spot_recommendation(
        34.0,
        [{"press_mmhg": 43.0, "bcg_amp": 240, "ml_pct": 90} for _ in range(5)],
    )
    assert balanced["score"] >= 85
    assert balanced["headroom_mmhg"] == 67.0

    pinched = compute_spot_recommendation(
        40.0,
        [{"press_mmhg": 103.5, "bcg_amp": 95, "ml_pct": 50} for _ in range(5)],
    )
    assert "ceiling" in pinched["coaching"]

    # A silent stream (no, or a single, frame) is never scored.
    for few in (0, 1, 4):
        with pytest.raises(ValueError):
            compute_spot_recommendation(34.0, [{"press_mmhg": 43.0, "bcg_amp": 240, "ml_pct": 90}] * few)


def test_udp_live_stream_acks_and_zero_recorder_pollution(tmp_path: Path, monkeypatch: Any) -> None:
    import custom_components.openthings.hub as hub_mod

    dispatch_calls: list[str] = []
    monkeypatch.setattr(
        hub_mod,
        "async_dispatcher_send",
        lambda _hass, sig, *_a: dispatch_calls.append(sig),
    )

    state_writes: list[str] = []
    save_calls: list[Any] = []
    fake_hass: Any = SimpleNamespace(
        data={},
        config=SimpleNamespace(
            config_dir=str(tmp_path),
            path=lambda *p: str(tmp_path.joinpath(*p)),
        ),
        states=SimpleNamespace(async_set=lambda *a, **k: state_writes.append(str(a))),
        async_add_executor_job=lambda fn, *a: asyncio.sleep(0, result=fn(*a)),
    )
    hub = OpenThingsHub(
        fake_hass,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        udp_port=0,
        enable_http=True,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {
                CONF_MAC: TEST_MAC,
                CONF_NAME: "Calib Test Mat",
                CONF_MODEL: MODEL_WSM02,
                CONF_SECRET: TEST_SECRET,
            }
        ],
    )
    hub._store = SimpleNamespace(
        async_load=lambda: asyncio.sleep(0, result=None),
        async_save=lambda d: (save_calls.append(d), asyncio.sleep(0))[1],
        async_delay_save=lambda fn, *_a: save_calls.append(fn()),
    )
    dev = hub.devices[TEST_MAC]
    dev.firmware_version = 104
    dev.last_ip = "127.0.0.1"
    key = derive_live_key(TEST_MAC, TEST_SECRET)

    async def _scenario() -> None:
        fake_hass.loop = asyncio.get_running_loop()
        await hub.async_start()
        loop = asyncio.get_running_loop()
        mat_proto = _MockMatUdpServer(key)
        mat_transport, _ = await loop.create_datagram_endpoint(
            lambda: mat_proto,
            local_addr=("127.0.0.1", 0),
        )
        try:
            sock = mat_transport.get_extra_info("sockname")
            hub._calib_device_udp_ports = {TEST_MAC: int(sock[1])}

            frames: list[dict[str, Any]] = []
            sub_id = hub.subscribe_calibration(TEST_MAC, frames.append, rate_hz=5)
            await until(lambda: any(c[0] == OP_START for c in mat_proto.rx_ctrls) and frames)

            # Capture baseline + Save calibration + Reset defaults with real UDP ACK
            res_base = await hub.async_calibration_command(TEST_MAC, "capture_baseline")
            assert res_base["ok"] is True
            assert res_base["ack"]["cal_anchor_active"] is True

            res_save = await hub.async_calibration_command(
                TEST_MAC,
                "save_profile",
                {
                    "dp_enter_min": 210,
                    "p_forest_enter": 560,
                    "exit_empty_ticks": 18,
                    "cal_enabled": True,
                    "spot_label": "Spot 1",
                },
            )
            assert res_save["ok"] is True
            assert res_save["calibration_profile"]["dp_enter_min"] == 210
            assert res_save["calibration_profile"]["exit_empty_ticks"] == 18

            # Switch rate to 10 Hz and push 60 live telemetry frames
            assert hub.set_calibration_rate(TEST_MAC, sub_id, 10) == 10
            save_calls_before_stream = len(save_calls)
            dispatch_before_stream = len(dispatch_calls)
            rev_before = dev.engine._rev
            frames_before = len(frames)
            for _ in range(60):
                mat_proto.send_frame()
            # every frame the mat sent (the 60, plus its reply to the rate change) has arrived
            await until(lambda: len(frames) >= frames_before + 60 and len(frames) == mat_proto.tx_seq - 1)
            # Replayed / out-of-order tx_seq at same uptime is dropped silently
            dup_pkt = _build_telem_packet(key, tx_seq=mat_proto.tx_seq - 1, uptime_ms=999999)
            count_before_dup = len(frames)
            hub._on_udp_datagram(dup_pkt, ("127.0.0.1", int(sock[1])))
            assert len(frames) == count_before_dup
            # A late packet (older in both counters, by a few frames) is no reboot: it is dropped
            # and the stream carries on.
            late_seq = mat_proto.tx_seq - 5
            late_pkt = _build_telem_packet(key, tx_seq=late_seq, uptime_ms=5000 + late_seq * 200)
            hub._on_udp_datagram(late_pkt, ("127.0.0.1", int(sock[1])))
            assert len(frames) == count_before_dup
            assert hub._calib_rx_meta[TEST_MAC]["reordered_frames"] == 1
            assert hub._calib_rx_meta[TEST_MAC]["last_tx_seq"] == mat_proto.tx_seq - 1
            # Reboot resets uptime_ms so lower tx_seq is accepted again
            reboot_pkt = _build_telem_packet(key, tx_seq=1, uptime_ms=100)
            hub._on_udp_datagram(reboot_pkt, ("127.0.0.1", int(sock[1])))
            assert len(frames) == count_before_dup + 1

            # Zero HA entity/Recorder mutations during UDP telemetry streaming
            assert dev.engine._rev == rev_before
            assert len(dispatch_calls) == dispatch_before_stream
            assert state_writes == []
            assert len(save_calls) == save_calls_before_stream

            # Reset defaults and unsubscribe sends OP_STOP
            res_reset = await hub.async_calibration_command(TEST_MAC, "reset_defaults")
            assert res_reset["ok"] is True
            assert res_reset["calibration_profile"]["cal_enabled"] is False

            hub.unsubscribe_calibration(TEST_MAC, sub_id)
            await until(lambda: mat_proto.rx_ctrls[-1][0] == OP_STOP)
        finally:
            mat_transport.close()
            await hub.async_stop()

    asyncio.run(_scenario())


def test_session_headers_and_websocket_calibration_commands(tmp_path: Path) -> None:
    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        udp_port=0,
        enable_http=True,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {
                CONF_MAC: TEST_MAC,
                CONF_NAME: "Calib WS Mat",
                CONF_MODEL: MODEL_WSM02,
                CONF_SECRET: TEST_SECRET,
            }
        ],
    )
    dev = hub.devices[TEST_MAC]
    dev.firmware_version = 103

    entry: Any = SimpleNamespace(entry_id="e1", runtime_data=hub)
    hass: Any = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_entries=lambda d: [entry] if d == DOMAIN else []),
    )

    ws_msgs: list[tuple[str, Any]] = []
    subs: dict[int, Any] = {}
    conn: Any = SimpleNamespace(
        user=SimpleNamespace(is_admin=True),
        subscriptions=subs,
        send_result=lambda _id, res: ws_msgs.append(("result", res)),
        send_error=lambda _id, code, _m: ws_msgs.append(("error", code)),
        send_message=lambda msg: ws_msgs.append(("msg", msg)),
    )

    sub_fn: Any = ws_subscribe_calibration
    while hasattr(sub_fn, "__wrapped__"):
        sub_fn = sub_fn.__wrapped__
    cmd_fn: Any = ws_calibration_command
    while hasattr(cmd_fn, "__wrapped__"):
        cmd_fn = cmd_fn.__wrapped__

    async def _ws_and_http() -> None:
        await hub.async_start()
        try:
            # fw 103 cleanly returns firmware_upgrade_required instead of timing out
            await cmd_fn(
                hass,
                conn,
                {"id": 1, "type": f"{DOMAIN}/calibration_command", "mac": TEST_MAC, "action": "capture_baseline"},
            )
            assert ws_msgs[-1] == ("error", "firmware_upgrade_required")

            # Spot evaluator works offline/before live stream
            await cmd_fn(
                hass,
                conn,
                {
                    "id": 2,
                    "type": f"{DOMAIN}/calibration_command",
                    "mac": TEST_MAC,
                    "action": "evaluate_spot",
                    "empty_mmhg": 33.0,
                    "samples": [{"press_mmhg": 42.0, "bcg_amp": 210, "ml_pct": 88}] * 6,
                },
            )
            assert ws_msgs[-1][0] == "result"
            assert ws_msgs[-1][1]["recommendation"]["score"] >= 80

            # One frame is not a recording: the hub answers with a refusal, not a score
            await cmd_fn(
                hass,
                conn,
                {
                    "id": 3,
                    "type": f"{DOMAIN}/calibration_command",
                    "mac": TEST_MAC,
                    "action": "evaluate_spot",
                    "empty_mmhg": 33.0,
                    "samples": [{"press_mmhg": 42.0, "bcg_amp": 210, "ml_pct": 88}],
                },
            )
            assert ws_msgs[-1][0] == "error" or ws_msgs[-1][1].get("ok") is False
            assert "recommendation" not in (ws_msgs[-1][1] if isinstance(ws_msgs[-1][1], dict) else {})

            # Active subscription triggers X-Yow-Cmd: live + X-Yow-Live-Key/Target on /session
            dev.firmware_version = 104
            await sub_fn(
                hass,
                conn,
                {"id": 10, "type": f"{DOMAIN}/subscribe_calibration", "mac": TEST_MAC, "rate_hz": 5, "max_s": 300},
            )
            assert any(k == "msg" and v["event"]["event"] == "status" for k, v in ws_msgs)
            assert 10 in subs

            async def _login(session: aiohttp.ClientSession, base: str):
                async with session.get(f"{base}/once", params={"action": "get"}, ssl=False) as r1:
                    nonce = (await r1.json())["body"]["once"]
                digest = hashlib.sha256(
                    f"{TEST_MAC}:{TEST_SECRET}:{nonce}".encode("utf-8")
                ).hexdigest()
                params = {
                    "action": "new",
                    "auth": TEST_MAC,
                    "hash": digest,
                    "currentfw": "104",
                    "hashmethod": "sha256",
                    "mfg_id": "23",
                }
                return await session.get(f"{base}/session", params=params, ssl=False)

            async with aiohttp.ClientSession() as session:
                # Plain HTTP: the live key and the live command are held back, never sent.
                r_plain = await _login(session, f"http://127.0.0.1:{hub.bound_http_port}")
                assert r_plain.status == 200
                assert "X-Yow-Live-Key" not in r_plain.headers
                assert "X-Yow-Live-Target" not in r_plain.headers
                assert r_plain.headers.get("X-Yow-Cmd") != "live"
                assert hub.get_live_link(TEST_MAC)["state"] == "needs_tls"

                # TLS: command, key and target arrive on the session response.
                r2 = await _login(session, f"https://127.0.0.1:{hub.bound_tls_port}")
                assert r2.status == 200
                assert r2.headers.get("X-Yow-Cmd") == "live"
                assert r2.headers.get("X-Yow-Live-Key") == derive_live_key(TEST_MAC, TEST_SECRET).hex()
                assert r2.headers.get("X-Yow-Live-Target") == f"127.0.0.1:{hub.bound_udp_port}"

            # Tear down subscription cleanly
            subs.pop(10)()
        finally:
            await hub.async_stop()

    asyncio.run(_ws_and_http())
