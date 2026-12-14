"""Tests for local Wi-Fi chunked OTA staging, download serving, and BLE exclude filtering."""

from __future__ import annotations

import asyncio
import hashlib
import ssl
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings import ble_ota as ble_mod
from custom_components.openthings.ble_ota import _select_ble_device, _wait_for_ble_device
from custom_components.openthings.const import MODEL_WSM02
from custom_components.openthings.hub import OpenThingsHub
from tests.test_hub import TEST_MAC, TEST_SECRET, _raw_http_exchange


def _fake_wsm2_image(version: int = 104, size: int = 12288) -> bytes:
    buf = bytearray(size)
    buf[0:4] = b"WSM2"
    struct.pack_into("<I", buf, 8, version)
    for i in range(16, size):
        buf[i] = (i * 37 + version) & 0xFF
    return bytes(buf)


async def _raw_fw_request(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    method: str,
    path_and_query: str,
    range_header: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    lines = [
        f"{method} {path_and_query} HTTP/1.1",
        "Host: 127.0.0.1",
        "User-Agent: Mozilla/4.0",
    ]
    if range_header:
        lines.append(f"Range: {range_header}")
    lines.append("Connection: keep-alive")
    req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    writer.write(req)
    await writer.drain()

    status_line = await reader.readline()
    status_code = int(status_line.split()[1])
    headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        k, _, v = line.decode("ascii").partition(":")
        headers[k.strip().lower()] = v.strip()

    body = b""
    if method != "HEAD" and "content-length" in headers:
        clen = int(headers["content-length"])
        if clen > 0:
            body = await reader.readexactly(clen)
    return status_code, headers, body


def test_wifi_ota_stage_offer_range_serve_and_verify(tmp_path: Path) -> None:
    image = _fake_wsm2_image(version=104, size=10000)
    sha256_hex = hashlib.sha256(image).hexdigest()
    sha1_hex = hashlib.sha1(image).hexdigest()

    async def _run() -> None:
        hub = OpenThingsHub(
            None,
            lan_host="127.0.0.1",
            tls_port=0,
            http_port=0,
            enable_http=True,
            certs_dir=tmp_path / "certs",
            device_configs=[
                {
                    "mac": TEST_MAC,
                    "name": "Sleep 10",
                    "model": MODEL_WSM02,
                    "secret": TEST_SECRET,
                    "user_id": 42,
                    "user_name": "Alex",
                }
            ],
        )
        await hub.async_start()
        try:
            try:
                hub.stage_wifi_ota(TEST_MAC, image, expected_sha256="0" * 64)
                raise AssertionError("expected ValueError for mismatched sha256")
            except ValueError:
                pass

            meta = hub.stage_wifi_ota(
                TEST_MAC, image, expected_sha256=sha256_hex, transport="https"
            )
            assert "image" not in meta
            assert meta["target_version"] == 104
            assert meta["sha1"] == sha1_hex
            assert meta["size"] == len(image)
            assert meta["url"].startswith(f"https://127.0.0.1:{hub.bound_tls_port}/fw/")
            parsed = urlparse(meta["url"])
            fw_path = f"{parsed.path}?{parsed.query}"

            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", hub.bound_tls_port, ssl=ctx
            )
            try:
                # 1. Session offer triggers on currentfw=103 and respects max_offers=3
                for expected_offer in (1, 2, 3):
                    _, r_once = await _raw_http_exchange(reader, writer, "/once", {"action": "get"})
                    nonce = r_once["body"]["once"]
                    digest = hashlib.sha256(
                        f"{TEST_MAC}:{TEST_SECRET}:{nonce}".encode()
                    ).hexdigest()
                    _, r_sess = await _raw_http_exchange(
                        reader,
                        writer,
                        "/session",
                        {
                            "action": "new",
                            "auth": TEST_MAC,
                            "hash": digest,
                            "currentfw": 103,
                            "hashmethod": "sha256",
                        },
                    )
                    syp = r_sess["body"]["syp"]
                    assert syp["blc"] == meta["url"]
                    assert syp["sha1"] == sha1_hex
                    assert hub.get_wifi_ota_status(TEST_MAC)["offers"] == expected_offer

                # 2. Chunked HEAD + Range GET sequence over TLS keep-alive
                st_h, h_h, b_h = await _raw_fw_request(reader, writer, "HEAD", fw_path)
                assert st_h == 200
                assert int(h_h["content-length"]) == len(image)
                assert h_h["accept-ranges"] == "bytes"
                assert b_h == b""

                st_1, h_1, b_1 = await _raw_fw_request(
                    reader, writer, "GET", fw_path, "bytes=0-4095"
                )
                assert st_1 == 206
                assert h_1["content-range"] == f"bytes 0-4095/{len(image)}"
                assert b_1 == image[0:4096]

                st_2, h_2, b_2 = await _raw_fw_request(
                    reader, writer, "GET", fw_path, "bytes=4096-15000"
                )
                assert st_2 == 206
                assert h_2["content-range"] == f"bytes 4096-{len(image) - 1}/{len(image)}"
                assert b_2 == image[4096:]
                assert hub.get_wifi_ota_status(TEST_MAC)["completed"] is True

                st_404, _, _ = await _raw_fw_request(reader, writer, "GET", "/fw/deadbeef?v=1")
                assert st_404 == 404

                # 3. 4th session still on 103 clears after max_offers=3
                _, r_once4 = await _raw_http_exchange(reader, writer, "/once", {"action": "get"})
                n4 = r_once4["body"]["once"]
                d4 = hashlib.sha256(f"{TEST_MAC}:{TEST_SECRET}:{n4}".encode()).hexdigest()
                _, r_sess4 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/session",
                    {
                        "action": "new",
                        "auth": TEST_MAC,
                        "hash": d4,
                        "currentfw": 103,
                        "hashmethod": "sha256",
                    },
                )
                assert "blc" not in r_sess4["body"]["syp"]
                assert hub.get_wifi_ota_status(TEST_MAC) is None

                # 4. Re-stage and report currentfw == 104 clears immediately upon boot sync
                hub.stage_wifi_ota(TEST_MAC, image, transport="http")
                assert hub.get_wifi_ota_status(TEST_MAC) is not None
                _, r_once5 = await _raw_http_exchange(reader, writer, "/once", {"action": "get"})
                n5 = r_once5["body"]["once"]
                d5 = hashlib.sha256(f"{TEST_MAC}:{TEST_SECRET}:{n5}".encode()).hexdigest()
                _, r_sess5 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/session",
                    {
                        "action": "new",
                        "auth": TEST_MAC,
                        "hash": d5,
                        "currentfw": 104,
                        "hashmethod": "sha256",
                    },
                )
                assert "blc" not in r_sess5["body"]["syp"]
                assert hub.get_wifi_ota_status(TEST_MAC) is None
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            await hub.async_stop()

    asyncio.run(_run())


def test_wifi_ota_session_close_nudge_triggers_reopen_and_delete(tmp_path: Path) -> None:
    image = _fake_wsm2_image(version=104, size=10000)

    async def _run() -> None:
        hub = OpenThingsHub(
            None,
            lan_host="127.0.0.1",
            tls_port=0,
            http_port=0,
            enable_http=False,
            certs_dir=tmp_path / "certs",
            device_configs=[
                {
                    "mac": TEST_MAC,
                    "name": "Sleep 10",
                    "model": MODEL_WSM02,
                    "secret": TEST_SECRET,
                    "user_id": 42,
                    "user_name": "Alex",
                }
            ],
        )
        await hub.async_start()
        try:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", hub.bound_tls_port, ssl=ctx
            )
            try:
                _, r_once = await _raw_http_exchange(reader, writer, "/once", {"action": "get"})
                nonce = r_once["body"]["once"]
                digest = hashlib.sha256(f"{TEST_MAC}:{TEST_SECRET}:{nonce}".encode()).hexdigest()
                _, r_sess = await _raw_http_exchange(
                    reader,
                    writer,
                    "/session",
                    {
                        "action": "new",
                        "auth": TEST_MAC,
                        "hash": digest,
                        "currentfw": 103,
                        "hashmethod": "sha256",
                    },
                )
                sid = r_sess["body"]["sessionid"]

                hub.stage_wifi_ota(TEST_MAC, image, transport="https")

                # 1. With offers=0, first /v2/measure nudges 2555 once to reopen session
                _, r_m1 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/measure",
                    {"action": "store", "sessionid": sid, "measuregrps": "[]"},
                )
                assert r_m1["status"] == 2555
                assert hub.get_wifi_ota_status(TEST_MAC)["reopen_nudges"] == 1

                # Retry without intervening session new returns normal status=0
                _, r_m2 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/measure",
                    {"action": "store", "sessionid": sid, "measuregrps": "[]"},
                )
                assert r_m2["status"] == 0

                # 2. After session new (offers=1), next sub-request returns 2555 once to trigger /session?action=delete
                _, r_once2 = await _raw_http_exchange(reader, writer, "/once", {"action": "get"})
                n2 = r_once2["body"]["once"]
                d2 = hashlib.sha256(f"{TEST_MAC}:{TEST_SECRET}:{n2}".encode()).hexdigest()
                _, r_sess2 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/session",
                    {
                        "action": "new",
                        "auth": TEST_MAC,
                        "hash": d2,
                        "currentfw": 103,
                        "hashmethod": "sha256",
                    },
                )
                sid2 = r_sess2["body"]["sessionid"]
                assert "blc" in r_sess2["body"]["syp"]

                _, r_m3 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/measure",
                    {"action": "store", "sessionid": sid2, "measuregrps": "[]"},
                )
                assert r_m3["status"] == 2555
                assert hub.get_wifi_ota_status(TEST_MAC)["close_nudges"] == 1

                # No repeat nudge for the same offer
                _, r_m4 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/measure",
                    {"action": "store", "sessionid": sid2, "measuregrps": "[]"},
                )
                assert r_m4["status"] == 0

                # Simulate download progress; never nudges once bytes_served > 0
                hub._wifi_ota[TEST_MAC]["bytes_served"] = 4096
                hub._wifi_ota[TEST_MAC]["close_nudges"] = 0
                _, r_m5 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/measure",
                    {"action": "store", "sessionid": sid2, "measuregrps": "[]"},
                )
                assert r_m5["status"] == 0
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            await hub.async_stop()

    asyncio.run(_run())


def test_ble_exclude_sources_skips_failed_proxy() -> None:
    addr = "00:24:E4:AA:BB:67"

    def _sdev(source: str, rssi: int, seen_at: float) -> SimpleNamespace:
        return SimpleNamespace(
            scanner=SimpleNamespace(
                source=source,
                discovered_device_timestamps={addr: seen_at},
            ),
            ble_device=SimpleNamespace(name=addr),
            advertisement=SimpleNamespace(rssi=rssi),
        )

    scanners = [
        _sdev("D4:D4:DA:9D:40:8A", -62, 999.0),
        _sdev("48:CA:43:B6:94:6E", -74, 999.0),
    ]

    class _FakeBluetooth:
        @staticmethod
        def async_scanner_devices_by_address(_hass: object, _addr: str, connectable: bool = True) -> list[SimpleNamespace]:
            _ = connectable
            return list(scanners)

        @staticmethod
        def async_last_service_info(_hass: object, _addr: str, connectable: bool = True) -> None:
            _ = connectable
            return None

    class _FakeTime:
        @staticmethod
        def monotonic() -> float:
            return 1000.0

    orig_bt = ble_mod.bluetooth
    orig_time = ble_mod.time
    try:
        ble_mod.bluetooth = _FakeBluetooth  # type: ignore[assignment]
        ble_mod.time = _FakeTime  # type: ignore[assignment]

        dev, meta = _select_ble_device(
            object(), addr, "", min_seen_time=990.0, exclude_sources={"D4:D4:DA:9D:40:8A"}
        )
        assert dev is not None
        assert meta["source"] == "48:CA:43:B6:94:6E"

        _d2, m2 = asyncio.run(
            _wait_for_ble_device(
                object(),
                addr,
                wait_seconds=0,
                min_seen_time=990.0,
                exclude_sources={"D4:D4:DA:9D:40:8A"},
            )
        )
        assert m2["source"] == "48:CA:43:B6:94:6E"
    finally:
        ble_mod.bluetooth = orig_bt
        ble_mod.time = orig_time


def test_wait_for_ble_device_fast_rssi_and_short_settle() -> None:
    addr = "00:24:E4:AA:BB:67"

    def _sdev(source: str, rssi: int, seen_at: float) -> SimpleNamespace:
        return SimpleNamespace(
            scanner=SimpleNamespace(
                source=source,
                discovered_device_timestamps={addr: seen_at},
            ),
            ble_device=SimpleNamespace(name=addr),
            advertisement=SimpleNamespace(rssi=rssi),
        )

    class _FakeBluetooth:
        scanners: list[SimpleNamespace] = []

        @classmethod
        def async_scanner_devices_by_address(
            cls, _hass: object, _addr: str, connectable: bool = True
        ) -> list[SimpleNamespace]:
            _ = connectable
            return list(cls.scanners)

        @staticmethod
        def async_last_service_info(
            _hass: object, _addr: str, connectable: bool = True
        ) -> None:
            _ = connectable
            return None

    class _FakeTime:
        now = 1000.0

        @classmethod
        def monotonic(cls) -> float:
            return cls.now

    sleep_calls: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleep_calls.append(delay)
        _FakeTime.now += delay
        if len(sleep_calls) == 1 and len(_FakeBluetooth.scanners) == 1:
            _FakeBluetooth.scanners.append(_sdev("D4:D4:DA:9D:40:8A", -62, _FakeTime.now))

    orig_bt = ble_mod.bluetooth
    orig_time = ble_mod.time
    orig_sleep = ble_mod.asyncio.sleep
    try:
        ble_mod.bluetooth = _FakeBluetooth  # type: ignore[assignment]
        ble_mod.time = _FakeTime  # type: ignore[assignment]
        ble_mod.asyncio.sleep = _fake_sleep  # type: ignore[assignment]

        # 1. Strong RSSI (-62) returns immediately with zero settle sleep
        _FakeTime.now = 1000.0
        sleep_calls.clear()
        _FakeBluetooth.scanners = [_sdev("D4:D4:DA:9D:40:8A", -62, 1000.0)]
        _, meta_strong = asyncio.run(_wait_for_ble_device(object(), addr, wait_seconds=10))
        assert meta_strong["source"] == "D4:D4:DA:9D:40:8A"
        assert sleep_calls == []

        # 2. Weak RSSI (-78) settles for <= 0.3s and picks stronger proxy arriving during settle
        _FakeTime.now = 2000.0
        sleep_calls.clear()
        _FakeBluetooth.scanners = [_sdev("48:CA:43:B6:94:6E", -78, 2000.0)]
        _, meta_weak = asyncio.run(_wait_for_ble_device(object(), addr, wait_seconds=10))
        assert len(sleep_calls) == 1
        assert sleep_calls[0] <= 0.3
        assert meta_weak["source"] == "D4:D4:DA:9D:40:8A"
    finally:
        ble_mod.bluetooth = orig_bt
        ble_mod.time = orig_time
        ble_mod.asyncio.sleep = orig_sleep


def test_hardware_setting_change_nudges_session_reopen_once(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = OpenThingsHub(
            None,
            lan_host="127.0.0.1",
            tls_port=0,
            http_port=0,
            enable_http=False,
            certs_dir=tmp_path / "certs",
            device_configs=[
                {
                    "mac": TEST_MAC,
                    "name": "Sleep 10",
                    "model": MODEL_WSM02,
                    "secret": TEST_SECRET,
                    "user_id": 42,
                    "user_name": "Alex",
                }
            ],
        )
        await hub.async_start()
        try:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", hub.bound_tls_port, ssl=ctx
            )
            try:

                async def new_session() -> dict:
                    _, r_once = await _raw_http_exchange(
                        reader, writer, "/once", {"action": "get"}
                    )
                    nonce = r_once["body"]["once"]
                    digest = hashlib.sha256(
                        f"{TEST_MAC}:{TEST_SECRET}:{nonce}".encode()
                    ).hexdigest()
                    _, r = await _raw_http_exchange(
                        reader,
                        writer,
                        "/session",
                        {
                            "action": "new",
                            "auth": TEST_MAC,
                            "hash": digest,
                            "currentfw": 103,
                            "hashmethod": "sha256",
                        },
                    )
                    return r

                async def measure(sid: str) -> int:
                    _, r = await _raw_http_exchange(
                        reader,
                        writer,
                        "/v2/measure",
                        {"action": "store", "sessionid": sid, "measuregrps": "[]"},
                    )
                    return r["status"]

                r0 = await new_session()
                sid = r0["body"]["sessionid"]
                assert r0["body"]["ind"]["mm"] is False
                assert await measure(sid) == 0

                # Unchanged value: no nudge.
                current = hub.devices[TEST_MAC].hardware_settings["microphone_snoring"]
                hub.set_hardware_setting(TEST_MAC, "microphone_snoring", current)
                assert await measure(sid) == 0

                # Changed value: exactly one nudge, then a new session carries it.
                hub.set_hardware_setting(TEST_MAC, "microphone_snoring", not current)
                assert await measure(sid) == 2555
                assert await measure(sid) == 0
                hub.set_hardware_setting(TEST_MAC, "microphone_snoring", current)
                hub.set_hardware_setting(TEST_MAC, "microphone_snoring", not current)
                r1 = await new_session()
                assert r1["body"]["ind"]["mm"] is current
                sid1 = r1["body"]["sessionid"]
                assert await measure(sid1) == 0

                # Binary debug upload is never nudged.
                hub.set_hardware_setting(TEST_MAC, "microphone_snoring", current)

                class _Req:
                    query = {"type": "4"}
                    headers = {"Session-Id": sid1}
                    content_type = "application/x-binary"
                    remote = "127.0.0.1"

                    async def read(self) -> bytes:
                        return b"\x00" * 16

                resp = await hub._handle_binary_upload(_Req(), 0.0)  # type: ignore[arg-type]
                assert b'"status": 0' in resp.body or b'"status":0' in resp.body
                assert await measure(sid1) == 2555
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            await hub.async_stop()

    asyncio.run(_run())
