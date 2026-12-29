"""WebSocket API commands for OpenThings Sleep Card, Onboarding Wizard, and Importers."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
from collections.abc import Callable
import time
from pathlib import Path
from typing import Any

from aiohttp import web
import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from .ble_ota import (
    async_configure_target,
    async_configure_wifi,
    async_flash_firmware,
    async_probe_device,
    async_scan_wifi,
    discover_ble_mats,
    gatt_seen,
    read_bluetooth_versions,
    scanner_kinds,
    setup_trail,
)
from .const import (
    firmware_at_least,
    BED_SIDE_LEFT,
    BED_SIDE_RIGHT,
    BED_SIDE_SINGLE,
    CONF_BED_ID,
    CONF_BED_NAME,
    CONF_BED_SIDE,
    CONF_DEVICES,
    CONF_KL_SECRET,
    CONF_MAC,
    CONF_NAME,
    CONF_PERSON_ENTITY_ID,
    CONF_USER_NAME,
    DOMAIN,
    FIRMWARE_DIR_NAME,
    MAX_STORED_NIGHTS,
    MODEL_CODES,
    MODEL_LABELS,
    MODEL_WSM02,
    SLEEP_PUSH_MIN_FIRMWARE,
    find_registry_device,
    normalize_mac,
    normalize_person_entity_id,
    slugify_bed_id,
)
from .calibration_session import PARTS, PLACEMENTS, CalibrationError
from .debug_streams import SECTION_NAMES
from .hub import OVERVIEW_RECENT_NIGHTS
from .presence import mat_freshness
from .snore_clips import SNORE_CLIPS_MIN_FIRMWARE, SOUNDS, valid_epoch
from .importers import (
    async_discover_sleep_sources,
    async_import_from_ha_withings,
)
from .onboarding import (
    OpenThingsOnboardingManager,
    async_find_local_firmware,
)
from .rekey import RekeyError
from .support_report import NEW_ISSUE_URL, REPORT_LOG, build_support_report, install_report_log
from .wifi_remote import supports_wifi_remote
from .wifi_change import (
    BLE_STEP_WAIT_S,
    WifiChangeError,
    WAKE_HINT,
    WifiChangeManager,
    async_reach_mat,
    clear_wake,
    good_proxy,
    note_good_proxy,
    wake_for_bluetooth,
)

_LOGGER = logging.getLogger(__name__)

WS_REGISTERED_KEY = f"{DOMAIN}_ws_registered"
LIVE_SUBS_KEY = f"{DOMAIN}_live_subscriptions"
ONBOARDING_MANAGER_KEY = f"{DOMAIN}_onboarding_manager"
WIFI_CHANGE_MANAGER_KEY = f"{DOMAIN}_wifi_change_manager"
LIVE_LINK_POLL_S = 1.0  # how often a live subscription checks whether its link state changed
LIVE_VITALS_MAX_S = 300  # longest a live heart/breathing view may keep the mat streaming


def _get_hub_and_entry(hass: HomeAssistant):
    for entry in hass.config_entries.async_entries(DOMAIN):
        hub = getattr(entry, "runtime_data", None)
        if hub is not None:
            return hub, entry
    return None, None


def _get_onboarding_manager(hass: HomeAssistant) -> OpenThingsOnboardingManager:
    mgr = hass.data.get(ONBOARDING_MANAGER_KEY)
    if mgr is None:
        mgr = OpenThingsOnboardingManager(hass)
        hass.data[ONBOARDING_MANAGER_KEY] = mgr
    return mgr


def _get_wifi_change_manager(hass: HomeAssistant) -> WifiChangeManager:
    mgr = hass.data.get(WIFI_CHANGE_MANAGER_KEY)
    if mgr is None:
        mgr = WifiChangeManager(hass)
        hass.data[WIFI_CHANGE_MANAGER_KEY] = mgr
    return mgr


def _resolve_device(hub: Any, mac: str | None = None, model: int | None = None):
    if not hub.devices:
        return None
    if mac:
        dev = hub.devices.get(normalize_mac(mac))
        if dev is not None:
            return dev
    if model is not None:
        for dev in hub.devices.values():
            if dev.model == model:
                return dev
    return next(iter(hub.devices.values()))


def _resolve_kl_secret(hub: Any, address: str, provided: str = "") -> str:
    if provided.strip():
        return provided.strip()
    if hub is None:
        return ""
    addr_norm = normalize_mac(address)
    for dev in hub.devices.values():
        if normalize_mac(dev.ble_mac) == addr_norm or normalize_mac(dev.mac) == addr_norm:
            if dev.kl_secret:
                return dev.kl_secret
    return ""


def _list_ha_persons(hass: HomeAssistant | None) -> list[dict[str, Any]]:
    """Return configured Home Assistant person.* states sorted by friendly name."""
    states = getattr(hass, "states", None)
    if states is None or not hasattr(states, "async_all"):
        return []
    persons: list[dict[str, Any]] = []
    for st in states.async_all("person"):
        eid = getattr(st, "entity_id", "")
        if not eid:
            continue
        attrs = getattr(st, "attributes", None) or {}
        persons.append(
            {
                "entity_id": eid,
                "name": str(attrs.get("friendly_name") or eid.removeprefix("person.")),
                "entity_picture": str(attrs.get("entity_picture") or ""),
                "state": str(getattr(st, "state", "") or ""),
            }
        )
    persons.sort(key=lambda p: (p["name"].lower(), p["entity_id"]))
    return persons


def _resolve_person_info(
    hass: HomeAssistant | None,
    person_entity_id: str,
) -> dict[str, str]:
    """Resolve friendly name, portrait URL, and presence state for a linked person."""
    eid = normalize_person_entity_id(person_entity_id)
    if not eid:
        return {
            "person_entity_id": "",
            "person_name": "",
            "person_picture": "",
            "person_state": "",
        }
    states = getattr(hass, "states", None)
    st = states.get(eid) if (states is not None and hasattr(states, "get")) else None
    if st is None:
        return {
            "person_entity_id": eid,
            "person_name": "",
            "person_picture": "",
            "person_state": "",
        }
    attrs = getattr(st, "attributes", None) or {}
    return {
        "person_entity_id": eid,
        "person_name": str(attrs.get("friendly_name") or eid.removeprefix("person.")),
        "person_picture": str(attrs.get("entity_picture") or ""),
        "person_state": str(getattr(st, "state", "") or ""),
    }


def _enrich_beds_with_persons(
    hass: HomeAssistant | None,
    beds: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return copied bed records with live HA person metadata attached to each member."""
    out: list[dict[str, Any]] = []
    for bed in beds:
        members = []
        for member in bed.get("members") or []:
            info = _resolve_person_info(hass, member.get("person_entity_id", ""))
            members.append({**member, **info})
        out.append({**bed, "members": members})
    return out


def _serialize_device_summary(
    dev: Any, hass: HomeAssistant | None = None, hub: Any | None = None
) -> dict[str, Any]:
    if dev.model == MODEL_WSM02:
        snap = hub.get_sleep_snapshot(dev.mac) if hub is not None else dev.engine.current_snapshot()
    else:
        snap = {}
    person_info = _resolve_person_info(hass, getattr(dev, "person_entity_id", ""))
    return {
        "mac": dev.mac,
        "ble_mac": dev.ble_mac,
        "wifi_remote": supports_wifi_remote(dev),
        "name": dev.name,
        "model": dev.model,
        "model_code": MODEL_CODES.get(dev.model, f"ID-{dev.model}"),
        "model_label": MODEL_LABELS.get(dev.model, f"Model {dev.model}"),
        "bootloader_version": dev.bootloader_version,
        "mfg_id": dev.mfg_id,
        "user_id": dev.user_id,
        "user_name": dev.user_name,
        **person_info,
        "bed_id": dev.bed_id,
        "bed_name": dev.bed_name,
        "bed_side": dev.bed_side,
        "firmware_version": dev.firmware_version,
        "supports_live_calibration": dev.model == MODEL_WSM02 and firmware_at_least(dev.firmware_version, 104),
        "supports_snore_clips": dev.model == MODEL_WSM02
        and firmware_at_least(dev.firmware_version, SNORE_CLIPS_MIN_FIRMWARE),
        "snore_clip_count": hub.snore_clip_count(dev.mac) if hub is not None else 0,
        "mat_reports": hub.mat_reports(dev.mac) if hub is not None else [],
        "supports_sleep_push": dev.model == MODEL_WSM02
        and firmware_at_least(dev.firmware_version, SLEEP_PUSH_MIN_FIRMWARE),
        "sleep_push_evidence": [dict(e) for e in dev.sleep_push_evidence],
        "calibration_profile": dict(getattr(dev, "calibration_profile", {}) or {}),
        "learned_nights": hub.bed_calibration.nights_state(dev.mac) if hub is not None else None,
        "watch_entities": [e for e in (dev.heart_entity_id, dev.awake_entity_id) if e],
        "last_seen": dev.last_seen,
        # True: the mat's last check-in used TLS; False: plain HTTP (no live view); None: not yet seen.
        "last_secure": dev.last_secure,
        # "never_seen" | "stale" | "fresh": what the card may call live. A mat that has not
        # reported is never shown as asleep, in bed or live whatever its last stored state was.
        "freshness": (
            hub.mat_freshness(dev.mac)
            if hub is not None
            else mat_freshness(dev.last_seen, bool(dev.engine.in_bed), time.time())
        )
        if dev.model == MODEL_WSM02
        else None,
        "last_ip": dev.last_ip,
        "last_sync_latency_ms": dev.last_sync_latency_ms,
        "session_count": dev.session_count,
        "in_bed": snap.get("in_bed") if dev.model == MODEL_WSM02 else None,
        "sleep_score": snap.get("sleep_score") if dev.model == MODEL_WSM02 else None,
        "hardware_settings": dict(dev.hardware_settings),
    }


def _safe_resolve_firmware_path(hass: HomeAssistant, req_path: str) -> Path | None:
    """Restrict explicit firmware_path to allowed firmware directories."""
    requested = Path(req_path)
    allowed_roots = [
        Path(hass.config.path(FIRMWARE_DIR_NAME)).resolve(),
        (Path(__file__).resolve().parent / "firmware").resolve(),
        Path(hass.config.path("openwithings_firmware")).resolve(),
    ]
    for root in allowed_roots:
        # A bare or relative name is looked up inside each allowed folder.
        candidate = (requested if requested.is_absolute() else root / requested).resolve()
        try:
            candidate.relative_to(root)
            if candidate.is_file():
                return candidate
        except ValueError:
            continue
    return None


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_sleep_data",
        vol.Optional("mac"): str,
        vol.Optional("bed_id"): str,
        vol.Optional("night_id"): str,
    }
)
@websocket_api.async_response
async def ws_get_sleep_data(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _entry = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return

    beds = _enrich_beds_with_persons(hass, hub.list_beds())
    req_mac = msg.get("mac")
    req_bed_id = str(msg.get("bed_id") or "").strip().lower()
    if not req_mac and req_bed_id:
        for bed in beds:
            if bed["bed_id"] == req_bed_id and bed["members"]:
                req_mac = bed["members"][0]["mac"]
                break

    dev = _resolve_device(hub, req_mac, MODEL_WSM02)
    if dev is None or dev.model != MODEL_WSM02:
        connection.send_result(
            msg["id"],
            {
                "configured": False,
                "devices": [_serialize_device_summary(d, hass, hub) for d in hub.devices.values()],
                "beds": beds,
            },
        )
        return

    night_id = msg.get("night_id")
    current = hub.get_sleep_snapshot(dev.mac)
    detail = hub.get_night_detail(dev.mac, night_id)
    # Only the recent nights travel with every refresh; the rest of the year is `get_sleep_history`,
    # fetched when `history_rev` changes.
    overview = await hub.async_get_sleep_overview(dev.mac, nights=OVERVIEW_RECENT_NIGHTS)
    overview.pop("history_rev", None)  # the long history has its own, see below

    # Find matching bed record (so UI renders shared King Left/Right or "+ Add mat")
    active_bed = None
    for bed in beds:
        if any(m["mac"] == dev.mac for m in bed["members"]):
            active_bed = bed
            break

    partner = None
    if active_bed is not None:
        for m in active_bed["members"]:
            if m["mac"] != dev.mac:
                pdev = hub.devices.get(m["mac"])
                if pdev is not None:
                    partner = {
                        **_serialize_device_summary(pdev, hass, hub),
                        "current": hub.get_sleep_snapshot(pdev.mac),
                    }
                    break

    connection.send_result(
        msg["id"],
        {
            "configured": True,
            "device": _serialize_device_summary(dev, hass, hub),
            "partner": partner,
            "bed": active_bed,
            "beds": beds,
            "current": current,
            "night_detail": detail,
            "overview": overview,
            "history_rev": hub.sleep_history_rev(dev.mac),
            "recent_nights": OVERVIEW_RECENT_NIGHTS,
            "main_night_id": dev.engine.main_night_id(),
            "ui_settings": dict(hub.ui_settings),
            "storage_status": hub.get_storage_status(),
            "devices": [_serialize_device_summary(d, hass, hub) for d in hub.devices.values()],
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_sleep_history",
        vol.Optional("mac"): str,
        vol.Optional("nights", default=30): vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_STORED_NIGHTS)),
        vol.Optional("skip", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=MAX_STORED_NIGHTS)),
    }
)
@websocket_api.async_response
async def ws_get_sleep_history(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    dev = _resolve_device(hub, msg.get("mac"), MODEL_WSM02)
    if dev is None or dev.model != MODEL_WSM02:
        connection.send_result(msg["id"], {"nights": []})
        return
    # `history_rev` is the revision the delivered rows were built from, not a later one.
    page = await hub.async_get_sleep_overview(dev.mac, nights=msg["nights"], skip=msg["skip"])
    connection.send_result(msg["id"], {**page, "skip": msg["skip"]})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_night_detail",
        vol.Optional("mac"): str,
        vol.Optional("night_id"): str,
    }
)
@websocket_api.async_response
async def ws_get_night_detail(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    dev = _resolve_device(hub, msg.get("mac"), MODEL_WSM02)
    if dev is None or dev.model != MODEL_WSM02:
        connection.send_result(msg["id"], {"night": None})
        return
    connection.send_result(msg["id"], {"night": hub.get_night_detail(dev.mac, msg.get("night_id"))})


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/list_devices"})
@websocket_api.async_response
async def ws_list_devices(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    area_reg = ar.async_get(hass)
    dev_reg = dr.async_get(hass)
    devices_out = []
    for dev in hub.devices.values():
        item = _serialize_device_summary(dev, hass, hub)
        reg_dev = find_registry_device(dev_reg, dev.mac)
        item["area_id"] = reg_dev.area_id if reg_dev else None
        area_obj = area_reg.async_get_area(reg_dev.area_id) if reg_dev and reg_dev.area_id else None
        item["area_name"] = area_obj.name if area_obj else None
        devices_out.append(item)

    connection.send_result(
        msg["id"],
        {
            "devices": devices_out,
            "beds": _enrich_beds_with_persons(hass, hub.list_beds()),
            "persons": _list_ha_persons(hass),
            "areas": [{"id": a.id, "name": a.name} for a in area_reg.async_list_areas()],
            "hub": {
                "lan_host": hub.lan_host,
                "tls_port": hub.bound_tls_port,
                "http_port": hub.bound_http_port,
                "enable_http": hub.enable_http,
            },
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/ping_device",
        vol.Optional("mac"): str,
    }
)
@websocket_api.async_response
async def ws_ping_device(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    dev = _resolve_device(hub, msg.get("mac"))
    if dev is None:
        connection.send_error(msg["id"], "not_found", "No configured device")
        return
    connection.send_result(
        msg["id"],
        {
            "mac": dev.mac,
            "last_seen": dev.last_seen,
            "supports_live_calibration": dev.model == MODEL_WSM02 and firmware_at_least(dev.firmware_version, 104),
            "calibration_profile": dict(getattr(dev, "calibration_profile", {}) or {}),
            "last_sync_latency_ms": dev.last_sync_latency_ms,
            "firmware_version": dev.firmware_version,
            "last_ip": dev.last_ip,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/ble_discover",
        vol.Optional("all_devices", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_ble_discover(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    res = discover_ble_mats(
        hass,
        hub.devices if hub is not None else None,
        include_all=msg["all_devices"],
    )
    connection.send_result(msg["id"], res)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/ble_probe",
        vol.Required("address"): str,
        vol.Optional("kl_secret", default=""): str,
        vol.Optional("preferred_source", default=""): str,
    }
)
@websocket_api.async_response
async def ws_ble_probe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    kl = _resolve_kl_secret(hub, msg["address"], msg["kl_secret"])
    try:
        res = await async_probe_device(
            hass,
            msg["address"],
            kl,
            preferred_source=msg["preferred_source"],
        )
        connection.send_result(msg["id"], res)
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "ble_failed", str(exc))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/ble_scan_wifi",
        vol.Required("address"): str,
        vol.Optional("mac", default=""): str,
        vol.Optional("kl_secret", default=""): str,
        vol.Optional("preferred_source", default=""): str,
    }
)
@websocket_api.async_response
async def ws_ble_scan_wifi(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    kl = _resolve_kl_secret(hub, msg["address"], msg["kl_secret"])
    if not kl:
        connection.send_error(msg["id"], "missing_kl_secret", "kl_secret is required for Wi-Fi scan")
        return
    mac = normalize_mac(msg["mac"]) if msg["mac"] else ""
    try:
        if mac and hub is not None and mac in hub.devices:
            res = await _scan_after_wake(hass, hub, mac, msg["address"], kl, msg["preferred_source"])
        else:
            res = await async_scan_wifi(
                hass, msg["address"], kl, wait_seconds=120, preferred_source=msg["preferred_source"]
            )
        note_good_proxy(msg["address"], res.get("source"))
        connection.send_result(msg["id"], res)
    except WifiChangeError as err:
        connection.send_error(msg["id"], err.code, " ".join(part for part in (err.message, err.hint) if part))
    except TimeoutError:
        connection.send_error(msg["id"], "ble_timeout", "No Bluetooth signal from the mat. " + WAKE_HINT)
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "ble_failed", str(exc))


async def _scan_after_wake(
    hass: HomeAssistant, hub: Any, mac: str, address: str, kl: str, preferred_source: str
) -> dict[str, Any]:
    """Wake a set-up mat's Bluetooth (it only listens after the `ble` command), then scan through its best proxy."""
    asked_at = time.monotonic()
    wake_for_bluetooth(hub, mac)

    async def step(source: str, min_seen: float, reach: Any) -> dict[str, Any]:
        return await async_scan_wifi(
            hass,
            address,
            kl,
            wait_seconds=BLE_STEP_WAIT_S,
            preferred_source=source,
            min_seen_time=min_seen,
            guard=reach.mark_connected,
        )

    try:
        return await async_reach_mat(
            hass,
            hub,
            mac,
            address,
            step,
            asked_at=asked_at,
            known_good=preferred_source or good_proxy(address),
        )
    finally:
        clear_wake(hub, mac)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/ble_configure_wifi",
        vol.Required("address"): str,
        vol.Optional("kl_secret", default=""): str,
        vol.Required("ssid"): str,
        vol.Optional("password", default=""): str,
        vol.Optional("owner_host", default=""): str,
        vol.Optional("reboot", default=True): bool,
        vol.Optional("preferred_source", default=""): str,
    }
)
@websocket_api.async_response
async def ws_ble_configure_wifi(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    kl = _resolve_kl_secret(hub, msg["address"], msg["kl_secret"])
    if not kl:
        connection.send_error(msg["id"], "missing_kl_secret", "kl_secret is required")
        return
    try:
        res = await async_configure_wifi(
            hass,
            msg["address"],
            kl,
            msg["ssid"],
            msg["password"],
            owner_host=msg["owner_host"],
            reboot_after=msg["reboot"],
            preferred_source=msg["preferred_source"],
        )
        connection.send_result(msg["id"], res)
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "ble_failed", str(exc))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/change_wifi",
        vol.Required("mac"): str,
        vol.Required("ssid"): str,
        vol.Optional("bluetooth", default=False): bool,
        vol.Optional("password", default=""): str,
        vol.Optional("preferred_source", default=""): str,
    }
)
@websocket_api.async_response
async def ws_change_wifi(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Move a set-up mat to another Wi-Fi network. Refused while anyone is in its bed."""
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    try:
        job = await _get_wifi_change_manager(hass).async_start(
            hub,
            msg["mac"],
            msg["ssid"],
            msg["password"],
            preferred_source=msg["preferred_source"],
            bluetooth=msg.get("bluetooth", False),
        )
    except WifiChangeError as err:
        connection.send_error(msg["id"], err.code, " ".join(part for part in (err.message, err.hint) if part))
        return
    connection.send_result(msg["id"], job)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/rekey_bluetooth",
        vol.Required("mac"): str,
    }
)
@websocket_api.async_response
async def ws_rekey_bluetooth(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Change a mat's Bluetooth key over its next check-ins (firmware 112+). Never returns the key."""
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    try:
        status = hub.rekey.request(msg["mac"], "admin_request")
    except RekeyError as err:
        connection.send_error(msg["id"], err.code, err.message)
        return
    connection.send_result(msg["id"], status)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/change_wifi_status",
        vol.Required("mac"): str,
    }
)
@websocket_api.async_response
async def ws_change_wifi_status(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Progress or outcome of the newest Wi-Fi change of a mat (`null` when none ran)."""
    connection.send_result(msg["id"], _get_wifi_change_manager(hass).status(msg["mac"]))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/ble_configure_target",
        vol.Required("address"): str,
        vol.Optional("kl_secret", default=""): str,
        vol.Optional("action", default="set_and_reboot"): vol.In(
            ["read", "set", "reboot", "set_and_reboot"]
        ),
        vol.Optional("host", default=""): str,
        vol.Optional("transport", default="https"): vol.In(["http", "https"]),
        vol.Optional("reboot_delay", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=60000)),
        vol.Optional("preferred_source", default=""): str,
    }
)
@websocket_api.async_response
async def ws_ble_configure_target(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    kl = _resolve_kl_secret(hub, msg["address"], msg["kl_secret"])
    if not kl:
        connection.send_error(msg["id"], "missing_kl_secret", "kl_secret is required")
        return
    try:
        res = await async_configure_target(
            hass,
            msg["address"],
            kl,
            action=msg["action"],
            host=msg["host"],
            transport=msg["transport"],
            reboot_delay=msg["reboot_delay"],
            preferred_source=msg["preferred_source"],
        )
        connection.send_result(msg["id"], res)
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "ble_failed", str(exc))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/ble_flash_firmware",
        vol.Required("address"): str,
        vol.Optional("kl_secret", default=""): str,
        vol.Optional("firmware_path", default=""): str,
        vol.Optional("sha256", default=""): str,
        vol.Optional("allow_noauth", default=False): bool,
        vol.Optional("preferred_source", default=""): str,
    }
)
@websocket_api.async_response
async def ws_ble_flash_firmware(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    kl = _resolve_kl_secret(hub, msg["address"], msg["kl_secret"])
    fw_path = str(msg["firmware_path"] or "").strip()
    if fw_path:
        safe_path = await hass.async_add_executor_job(_safe_resolve_firmware_path, hass, fw_path)
        if safe_path is None:
            connection.send_error(
                msg["id"],
                "invalid_firmware_path",
                "Firmware path must exist inside openthings_firmware/ or component firmware/",
            )
            return
        image = await hass.async_add_executor_job(safe_path.read_bytes)
    else:
        art, image = await async_find_local_firmware(hass, load_bytes=True)
        if art is None or image is None:
            connection.send_error(msg["id"], "firmware_missing", "The setup firmware could not be prepared")
            return

    try:
        res = await async_flash_firmware(
            hass,
            msg["address"],
            kl,
            image,
            expected_sha256=msg["sha256"],
            allow_noauth=msg["allow_noauth"],
            preferred_source=msg["preferred_source"],
        )
        connection.send_result(msg["id"], res)
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "ble_failed", str(exc))


# ---------------------------------------------------------------------------
# Guided Sleep Mat Onboarding Commands
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/onboarding_discover",
        vol.Optional("include_all", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_onboarding_discover(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_onboarding_manager(hass)
    res = await mgr.async_discover_candidates(include_all=msg["include_all"])
    res["beds"] = _enrich_beds_with_persons(hass, res.get("beds") or [])
    res["persons"] = _list_ha_persons(hass)
    res["areas"] = [
        {"id": a.id, "name": a.name} for a in ar.async_get(hass).async_list_areas()
    ]
    connection.send_result(msg["id"], res)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/onboarding_probe",
        vol.Required("ble_address"): str,
        vol.Optional("kl_secret", default=""): str,
        vol.Optional("preferred_source", default=""): str,
        vol.Optional("scan_wifi", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_onboarding_probe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_onboarding_manager(hass)
    hub, _ = _get_hub_and_entry(hass)
    kl = _resolve_kl_secret(hub, msg["ble_address"], msg["kl_secret"])
    res = await mgr.async_probe_candidate(
        msg["ble_address"],
        kl_secret=kl,
        preferred_source=msg["preferred_source"],
        scan_wifi=msg["scan_wifi"],
    )
    connection.send_result(msg["id"], res)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/onboarding_start",
        vol.Required("ble_address"): str,
        vol.Optional("wifi_mac", default=""): str,
        vol.Optional("name", default=""): str,
        vol.Optional("user_id", default=1): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Optional("user_name", default="User"): str,
        vol.Optional("person_entity_id", default=""): str,
        vol.Optional("bed_mode", default="separate"): vol.In(["shared", "separate"]),
        vol.Optional("bed_id", default=""): str,
        vol.Optional("bed_name", default=""): str,
        vol.Optional("bed_side", default="single"): vol.In(
            [BED_SIDE_SINGLE, BED_SIDE_LEFT, BED_SIDE_RIGHT]
        ),
        vol.Optional("partner_mac", default=""): str,
        vol.Optional("area_id", default=""): str,
        vol.Required("ssid"): str,
        vol.Optional("password", default=""): str,
        vol.Optional("kl_secret", default=""): str,
        vol.Optional("secret", default=""): str,
        vol.Optional("preferred_source", default=""): str,
        vol.Optional("owner_transport", default="https"): vol.In(["https", "http"]),
        vol.Optional("force_reflash", default=False): bool,
        vol.Optional("use_custom_firmware", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_onboarding_start(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_onboarding_manager(hass)
    hub, _ = _get_hub_and_entry(hass)
    params = dict(msg)
    params.pop("id", None)
    params.pop("type", None)
    if not params.get("kl_secret"):
        params["kl_secret"] = _resolve_kl_secret(hub, params["ble_address"])
    try:
        res = await mgr.async_start_job(params)
        connection.send_result(msg["id"], res)
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "onboarding_error", str(exc))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/onboarding_resume",
        vol.Required("ble_address"): str,
        vol.Optional("ssid"): str,
        vol.Optional("password"): str,
    }
)
@websocket_api.async_response
async def ws_onboarding_resume(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_onboarding_manager(hass)
    updates = {k: v for k, v in msg.items() if k in {"ssid", "password"}}
    try:
        res = await mgr.async_resume_job(msg["ble_address"], updates)
        connection.send_result(msg["id"], res)
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "onboarding_error", str(exc))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/onboarding_status",
        vol.Optional("ble_address"): str,
    }
)
@websocket_api.async_response
async def ws_onboarding_status(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_onboarding_manager(hass)
    addr = msg.get("ble_address")
    if addr:
        session = mgr.get_session(addr)
        connection.send_result(
            msg["id"],
            {"session": session.to_public_dict() if session else None},
        )
        return
    connection.send_result(msg["id"], {"sessions": mgr.list_sessions()})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/onboarding_cancel",
        vol.Required("ble_address"): str,
    }
)
@websocket_api.async_response
async def ws_onboarding_cancel(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    mgr = _get_onboarding_manager(hass)
    try:
        res = await mgr.async_cancel_job(msg["ble_address"])
        connection.send_result(msg["id"], res)
    except Exception as exc:  # noqa: BLE001
        connection.send_error(msg["id"], "onboarding_error", str(exc))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/onboarding_cancel_probe",
        vol.Required("ble_address"): str,
    }
)
@websocket_api.async_response
async def ws_onboarding_cancel_probe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Stop the first check of a mat (the wizard's Cancel button or closing the wizard)."""
    mgr = _get_onboarding_manager(hass)
    connection.send_result(msg["id"], {"ok": True, "cancelled": mgr.async_cancel_probe(msg["ble_address"])})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/support_report",
        vol.Optional("ble_address", default=""): str,
        vol.Optional("mac", default=""): str,
    }
)
@websocket_api.async_response
async def ws_support_report(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """A report to paste into a GitHub issue, with private details already removed."""
    hub, _ = _get_hub_and_entry(hass)
    mgr = _get_onboarding_manager(hass)
    addr = msg["ble_address"].strip().upper()
    session = mgr.get_session(addr) if addr else None
    names = {person["name"]: "[person]" for person in _list_ha_persons(hass)}
    names.update({area.name: "[room]" for area in ar.async_get(hass).async_list_areas()})
    names[hass.config.location_name] = "[home]"
    versions, bluez = await hass.async_add_executor_job(read_bluetooth_versions)
    environment = {
        "versions": versions,
        "bluez": bluez,
        "scanners": scanner_kinds(hass),
    }
    connection.send_result(
        msg["id"],
        {
            "markdown": build_support_report(
                hub,
                ha_version=HA_VERSION,
                entries=REPORT_LOG.entries,
                ble_address=addr,
                setup=session.to_public_dict() if session is not None else mgr.last_probe.get(addr),
                gatt=gatt_seen(addr) if addr else None,
                about_mac=msg["mac"],
                names=names,
                trail=setup_trail(addr) if addr else None,
                environment=environment,
            ),
            "issue_url": NEW_ISSUE_URL,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/update_bed_assignment",
        vol.Required("mac"): str,
        vol.Optional("name"): str,
        vol.Optional("bed_mode"): vol.In(["shared", "separate"]),
        vol.Optional("bed_name"): str,
        vol.Optional("bed_id"): str,
        vol.Optional("bed_side"): vol.In([BED_SIDE_SINGLE, BED_SIDE_LEFT, BED_SIDE_RIGHT]),
        vol.Optional("person_entity_id"): str,
        vol.Optional("area_id"): str,
    }
)
@websocket_api.async_response
async def ws_update_bed_assignment(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, config_entry = _get_hub_and_entry(hass)
    if hub is None or config_entry is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return

    norm_mac = normalize_mac(msg["mac"])
    dev = hub.devices.get(norm_mac)
    if dev is None:
        connection.send_error(msg["id"], "not_found", f"Unknown device: {norm_mac}")
        return

    devices = [dict(d) for d in config_entry.options.get(CONF_DEVICES, [])]
    target_cfg = next((d for d in devices if normalize_mac(d.get(CONF_MAC, "")) == norm_mac), None)
    if target_cfg is None:
        connection.send_error(msg["id"], "not_found", f"Device config missing for {norm_mac}")
        return

    if msg.get("name"):
        target_cfg[CONF_NAME] = msg["name"].strip()
    if msg.get("bed_name"):
        target_cfg[CONF_BED_NAME] = msg["bed_name"].strip()
        target_cfg[CONF_BED_ID] = slugify_bed_id(msg.get("bed_id") or target_cfg[CONF_BED_NAME])
    elif msg.get("bed_id"):
        target_cfg[CONF_BED_ID] = slugify_bed_id(msg["bed_id"])

    bed_mode = msg.get("bed_mode")
    if bed_mode == "separate":
        target_cfg[CONF_BED_SIDE] = BED_SIDE_SINGLE
        if not msg.get("bed_name"):
            target_cfg[CONF_BED_NAME] = target_cfg.get(CONF_NAME, dev.name)
            target_cfg[CONF_BED_ID] = slugify_bed_id(target_cfg[CONF_BED_NAME])
    elif msg.get("bed_side"):
        target_cfg[CONF_BED_SIDE] = msg["bed_side"]

    if msg.get("area_id") is not None:
        dev_reg = dr.async_get(hass)
        reg_dev = find_registry_device(dev_reg, norm_mac)
        if reg_dev is not None:
            dev_reg.async_update_device(reg_dev.id, area_id=msg["area_id"] or None)

    if "person_entity_id" in msg:
        norm_person = normalize_person_entity_id(msg.get("person_entity_id"))
        target_cfg[CONF_PERSON_ENTITY_ID] = norm_person
        if norm_person:
            pinfo = _resolve_person_info(hass, norm_person)
            if pinfo["person_name"]:
                target_cfg[CONF_USER_NAME] = pinfo["person_name"]

    hub.upsert_device(target_cfg)
    hub._schedule_save()

    hass.config_entries.async_update_entry(
        config_entry,
        options={**config_entry.options, CONF_DEVICES: devices},
    )
    connection.send_result(
        msg["id"],
        {
            "ok": True,
            "mac": norm_mac,
            "name": target_cfg.get(CONF_NAME),
            "bed_id": target_cfg.get(CONF_BED_ID),
            "bed_name": target_cfg.get(CONF_BED_NAME),
            "bed_side": target_cfg.get(CONF_BED_SIDE),
            "person_entity_id": target_cfg.get(CONF_PERSON_ENTITY_ID, ""),
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_hardware_setting",
        vol.Required("mac"): str,
        vol.Required("setting"): vol.In(
            [
                "microphone_snoring",
                "sensitive_presence",
                "apnea_detection",
                "high_frequency_sync",
                "debug_streams",
                "snore_clips",
            ]
        ),
        vol.Required("value"): bool,
    }
)
@websocket_api.async_response
async def ws_set_hardware_setting(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _entry = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    norm_mac = normalize_mac(msg["mac"])
    dev = hub.devices.get(norm_mac)
    if dev is None:
        connection.send_error(msg["id"], "not_found", f"Unknown device: {norm_mac}")
        return
    hub.set_hardware_setting(norm_mac, msg["setting"], bool(msg["value"]))
    connection.send_result(
        msg["id"],
        {
            "ok": True,
            "mac": norm_mac,
            "hardware_settings": dict(dev.hardware_settings),
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_debug_streams",
        vol.Required("mac"): str,
        vol.Optional("start_ts"): int,
        vol.Optional("end_ts"): int,
        vol.Optional("section"): vol.In(list(SECTION_NAMES)),
        vol.Optional("limit", default=5000): vol.All(int, vol.Range(min=1, max=50000)),
    }
)
@websocket_api.async_response
async def ws_get_debug_streams(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Raw stored firmware debug-stream rows (newest `limit` per section in range)."""
    hub, _entry = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    norm_mac = normalize_mac(msg["mac"])
    if norm_mac not in hub.devices:
        connection.send_error(msg["id"], "not_found", f"Unknown device: {norm_mac}")
        return
    sections = await hub.async_query_debug_streams(
        norm_mac,
        msg.get("start_ts"),
        msg.get("end_ts"),
        msg.get("section"),
        msg["limit"],
    )
    connection.send_result(
        msg["id"],
        {
            "ok": True,
            "mac": norm_mac,
            "enabled": bool(hub.devices[norm_mac].hardware_settings.get("debug_streams", False)),
            "sections": sections,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/list_snore_clips",
        vol.Required("mac"): str,
        vol.Optional("start_ts"): int,
        vol.Optional("end_ts"): int,
    }
)
@websocket_api.async_response
async def ws_list_snore_clips(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Stored snoring clips of one mat (admin only): epoch, duration_s, aborted, size, and
    the recorded level (peak, rms, clipped_pct, shift)."""
    hub, _entry = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    norm_mac = normalize_mac(msg["mac"])
    if norm_mac not in hub.devices:
        connection.send_error(msg["id"], "not_found", f"Unknown device: {norm_mac}")
        return
    connection.send_result(
        msg["id"],
        {
            "ok": True,
            "mac": norm_mac,
            "clips": hub.list_snore_clips(norm_mac, msg.get("start_ts"), msg.get("end_ts")),
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/delete_snore_clips",
        vol.Required("mac"): str,
        vol.Optional("epoch"): int,
    }
)
@websocket_api.async_response
async def ws_delete_snore_clips(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete one stored clip (`epoch`) or every clip of the mat (admin only)."""
    hub, _entry = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    norm_mac = normalize_mac(msg["mac"])
    if norm_mac not in hub.devices:
        connection.send_error(msg["id"], "not_found", f"Unknown device: {norm_mac}")
        return
    epoch = msg.get("epoch")
    if epoch is not None:
        try:
            epoch = valid_epoch(epoch)
        except ValueError:
            connection.send_error(msg["id"], "invalid_format", "Invalid clip time")
            return
    deleted = await hub.async_delete_snore_clips(norm_mac, epoch)
    connection.send_result(msg["id"], {"ok": True, "mac": norm_mac, "deleted": deleted})


_CLIP_URL_MAC_RE = re.compile(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}|[0-9a-fA-F]{12}")
_CLIP_URL_EPOCH_RE = re.compile(r"\d{1,10}")


class OpenThingsSnoreClipView(HomeAssistantView):
    """One stored snoring clip as audio/wav. Admin only; the path is validated strictly.

    `?sound=` picks one of `snore_clips.SOUNDS`: "clean" (the default), "original" or "raw", the stored file.
    """

    url = f"/api/{DOMAIN}/snore_clip/{{mac}}/{{epoch}}"
    name = f"api:{DOMAIN}:snore_clip"
    requires_auth = True

    async def get(self, request: web.Request, mac: str, epoch: str) -> web.Response:
        user = request.get("hass_user")
        if user is None or not user.is_admin:
            return web.Response(status=403)
        sound = request.query.get("sound", "clean")
        if not _CLIP_URL_MAC_RE.fullmatch(mac) or not _CLIP_URL_EPOCH_RE.fullmatch(epoch) or sound not in SOUNDS:
            return web.Response(status=400)
        hub, _entry = _get_hub_and_entry(request.app["hass"])
        if hub is None:
            return web.Response(status=503)
        norm_mac = normalize_mac(mac)
        if norm_mac not in hub.devices:
            return web.Response(status=404)
        try:
            wav = await hub.async_read_snore_clip(norm_mac, valid_epoch(epoch), sound)
        except ValueError:
            return web.Response(status=400)
        if wav is None:
            return web.Response(status=404)
        return web.Response(
            body=wav,
            content_type="audio/wav",
            headers={"Cache-Control": "no-store"},
        )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_ui_setting",
        vol.Required("setting"): vol.In(["week_start"]),
        vol.Required("value"): vol.In(["monday", "sunday"]),
    }
)
@websocket_api.async_response
async def ws_set_ui_setting(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _entry = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    try:
        ui_settings = hub.set_ui_setting(msg["setting"], msg["value"])
        await hub.async_save_storage()
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_value", str(err))
        return
    connection.send_result(msg["id"], {"ok": True, "ui_settings": ui_settings})


# ---------------------------------------------------------------------------
# Built-in Withings Sleep Importer Commands
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/import_sources"})
@websocket_api.async_response
async def ws_import_sources(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    res = await async_discover_sleep_sources(hass)
    connection.send_result(msg["id"], res)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/import_from_ha_withings",
        vol.Required("mac"): str,
        vol.Optional("withings_entry_id"): str,
        vol.Optional("mode", default="cloud_and_recorder"): vol.In(
            ["cloud_and_recorder", "cloud", "recorder"]
        ),
        vol.Optional("lookback_days", default=365): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=3650)
        ),
        vol.Optional("dry_run", default=False): bool,
        vol.Optional("overwrite_existing", default=False): bool,
        vol.Optional("statistic_ids"): [str],
    }
)
@websocket_api.async_response
async def ws_import_from_ha_withings(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    try:
        res = await async_import_from_ha_withings(
            hass,
            mac=msg["mac"],
            withings_entry_id=msg.get("withings_entry_id"),
            mode=msg["mode"],
            lookback_days=msg["lookback_days"],
            dry_run=msg["dry_run"],
            overwrite_existing=msg["overwrite_existing"],
            statistic_ids=msg.get("statistic_ids"),
        )
        connection.send_result(msg["id"], res)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.exception("Withings history import failed")
        connection.send_error(msg["id"], "import_failed", str(exc))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/remove_withings_entry",
        vol.Required("entry_id"): str,
        vol.Optional("clear_orphaned_statistics", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_remove_withings_entry(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    entry_id = str(msg["entry_id"]).strip()
    get_entry = getattr(hass.config_entries, "async_get_entry", None)
    entry = get_entry(entry_id) if callable(get_entry) else None
    if entry is None:
        connection.send_error(msg["id"], "not_found", f"Config entry not found: {entry_id}")
        return
    if getattr(entry, "domain", None) != "withings":
        connection.send_error(
            msg["id"],
            "invalid_domain",
            "Only native Home Assistant Withings config entries may be removed here.",
        )
        return

    ent_reg = er.async_get(hass)
    sensor_ids = [
        e.entity_id
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry_id
        and e.platform == "withings"
        and e.domain == "sensor"
    ]
    removed_title = getattr(entry, "title", None) or "Withings"
    await hass.config_entries.async_remove(entry_id)

    cleared_count = 0
    if msg.get("clear_orphaned_statistics", True) and sensor_ids:
        try:
            from homeassistant.components.recorder import get_instance

            recorder = get_instance(hass)
            if recorder is not None and hasattr(recorder, "async_clear_statistics"):
                clear_res = recorder.async_clear_statistics(sensor_ids)
                if inspect.isawaitable(clear_res):
                    await clear_res
                cleared_count = len(sensor_ids)
        except ImportError:
            pass

    connection.send_result(
        msg["id"],
        {
            "ok": True,
            "removed_entry_id": entry_id,
            "removed_title": removed_title,
            "cleared_statistics": cleared_count,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/subscribe_calibration",
        vol.Required("mac"): str,
        vol.Optional("rate_hz", default=5): vol.All(vol.Coerce(int), vol.Range(min=1, max=10)),
        # Live heart/breathing view: adds a ~1 Hz "vitals" result to the frame events.
        # Any live stream ends by itself after max_s seconds and when the integration unloads.
        vol.Optional("vitals", default=False): bool,
        vol.Optional("max_s", default=LIVE_VITALS_MAX_S): vol.All(
            vol.Coerce(int), vol.Range(min=10, max=LIVE_VITALS_MAX_S)
        ),
    }
)
@websocket_api.async_response
async def ws_subscribe_calibration(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    norm_mac = normalize_mac(msg["mac"])
    dev = hub.devices.get(norm_mac)
    if dev is None or dev.model != MODEL_WSM02:
        connection.send_error(msg["id"], "not_found", f"Unknown Sleep Mat: {norm_mac}")
        return

    msg_id = msg["id"]

    @callback
    def _on_frame(frame: dict[str, Any]) -> None:
        connection.send_message(
            websocket_api.event_message(msg_id, {"event": "frame", "frame": frame})
        )

    want_vitals = bool(msg.get("vitals"))
    sub_id = hub.subscribe_calibration(
        norm_mac, _on_frame, rate_hz=msg["rate_hz"], vitals=want_vitals
    )
    timer: asyncio.TimerHandle | None = None
    loop = asyncio.get_running_loop()
    live: set[Callable[[str], None]] = hass.data.setdefault(LIVE_SUBS_KEY, set())

    async def _watch_link() -> None:
        # Tell the card why no frames are arriving, as soon as the answer changes.
        last = hub.get_live_link(norm_mac)
        while True:
            await asyncio.sleep(LIVE_LINK_POLL_S)
            link = hub.get_live_link(norm_mac)
            if link != last:
                last = link
                connection.send_message(
                    websocket_api.event_message(msg_id, {"event": "link", **link})
                )

    link_task = loop.create_task(_watch_link())

    def _cleanup() -> None:
        if timer is not None:
            timer.cancel()
        link_task.cancel()
        hub.unsubscribe_calibration(norm_mac, sub_id)
        live.discard(_end)

    def _unsub() -> None:
        _cleanup()

    def _end(reason: str) -> None:
        if connection.subscriptions.pop(msg_id, None) is None:
            return
        _cleanup()
        connection.send_message(websocket_api.event_message(msg_id, {"event": "ended", "reason": reason}))

    connection.subscriptions[msg_id] = _unsub
    live.add(_end)
    # Every live stream ends by itself, so a forgotten card never keeps the mat busy.
    timer = loop.call_later(msg["max_s"], _end, "time_limit")
    status = {
        **hub.get_calibration_status(norm_mac),
        "subscription_id": sub_id,
        "link": hub.get_live_link(norm_mac),
        **({"vitals": hub.get_live_vitals(norm_mac)} if want_vitals else {}),
    }
    connection.send_result(msg_id, status)
    connection.send_message(
        websocket_api.event_message(msg_id, {"event": "status", **status})
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/calibration_command",
        vol.Required("mac"): str,
        vol.Required("action"): vol.In(
            [
                "capture_baseline",
                "save_profile",
                "reset_defaults",
                "set_rate",
                "rearm_http",
                "ping",
            ]
        ),
        vol.Optional("subscription_id", default=0): vol.Coerce(int),
        vol.Optional("rate_hz", default=5): vol.All(vol.Coerce(int), vol.Range(min=1, max=10)),
        vol.Optional("dp_enter_min", default=0): vol.Coerce(int),
        vol.Optional("p_forest_enter", default=0): vol.Coerce(int),
        vol.Optional("exit_empty_ticks", default=0): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=30)
        ),
        vol.Optional("cal_enabled", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_calibration_command(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    norm_mac = normalize_mac(msg["mac"])
    dev = hub.devices.get(norm_mac)
    if dev is None or dev.model != MODEL_WSM02:
        connection.send_error(msg["id"], "not_found", f"Unknown Sleep Mat: {norm_mac}")
        return

    action = str(msg["action"])
    if action == "set_rate":
        eff_rate = hub.set_calibration_rate(
            norm_mac, int(msg.get("subscription_id") or 0), int(msg["rate_hz"])
        )
        connection.send_result(
            msg["id"],
            {"ok": True, "mac": norm_mac, "action": "set_rate", "rate_hz": eff_rate},
        )
        return

    res = await hub.async_calibration_command(norm_mac, action, msg)
    if res.get("ok"):
        connection.send_result(msg["id"], res)
    else:
        connection.send_error(
            msg["id"],
            str(res.get("error") or "calibration_failed"),
            f"Calibration command {action} failed ({res.get('error') or 'unknown'})",
        )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/calibration_session_start",
        vol.Required("part"): vol.In(PARTS),
        vol.Required("mac"): str,
        vol.Required("placement"): vol.In(PLACEMENTS),
    }
)
@callback
def ws_calibration_session_start(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Start the guided bed calibration on the bed of one mat."""
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    try:
        state = hub.bed_calibration.start(msg["part"], normalize_mac(msg["mac"]), msg["placement"])
    except CalibrationError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(msg["id"], state)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/calibration_session_subscribe",
        vol.Optional("mac"): str,
    }
)
@callback
def ws_calibration_session_subscribe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the calibration state now and at every change."""
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    msg_id = msg["id"]
    live: set[Callable[[str], None]] = hass.data.setdefault(LIVE_SUBS_KEY, set())
    connection.send_result(msg_id)

    @callback
    def _on_state(state: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg_id, {"event": "state", "state": state}))

    unsubscribe = hub.bed_calibration.subscribe(
        _on_state, normalize_mac(msg["mac"]) if msg.get("mac") else None
    )

    def _unsub() -> None:
        unsubscribe()
        live.discard(_end)

    def _end(reason: str) -> None:
        if connection.subscriptions.pop(msg_id, None) is None:
            return
        _unsub()
        connection.send_message(websocket_api.event_message(msg_id, {"event": "ended", "reason": reason}))

    connection.subscriptions[msg_id] = _unsub
    live.add(_end)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/calibration_session_action",
        vol.Required("action"): vol.In(["begin", "redo", "skip", "cancel", "apply", "discard", "finish", "reset"]),
        vol.Optional("mac"): str,
        vol.Optional("session_id"): str,
        vol.Optional("rev"): int,
        vol.Optional("value"): vol.In(["out", "stay"]),
    }
)
@websocket_api.async_response
async def ws_calibration_session_action(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """A button of the calibration screens."""
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    try:
        state = await hub.bed_calibration.action(
            msg["action"],
            normalize_mac(msg["mac"]) if msg.get("mac") else None,
            session_id=msg.get("session_id"),
            rev=msg.get("rev"),
            value=msg.get("value"),
        )
    except CalibrationError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(msg["id"], state)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/record_live_stream",
        vol.Required("mac"): str,
        vol.Required("seconds"): vol.All(vol.Coerce(int), vol.Range(min=10, max=300)),
    }
)
@websocket_api.async_response
async def ws_record_live_stream(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Record raw live frames (for checking the heart/breathing view against a real pulse)."""
    hub, _ = _get_hub_and_entry(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "OpenThings hub is not running")
        return
    res = await hub.async_record_live_stream(normalize_mac(msg["mac"]), msg["seconds"])
    if res.get("ok"):
        connection.send_result(msg["id"], res)
    else:
        connection.send_error(
            msg["id"],
            str(res.get("error") or "record_failed"),
            f"Live recording failed ({res.get('error') or 'unknown'})",
        )


def _redact_keys_in_ws_debug_log() -> None:
    """Make Home Assistant's websocket debug log hide the mat keys it would otherwise print.

    Home Assistant masks a fixed set of key names (password, token, ...) in the messages it
    logs at debug level; our commands also carry `secret` and `kl_secret`.
    """
    try:
        from homeassistant.components.websocket_api import connection as ws_connection

        ws_connection.REDACT_KEYS.update(("secret", "kl_secret"))
    except (ImportError, AttributeError):  # pragma: no cover - a Home Assistant without that set
        _LOGGER.debug("Could not extend the websocket log redaction list")


def async_end_live_subscriptions(hass: HomeAssistant, reason: str = "unloaded") -> None:
    """End every live calibration stream (the integration is unloading)."""
    for end in list(hass.data.get(LIVE_SUBS_KEY, ())):
        end(reason)


def async_register_websocket_api(hass: HomeAssistant) -> None:
    """Register all OpenThings WebSocket commands once per Home Assistant instance."""
    if hass.data.get(WS_REGISTERED_KEY):
        return
    hass.data[WS_REGISTERED_KEY] = True
    _redact_keys_in_ws_debug_log()

    _get_onboarding_manager(hass)
    install_report_log()
    for cmd in (
        ws_get_sleep_data,
        ws_get_sleep_history,
        ws_get_night_detail,
        ws_get_debug_streams,
        ws_list_snore_clips,
        ws_delete_snore_clips,
        ws_list_devices,
        ws_ping_device,
        ws_ble_discover,
        ws_ble_probe,
        ws_ble_scan_wifi,
        ws_ble_configure_wifi,
        ws_change_wifi,
        ws_change_wifi_status,
        ws_rekey_bluetooth,
        ws_ble_configure_target,
        ws_ble_flash_firmware,
        ws_onboarding_discover,
        ws_onboarding_probe,
        ws_onboarding_start,
        ws_onboarding_resume,
        ws_onboarding_status,
        ws_onboarding_cancel,
        ws_onboarding_cancel_probe,
        ws_support_report,
        ws_update_bed_assignment,
        ws_set_hardware_setting,
        ws_set_ui_setting,
        ws_import_sources,
        ws_import_from_ha_withings,
        ws_remove_withings_entry,
        ws_subscribe_calibration,
        ws_calibration_command,
        ws_calibration_session_start,
        ws_calibration_session_subscribe,
        ws_calibration_session_action,
        ws_record_live_stream,
    ):
        websocket_api.async_register_command(hass, cmd)
    if getattr(hass, "http", None) is not None:
        hass.http.register_view(OpenThingsSnoreClipView())
