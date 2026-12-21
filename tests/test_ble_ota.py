"""Tests for OpenThings BLE WPP framing, pipelined OTA, and post-0x0403 disconnect wait."""

from __future__ import annotations

import asyncio
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings import ble_ota as ble_mod
from custom_components.openthings.ble_ota import (
    WppStream,
    _select_ble_device,
    _wait_for_ble_device,
    async_safe_teardown,
    compute_wpp_auth_hash,
    configure_wifi_on_stream,
    decode_probe_reply,
    decode_saved_wifi_tlv,
    decode_wifi_connect_reply,
    decode_wifi_scan_tlv,
    decode_wifi_security,
    encode_wifi_connect_payload,
    has_fresh_ble_adv,
    parse_wpp_frames,
    scan_wifi_on_stream,
    stream_ota_image,
    tlv_encode,
    wpp_encode,
)
from custom_components.openthings.const import WPP_CHAR_UUIDS


class _FakeOtaClient:
    """Simulates WSM02 WPP 0x0401/0x0402/0x0403 and delayed self-disconnect."""

    def __init__(self, stream: WppStream, total_size: int) -> None:
        self.mtu_size = 185
        self.is_connected = True
        self.stream = stream
        self.total_size = total_size
        self.writes: list[tuple[int, bool]] = []
        self.stop_notify_called = False
        self.disconnect_called = False
        self._received = 0
        self._pkts = 0

    async def write_gatt_char(self, _uuid: str, data: bytes, response: bool = False) -> None:
        # Handle 0x0401 start command
        if len(data) >= 5 and data[0] == 1 and int.from_bytes(data[1:3], "big") == 0x0401:
            reply_payload = bytes([0]) + struct.pack(">HB", 182, 15)
            self.stream.on_notify(None, bytearray(wpp_encode(0x0401, reply_payload)))
            return

        self.writes.append((len(data), response))
        self._received += len(data)
        self._pkts += 1

        if self._received >= self.total_size:
            self.stream.on_notify(None, bytearray(wpp_encode(0x0403)))

            async def _delayed_reboot() -> None:
                await asyncio.sleep(0.25)
                self.is_connected = False

            asyncio.create_task(_delayed_reboot())
        elif self._pkts % 15 == 0:
            self.stream.on_notify(None, bytearray(wpp_encode(0x0402)))

    async def stop_notify(self, _uuid: str) -> None:
        self.stop_notify_called = True

    async def disconnect(self) -> None:
        self.disconnect_called = True
        self.is_connected = False


def test_wpp_framing_and_probe_reply() -> None:
    mac_bytes = bytes.fromhex("aabbccddeeff")
    h = compute_wpp_auth_hash(b"1234567890abcdef", mac_bytes, "kl_secret_val")
    assert len(h) == 20

    def _pstr(val: str) -> bytes:
        raw = val.encode("utf-8")
        return bytes([len(raw)]) + raw

    probe_tlv = (
        (1).to_bytes(2, "big")
        + (0x003F).to_bytes(2, "big")
        + _pstr("Sleep 10")
        + _pstr("00:24:e4:aa:bb:cc")
        + _pstr("0123456789abcdef")
        + (1).to_bytes(4, "big")
        + _pstr("1441909")
        + (6).to_bytes(4, "big")
        + (100).to_bytes(4, "big")
        + (0).to_bytes(4, "big")
    )
    frame = wpp_encode(0x0101, tlv_encode(0x0101, probe_tlv))
    frames, rem = parse_wpp_frames(frame + b"\x01\x02")
    assert rem == "0102"
    assert len(frames) == 1
    info = decode_probe_reply(bytes.fromhex(frames[0]["tlvs"][0]["hex"]))
    assert info["vid"] == 1
    assert info["pid"] == 63
    assert info["name"] == "Sleep 10"
    assert info["mac"] == "00:24:e4:aa:bb:cc"
    assert info["hardware_version"] == 1
    assert info["mfg_id"] == "1441909"
    assert info["bootloader_version"] == 6
    assert info["firmware_version"] == 100
    assert info["rescue_version"] == 0


def test_pipelined_ota_and_post_0403_self_disconnect_wait() -> None:
    async def _run() -> None:
        # 50 chunks (~9 KB) tests multiple 15-pkt batches plus partial tail packet
        image = bytes((i % 251 for i in range(9012)))
        stream = WppStream(None, WPP_CHAR_UUIDS[0], use_response=False)
        client = _FakeOtaClient(stream, len(image))
        stream.client = client

        res = await stream_ota_image(
            client,
            stream,
            image,
            pipelined=True,
            packet_delay_ms=0,
        )
        await async_safe_teardown(client)

        assert res["ok"] is True
        assert res["sent"] == len(image)
        assert res["device_disconnected"] is True
        assert res["disconnect_wait_s"] >= 0.15
        # Packets 1..14 use write-without-response; every 15th & final packet use response=True
        assert client.writes[0][1] is False
        assert client.writes[14][1] is True
        assert client.writes[-1][1] is True
        # The device dropped BLE itself during the 0x0403 wait: notifications are not stopped on
        # the dead link, but disconnect() still runs to release the client (GitHub issue 3).
        assert client.stop_notify_called is False
        assert client.disconnect_called is True

    asyncio.run(_run())


class _FakeWifiClient:
    """Simulates WPP 0x0104, multi-frame 0x0102 scan, 0x0170 target, 0x0103 connect, and 0x0151."""

    def __init__(self, stream: WppStream, *, fail_connect: bool = False) -> None:
        self.mtu_size = 185
        self.is_connected = True
        self.stream = stream
        self.fail_connect = fail_connect
        self.owner_host = "withings.local:443"
        self.owner_mode = 1
        self._buf = bytearray()
        self.rebooted = False

    async def write_gatt_char(self, _uuid: str, data: bytes, response: bool = False) -> None:
        _ = response
        frames, rem_hex = parse_wpp_frames(bytes(self._buf) + data)
        self._buf = bytearray.fromhex(rem_hex) if rem_hex else bytearray()
        for fr in frames:
            cmd = fr["command"]
            tlvs = fr["tlvs"]
            if cmd == 0x0104:
                val = b"\x07OldHome\x08secretpw"
                self.stream.on_notify(None, bytearray(wpp_encode(0x0104, tlv_encode(0x0104, val))))
            elif cmd == 0x0102:
                ap1 = b"\x07HomeNet" + struct.pack(">bH", -64, 0x0008)
                ap2 = b"\x07HomeNet" + struct.pack(">bH", -48, 0x000C)
                ap3 = b"\x06GuestW" + struct.pack(">bH", -71, 0x0001)
                self.stream.on_notify(None, bytearray(wpp_encode(0x0102, tlv_encode(0x0103, ap1))))
                self.stream.on_notify(None, bytearray(wpp_encode(0x0102, tlv_encode(0x0103, ap2))))
                self.stream.on_notify(
                    None,
                    bytearray(wpp_encode(0x0102, tlv_encode(0x0103, ap3) + tlv_encode(0x0100, b""))),
                )
            elif cmd == 0x0170:
                raw = bytes.fromhex(tlvs[0]["hex"])
                op = raw[1]
                if op == 2:
                    self._wlen = raw[4]
                    self._wmode = raw[3]
                    self._wbuf = bytearray(self._wlen)
                    rep = bytes([1, 2, 0, self._wmode, 0])
                elif op == 3:
                    off = raw[3]
                    sl = raw[4]
                    self._wbuf[off : off + sl] = raw[5 : 5 + sl]
                    rep = bytes([1, 3, 0, self._wmode, 0])
                elif op == 4:
                    self.owner_host = bytes(self._wbuf).decode("ascii")
                    self.owner_mode = self._wmode
                    rep = bytes([1, 4, 0, self._wmode, 0])
                elif op == 5:
                    off = raw[2]
                    hb = self.owner_host.encode("ascii")
                    sl = hb[off : off + 6]
                    rep = bytes([1, 5, 0, self.owner_mode, len(hb)]) + sl
                else:
                    raise AssertionError(f"Unexpected owner op={op}")
                self.stream.on_notify(None, bytearray(wpp_encode(0x0170, tlv_encode(0x0170, rep))))
            elif cmd == 0x0103:
                if self.fail_connect:
                    st = bytes.fromhex("0201ff00 ffff ffffffff")
                    self.stream.on_notify(None, bytearray(wpp_encode(0x0103, tlv_encode(0x0106, st))))
                else:
                    st = bytes.fromhex("00000004 c0000214 0000 ffffffff")
                    bssid = bytes([6]) + bytes.fromhex("112233445566")
                    self.stream.on_notify(
                        None,
                        bytearray(wpp_encode(0x0103, tlv_encode(0x0106, st) + tlv_encode(0x010A, bssid))),
                    )
            elif cmd == 0x0151:
                self.rebooted = True
                self.stream.on_notify(None, bytearray(wpp_encode(0x0151)))
                self.is_connected = False


def test_wifi_tlv_codecs_and_reply_states() -> None:
    assert decode_wifi_security(0x01) == ("Open", False)
    assert decode_wifi_security(0x08) == ("WPA2", True)
    assert decode_wifi_security(0x0C) == ("WPA/WPA2", True)

    assert decode_saved_wifi_tlv(b"\x07HomeNet\x05mykey") == "HomeNet"
    scan_row = decode_wifi_scan_tlv(b"\x07HomeNet" + struct.pack(">bH", -55, 0x0008))
    assert scan_row == {
        "ssid": "HomeNet",
        "rssi": -55,
        "auth_flags": 0x0008,
        "security": "WPA2",
        "requires_password": True,
    }

    pl = encode_wifi_connect_payload("HomeNet", "pass1234")
    frames, _ = parse_wpp_frames(wpp_encode(0x0103, pl))
    assert frames[0]["tlvs"][0]["type"] == 0x0104
    assert bytes.fromhex(frames[0]["tlvs"][0]["hex"]) == b"\x07HomeNet\x08pass1234"

    ok_rep = decode_wifi_connect_reply(
        [
            {
                "type": 0x0106,
                "hex": "00000004 c000022a 0000 8000007b",
            }
        ]
    )
    assert ok_rep["saved"] is True
    assert ok_rep["error_code"] == ""
    assert ok_rep["target_ip"] == "192.0.2.42" and ok_rep["trial_stamp"] == 0x8000007B

    for wire, code in (
        ("00000100 ffff ffffffff", "wifi_target_lookup"),
        ("00000004 c000022a 0200 ffffffff", "wifi_hub_unreachable"),
        ("00000004 c000022a 0001 ffffffff", "wifi_association_failed"),
        ("00000004 c000022a 0003 ffffffff", "wifi_save_failed"),
        ("00000004 c000022a 00", "wifi_connect_failed"),
        ("00000000 0000 ffffffff", "wifi_hub_unreachable"),
    ):
        failure = decode_wifi_connect_reply([{"type": 0x0106, "hex": wire}])
        assert not failure["saved"] and failure["error_code"] == code

    bad_key = decode_wifi_connect_reply(
        [{"type": 0x0106, "hex": "0201ff00 ffff ffffffff"}]
    )
    assert bad_key["saved"] is False
    assert bad_key["error_code"] == "wifi_bad_key"

    no_ssid = decode_wifi_connect_reply(
        [{"type": 0x0106, "hex": "0301ff00 ffff ffffffff"}]
    )
    assert no_ssid["error_code"] == "wifi_no_ssid"

    dhcp_fail = decode_wifi_connect_reply(
        [{"type": 0x0106, "hex": (bytes([0, 1, 0, 0, 0, 0]) + struct.pack(">i", 0)).hex()}]
    )
    assert dhcp_fail["error_code"] == "wifi_dhcp_failed"

    hub_fail = decode_wifi_connect_reply(
        [{"type": 0x0106, "hex": "00000004 c000022a 01ff ffffffff"}]
    )
    assert hub_fail["saved"] is False
    assert hub_fail["error_code"] == "wifi_hub_unreachable"


def test_join_does_not_send_credentials_after_owner_failure_or_expose_payload_on_write_error():
    commands = []

    class BrokenTransport:
        async def request(self, command, payload, **kwargs):
            commands.append(command)
            raise RuntimeError(f"failed to write {payload.hex()}")

    async def go():
        stream = BrokenTransport()
        with pytest.raises(RuntimeError):
            await configure_wifi_on_stream(stream, "Network", "test-password", owner_host="192.0.2.1:8445")
        assert commands == [0x0170]
        with pytest.raises(RuntimeError) as exc:
            await configure_wifi_on_stream(stream, "Network", "test-password")
        assert commands[-1] == 0x0103
        assert b"test-password".hex() not in str(exc.value) and "test-password" not in str(exc.value)

    asyncio.run(go())


def test_wifi_scan_and_configure_on_stream() -> None:
    async def _run() -> None:
        stream = WppStream(None, WPP_CHAR_UUIDS[0], use_response=True)
        client = _FakeWifiClient(stream)
        stream.client = client

        scanned = await scan_wifi_on_stream(stream, timeout=5.0)
        assert scanned["current_ssid"] == "OldHome"
        assert [n["ssid"] for n in scanned["networks"]] == ["HomeNet", "GuestW"]
        assert scanned["networks"][0]["rssi"] == -48
        assert scanned["networks"][1]["requires_password"] is False

        client.fail_connect = True
        bad = await configure_wifi_on_stream(
            stream,
            "HomeNet",
            "wrongpass",
            reboot_after=True,
            client=client,
        )
        assert bad["saved"] is False
        assert bad["error_code"] == "wifi_bad_key"
        assert bad["reboot_sent"] is False

        client.fail_connect = False
        res = await configure_wifi_on_stream(
            stream,
            "HomeNet",
            "goodpass",
            owner_host="192.0.2.10:8445",
            owner_transport="https",
            reboot_after=True,
            client=client,
        )
        assert res["saved"] is True
        assert res["owner_updated"] is True
        assert client.owner_host == "192.0.2.10:8445"
        assert res["target_ip"] == "192.0.2.20"
        assert res["trial_stamp"] is None
        assert res["bssid"] == "11:22:33:44:55:66"
        assert res["reboot_sent"] is True
        assert res["device_disconnected"] is True

    asyncio.run(_run())


def test_owner_address_and_wifi_join_work_when_every_notification_arrives_twice() -> None:
    """GitHub issue 3: a paired mat behind a local adapter got each reply twice, and the
    second "start" reply of the address save was read as the answer to the next command."""

    async def _run() -> None:
        stream = WppStream(None, WPP_CHAR_UUIDS[0], use_response=True)
        client = _FakeWifiClient(stream)
        stream.client = client
        deliver = stream.on_notify

        def _twice(sender: object, data: bytearray) -> None:
            deliver(sender, data)
            deliver(sender, bytearray(data))

        stream.on_notify = _twice  # type: ignore[method-assign]
        res = await configure_wifi_on_stream(
            stream,
            "HomeNet",
            "goodpass",
            owner_host="192.0.2.10:8445",
            owner_transport="https",
            reboot_after=False,
            client=client,
        )
        assert res["saved"] is True
        assert res["owner_updated"] is True
        assert client.owner_host == "192.0.2.10:8445"

    asyncio.run(_run())


def test_owner_address_save_skips_a_late_copy_of_the_previous_reply() -> None:
    """A copy of the "start" reply that arrives while the first chunk is being written comes
    after the pre-send purge; only the reply that echoes the chunk command may answer it."""

    async def _run() -> None:
        stream = WppStream(None, WPP_CHAR_UUIDS[0], use_response=True)
        client = _FakeWifiClient(stream)
        stream.client = client
        deliver = stream.on_notify
        prev: list[bytes] = []

        def _late_copy(sender: object, data: bytearray) -> None:
            if bytes(data[1:3]) == b"\x01\x70":  # an owner reply; byte 10 is the echoed operation
                if prev and prev[0][10] == 2 and data[10] == 3:
                    deliver(sender, bytearray(prev[0]))
                prev[:] = [bytes(data)]
            deliver(sender, data)

        stream.on_notify = _late_copy  # type: ignore[method-assign]
        res = await configure_wifi_on_stream(
            stream,
            "HomeNet",
            "goodpass",
            owner_host="192.0.2.10:8445",
            owner_transport="https",
            reboot_after=False,
            client=client,
        )
        assert res["owner_updated"] is True
        assert client.owner_host == "192.0.2.10:8445"

    asyncio.run(_run())


def test_cleanup_still_disconnects_a_client_whose_link_already_dropped() -> None:
    """With a local adapter, disconnect() is what closes bleak's D-Bus connection; skipping it
    once the mat rebooted left a notification subscription that doubled the next session."""

    class _DroppedClient:
        is_connected = False
        services = None

        def __init__(self) -> None:
            self.disconnects = 0

        async def disconnect(self) -> None:
            self.disconnects += 1

    client = _DroppedClient()
    asyncio.run(async_safe_teardown(client, "AA:BB:CC:DD:EE:FF"))
    assert client.disconnects == 1


def test_ble_adv_freshness_and_preferred_fallback() -> None:
    from types import SimpleNamespace

    addr = "00:24:E4:AA:BB:CD"
    fake_now = [1000.0]

    class _FakeTime:
        @staticmethod
        def monotonic() -> float:
            return fake_now[0]

    def _sdev(source: str, rssi: int, seen_at: float) -> Any:
        return SimpleNamespace(
            scanner=SimpleNamespace(
                source=source,
                discovered_device_timestamps={addr: seen_at},
            ),
            ble_device=SimpleNamespace(name=addr),
            advertisement=SimpleNamespace(rssi=rssi),
        )

    scanners_holder: list[Any] = []
    last_info_holder: list[Any] = [None]

    class _FakeBluetooth:
        @staticmethod
        def async_scanner_devices_by_address(_hass: Any, _addr: str, connectable: bool = True) -> list[Any]:
            _ = connectable
            return list(scanners_holder)

        @staticmethod
        def async_last_service_info(_hass: Any, _addr: str, connectable: bool = True) -> Any:
            _ = connectable
            return last_info_holder[0]

    orig_bt = ble_mod.bluetooth
    orig_time = ble_mod.time
    try:
        ble_mod.bluetooth = _FakeBluetooth  # type: ignore[assignment]
        ble_mod.time = _FakeTime  # type: ignore[assignment]

        # 1. Stale cache (>25s old) is rejected everywhere
        scanners_holder[:] = [_sdev("54:32:04:3E:F6:0E", -55, 950.0)]
        last_info_holder[0] = SimpleNamespace(
            device=SimpleNamespace(name=addr),
            source="54:32:04:3E:F6:0E",
            rssi=-55,
            name=addr,
            time=950.0,
        )
        assert has_fresh_ble_adv(object(), addr, max_age_s=25.0) is False
        dev, _ = _select_ble_device(object(), addr, "", min_seen_time=975.0)
        assert dev is None

        # 2. Fresh advertisement on secondary proxy fallback triggers even if preferred doesn't see it
        scanners_holder.append(_sdev("9C:13:9E:CC:21:7A", -85, 998.0))
        assert has_fresh_ble_adv(object(), addr, max_age_s=25.0) is True

        async def _run_wait() -> dict[str, Any]:
            # Deadline 0.05s forces quick fallback without sleeping 5s
            _d, meta = await _wait_for_ble_device(
                object(),
                addr,
                wait_seconds=0,
                preferred_source="54:32:04:3E:F6:0E",
            )
            return meta

        meta = asyncio.run(_run_wait())
        assert meta["source"] == "9C:13:9E:CC:21:7A"
        assert meta["rssi"] == -85

        # 3. Multiple fresh proxies without preferred_source picks strongest RSSI
        scanners_holder.append(_sdev("D4:D4:DA:9D:40:8A", -68, 999.0))
        best_dev, best_meta = _select_ble_device(object(), addr, "", min_seen_time=975.0)
        assert best_dev is not None
        assert best_meta["source"] == "D4:D4:DA:9D:40:8A"
    finally:
        ble_mod.bluetooth = orig_bt
        ble_mod.time = orig_time


def test_provision_v103_safe_order_and_0134_codec() -> None:
    from custom_components.openthings.ble_ota import (
        async_provision_v103_on_ble,
        encode_account_secret_set,
    )

    payload = encode_account_secret_set(42, "00112233445566778899aabbccddeeff")
    frames, _rem = parse_wpp_frames(wpp_encode(0x0134, payload))
    assert len(frames) == 1
    assert frames[0]["command"] == 0x0134
    tlvs = {t["type"]: bytes.fromhex(t["hex"]) for t in frames[0]["tlvs"]}
    assert tlvs[0x0135][:4] == (42).to_bytes(4, "big")
    assert tlvs[0x0135][4] == 32
    assert tlvs[0x0136][0] == 32

    async def _run_wifi_failure_aborts_before_0134() -> None:
        cmds: list[int] = []

        class _MockStream:
            def __init__(self) -> None:
                self.mode = 1

            async def request(self, cmd: int, payload: bytes = b"", timeout: float = 8.0) -> dict[str, Any]:
                cmds.append(cmd)
                if cmd == 0x0170:
                    val = payload[4:]
                    op = val[1]
                    if op == 2:
                        self.mode = val[3]
                    if op == 5:  # readback slice
                        host_b = b"192.0.2.10:8445"
                        off = val[2]
                        chunk = host_b[off : off + 6]
                        return {"tlvs": [{"type": 0x0170, "hex": (bytes([1, 5, 0, self.mode, len(host_b)]) + chunk).hex()}]}
                    return {"tlvs": [{"type": 0x0170, "hex": bytes([1, op, 0, self.mode, 0]).hex()}]}
                return {"tlvs": []}

        async def _fake_connect(*_args: Any, **_kwargs: Any):
            return object(), _MockStream(), {"source": "proxy1"}, {"firmware_version": 103}

        async def _fake_wifi_fail(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"ok": True, "saved": False, "status": 3, "error": "wrong_password"}

        orig_conn = ble_mod._connect_and_auth
        orig_wifi = ble_mod.configure_wifi_on_stream
        orig_td = ble_mod.async_safe_teardown
        ble_mod._connect_and_auth = _fake_connect  # type: ignore[assignment]
        ble_mod.configure_wifi_on_stream = _fake_wifi_fail  # type: ignore[assignment]

        async def _noop(_c: Any, _address: str = "") -> None:
            return None

        ble_mod.async_safe_teardown = _noop  # type: ignore[assignment]
        try:
            res = await async_provision_v103_on_ble(
                object(),  # type: ignore[arg-type]
                "AA:BB:CC:DD:EE:67",
                allow_noauth=True,
                owner_host="192.0.2.10:8445",
                ssid="Home24",
                password="bad",
                set_account_secret=True,
                user_id=7,
                new_kl_secret="aa" * 16,
                send_setup_ok=True,
                reboot_after=True,
            )
            assert res["saved"] is False
            assert res["account_secret_set"] is False
            assert res["setup_ok_sent"] is False
            assert 0x0134 not in cmds
            assert 0x0113 not in cmds
            assert 0x0151 not in cmds
        finally:
            ble_mod._connect_and_auth = orig_conn
            ble_mod.configure_wifi_on_stream = orig_wifi
            ble_mod.async_safe_teardown = orig_td

    asyncio.run(_run_wifi_failure_aborts_before_0134())
