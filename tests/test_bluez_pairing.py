"""Setup through a Bluetooth adapter of this computer: BlueZ is made to allow bonding for the mat.

Without a default pairing agent BlueZ keeps bonding off, the mat never turns on notifications, and
the first check stalls (issue 3). These tests drive the agent registration against a stand-in for
bluetoothd's D-Bus side, and the connection code against a stand-in mat that, like the real one,
answers the notification step only on a paired link.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dbus_fast import DBusError, MessageType, Variant

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_ble_channel import ADDRESS, LAYOUT_2, _connect, _FakeMat  # noqa: E402

from custom_components.openthings import ble_ota as ble_mod  # noqa: E402
from custom_components.openthings import bluez_pairing as bp  # noqa: E402
from custom_components.openthings.ble_ota import BleStepTimeoutError, setup_trail  # noqa: E402
from custom_components.openthings.onboarding import classify_onboarding_error  # noqa: E402

MAT_PATH = bp.device_path("hci0", ADDRESS)


class _FakeBluez:
    """bluetoothd's D-Bus answers, enough for agent registration, adapter and device properties."""

    def __init__(self, *, register_error: str = "", bondable_without_agent: bool = False, devices: dict[str, dict[str, bool]] | None = None) -> None:
        self.register_error = register_error
        self.bondable_without_agent = bondable_without_agent
        self.devices = devices or {}
        self.default_agent = ""
        self.calls: list[str] = []
        self.buses: list[_FakeBus] = []

    async def connect(self) -> _FakeBus:
        bus = _FakeBus(self)
        self.buses.append(bus)
        return bus


class _FakeBus:
    def __init__(self, bluez: _FakeBluez) -> None:
        self.bluez = bluez
        self.exported: dict[str, Any] = {}
        self.connected = True

    def export(self, path: str, interface: Any) -> None:
        self.exported[path] = interface

    def disconnect(self) -> None:
        self.connected = False
        if self.bluez.default_agent and self.bluez.default_agent in self.exported:
            self.bluez.default_agent = ""  # bluetoothd drops the agent of a closed connection

    async def call(self, msg: Any) -> Any:
        bz = self.bluez
        bz.calls.append(msg.member if msg.member != "Get" else f"Get {msg.body[1]}")
        ok = SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[])

        def error(name: str) -> Any:
            return SimpleNamespace(message_type=MessageType.ERROR, error_name=name, body=["refused"])

        if msg.member == "RegisterAgent":
            return error(bz.register_error) if bz.register_error else ok
        if msg.member == "RequestDefaultAgent":
            bz.default_agent = msg.body[0]
            return ok
        if msg.member == "UnregisterAgent":
            bz.default_agent = ""
            return ok
        if msg.member == "Get" and msg.body[1] == "Pairable":
            return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[Variant("b", bool(bz.default_agent) or bz.bondable_without_agent)])
        if msg.member == "Get":
            props = bz.devices.get(msg.path)
            if props is None:
                return error("org.freedesktop.DBus.Error.UnknownObject")
            if msg.body[1] not in props:
                return error("org.freedesktop.DBus.Error.InvalidArgs")
            return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[Variant("b", props[msg.body[1]])])
        if msg.member == "RemoveDevice":
            bz.devices.pop(msg.body[0], None)
            return ok
        return error("org.freedesktop.DBus.Error.UnknownMethod")


@pytest.fixture
def bluez(monkeypatch: pytest.MonkeyPatch) -> _FakeBluez:
    fake = _FakeBluez()
    monkeypatch.setattr(bp, "_connect_bus", fake.connect)
    monkeypatch.setattr(bp, "_REGISTRATION", bp._AgentRegistration())
    return fake


def test_the_agent_confirms_only_the_mat_being_set_up() -> None:
    agent = bp._PairingAgent()
    agent.allowed[ADDRESS] = 1
    agent.RequestConfirmation(MAT_PATH, 0)
    agent.RequestAuthorization(MAT_PATH)
    with pytest.raises(DBusError):
        agent.RequestConfirmation(bp.device_path("hci0", "11:22:33:44:55:66"), 0)
    with pytest.raises(DBusError):
        agent.AuthorizeService(bp.device_path("hci0", "11:22:33:44:55:66"), "0000110b-0000-1000-8000-00805f9b34fb")
    with pytest.raises(DBusError):
        agent.RequestPasskey(MAT_PATH)


def test_bonding_is_on_while_a_mat_is_worked_on_and_back_off_afterwards(bluez: _FakeBluez) -> None:
    async def run() -> dict[str, Any]:
        async with bp.pairing_window(ADDRESS, "hci0") as state:
            assert bluez.default_agent == bp.AGENT_PATH
            return state

    state = asyncio.run(run())
    assert state == {"agent": "on", "bondable": True}
    assert bluez.calls[:2] == ["RegisterAgent", "RequestDefaultAgent"]
    assert bluez.calls[-1] == "UnregisterAgent" and bluez.default_agent == ""
    assert all(not bus.connected for bus in bluez.buses)


def test_two_mats_share_one_agent_until_both_are_done(bluez: _FakeBluez) -> None:
    async def run() -> None:
        first = bp.pairing_window(ADDRESS, "hci0")
        await first.__aenter__()
        async with bp.pairing_window("AA:BB:CC:00:00:21", "hci0"):
            pass
        assert bluez.default_agent == bp.AGENT_PATH, "the first mat still pairs"
        assert bp._REGISTRATION.agent is not None and ADDRESS in bp._REGISTRATION.agent.allowed
        await first.__aexit__(None, None, None)

    asyncio.run(run())
    assert bluez.calls.count("RegisterAgent") == 1 and bluez.calls.count("UnregisterAgent") == 1
    assert bluez.default_agent == ""


def test_a_cancelled_task_still_removes_the_agent(bluez: _FakeBluez) -> None:
    async def run() -> None:
        async with bp.pairing_window(ADDRESS, "hci0"):
            await asyncio.Event().wait()

    async def outer() -> None:
        task = asyncio.create_task(run())
        for _ in range(10):
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(10):
            await asyncio.sleep(0)

    asyncio.run(outer())
    assert bluez.default_agent == "" and "UnregisterAgent" in bluez.calls


def test_a_refused_agent_is_reported_and_the_task_goes_on(bluez: _FakeBluez) -> None:
    bluez.register_error = "org.freedesktop.DBus.Error.AccessDenied"

    async def run() -> dict[str, Any]:
        async with bp.pairing_window(ADDRESS, "hci0") as state:
            return state

    state = asyncio.run(run())
    assert "AccessDenied" in state["agent"] and state["bondable"] is False
    assert "UnregisterAgent" not in bluez.calls
    assert all(not bus.connected for bus in bluez.buses)


@pytest.mark.parametrize(
    ("props", "removed"),
    [
        ({"Paired": True, "Bonded": True, "Connected": False}, True),
        ({"Paired": False, "Bonded": True, "Connected": False}, True),
        ({"Paired": True, "Connected": False}, True),  # BlueZ before 5.67: no Bonded property
        ({"Paired": False, "Bonded": False, "Connected": False}, False),
        ({"Paired": True, "Bonded": True, "Connected": True}, False),
        (None, False),  # BlueZ does not know the mat
    ],
)
def test_an_old_key_is_removed_only_when_bluez_has_one_and_the_mat_is_not_connected(
    bluez: _FakeBluez, props: dict[str, bool] | None, removed: bool
) -> None:
    if props is not None:
        bluez.devices[MAT_PATH] = props
    result = asyncio.run(bp.forget_stale_bond(["hci0"], ADDRESS))
    assert (result == ["hci0"]) is removed
    assert ("RemoveDevice" in bluez.calls) is removed


class _BondOnlyMat(_FakeMat):
    """Like the real mat: notifications turn on only on a paired link, otherwise no answer."""

    def __init__(self, *args: Any, pair_works: bool = True, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pair_works = pair_works
        self.paired = False
        self.order: list[str] = []

    async def pair(self) -> None:
        self.order.append("pair")
        if not self.pair_works:
            raise RuntimeError("[org.bluez.Error.AuthenticationFailed] Authentication Failed")
        self.paired = True

    async def start_notify(self, uuid: str, callback: Any) -> None:
        self.order.append("notify")
        if not self.paired:
            await asyncio.Event().wait()
        await super().start_notify(uuid, callback)


def _local_adapter(
    monkeypatch: pytest.MonkeyPatch, agent: str = "on", bondable: bool | None = True, on_forget: Any = None
) -> list[str]:
    events: list[str] = []

    async def forget(adapters: list[str], address: str) -> list[str]:
        events.append("forget")
        return on_forget() if on_forget else []

    @asynccontextmanager
    async def window(address: str, adapter: str = ""):  # type: ignore[no-untyped-def]
        events.append(f"enter {address} {adapter}")
        try:
            yield {"agent": agent, "bondable": bondable}
        finally:
            events.append("exit")

    monkeypatch.setattr(ble_mod, "adapter_kind", lambda _h, _s: "local adapter")
    monkeypatch.setattr(ble_mod, "local_adapter_name", lambda _h, _s="": ["hci0"])
    monkeypatch.setattr(ble_mod.bluez_pairing, "pairing_window", window)
    monkeypatch.setattr(ble_mod.bluez_pairing, "forget_stale_bond", forget)
    return events


def test_a_mat_that_needs_a_bond_is_paired_first_and_set_up_through_a_local_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    events = _local_adapter(monkeypatch)
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.2)

    _client, _stream, _adv, probe = asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert probe["firmware_version"] == 6201
    assert mat.order[:2] == ["pair", "notify"]
    assert events == [f"enter {ADDRESS} hci0", "exit"], "the agent is gone once the mat is bonded"
    steps = " | ".join(s["text"] for s in setup_trail(ADDRESS)["steps"])
    assert "pairing agent on (adapter allows bonding: yes)" in steps and "paired" in steps


def test_a_key_the_mat_lost_is_dropped_and_the_second_attempt_pairs_again(monkeypatch: pytest.MonkeyPatch) -> None:
    # BlueZ still holds a key from before the mat restarted: pair() returns at once ("already
    # paired") but the mat cannot use it, so the first attempt stalls.
    mat = _BondOnlyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    stale = {"key": True}

    async def pair() -> None:
        mat.order.append("pair")
        mat.paired = not stale["key"]

    def forget() -> list[str]:
        stale["key"] = False
        return ["hci0"]

    mat.pair = pair  # type: ignore[method-assign]
    events = _local_adapter(monkeypatch, on_forget=forget)
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.05)

    _client, _stream, _adv, probe = asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert probe["firmware_version"] == 6201
    assert events.count("forget") == 1 and mat.order == ["pair", "notify", "pair", "notify"]
    steps = " | ".join(s["text"] for s in setup_trail(ADDRESS)["steps"])
    assert "removed this computer's pairing key for the mat; pairing again" in steps


def test_a_proxy_is_never_asked_to_pair_first(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2)
    mat.paired = True  # the proxy handles the mat's security request by itself
    _connect(monkeypatch, mat)
    monkeypatch.setattr(ble_mod, "adapter_kind", lambda _h, _s: "proxy")

    asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert "pair" not in mat.order


def test_when_bluez_will_not_bond_the_answer_says_how_to_allow_it(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2, pair_works=False)
    _connect(monkeypatch, mat)
    events = _local_adapter(monkeypatch, agent="BluezCallError: RegisterAgent: org.freedesktop.DBus.Error.AccessDenied", bondable=False)
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.05)

    with pytest.raises(BleStepTimeoutError) as caught:
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert mat.is_connected is False
    assert events.count("exit") == events.count(f"enter {ADDRESS} hci0") == 2, "one window per attempt, always closed"
    code, message, advice = classify_onboarding_error(caught.value, "preflight")
    assert code == "ble_pairing_off" and "does not allow pairing" in message
    assert "AlwaysPairable = true" in advice and "AccessDenied" in advice


def test_a_stall_with_bonding_allowed_keeps_the_general_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2, pair_works=False)
    _connect(monkeypatch, mat)
    _local_adapter(monkeypatch, agent="BluezCallError: RegisterAgent: org.bluez.Error.AlreadyExists", bondable=True)
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.05)

    with pytest.raises(BleStepTimeoutError) as caught:
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert classify_onboarding_error(caught.value, "preflight")[0] == "ble_stalled"


def test_the_first_check_drops_an_old_key_and_waits_for_a_new_advertisement(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    forgotten: list[tuple[list[str], str]] = []

    async def forget(adapters: list[str], address: str) -> list[str]:
        forgotten.append((adapters, address))
        return adapters

    async def connect(_h: Any, addr: str, *_a: Any, **kw: Any) -> Any:
        seen.update(kw)
        raise RuntimeError("stop here")

    monkeypatch.setattr(ble_mod, "local_adapter_name", lambda _h, _s="": ["hci0"])
    monkeypatch.setattr(ble_mod.bluez_pairing, "forget_stale_bond", forget)
    monkeypatch.setattr(ble_mod, "_connect_and_auth", connect)

    started = time.monotonic()
    with pytest.raises(RuntimeError):
        asyncio.run(ble_mod.async_probe_for_onboarding(None, ADDRESS, forget_old_bond=True, deadline_at=time.monotonic() + 30))
    assert forgotten == [(["hci0"], ADDRESS)]
    assert seen["min_seen_time"] >= started

    forgotten.clear()
    with pytest.raises(RuntimeError):
        asyncio.run(ble_mod.async_probe_for_onboarding(None, ADDRESS, deadline_at=time.monotonic() + 30))
    assert forgotten == [], "later checks in the same setup keep the new bond"
