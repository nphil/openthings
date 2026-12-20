"""A setup on a plain Bluetooth adapter works or fails fast with a useful answer; it never hangs."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_ble_channel import ADDRESS, LAYOUT_2, _connect, _FakeMat  # noqa: E402

from custom_components.openthings import ble_ota as ble_mod  # noqa: E402
from custom_components.openthings import onboarding as onb_mod  # noqa: E402
from custom_components.openthings.ble_ota import (  # noqa: E402
    BleAdapterRefusedError,
    BleBusyError,
    BleSetupTimeoutError,
    BleStepTimeoutError,
    WppStream,
    setup_trail,
    trail_note,
    wpp_encode,
)
from custom_components.openthings.onboarding import (  # noqa: E402
    OpenThingsOnboardingManager,
    classify_onboarding_error,
    is_wsm02_image,
)


class _BluezError(Exception):
    """What dbus-fast raises for a refused pairing."""

    def __str__(self) -> str:
        return "[org.bluez.Error.AuthenticationFailed] Authentication Failed"


class _HangingNotifyMat(_FakeMat):
    async def start_notify(self, uuid: str, callback: Any) -> None:
        await asyncio.Event().wait()


class _PairingMat(_FakeMat):
    """Refuses the first write for lack of a secure link, then never finishes pairing."""

    def __init__(self, *args: Any, pair_hangs: bool = True, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pair_hangs = pair_hangs

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
        raise _BluezError()

    async def pair(self) -> None:
        if self.pair_hangs:
            await asyncio.Event().wait()
        raise _BluezError()


def test_a_notification_that_never_turns_on_fails_fast_and_releases_the_link(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _HangingNotifyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.05)

    started = time.monotonic()
    with pytest.raises(BleStepTimeoutError) as caught:
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert time.monotonic() - started < 5
    assert "notifications" in caught.value.step
    assert mat.is_connected is False, "the Bluetooth link is dropped, not left open"
    code, message, advice = classify_onboarding_error(caught.value, "preflight")
    assert code == "ble_stalled" and "notifications" in message
    assert "Bluetooth proxy" in advice and "firmware" not in advice.lower()


def test_pairing_that_never_finishes_fails_fast_with_the_adapter_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _PairingMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    monkeypatch.setattr(ble_mod, "PAIR_TIMEOUT_S", 0.05)

    with pytest.raises(BleStepTimeoutError) as caught:
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert caught.value.step == "Pairing"
    assert mat.is_connected is False
    assert classify_onboarding_error(caught.value, "preflight")[0] == "ble_stalled"


def test_a_refused_pairing_is_an_adapter_problem_not_a_missing_firmware_or_key(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _PairingMat(*LAYOUT_2, pair_hangs=False)
    _connect(monkeypatch, mat)

    with pytest.raises(BleAdapterRefusedError) as caught:
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    wrapped = RuntimeError("Bluetooth connection failed")
    wrapped.__cause__ = caught.value
    code, message, advice = classify_onboarding_error(wrapped, "preflight")
    assert code == "ble_adapter_refused"
    assert "resetting the mat will not help" in advice.lower() and "Bluetooth proxy" in advice
    assert "authenticationfailed" in message


def test_the_connector_advice_text_is_not_mistaken_for_a_firmware_problem() -> None:
    class BleakConnectionError(Exception):
        __module__ = "bleak_retry_connector"

    err = BleakConnectionError("Failed to connect. Try moving the adapter closer, or update the firmware of the device")
    code, _message, _advice = classify_onboarding_error(err, "preflight")
    assert code == "ble_adapter_error"


def test_cancelling_a_setup_drops_the_link(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _HangingNotifyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)

    async def _run() -> None:
        task = asyncio.create_task(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
        for _ in range(20):
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run())
    assert mat.is_connected is False


def test_the_whole_first_check_has_one_deadline_and_says_where_it_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _stuck(*_a: Any, **_k: Any) -> Any:
        trail_note(ADDRESS, "turning notifications on")
        await asyncio.Event().wait()

    monkeypatch.setattr(ble_mod, "_connect_and_auth", _stuck)

    started = time.monotonic()
    with pytest.raises(BleSetupTimeoutError) as caught:
        asyncio.run(ble_mod.async_probe_for_onboarding(None, ADDRESS, wait_seconds=0, deadline_s=0.1))
    assert time.monotonic() - started < 5
    assert "turning notifications on" in caught.value.last_step
    trail = setup_trail(ADDRESS)
    assert trail is not None and trail["running"] is False
    assert classify_onboarding_error(caught.value, "preflight")[0] == "ble_stalled"


def test_a_second_task_for_the_same_mat_is_refused_instead_of_piling_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ble_mod, "LOCK_WAIT_S", 0.05)

    async def _run() -> None:
        async with ble_mod._ble_session(ADDRESS):
            with pytest.raises(BleBusyError):
                async with ble_mod._ble_session(ADDRESS):
                    pass

    asyncio.run(_run())
    code = classify_onboarding_error(BleBusyError("busy"), "preflight")[0]
    assert code == "ble_busy"


def _client(mtu_before: int, mtu_after: int) -> SimpleNamespace:
    backend = SimpleNamespace(_mtu_size=None)

    async def _acquire() -> None:
        backend._mtu_size = mtu_after

    backend._acquire_mtu = _acquire
    return SimpleNamespace(_backend=backend, mtu_size=mtu_before)


def test_the_real_packet_size_is_read_from_a_local_adapter() -> None:
    client = _client(23, 185)

    class _Live(SimpleNamespace):
        @property
        def mtu_size(self) -> int:  # BlueZ says 23 until the MTU has been acquired
            return self._backend._mtu_size or 23

    live = _Live(_backend=client._backend)
    assert asyncio.run(ble_mod._ensure_mtu(live)) == 185


def test_a_link_whose_packet_size_cannot_be_read_stays_on_safe_20_byte_writes() -> None:
    backend = SimpleNamespace(_mtu_size=None)

    async def _fail() -> None:
        raise OSError("no socket")

    backend._acquire_mtu = _fail
    client = SimpleNamespace(_backend=backend, mtu_size=23)
    assert asyncio.run(ble_mod._ensure_mtu(client)) == 23


@pytest.mark.parametrize("mtu", [23, 185])
def test_a_setup_frame_is_split_by_the_packet_size_and_a_split_reply_is_reassembled(mtu: int) -> None:
    writes: list[bytes] = []

    class _Client:
        mtu_size = mtu

        async def write_gatt_char(self, _uuid: str, data: bytes, response: bool = False) -> None:
            writes.append(bytes(data))

    stream = WppStream(_Client(), "char", use_response=True)
    payload = bytes(range(60))
    asyncio.run(stream.send(0x0101, payload))
    frame = wpp_encode(0x0101, payload)
    assert b"".join(writes) == frame
    assert max(len(w) for w in writes) <= max(20, mtu - 3)
    assert len(writes) == -(-len(frame) // max(20, mtu - 3))

    reply = wpp_encode(0x0101, bytes(range(40)))
    for i in range(0, len(reply), 20):
        stream.on_notify(None, bytearray(reply[i : i + 20]))
    assert stream._frames and stream._frames[0]["command"] == 0x0101


def test_only_real_firmware_images_are_picked_by_name_pattern_and_header(tmp_path: Path) -> None:
    folder = tmp_path / "fw"
    folder.mkdir()

    def _image(version: int, header: str) -> bytes:
        raw = bytearray(8192)
        raw[8:12] = version.to_bytes(4, "little")
        raw[0:4] = b"WSM2" if header == "marker" else len(raw).to_bytes(4, "little")
        return bytes(raw)

    (folder / "wsm02_yow_105.bin").write_bytes(_image(105, "marker"))
    (folder / "wsm02_yow_116.bin").write_bytes(_image(116, "length"))  # a real image: its own length first
    (folder / "wsm02_yow_117.bin").write_bytes(b"\x00" * 8192)  # not an image
    (folder / "wsm02_yow_118.txt").write_bytes(_image(118, "marker"))  # wrong name

    artifact, raw = onb_mod._scan_firmware_sync([folder])
    assert artifact is not None and artifact.version == 116 and artifact.filename == "wsm02_yow_116.bin"
    assert raw is not None and is_wsm02_image(raw)
    assert onb_mod._scan_firmware_sync([tmp_path / "none"]) == (None, None)


def test_plain_http_is_refused_when_it_is_switched_off() -> None:
    hub = SimpleNamespace(lan_host="192.0.2.10", enable_http=False, bound_http_port=0, tls_port=8445, http_port=8085)
    with pytest.raises(RuntimeError, match="Plain HTTP is switched off"):
        onb_mod._format_owner_host(hub, "http")


def test_the_session_keeps_its_keys_and_password_out_of_its_printout() -> None:
    session = onb_mod.OnboardingSession(
        ble_address=ADDRESS, secret="s3cretsecret", kl_secret="kl-s3cret", password="wifi-pass-word"
    )
    text = repr(session)
    for private in ("s3cretsecret", "kl-s3cret", "wifi-pass-word"):
        assert private not in text


def test_cancelling_the_first_check_stops_it_and_answers_cancelled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    started = asyncio.Event()
    stopped: list[bool] = []

    async def _probe(*_a: Any, **_k: Any) -> dict[str, Any]:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(True)
        return {}

    class _Hass:
        def __init__(self) -> None:
            self.config = SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p)))
            self.data: dict[str, Any] = {}

        def async_create_task(self, coro: Any) -> asyncio.Task[Any]:
            return asyncio.create_task(coro)

    mgr = OpenThingsOnboardingManager(_Hass())  # type: ignore[arg-type]
    monkeypatch.setattr(mgr, "_probe_candidate", lambda addr, **_k: _probe())

    async def _run() -> dict[str, Any]:
        caller = asyncio.create_task(mgr.async_probe_candidate(ADDRESS))
        await started.wait()
        assert mgr.async_cancel_probe(ADDRESS.lower()) is True
        return await caller

    result = asyncio.run(_run())
    assert result["ok"] is False and result["error_code"] == "cancelled"
    assert stopped == [True]
    assert mgr.async_cancel_probe(ADDRESS) is False


def test_first_check_keeps_the_mat_when_the_wifi_scan_never_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _FakeMat(*LAYOUT_2)
    _connect(monkeypatch, mat)

    async def _scan_hangs(_stream: Any, **_k: Any) -> Any:
        raise TimeoutError("Timed out waiting for end of Wi-Fi scan")

    monkeypatch.setattr(ble_mod, "scan_wifi_on_stream", _scan_hangs)
    res = asyncio.run(ble_mod.async_probe_for_onboarding(None, ADDRESS, wait_seconds=0))
    assert res["ok"] is True and res["firmware_version"] == 6201
    assert res["aps"] == [] and "Type the network name" in res["scan_warning"]
    assert mat.is_connected is False


def test_a_wifi_scan_without_an_end_marker_still_returns_the_networks_it_got() -> None:
    from custom_components.openthings.ble_ota import scan_wifi_on_stream, tlv_encode

    ssid = b"Home"
    item = bytes([len(ssid)]) + ssid + (-50).to_bytes(1, "big", signed=True) + b"\x00"

    class _Stream:
        def __init__(self) -> None:
            self.calls = 0

        async def request(self, *_a: Any, **_k: Any) -> Any:
            raise TimeoutError

        async def send(self, *_a: Any, **_k: Any) -> None:
            return None

        async def wait_frame(self, *_a: Any, **_k: Any) -> Any:
            self.calls += 1
            if self.calls == 1:
                return {"payload": b"x", "tlvs": [{"type": 0x0103, "hex": item.hex()}]}
            raise TimeoutError

    monkey_decode = ble_mod.decode_wifi_scan_tlv
    try:
        ble_mod.decode_wifi_scan_tlv = lambda _raw: {"ssid": "Home", "rssi": -50}  # type: ignore[assignment]
        res = asyncio.run(scan_wifi_on_stream(_Stream(), timeout=1))  # type: ignore[arg-type]
    finally:
        ble_mod.decode_wifi_scan_tlv = monkey_decode  # type: ignore[assignment]
    assert [n["ssid"] for n in res["networks"]] == ["Home"]


def test_a_characteristic_without_write_without_response_is_never_written_that_way() -> None:
    writes: list[bool] = []

    class _Client:
        mtu_size = 23
        is_connected = True

        async def write_gatt_char(self, _uuid: str, _data: bytes, response: bool = False) -> None:
            writes.append(response)

    stream = WppStream(_Client(), "char", use_response=True)
    stream.can_write_no_response = False
    start = wpp_encode(0x0401, bytes([0, 0, 20, 4]))
    stream.on_notify(None, bytearray(start))
    image = bytes(100)

    async def _run() -> None:
        # the start reply is already buffered; the later acks and the end frame are fed as the upload goes
        async def _feeder() -> None:
            for _ in range(200):
                await asyncio.sleep(0)
                stream.on_notify(None, bytearray(wpp_encode(0x0402, b"")))
                stream.on_notify(None, bytearray(wpp_encode(0x0403, b"")))

        feeder = asyncio.create_task(_feeder())
        try:
            await ble_mod.stream_ota_image(_Client(), stream, image, packet_delay_ms=0)
        finally:
            feeder.cancel()

    try:
        asyncio.run(_run())
    except Exception:  # noqa: BLE001 - only the write modes matter here
        pass
    assert writes and all(writes), "every chunk went out as a write with response"
