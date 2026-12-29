"""Binary sensor entities for OpenThings sleep mats and shared beds."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    BRAND_NAME,
    DOMAIN,
    MODEL_WSM02,
    SIGNAL_DEVICE_NEW,
    SIGNAL_DEVICE_UPDATE,
    SLEEP_PUSH_MIN_FIRMWARE,
    firmware_at_least,
)
from .entity import OpenThingsEntity, register_platform_devices
from .hub import OpenThingsHub
from .presence import shared_bed_available, shared_bed_in_bed

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class OpenThingsBinaryDescription(BinarySensorEntityDescription):
    """Description for one OpenThings mat binary sensor."""

    snapshot_key: str
    requires_sleep_push: bool = False


BINARY_DESCRIPTIONS: tuple[OpenThingsBinaryDescription, ...] = (
    OpenThingsBinaryDescription(
        key="in_bed",
        snapshot_key="in_bed",
        name="In bed",
        device_class=BinarySensorDeviceClass.OCCUPANCY,
        icon="mdi:bed",
    ),
    OpenThingsBinaryDescription(
        key="asleep",
        snapshot_key="asleep",
        name="Asleep",
        device_class=BinarySensorDeviceClass.OCCUPANCY,
        icon="mdi:sleep",
    ),
    OpenThingsBinaryDescription(
        key="likely_asleep",
        snapshot_key="likely_asleep",
        name="Likely asleep",
        icon="mdi:sleep",
        requires_sleep_push=True,
    ),
    OpenThingsBinaryDescription(
        key="snoring_active",
        snapshot_key="snoring_active",
        name="Snoring detected",
        device_class=BinarySensorDeviceClass.SOUND,
        icon="mdi:microphone",
    ),
)


class OpenThingsBinarySensor(OpenThingsEntity, BinarySensorEntity):
    """Live push binary sensor backed by WSM02 sleep engine."""

    entity_description: OpenThingsBinaryDescription
    _expires_when_stale = True

    def __init__(
        self,
        hub: OpenThingsHub,
        mac: str,
        description: OpenThingsBinaryDescription,
    ) -> None:
        super().__init__(hub, mac, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        if self.entity_description.requires_sleep_push:
            dev = self.hub.devices.get(self.mac)
            return bool(dev and firmware_at_least(dev.firmware_version, SLEEP_PUSH_MIN_FIRMWARE))
        return True

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        dev = self.hub.devices.get(self.mac)
        if dev is None:
            return None
        attrs: dict[str, Any] = {}
        if dev.person_entity_id:
            attrs["person_entity_id"] = dev.person_entity_id
        if self.entity_description.snapshot_key == "snoring_active":
            snap = self.hub.get_sleep_snapshot(self.mac)
            ct = snap.get("crosstalk")
            if isinstance(ct, dict):
                attrs["dual_mat_fusion"] = True
                attrs["live_snore_reassigned"] = bool(ct.get("live_snore_reassigned", False))
        elif self.entity_description.snapshot_key in ("asleep", "likely_asleep"):
            if self.hub.get_sleep_snapshot(self.mac).get("sleep_signal") == "partner":
                # Off because the mat is picking up the partner, not because of a reading.
                attrs["reading_partner"] = True
        return attrs or None

    @property
    def is_on(self) -> bool | None:
        dev = self.hub.devices.get(self.mac)
        if dev is None:
            return None
        if dev.last_seen <= 0:
            # Never checked in (imported history does not count): a state restored from before is not a reading.
            return None
        snap = self.hub.get_sleep_snapshot(self.mac)
        return bool(snap.get(self.entity_description.snapshot_key, False))


_SHARED_KINDS = ("in_bed", "asleep")


class OpenThingsSharedBedBinarySensor(BinarySensorEntity):
    """Aggregated occupancy sensor for a shared bed with 2+ mats."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(
        self,
        hub: OpenThingsHub,
        bed_id: str,
        bed_name: str,
        mode: str,
        kind: str = "in_bed",
    ) -> None:
        self.hub = hub
        self.bed_id = bed_id
        self._bed_name = bed_name
        self._mode = mode
        self._kind = kind
        self._attr_unique_id = f"bed_{bed_id}_{mode}_{kind}"
        if kind == "asleep":
            self._attr_name = f"{mode.capitalize()} asleep"  # Anyone, Both, Everyone
            self._attr_icon = "mdi:sleep"
        else:
            self._attr_name = "Anyone in bed" if mode == "anyone" else "Both in bed"
            self._attr_icon = "mdi:bed" if mode == "anyone" else "mdi:bed-king"
        self._subscribed_macs: set[str] = set()

    def _member_macs(self) -> list[str]:
        for bed in self.hub.list_beds():
            if bed["bed_id"] == self.bed_id:
                return list(bed["device_macs"])
        return []

    @property
    def available(self) -> bool:
        macs = self._member_macs()
        devs = [d for d in (self.hub.devices.get(m) for m in macs) if d is not None]
        if len(devs) != len(macs):
            return False
        now = time.time()
        # A mat held for a calibration is never stale.
        return shared_bed_available(
            [(now if self.hub.presence_held(d.mac) else d.last_seen, bool(d.engine.in_bed)) for d in devs],
            len(macs),
            now,
        )

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, f"bed_{self.bed_id}")},
            manufacturer=BRAND_NAME,
            name=self._bed_name,
            model="Shared Sleep Bed",
        )

    @property
    def is_on(self) -> bool | None:
        macs = self._member_macs()
        if len(macs) < 2:
            return None
        if self._mode == "everyone":
            asleep, awake = self._night()
            return bool(asleep) and not awake
        if self._kind == "asleep":
            states = [
                bool(self.hub.get_sleep_snapshot(m).get("asleep", False))
                for m in macs
                if m in self.hub.devices
            ]
        else:
            states = [self.hub.presence_occupied(m) for m in macs if m in self.hub.devices]
        return shared_bed_in_bed(self._mode, states)

    def _night(self) -> tuple[list[str], list[str]]:
        """Who of tonight's sleepers is asleep and who is not; someone up for the moment is awake."""
        asleep: list[str] = []
        awake: list[str] = []
        for mac in self._member_macs():
            dev = self.hub.devices.get(mac)
            if dev is None:
                continue
            if self.hub.get_sleep_snapshot(mac).get("asleep", False):
                asleep.append(dev.name)
            elif self.hub.presence_occupied(mac) or dev.engine.up:
                awake.append(dev.name)
        return asleep, awake

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self._mode != "everyone":
            return None
        return {"awake": self._night()[1]}  # who keeps it off

    @callback
    def _subscribe_members(self) -> None:
        for mac in self._member_macs():
            if mac in self._subscribed_macs:
                continue
            self._subscribed_macs.add(mac)
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    f"{SIGNAL_DEVICE_UPDATE}_{mac}",
                    self._handle_member_update,
                )
            )

    @callback
    def _handle_member_update(self) -> None:
        self.async_write_ha_state()

    @callback
    def _handle_device_added(self, _mac: str) -> None:
        self._subscribe_members()
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._subscribe_members()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_DEVICE_NEW, self._handle_device_added)
        )


def build_shared_bed_entities(
    hub: OpenThingsHub, added_beds: set[str] | None = None
) -> list[OpenThingsSharedBedBinarySensor]:
    """Create shared-bed sensors strictly for beds with two or more mats.

    Beds already in ``added_beds`` are skipped, and the beds returned are recorded in it.
    """
    seen = added_beds if added_beds is not None else set()
    entities: list[OpenThingsSharedBedBinarySensor] = []
    for bed in hub.list_beds():
        bed_id = bed["bed_id"]
        if len(bed["device_macs"]) < 2 or bed_id in seen:
            continue
        seen.add(bed_id)
        for kind in _SHARED_KINDS:
            for mode in ("anyone", "both"):
                entities.append(
                    OpenThingsSharedBedBinarySensor(hub, bed_id, bed["bed_name"], mode, kind)
                )
        entities.append(OpenThingsSharedBedBinarySensor(hub, bed_id, bed["bed_name"], "everyone", "asleep"))
    return entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up OpenThings binary sensors."""
    hub: OpenThingsHub = entry.runtime_data

    def _build(cur_hub: OpenThingsHub, mac: str) -> list[BinarySensorEntity]:
        dev = cur_hub.devices.get(mac)
        if dev is None or dev.model != MODEL_WSM02:
            return []
        return [OpenThingsBinarySensor(cur_hub, mac, desc) for desc in BINARY_DESCRIPTIONS]

    register_platform_devices(hass, entry, async_add_entities, _build)

    added_beds: set[str] = set()

    @callback
    def _sync_shared_beds(_mac: str = "") -> None:
        new_entities: list[BinarySensorEntity] = list(build_shared_bed_entities(hub, added_beds))
        if new_entities:
            async_add_entities(new_entities)

    _sync_shared_beds()
    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_NEW, _sync_shared_beds)
    )
