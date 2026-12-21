"""The pairing agent over a real D-Bus: a private bus daemon and a stand-in bluetoothd.

Checks the wire side the unit tests cannot: the agent's method signatures as bluetoothd calls
them, registration as the default agent, the adapter's Pairable flag following it, removal of an
old key, and that closing the connection leaves nothing registered.
"""

# No `from __future__ import annotations` here: dbus-fast reads the D-Bus signatures from the
# annotations of the stand-in bluetoothd below, and postponed annotations hide them.

import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

import pytest

pytest.importorskip("dbus_fast")
from dbus_fast import Message, MessageType  # noqa: E402
from dbus_fast.aio import MessageBus  # noqa: E402
from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings import bluez_pairing as bp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("dbus-daemon") is None, reason="needs dbus-daemon")

MAT = "AA:BB:CC:00:00:20"
OTHER = "11:22:33:44:55:66"
CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={path}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


class _AgentManager(ServiceInterface):
    def __init__(self, adapter: "_Adapter") -> None:
        super().__init__("org.bluez.AgentManager1")
        self.adapter = adapter
        self.agents: dict[str, str] = {}
        self.default = ""

    @method()
    def RegisterAgent(self, agent: "o", capability: "s") -> None:  # noqa: N802, F821, UP037
        self.agents[agent] = capability
        if not self.default:  # bluetoothd: the first agent becomes the default and turns bonding on
            self.default = agent
            self.adapter.bondable = True

    @method()
    def UnregisterAgent(self, agent: "o") -> None:  # noqa: N802, F821, UP037
        self.agents.pop(agent, None)
        if self.default == agent:
            self.default = ""
            self.adapter.bondable = False


class _Adapter(ServiceInterface):
    def __init__(self) -> None:
        super().__init__("org.bluez.Adapter1")
        self.bondable = False
        self.removed: list[str] = []

    @dbus_property(access=PropertyAccess.READ)
    def Pairable(self) -> "b":  # noqa: N802, F821, UP037
        return self.bondable

    @method()
    def RemoveDevice(self, device: "o") -> None:  # noqa: N802, F821, UP037
        self.removed.append(device)


class _Device(ServiceInterface):
    def __init__(self) -> None:
        super().__init__("org.bluez.Device1")
        self.paired = True

    @dbus_property(access=PropertyAccess.READ)
    def Paired(self) -> "b":  # noqa: N802, F821, UP037
        return self.paired

    @method()
    def Pair(self) -> None:  # noqa: N802
        self.paired = True

    @dbus_property(access=PropertyAccess.READ)
    def Bonded(self) -> "b":  # noqa: N802, F821, UP037
        return True

    @dbus_property(access=PropertyAccess.READ)
    def Connected(self) -> "b":  # noqa: N802, F821, UP037
        return False


@pytest.fixture
def bus_address(monkeypatch: pytest.MonkeyPatch) -> Any:
    tmp = tempfile.mkdtemp()
    sock = os.path.join(tmp, "bus")
    conf = os.path.join(tmp, "bus.conf")
    Path(conf).write_text(CONFIG.format(path=sock))
    daemon = subprocess.Popen(["dbus-daemon", "--nofork", f"--config-file={conf}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            if os.path.exists(sock):
                break
            subprocess.run(["sleep", "0.02"], check=False)
        address = f"unix:path={sock}"

        async def connect() -> Any:
            return await MessageBus(bus_address=address).connect()

        monkeypatch.setattr(bp, "_connect_bus", connect)
        monkeypatch.setattr(bp, "_REGISTRATION", bp._AgentRegistration())
        yield address
    finally:
        daemon.terminate()
        daemon.wait(timeout=5)
        shutil.rmtree(tmp, ignore_errors=True)


async def _bluetoothd(address: str) -> tuple[Any, _AgentManager, _Adapter, _Device]:
    bus = await MessageBus(bus_address=address).connect()
    adapter = _Adapter()
    manager = _AgentManager(adapter)
    device = _Device()
    bus.export("/org/bluez", manager)
    bus.export("/org/bluez/hci0", adapter)
    bus.export(bp.device_path("hci0", MAT), device)
    await bus.request_name("org.bluez")
    return bus, manager, adapter, device


async def _ask_agent(bus: Any, owner: str, member: str, signature: str, body: list[Any]) -> Any:
    return await bus.call(
        Message(destination=owner, path=bp.AGENT_PATH, interface="org.bluez.Agent1", member=member, signature=signature, body=body)
    )


def test_bluetoothd_gets_a_default_agent_that_confirms_only_the_mat(bus_address: str) -> None:
    async def run() -> None:
        bluez, manager, adapter, device = await _bluetoothd(bus_address)
        try:
            async with bp.pairing_window(MAT) as agent:
                assert agent == "on" and await bp.adapter_bondable("hci0") is True
                assert manager.agents == {bp.AGENT_PATH: "NoInputNoOutput"} and manager.default == bp.AGENT_PATH
                device.paired = False
                assert await bp.pair_device("hci0", MAT, 5) == "paired" and device.paired
                owner = bp._REGISTRATION.bus.unique_name
                ok = await _ask_agent(bluez, owner, "RequestConfirmation", "ou", [bp.device_path("hci0", MAT), 123456])
                assert ok.message_type == MessageType.METHOD_RETURN
                ok = await _ask_agent(bluez, owner, "RequestAuthorization", "o", [bp.device_path("hci0", MAT)])
                assert ok.message_type == MessageType.METHOD_RETURN
                no = await _ask_agent(bluez, owner, "RequestConfirmation", "ou", [bp.device_path("hci0", OTHER), 1])
                assert no.message_type == MessageType.ERROR and no.error_name == "org.bluez.Error.Rejected"
                no = await _ask_agent(bluez, owner, "RequestPinCode", "o", [bp.device_path("hci0", MAT)])
                assert no.message_type == MessageType.ERROR
            assert manager.agents == {} and manager.default == "" and adapter.bondable is False
        finally:
            bluez.disconnect()

    asyncio.run(run())


def test_an_old_key_is_removed_over_dbus(bus_address: str) -> None:
    async def run() -> None:
        bluez, _manager, adapter, _device = await _bluetoothd(bus_address)
        try:
            assert await bp.forget_stale_bond("hci0", MAT) is True
            assert adapter.removed == [bp.device_path("hci0", MAT)]
            assert await bp.forget_stale_bond("hci0", OTHER) is False, "an unknown device is left alone"
        finally:
            bluez.disconnect()

    asyncio.run(run())


def test_without_bluetoothd_the_task_goes_on_and_says_why(bus_address: str) -> None:
    async def run() -> tuple[str, bool | None]:
        async with bp.pairing_window(MAT) as agent:
            return agent, await bp.adapter_bondable("hci0")

    agent, bondable = asyncio.run(run())
    assert agent != "on" and "ServiceUnknown" in agent
    assert bondable is None
