"""Setup through a Bluetooth adapter of this computer: BlueZ is given an agent so it can pair with the mat.

Without a pairing agent BlueZ keeps bonding off and refuses Just Works confirmations, the mat
never turns on notifications, and the first check stalls (issue 3). These tests drive the agent
and the pairing calls against a stand-in for bluetoothd's D-Bus side, and the connection code
against a stand-in mat that, like the real one, answers the notification step only when paired.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import sys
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
    """bluetoothd's D-Bus answers: agents, the adapter's Pairable flag, device properties, Pair."""

    def __init__(self) -> None:
        self.register_error = ""
        self.pair_error = ""
        self.hang_gets = False
        self.default_agent = ""
        self.agents: set[str] = set()
        self.devices: dict[str, dict[str, bool]] = {}
        self.calls: list[str] = []
        self.buses: list[_FakeBus] = []

    async def connect(self) -> _FakeBus:
        bus = _FakeBus(self)
        self.buses.append(bus)
        return bus


class _FakeBus:
    def __init__(self, bluez: _FakeBluez) -> None:
        self.bluez = bluez
        self.connected = True

    def export(self, path: str, interface: Any) -> None:
        return None

    def disconnect(self) -> None:
        self.connected = False

    async def call(self, msg: Any) -> Any:
        bz = self.bluez
        bz.calls.append(msg.member if msg.member not in ("Get", "Set") else f"{msg.member} {msg.body[1]}")
        ok = SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[])

        def error(name: str) -> Any:
            return SimpleNamespace(message_type=MessageType.ERROR, error_name=name, body=["refused"])

        if msg.member == "RegisterAgent":
            if bz.register_error:
                return error(bz.register_error)
            bz.agents.add(msg.body[0])
            if not bz.default_agent:
                bz.default_agent = msg.body[0]  # BlueZ: the first agent becomes the default
            return ok
        if msg.member == "UnregisterAgent":
            bz.agents.discard(msg.body[0])
            if bz.default_agent == msg.body[0]:
                bz.default_agent = ""
            return ok
        if msg.member == "Get":
            if bz.hang_gets:
                await asyncio.Event().wait()
            if msg.body[1] == "Pairable":
                return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[Variant("b", bool(bz.default_agent))])
            props = bz.devices.get(msg.path)
            if props is None:
                return error("org.freedesktop.DBus.Error.UnknownObject")
            if msg.body[1] not in props:
                return error("org.freedesktop.DBus.Error.InvalidArgs")
            return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[Variant("b", props[msg.body[1]])])
        if msg.member == "Pair":
            if bz.pair_error:
                return error(bz.pair_error)
            bz.devices[msg.path]["Paired"] = True
            return ok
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
    other = bp.device_path("hci0", "11:22:33:44:55:66")
    for call in (lambda: agent.RequestConfirmation(other, 0), lambda: agent.AuthorizeService(other, "x"), lambda: agent.RequestPasskey(MAT_PATH)):
        with pytest.raises(DBusError):
            call()


def test_bonding_is_on_while_a_mat_is_worked_on_and_back_off_afterwards(bluez: _FakeBluez) -> None:
    async def run() -> tuple[str, bool | None]:
        async with bp.pairing_window(ADDRESS) as agent:
            return agent, await bp.adapter_bondable("hci0")

    assert asyncio.run(run()) == ("on", True)
    assert bluez.calls[0] == "RegisterAgent" and "RequestDefaultAgent" not in bluez.calls
    assert bluez.calls[-1] == "UnregisterAgent" and bluez.default_agent == "" and not bluez.agents
    assert all(not bus.connected for bus in bluez.buses)


def test_an_agent_the_host_already_has_stays_the_default(bluez: _FakeBluez) -> None:
    bluez.default_agent = "/org/desktop/agent"

    async def run() -> None:
        async with bp.pairing_window(ADDRESS):
            assert bluez.default_agent == "/org/desktop/agent"
            assert bp.AGENT_PATH in bluez.agents

    asyncio.run(run())
    assert bluez.default_agent == "/org/desktop/agent"


def test_two_mats_share_one_agent_until_both_are_done(bluez: _FakeBluez) -> None:
    async def run() -> None:
        first = bp.pairing_window(ADDRESS)
        await first.__aenter__()
        async with bp.pairing_window("AA:BB:CC:00:00:21"):
            pass
        assert bp.AGENT_PATH in bluez.agents, "the first mat still pairs"
        assert bp._REGISTRATION.agent is not None and ADDRESS in bp._REGISTRATION.agent.allowed
        await first.__aexit__(None, None, None)

    asyncio.run(run())
    assert bluez.calls.count("RegisterAgent") == 1 and bluez.calls.count("UnregisterAgent") == 1
    assert not bluez.agents


def test_a_cancelled_task_still_removes_the_agent(bluez: _FakeBluez) -> None:
    async def run() -> None:
        async with bp.pairing_window(ADDRESS):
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
    assert not bluez.agents and "UnregisterAgent" in bluez.calls


def test_a_refused_agent_is_reported_and_the_task_goes_on(bluez: _FakeBluez) -> None:
    bluez.register_error = "org.freedesktop.DBus.Error.AccessDenied"

    async def run() -> tuple[str, bool | None]:
        async with bp.pairing_window(ADDRESS) as agent:
            return agent, await bp.adapter_bondable("hci0")

    agent, bondable = asyncio.run(run())
    assert "AccessDenied" in agent and bondable is False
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
    assert asyncio.run(bp.forget_stale_bond("hci0", ADDRESS)) is removed
    assert ("RemoveDevice" in bluez.calls) is removed


def test_a_slow_bluetoothd_never_stops_the_setup_while_looking_for_an_old_key(bluez: _FakeBluez, monkeypatch: pytest.MonkeyPatch) -> None:
    bluez.devices[MAT_PATH] = {"Paired": True, "Connected": False}
    bluez.hang_gets = True
    monkeypatch.setattr(bp, "DBUS_TIMEOUT_S", 0.05)
    assert asyncio.run(bp.forget_stale_bond("hci0", ADDRESS)) is False
    assert "RemoveDevice" not in bluez.calls


@pytest.mark.parametrize(
    ("paired", "pair_error", "expected"),
    [
        (True, "", "already paired"),
        (False, "", "paired"),
        (False, "org.bluez.Error.AlreadyExists", "already paired"),
    ],
)
def test_pairing_goes_through_bluez_without_marking_the_mat_trusted(
    bluez: _FakeBluez, paired: bool, pair_error: str, expected: str
) -> None:
    bluez.devices[MAT_PATH] = {"Paired": paired, "Connected": True}
    bluez.pair_error = pair_error

    async def run() -> str:
        async with bp.pairing_window(ADDRESS):
            return await bp.pair_device("hci0", ADDRESS, 5)

    assert asyncio.run(run()) == expected
    assert ("Pair" in bluez.calls) is (not paired)
    assert not any(c.startswith("Set") for c in bluez.calls), "the Trusted flag is never touched"


def test_a_refused_pairing_says_why(bluez: _FakeBluez) -> None:
    bluez.devices[MAT_PATH] = {"Paired": False, "Connected": True}
    bluez.pair_error = "org.bluez.Error.AuthenticationFailed"
    with pytest.raises(bp.BluezCallError) as caught:
        asyncio.run(bp.pair_device("hci0", ADDRESS, 5))
    assert "AuthenticationFailed" in str(caught.value)


def test_a_pairing_the_mat_started_is_waited_for(bluez: _FakeBluez, monkeypatch: pytest.MonkeyPatch) -> None:
    bluez.devices[MAT_PATH] = {"Paired": False, "Connected": True}
    bluez.pair_error = "org.bluez.Error.InProgress"
    real_sleep = asyncio.sleep

    async def fast_sleep(_s: float) -> None:
        bluez.devices[MAT_PATH]["Paired"] = True  # the mat's own pairing finishes meanwhile
        await real_sleep(0)

    monkeypatch.setattr(bp.asyncio, "sleep", fast_sleep)
    assert asyncio.run(bp.pair_device("hci0", ADDRESS, 5)) == "paired"


class _BondOnlyMat(_FakeMat):
    """Like the real mat: notifications turn on only on a paired link, otherwise no answer."""

    def __init__(self, *args: Any, bluez_backend: bool = True, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.paired = False
        self.order: list[str] = []
        self._backend = SimpleNamespace(_device_path=MAT_PATH if bluez_backend else None)

    async def start_notify(self, uuid: str, callback: Any) -> None:
        self.order.append("notify")
        if not self.paired:
            await asyncio.Event().wait()
        await super().start_notify(uuid, callback)


def _local_adapter(
    monkeypatch: pytest.MonkeyPatch,
    mat: _BondOnlyMat,
    *,
    agent: str = "on",
    bondable: bool | None = True,
    pair: Any = None,
    on_forget: Any = None,
    key_before: bool = False,
) -> list[str]:
    events: list[str] = []

    async def keys(adapters: list[str], address: str) -> set[str]:
        events.append("keys")
        return set(adapters) if key_before else set()

    @asynccontextmanager
    async def window(address: str):  # type: ignore[no-untyped-def]
        events.append("enter")
        try:
            yield agent
        finally:
            events.append("exit")

    async def bondable_now(_adapter: str) -> bool | None:
        return bondable

    async def pair_device(adapter: str, address: str, _timeout: float) -> str:
        mat.order.append("pair")
        if pair is not None:
            return pair()
        mat.paired = True
        return "paired"

    async def forget(adapter: str, address: str) -> bool:
        events.append(f"forget {adapter}")
        return on_forget() if on_forget else False

    monkeypatch.setattr(ble_mod, "has_local_adapter", lambda _h: True)
    monkeypatch.setattr(ble_mod, "local_adapters", lambda _h: ["hci0"])
    monkeypatch.setattr(ble_mod.bluez_pairing, "adapters_with_key", keys)
    monkeypatch.setattr(ble_mod.bluez_pairing, "pairing_window", window)
    monkeypatch.setattr(ble_mod.bluez_pairing, "adapter_bondable", bondable_now)
    monkeypatch.setattr(ble_mod.bluez_pairing, "pair_device", pair_device)
    monkeypatch.setattr(ble_mod.bluez_pairing, "forget_stale_bond", forget)
    return events


def test_a_mat_that_needs_a_bond_is_paired_first_and_set_up_through_a_local_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    events = _local_adapter(monkeypatch, mat)
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.2)

    _client, _stream, _adv, probe = asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert probe["firmware_version"] == 6201
    assert mat.order[:2] == ["pair", "notify"]
    assert events == ["enter", "exit"], "the agent is gone once the mat is bonded"
    steps = " | ".join(s["text"] for s in setup_trail(ADDRESS)["steps"])
    assert "connected through local adapter hci0; pairing agent on (adapter allows bonding: yes)" in steps
    assert "| paired" in steps


def test_a_connection_that_ends_up_on_a_proxy_is_not_paired_by_openthings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Home Assistant re-picks the path at connect: an adapter heard the mat, a proxy got the link.
    mat = _BondOnlyMat(*LAYOUT_2, bluez_backend=False)
    mat.paired = True  # the proxy handles the mat's security request by itself
    _connect(monkeypatch, mat)
    events = _local_adapter(monkeypatch, mat)

    asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert "pair" not in mat.order
    assert events == ["enter", "exit"], "the agent is released as soon as the proxy path is known"


def test_without_a_local_adapter_nothing_touches_bluez(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2)
    mat.paired = True
    _connect(monkeypatch, mat)
    events = _local_adapter(monkeypatch, mat)
    monkeypatch.setattr(ble_mod, "has_local_adapter", lambda _h: False)

    asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert events == [] and "pair" not in mat.order


def _stale_key(mat: _BondOnlyMat) -> tuple[Any, Any, dict[str, bool]]:
    stale = {"key": True}

    def pair() -> str:
        if stale["key"]:
            return "already paired"  # BlueZ holds a key the reset mat no longer has
        mat.paired = True
        return "paired"

    def forget() -> bool:
        stale["key"] = False
        return True

    return pair, forget, stale


def test_on_the_first_check_a_key_the_mat_lost_is_dropped_and_the_second_attempt_pairs_again(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    pair, forget, _stale = _stale_key(mat)
    events = _local_adapter(monkeypatch, mat, pair=pair, on_forget=forget, key_before=True)
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.05)

    _client, _stream, _adv, probe = asyncio.run(
        ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True, forget_old_bond=True)
    )
    assert probe["firmware_version"] == 6201
    assert events.count("forget hci0") == 1 and mat.order == ["pair", "notify", "pair", "notify"]
    steps = " | ".join(s["text"] for s in setup_trail(ADDRESS)["steps"])
    assert "removed an old pairing key the mat no longer has; pairing again" in steps


def test_outside_the_first_check_a_bond_is_never_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    pair, forget, _stale = _stale_key(mat)
    events = _local_adapter(monkeypatch, mat, pair=pair, on_forget=forget, key_before=True)
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.05)

    with pytest.raises(BleStepTimeoutError):
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert not any(e.startswith("forget") for e in events) and "keys" not in events


def test_a_key_made_during_this_check_is_kept_even_if_the_mat_stays_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    # No key before connecting; the mat paired itself at connect, so BlueZ now says "already paired".
    mat = _BondOnlyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    events = _local_adapter(monkeypatch, mat, pair=lambda: "already paired")
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.05)

    with pytest.raises(BleStepTimeoutError):
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True, forget_old_bond=True))
    assert "keys" in events and not any(e.startswith("forget") for e in events)


class _LaterFailureMat(_BondOnlyMat):
    """Bonded and working: notifications turn on, then a write fails in the Bluetooth stack."""

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
        class BleakError(Exception):
            __module__ = "bleak.exc"

        raise BleakError("Not connected")


def test_a_valid_key_is_kept_when_a_later_step_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _LaterFailureMat(*LAYOUT_2, properties=("notify", "write"))
    mat.paired = True
    _connect(monkeypatch, mat)
    events = _local_adapter(monkeypatch, mat, pair=lambda: "already paired", on_forget=lambda: True, key_before=True)

    with pytest.raises(Exception):  # noqa: B017 - the connector's error, whatever its type
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True, forget_old_bond=True))
    assert not any(e.startswith("forget") for e in events), "notifications were on: the key worked"


class _SecurityErrorMat(_BondOnlyMat):
    """Pairing first fails; the first write then asks for security, as an unpaired link does."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.paired = True  # notifications work; the write is what needs the bond
        self.bonded = False

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
        if not self.bonded:
            raise RuntimeError("[org.bluez.Error.NotPermitted] Insufficient authentication")
        await super().write_gatt_char(uuid, data, response)

    async def pair(self) -> None:
        raise AssertionError("bleak's pair() marks the mat trusted; BlueZ pairing must go through pair_device")


def test_the_pairing_after_a_security_error_also_stays_off_bleak_on_bluez(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _SecurityErrorMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    calls: list[str] = []

    def pair() -> str:
        calls.append("pair_device")
        if len(calls) == 1:
            raise bp.BluezCallError("Pair", "org.bluez.Error.AuthenticationCanceled")
        mat.bonded = True
        return "paired"

    _local_adapter(monkeypatch, mat, pair=pair)
    _client, _stream, _adv, probe = asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert probe["firmware_version"] == 6201 and calls == ["pair_device", "pair_device"]


def test_when_bluez_refuses_the_agent_the_answer_says_what_to_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)

    def refused() -> str:
        raise bp.BluezCallError("Pair", "org.bluez.Error.AuthenticationFailed")

    events = _local_adapter(
        monkeypatch, mat, agent="BluezCallError: [org.freedesktop.DBus.Error.AccessDenied] RegisterAgent", bondable=False, pair=refused
    )
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.05)

    with pytest.raises(BleStepTimeoutError) as caught:
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert mat.is_connected is False
    assert events.count("enter") == events.count("exit") == 2, "one window per attempt, always closed"
    code, message, advice = classify_onboarding_error(caught.value, "preflight")
    assert code == "ble_pairing_off" and "could not switch on Bluetooth pairing" in message
    assert "AccessDenied" in advice and "D-Bus system bus" in advice and "AlwaysPairable" not in advice


def test_a_cancel_during_cleanup_still_closes_the_pairing_window(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _BondOnlyMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    events = _local_adapter(monkeypatch, mat, pair=lambda: "paired")
    monkeypatch.setattr(ble_mod, "START_NOTIFY_TIMEOUT_S", 0.05)
    real_teardown = ble_mod._teardown_client

    async def teardown_then_cancel(*args: Any, **kwargs: Any) -> None:
        await real_teardown(*args, **kwargs)
        raise asyncio.CancelledError  # what the cleanup does when the user cancels meanwhile

    monkeypatch.setattr(ble_mod, "_teardown_client", teardown_then_cancel)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert events == ["enter", "exit"]


def test_the_wizard_first_check_asks_for_old_keys_to_be_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []

    async def connect(_h: Any, addr: str, *_a: Any, **kw: Any) -> Any:
        seen.append(kw.get("forget_old_bond", False))
        raise RuntimeError("stop here")

    monkeypatch.setattr(ble_mod, "_connect_and_auth", connect)
    with pytest.raises(RuntimeError):
        asyncio.run(ble_mod.async_probe_for_onboarding(None, ADDRESS, forget_old_bond=True))
    with pytest.raises(RuntimeError):
        asyncio.run(ble_mod.async_probe_for_onboarding(None, ADDRESS))
    assert seen == [True, False]


def test_a_key_that_got_notifications_going_is_kept_when_the_later_pairing_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    # Notifications turn on with the old key, the first write asks for more security, and the
    # pairing that follows fails: the key did work, so it stays.
    mat = _SecurityErrorMat(*LAYOUT_2)
    _connect(monkeypatch, mat)

    def pair() -> str:
        raise bp.BluezCallError("Pair", "org.bluez.Error.AuthenticationFailed")

    events = _local_adapter(monkeypatch, mat, pair=pair, on_forget=lambda: True, key_before=True)
    with pytest.raises(Exception):  # noqa: B017 - the adapter's refusal, whatever its type
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True, forget_old_bond=True))
    assert not any(e.startswith("forget") for e in events)
