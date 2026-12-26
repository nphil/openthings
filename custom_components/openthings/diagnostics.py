"""Redacted diagnostics support for OpenThings."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import BRAND_NAME, DOMAIN, MODEL_WSM02, VERSION
from .hub import OpenThingsHub

TO_REDACT = {
    "secret",
    "kl_secret",
    "live_key",
    "password",
    "sessionid",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for an OpenThings config entry without raw secrets."""
    hub: OpenThingsHub | None = getattr(entry, "runtime_data", None)
    onboarding_mgr = hass.data.get(f"{DOMAIN}_onboarding_manager")

    devices_info: list[dict[str, Any]] = []
    beds_info: list[dict[str, Any]] = []
    hub_info: dict[str, Any] = {}
    if isinstance(hub, OpenThingsHub):
        hub_info = {
            "lan_host": hub.lan_host,
            "tls_port": hub.bound_tls_port,
            "http_port": hub.bound_http_port,
            "enable_http": hub.enable_http,
            "active_sessions": len(hub._sessions),
            "pending_commands": dict(hub._pending_cmds),
        }
        beds_info = hub.list_beds()
        for mac, dev in hub.devices.items():
            ota = hub.get_wifi_ota_status(mac)
            snap = hub.get_sleep_snapshot(mac) if dev.model == MODEL_WSM02 else {}
            devices_info.append(
                {
                    "mac": mac,
                    "ble_mac": dev.ble_mac,
                    "name": dev.name,
                    "model": dev.model,
                    "user_id": dev.user_id,
                    "user_name": dev.user_name,
                    "bed_id": dev.bed_id,
                    "bed_name": dev.bed_name,
                    "bed_side": dev.bed_side,
                    "has_secret": bool(dev.secret),
                    "has_kl_secret": bool(dev.kl_secret),
                    "bluetooth_key_change": hub.rekey.status(dev.mac),
                    "firmware_version": dev.firmware_version,
                    "last_seen": dev.last_seen,
                    "last_ip": dev.last_ip,
                    "last_secure": dev.last_secure,
                    "last_sync_latency_ms": dev.last_sync_latency_ms,
                    "session_count": dev.session_count,
                    "night_count": len(dev.engine.nights),
                    "in_bed": dev.engine.occupied,
                    "mat_reports_in_bed": dev.engine.in_bed,
                    "hardware_settings": dict(dev.hardware_settings),
                    "dual_mat_fusion": snap.get("crosstalk") if dev.model == MODEL_WSM02 else None,
                    "wifi_ota": {k: v for k, v in ota.items() if k not in ("token", "url")}
                    if ota
                    else None,
                }
            )

    onboarding_jobs = (
        onboarding_mgr.list_sessions()
        if onboarding_mgr is not None and hasattr(onboarding_mgr, "list_sessions")
        else []
    )

    payload = {
        "integration": {
            "brand": BRAND_NAME,
            "domain": DOMAIN,
            "version": VERSION,
        },
        "entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
        "hub": hub_info,
        "beds": beds_info,
        "devices": devices_info,
        "onboarding_jobs": onboarding_jobs,
    }
    return async_redact_data(payload, TO_REDACT)
