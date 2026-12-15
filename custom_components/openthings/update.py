"""Firmware update entity: one-click Wi-Fi update of a sleep mat's custom firmware."""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import MODEL_WSM02
from .entity import OpenThingsEntity, register_platform_devices
from .firmware_images import (
    RECOMMENDED_FIRMWARE,
    FirmwareBuildError,
    async_ensure_firmware,
    load_recipe,
    recipe_versions,
)
from .hub import OpenThingsHub

PARALLEL_UPDATES = 1

RELEASE_URL = "https://github.com/nphil/openthings/blob/main/docs/ONBOARDING.md#firmware-status"


def occupied_bed_blocker(hub: OpenThingsHub, mac: str) -> str | None:
    """Name of a mat on the same bed that has someone on it, else None.

    The mat reboots at the end of an update, so nobody may be in that bed.
    """
    dev = hub.devices[mac]
    for other in hub.devices.values():
        same_bed = other.mac == mac or (dev.bed_id and other.bed_id == dev.bed_id)
        if same_bed and other.model == MODEL_WSM02 and other.engine.in_bed:
            return other.name
    return None


class OpenThingsFirmwareUpdate(OpenThingsEntity, UpdateEntity):
    """Offers the recommended custom firmware to a mat that runs an older one.

    Every firmware change goes through this entity. A build that ships a recipe but
    is not the recommended one (an experiment, or a rollback) is never offered; it
    is installed by naming it: `update.install` with `version`.
    """

    _attr_name = "Firmware"
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    # PROGRESS makes Home Assistant read in_progress below, so the entity shows
    # "installing" until the mat has fetched the image and reports the new version.
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.SPECIFIC_VERSION
        | UpdateEntityFeature.PROGRESS
    )
    _attr_title = "OpenThings sleep mat firmware"
    _attr_release_url = RELEASE_URL
    _attr_release_summary = (
        "Installs over Wi-Fi at the mat's next check-in (about 2 minutes on an empty bed), "
        "then the mat reboots. Refused while someone is in the bed."
    )

    def __init__(self, hub: OpenThingsHub, mac: str, installable: list[int]) -> None:
        super().__init__(hub, mac, "firmware_update")
        self._installable = installable

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "recommended_version": str(RECOMMENDED_FIRMWARE),
            "installable_versions": [str(v) for v in self._installable],
        }

    @property
    def installed_version(self) -> str | None:
        fw = self.device.firmware_version
        return str(fw) if fw else None

    @property
    def latest_version(self) -> str | None:
        fw = self.device.firmware_version
        if not fw:
            return None
        # A mat on a newer (experimental) build is never offered a downgrade.
        return str(max(int(fw), RECOMMENDED_FIRMWARE))

    @property
    def in_progress(self) -> bool:
        return self.hub.get_wifi_ota_status(self.mac) is not None

    @property
    def update_percentage(self) -> int | None:
        staged = self.hub.get_wifi_ota_status(self.mac)
        if staged is None or not staged.get("size"):
            return None
        return min(100, int(staged.get("bytes_served") or 0) * 100 // int(staged["size"]))

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        target = RECOMMENDED_FIRMWARE
        if version is not None:
            if not str(version).isdigit() or int(version) not in self._installable:
                raise HomeAssistantError(
                    f"Firmware version {version} is not available. Installable: "
                    + ", ".join(str(v) for v in self._installable)
                )
            target = int(version)
        blocker = occupied_bed_blocker(self.hub, self.mac)
        if blocker is not None:
            raise HomeAssistantError(
                f"Someone is in the bed ({blocker}). The mat reboots during a firmware "
                "update, so try again when the bed is empty."
            )
        try:
            _path, image = await async_ensure_firmware(self.hass, target)
            recipe = await self.hass.async_add_executor_job(load_recipe, target)
            self.hub.stage_wifi_ota(self.mac, image, expected_sha256=recipe["outputSha256"])
        except (FirmwareBuildError, ValueError) as exc:
            raise HomeAssistantError(str(exc)) from exc
        self.async_write_ha_state()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up one firmware update entity per sleep mat."""
    installable = await hass.async_add_executor_job(recipe_versions)

    def _build(hub: OpenThingsHub, mac: str) -> list[UpdateEntity]:
        dev = hub.devices.get(mac)
        if dev is None or dev.model != MODEL_WSM02:
            return []
        return [OpenThingsFirmwareUpdate(hub, mac, installable)]

    register_platform_devices(hass, entry, async_add_entities, _build)
