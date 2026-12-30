"""The OpenThings integration (fully local hub for custom Withings firmware)."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
import json
import logging
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from .ble_ota import (
    async_configure_target,
    async_configure_wifi,
    async_flash_firmware,
    async_scan_wifi,
)
from .const import (
    CARD_ASSET_BASE,
    CARD_URL,
    CONF_DEVICES,
    CONF_ENABLE_HTTP,
    CONF_HTTP_PORT,
    CONF_KL_SECRET,
    CONF_LAN_HOST,
    CONF_MAC,
    CONF_TLS_PORT,
    CONF_UDP_PORT,
    DEFAULT_ENABLE_HTTP,
    DEFAULT_HTTP_PORT,
    DEFAULT_TLS_PORT,
    DEFAULT_UDP_PORT,
    DETAIL_ON_REQUEST_MIN_FIRMWARE,
    DOMAIN,
    FIRMWARE_DIR_NAME,
    VERSION,
    normalize_mac,
)
from .hub import OpenThingsHub
from .importers import (
    OpenThingsExportDownloadView,
    OpenThingsImportUploadView,
    async_import_from_export_bytes,
    async_import_from_ha_withings,
)
from .firmware_images import FirmwareBuildError, async_ensure_firmware
from .nights import GET_NIGHTS_SCHEMA, async_get_nights
from .onboarding import OpenThingsFirmwareUploadView, async_find_local_firmware
from .rekey import RekeyError
from .websocket_api import ONBOARDING_MANAGER_KEY, async_end_live_subscriptions, async_register_websocket_api

_LOGGER = logging.getLogger(__name__)

STOP_HOOK_KEY = f"{DOMAIN}_stop_hook"

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.UPDATE,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type OpenThingsConfigEntry = ConfigEntry[OpenThingsHub]

_HTTP_ASSETS_REGISTERED_KEY = f"{DOMAIN}_http_assets_registered"
_SERVICES_REGISTERED_KEY = f"{DOMAIN}_services_registered"


def _get_hub(hass: HomeAssistant) -> OpenThingsHub:
    for entry in hass.config_entries.async_entries(DOMAIN):
        hub = getattr(entry, "runtime_data", None)
        if hub is not None:
            return hub
    domain_data = hass.data.get(DOMAIN)
    if isinstance(domain_data, dict):
        for item in domain_data.values():
            if isinstance(item, OpenThingsHub):
                return item
    raise HomeAssistantError("OpenThings hub is not loaded")


def _resolve_kl_secret(hub: OpenThingsHub, address: str, provided: str = "") -> str:
    if provided.strip():
        return provided.strip()
    norm = normalize_mac(address)
    for dev in hub.devices.values():
        if normalize_mac(dev.ble_mac) == norm or normalize_mac(dev.mac) == norm:
            if dev.kl_secret:
                return dev.kl_secret
    return ""


def _safe_resolve_allowed_file(
    hass: HomeAssistant,
    req_path: str,
    *,
    roots: list[Path],
) -> Path | None:
    requested = Path(req_path)
    for root in roots:
        resolved_root = root.resolve()
        # A bare or relative name is looked up inside each allowed folder.
        candidate = (requested if requested.is_absolute() else resolved_root / requested).resolve()
        try:
            candidate.relative_to(resolved_root)
            if candidate.is_file():
                return candidate
        except ValueError:
            continue
    return None


async def _async_register_frontend_assets(hass: HomeAssistant) -> None:
    if getattr(hass, "http", None) is None:
        return
    if hass.data.get(_HTTP_ASSETS_REGISTERED_KEY):
        return
    hass.data[_HTTP_ASSETS_REGISTERED_KEY] = True

    hass.http.register_view(OpenThingsImportUploadView())
    hass.http.register_view(OpenThingsExportDownloadView())
    hass.http.register_view(OpenThingsFirmwareUploadView())

    www_dir = Path(__file__).resolve().parent / "www"
    has_www = await hass.async_add_executor_job(www_dir.is_dir)
    if has_www:
        await hass.http.async_register_static_paths(
            [StaticPathConfig(CARD_ASSET_BASE, str(www_dir), cache_headers=False)]
        )

    # Register or cache-bust the Sleep Card module in Lovelace storage resources if writable.
    lovelace = hass.data.get("lovelace")
    resources = getattr(lovelace, "resources", None) if lovelace is not None else None
    if resources is None or not hasattr(resources, "async_items"):
        return
    card_res_url = f"{CARD_URL}?v={VERSION}"
    try:
        # Storage collections load lazily; without this the list is empty at
        # startup and a duplicate card resource would be created every restart.
        if hasattr(resources, "async_get_info"):
            await resources.async_get_info()
        matches = [
            item
            for item in list(resources.async_items())
            if str(item.get("url") or "").split("?", 1)[0] == CARD_URL
        ]
        if not matches:
            await resources.async_create_item({"res_type": "module", "url": card_res_url})
            return
        keep = next((m for m in matches if m.get("url") == card_res_url), matches[0])
        if keep.get("url") != card_res_url and hasattr(resources, "async_update_item"):
            await resources.async_update_item(
                keep["id"], {"res_type": "module", "url": card_res_url}
            )
        if hasattr(resources, "async_delete_item"):
            for extra in matches:
                if extra is not keep:
                    await resources.async_delete_item(extra["id"])
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("Skipping automatic Lovelace resource registration: %s", exc)


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.data.get(_SERVICES_REGISTERED_KEY):
        return
    hass.data[_SERVICES_REGISTERED_KEY] = True

    async def handle_send_command(call: ServiceCall) -> None:
        hub = _get_hub(hass)
        mac = normalize_mac(call.data["mac"])
        if mac not in hub.devices:
            raise HomeAssistantError(f"Unknown OpenThings device: {mac}")
        cmd = str(call.data["command"]).strip()
        if cmd == "reboot":
            from .wifi_change import bed_occupied

            if bed_occupied(hub, mac):
                raise HomeAssistantError(
                    "Someone is in this bed. A restart would cut the sleep tracking; try again when the bed is empty."
                )
        if cmd == "detail":
            if not hub.request_detail(mac):
                raise HomeAssistantError(
                    f"This mat sends its stored minutes only about every 6 hours. Update it to firmware {DETAIL_ON_REQUEST_MIN_FIRMWARE} or newer."
                )
            return
        hub.queue_device_command(mac, cmd)

    async def handle_stage_wifi_ota(call: ServiceCall) -> None:
        hub = _get_hub(hass)
        mac = normalize_mac(call.data["mac"])
        fw_path = str(call.data.get("firmware_path") or "").strip()
        if fw_path:
            if not str(call.data.get("sha256") or "").strip():
                raise HomeAssistantError("sha256 is required when firmware_path is given")
            roots = [
                Path(hass.config.path(FIRMWARE_DIR_NAME)),
                Path(__file__).resolve().parent / "firmware",
                Path(hass.config.path("openwithings_firmware")),
            ]
            safe_path = await hass.async_add_executor_job(
                lambda: _safe_resolve_allowed_file(hass, fw_path, roots=roots)
            )
            if safe_path is None:
                raise HomeAssistantError(
                    "firmware_path must name a file inside openthings_firmware/ or component firmware/"
                )
            image = await hass.async_add_executor_job(safe_path.read_bytes)
        else:
            try:
                _path, image = await async_ensure_firmware(hass)
            except FirmwareBuildError as exc:
                raise HomeAssistantError(f"The recommended firmware could not be prepared: {exc}") from exc
        try:
            hub.stage_wifi_ota(
                mac,
                image,
                expected_sha256=str(call.data.get("sha256") or ""),
                transport=str(call.data.get("transport") or "https"),
            )
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def handle_flash_ble_firmware(call: ServiceCall) -> None:
        hub = _get_hub(hass)
        address = str(call.data["address"]).strip().upper()
        kl = _resolve_kl_secret(hub, address, str(call.data.get("kl_secret") or ""))
        fw_path = str(call.data.get("firmware_path") or "").strip()
        if fw_path:
            roots = [
                Path(hass.config.path(FIRMWARE_DIR_NAME)),
                Path(__file__).resolve().parent / "firmware",
                Path(hass.config.path("openwithings_firmware")),
            ]
            safe_path = await hass.async_add_executor_job(
                lambda: _safe_resolve_allowed_file(hass, fw_path, roots=roots)
            )
            if safe_path is None:
                raise HomeAssistantError(
                    "firmware_path must point to a file inside openthings_firmware/ or component firmware/"
                )
            image = await hass.async_add_executor_job(safe_path.read_bytes)
        else:
            art, image = await async_find_local_firmware(hass, load_bytes=True)
            if art is None or image is None:
                raise HomeAssistantError("No local firmware image found in openthings_firmware/")
        await async_flash_firmware(
            hass,
            address,
            kl,
            image,
            expected_sha256=str(call.data.get("sha256") or ""),
            allow_noauth=bool(call.data.get("allow_noauth", False)),
            preferred_source=str(call.data.get("preferred_source") or ""),
        )

    async def handle_scan_wifi(call: ServiceCall) -> None:
        hub = _get_hub(hass)
        address = str(call.data["address"]).strip().upper()
        kl = _resolve_kl_secret(hub, address, str(call.data.get("kl_secret") or ""))
        await async_scan_wifi(
            hass,
            address,
            kl,
            preferred_source=str(call.data.get("preferred_source") or ""),
        )

    async def handle_configure_wifi(call: ServiceCall) -> None:
        hub = _get_hub(hass)
        address = str(call.data["address"]).strip().upper()
        kl = _resolve_kl_secret(hub, address, str(call.data.get("kl_secret") or ""))
        await async_configure_wifi(
            hass,
            address,
            kl,
            str(call.data["ssid"]).strip(),
            str(call.data.get("password") or ""),
            owner_host=str(call.data.get("owner_host") or ""),
            owner_transport=str(call.data.get("owner_transport") or "https"),
            reboot_after=bool(call.data.get("reboot", True)),
            preferred_source=str(call.data.get("preferred_source") or ""),
        )

    async def handle_configure_owner_target(call: ServiceCall) -> None:
        hub = _get_hub(hass)
        address = str(call.data["address"]).strip().upper()
        kl = _resolve_kl_secret(hub, address, str(call.data.get("kl_secret") or ""))
        await async_configure_target(
            hass,
            address,
            kl,
            action=str(call.data.get("action") or "set_and_reboot"),
            host=str(call.data.get("host") or ""),
            transport=str(call.data.get("transport") or "https"),
            reboot_delay=int(call.data.get("reboot_delay", 0)),
            preferred_source=str(call.data.get("preferred_source") or ""),
        )

    async def handle_import_withings_sleep(call: ServiceCall) -> None:
        mac = normalize_mac(call.data["mac"])
        file_path = str(call.data.get("file_path") or "").strip()
        lookback_days = int(call.data.get("lookback_days", 365))
        dry_run = bool(call.data.get("dry_run", False))
        overwrite = bool(call.data.get("overwrite_existing", False))
        if file_path:
            roots = [
                Path(hass.config.path("openthings_imports")),
                Path(hass.config.path("www")),
                Path(hass.config.path()),
            ]
            safe_path = await hass.async_add_executor_job(
                lambda: _safe_resolve_allowed_file(hass, file_path, roots=roots)
            )
            if safe_path is None:
                raise HomeAssistantError("file_path must reside inside Home Assistant config directory")
            raw = await hass.async_add_executor_job(safe_path.read_bytes)
            await async_import_from_export_bytes(
                hass,
                mac=mac,
                data=raw,
                filename=safe_path.name,
                lookback_days=lookback_days if call.data.get("lookback_days") else 0,
                dry_run=dry_run,
                overwrite_existing=overwrite,
            )
            return

        await async_import_from_ha_withings(
            hass,
            mac=mac,
            withings_entry_id=call.data.get("withings_entry_id"),
            mode=str(call.data.get("mode") or "cloud_and_recorder"),
            lookback_days=lookback_days,
            dry_run=dry_run,
            overwrite_existing=overwrite,
        )

    async_register_admin_service(
        hass,
        DOMAIN,
        "send_command",
        handle_send_command,
        schema=vol.Schema(
            {
                vol.Required("mac"): str,
                vol.Required("command"): vol.In(["reboot", "ble", "live", "detail"]),
            }
        ),
    )

    async def handle_get_nights(call: ServiceCall) -> ServiceResponse:
        return await async_get_nights(hass, _get_hub(hass), call.data)

    # Read only, and open to every user like the card's own night commands.
    hass.services.async_register(
        DOMAIN,
        "get_nights",
        handle_get_nights,
        schema=GET_NIGHTS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    async def handle_rekey_bluetooth(call: ServiceCall) -> None:
        hub = _get_hub(hass)
        try:
            hub.rekey.request(call.data["mac"], "admin_request")
        except RekeyError as err:
            raise HomeAssistantError(err.message) from err

    async_register_admin_service(
        hass,
        DOMAIN,
        "rekey_bluetooth",
        handle_rekey_bluetooth,
        schema=vol.Schema({vol.Required("mac"): str}),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "stage_wifi_ota",
        handle_stage_wifi_ota,
        schema=vol.Schema(
            {
                vol.Required("mac"): str,
                vol.Optional("firmware_path", default=""): str,
                vol.Optional("sha256", default=""): str,
                vol.Optional("transport", default="https"): vol.In(["https", "http"]),
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "flash_ble_firmware",
        handle_flash_ble_firmware,
        schema=vol.Schema(
            {
                vol.Required("address"): str,
                vol.Optional("kl_secret", default=""): str,
                vol.Optional("firmware_path", default=""): str,
                vol.Optional("sha256", default=""): str,
                vol.Optional("allow_noauth", default=False): bool,
                vol.Optional("preferred_source", default=""): str,
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "scan_wifi",
        handle_scan_wifi,
        schema=vol.Schema(
            {
                vol.Required("address"): str,
                vol.Optional("kl_secret", default=""): str,
                vol.Optional("preferred_source", default=""): str,
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "configure_wifi",
        handle_configure_wifi,
        schema=vol.Schema(
            {
                vol.Required("address"): str,
                vol.Optional("kl_secret", default=""): str,
                vol.Required("ssid"): str,
                vol.Optional("password", default=""): str,
                vol.Optional("owner_host", default=""): str,
                vol.Optional("owner_transport", default="https"): vol.In(["https", "http"]),
                vol.Optional("reboot", default=True): bool,
                vol.Optional("preferred_source", default=""): str,
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "configure_owner_target",
        handle_configure_owner_target,
        schema=vol.Schema(
            {
                vol.Required("address"): str,
                vol.Optional("kl_secret", default=""): str,
                vol.Optional("action", default="set_and_reboot"): vol.In(
                    ["read", "set", "reboot", "set_and_reboot"]
                ),
                vol.Optional("host", default=""): str,
                vol.Optional("transport", default="https"): vol.In(["http", "https"]),
                vol.Optional("reboot_delay", default=0): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=60000)
                ),
                vol.Optional("preferred_source", default=""): str,
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "import_withings_sleep",
        handle_import_withings_sleep,
        schema=vol.Schema(
            {
                vol.Required("mac"): str,
                vol.Optional("withings_entry_id"): str,
                vol.Optional("mode", default="cloud_and_recorder"): vol.In(
                    ["cloud_and_recorder", "cloud", "recorder"]
                ),
                vol.Optional("lookback_days", default=365): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=3650)
                ),
                vol.Optional("file_path", default=""): str,
                vol.Optional("dry_run", default=False): bool,
                vol.Optional("overwrite_existing", default=False): bool,
            }
        ),
    )


async def _async_release_bluetooth(hass: HomeAssistant, _event: Event) -> None:
    """Home Assistant is stopping: stop every running first check and setup, so no mat is left on a Bluetooth link."""
    mgr = hass.data.get(ONBOARDING_MANAGER_KEY)
    if mgr is not None:
        await mgr.async_shutdown()


async def _async_register_domain_components(hass: HomeAssistant) -> None:
    if not hass.data.get(STOP_HOOK_KEY):
        hass.data[STOP_HOOK_KEY] = True
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, partial(_async_release_bluetooth, hass))
    _async_register_services(hass)
    async_register_websocket_api(hass)
    await _async_register_frontend_assets(hass)


def reload_fingerprint(cfg: Mapping[str, Any]) -> str:
    """The settings that need a reload when they change: everything but each device's Bluetooth key.

    A confirmed key change is written to the entry while the hub is running and already
    holds the key, so it must not tear down every OpenThings entity for half a minute.
    """
    devices = [
        {k: v for k, v in dict(dev).items() if k != CONF_KL_SECRET}
        for dev in cfg.get(CONF_DEVICES) or []
    ]
    return json.dumps(
        {**{k: v for k, v in cfg.items() if k != CONF_DEVICES}, CONF_DEVICES: devices},
        sort_keys=True,
        default=str,
    )


async def _async_update_listener(hass: HomeAssistant, entry: OpenThingsConfigEntry) -> None:
    hub = getattr(entry, "runtime_data", None)
    cfg = {**entry.data, **entry.options}
    if hub is not None and hub.config_fingerprint == reload_fingerprint(cfg):
        # Only stored Bluetooth keys differ: hand them to the running hub instead of reloading.
        for dev_cfg in cfg.get(CONF_DEVICES) or []:
            dev = hub.devices.get(normalize_mac(dev_cfg.get(CONF_MAC, "")))
            key = str(dev_cfg.get(CONF_KL_SECRET) or "").strip()
            if dev is not None and key:
                dev.kl_secret = key
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup(hass: HomeAssistant, _config: ConfigType) -> bool:
    """Set up domain-wide services, WebSocket API, HTTP upload endpoint, and card assets."""
    await _async_register_domain_components(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: OpenThingsConfigEntry) -> bool:
    """Set up OpenThings hub and entities from a config entry."""
    await _async_register_domain_components(hass)

    cfg = {**entry.data, **entry.options}
    hub = OpenThingsHub(
        hass,
        lan_host=str(cfg.get(CONF_LAN_HOST) or "homeassistant.local"),
        tls_port=int(cfg.get(CONF_TLS_PORT, DEFAULT_TLS_PORT)),
        http_port=int(cfg.get(CONF_HTTP_PORT, DEFAULT_HTTP_PORT)),
        udp_port=int(cfg.get(CONF_UDP_PORT, DEFAULT_UDP_PORT)),
        enable_http=bool(cfg.get(CONF_ENABLE_HTTP, DEFAULT_ENABLE_HTTP)),
        device_configs=list(cfg.get(CONF_DEVICES) or []),
    )
    hub.config_fingerprint = reload_fingerprint(cfg)

    await hub.async_load_storage()
    try:
        await hub.async_start()
    except OSError as err:
        raise ConfigEntryNotReady(
            f"OpenThings could not bind local listener ports ({err})"
        ) from err
    # Only a hub that started is published to the rest of the integration (services, wizard, cards).
    entry.runtime_data = hub
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = hub

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OpenThingsConfigEntry) -> bool:
    """Unload OpenThings platforms and shut down local servers."""
    async_end_live_subscriptions(hass)
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    hub = getattr(entry, "runtime_data", None)
    if hub is not None:
        await hub.async_stop()
    domain_data = hass.data.get(DOMAIN)
    if isinstance(domain_data, dict):
        domain_data.pop(entry.entry_id, None)
        if not domain_data:
            hass.data.pop(DOMAIN, None)
            mgr = hass.data.get(ONBOARDING_MANAGER_KEY)
            if not (mgr and any(s.running for s in mgr.sessions.values())):
                hass.data.pop(ONBOARDING_MANAGER_KEY, None)
    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: OpenThingsConfigEntry,
    device_entry: dr.DeviceEntry,
) -> bool:
    """Allow deleting individual hardware devices from HA Device UI cleanly."""
    hub = getattr(config_entry, "runtime_data", None)
    for ident_domain, ident_val in device_entry.identifiers:
        if ident_domain != DOMAIN:
            continue
        if ident_val.startswith("bed_"):
            bed_id = ident_val[len("bed_") :]
            if hub is not None:
                for bed in hub.list_beds():
                    if bed["bed_id"] == bed_id and len(bed["device_macs"]) >= 2:
                        return False
            return True

        norm_mac = normalize_mac(ident_val)
        devices = [
            dict(d)
            for d in config_entry.options.get(CONF_DEVICES, [])
            if normalize_mac(d.get(CONF_MAC, "")) != norm_mac
        ]
        if hub is not None:
            hub.devices.pop(norm_mac, None)
            hub._schedule_save()
        hass.config_entries.async_update_entry(
            config_entry,
            options={**config_entry.options, CONF_DEVICES: devices},
        )
        return True
    return False
