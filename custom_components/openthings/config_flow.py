"""Config and Options flows for OpenThings."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.network import async_get_source_ip
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .ble_ota import (
    async_configure_wifi,
    async_probe_device,
    async_scan_wifi,
    derive_wifi_mac_from_ble,
    discover_ble_mats,
)
from .const import (
    BED_SIDE_LEFT,
    BED_SIDE_RIGHT,
    BED_SIDE_SINGLE,
    BRAND_NAME,
    CONF_BED_ID,
    CONF_BED_NAME,
    CONF_BED_SIDE,
    CONF_BLE_MAC,
    CONF_DEVICES,
    CONF_ENABLE_HTTP,
    CONF_HTTP_PORT,
    CONF_KL_SECRET,
    CONF_LAN_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_AWAKE_ENTITY_ID,
    CONF_HEART_ENTITY_ID,
    CONF_PERSON_ENTITY_ID,
    CONF_SECRET,
    CONF_TLS_PORT,
    CONF_USER_ID,
    CONF_USER_NAME,
    DEFAULT_ENABLE_HTTP,
    DEFAULT_HTTP_PORT,
    DEFAULT_TLS_PORT,
    DEFAULT_UDP_PORT,
    CONF_UDP_PORT,
    DOMAIN,
    MODEL_LABELS,
    MODEL_WSM02,
    normalize_mac,
    normalize_person_entity_id,
    slugify_bed_id,
)

_LOGGER = logging.getLogger(__name__)


async def _detect_lan_host(hass: Any) -> str:
    try:
        ip = await async_get_source_ip(hass)
        if ip and ip != "127.0.0.1":
            return ip
    except Exception:  # noqa: BLE001
        pass
    return "homeassistant.local"


def _person_friendly_name(hass: Any, person_eid: str) -> str:
    """Resolve friendly_name for a linked person.* entity when present."""
    if not person_eid:
        return ""
    states = getattr(hass, "states", None)
    st = states.get(person_eid) if (states is not None and hasattr(states, "get")) else None
    if st is None:
        return ""
    attrs = getattr(st, "attributes", None) or {}
    return str(attrs.get("friendly_name") or "").strip()


def _clean_devices_list(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in devices:
        mac = normalize_mac(item.get(CONF_MAC, ""))
        if not mac or mac in seen:
            continue
        seen.add(mac)
        row = dict(item)
        row[CONF_MAC] = mac
        if row.get(CONF_BLE_MAC):
            row[CONF_BLE_MAC] = normalize_mac(row[CONF_BLE_MAC])
        row[CONF_PERSON_ENTITY_ID] = normalize_person_entity_id(
            row.get(CONF_PERSON_ENTITY_ID)
        )
        bed_name = str(row.get(CONF_BED_NAME) or row.get(CONF_NAME) or f"Bed {mac[-5:]}").strip()
        row[CONF_BED_NAME] = bed_name
        row[CONF_BED_ID] = slugify_bed_id(row.get(CONF_BED_ID) or bed_name)
        side = str(row.get(CONF_BED_SIDE) or BED_SIDE_SINGLE).strip().lower()
        row[CONF_BED_SIDE] = side if side in {BED_SIDE_SINGLE, BED_SIDE_LEFT, BED_SIDE_RIGHT} else BED_SIDE_SINGLE
        cleaned.append(row)
    return cleaned


class OpenThingsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle initial setup of the OpenThings local hub."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        errors: dict[str, str] = {}
        default_host = await _detect_lan_host(self.hass)

        if user_input is not None:
            lan_host = str(user_input[CONF_LAN_HOST]).strip().lower()
            tls_port = int(user_input[CONF_TLS_PORT])
            http_port = int(user_input[CONF_HTTP_PORT])
            udp_port = int(user_input.get(CONF_UDP_PORT, DEFAULT_UDP_PORT))
            enable_http = bool(user_input[CONF_ENABLE_HTTP])

            if not lan_host:
                errors[CONF_LAN_HOST] = "invalid_host"
            elif tls_port == http_port and enable_http:
                errors["base"] = "port_conflict"
            else:
                return self.async_create_entry(
                    title=BRAND_NAME,
                    data={
                        CONF_LAN_HOST: lan_host,
                        CONF_TLS_PORT: tls_port,
                        CONF_HTTP_PORT: http_port,
                        CONF_UDP_PORT: udp_port,
                        CONF_ENABLE_HTTP: enable_http,
                    },
                    options={CONF_DEVICES: []},
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_LAN_HOST, default=default_host): str,
                vol.Required(CONF_TLS_PORT, default=DEFAULT_TLS_PORT): vol.All(
                    vol.Coerce(int), vol.Range(min=1024, max=65535)
                ),
                vol.Required(CONF_HTTP_PORT, default=DEFAULT_HTTP_PORT): vol.All(
                    vol.Coerce(int), vol.Range(min=1024, max=65535)
                ),
                vol.Optional(CONF_UDP_PORT, default=DEFAULT_UDP_PORT): vol.All(
                    vol.Coerce(int), vol.Range(min=1024, max=65535)
                ),
                vol.Required(CONF_ENABLE_HTTP, default=DEFAULT_ENABLE_HTTP): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow reconfiguring hub host and listener ports cleanly."""
        reconf_entry = self._get_reconfigure_entry()
        cur = {**reconf_entry.data}
        errors: dict[str, str] = {}

        if user_input is not None:
            lan_host = str(user_input[CONF_LAN_HOST]).strip().lower()
            tls_port = int(user_input[CONF_TLS_PORT])
            http_port = int(user_input[CONF_HTTP_PORT])
            udp_port = int(user_input.get(CONF_UDP_PORT, cur.get(CONF_UDP_PORT, DEFAULT_UDP_PORT)))
            enable_http = bool(user_input[CONF_ENABLE_HTTP])

            if not lan_host:
                errors[CONF_LAN_HOST] = "invalid_host"
            elif enable_http and tls_port == http_port:
                errors["base"] = "port_conflict"
            else:
                return self.async_update_reload_and_abort(
                    reconf_entry,
                    data_updates={
                        CONF_LAN_HOST: lan_host,
                        CONF_TLS_PORT: tls_port,
                        CONF_HTTP_PORT: http_port,
                        CONF_UDP_PORT: udp_port,
                        CONF_ENABLE_HTTP: enable_http,
                    },
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_LAN_HOST, default=cur.get(CONF_LAN_HOST, "")): str,
                vol.Required(
                    CONF_TLS_PORT, default=int(cur.get(CONF_TLS_PORT, DEFAULT_TLS_PORT))
                ): vol.All(vol.Coerce(int), vol.Range(min=1024, max=65535)),
                vol.Required(
                    CONF_HTTP_PORT, default=int(cur.get(CONF_HTTP_PORT, DEFAULT_HTTP_PORT))
                ): vol.All(vol.Coerce(int), vol.Range(min=1024, max=65535)),
                vol.Optional(
                    CONF_UDP_PORT, default=int(cur.get(CONF_UDP_PORT, DEFAULT_UDP_PORT))
                ): vol.All(vol.Coerce(int), vol.Range(min=1024, max=65535)),
                vol.Required(
                    CONF_ENABLE_HTTP, default=bool(cur.get(CONF_ENABLE_HTTP, DEFAULT_ENABLE_HTTP))
                ): bool,
            }
        )
        return self.async_show_form(step_id="reconfigure", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OpenThingsOptionsFlow:
        return OpenThingsOptionsFlow()


class OpenThingsOptionsFlow(OptionsFlow):
    """Manage OpenThings devices, beds, BLE setup, and network settings."""

    def __init__(self) -> None:
        self._selected_mac: str = ""
        self._ble_candidates: list[dict[str, Any]] = []
        self._ble_address: str = ""
        self._ble_kl_secret: str = ""
        self._ble_aps: list[dict[str, Any]] = []
        self._ble_probe: dict[str, Any] = {}

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="init",
            menu_options=["discover_ble", "add_device", "manage_devices", "watch", "network_settings"],
        )

    async def async_step_network_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        cur_data = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            lan_host = str(user_input[CONF_LAN_HOST]).strip().lower()
            tls_port = int(user_input[CONF_TLS_PORT])
            http_port = int(user_input[CONF_HTTP_PORT])
            udp_port = int(user_input.get(CONF_UDP_PORT, cur_data.get(CONF_UDP_PORT, DEFAULT_UDP_PORT)))
            enable_http = bool(user_input[CONF_ENABLE_HTTP])
            if not lan_host:
                errors[CONF_LAN_HOST] = "invalid_host"
            elif enable_http and tls_port == http_port:
                errors["base"] = "port_conflict"
            else:
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={
                        **self.config_entry.data,
                        CONF_LAN_HOST: lan_host,
                        CONF_TLS_PORT: tls_port,
                        CONF_HTTP_PORT: http_port,
                        CONF_UDP_PORT: udp_port,
                        CONF_ENABLE_HTTP: enable_http,
                    },
                )
                return self.async_create_entry(title="", data=dict(self.config_entry.options))

        schema = vol.Schema(
            {
                vol.Required(CONF_LAN_HOST, default=cur_data.get(CONF_LAN_HOST, "")): str,
                vol.Required(
                    CONF_TLS_PORT, default=int(cur_data.get(CONF_TLS_PORT, DEFAULT_TLS_PORT))
                ): vol.All(vol.Coerce(int), vol.Range(min=1024, max=65535)),
                vol.Required(
                    CONF_HTTP_PORT, default=int(cur_data.get(CONF_HTTP_PORT, DEFAULT_HTTP_PORT))
                ): vol.All(vol.Coerce(int), vol.Range(min=1024, max=65535)),
                vol.Optional(
                    CONF_UDP_PORT, default=int(cur_data.get(CONF_UDP_PORT, DEFAULT_UDP_PORT))
                ): vol.All(vol.Coerce(int), vol.Range(min=1024, max=65535)),
                vol.Required(
                    CONF_ENABLE_HTTP, default=bool(cur_data.get(CONF_ENABLE_HTTP, DEFAULT_ENABLE_HTTP))
                ): bool,
            }
        )
        return self.async_show_form(step_id="network_settings", data_schema=schema, errors=errors)

    async def async_step_add_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            mac = normalize_mac(user_input[CONF_MAC])
            if len(mac.replace(":", "")) != 12:
                errors[CONF_MAC] = "invalid_mac"
            else:
                devices = list(self.config_entry.options.get(CONF_DEVICES, []))
                devices = [d for d in devices if normalize_mac(d.get(CONF_MAC, "")) != mac]
                bed_name = str(user_input.get(CONF_BED_NAME) or user_input[CONF_NAME]).strip()
                person_eid = normalize_person_entity_id(user_input.get(CONF_PERSON_ENTITY_ID))
                raw_user_name = str(user_input.get(CONF_USER_NAME, "")).strip()
                if person_eid and (not raw_user_name or raw_user_name == "User"):
                    raw_user_name = _person_friendly_name(self.hass, person_eid)
                devices.append(
                    {
                        CONF_MAC: mac,
                        CONF_BLE_MAC: normalize_mac(user_input.get(CONF_BLE_MAC, "")),
                        CONF_NAME: str(user_input[CONF_NAME]).strip(),
                        CONF_MODEL: int(user_input[CONF_MODEL]),
                        CONF_SECRET: str(user_input.get(CONF_SECRET, "")).strip(),
                        CONF_KL_SECRET: str(user_input.get(CONF_KL_SECRET, "")).strip(),
                        CONF_USER_ID: int(user_input.get(CONF_USER_ID, 1)),
                        CONF_USER_NAME: raw_user_name or "User",
                        CONF_PERSON_ENTITY_ID: person_eid,
                        CONF_BED_NAME: bed_name,
                        CONF_BED_ID: slugify_bed_id(bed_name),
                        CONF_BED_SIDE: str(user_input.get(CONF_BED_SIDE, BED_SIDE_SINGLE)),
                    }
                )
                return self.async_create_entry(
                    title="",
                    data={**self.config_entry.options, CONF_DEVICES: _clean_devices_list(devices)},
                )

        model_options = {str(k): v for k, v in MODEL_LABELS.items()}
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME): str,
                vol.Required(CONF_MAC): str,
                vol.Optional(CONF_BLE_MAC, default=""): str,
                vol.Required(CONF_MODEL, default=str(MODEL_WSM02)): vol.In(model_options),
                vol.Optional(CONF_SECRET, default=""): str,
                vol.Optional(CONF_KL_SECRET, default=""): str,
                vol.Optional(CONF_USER_ID, default=1): vol.All(vol.Coerce(int), vol.Range(min=1)),
                vol.Optional(CONF_USER_NAME, default="User"): str,
                vol.Optional(CONF_PERSON_ENTITY_ID): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="person")
                ),
                vol.Optional(CONF_BED_NAME, default=""): str,
                vol.Optional(CONF_BED_SIDE, default=BED_SIDE_SINGLE): vol.In(
                    {
                        BED_SIDE_SINGLE: "Single / Separate Bed",
                        BED_SIDE_LEFT: "Left Side (Shared Bed)",
                        BED_SIDE_RIGHT: "Right Side (Shared Bed)",
                    }
                ),
            }
        )
        return self.async_show_form(step_id="add_device", data_schema=schema, errors=errors)

    async def async_step_manage_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        devices = list(self.config_entry.options.get(CONF_DEVICES, []))
        if not devices:
            return self.async_abort(reason="no_devices")

        if user_input is not None:
            self._selected_mac = normalize_mac(user_input[CONF_MAC])
            return await self.async_step_edit_device()

        choices = {
            normalize_mac(d[CONF_MAC]): f"{d.get(CONF_NAME, d[CONF_MAC])} ({normalize_mac(d[CONF_MAC])})"
            for d in devices
        }
        return self.async_show_form(
            step_id="manage_devices",
            data_schema=vol.Schema({vol.Required(CONF_MAC): vol.In(choices)}),
        )

    async def async_step_watch(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Which mat gets its sleeper's watch or other sensors; asked only when there are several."""
        mats = [d for d in self.config_entry.options.get(CONF_DEVICES, []) if int(d.get(CONF_MODEL, 0)) == MODEL_WSM02]
        if not mats:
            return self.async_abort(reason="no_devices")
        if user_input is not None or len(mats) == 1:
            self._selected_mac = normalize_mac((user_input or mats[0])[CONF_MAC])
            return await self.async_step_watch_sensors()
        choices = {normalize_mac(d[CONF_MAC]): d.get(CONF_NAME, d[CONF_MAC]) for d in mats}
        return self.async_show_form(step_id="watch", data_schema=vol.Schema({vol.Required(CONF_MAC): vol.In(choices)}))

    async def async_step_watch_sensors(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        devices = [dict(d) for d in self.config_entry.options.get(CONF_DEVICES, [])]
        current = next(d for d in devices if normalize_mac(d.get(CONF_MAC, "")) == self._selected_mac)
        if user_input is not None:
            for key in (CONF_HEART_ENTITY_ID, CONF_AWAKE_ENTITY_ID):
                current[key] = user_input.get(key, "")
            return self.async_create_entry(
                title="", data={**self.config_entry.options, CONF_DEVICES: _clean_devices_list(devices)}
            )
        schema = vol.Schema(
            {
                vol.Optional(key, description={"suggested_value": current.get(key) or None}): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=domains)
                )
                for key, domains in (
                    (CONF_HEART_ENTITY_ID, ["sensor"]),
                    (CONF_AWAKE_ENTITY_ID, ["binary_sensor", "input_boolean"]),
                )
            }
        )
        return self.async_show_form(
            step_id="watch_sensors",
            data_schema=schema,
            description_placeholders={"mat": str(current.get(CONF_NAME, ""))},
        )

    async def async_step_edit_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        devices = [dict(d) for d in self.config_entry.options.get(CONF_DEVICES, [])]
        current = next((d for d in devices if normalize_mac(d.get(CONF_MAC, "")) == self._selected_mac), None)
        if current is None:
            return self.async_abort(reason="device_not_found")

        if user_input is not None:
            if user_input.get("remove"):
                remaining = [d for d in devices if normalize_mac(d.get(CONF_MAC, "")) != self._selected_mac]
                return self.async_create_entry(
                    title="",
                    data={**self.config_entry.options, CONF_DEVICES: _clean_devices_list(remaining)},
                )
            current[CONF_NAME] = str(user_input[CONF_NAME]).strip()
            current[CONF_BLE_MAC] = normalize_mac(user_input.get(CONF_BLE_MAC, ""))
            if user_input.get(CONF_SECRET):
                current[CONF_SECRET] = str(user_input[CONF_SECRET]).strip()
            if user_input.get(CONF_KL_SECRET):
                current[CONF_KL_SECRET] = str(user_input[CONF_KL_SECRET]).strip()
            current[CONF_USER_ID] = int(user_input.get(CONF_USER_ID, current.get(CONF_USER_ID, 1)))
            person_eid = normalize_person_entity_id(user_input.get(CONF_PERSON_ENTITY_ID))
            current[CONF_PERSON_ENTITY_ID] = person_eid
            raw_user_name = str(user_input.get(CONF_USER_NAME, "")).strip()
            if person_eid and (not raw_user_name or raw_user_name == "User"):
                raw_user_name = _person_friendly_name(self.hass, person_eid)
            current[CONF_USER_NAME] = raw_user_name or "User"
            bed_name = str(user_input.get(CONF_BED_NAME) or current[CONF_NAME]).strip()
            current[CONF_BED_NAME] = bed_name
            current[CONF_BED_ID] = slugify_bed_id(bed_name)
            current[CONF_BED_SIDE] = str(user_input.get(CONF_BED_SIDE, BED_SIDE_SINGLE))
            return self.async_create_entry(
                title="",
                data={**self.config_entry.options, CONF_DEVICES: _clean_devices_list(devices)},
            )

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=current.get(CONF_NAME, "")): str,
                vol.Optional(CONF_BLE_MAC, default=current.get(CONF_BLE_MAC, "")): str,
                vol.Optional(CONF_SECRET, default=""): str,
                vol.Optional(CONF_KL_SECRET, default=""): str,
                vol.Optional(CONF_USER_ID, default=int(current.get(CONF_USER_ID, 1))): vol.All(
                    vol.Coerce(int), vol.Range(min=1)
                ),
                vol.Optional(CONF_USER_NAME, default=current.get(CONF_USER_NAME, "User")): str,
                vol.Optional(
                    CONF_PERSON_ENTITY_ID,
                    description={"suggested_value": current.get(CONF_PERSON_ENTITY_ID) or None},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="person")
                ),
                vol.Optional(
                    CONF_BED_NAME,
                    default=current.get(CONF_BED_NAME, current.get(CONF_NAME, "")),
                ): str,
                vol.Optional(
                    CONF_BED_SIDE, default=current.get(CONF_BED_SIDE, BED_SIDE_SINGLE)
                ): vol.In(
                    {
                        BED_SIDE_SINGLE: "Single / Separate Bed",
                        BED_SIDE_LEFT: "Left Side (Shared Bed)",
                        BED_SIDE_RIGHT: "Right Side (Shared Bed)",
                    }
                ),
                vol.Optional("remove", default=False): bool,
            }
        )
        return self.async_show_form(step_id="edit_device", data_schema=schema)

    async def async_step_discover_ble(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        scan = discover_ble_mats(self.hass, include_all=False)
        self._ble_candidates = scan.get("devices") or []
        if not self._ble_candidates:
            return self.async_abort(reason="no_ble_devices")

        if user_input is not None:
            self._ble_address = str(user_input["address"]).strip().upper()
            self._ble_kl_secret = str(user_input.get(CONF_KL_SECRET, "")).strip()
            try:
                self._ble_probe = await async_probe_device(
                    self.hass,
                    self._ble_address,
                    self._ble_kl_secret,
                    wait_seconds=35,
                )
                wifi_res = await async_scan_wifi(
                    self.hass,
                    self._ble_address,
                    self._ble_kl_secret,
                    wait_seconds=35,
                )
                self._ble_aps = wifi_res.get("networks") or wifi_res.get("aps") or []
                return await self.async_step_ble_wifi()
            except Exception:  # noqa: BLE001
                errors["base"] = "ble_connect_failed"

        choices = {
            c["address"]: f"{c.get('name', 'Sleep Mat')} ({c['address']}, RSSI {c.get('rssi')})"
            for c in self._ble_candidates
        }
        return self.async_show_form(
            step_id="discover_ble",
            data_schema=vol.Schema(
                {
                    vol.Required("address"): vol.In(choices),
                    vol.Optional(CONF_KL_SECRET, default=""): str,
                }
            ),
            errors=errors,
        )

    async def async_step_ble_wifi(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            ssid = str(user_input["ssid"]).strip()
            password = str(user_input.get("password", ""))
            lan_host = str(self.config_entry.data.get(CONF_LAN_HOST, "")).strip().lower()
            try:
                res = await async_configure_wifi(
                    self.hass,
                    self._ble_address,
                    self._ble_kl_secret,
                    ssid,
                    password,
                    owner_host=lan_host,
                    reboot_after=True,
                )
                if not res.get("saved"):
                    errors["base"] = "wifi_save_failed"
                else:
                    wifi_mac = normalize_mac(
                        self._ble_probe.get("mac") or derive_wifi_mac_from_ble(self._ble_address)
                    )
                    devices = list(self.config_entry.options.get(CONF_DEVICES, []))
                    devices = [d for d in devices if normalize_mac(d.get(CONF_MAC, "")) != wifi_mac]
                    name = str(user_input.get(CONF_NAME) or f"Sleep Mat {wifi_mac[-5:]}").strip()
                    person_eid = normalize_person_entity_id(user_input.get(CONF_PERSON_ENTITY_ID))
                    person_uname = _person_friendly_name(self.hass, person_eid)
                    devices.append(
                        {
                            CONF_MAC: wifi_mac,
                            CONF_BLE_MAC: normalize_mac(self._ble_address),
                            CONF_NAME: name,
                            CONF_MODEL: MODEL_WSM02,
                            CONF_SECRET: str(user_input.get(CONF_SECRET, "")).strip(),
                            CONF_KL_SECRET: self._ble_kl_secret,
                            CONF_USER_ID: 1,
                            CONF_USER_NAME: person_uname or name,
                            CONF_PERSON_ENTITY_ID: person_eid,
                            CONF_BED_NAME: name,
                            CONF_BED_ID: slugify_bed_id(name),
                            CONF_BED_SIDE: BED_SIDE_SINGLE,
                        }
                    )
                    return self.async_create_entry(
                        title="",
                        data={**self.config_entry.options, CONF_DEVICES: _clean_devices_list(devices)},
                    )
            except Exception:  # noqa: BLE001
                errors["base"] = "ble_connect_failed"

        ap_ssids = [ap["ssid"] for ap in self._ble_aps if ap.get("ssid")]
        ssid_field: Any = vol.In(ap_ssids) if ap_ssids else str
        return self.async_show_form(
            step_id="ble_wifi",
            data_schema=vol.Schema(
                {
                    vol.Required("ssid"): ssid_field,
                    vol.Optional("password", default=""): str,
                    vol.Optional(CONF_NAME, default=f"Sleep Mat {self._ble_address[-5:]}"): str,
                    vol.Optional(CONF_PERSON_ENTITY_ID): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="person")
                    ),
                    vol.Optional(CONF_SECRET, default=""): str,
                }
            ),
            errors=errors,
        )
