"""Pairing a mat through a Bluetooth adapter of this computer (BlueZ), not through a proxy.

The mat only turns on notifications of its setup channel on an encrypted, bonded link. An ESPHome
proxy accepts the mat's request for that by itself. BlueZ does not, unless the computer has a
pairing agent: the kernel starts every adapter it manages with bonding off, and bluetoothd turns
it on only when a default agent is registered or `AlwaysPairable = true` is set in its config. A
Home Assistant Container host usually has neither, so the kernel answers the mat's request with
"pairing not supported", the mat never answers the notification step, and the setup stalls there.

For the time a Bluetooth task talks to a mat through a local adapter, OpenThings therefore
registers its own agent with BlueZ, capability `NoInputNoOutput` (Just Works, the method the mat
uses), and makes it the default agent: that is what makes the adapter allow bonding. The agent
confirms requests only for the mats being worked on and refuses every other device. When the last
task ends it is removed again and BlueZ is back to how it was (bluetoothd also drops it by itself
if Home Assistant stops). A bond this computer kept from before a mat was reset is removed before
a mat in setup is checked: the reset mat no longer has that key, so encrypting with it can only fail.

Nothing here runs for proxies, on systems without BlueZ, or when the system bus is unreachable;
then the task continues as before and the step trail says why.
"""

# No `from __future__ import annotations` in this module: dbus-fast reads the agent's D-Bus
# signatures ("o", "u", ...) from the method annotations, and postponed annotations hide them.

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

BLUEZ = "org.bluez"
AGENT_PATH = "/org/openthings/pairing_agent"
AGENT_CAPABILITY = "NoInputNoOutput"
DBUS_TIMEOUT_S = 3.0  # one D-Bus call to bluetoothd; it answers in milliseconds when it is healthy

try:  # dbus-fast comes with bleak on Linux; elsewhere (and in some test setups) it is absent
    from dbus_fast import BusType, DBusError, Message, MessageType
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import ServiceInterface, method
except ImportError:  # pragma: no cover - not Linux
    MessageBus = None  # type: ignore[assignment,misc]
    ServiceInterface = object  # type: ignore[assignment,misc]

    def method(*_args: Any, **_kwargs: Any) -> Any:  # type: ignore[no-redef]
        return lambda fn: fn


def device_path(adapter: str, address: str) -> str:
    """BlueZ's object path of a device on an adapter (`hci0`)."""
    return f"/org/bluez/{adapter}/dev_{address.strip().upper().replace(':', '_')}"


def _device_address(path: str) -> str:
    tail = str(path).rsplit("/", 1)[-1]
    return tail.removeprefix("dev_").replace("_", ":").upper() if tail.startswith("dev_") else ""


class _PairingAgent(ServiceInterface):  # type: ignore[misc]
    """BlueZ agent that confirms Just Works pairing for the mats being set up, and nothing else."""

    def __init__(self) -> None:
        super().__init__("org.bluez.Agent1")
        self.allowed: dict[str, int] = {}  # mat Bluetooth address -> tasks using it

    def _check(self, device: str) -> None:
        if _device_address(device) not in self.allowed:
            _LOGGER.info("Bluetooth pairing agent refused a request from another device")
            raise DBusError("org.bluez.Error.Rejected", "Not a mat that is being set up")

    @method()
    def Release(self) -> None:  # noqa: N802 - D-Bus method names
        return None

    @method()
    def RequestConfirmation(self, device: "o", passkey: "u") -> None:  # noqa: N802, F821, UP037
        self._check(device)

    @method()
    def RequestAuthorization(self, device: "o") -> None:  # noqa: N802, F821, UP037
        self._check(device)

    @method()
    def AuthorizeService(self, device: "o", uuid: "s") -> None:  # noqa: N802, F821, UP037
        self._check(device)

    @method()
    def RequestPinCode(self, device: "o") -> "s":  # noqa: N802, F821, UP037
        raise DBusError("org.bluez.Error.Rejected", "No PIN entry")

    @method()
    def RequestPasskey(self, device: "o") -> "u":  # noqa: N802, F821, UP037
        raise DBusError("org.bluez.Error.Rejected", "No passkey entry")

    @method()
    def DisplayPinCode(self, device: "o", pincode: "s") -> None:  # noqa: N802, F821, UP037
        return None

    @method()
    def DisplayPasskey(self, device: "o", passkey: "u", entered: "q") -> None:  # noqa: N802, F821, UP037
        return None

    @method()
    def Cancel(self) -> None:  # noqa: N802
        return None


class BluezCallError(RuntimeError):
    """bluetoothd answered a call with an error (its D-Bus error name is kept, nothing secret)."""

    def __init__(self, member: str, name: str, text: str = "") -> None:
        super().__init__(f"{member}: {name}" + (f" ({text[:120]})" if text else ""))
        self.name = name


async def _connect_bus() -> Any:
    if MessageBus is None:
        raise RuntimeError("D-Bus is not available on this system")
    return await asyncio.wait_for(MessageBus(bus_type=BusType.SYSTEM).connect(), timeout=DBUS_TIMEOUT_S)


async def _call(bus: Any, path: str, interface: str, member: str, signature: str = "", body: list[Any] | None = None) -> list[Any]:
    reply = await asyncio.wait_for(
        bus.call(
            Message(destination=BLUEZ, path=path, interface=interface, member=member, signature=signature, body=body or [])
        ),
        timeout=DBUS_TIMEOUT_S,
    )
    if reply.message_type == MessageType.ERROR:
        text = str(reply.body[0]) if reply.body else ""
        raise BluezCallError(member, str(reply.error_name), text)
    return list(reply.body or [])


async def _get_property(bus: Any, path: str, interface: str, name: str) -> Any:
    body = await _call(bus, path, "org.freedesktop.DBus.Properties", "Get", "ss", [interface, name])
    value = body[0] if body else None
    return getattr(value, "value", value)


async def _adapter_bondable(bus: Any, adapter: str) -> bool | None:
    try:
        return bool(await _get_property(bus, f"/org/bluez/{adapter}", "org.bluez.Adapter1", "Pairable"))
    except Exception:  # noqa: BLE001 - only for the step trail
        return None


class _AgentRegistration:
    """One agent for every task that currently pairs through a local adapter (counted per mat)."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.bus: Any = None
        self.agent: _PairingAgent | None = None
        self.users = 0
        self.problem = ""

    async def acquire(self, address: str) -> str:
        """Register (or reuse) the agent for this mat; returns "" or why it is not available."""
        async with self.lock:
            if self.agent is None:
                agent = _PairingAgent()
                bus = None
                try:
                    bus = await _connect_bus()
                    bus.export(AGENT_PATH, agent)
                    await _call(bus, "/org/bluez", "org.bluez.AgentManager1", "RegisterAgent", "os", [AGENT_PATH, AGENT_CAPABILITY])
                    try:
                        await _call(bus, "/org/bluez", "org.bluez.AgentManager1", "RequestDefaultAgent", "o", [AGENT_PATH])
                    except Exception:
                        await _call(bus, "/org/bluez", "org.bluez.AgentManager1", "UnregisterAgent", "o", [AGENT_PATH])
                        raise
                except Exception as err:  # noqa: BLE001 - the task goes on without it and says why
                    if bus is not None:
                        _disconnect(bus)
                    self.problem = f"{type(err).__name__}: {str(err)[:160]}"
                    _LOGGER.warning("Bluetooth pairing agent could not be registered with BlueZ: %s", self.problem)
                    return self.problem
                except BaseException:
                    # Cancelled halfway: closing our bus connection makes bluetoothd drop the agent.
                    if bus is not None:
                        _disconnect(bus)
                    raise
                self.bus, self.agent, self.problem = bus, agent, ""
                _LOGGER.info("Bluetooth pairing agent registered with BlueZ for mat setup")
            key = address.strip().upper()
            self.agent.allowed[key] = self.agent.allowed.get(key, 0) + 1
            self.users += 1
            return ""

    async def release(self, address: str) -> None:
        async with self.lock:
            if self.agent is None:
                return
            key = address.strip().upper()
            left = self.agent.allowed.get(key, 0) - 1
            if left > 0:
                self.agent.allowed[key] = left
            else:
                self.agent.allowed.pop(key, None)
            self.users -= 1
            if self.users > 0:
                return
            bus, self.bus, self.agent, self.users = self.bus, None, None, 0
            try:
                await _call(bus, "/org/bluez", "org.bluez.AgentManager1", "UnregisterAgent", "o", [AGENT_PATH])
            except Exception as err:  # noqa: BLE001 - closing the bus below removes it as well
                _LOGGER.debug("Unregistering the Bluetooth pairing agent: %s", err)
            finally:
                _disconnect(bus)
            _LOGGER.info("Bluetooth pairing agent removed from BlueZ")


def _disconnect(bus: Any) -> None:
    try:
        bus.disconnect()
    except Exception:  # noqa: BLE001
        pass


_REGISTRATION = _AgentRegistration()


@asynccontextmanager
async def pairing_window(address: str, adapter: str = "") -> AsyncIterator[dict[str, Any]]:
    """While inside, BlueZ may bond with this mat (Just Works) through a local adapter.

    Yields what the step trail needs: `agent` ("on" or why not) and `bondable`, whether the
    adapter now allows bonding (None when unknown). Leaving it, also by cancellation, removes the
    agent once no other task needs it.
    """
    problem = await _REGISTRATION.acquire(address)
    state: dict[str, Any] = {"agent": problem or "on", "bondable": None}
    try:
        if adapter:
            if problem:
                state["bondable"] = await _read_bondable(adapter)
            else:
                state["bondable"] = await _adapter_bondable(_REGISTRATION.bus, adapter)
        yield state
    finally:
        if not problem:
            await asyncio.shield(_REGISTRATION.release(address))


async def _read_bondable(adapter: str) -> bool | None:
    try:
        bus = await _connect_bus()
    except Exception:  # noqa: BLE001 - only for the step trail
        return None
    try:
        return await _adapter_bondable(bus, adapter)
    finally:
        _disconnect(bus)


async def forget_stale_bond(adapters: list[str], address: str) -> list[str]:
    """Remove this computer's old pairing key for a mat that is about to be checked in setup mode.

    Only on the given local adapters, only when BlueZ says the mat is paired or bonded there and
    not connected. Returns the adapters it was removed from. Errors are logged, never raised.
    """
    removed: list[str] = []
    if not adapters or MessageBus is None:
        return removed
    try:
        bus = await _connect_bus()
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("No D-Bus for checking old Bluetooth pairing keys: %s", err)
        return removed
    try:
        for adapter in adapters:
            path = device_path(adapter, address)
            try:
                paired = bool(await _get_property(bus, path, "org.bluez.Device1", "Paired"))
                try:
                    bonded = bool(await _get_property(bus, path, "org.bluez.Device1", "Bonded"))
                except BluezCallError:
                    bonded = False  # BlueZ before 5.67 has no Bonded property
                connected = bool(await _get_property(bus, path, "org.bluez.Device1", "Connected"))
            except BluezCallError:
                continue  # BlueZ does not know the mat on this adapter: nothing to remove
            if not (paired or bonded) or connected:
                continue
            try:
                await _call(bus, f"/org/bluez/{adapter}", "org.bluez.Adapter1", "RemoveDevice", "o", [path])
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Could not remove the old Bluetooth pairing key of a mat on %s: %s", adapter, err)
                continue
            removed.append(adapter)
            _LOGGER.info("Removed an old Bluetooth pairing key of a mat in setup on %s", adapter)
    finally:
        _disconnect(bus)
    return removed
