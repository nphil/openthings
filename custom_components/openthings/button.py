"""Remote control buttons delivered cleanly on WSM02's next TLS sync."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import MODEL_WSM02
from .entity import OpenThingsEntity, register_platform_devices
from .hub import OpenThingsHub

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class OpenThingsButtonDescription(ButtonEntityDescription):
    """Description for one WSM02 one-shot remote command button."""

    command: str


BUTTON_DESCRIPTIONS: tuple[OpenThingsButtonDescription, ...] = (
    OpenThingsButtonDescription(
        key="reboot",
        name="Reboot",
        device_class=ButtonDeviceClass.RESTART,
        command="reboot",
    ),
    OpenThingsButtonDescription(
        key="ble_mode",
        name="BLE OTA mode",
        icon="mdi:bluetooth-connect",
        command="ble",
    ),
)


class OpenThingsButton(OpenThingsEntity, ButtonEntity):
    """Button queuing a one-shot X-Yow-Cmd directive on the mat's next sync."""

    entity_description: OpenThingsButtonDescription

    def __init__(
        self,
        hub: OpenThingsHub,
        mac: str,
        description: OpenThingsButtonDescription,
    ) -> None:
        super().__init__(hub, mac, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        self.hub.queue_device_command(self.mac, self.entity_description.command)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up OpenThings buttons."""

    def _build(hub: OpenThingsHub, mac: str) -> list[ButtonEntity]:
        dev = hub.devices.get(mac)
        if dev is None or dev.model != MODEL_WSM02:
            return []
        return [OpenThingsButton(hub, mac, desc) for desc in BUTTON_DESCRIPTIONS]

    register_platform_devices(hass, entry, async_add_entities, _build)
