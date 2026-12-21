"""Pairing a mat through a Bluetooth adapter of this computer (BlueZ), not through a proxy.

The mat only turns on notifications of its setup channel on an encrypted, bonded link. An ESPHome
proxy accepts the mat's request for that by itself. BlueZ needs a pairing agent: the kernel starts
every adapter it manages with bonding off, bluetoothd turns it on when an agent becomes the
default one, and newer kernels also ask bluetoothd to confirm every Just Works pairing, which it
refuses when no agent exists. A Home Assistant Container host usually has no agent, so the mat's
request to pair is turned down, the mat never answers the notification step, and setup stalls.

For the time a Bluetooth task talks to a mat through a local adapter, OpenThings therefore
registers its own agent with BlueZ, capability `NoInputNoOutput` (Just Works, the method the mat
uses). BlueZ makes the first registered agent the default one; an agent the host already has
stays the default. The agent confirms requests only for the mats being worked on and refuses
every other device. The pairing itself is started over the agent's own connection, so BlueZ uses
this agent for it and the mat is not marked as trusted. When the last task ends the agent is
removed again (bluetoothd also drops it by itself if Home Assistant stops).

Nothing here runs for proxies, on systems without BlueZ, or when the system bus is unreachable;
then the task continues as before and the step trail says why.
"""

# No `from __future__ import annotations` in this module: dbus-fast reads the agent's D-Bus
# signatures ("o", "u", ...) from the method annotations, and postponed annotations hide them.

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
import time
from typing import Any

_LOGGER = logging.getLogger(__name__)

BLUEZ = "org.bluez"
AGENT_PATH = "/org/openthings/pairing_agent"
AGENT_CAPABILITY = "NoInputNoOutput"
DBUS_TIMEOUT_S = 3.0  # one D-Bus call to bluetoothd; it answers in milliseconds when it is healthy

try:  # dbus-fast comes with bleak on Linux; elsewhere it is absent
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


def adapter_of_path(path: str) -> str:
    """`hci0` for `/org/bluez/hci0/dev_...`, else ""."""
    parts = str(path or "").split("/")
    return parts[3] if len(parts) > 4 and parts[1:3] == ["org", "bluez"] and parts[3].startswith("hci") else ""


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
        super().__init__(f"[{name}] {member}" + (f": {text[:120]}" if text else ""))
        self.name = name


async def _connect_bus() -> Any:
    if MessageBus is None:
        raise RuntimeError("D-Bus is not available on this system")
    return await asyncio.wait_for(MessageBus(bus_type=BusType.SYSTEM).connect(), timeout=DBUS_TIMEOUT_S)


async def _call(
    bus: Any,
    path: str,
    interface: str,
    member: str,
    signature: str = "",
    body: list[Any] | None = None,
    timeout: float | None = None,
) -> list[Any]:
    reply = await asyncio.wait_for(
        bus.call(
            Message(destination=BLUEZ, path=path, interface=interface, member=member, signature=signature, body=body or [])
        ),
        timeout=timeout or DBUS_TIMEOUT_S,
    )
    if reply.message_type == MessageType.ERROR:
        text = str(reply.body[0]) if reply.body else ""
        raise BluezCallError(member, str(reply.error_name), text)
    return list(reply.body or [])


async def _get_property(bus: Any, path: str, interface: str, name: str) -> Any:
    body = await _call(bus, path, "org.freedesktop.DBus.Properties", "Get", "ss", [interface, name])
    value = body[0] if body else None
    return getattr(value, "value", value)


def _disconnect(bus: Any) -> None:
    try:
        bus.disconnect()
    except Exception:  # noqa: BLE001
        pass


@asynccontextmanager
async def _bus() -> AsyncIterator[Any]:
    """The agent's connection while it is registered, otherwise a short-lived one."""
    if _REGISTRATION.bus is not None:
        yield _REGISTRATION.bus
        return
    bus = await _connect_bus()
    try:
        yield bus
    finally:
        _disconnect(bus)


class _AgentRegistration:
    """One agent for every task that currently pairs through a local adapter (counted per mat)."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.bus: Any = None
        self.agent: _PairingAgent | None = None
        self.users = 0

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
                except Exception as err:  # noqa: BLE001 - the task goes on without it and says why
                    if bus is not None:
                        _disconnect(bus)
                    problem = f"{type(err).__name__}: {str(err)[:160]}"
                    _LOGGER.warning("Bluetooth pairing agent could not be registered with BlueZ: %s", problem)
                    return problem
                except BaseException:
                    # Cancelled halfway: closing our bus connection makes bluetoothd drop the agent.
                    if bus is not None:
                        _disconnect(bus)
                    raise
                self.bus, self.agent = bus, agent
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


_REGISTRATION = _AgentRegistration()


@asynccontextmanager
async def pairing_window(address: str) -> AsyncIterator[str]:
    """While inside, BlueZ can pair with this mat (Just Works). Yields "on" or why the agent is missing.

    Leaving it, also by cancellation, removes the agent once no other task needs it.
    """
    problem = await _REGISTRATION.acquire(address)
    try:
        yield problem or "on"
    finally:
        if not problem:
            await asyncio.shield(_REGISTRATION.release(address))


async def adapter_bondable(adapter: str) -> bool | None:
    """Whether the adapter allows bonding now (BlueZ's `Pairable`); None when it cannot be read."""
    try:
        async with _bus() as bus:
            return bool(await _get_property(bus, f"/org/bluez/{adapter}", "org.bluez.Adapter1", "Pairable"))
    except Exception:  # noqa: BLE001 - only for the step trail
        return None


async def pair_device(adapter: str, address: str, timeout: float) -> str:
    """Pair (bond) with the connected mat over the agent's connection: "paired" or "already paired".

    Raises BluezCallError when BlueZ refuses and TimeoutError when pairing does not finish in time.
    """
    path = device_path(adapter, address)
    deadline = time.monotonic() + timeout
    async with _bus() as bus:
        if await _get_property(bus, path, "org.bluez.Device1", "Paired"):
            return "already paired"
        try:
            await _call(bus, path, "org.bluez.Device1", "Pair", timeout=max(0.1, deadline - time.monotonic()))
        except BluezCallError as err:
            if err.name.endswith(".AlreadyExists"):
                return "already paired"
            if not err.name.endswith(".InProgress"):
                raise
            # The mat asked first and that pairing is running: wait for it to finish.
            while time.monotonic() < deadline:
                await asyncio.sleep(0.5)
                if await _get_property(bus, path, "org.bluez.Device1", "Paired"):
                    return "paired"
            raise TimeoutError from err
        return "paired"


async def _has_key(bus: Any, path: str) -> bool:
    paired = bool(await _get_property(bus, path, "org.bluez.Device1", "Paired"))
    try:
        bonded = bool(await _get_property(bus, path, "org.bluez.Device1", "Bonded"))
    except BluezCallError:
        bonded = False  # BlueZ before 5.67 has no Bonded property
    return paired or bonded


async def adapters_with_key(adapters: list[str], address: str) -> set[str]:
    """The adapters on which BlueZ holds a pairing key for the mat right now. Errors count as none."""
    found: set[str] = set()
    if not adapters or MessageBus is None:
        return found
    try:
        async with _bus() as bus:
            for adapter in adapters:
                try:
                    if await _has_key(bus, device_path(adapter, address)):
                        found.add(adapter)
                except BluezCallError:
                    continue  # BlueZ does not know the mat on this adapter
    except Exception as err:  # noqa: BLE001 - only decides whether an old key may be removed later
        _LOGGER.debug("Could not read the Bluetooth pairing keys of a mat: %s", err)
    return found


async def forget_stale_bond(adapter: str, address: str) -> bool:
    """Remove this computer's pairing key for a mat that cannot be using it any more.

    Only on that adapter, only when BlueZ says the mat is paired or bonded there and not
    connected. Returns whether it was removed. Errors and timeouts are logged, never raised.
    """
    if not adapter or MessageBus is None:
        return False
    path = device_path(adapter, address)
    try:
        async with _bus() as bus:
            try:
                has_key = await _has_key(bus, path)
                connected = bool(await _get_property(bus, path, "org.bluez.Device1", "Connected"))
            except BluezCallError:
                return False  # BlueZ does not know the mat on this adapter: nothing to remove
            if not has_key or connected:
                return False
            await _call(bus, f"/org/bluez/{adapter}", "org.bluez.Adapter1", "RemoveDevice", "o", [path])
    except Exception as err:  # noqa: BLE001 - checking for an old key must never stop a setup
        _LOGGER.warning("Could not check or remove the Bluetooth pairing key of a mat on %s: %s", adapter, err)
        return False
    _LOGGER.info("Removed a Bluetooth pairing key the mat no longer has on %s", adapter)
    return True
