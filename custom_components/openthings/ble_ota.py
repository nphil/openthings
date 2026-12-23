"""Production BLE WPP configurator, onboarding discoverer, and pipelined OTA updater for OpenThings."""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager
import hashlib
from importlib import metadata
import logging
import os
import secrets
import shutil
import struct
import time
import warnings
from collections.abc import AsyncIterator, Callable
from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from .const import (
    EVENT_OTA_PROGRESS,
    MODEL_WSM02,
    WITHINGS_UUID_MARK,
    WPP_CHAR_UUIDS,
    normalize_mac,
)
from . import bluez_pairing
from .rekey import note_auth_rejected

try:
    from homeassistant.components import bluetooth
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers import device_registry as dr
except ImportError:  # pragma: no cover
    bluetooth = None  # type: ignore[assignment]
    HomeAssistant = Any  # type: ignore[assignment,misc]
    dr = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)
_BLE_LOCKS: dict[str, asyncio.Lock] = {}

# Time limits of the Bluetooth steps that can hang inside the adapter or BlueZ.
START_NOTIFY_TIMEOUT_S = 15.0  # turning on notifications
PAIR_TIMEOUT_S = 30.0  # pairing after the mat asked for security, which may wait for an answer nobody gives
LOCAL_PAIR_TIMEOUT_S = 20.0  # pairing first through a local adapter; Just Works takes a few seconds
CONNECT_BUDGET_S = 55.0  # connect, notifications, probe, login and Wi-Fi scan, after the advert wait
FIRST_CHECK_WAIT_S = 35  # how long the first check waits for the mat's advertisement
FIRST_CHECK_DEADLINE_S = 85.0  # the whole first check, from the user's click (waits, lock, scan and cleanup included)
TEARDOWN_RESERVE_S = 10.0  # kept back at the end for notification shutdown and disconnect
SCAN_SLICE_S = 20.0  # most of the first check's time the optional Wi-Fi scan may take
MIN_SCAN_S = 5.0  # less than this is left: skip the scan, the name can be typed
LOCK_WAIT_S = 30.0  # how long a new task waits for an earlier one on the same mat
MTU_TIMEOUT_S = 5.0

NON_SLEEP_WITHINGS_HINTS = (
    "thermo",
    "body",
    "wbs",
    "scale",
    "scanwatch",
    "bpm",
    "move",
    "steel",
)
WITHINGS_ADDRESS_BLOCKS = ("00:24:E4:", "A4:7E:FA:")
# Withings' own service data, whose second byte is the model number. It is all a passive scan gets:
# the name and the service UUIDs come only with the answer to an active scan.
WITHINGS_SERVICE_DATA_UUID = "0000fd77-0000-1000-8000-00805f9b34fb"


class BleAuthRequiredError(RuntimeError):
    """Raised when a mat sends WPP 0x0128 auth challenge and no kl_secret is available."""

    def __init__(
        self,
        address: str,
        wifi_mac: str = "",
        source: str = "",
        rssi: int | None = None,
    ) -> None:
        self.address = address
        self.wifi_mac = wifi_mac
        self.source = source
        self.rssi = rssi
        super().__init__(f"Device {address} requires BLE pairing secret (kl_secret)")


class BleAuthRejectedError(RuntimeError):
    """The mat answered the WPP login with auth error -6: it holds a different Bluetooth key."""

    def __init__(self, address: str, detail: str) -> None:
        self.address = address
        super().__init__(detail)


# The mat's reply to a wrong key: WPP error 0x0100 whose payload ends with the login command
# (0x0128) and the code -6 (0xfffffffa).
_AUTH_REJECTED_TAIL = "0128fffffffa"


def is_wpp_auth_rejected(err: BaseException) -> bool:
    """Whether an error is the mat rejecting the Bluetooth key (WPP error -6 on the login)."""
    text = str(err).replace(" ", "").lower()
    return text.startswith("wpperror0x0100:") and text.endswith(_AUTH_REJECTED_TAIL)


class BleStepTimeoutError(TimeoutError):
    """One Bluetooth step (notifications, pairing) got no answer from the adapter in time.

    `pairing_blocked` is set when the step ran through a local adapter and OpenThings could not
    register its pairing agent there (the reason is kept for the advice).
    """

    def __init__(self, step: str, seconds: float) -> None:
        self.step = step
        self.pairing_blocked = ""
        super().__init__(f"{step} got no answer from the Bluetooth adapter within {seconds:.0f} s")


class BleSetupTimeoutError(TimeoutError):
    """A whole Bluetooth task ran past its overall deadline."""

    def __init__(self, seconds: float, last_step: str) -> None:
        self.seconds = seconds
        self.last_step = last_step
        super().__init__(f"The Bluetooth check did not finish within {seconds:.0f} s (last step: {last_step})")


class BleBusyError(RuntimeError):
    """An earlier Bluetooth task on the same mat is still running."""

    def __init__(self, address: str) -> None:
        super().__init__(f"Another Bluetooth task on {address} is still running")


class BleAdapterRefusedError(RuntimeError):
    """The Bluetooth adapter or BlueZ refused a step (pairing, security, link)."""

    def __init__(self, step: str, detail: str) -> None:
        self.step = step
        super().__init__(f"{step} was refused by the Bluetooth adapter: {detail}")


# BlueZ error names (the part after org.bluez.Error.) that mean the link needs security the
# adapter could not give: pairing failed or is not possible there.
_BLUEZ_SECURITY_ERRORS = (
    "authenticationfailed",
    "authenticationcanceled",
    "authenticationtimeout",
    "authenticationrejected",
    "notpermitted",
)
_SECURITY_WORDS = ("auth", "encrypt", "insufficient", "pair")


def bluez_error_name(err: BaseException) -> str:
    """The BlueZ error name of a bleak D-Bus error (e.g. `authenticationfailed`), else ''."""
    name = str(getattr(err, "dbus_error", "") or "")
    if not name:
        text = str(err)
        marker = "org.bluez.Error."
        if marker in text:
            name = text.split(marker, 1)[1].split("]", 1)[0].split(")", 1)[0].split()[0]
        else:
            return ""
    return name.rsplit(".", 1)[-1].lower()


def is_bt_security_error(err: BaseException) -> bool:
    """Whether a Bluetooth error says the link needs pairing or encryption.

    The BlueZ error name decides first; the words are for proxies, which report the
    ATT error as plain text.
    """
    if isinstance(err, (BleStepTimeoutError, BleSetupTimeoutError)):
        return False
    name = bluez_error_name(err)
    if name in _BLUEZ_SECURITY_ERRORS:
        return True
    return any(word in str(err).lower() for word in _SECURITY_WORDS)


def is_bt_layer_error(err: BaseException) -> bool:
    """Whether an error comes from the Bluetooth stack (BlueZ, bleak, the connector), not from the mat or the network."""
    if isinstance(err, (BleStepTimeoutError, BleSetupTimeoutError, BleAdapterRefusedError)):
        return True
    module = type(err).__module__ or ""
    return module.startswith(("bleak", "bleak_retry_connector", "dbus_fast", "habluetooth")) or bool(bluez_error_name(err))


class BleChannelNotFoundError(RuntimeError):
    """The mat offers no characteristic that carries WPP: a hardware layout not known yet."""

    def __init__(self, address: str, offered: list[str]) -> None:
        self.address = address
        self.offered = offered
        super().__init__(
            "This mat does not offer a Bluetooth setup channel that OpenThings knows. "
            f"It offers: {', '.join(offered) or 'nothing'}"
        )


# What each mat last showed over Bluetooth, kept for the support report (newest few mats).
_GATT_SEEN: dict[str, dict[str, Any]] = {}
_GATT_SEEN_MAX = 8


def describe_gatt(client: Any) -> list[dict[str, Any]]:
    """The connected device's services, each with its characteristics and their properties."""
    return [
        {
            "service": str(service.uuid).lower(),
            "characteristics": [
                {"uuid": str(char.uuid).lower(), "properties": sorted(char.properties)}
                for char in service.characteristics
            ],
        }
        for service in (getattr(client, "services", None) or ())
    ]


def gatt_seen(address: str) -> dict[str, Any] | None:
    """Services and chosen setup channel last read from this Bluetooth address, if any."""
    return _GATT_SEEN.get(address.strip().upper())


# What a setup attempt did, step by step, kept whatever the log level is, so the support report
# can show where a check that never finished is stuck. Only fixed words, step timings and short
# error texts go in; the report redacts them like the log.
TRAIL_KEEP = 40  # steps remembered per mat
TRAIL_MATS = 8  # mats remembered
_TRAILS: dict[str, dict[str, Any]] = {}


def trail_note(address: str, text: str, *, reset: bool = False, active: bool = True) -> None:
    """Record one setup step for a mat; `reset` starts a new attempt (the old steps are dropped).

    `active=False` marks a lifecycle or cleanup entry (giving up, releasing the link, a failed
    attempt): it is shown in the trail but never named as the step that stalled.
    """
    key = address.strip().upper()
    now = time.monotonic()
    trail = _TRAILS.get(key)
    if trail is None or reset:
        _TRAILS.pop(key, None)
        trail = {"started": now, "steps": deque(maxlen=TRAIL_KEEP), "running": True, "ended": 0.0, "active": ""}
        _TRAILS[key] = trail
        while len(_TRAILS) > TRAIL_MATS:
            del _TRAILS[next(iter(_TRAILS))]
    if reset:
        trail["running"] = True
    trail["steps"].append((now - trail["started"], text))
    if active:
        trail["active"] = text


def trail_end(address: str) -> None:
    """Mark the attempt for a mat as finished (its steps stay readable)."""
    trail = _TRAILS.get(address.strip().upper())
    if trail is not None:
        trail["running"] = False
        trail["ended"] = time.monotonic()


def active_trail_step(address: str) -> str:
    """The newest step that was really being worked on (not cleanup), for naming what stalled."""
    trail = _TRAILS.get(address.strip().upper())
    return str(trail.get("active") or "") if trail else ""


def setup_trail(address: str) -> dict[str, Any] | None:
    """The steps of the newest setup attempt for a mat: `running`, `elapsed_s`, `idle_s`, `steps`."""
    trail = _TRAILS.get(address.strip().upper())
    if trail is None:
        return None
    steps = [{"at": round(at, 1), "text": text} for at, text in trail["steps"]]
    now = time.monotonic()
    end = now if trail["running"] else trail["ended"]
    last_at = trail["steps"][-1][0] if trail["steps"] else 0.0
    return {
        "running": bool(trail["running"]),
        "elapsed_s": round(end - trail["started"], 1),
        "idle_s": round(now - (trail["started"] + last_at), 1) if trail["running"] else 0.0,
        "steps": steps,
    }


def _package_version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "not installed"


def bluetooth_stack_versions() -> dict[str, str]:
    """Versions of the Bluetooth libraries Home Assistant uses (reads package metadata: blocking)."""
    return {name: _package_version(name) for name in ("bleak", "bleak-retry-connector", "habluetooth")}


def read_bluez_version() -> str:
    """BlueZ version from `bluetoothctl --version`, or 'not readable here' (blocking: run in an executor)."""
    import subprocess

    tool = shutil.which("bluetoothctl")
    if tool is None:
        return "not readable here (no bluetoothctl in this container)"
    try:
        out = subprocess.run(  # noqa: S603
            [tool, "--version"], capture_output=True, text=True, timeout=3, check=False
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "not readable here"
    return out.removeprefix("bluetoothctl:").strip() or "not readable here"


def read_bluetooth_versions() -> tuple[dict[str, str], str]:
    """Library versions and the BlueZ version in one blocking call (run it in one executor job)."""
    return bluetooth_stack_versions(), read_bluez_version()


def _scanner_kind(scanner: Any) -> str:
    details = getattr(scanner, "details", None)
    kind = str(getattr(getattr(details, "scanner_type", None), "value", "") or "")
    if kind == "remote":
        return "proxy"
    if kind in ("usb", "uart") or str(getattr(scanner, "adapter", "") or "").startswith("hci"):
        return "local adapter"
    return "unknown"


def has_local_adapter(hass: HomeAssistant | None) -> bool:
    """Whether Home Assistant has a connectable Bluetooth adapter of its own (BlueZ), besides proxies."""
    return scanner_kinds(hass).get("local adapter", 0) > 0


def local_adapters(hass: HomeAssistant | None) -> list[str]:
    """BlueZ names (`hci0`) of Home Assistant's own adapters."""
    if hass is None or bluetooth is None:
        return []
    try:
        scanners = list(bluetooth.async_current_scanners(hass))
    except Exception:  # noqa: BLE001
        return []
    names: list[str] = []
    for scanner in scanners:
        name = str(getattr(scanner, "adapter", "") or "")
        if _scanner_kind(scanner) == "local adapter" and name.startswith("hci") and name not in names:
            names.append(name)
    return names


def connected_bluez_adapter(client: Any) -> str:
    """`hci0` when the connection really runs through a local BlueZ adapter, else "".

    Home Assistant picks the connection path again when connecting, so the adapter that heard the
    advertisement says nothing certain; the connected backend's device path does.
    """
    backend = getattr(client, "_backend", None) or client
    return bluez_pairing.adapter_of_path(str(getattr(backend, "_device_path", "") or ""))


def adapter_kind(hass: HomeAssistant | None, source: str) -> str:
    """`local adapter`, `proxy` or `unknown` for the scanner with this source address."""
    if hass is None or bluetooth is None or not source:
        return "unknown"
    try:
        scanners = list(bluetooth.async_current_scanners(hass))
    except Exception:  # noqa: BLE001
        return "unknown"
    for scanner in scanners:
        if str(getattr(scanner, "source", "") or "").upper() == source.upper():
            return _scanner_kind(scanner)
    return "unknown"


def scanner_kinds(hass: HomeAssistant | None) -> dict[str, int]:
    """How many connectable scanners of each kind Home Assistant has (`local adapter`, `proxy`, `unknown`)."""
    counts: dict[str, int] = {}
    if hass is None or bluetooth is None:
        return counts
    try:
        scanners = list(bluetooth.async_current_scanners(hass))
    except Exception:  # noqa: BLE001
        return counts
    for scanner in scanners:
        if getattr(scanner, "connectable", True):
            kind = _scanner_kind(scanner)
            counts[kind] = counts.get(kind, 0) + 1
    return counts


def _other_source_possible(hass: HomeAssistant | None, failed: set[str]) -> bool:
    """Whether a connectable scanner other than the failed ones exists (when unsure: yes)."""
    if hass is None or bluetooth is None:
        return True
    try:
        sources = {
            str(getattr(s, "source", "") or "").upper()
            for s in bluetooth.async_current_scanners(hass)
            if getattr(s, "connectable", True)
        }
    except Exception:  # noqa: BLE001
        return True
    return bool(sources - {f.upper() for f in failed})


def _mtu_of(client: Any) -> int | None:
    """The link's ATT MTU as the client reports it (bleak warns when BlueZ was never asked)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return getattr(client, "mtu_size", None)


def char_write_modes(client: Any, char_uuid: str) -> tuple[bool, bool]:
    """(write with response, write without response) as the characteristic's properties offer them."""
    for service in describe_gatt(client):
        for char in service["characteristics"]:
            if char["uuid"] == char_uuid.lower():
                props = set(char["properties"])
                return "write" in props, "write-without-response" in props
    return True, True  # properties unknown: keep the old behaviour


def resolve_wpp_char(client: Any, address: str = "") -> str:
    """UUID of the characteristic that carries WPP on this mat.

    The two known layouts are tried first. A layout not seen before is still used when
    a Withings service has a characteristic that takes writes and sends notifications.
    """
    table = describe_gatt(client)
    chars = [char for service in table for char in service["characteristics"]]
    offered = {char["uuid"] for char in chars}
    chosen = next((uuid for uuid in WPP_CHAR_UUIDS if uuid in offered), None)
    if chosen is None:
        chosen = next(
            (
                char["uuid"]
                for service in table
                if WITHINGS_UUID_MARK in service["service"]
                for char in service["characteristics"]
                if "notify" in char["properties"]
                and {"write", "write-without-response"} & set(char["properties"])
            ),
            None,
        )
    if address:
        key = address.strip().upper()
        _GATT_SEEN.pop(key, None)
        _GATT_SEEN[key] = {
            "services": table,
            "wpp_char": chosen,
            "mtu": _mtu_of(client),
            "seen_at": time.time(),
        }
        while len(_GATT_SEEN) > _GATT_SEEN_MAX:
            del _GATT_SEEN[next(iter(_GATT_SEEN))]
    if chosen is None:
        raise BleChannelNotFoundError(address, [char["uuid"] for char in chars])
    return chosen


def _get_ble_lock(address: str) -> asyncio.Lock:
    """Return a per-BLE-MAC asyncio lock serializing connections cleanly."""
    key = normalize_mac(address)
    lock = _BLE_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _BLE_LOCKS[key] = lock
    return lock


def derive_wifi_mac_from_ble(ble_mac: str) -> str:
    """Derive WSM02 Wi-Fi MAC (typically BLE MAC minus 1 on final octet)."""
    norm = normalize_mac(ble_mac)
    parts = norm.split(":")
    if len(parts) != 6:
        return ""
    try:
        last = int(parts[5], 16)
    except ValueError:
        return ""
    parts[5] = f"{(last - 1) & 0xFF:02x}"
    return ":".join(parts)


def _adv_seen_time(sdev: Any, addr: str) -> float:
    """Return scanner monotonic timestamp for addr, or 0.0 if unknown."""
    scanner = getattr(sdev, "scanner", None)
    ts_map = getattr(scanner, "discovered_device_timestamps", None)
    if not isinstance(ts_map, dict):
        return 0.0
    for key in (addr, addr.upper(), addr.lower()):
        ts = ts_map.get(key)
        if ts is not None:
            return float(ts)
    return 0.0


def has_fresh_ble_adv(
    hass: HomeAssistant | None, address: str, max_age_s: float = 25.0
) -> bool:
    """Return True when HA's Bluetooth stack saw a connectable adv within max_age_s."""
    if hass is None or bluetooth is None or not address:
        return False
    norm = address.strip().upper()
    cutoff = max(0.0, time.monotonic() - max_age_s)
    try:
        scanners = list(
            bluetooth.async_scanner_devices_by_address(hass, norm, connectable=True)
        )
        if any(_adv_seen_time(sdev, norm) >= cutoff for sdev in scanners):
            return True
        service_info = bluetooth.async_last_service_info(hass, norm, connectable=True)
        if service_info is None:
            return False
        seen = float(getattr(service_info, "time", 0.0) or 0.0)
        return seen >= cutoff
    except Exception:  # noqa: BLE001
        return False


def _collect_proxy_health(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """Collect friendly names for standard Home Assistant Bluetooth adapters and proxies."""
    proxies: dict[str, dict[str, Any]] = {}
    if hass is None or bluetooth is None:
        return proxies

    dev_reg = None
    if dr is not None:
        try:
            dev_reg = dr.async_get(hass)
        except Exception:  # noqa: BLE001
            dev_reg = None

    try:
        scanners = list(bluetooth.async_current_scanners(hass))
    except Exception:  # noqa: BLE001
        scanners = []

    for scanner in scanners:
        src = str(getattr(scanner, "source", "") or "").strip().upper()
        if not src:
            continue
        friendly = str(getattr(scanner, "name", "") or src)
        if dev_reg is not None:
            try:
                dev = next(
                    iter(
                        dev_reg.async_get_devices(
                            identifiers={("bluetooth", src)},
                            connections={(dr.CONNECTION_BLUETOOTH, src)},
                        )
                    ),
                    None,
                )
                if dev is not None:
                    friendly = dev.name_by_user or dev.name or friendly
            except Exception:  # noqa: BLE001
                pass
        proxies[src] = {
            "source": src,
            "name": friendly,
            "healthy": True,
        }
    return proxies


def _advertised_model(sinfo: Any) -> int | None:
    """Model number in Withings' service data; None when the advertisement carries none."""
    data = (getattr(sinfo, "service_data", None) or {}).get(WITHINGS_SERVICE_DATA_UUID)
    return data[1] if data and len(data) > 1 else None


def _looks_like_sleep_mat(sinfo: Any, *, include_all: bool = False) -> bool:
    addr = str(getattr(sinfo, "address", "") or "").strip().upper()
    name = str(getattr(sinfo, "name", "") or "").strip()
    lname = name.lower()
    model = _advertised_model(sinfo)
    if model is not None and (include_all or model == MODEL_WSM02):
        return True
    if (
        not include_all
        and (model is not None or any(tok in lname for tok in NON_SLEEP_WITHINGS_HINTS))
        and "sleep" not in lname
        and "wsm02" not in lname
    ):
        return False
    if addr.startswith(WITHINGS_ADDRESS_BLOCKS):
        return True
    mfg = getattr(sinfo, "manufacturer_data", None) or {}
    if 1023 in mfg:
        return True
    uuids = getattr(sinfo, "service_uuids", None) or []
    if any("5749-5448-494e4753" in str(u).lower() for u in uuids):
        return True
    if lname.startswith(("sleep", "wsm02")):
        return True
    return False


def discover_ble_mats(
    hass: HomeAssistant,
    configured_devices: dict[str, Any] | None = None,
    *,
    include_all: bool = False,
) -> dict[str, Any]:
    """Discover advertising Withings Sleep candidates and inspect HA Bluetooth proxy health."""
    if hass is None or bluetooth is None:
        return {
            "devices": [],
            "proxies": [],
            "healthy_proxy_count": 0,
            "recommended_source": "",
        }

    cfg_map = configured_devices or {}
    configured_by_ble: dict[str, str] = {}
    configured_by_wifi: dict[str, dict[str, Any]] = {}
    for wmac, d in cfg_map.items():
        nw = normalize_mac(wmac)
        name = getattr(d, "name", None) or (d.get("name") if isinstance(d, dict) else nw)
        ble_m = (getattr(d, "ble_mac", None) or (d.get("ble_mac") if isinstance(d, dict) else "") or "").strip().upper()
        configured_by_wifi[nw] = {"mac": nw, "name": str(name)}
        if ble_m:
            configured_by_ble[ble_m] = nw

    proxy_map = _collect_proxy_health(hass)
    seen_sources_from_scanners: set[str] = set()
    candidates: list[dict[str, Any]] = []
    now_mono = time.monotonic()

    try:
        discovered = list(bluetooth.async_discovered_service_info(hass, connectable=True))
    except Exception:  # noqa: BLE001
        discovered = []

    best_overall_source = ""
    best_overall_rssi = -999

    for sinfo in discovered:
        if not _looks_like_sleep_mat(sinfo, include_all=include_all):
            continue
        addr = str(sinfo.address).strip().upper()
        scanners = []
        try:
            scanners = list(
                bluetooth.async_scanner_devices_by_address(hass, addr, connectable=True)
            )
        except Exception:  # noqa: BLE001
            scanners = []

        best_src = str(getattr(sinfo, "source", "") or "").strip().upper()
        best_rssi = getattr(sinfo, "rssi", None)
        last_seen_ts = float(getattr(sinfo, "time", 0.0) or 0.0)
        scanner_views: list[dict[str, Any]] = []
        for sdev in scanners:
            src = str(getattr(sdev.scanner, "source", "") or "").strip().upper()
            rssi = getattr(sdev.advertisement, "rssi", None)
            seen = _adv_seen_time(sdev, addr)
            if src:
                seen_sources_from_scanners.add(src)
            if src and src not in proxy_map:
                sname = str(getattr(sdev.scanner, "name", "") or src)
                proxy_map[src] = {
                    "source": src,
                    "name": sname,
                    "healthy": True,
                }
            pinfo = proxy_map.get(src, {})
            healthy = bool(pinfo.get("healthy", True))
            scanner_views.append(
                {
                    "source": src,
                    "proxy_name": pinfo.get("name", src),
                    "rssi": rssi,
                    "healthy": healthy,
                    "age_s": round(max(0.0, now_mono - seen), 1) if seen > 0 else None,
                }
            )
        if scanner_views:
            scanner_views.sort(
                key=lambda item: (
                    item["healthy"],
                    item["rssi"] if item["rssi"] is not None else -127,
                ),
                reverse=True,
            )
            best_src = scanner_views[0]["source"]
            best_rssi = scanner_views[0]["rssi"]
            if best_rssi is not None and best_rssi > best_overall_rssi and scanner_views[0]["healthy"]:
                best_overall_rssi = best_rssi
                best_overall_source = best_src

        derived_wifi = derive_wifi_mac_from_ble(addr)
        matched_cfg = None
        if addr in configured_by_ble:
            matched_cfg = configured_by_wifi.get(configured_by_ble[addr])
        elif derived_wifi and derived_wifi in configured_by_wifi:
            matched_cfg = configured_by_wifi[derived_wifi]

        proxy_meta = proxy_map.get(best_src, {})
        age_s = round(max(0.0, now_mono - last_seen_ts), 1) if last_seen_ts > 0 else None
        name = str(getattr(sinfo, "name", "") or addr)
        if name.upper() == addr and _advertised_model(sinfo) == MODEL_WSM02:
            name = "Sleep mat"  # a passive scan brings no name; Home Assistant then gives the address
        candidates.append(
            {
                "address": addr,
                "name": name,
                "derived_wifi_mac": derived_wifi,
                "rssi": best_rssi,
                "source": best_src,
                "proxy_name": proxy_meta.get("name", best_src or "Local Bluetooth"),
                "proxy_healthy": bool(proxy_meta.get("healthy", True)),
                "age_s": age_s,
                "already_configured": matched_cfg is not None,
                "configured_name": matched_cfg["name"] if matched_cfg else "",
                "configured_mac": matched_cfg["mac"] if matched_cfg else "",
                "scanners": scanner_views,
            }
        )

    candidates.sort(
        key=lambda item: (
            not item["already_configured"],
            item["rssi"] if item["rssi"] is not None else -127,
            item["address"],
        ),
        reverse=True,
    )
    proxies_list = sorted(proxy_map.values(), key=lambda p: (not p["healthy"], p["name"].lower()))
    if not best_overall_source and proxies_list:
        healthy_first = next((p["source"] for p in proxies_list if p["healthy"]), "")
        best_overall_source = healthy_first

    return {
        "devices": candidates,
        "proxies": proxies_list,
        "healthy_proxy_count": sum(1 for p in proxies_list if p["healthy"]),
        "recommended_source": best_overall_source,
    }


def tlv_encode(tag: int, value: bytes) -> bytes:
    """Encode one big-endian WPP TLV element."""
    return tag.to_bytes(2, "big") + len(value).to_bytes(2, "big") + value


def wpp_encode(cmd: int, payload: bytes = b"") -> bytes:
    """Encode a WPP v1 frame."""
    return b"\x01" + cmd.to_bytes(2, "big") + len(payload).to_bytes(2, "big") + payload


def encode_account_secret_set(user_id: int, kl_secret: str) -> bytes:
    """Encode WPP 0x0134 (WPP_CMD_ACCOUNT_SECRET_SET) TLV 0x0135 + 0x0136 payload."""
    uid = int(user_id)
    if uid < 1:
        raise ValueError("user_id must be >= 1")
    kl_bytes = str(kl_secret or "").strip().encode("ascii")
    if not 1 <= len(kl_bytes) <= 32:
        raise ValueError("kl_secret must be 1 to 32 ASCII bytes")
    tlv_0135 = tlv_encode(0x0135, struct.pack(">IB", uid, len(kl_bytes)) + kl_bytes)
    tlv_0136 = tlv_encode(0x0136, bytes([len(kl_bytes)]) + kl_bytes)
    return tlv_0135 + tlv_0136


def frames_complete(data: bytes) -> bool:
    """Return True iff buffer contains >= 1 complete WPP frames and zero remainder."""
    if len(data) < 5:
        return False
    pos = 0
    while pos + 5 <= len(data):
        plen = int.from_bytes(data[pos + 3 : pos + 5], "big")
        if pos + 5 + plen > len(data):
            return False
        pos += 5 + plen
    return pos == len(data)


def parse_wpp_frames(buf: bytes) -> tuple[list[dict[str, Any]], str]:
    """Decode zero or more WPP v1 frames and any trailing incomplete bytes."""
    offset = 0
    frames: list[dict[str, Any]] = []
    while offset + 5 <= len(buf):
        ver = buf[offset]
        cmd = int.from_bytes(buf[offset + 1 : offset + 3], "big")
        plen = int.from_bytes(buf[offset + 3 : offset + 5], "big")
        if offset + 5 + plen > len(buf):
            break
        payload = buf[offset + 5 : offset + 5 + plen]
        tlvs: list[dict[str, Any]] = []
        toff = 0
        tlv_error: str | None = None
        while toff + 4 <= len(payload):
            tid = int.from_bytes(payload[toff : toff + 2], "big")
            tlen = int.from_bytes(payload[toff + 2 : toff + 4], "big")
            toff += 4
            if toff + tlen > len(payload):
                tlv_error = f"truncated_tlv_at_{toff - 4}"
                break
            val = payload[toff : toff + tlen]
            tlvs.append(
                {
                    "type": tid,
                    "type_hex": f"0x{tid:04x}",
                    "length": tlen,
                    "hex": val.hex(),
                }
            )
            toff += tlen
        frames.append(
            {
                "version": ver,
                "command": cmd,
                "command_hex": f"0x{cmd:04x}",
                "payload": payload,
                "payload_length": plen,
                "tlvs": tlvs,
                "tlv_trailing_hex": payload[toff:].hex() if toff < len(payload) else "",
                "tlv_error": tlv_error,
            }
        )
        offset += 5 + plen
    return frames, buf[offset:].hex()


def decode_probe_reply(raw: bytes) -> dict[str, Any]:
    """Decode Withings TLV 0x0101 PROBE_REPLY."""
    try:
        if len(raw) < 4:
            return {"error": f"too_short_{len(raw)}"}
        vid = int.from_bytes(raw[0:2], "big")
        pid = int.from_bytes(raw[2:4], "big")
        off = 4

        def _text() -> str:
            nonlocal off
            if off >= len(raw):
                raise ValueError(f"truncated_str_len_at_{off}")
            slen = raw[off]
            off += 1
            if off + slen > len(raw):
                raise ValueError(f"truncated_str_at_{off}")
            out = raw[off : off + slen].decode("utf-8", errors="replace")
            off += slen
            return out

        def _u32() -> int:
            nonlocal off
            if off + 4 > len(raw):
                raise ValueError(f"truncated_u32_at_{off}")
            out = int.from_bytes(raw[off : off + 4], "big")
            off += 4
            return out

        name = _text()
        mac = _text()
        secret = _text()
        hardware_version = _u32()
        mfg_id = _text()
        bootloader_version = _u32()
        firmware_version = _u32()
        rescue_version = _u32()
        return {
            "vid": vid,
            "pid": pid,
            "name": name,
            "mac": mac,
            "secret": secret,
            "hardware_version": hardware_version,
            "mfg_id": mfg_id,
            "bootloader_version": bootloader_version,
            "firmware_version": firmware_version,
            "rescue_version": rescue_version,
            "trailing_hex": raw[off:].hex(),
        }
    except ValueError as err:
        return {"error": str(err)}


def compute_wpp_auth_hash(challenge: bytes, mac_bytes: bytes, kl_secret: str) -> bytes:
    """Compute 20-byte SHA-1 WPP challenge response."""
    return hashlib.sha1(challenge + mac_bytes + kl_secret.encode("ascii")).digest()  # noqa: S324


class WppStream:
    """Buffered WPP GATT notification consumer and request helper."""

    def __init__(self, client: Any, char_uuid: str, use_response: bool) -> None:
        self.client = client
        self.char_uuid = char_uuid
        self.use_response = use_response
        # The write modes the characteristic really offers (set from its properties once known).
        self.can_write_response = True
        self.can_write_no_response = True
        self._buf = bytearray()
        self._frames: list[dict[str, Any]] = []
        self._event = asyncio.Event()

    def on_notify(self, _sender: Any, data: bytearray) -> None:
        self._buf.extend(data)
        while len(self._buf) >= 5:
            plen = int.from_bytes(self._buf[3:5], "big")
            if len(self._buf) < 5 + plen:
                break
            chunk = bytes(self._buf[: 5 + plen])
            del self._buf[: 5 + plen]
            decoded, _ = parse_wpp_frames(chunk)
            if decoded:
                self._frames.extend(decoded)
                self._event.set()

    async def wait_frame(
        self,
        expected: set[int],
        *,
        timeout: float = 8.0,
        ignore: set[int] | None = None,
    ) -> dict[str, Any]:
        ignore = ignore or set()
        deadline = time.monotonic() + timeout
        while True:
            for i, fr in enumerate(self._frames):
                cmd = fr["command"]
                if cmd in expected:
                    return self._frames.pop(i)
                if cmd == 0x0100:
                    err_fr = self._frames.pop(i)
                    raise RuntimeError(f"WPP error 0x0100: {err_fr['payload'].hex()}")
            if ignore:
                self._frames = [f for f in self._frames if f["command"] not in ignore]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out waiting for {[hex(c) for c in expected]}"
                )
            self._event.clear()
            for f in self._frames:
                if f["command"] in expected or f["command"] == 0x0100:
                    self._event.set()
                    break
            try:
                await asyncio.wait_for(self._event.wait(), timeout=min(remaining, 0.25))
            except TimeoutError:
                pass

    async def send(self, cmd: int, payload: bytes = b"") -> None:
        pkt = wpp_encode(cmd, payload)
        mtu = _mtu_of(self.client) or 23
        chunk = max(20, mtu - 3)
        for i in range(0, len(pkt), chunk):
            await asyncio.wait_for(
                self.client.write_gatt_char(
                    self.char_uuid,
                    pkt[i : i + chunk],
                    response=self.use_response,
                ),
                timeout=10.0,
            )

    async def request(
        self,
        cmd: int,
        payload: bytes = b"",
        *,
        expected: set[int] | None = None,
        timeout: float = 8.0,
        ignore: set[int] | None = None,
    ) -> dict[str, Any]:
        wanted = expected or {cmd}
        # A frame of the awaited kind that is already queued arrived before this request was
        # sent, so it cannot be its answer (a late or repeated reply to an earlier request).
        self._frames = [f for f in self._frames if f["command"] not in wanted]
        await self.send(cmd, payload)
        return await self.wait_frame(wanted, timeout=timeout, ignore=ignore)


def _select_ble_device(
    hass: HomeAssistant,
    addr: str,
    preferred_source: str = "",
    *,
    min_seen_time: float = 0.0,
    exclude_sources: set[str] | None = None,
) -> tuple[Any, dict[str, Any]]:
    excluded = {s.upper() for s in exclude_sources} if exclude_sources else set()
    try:
        scanners = list(
            bluetooth.async_scanner_devices_by_address(hass, addr, connectable=True)
        )
    except Exception:  # noqa: BLE001
        scanners = []

    if scanners and excluded:
        scanners = [
            sdev
            for sdev in scanners
            if (getattr(sdev.scanner, "source", "") or "").upper() not in excluded
        ]

    if scanners and min_seen_time > 0.0:
        fresh = [
            sdev for sdev in scanners if _adv_seen_time(sdev, addr) >= min_seen_time
        ]
        if fresh:
            scanners = fresh
        else:
            scanners = []

    if scanners:
        if preferred_source:
            pref = preferred_source.upper()
            for sdev in scanners:
                if (getattr(sdev.scanner, "source", "") or "").upper() == pref:
                    return sdev.ble_device, {
                        "source": sdev.scanner.source,
                        "rssi": sdev.advertisement.rssi,
                        "name": sdev.ble_device.name,
                    }
            return None, {}
        scanners.sort(
            key=lambda s: (
                s.advertisement.rssi if s.advertisement.rssi is not None else -127
            ),
            reverse=True,
        )
        strongest = scanners[0]
        return strongest.ble_device, {
            "source": strongest.scanner.source,
            "rssi": strongest.advertisement.rssi,
            "name": strongest.ble_device.name,
        }

    service_info = bluetooth.async_last_service_info(hass, addr, connectable=True)
    if service_info is None:
        return None, {}
    seen = float(getattr(service_info, "time", 0.0) or 0.0)
    if min_seen_time > 0.0 and seen < min_seen_time:
        return None, {}
    src = getattr(service_info, "source", None)
    if excluded and (src or "").upper() in excluded:
        return None, {}
    if preferred_source and (src or "").upper() != preferred_source.upper():
        return None, {}
    return service_info.device, {
        "source": src,
        "rssi": service_info.rssi,
        "name": service_info.name,
    }


async def _wait_for_ble_device(
    hass: HomeAssistant,
    addr: str,
    wait_seconds: int,
    preferred_source: str = "",
    *,
    min_seen_time: float = 0.0,
    exclude_sources: set[str] | None = None,
) -> tuple[Any, dict[str, Any]]:
    if bluetooth is None:
        raise RuntimeError("Home Assistant bluetooth component unavailable")
    now_mono = time.monotonic()
    if min_seen_time > now_mono + 3600.0:
        _LOGGER.warning(
            "Ignoring non-monotonic min_seen_time=%.1f (now_mono=%.1f)",
            min_seen_time,
            now_mono,
        )
        eff_min = max(0.0, now_mono - 1.0)
    else:
        eff_min = min_seen_time if min_seen_time > 0.0 else max(0.0, now_mono - 25.0)
    deadline = time.monotonic() + max(0, wait_seconds)
    fallback_deadline: float | None = None

    while True:
        if preferred_source:
            dev, meta = _select_ble_device(
                hass,
                addr,
                preferred_source,
                min_seen_time=eff_min,
                exclude_sources=exclude_sources,
            )
            if dev is not None:
                return dev, meta
            any_dev, any_meta = _select_ble_device(
                hass,
                addr,
                "",
                min_seen_time=eff_min,
                exclude_sources=exclude_sources,
            )
            if any_dev is not None:
                now = time.monotonic()
                if fallback_deadline is None:
                    fallback_deadline = min(deadline, now + 8.0)
                if now >= fallback_deadline:
                    return any_dev, any_meta
        else:
            dev, meta = _select_ble_device(
                hass,
                addr,
                "",
                min_seen_time=eff_min,
                exclude_sources=exclude_sources,
            )
            if dev is not None:
                rssi = meta.get("rssi")
                if rssi is not None and rssi >= -68:
                    return dev, meta
                settle = min(0.3, max(0.0, deadline - time.monotonic()))
                if settle > 0.0:
                    await asyncio.sleep(settle)
                    best_dev, best_meta = _select_ble_device(
                        hass,
                        addr,
                        "",
                        min_seen_time=eff_min,
                        exclude_sources=exclude_sources,
                    )
                    if best_dev is not None:
                        return best_dev, best_meta
                return dev, meta

        now = time.monotonic()
        if now >= deadline:
            if preferred_source:
                any_dev, any_meta = _select_ble_device(
                    hass,
                    addr,
                    "",
                    min_seen_time=eff_min,
                    exclude_sources=exclude_sources,
                )
                if any_dev is not None:
                    return any_dev, any_meta
            raise TimeoutError(f"No connectable BLE advertisement seen for {addr}")
        step = min(0.1, deadline - now)
        if fallback_deadline is not None:
            step = min(step, max(0.05, fallback_deadline - now))
        await asyncio.sleep(step)


SAME_PROXY_MARGIN_DB = 8  # a proxy that just worked is kept unless another is this much stronger
FRESH_SETTLE_S = 1.5  # after the first fresh advertisement, how long other proxies get to report one
GOOD_RSSI_DBM = -68  # at or above this a proxy is taken at once


def fresh_adverts(hass: HomeAssistant, address: str, min_seen_time: float) -> list[dict[str, Any]]:
    """Connectable advertisements of `address` that a proxy or adapter saw at or after `min_seen_time`.

    One entry per scanner: ``{"source", "rssi", "seen"}`` (``seen`` is a monotonic time).
    An advertisement seen before `min_seen_time` is never listed: it says nothing about
    whether the mat is listening now.
    """
    if hass is None or bluetooth is None:
        return []
    addr = address.strip().upper()
    out: dict[str, dict[str, Any]] = {}
    try:
        for sdev in bluetooth.async_scanner_devices_by_address(hass, addr, connectable=True):
            seen = _adv_seen_time(sdev, addr)
            if seen < min_seen_time:
                continue
            src = str(getattr(sdev.scanner, "source", "") or "").upper()
            out[src] = {"source": src, "rssi": sdev.advertisement.rssi, "seen": seen}
    except Exception:  # noqa: BLE001
        pass
    try:
        info = bluetooth.async_last_service_info(hass, addr, connectable=True)
    except Exception:  # noqa: BLE001
        info = None
    if info is not None:
        seen = float(getattr(info, "time", 0.0) or 0.0)
        src = str(getattr(info, "source", "") or "").upper()
        if seen >= min_seen_time and src not in out:
            out[src] = {"source": src, "rssi": getattr(info, "rssi", None), "seen": seen}
    return list(out.values())


def pick_proxy(adverts: list[dict[str, Any]], known_good: str = "") -> dict[str, Any] | None:
    """The proxy to connect through: the strongest recent signal, unless `known_good` is nearly as strong."""
    if not adverts:
        return None

    def rssi(item: dict[str, Any]) -> int:
        return item["rssi"] if item.get("rssi") is not None else -127

    best = max(adverts, key=rssi)
    if known_good:
        keep = next((a for a in adverts if a["source"] == known_good.upper()), None)
        if keep is not None and rssi(keep) >= rssi(best) - SAME_PROXY_MARGIN_DB:
            return keep
    return best


async def async_wait_fresh_advert(
    hass: HomeAssistant,
    address: str,
    min_seen_time: float,
    timeout: float,
    known_good: str = "",
) -> dict[str, Any]:
    """Wait for a connectable advertisement seen at or after `min_seen_time`; return the proxy to use.

    Raises TimeoutError when none shows up within `timeout` seconds.
    """
    deadline = time.monotonic() + max(0.0, timeout)
    settle_until: float | None = None
    while True:
        adverts = fresh_adverts(hass, address, min_seen_time)
        choice = pick_proxy(adverts, known_good)
        if choice is not None:
            now = time.monotonic()
            if settle_until is None:
                settle_until = min(deadline, now + FRESH_SETTLE_S)
            rssi = choice.get("rssi")
            if (rssi is not None and rssi >= GOOD_RSSI_DBM) or now >= settle_until:
                return {**choice, "candidates": len(adverts)}
        if time.monotonic() >= deadline:
            raise TimeoutError(f"No connectable BLE advertisement seen for {address}")
        await asyncio.sleep(min(0.25, max(0.01, deadline - time.monotonic())))



async def _ensure_mtu(client: Any) -> int:
    """The real ATT packet size of the link; BlueZ reports 23 until the MTU is asked for.

    Proxies already know it. On a local BlueZ adapter `_acquire_mtu()` reads it from the
    kernel; when that is not possible the link keeps 23 (20-byte writes), which always works.
    """
    mtu = _mtu_of(client) or 23
    backend = getattr(client, "_backend", None)
    acquire = getattr(backend, "_acquire_mtu", None)
    if acquire is None or getattr(backend, "_mtu_size", 1) is not None:
        return int(mtu)
    try:
        await asyncio.wait_for(acquire(), timeout=MTU_TIMEOUT_S)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not read the Bluetooth packet size, using %d: %s", mtu, err)
        return int(mtu)
    return int(_mtu_of(client) or mtu)


TEARDOWN_STOP_NOTIFY_S = 2.0
TEARDOWN_CLEAR_CACHE_S = 4.0
TEARDOWN_DISCONNECT_S = 4.0
# One cleanup task per connected client, by mat address: {address: {id(client): task}}.
_TEARDOWNS: dict[str, dict[int, asyncio.Task[None]]] = {}


async def _release_client(client: Any, char_uuid: str, subscribed: bool, *, clear_cache: bool = False) -> None:
    """Turn notifications off and drop the link; every step is time-limited and never raises.

    `disconnect()` runs even when the mat already dropped the link (it rebooted after a flash
    or a Wi-Fi join): with a local BlueZ adapter it is what closes bleak's own D-Bus
    connection. While that connection stays open, BlueZ keeps its StartNotify subscription,
    and for a paired mat it turns that subscription back on at the next connection, so every
    notification of the next session would arrive twice (GitHub issue 3).
    """
    if client is None:
        return
    if subscribed and char_uuid:
        try:
            await asyncio.wait_for(client.stop_notify(char_uuid), timeout=TEARDOWN_STOP_NOTIFY_S)
        except Exception:  # noqa: BLE001
            pass
    if clear_cache and getattr(client, "is_connected", False):
        # A proxy can hand back an old service list: forget it, so the next
        # attempt reads the mat's services again.
        try:
            await asyncio.wait_for(client.clear_cache(), timeout=TEARDOWN_CLEAR_CACHE_S)
        except Exception:  # noqa: BLE001
            pass
    try:
        await asyncio.wait_for(client.disconnect(), timeout=TEARDOWN_DISCONNECT_S)
    except Exception:  # noqa: BLE001
        pass


async def _teardown_client(
    address: str, client: Any, char_uuid: str, subscribed: bool, *, clear_cache: bool = False
) -> None:
    """The one cleanup of a client: bounded, and finished even if the caller is cancelled again.

    It also runs for a client whose link already dropped, to release what the Bluetooth
    stack still holds for it (see `_release_client`).

    The first caller starts the cleanup as its own task; any later caller (a retry, shutdown,
    the `finally` of the same operation) joins that task instead of starting or interrupting
    another. Cancelling a caller never cancels the cleanup, so the link is down before the
    mat's lock is handed on. The cleanup is bounded (about 10 s) by its per-step limits.
    """
    if client is None:
        return
    key = address.strip().upper()
    tasks = _TEARDOWNS.setdefault(key, {})
    task = tasks.get(id(client))
    if task is None:
        task = asyncio.ensure_future(_release_client(client, char_uuid, subscribed, clear_cache=clear_cache))
        tasks[id(client)] = task

        def _forget(_t: asyncio.Future[None], _key: str = key, _cid: int = id(client)) -> None:
            group = _TEARDOWNS.get(_key)
            if group is not None:
                group.pop(_cid, None)
                if not group:
                    _TEARDOWNS.pop(_key, None)

        task.add_done_callback(_forget)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done() and task.cancelled():
                break
            cancelled = True  # keep waiting: the link must be down first
        except Exception:  # noqa: BLE001
            break
    if cancelled:
        raise asyncio.CancelledError


async def _drain_teardowns(address: str) -> None:
    """Wait for every cleanup of this mat's clients (never interrupted), before its lock is released."""
    cancelled = False
    while True:
        pending = [t for t in _TEARDOWNS.get(address.strip().upper(), {}).values() if not t.done()]
        if not pending:
            break
        try:
            await asyncio.shield(asyncio.wait(pending))
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


@asynccontextmanager
async def _ble_session(address: str, wait_s: float = LOCK_WAIT_S) -> AsyncIterator[None]:
    """The per-mat lock, with a limit on the wait, so an earlier stuck task is reported, not queued behind."""
    lock = _get_ble_lock(address)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=max(0.1, min(wait_s, LOCK_WAIT_S)))
    except TimeoutError as err:
        raise BleBusyError(address) from err
    try:
        yield
    finally:
        try:
            await _drain_teardowns(address)  # the previous link is down before the next task may start
        finally:
            lock.release()


def _last_trail_step(address: str) -> str:
    """The step that was being worked on when time ran out, never a cleanup entry."""
    return active_trail_step(address) or "before the first step"


@asynccontextmanager
async def _overall_deadline(address: str, seconds: float) -> AsyncIterator[None]:
    """Everything inside must finish within `seconds`, else BleSetupTimeoutError.

    The cancellation unwinds the steps inside, which release the Bluetooth link.
    """
    cm = asyncio.timeout(seconds)
    try:
        async with cm:
            yield
    except TimeoutError as err:
        if cm.expired():
            step = _last_trail_step(address)
            trail_note(address, f"gave up after {seconds:.0f} s; last step: {step}", active=False)
            raise BleSetupTimeoutError(seconds, step) from err
        raise


async def _connect_and_auth(
    hass: HomeAssistant,
    addr: str,
    kl_secret: str = "",
    wait_seconds: int = 45,
    preferred_source: str = "",
    *,
    allow_noauth: bool = False,
    min_seen_time: float = 0.0,
    exclude_sources: set[str] | None = None,
    forget_old_bond: bool = False,
) -> tuple[Any, WppStream, dict[str, Any], dict[str, Any]]:
    """Connect, run WPP 0x0101 + optional 0x0128 mutual SHA-1 auth, and return live stream.

    `forget_old_bond` (the wizard's first check, which follows the mat reset): when BlueZ held a
    pairing key for the mat on the local adapter before the first attempt connected through it, and
    that attempt failed in the Bluetooth layer before notifications were on, the key is removed so
    the second attempt pairs from scratch.
    """
    last_err: Exception | None = None
    failed_sources: set[str] = set(s.upper() for s in exclude_sources) if exclude_sources else set()
    min_seen = min_seen_time
    clean_secret = kl_secret.strip()

    for attempt in range(1, 3):
        use_pref = preferred_source if attempt == 1 else ""
        trail_note(addr, f"waiting for the mat's advertisement (attempt {attempt})")
        if attempt == 2 and failed_sources and not _other_source_possible(hass, failed_sources):
            # Only one adapter or proxy exists: waiting for "another" one cannot succeed.
            failed_sources = set()
        if attempt == 1:
            ble_dev, adv_dict = await _wait_for_ble_device(
                hass,
                addr,
                wait_seconds,
                use_pref,
                min_seen_time=min_seen,
                exclude_sources=failed_sources or None,
            )
        else:
            try:
                try:
                    ble_dev, adv_dict = await _wait_for_ble_device(
                        hass,
                        addr,
                        12 if failed_sources else 25,
                        "",
                        min_seen_time=min_seen,
                        exclude_sources=failed_sources or None,
                    )
                except TimeoutError:
                    if not failed_sources:
                        raise
                    ble_dev, adv_dict = await _wait_for_ble_device(
                        hass,
                        addr,
                        13,
                        "",
                        min_seen_time=min_seen,
                        exclude_sources=None,
                    )
            except TimeoutError:
                # No second advertisement: the first attempt's adapter error says more than "not seen".
                if last_err is not None and (is_bt_layer_error(last_err) or isinstance(last_err, BleChannelNotFoundError)):
                    trail_note(addr, "no new advertisement for the second attempt; reporting the first failure", active=False)
                    raise last_err
                raise
        kind = adapter_kind(hass, str(adv_dict.get("source") or ""))
        _LOGGER.info(
            "BLE connecting %s via source=%s rssi=%s (attempt %d)",
            addr,
            adv_dict.get("source"),
            adv_dict.get("rssi"),
            attempt,
        )
        trail_note(addr, f"connecting through a {kind} (signal {adv_dict.get('rssi')} dBm, attempt {attempt})")
        client = None
        subscribed = False
        char_uuid = ""
        pairing = AsyncExitStack()
        agent = ""  # "on", why the agent is missing, or "" when no local adapter is involved
        bluez_adapter = ""
        keys_before: set[str] = set()  # local adapters that held a key for the mat before connecting
        notified = False  # notifications turned on at some point in this attempt: the link was secured
        try:
            if has_local_adapter(hass):
                if forget_old_bond and attempt == 1:
                    # Read before connecting: a mat that pairs itself at connect must not look like an old key.
                    keys_before = await bluez_pairing.adapters_with_key(local_adapters(hass), addr)
                # Home Assistant may connect through its own adapter whichever one heard the mat, and
                # the mat can ask for pairing right at connect: the agent must exist before that.
                agent = await pairing.enter_async_context(bluez_pairing.pairing_window(addr))
            client = await establish_connection(
                BleakClientWithServiceCache,
                ble_dev,
                ble_dev.name or addr,
                max_attempts=1 if attempt == 1 else 2,
            )
            bluez_adapter = connected_bluez_adapter(client) if agent else ""
            if agent and not bluez_adapter:
                await pairing.aclose()  # connected through a proxy: it pairs by itself
                agent = ""
            _LOGGER.info(
                "BLE connected %s via source=%s mtu=%s",
                addr,
                adv_dict.get("source"),
                _mtu_of(client),
            )
            trail_note(addr, f"connected, reported packet size {_mtu_of(client)}")
            char_uuid = resolve_wpp_char(client, addr)
            _LOGGER.info("BLE setup channel %s on %s", char_uuid, addr)
            trail_note(addr, "setup channel found")

            probe_payload = bytes.fromhex("010101000a012a0006010100000001")
            stream = WppStream(client, char_uuid, use_response=True)
            stream.can_write_response, stream.can_write_no_response = char_write_modes(client, char_uuid)
            if not (stream.can_write_response or stream.can_write_no_response):
                raise RuntimeError(
                    f"The mat's setup channel {char_uuid} does not accept writes "
                    "(its properties offer neither write nor write-without-response)"
                )
            first_response = stream.can_write_response
            if bluez_adapter:
                # The mat turns on notifications only on a bonded link; pair first, as phones do.
                await _pair_through_local_adapter(client, addr, bluez_adapter, agent)

            async def _start_and_probe() -> dict[str, Any]:
                nonlocal subscribed, notified
                t_p0 = time.monotonic()
                trail_note(addr, "turning notifications on")
                try:
                    await asyncio.wait_for(
                        client.start_notify(char_uuid, stream.on_notify), timeout=START_NOTIFY_TIMEOUT_S
                    )
                except TimeoutError as err:
                    raise BleStepTimeoutError("Turning on notifications", START_NOTIFY_TIMEOUT_S) from err
                subscribed = notified = True
                _LOGGER.info(
                    "BLE start_notify OK %s (%.1fs)", addr, time.monotonic() - t_p0
                )
                trail_note(addr, "notifications on")
                try:
                    stream.use_response = first_response
                    await asyncio.wait_for(
                        client.write_gatt_char(char_uuid, probe_payload, response=first_response),
                        timeout=15.0,
                    )
                except Exception as write_err:
                    # The other mode is only tried when the characteristic really offers it.
                    other_ok = stream.can_write_no_response if first_response else stream.can_write_response
                    if is_bt_security_error(write_err) or not other_ok:
                        raise
                    stream.use_response = not first_response
                    await asyncio.wait_for(
                        client.write_gatt_char(char_uuid, probe_payload, response=not first_response),
                        timeout=15.0,
                    )
                _LOGGER.info(
                    "BLE probe write OK %s response=%s (%.1fs)",
                    addr,
                    stream.use_response,
                    time.monotonic() - t_p0,
                )
                trail_note(addr, "probe written, waiting for the mat's reply")
                reply = await stream.wait_frame({0x0101, 0x0128}, timeout=15.0)
                trail_note(addr, "the mat replied")
                return reply

            try:
                fr1 = await _start_and_probe()
            except Exception as err:
                if not is_bt_security_error(err):
                    raise
                trail_note(addr, f"the link needs security ({type(err).__name__}), pairing")
                if subscribed:
                    try:
                        await asyncio.wait_for(client.stop_notify(char_uuid), timeout=2.0)
                    except Exception:  # noqa: BLE001
                        pass
                    subscribed = False
                try:
                    if bluez_adapter:
                        # BlueZ: over the agent's connection, never bleak's pair() (it marks the mat trusted).
                        await asyncio.wait_for(
                            bluez_pairing.pair_device(bluez_adapter, addr, PAIR_TIMEOUT_S), timeout=PAIR_TIMEOUT_S + 1.0
                        )
                    else:
                        await asyncio.wait_for(client.pair(), timeout=PAIR_TIMEOUT_S)
                except TimeoutError as pair_err:
                    raise BleStepTimeoutError("Pairing", PAIR_TIMEOUT_S) from pair_err
                except Exception as pair_err:
                    raise BleAdapterRefusedError(
                        "Pairing", f"{type(pair_err).__name__}: {str(pair_err)[:200]}"
                    ) from pair_err
                trail_note(addr, "paired, probing again")
                fr1 = await _start_and_probe()

            if fr1["command"] == 0x0128:
                while True:
                    newer_idx = next(
                        (i for i, f in enumerate(stream._frames) if f["command"] == 0x0128),
                        None,
                    )
                    if newer_idx is None:
                        break
                    fr1 = stream._frames.pop(newer_idx)
            _LOGGER.info("BLE WPP probe reply %s cmd=0x%04x", addr, fr1["command"])

            probe_reply: dict[str, Any] = {}
            auth_mode = "noauth"
            if fr1["command"] == 0x0128:
                tlv_0122 = next(
                    (t for t in fr1["tlvs"] if t["type"] == 0x0122), None
                )
                if tlv_0122 is None:
                    raise RuntimeError("Missing 0x0122 challenge TLV")
                raw_0122 = bytes.fromhex(tlv_0122["hex"])
                mac_len = raw_0122[0]
                mac_bytes = raw_0122[1 : 1 + mac_len]
                chal_len = raw_0122[1 + mac_len]
                dev_chal = raw_0122[2 + mac_len : 2 + mac_len + chal_len]
                wifi_mac = normalize_mac(mac_bytes.decode("ascii", errors="replace"))
                if not clean_secret:
                    raise BleAuthRequiredError(
                        addr,
                        wifi_mac=wifi_mac,
                        source=str(adv_dict.get("source") or ""),
                        rssi=adv_dict.get("rssi"),
                    )
                auth_mode = "kl_secret"
                _LOGGER.info(
                    "BLE WPP challenge %s mac=%s chal=%s",
                    addr,
                    mac_bytes.decode("ascii", errors="replace"),
                    dev_chal[:4].hex(),
                )
                host_ans = compute_wpp_auth_hash(dev_chal, mac_bytes, clean_secret)
                host_chal = os.urandom(16)
                exp_dev_ans = compute_wpp_auth_hash(host_chal, mac_bytes, clean_secret)

                out = tlv_encode(
                    0x0123, bytes([len(host_ans)]) + host_ans
                ) + tlv_encode(
                    0x0122,
                    bytes([len(mac_bytes)])
                    + mac_bytes
                    + bytes([len(host_chal)])
                    + host_chal,
                )
                fr2 = await stream.request(
                    0x0128, out, expected={0x0101, 0x0128}, timeout=8.0
                )
                while True:
                    for t in fr2["tlvs"]:
                        if t["type"] == 0x0123:
                            ans = bytes.fromhex(t["hex"])
                            if ans[1:] != exp_dev_ans:
                                raise RuntimeError("Device SHA-1 mutual auth mismatch")
                        elif t["type"] == 0x0101:
                            probe_reply = decode_probe_reply(bytes.fromhex(t["hex"]))
                    if probe_reply:
                        break
                    fr2 = await stream.wait_frame({0x0101}, timeout=6.0)
            else:
                if not allow_noauth and not clean_secret:
                    _LOGGER.debug("Connected in NOAUTH mode without kl_secret (%s)", addr)
                tlv_0101 = next(
                    (t for t in fr1["tlvs"] if t["type"] == 0x0101), None
                )
                if tlv_0101 is not None:
                    probe_reply = decode_probe_reply(bytes.fromhex(tlv_0101["hex"]))

            if not probe_reply or "error" in probe_reply:
                raise RuntimeError(f"Invalid probe reply: {probe_reply.get('error') or 'empty'}")

            probe_reply["_auth_mode"] = auth_mode
            await stream.request(
                0x0155, tlv_encode(0x0990, (512).to_bytes(2, "big")), timeout=6.0
            )
            await _ensure_mtu(client)
            trail_note(addr, f"logged in ({auth_mode}), packet size {_mtu_of(client)}")
            _LOGGER.info(
                "BLE WPP auth OK %s fw=%s mode=%s",
                addr,
                probe_reply.get("firmware_version"),
                auth_mode,
            )
            await pairing.aclose()  # bonded now: later connections encrypt with the stored key
            return client, stream, adv_dict, probe_reply
        except asyncio.CancelledError:
            # Cancel, timeout of a wider deadline or Home Assistant stopping: never leave the mat linked.
            trail_note(addr, "cancelled, releasing the Bluetooth link", active=False)
            try:
                await _teardown_client(addr, client, char_uuid, subscribed)
            finally:
                await pairing.aclose()
            raise
        except Exception as err:  # noqa: BLE001
            if is_wpp_auth_rejected(err):
                err = BleAuthRejectedError(addr, str(err))
            if isinstance(err, BleStepTimeoutError) and bluez_adapter and agent != "on":
                err.pairing_blocked = agent
            last_err = err
            src = adv_dict.get("source")
            _LOGGER.warning(
                "BLE connect attempt %d via source=%s failed for %s: %s",
                attempt,
                src,
                addr,
                err,
            )
            trail_note(addr, f"attempt {attempt} failed: {type(err).__name__}: {str(err)[:160]}", active=False)
            if src:
                failed_sources.add(str(src).upper())
            min_seen = max(min_seen, time.monotonic() - 1.0)
            try:
                await _teardown_client(
                    addr, client, char_uuid, subscribed, clear_cache=isinstance(err, BleChannelNotFoundError)
                )
            finally:
                await pairing.aclose()
            if bluez_adapter in keys_before and not notified and is_bt_layer_error(err):
                # Setup follows a reset, and securing the link with a key BlueZ kept from before failed:
                # the mat no longer has that key. The second attempt pairs from scratch.
                if await bluez_pairing.forget_stale_bond(bluez_adapter, addr):
                    trail_note(addr, "removed an old pairing key the mat no longer has; pairing again", active=False)
                    min_seen = max(min_seen, time.monotonic())
            if isinstance(err, BleAuthRejectedError):
                # Eligible mats can take a new key over their encrypted check-in.
                note_auth_rejected(hass, addr, clean_secret)
                raise err
            if isinstance(err, BleAuthRequiredError) or "mutual auth" in str(err).lower():
                raise
            if attempt == 1:
                await asyncio.sleep(1.0)
    if isinstance(last_err, (BleChannelNotFoundError, BleStepTimeoutError, BleAdapterRefusedError)):
        raise last_err
    raise RuntimeError(f"Bluetooth connection to {addr} failed: {last_err}") from last_err


async def _pair_through_local_adapter(client: Any, addr: str, adapter: str, agent: str) -> None:
    """Pair (Just Works, bonded) before the first secured step; a failure is noted and the probe goes on.

    The pairing goes over the agent's own D-Bus connection (`bluez_pairing.pair_device`), so BlueZ
    asks that agent and the mat is not marked as trusted (bleak's `pair()` would do both otherwise).
    """
    bondable = {True: "yes", False: "no"}.get(await bluez_pairing.adapter_bondable(adapter), "unknown")
    if agent == "on":
        trail_note(addr, f"connected through local adapter {adapter}; pairing agent on (adapter allows bonding: {bondable})")
    else:
        trail_note(
            addr,
            f"connected through local adapter {adapter}; pairing agent not available "
            f"({agent[:120]}; adapter allows bonding: {bondable})",
            active=False,
        )
    trail_note(addr, "pairing through the local adapter")
    try:
        result = await asyncio.wait_for(
            bluez_pairing.pair_device(adapter, addr, LOCAL_PAIR_TIMEOUT_S), timeout=LOCAL_PAIR_TIMEOUT_S + 1.0
        )
    except TimeoutError as err:
        raise BleStepTimeoutError("Pairing", LOCAL_PAIR_TIMEOUT_S) from err
    except Exception as err:  # noqa: BLE001 - a mat that does not ask for security may still answer
        name = bluez_error_name(err) or type(err).__name__
        _LOGGER.warning("BLE pairing of %s through the local adapter failed (%s); trying without", addr, name)
        trail_note(addr, f"pairing failed ({name}), trying without it", active=False)
        return
    trail_note(addr, result)


async def async_wait_device_disconnect(
    client: Any,
    timeout_s: float = 10.0,
) -> tuple[bool, float]:
    """Wait after 0x0403 / 0x0151 so device finishes its internal delay and reboots itself."""
    t0 = time.monotonic()
    deadline = t0 + timeout_s
    while getattr(client, "is_connected", False) and time.monotonic() < deadline:
        await asyncio.sleep(0.2)
    return not getattr(client, "is_connected", False), round(time.monotonic() - t0, 2)


async def async_safe_teardown(client: Any, address: str = "") -> None:
    """Close notifications and the connection of a client that is still connected (one shared cleanup)."""
    if client is None:
        return
    try:
        char_uuid = resolve_wpp_char(client)
    except Exception:  # noqa: BLE001
        char_uuid = ""
    await _teardown_client(address, client, char_uuid, bool(char_uuid))


async def async_probe_device(
    hass: HomeAssistant,
    address: str,
    kl_secret: str,
    *,
    wait_seconds: int = 45,
    preferred_source: str = "",
) -> dict[str, Any]:
    """Connect and return sanitized device metadata (never leaks raw factory secret)."""
    addr = address.strip().upper()
    async with _ble_session(addr):
        client = None
        trail_note(addr, "probe started", reset=True)
        try:
            async with _overall_deadline(addr, wait_seconds + CONNECT_BUDGET_S):
                client, _stream, adv, probe = await _connect_and_auth(
                    hass, addr, kl_secret.strip(), wait_seconds, preferred_source
                )
                return {
                    "ok": True,
                    "address": addr,
                    "name": probe.get("name"),
                    "mac": probe.get("mac"),
                    "vid": probe.get("vid"),
                    "pid": probe.get("pid"),
                    "hardware_version": probe.get("hardware_version"),
                    "firmware_version": probe.get("firmware_version"),
                    "bootloader_version": probe.get("bootloader_version"),
                    "rescue_version": probe.get("rescue_version"),
                    "mfg_id": probe.get("mfg_id"),
                    "has_factory_secret": bool(probe.get("secret")),
                    "source": adv.get("source"),
                    "rssi": adv.get("rssi"),
                }
        finally:
            await async_safe_teardown(client, addr)
            trail_end(addr)


async def async_probe_for_onboarding(
    hass: HomeAssistant,
    address: str,
    *,
    kl_secret: str = "",
    allow_noauth: bool = True,
    min_seen_time: float = 0.0,
    wait_seconds: int = FIRST_CHECK_WAIT_S,
    preferred_source: str = "",
    scan_wifi: bool = True,
    deadline_at: float | None = None,
    forget_old_bond: bool = False,
) -> dict[str, Any]:
    """Server-side probe capturing factory secret + optional Wi-Fi scan for onboarding.

    `forget_old_bond` (the wizard's first check, which follows the mat reset): see `_connect_and_auth`.

    The whole check has one absolute deadline (`deadline_at`, a `time.monotonic()` value; default:
    `FIRST_CHECK_DEADLINE_S` from now) that covers the wait for the mat's lock, the advertisement
    wait, connecting, logging in, the optional Wi-Fi scan and the cleanup. The last
    `TEARDOWN_RESERVE_S` are kept for the cleanup; the scan gets at most `SCAN_SLICE_S` of what is
    left and is skipped (the name can be typed) when too little is left. A scan that runs out of
    time never throws away the identification. Cancelling, or hitting the deadline, releases the link.
    """
    addr = address.strip().upper()
    if deadline_at is None:
        deadline_at = time.monotonic() + FIRST_CHECK_DEADLINE_S
    async with _ble_session(addr, deadline_at - time.monotonic() - TEARDOWN_RESERVE_S):
        client = None
        trail_note(addr, "probe started", reset=True)
        limit = max(0.1, deadline_at - time.monotonic() - TEARDOWN_RESERVE_S)
        try:
            async with _overall_deadline(addr, limit):
                client, stream, adv, probe = await _connect_and_auth(
                    hass,
                    addr,
                    kl_secret.strip(),
                    wait_seconds,
                    preferred_source,
                    allow_noauth=allow_noauth,
                    min_seen_time=min_seen_time,
                    forget_old_bond=forget_old_bond,
                )
            # The scan runs outside the overall limit: it has its own slice and its own hard stop, so
            # the limit cannot cancel it and throw away a mat that is already identified.
            wifi_scan: dict[str, Any] = {"current_ssid": "", "networks": []}
            scan_warning = ""
            if scan_wifi:
                scan_budget = min(SCAN_SLICE_S, deadline_at - TEARDOWN_RESERVE_S - time.monotonic())
                scan_warning = (
                    "The mat did not finish listing Wi-Fi networks. Type the network name yourself, "
                    "or check again to scan once more."
                )
                if scan_budget < MIN_SCAN_S:
                    trail_note(addr, "no time left for a Wi-Fi scan", active=False)
                else:
                    trail_note(addr, "scanning for Wi-Fi networks")
                    try:
                        # The scan has its own time slice: running out of it must keep the identification.
                        wifi_scan = await asyncio.wait_for(
                            scan_wifi_on_stream(stream, timeout=scan_budget), timeout=scan_budget + 1.0
                        )
                        scan_warning = ""
                    except Exception as scan_err:  # noqa: BLE001
                        _LOGGER.warning("Wi-Fi scan on %s did not finish: %s", addr, scan_err)
                        trail_note(addr, f"Wi-Fi scan did not finish ({type(scan_err).__name__})", active=False)
            trail_note(addr, "probe finished")
            return {
                "ok": True,
                "address": addr,
                "mac": normalize_mac(probe.get("mac") or ""),
                "pid": probe.get("pid"),
                "mfg_id": probe.get("mfg_id") or "",
                "firmware_version": probe.get("firmware_version"),
                "bootloader_version": probe.get("bootloader_version"),
                "secret": probe.get("secret"),
                "source": adv.get("source"),
                "rssi": adv.get("rssi"),
                "saved_ssid": wifi_scan.get("current_ssid", ""),
                "aps": wifi_scan.get("networks", []),
                "probe": probe,
                "auth_mode": str(probe.get("_auth_mode") or "noauth"),
                "adv": adv,
                "wifi_scan": wifi_scan,
                "scan_warning": scan_warning,
            }
        finally:
            await async_safe_teardown(client, addr)
            trail_end(addr)


async def _owner_cmd(stream: WppStream, val: bytes) -> bytes:
    """Send one owner command and return the reply that echoes its operation byte.

    Every owner command shares one frame type and the mat echoes the operation it ran, so
    a repeated reply to the previous operation is skipped instead of read as this one's.
    """
    fr = await stream.request(0x0170, tlv_encode(0x0170, val), timeout=8.0)
    deadline = time.monotonic() + 8.0  # skipping stale replies gets its own window after the write
    while True:
        rep = next((bytes.fromhex(t["hex"]) for t in fr["tlvs"] if t["type"] == 0x0170), None)
        if rep is None:
            raise RuntimeError("Missing 0x0170 TLV in reply")
        if rep[:2] == val[:2]:
            return rep
        _LOGGER.debug("Skipping an owner reply for another operation: %s", rep[:2].hex())
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for the owner reply")
        fr = await stream.wait_frame({0x0170}, timeout=remaining)


async def _read_owner_target(stream: WppStream) -> dict[str, Any]:
    out = bytearray()
    exp_hdr: tuple[int, int] | None = None
    while True:
        d = await _owner_cmd(stream, bytes([1, 5, len(out)]))
        if len(d) < 5 or d[:2] != b"\x01\x05":
            raise RuntimeError(f"Bad op=5 reply: {d.hex()}")
        if d[2] == 2 and not out:
            return {"unset": True, "status": 2}
        if (
            d[2] != 0
            or d[3] not in (0, 1)
            or not 1 <= d[4] <= 63
            or not 1 <= len(d) - 5 <= 6
        ):
            raise RuntimeError(f"Invalid owner slice: {d.hex()}")
        hdr = (d[3], d[4])
        if exp_hdr is not None and hdr != exp_hdr:
            raise RuntimeError("Owner target changed mid-read")
        exp_hdr = hdr
        out.extend(d[5:])
        if len(out) > d[4]:
            raise RuntimeError("Owner target overflow")
        if len(out) == d[4]:
            return {
                "unset": False,
                "status": 0,
                "transport": "https" if d[3] else "http",
                "host": out.decode("ascii"),
            }


async def _write_owner_target(
    stream: WppStream, host: str, transport: str
) -> dict[str, Any]:
    raw_host = host.encode("ascii")
    if not 1 <= len(raw_host) <= 48:
        raise RuntimeError("Host length must be 1..48 bytes")
    ident = secrets.randbelow(255) + 1
    mode = 1 if transport == "https" else 0
    cmds = [bytes([1, 2, ident, mode, len(raw_host)])]
    for off in range(0, len(raw_host), 6):
        chunk = raw_host[off : off + 6]
        cmds.append(bytes([1, 3, ident, off, len(chunk)]) + chunk)
    cmds.append(bytes([1, 4, ident]))
    for cmd in cmds:
        rep = await _owner_cmd(stream, cmd)
        if rep != bytes([1, cmd[1], 0, mode, 0]):
            raise RuntimeError(f"Owner write op={cmd[1]} rejected: {rep.hex()}")
    rb = await _read_owner_target(stream)
    if rb.get("host") != host or rb.get("transport") != transport:
        raise RuntimeError(f"Owner target readback mismatch: {rb}")
    return rb


async def set_account_secret_on_stream(
    stream: WppStream, user_id: int, kl_secret: str
) -> None:
    """Provision WSM02 account user_id and local BLE pairing secret via WPP 0x0134."""
    payload = encode_account_secret_set(user_id, kl_secret)
    await stream.request(0x0134, payload, timeout=8.0)


async def send_setup_ok_on_stream(stream: WppStream) -> None:
    """Mark WSM02 factory setup complete via WPP 0x0113 (clears NVRAM 0xA2)."""
    await stream.request(0x0113, b"", timeout=8.0)


async def reboot_on_stream(
    stream: WppStream, client: Any, delay_ms: int = 0
) -> bool:
    """Send WPP 0x0151 reboot request and wait for BLE link drop."""
    try:
        await stream.request(
            0x0151,
            tlv_encode(0x098A, int(delay_ms).to_bytes(4, "big")),
            timeout=4.0,
        )
    except Exception:  # noqa: BLE001
        pass
    if client is None:
        return False
    disconnected, _ = await async_wait_device_disconnect(client, timeout_s=6.0)
    return disconnected


async def async_configure_target(
    hass: HomeAssistant,
    address: str,
    kl_secret: str,
    *,
    action: str = "set_and_reboot",
    host: str = "",
    transport: str = "https",
    reboot_delay: int = 0,
    wait_seconds: int = 45,
    preferred_source: str = "",
) -> dict[str, Any]:
    """Configure WPP 0x0170 owner server target and/or trigger reboot in one session."""
    addr = address.strip().upper()
    async with _ble_session(addr):
        client = None
        trail_note(addr, f"{action} started", reset=True)
        try:
            async with _overall_deadline(addr, wait_seconds + CONNECT_BUDGET_S):
                client, stream, adv, probe = await _connect_and_auth(
                    hass, addr, kl_secret.strip(), wait_seconds, preferred_source
                )
                base = {
                    "ok": True,
                    "action": action,
                    "source": adv.get("source"),
                    "firmware_version": probe.get("firmware_version"),
                    "bootloader_version": probe.get("bootloader_version"),
                    "mac": normalize_mac(probe.get("mac") or ""),
                }
                if action == "read":
                    try:
                        return {**base, **(await _read_owner_target(stream))}
                    except Exception as err:  # noqa: BLE001
                        return {**base, "ok": False, "error": str(err)}

                if action == "set":
                    rb = await _write_owner_target(stream, host.strip(), transport)
                    return {**base, **rb, "readback_matches": True}

                if action == "set_and_reboot":
                    try:
                        initial_owner: dict[str, Any] = await _read_owner_target(stream)
                    except Exception as err:  # noqa: BLE001
                        initial_owner = {"error": str(err)}
                    try:
                        rb = await _write_owner_target(stream, host.strip(), transport)
                    except Exception as err:  # noqa: BLE001
                        return {**base, "ok": False, "initial_owner": initial_owner, "error": str(err)}
                    disconnected = await reboot_on_stream(stream, client, reboot_delay)
                    return {
                        **base,
                        **rb,
                        "initial_owner": initial_owner,
                        "readback_matches": True,
                        "reboot_sent": True,
                        "device_disconnected": disconnected,
                    }

                disconnected = await reboot_on_stream(stream, client, reboot_delay)
                return {**base, "reboot_sent": True, "device_disconnected": disconnected}
        finally:
            await async_safe_teardown(client, addr)
            trail_end(addr)


async def stream_ota_image(
    client: Any,
    stream: WppStream,
    image: bytes,
    *,
    pipelined: bool = True,
    packet_delay_ms: int = 35,
    progress_cb: Callable[[int, int, int, int], None] | None = None,
    cancel_event: asyncio.Event | None = None,
) -> dict[str, Any]:
    """Transfer image via WPP 0x0401/0x0402/0x0403 and wait for device self-disconnect."""
    t_start = time.monotonic()
    fr_start = await stream.request(
        0x0401,
        tlv_encode(0x0401, b"\x00" + len(image).to_bytes(4, "big")),
        timeout=90.0,
    )
    pl = fr_start["payload"]
    if len(pl) != 4 or pl[0] != 0:
        raise RuntimeError(f"0x0401 start rejected: {pl.hex()}")
    offered, batch = struct.unpack_from(">HB", pl, 1)
    mtu = _mtu_of(client) or 23
    chunk_size = min(offered, max(20, mtu - 3))
    if not (20 <= chunk_size <= 512) or not (1 <= batch <= 32):
        raise RuntimeError(f"Invalid OTA params offered={offered} batch={batch} mtu={mtu}")

    sent = 0
    packets = 0
    delay_s = max(0, packet_delay_ms) / 1000.0
    total_packets = (len(image) + chunk_size - 1) // chunk_size

    while sent < len(image):
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("BLE firmware upload cancelled")
        chunk = image[sent : sent + chunk_size]
        is_batch_end = ((packets + 1) % batch == 0) or (sent + len(chunk) >= len(image))
        write_with_resp = True if (not pipelined or is_batch_end) else False
        # Never use a write mode the characteristic does not have.
        if not getattr(stream, "can_write_no_response", True):
            write_with_resp = True
        elif not getattr(stream, "can_write_response", True):
            write_with_resp = False

        await asyncio.wait_for(
            client.write_gatt_char(stream.char_uuid, chunk, response=write_with_resp),
            timeout=30.0,
        )
        sent += len(chunk)
        packets += 1

        if packets % batch == 0 and sent < len(image):
            fr_ack = await stream.wait_frame({0x0402}, timeout=60.0)
            if fr_ack["payload"]:
                raise RuntimeError(f"Unexpected 0x0402 payload: {fr_ack['payload'].hex()}")
            if progress_cb is not None:
                progress_cb(sent, len(image), packets, total_packets)
            await asyncio.sleep(0.03)
        elif not write_with_resp and delay_s > 0:
            await asyncio.sleep(delay_s)

    if progress_cb is not None:
        progress_cb(sent, len(image), packets, total_packets)

    fr_done = await stream.wait_frame({0x0403}, timeout=90.0, ignore={0x0402})
    if fr_done["payload"]:
        raise RuntimeError(f"Unexpected 0x0403 payload: {fr_done['payload'].hex()}")

    # Wait until device completes its 501ms delay and drops BLE itself into BL6.
    disconnected, wait_s = await async_wait_device_disconnect(client, timeout_s=10.0)
    return {
        "ok": True,
        "stage": "completed_0403",
        "sent": sent,
        "packets": packets,
        "mtu": mtu,
        "chunk_size": chunk_size,
        "batch": batch,
        "pipelined": pipelined,
        "device_disconnected": disconnected,
        "disconnect_wait_s": wait_s,
        "elapsed_s": round(time.monotonic() - t_start, 2),
    }


async def async_flash_firmware(
    hass: HomeAssistant,
    address: str,
    kl_secret: str,
    image: bytes,
    *,
    expected_sha256: str = "",
    pipelined: bool = True,
    packet_delay_ms: int = 35,
    wait_seconds: int = 120,
    preferred_source: str = "",
    allow_noauth: bool = False,
    min_seen_time: float = 0.0,
    progress_cb: Callable[[int, int, int, int], None] | None = None,
    cancel_event: asyncio.Event | None = None,
) -> dict[str, Any]:
    """Connect over BLE and flash a verified firmware image to WSM02/BL6 device."""
    actual_sha = hashlib.sha256(image).hexdigest().lower()
    if expected_sha256 and actual_sha != expected_sha256.strip().lower():
        raise ValueError(f"Firmware SHA-256 mismatch: {actual_sha}")
    if not (0 < len(image) <= 0xFA000):
        raise ValueError(f"Invalid firmware size: {len(image)}")

    addr = address.strip().upper()
    async with _ble_session(addr):
        client = None
        trail_note(addr, "firmware upload started", reset=True)
        last_log_batch = -5
        try:
            client, stream, adv, probe = await _connect_and_auth(
                hass,
                addr,
                kl_secret.strip(),
                wait_seconds,
                preferred_source,
                allow_noauth=allow_noauth,
                min_seen_time=min_seen_time,
            )
            if probe.get("bootloader_version") != 6:
                raise RuntimeError(f"Unsupported bootloader: {probe.get('bootloader_version')}")

            def _emit_progress(sent: int, total: int, pkts: int, total_pkts: int) -> None:
                nonlocal last_log_batch
                pct = round((sent / total) * 100.0, 1)
                batch_idx = pkts // 15
                if batch_idx - last_log_batch >= 5 or sent >= total:
                    last_log_batch = batch_idx
                    _LOGGER.info(
                        "OTA progress %s: %d/%d bytes (%.1f%%)",
                        addr,
                        sent,
                        total,
                        pct,
                    )
                    if hass is not None:
                        hass.bus.async_fire(
                            EVENT_OTA_PROGRESS,
                            {
                                "address": addr,
                                "sent": sent,
                                "total": total,
                                "packets": pkts,
                                "total_packets": total_pkts,
                                "pct": pct,
                            },
                        )
                if progress_cb is not None:
                    progress_cb(sent, total, pkts, total_pkts)

            res = await stream_ota_image(
                client,
                stream,
                image,
                pipelined=pipelined,
                packet_delay_ms=packet_delay_ms,
                progress_cb=_emit_progress,
                cancel_event=cancel_event,
            )
            res["source"] = adv.get("source")
            res["from_fw"] = probe.get("firmware_version")
            res["auth_mode"] = probe.get("_auth_mode")
            res["sha256"] = actual_sha
            return res
        finally:
            await async_safe_teardown(client, addr)
            trail_end(addr)


def decode_wifi_security(auth_flags: int) -> tuple[str, bool]:
    """Map WSM02 WPP auth_flags bitmask (table 0x735b8) to label and requires_password."""
    if auth_flags == 0x01 or auth_flags == 0:
        return "Open", False
    if auth_flags & 0xF0:
        return "WPA2-Enterprise", True
    if auth_flags == 0x0C:
        return "WPA/WPA2", True
    if auth_flags & 0x08:
        return "WPA2", True
    if auth_flags & 0x04:
        return "WPA", True
    if auth_flags & 0x02:
        return "WEP", True
    return f"Secured (0x{auth_flags:02x})", True


def decode_saved_wifi_tlv(raw: bytes) -> str:
    """Decode TLV 0x0104 reply from WPP 0x0104 GET_WIFI_CONFIG (never exposes password)."""
    if not raw:
        return ""
    slen = raw[0]
    if 1 + slen > len(raw):
        raise ValueError(f"Truncated saved SSID TLV: len={slen} total={len(raw)}")
    return raw[1 : 1 + slen].decode("utf-8", errors="replace")


def decode_wifi_scan_tlv(raw: bytes) -> dict[str, Any]:
    """Decode TLV 0x0103 from WPP 0x0102 WIFI_SCAN_RESULT."""
    if len(raw) < 4:
        raise ValueError(f"Short Wi-Fi scan TLV: {len(raw)}")
    slen = raw[0]
    if 1 + slen + 3 > len(raw):
        raise ValueError(f"Truncated Wi-Fi scan TLV: slen={slen} total={len(raw)}")
    ssid = raw[1 : 1 + slen].decode("utf-8", errors="replace")
    rssi = struct.unpack_from("b", raw, 1 + slen)[0]
    auth_flags = int.from_bytes(raw[2 + slen : 4 + slen], "big")
    security, requires_password = decode_wifi_security(auth_flags)
    return {
        "ssid": ssid,
        "rssi": rssi,
        "auth_flags": auth_flags,
        "security": security,
        "requires_password": requires_password,
    }


def encode_wifi_connect_payload(ssid: str, password: str = "") -> bytes:
    """Build WPP 0x0103 payload containing TLV 0x0104 (ssid pstr + password pstr)."""
    ssid_bytes = ssid.encode("utf-8")
    pass_bytes = password.encode("utf-8")
    if not 1 <= len(ssid_bytes) <= 32:
        raise ValueError("SSID must be 1 to 32 UTF-8 bytes")
    if len(pass_bytes) > 64:
        raise ValueError("Wi-Fi password must be at most 64 UTF-8 bytes")
    val = bytes([len(ssid_bytes)]) + ssid_bytes + bytes([len(pass_bytes)]) + pass_bytes
    return tlv_encode(0x0104, val)


def decode_wifi_connect_reply(tlvs: list[dict[str, Any]]) -> dict[str, Any]:
    """Decode TLV 0x0106 (connect status) and optional TLV 0x010a (AP BSSID)."""
    tlv_0106 = next((t for t in tlvs if t["type"] == 0x0106), None)
    if tlv_0106 is None:
        return {
            "ok": False,
            "saved": False,
            "error_code": "wifi_connect_failed",
            "message": "Device reply missing TLV 0x0106 status",
        }
    raw = bytes.fromhex(tlv_0106["hex"])
    if len(raw) < 10:
        return {
            "ok": False,
            "saved": False,
            "error_code": "wifi_connect_failed",
            "message": f"Malformed TLV 0x0106 length {len(raw)}",
        }
    wifi_rc = raw[0]
    dhcp_rc = raw[1]
    dns_rc = raw[2]
    ip_len = raw[3]
    if ip_len not in (0, 4) or 10 + ip_len != len(raw):
        return {
            "ok": False,
            "saved": False,
            "error_code": "wifi_connect_failed",
            "message": f"Truncated TLV 0x0106 ip_len={ip_len} total={len(raw)}",
        }
    # 6201 0x2eaea packs the resolved target, not the lease the mat got.
    target_ip = ".".join(map(str, raw[4 : 4 + ip_len]))
    probe_rc = raw[4 + ip_len]
    ws_rc = raw[5 + ip_len]
    # Stock always sends -1. Build 116 returns a signed-report correlation ID for a move.
    stamp = int.from_bytes(raw[6 + ip_len : 10 + ip_len], "big")

    bssid = ""
    tlv_010a = next((t for t in tlvs if t["type"] == 0x010A), None)
    if tlv_010a is not None:
        braw = bytes.fromhex(tlv_010a["hex"])
        if len(braw) >= 7:
            blen = min(braw[0], len(braw) - 1)
            bssid = ":".join(f"{b:02x}" for b in braw[1 : 1 + blen])

    if wifi_rc != 0:
        err_map = {
            2: ("wifi_bad_key", "Wi-Fi key rejected (join 2)"),
            3: ("wifi_no_ssid", "Network not found or authentication failed (join 3)"),
        }
        error_code, message = err_map.get(
            wifi_rc, ("wifi_connect_failed", f"Wi-Fi join failed (code {wifi_rc})")
        )
        saved = False
        ok = False
    elif dhcp_rc != 0:
        error_code = "wifi_dhcp_failed"
        message = f"Joined Wi-Fi AP, but DHCP failed (code {dhcp_rc})"
        saved = False
        ok = False
    elif dns_rc:
        error_code = "wifi_target_lookup"
        message = f"Joined Wi-Fi but could not resolve the test address (lookup {dns_rc}). The hub was not tested."
        saved = ok = False
    elif probe_rc or not target_ip:
        error_code = "wifi_hub_unreachable"
        message = f"Joined Wi-Fi but the hub test did not succeed (probe {probe_rc})."
        saved = ok = False
    elif ws_rc:
        error_code = "wifi_save_failed" if ws_rc == 3 else "wifi_association_failed"
        message = f"The hub answered but the mat did not confirm saving Wi-Fi (setup {ws_rc})."
        saved = ok = False
    else:
        error_code = ""
        message = "Connected and saved Wi-Fi"
        saved = True
        ok = True

    return {
        "ok": ok,
        "saved": saved,
        "error_code": error_code,
        "message": message,
        "wifi_rc": wifi_rc,
        "dhcp_rc": dhcp_rc,
        "dns_rc": dns_rc,
        "probe_rc": probe_rc,
        "ws_rc": ws_rc,
        "trial_stamp": stamp if 0x80000000 <= stamp < 0xFFFFFFFF else None,
        "target_ip": target_ip,
        "bssid": bssid,
    }


async def scan_wifi_on_stream(stream: WppStream, *, timeout: float = 25.0) -> dict[str, Any]:
    """Read saved SSID (0x0104) and scan visible 2.4 GHz networks (0x0102)."""
    current_ssid = ""
    deadline = time.monotonic() + timeout  # one clock for the saved-name read and the scan
    try:
        fr_cfg = await stream.request(0x0104, timeout=max(0.5, min(5.0, timeout / 3)))
        tlv_cfg = next((t for t in fr_cfg["tlvs"] if t["type"] == 0x0104), None)
        if tlv_cfg is not None:
            current_ssid = decode_saved_wifi_tlv(bytes.fromhex(tlv_cfg["hex"]))
    except Exception:  # noqa: BLE001
        pass

    await stream.send(0x0102, tlv_encode(0x0102, b"\x00"))
    best_by_ssid: dict[str, dict[str, Any]] = {}
    while True:
        remaining = deadline - time.monotonic()
        try:
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for end of Wi-Fi scan")
            fr = await stream.wait_frame({0x0102}, timeout=remaining)
        except TimeoutError:
            if best_by_ssid:
                break  # the end marker never came, but the networks that did arrive are usable
            raise
        done = not fr["payload"]
        for t in fr["tlvs"]:
            if t["type"] == 0x0100:
                done = True
            elif t["type"] == 0x0103:
                item = decode_wifi_scan_tlv(bytes.fromhex(t["hex"]))
                ssid = item["ssid"]
                if not ssid:
                    continue
                prev = best_by_ssid.get(ssid)
                if prev is None or item["rssi"] > prev["rssi"]:
                    best_by_ssid[ssid] = item
        if done:
            break

    networks = sorted(
        best_by_ssid.values(),
        key=lambda net: (net["rssi"], net["ssid"]),
        reverse=True,
    )
    return {
        "ok": True,
        "current_ssid": current_ssid,
        "networks": networks,
    }


async def configure_wifi_on_stream(
    stream: WppStream,
    ssid: str,
    password: str = "",
    *,
    owner_host: str = "",
    owner_transport: str = "https",
    reboot_after: bool = False,
    client: Any = None,
) -> dict[str, Any]:
    """Optionally update owner hub target, join + save Wi-Fi via WPP 0x0103, and reboot."""
    owner_updated = False
    target_host = owner_host.strip()
    if target_host:
        await _write_owner_target(stream, target_host, owner_transport)
        owner_updated = True

    payload = encode_wifi_connect_payload(ssid, password)
    # Multiple radio attempts, DHCP and the target probe can exceed 45 seconds.
    try:
        fr = await stream.request(0x0103, payload, timeout=90.0)
    except TimeoutError:
        raise TimeoutError("No Bluetooth join result within 90 seconds") from None
    except Exception:  # noqa: BLE001 - a transport exception can include the entire credential frame
        raise RuntimeError("Bluetooth did not return a Wi-Fi join result") from None
    res = decode_wifi_connect_reply(fr["tlvs"])
    res["ssid"] = ssid
    res["owner_updated"] = owner_updated
    res["reboot_sent"] = False
    res["device_disconnected"] = False

    if res["saved"] and reboot_after:
        res["reboot_sent"] = True
        res["device_disconnected"] = await reboot_on_stream(stream, client, delay_ms=0)
    return res


async def async_change_wifi(
    hass: HomeAssistant,
    address: str,
    kl_secret: str,
    ssid: str,
    password: str,
    *,
    owner_host_for: Callable[[str], str],
    guard: Callable[[], None] | None = None,
    wait_seconds: int = 120,
    preferred_source: str = "",
    min_seen_time: float = 0.0,
) -> dict[str, Any]:
    """Move a set-up mat to another Wi-Fi network over BLE and restart it.

    The mat keeps the transport it already reports to (read from the mat; HTTPS when it
    cannot be read) and is pointed at ``owner_host_for(transport)`` again, so it keeps
    syncing to this hub from the new network. ``guard`` runs once the mat is connected and
    before anything is written; it raises to stop the change (someone got into the bed).
    The mat restarts only when the network was joined and saved.
    """
    addr = address.strip().upper()
    async with _ble_session(addr):
        client = None
        trail_note(addr, "Wi-Fi change started", reset=True)
        try:
            client, stream, adv, probe = await _connect_and_auth(
                hass,
                addr,
                kl_secret.strip(),
                wait_seconds,
                preferred_source,
                min_seen_time=min_seen_time,
            )
            if guard is not None:
                guard()
            try:
                transport = str((await _read_owner_target(stream)).get("transport") or "https")
            except Exception:  # noqa: BLE001 - an old or odd owner slot: use the recommended transport
                transport = "https"
            res = await configure_wifi_on_stream(
                stream,
                ssid,
                password,
                owner_host=owner_host_for(transport),
                owner_transport=transport,
                reboot_after=True,
                client=client,
            )
            res["address"] = addr
            res["source"] = adv.get("source")
            res["mac"] = normalize_mac(probe.get("mac") or "")
            return res
        finally:
            await async_safe_teardown(client, addr)
            trail_end(addr)


async def async_provision_v103_on_ble(
    hass: HomeAssistant,
    address: str,
    *,
    kl_secret: str = "",
    allow_noauth: bool = False,
    owner_host: str,
    owner_transport: str = "https",
    ssid: str,
    password: str = "",
    set_account_secret: bool = False,
    user_id: int = 1,
    new_kl_secret: str = "",
    send_setup_ok: bool = False,
    reboot_after: bool = True,
    wait_seconds: int = 120,
    min_seen_time: float = 0.0,
    preferred_source: str = "",
) -> dict[str, Any]:
    """Safely configure owner target, Wi-Fi, optional kl_secret + setup_ok, and reboot."""
    addr = address.strip().upper()
    async with _ble_session(addr):
        client = None
        trail_note(addr, "setup started", reset=True)
        try:
            client, stream, adv, probe = await _connect_and_auth(
                hass,
                addr,
                kl_secret.strip(),
                wait_seconds,
                preferred_source,
                allow_noauth=allow_noauth,
                min_seen_time=min_seen_time,
            )
            fw_ver = probe.get("firmware_version")
            await _write_owner_target(stream, owner_host.strip(), owner_transport)

            wifi_res = await configure_wifi_on_stream(
                stream,
                ssid,
                password,
                owner_host="",
                reboot_after=False,
                client=client,
            )
            if not wifi_res.get("saved"):
                return {
                    **wifi_res,
                    "ok": False,
                    "saved": False,
                    "address": addr,
                    "source": adv.get("source"),
                    "firmware_version": fw_ver,
                    "owner_updated": True,
                    "account_secret_set": False,
                    "setup_ok_sent": False,
                    "reboot_sent": False,
                    "device_disconnected": False,
                }

            account_secret_set = False
            if set_account_secret and new_kl_secret:
                await set_account_secret_on_stream(stream, user_id, new_kl_secret)
                account_secret_set = True

            setup_ok_sent = False
            if send_setup_ok:
                await send_setup_ok_on_stream(stream)
                setup_ok_sent = True

            reboot_sent = False
            disconnected = False
            if reboot_after:
                reboot_sent = True
                disconnected = await reboot_on_stream(stream, client, delay_ms=0)

            return {
                **wifi_res,
                "ok": True,
                "saved": True,
                "address": addr,
                "source": adv.get("source"),
                "firmware_version": fw_ver,
                "owner_updated": True,
                "account_secret_set": account_secret_set,
                "setup_ok_sent": setup_ok_sent,
                "reboot_sent": reboot_sent,
                "device_disconnected": disconnected,
            }
        finally:
            await async_safe_teardown(client, addr)
            trail_end(addr)


async def async_scan_wifi(
    hass: HomeAssistant,
    address: str,
    kl_secret: str,
    *,
    wait_seconds: int = 120,
    preferred_source: str = "",
    min_seen_time: float = 0.0,
    guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Connect over BLE WPP and return saved SSID plus scanned 2.4 GHz APs.

    ``guard`` runs once the mat is connected and logged in, before the scan starts.
    """
    addr = address.strip().upper()
    async with _ble_session(addr):
        client = None
        trail_note(addr, "Wi-Fi scan started", reset=True)
        try:
            client, stream, adv, probe = await _connect_and_auth(
                hass,
                addr,
                kl_secret.strip(),
                wait_seconds,
                preferred_source,
                min_seen_time=min_seen_time,
            )
            if guard is not None:
                guard()
            res = await scan_wifi_on_stream(stream)
            res["address"] = addr
            res["source"] = adv.get("source")
            res["rssi"] = adv.get("rssi")
            res["mac"] = normalize_mac(probe.get("mac") or "")
            return res
        finally:
            await async_safe_teardown(client, addr)
            trail_end(addr)


async def async_configure_wifi(
    hass: HomeAssistant,
    address: str,
    kl_secret: str,
    ssid: str,
    password: str = "",
    *,
    owner_host: str = "",
    owner_transport: str = "https",
    reboot_after: bool = False,
    wait_seconds: int = 120,
    preferred_source: str = "",
) -> dict[str, Any]:
    """Connect over BLE WPP, configure Wi-Fi credentials, and optionally reboot."""
    addr = address.strip().upper()
    async with _ble_session(addr):
        client = None
        trail_note(addr, "Wi-Fi setup started", reset=True)
        try:
            client, stream, adv, probe = await _connect_and_auth(
                hass, addr, kl_secret.strip(), wait_seconds, preferred_source
            )
            res = await configure_wifi_on_stream(
                stream,
                ssid,
                password,
                owner_host=owner_host,
                owner_transport=owner_transport,
                reboot_after=reboot_after,
                client=client,
            )
            res["address"] = addr
            res["source"] = adv.get("source")
            res["mac"] = normalize_mac(probe.get("mac") or "")
            return res
        finally:
            await async_safe_teardown(client, addr)
            trail_end(addr)
