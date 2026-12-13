"""Base RestoreEntity and platform registration helper for OpenThings."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN, MODEL_CODES, MODEL_LABELS, SIGNAL_DEVICE_NEW, SIGNAL_DEVICE_UPDATE
from .hub import OpenThingsDevice, OpenThingsHub


class OpenThingsEntity(RestoreEntity):
    """Shared base entity with state restoration and push subscription."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    # True for live presence entities that must read unavailable (never off)
    # once the mat stops reporting; see presence.mat_is_stale.
    _expires_when_stale = False

    def __init__(self, hub: OpenThingsHub, mac: str, key: str) -> None:
        self.hub = hub
        self.mac = mac
        self._key = key
        self._attr_unique_id = f"{mac}_{key}"
        self._restored_state: str | None = None

    @property
    def device(self) -> OpenThingsDevice:
        return self.hub.devices[self.mac]

    @property
    def available(self) -> bool:
        if self.mac not in self.hub.devices:
            return False
        return not (self._expires_when_stale and self.hub.is_mat_stale(self.mac))

    @property
    def device_info(self) -> DeviceInfo:
        dev = self.hub.devices.get(self.mac)
        model_id = dev.model if dev else 0
        fw = f"v{dev.firmware_version}" if (dev and dev.firmware_version) else None
        hw_ver = (
            f"BL{dev.bootloader_version}"
            if (dev and dev.bootloader_version is not None)
            else None
        )
        return DeviceInfo(
            identifiers={(DOMAIN, self.mac)},
            connections={(CONNECTION_NETWORK_MAC, self.mac)},
            manufacturer="Withings",
            name=dev.name if dev else f"Withings {self.mac[-5:]}",
            model=MODEL_LABELS.get(model_id, f"Withings ({model_id})"),
            model_id=MODEL_CODES.get(model_id),
            sw_version=fw,
            hw_version=hw_ver,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in ("unknown", "unavailable", ""):
            self._restored_state = last.state
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_DEVICE_UPDATE}_{self.mac}",
                self._handle_update,
            )
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()


def register_platform_devices(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[OpenThingsHub, str], list[Entity]],
) -> None:
    """Register entities for all current and newly added OpenThings devices."""
    hub: OpenThingsHub = entry.runtime_data
    added: set[str] = set()

    @callback
    def _add_for_mac(mac: str) -> None:
        if mac in added:
            return
        added.add(mac)
        entities = factory(hub, mac)
        if entities:
            async_add_entities(entities)

    for mac in list(hub.devices):
        _add_for_mac(mac)

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_NEW, _add_for_mac)
    )
