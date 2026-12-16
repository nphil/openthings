"""The mat's Bluetooth setup channel is found by discovery, not assumed.

WSM02 units come in two service layouts. A mat with the second one could not be set
up at all: the first layout's characteristic was hard-coded and "was not found".
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings import ble_ota as ble_mod
from custom_components.openthings.ble_ota import (
    BleChannelNotFoundError,
    async_safe_teardown,
    gatt_seen,
    resolve_wpp_char,
    tlv_encode,
    wpp_encode,
)
from custom_components.openthings.const import WPP_CHAR_UUIDS

GENERIC_ACCESS = ("00001800-0000-1000-8000-00805f9b34fb", "00002a00-0000-1000-8000-00805f9b34fb")
LAYOUT_1 = ("00000000-0000-5749-5448-494e47530000", WPP_CHAR_UUIDS[0])
LAYOUT_2 = ("00000020-5749-5448-003f-000000000000", WPP_CHAR_UUIDS[1])
FUTURE = ("00000040-5749-5448-0041-000000000000", "00000044-5749-5448-0041-000000000000")
ADDRESS = "AA:BB:CC:00:00:20"


def _text(value: str) -> bytes:
    raw = value.encode()
    return bytes([len(raw)]) + raw


PROBE_REPLY = tlv_encode(
    0x0101,
    (1).to_bytes(2, "big")
    + (0x003F).to_bytes(2, "big")
    + _text("Sleep 20")
    + _text("aa:bb:cc:00:00:1f")
    + _text("factorysecret")
    + (1).to_bytes(4, "big")
    + _text("1234567")
    + (6).to_bytes(4, "big")
    + (6201).to_bytes(4, "big")
    + (0).to_bytes(4, "big"),
)


class _FakeMat:
    """A reset mat that speaks the setup protocol on exactly one characteristic."""

    def __init__(self, service: str, char: str, properties: tuple[str, ...] = ("notify", "write", "write-without-response")) -> None:
        self.mtu_size = 185
        self.is_connected = True
        self.char = char
        self.services = [
            SimpleNamespace(uuid=GENERIC_ACCESS[0], characteristics=[SimpleNamespace(uuid=GENERIC_ACCESS[1], properties=["read"])]),
            SimpleNamespace(uuid=service, characteristics=[SimpleNamespace(uuid=char, properties=list(properties))]),
        ]
        self.stopped: list[str] = []
        self.caches_cleared = 0
        self._notify: Any = None

    def _require(self, uuid: str) -> None:
        if uuid != self.char:
            raise RuntimeError(f"Characteristic {uuid} was not found!")

    async def start_notify(self, uuid: str, callback: Any) -> None:
        self._require(uuid)
        self._notify = callback

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
        self._require(uuid)
        command = int.from_bytes(data[1:3], "big")
        self._notify(None, bytearray(wpp_encode(command, PROBE_REPLY if command == 0x0101 else b"")))

    async def stop_notify(self, uuid: str) -> None:
        self.stopped.append(uuid)

    async def clear_cache(self) -> bool:
        self.caches_cleared += 1
        return True

    async def disconnect(self) -> None:
        self.is_connected = False


def _connect(monkeypatch: pytest.MonkeyPatch, mat: _FakeMat) -> Any:
    connections: list[int] = []

    async def _seen(*_args: Any, **_kwargs: Any) -> tuple[Any, dict[str, Any]]:
        return SimpleNamespace(name="Sleep 20", address=ADDRESS), {"source": "AA:BB:CC:00:00:99", "rssi": -54}

    async def _establish(*_args: Any, **_kwargs: Any) -> _FakeMat:
        connections.append(1)
        mat.is_connected = True
        return mat

    real_sleep = asyncio.sleep

    async def _no_wait(_seconds: float) -> None:
        await real_sleep(0)

    monkeypatch.setattr(ble_mod, "_wait_for_ble_device", _seen)
    monkeypatch.setattr(ble_mod, "establish_connection", _establish)
    monkeypatch.setattr(ble_mod.asyncio, "sleep", _no_wait)
    return connections


@pytest.mark.parametrize("layout", [LAYOUT_1, LAYOUT_2, FUTURE])
def test_setup_reaches_the_mat_on_either_known_layout_and_on_a_new_one(monkeypatch: pytest.MonkeyPatch, layout: tuple[str, str]) -> None:
    mat = _FakeMat(*layout)
    _connect(monkeypatch, mat)

    async def _run() -> None:
        client, stream, _adv, probe = await ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True)
        assert stream.char_uuid == layout[1]
        assert probe["firmware_version"] == 6201 and probe["_auth_mode"] == "noauth"
        await async_safe_teardown(client)

    asyncio.run(_run())
    assert mat.stopped == [layout[1]], "notifications are stopped on the channel that was used"
    seen = gatt_seen(ADDRESS.lower())
    assert seen["wpp_char"] == layout[1] and seen["mtu"] == 185
    assert [s["service"] for s in seen["services"]] == [GENERIC_ACCESS[0], layout[0]]


def test_a_mat_without_a_setup_channel_is_reported_as_such(monkeypatch: pytest.MonkeyPatch) -> None:
    # A Withings service whose only characteristic cannot notify is no setup channel.
    mat = _FakeMat(FUTURE[0], FUTURE[1], properties=("read", "write"))
    connections = _connect(monkeypatch, mat)

    with pytest.raises(BleChannelNotFoundError) as caught:
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))

    assert caught.value.offered == [GENERIC_ACCESS[1], FUTURE[1]]
    assert FUTURE[1] in str(caught.value)
    # A proxy may have answered from an old service list, so it is forgotten and read once more.
    assert len(connections) == 2 and mat.caches_cleared == 2
    assert gatt_seen(ADDRESS)["wpp_char"] is None


def test_a_standard_characteristic_is_never_mistaken_for_the_setup_channel() -> None:
    heart_rate = SimpleNamespace(
        services=[
            SimpleNamespace(
                uuid="0000180d-0000-1000-8000-00805f9b34fb",
                characteristics=[SimpleNamespace(uuid="00002a37-0000-1000-8000-00805f9b34fb", properties=["notify", "write"])],
            )
        ]
    )
    with pytest.raises(BleChannelNotFoundError):
        resolve_wpp_char(heart_rate)
