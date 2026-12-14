"""Hardware control switches pushed natively in WSM02 session responses."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import MODEL_WSM02
from .entity import OpenThingsEntity, register_platform_devices
from .hub import OpenThingsHub

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class OpenThingsSwitchDescription(SwitchEntityDescription):
    """Description for one WSM02 hardware session switch."""

    setting_key: str


SWITCH_DESCRIPTIONS: tuple[OpenThingsSwitchDescription, ...] = (
    OpenThingsSwitchDescription(
        key="microphone_snoring",
        setting_key="microphone_snoring",
        name="Snoring microphone",
        icon="mdi:microphone",
    ),
    OpenThingsSwitchDescription(
        key="sensitive_presence",
        setting_key="sensitive_presence",
        name="Sensitive bed presence",
        icon="mdi:bed-clock",
    ),
    OpenThingsSwitchDescription(
        key="apnea_detection",
        setting_key="apnea_detection",
        name="Sleep apnea detection",
        icon="mdi:lungs",
    ),
    OpenThingsSwitchDescription(
        key="high_frequency_sync",
        setting_key="high_frequency_sync",
        name="High-frequency vasistas sync",
        icon="mdi:waveform",
    ),
    OpenThingsSwitchDescription(
        key="debug_streams",
        setting_key="debug_streams",
        name="Detailed night data",
        icon="mdi:chart-timeline-variant",
    ),
)


class OpenThingsSwitch(OpenThingsEntity, SwitchEntity):
    """Switch synced directly into WSM02's /session body.ind payload."""

    entity_description: OpenThingsSwitchDescription

    def __init__(
        self,
        hub: OpenThingsHub,
        mac: str,
        description: OpenThingsSwitchDescription,
    ) -> None:
        super().__init__(hub, mac, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        dev = self.hub.devices.get(self.mac)
        if dev is None:
            return None
        return bool(dev.hardware_settings.get(self.entity_description.setting_key))

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.hub.set_hardware_setting(self.mac, self.entity_description.setting_key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.hub.set_hardware_setting(self.mac, self.entity_description.setting_key, False)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up OpenThings switches."""

    def _build(hub: OpenThingsHub, mac: str) -> list[SwitchEntity]:
        dev = hub.devices.get(mac)
        if dev is None or dev.model != MODEL_WSM02:
            return []
        return [OpenThingsSwitch(hub, mac, desc) for desc in SWITCH_DESCRIPTIONS]

    register_platform_devices(hass, entry, async_add_entities, _build)
