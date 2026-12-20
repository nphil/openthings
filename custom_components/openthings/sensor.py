"""Sensor entities for OpenThings sleep mats, scales, and thermometers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfMass,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, MODEL_SCT01, MODEL_WBS05, MODEL_WSM02
from .entity import OpenThingsEntity, register_platform_devices
from .hub import OpenThingsDevice, OpenThingsHub

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class OpenThingsSensorDescription(SensorEntityDescription):
    """Unified description for WSM02, WBS05, and SCT01 sensors."""

    value_fn: Callable[[OpenThingsDevice, dict[str, Any]], Any]
    attrs_fn: Callable[[OpenThingsDevice, dict[str, Any]], dict[str, Any] | None] | None = None
    numeric: bool = True
    expires_when_stale: bool = False


def _ts_to_dt(ts: float | int | None) -> datetime | None:
    if not ts or ts <= 0:
        return None
    return datetime.fromtimestamp(float(ts), tz=timezone.utc)


def _bed_state(dev: OpenThingsDevice, snap: dict[str, Any]) -> str | None:
    """Bed state, unknown (not away) until the mat has reported once.

    Imported history is not a sighting: only a real check-in sets ``last_seen``.
    """
    if dev.last_seen <= 0:
        return None
    return snap.get("bed_state")


def _sleep_stage(dev: OpenThingsDevice, snap: dict[str, Any]) -> str | None:
    """Sleep stage, unknown (not "not in bed") until the mat has reported once."""
    if dev.last_seen <= 0:
        return None
    return snap.get("sleep_stage")


def _bed_state_attrs(_dev: OpenThingsDevice, snap: dict[str, Any]) -> dict[str, Any]:
    since = _ts_to_dt(snap.get("bed_state_since_ts"))
    return {
        "since": since.isoformat() if since else None,
        "reason": snap.get("bed_state_reason"),
    }


# When the device last contacted the hub (not when it last measured something).
_LAST_SYNC = OpenThingsSensorDescription(
    key="last_sync",
    name="Last local sync",
    device_class=SensorDeviceClass.TIMESTAMP,
    icon="mdi:sync",
    numeric=False,
    value_fn=lambda d, _s: _ts_to_dt(d.last_seen),
)

WSM02_SENSORS: tuple[OpenThingsSensorDescription, ...] = (
    OpenThingsSensorDescription(
        key="sleep_score",
        name="Sleep score",
        native_unit_of_measurement="pts",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:sleep",
        value_fn=lambda _d, s: s.get("sleep_score"),
        attrs_fn=lambda _d, s: {"pillars": s.get("withings_pillars")}
        if s.get("withings_pillars")
        else None,
    ),
    OpenThingsSensorDescription(
        key="recovery_score",
        name="Recovery score",
        native_unit_of_measurement="pts",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:heart-pulse",
        value_fn=lambda _d, s: s.get("recovery_score"),
        attrs_fn=lambda _d, s: {
            "pillars": s.get("recovery_pillars"),
            "insights": s.get("recovery_insights"),
            **({"crosstalk": s["crosstalk"]} if s.get("crosstalk") else {}),
        }
        if s.get("recovery_pillars") or s.get("crosstalk")
        else None,
    ),
    OpenThingsSensorDescription(
        key="sleep_stage",
        name="Sleep stage",
        device_class=SensorDeviceClass.ENUM,
        options=["awake", "light", "deep", "rem", "not_in_bed"],
        icon="mdi:bed",
        numeric=False,
        expires_when_stale=True,
        value_fn=_sleep_stage,
    ),
    OpenThingsSensorDescription(
        key="bed_state",
        name="Bed state",
        device_class=SensorDeviceClass.ENUM,
        options=["away", "awake_in_bed", "asleep"],
        translation_key="bed_state",
        icon="mdi:bed-clock",
        numeric=False,
        expires_when_stale=True,
        value_fn=_bed_state,
        attrs_fn=_bed_state_attrs,
    ),
    OpenThingsSensorDescription(
        key="total_sleep_time",
        name="Total sleep time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:clock-check-outline",
        value_fn=lambda _d, s: s.get("total_sleep_minutes"),
    ),
    OpenThingsSensorDescription(
        key="time_in_bed",
        name="Time in bed",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:bed-outline",
        value_fn=lambda _d, s: s.get("time_in_bed_minutes"),
    ),
    OpenThingsSensorDescription(
        key="sleep_efficiency",
        name="Sleep efficiency",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:percent",
        value_fn=lambda _d, s: s.get("sleep_efficiency"),
    ),
    OpenThingsSensorDescription(
        key="light_sleep",
        name="Light sleep",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-night",
        value_fn=lambda _d, s: s.get("light_sleep_minutes"),
    ),
    OpenThingsSensorDescription(
        key="deep_sleep",
        name="Deep sleep",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:power-sleep",
        value_fn=lambda _d, s: s.get("deep_sleep_minutes"),
    ),
    OpenThingsSensorDescription(
        key="rem_sleep",
        name="REM sleep",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:eye-outline",
        value_fn=lambda _d, s: s.get("rem_sleep_minutes"),
    ),
    OpenThingsSensorDescription(
        key="awake_duration",
        name="Awake duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:eye",
        value_fn=lambda _d, s: s.get("awake_minutes"),
    ),
    OpenThingsSensorDescription(
        key="wakeup_count",
        name="Wakeup count",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:bell-sleep",
        value_fn=lambda _d, s: s.get("wakeup_count"),
    ),
    OpenThingsSensorDescription(
        key="time_to_sleep",
        name="Time to sleep",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:timer-sand",
        value_fn=lambda _d, s: s.get("time_to_sleep_minutes"),
    ),
    OpenThingsSensorDescription(
        key="time_to_wakeup",
        name="Time to wakeup",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-sunset-up",
        value_fn=lambda _d, s: s.get("time_to_wakeup_minutes"),
    ),
    OpenThingsSensorDescription(
        key="heart_rate",
        name="Heart rate",
        native_unit_of_measurement="bpm",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:heart-pulse",
        expires_when_stale=True,
        value_fn=lambda _d, s: s.get("heart_rate"),
    ),
    OpenThingsSensorDescription(
        key="average_heart_rate",
        name="Average heart rate",
        native_unit_of_measurement="bpm",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:heart",
        value_fn=lambda _d, s: s.get("average_heart_rate"),
    ),
    OpenThingsSensorDescription(
        key="minimum_heart_rate",
        name="Minimum heart rate",
        native_unit_of_measurement="bpm",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:heart-minus",
        value_fn=lambda _d, s: s.get("minimum_heart_rate"),
    ),
    OpenThingsSensorDescription(
        key="maximum_heart_rate",
        name="Maximum heart rate",
        native_unit_of_measurement="bpm",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:heart-plus",
        value_fn=lambda _d, s: s.get("maximum_heart_rate"),
    ),
    OpenThingsSensorDescription(
        key="heart_rate_dip",
        name="Nocturnal heart rate dip",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:trending-down",
        value_fn=lambda _d, s: s.get("hr_dip_pct"),
    ),
    OpenThingsSensorDescription(
        key="respiratory_rate",
        name="Respiratory rate",
        native_unit_of_measurement="breaths/min",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:lungs",
        expires_when_stale=True,
        value_fn=lambda _d, s: s.get("respiratory_rate"),
    ),
    OpenThingsSensorDescription(
        key="average_respiratory_rate",
        name="Average respiratory rate",
        native_unit_of_measurement="breaths/min",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:lungs",
        value_fn=lambda _d, s: s.get("average_respiratory_rate"),
    ),
    OpenThingsSensorDescription(
        key="hrv_rmssd",
        name="HRV RMSSD",
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:sine-wave",
        value_fn=lambda _d, s: s.get("hrv_rmssd"),
        attrs_fn=lambda _d, s: {
            "pnn50": s.get("hrv_pnn50"),
            "sdann": s.get("hrv_sdann"),
            "quality": s.get("hrv_quality"),
        }
        if s.get("detail_available")
        else None,
    ),
    OpenThingsSensorDescription(
        key="hrv_sdnn",
        name="HRV SDNN",
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:waveform",
        value_fn=lambda _d, s: s.get("hrv_sdnn"),
    ),
    OpenThingsSensorDescription(
        key="hrv_recovery_delta",
        name="HRV overnight rebound",
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:chart-line-variant",
        value_fn=lambda _d, s: s.get("hrv_recovery_delta"),
    ),
    OpenThingsSensorDescription(
        key="snoring_duration",
        name="Snoring",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:account-voice",
        value_fn=lambda _d, s: s.get("snoring_minutes"),
        attrs_fn=lambda _d, s: {
            "raw_snoring_minutes": round(s["crosstalk"]["raw_snoring_s"] / 60.0, 1),
            "shared_snore_reassigned_min": s["crosstalk"]["shared_snore_reassigned_min"],
            "partner_mac": s["crosstalk"]["partner_mac"],
        }
        if s.get("crosstalk")
        else None,
    ),
    OpenThingsSensorDescription(
        key="snoring_episodes",
        name="Snoring episodes",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:counter",
        value_fn=lambda _d, s: s.get("snoring_episodes"),
    ),
    OpenThingsSensorDescription(
        key="snoring_intensity",
        name="Snoring intensity",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:volume-high",
        value_fn=lambda _d, s: s.get("snoring_intensity"),
    ),
    OpenThingsSensorDescription(
        key="mic_sound_level",
        name="Microphone RMS level",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:microphone-outline",
        value_fn=lambda _d, s: s.get("mic_sound_level"),
    ),
    OpenThingsSensorDescription(
        key="breathing_disturbances",
        name="Breathing disturbances",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-windy",
        value_fn=lambda _d, s: s.get("breathing_disturbances"),
    ),
    OpenThingsSensorDescription(
        key="afib_probability",
        name="AFib probability",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:heart-flash",
        value_fn=lambda _d, s: s.get("afib_probability"),
        attrs_fn=lambda _d, s: {"high_minutes": s.get("afib_high_minutes", 0)},
    ),
    OpenThingsSensorDescription(
        key="apnea_hypopnea_index",
        name="Apnea-hypopnea index",
        native_unit_of_measurement="events/h",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:respiratory-rate",
        value_fn=lambda _d, s: s.get("apnea_hypopnea_index"),
    ),
    OpenThingsSensorDescription(
        key="sleep_confidence",
        name="Sleep stage confidence",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:target",
        value_fn=lambda _d, s: s.get("sleep_confidence"),
    ),
    OpenThingsSensorDescription(
        key="limb_movements_per_hour",
        name="Limb movements",
        native_unit_of_measurement="events/h",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:run",
        value_fn=lambda _d, s: s.get("limb_movements_per_hour"),
        attrs_fn=lambda _d, s: {"total": s.get("limb_movements")}
        if s.get("detail_available")
        else None,
    ),
    OpenThingsSensorDescription(
        key="movement_score",
        name="Movement score",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:motion-sensor",
        value_fn=lambda _d, s: s.get("movement_score"),
    ),
    OpenThingsSensorDescription(
        key="bladder_pressure",
        name="Mat pressure",
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=UnitOfPressure.MMHG,
        suggested_unit_of_measurement=UnitOfPressure.MMHG,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:gauge",
        value_fn=lambda _d, s: s.get("bladder_pressure_mmhg"),
    ),
    OpenThingsSensorDescription(
        key="mat_temperature",
        name="Mat temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer",
        value_fn=lambda _d, s: s.get("mat_temperature"),
    ),
    _LAST_SYNC,
    OpenThingsSensorDescription(
        key="sync_latency",
        name="Sync latency",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:timer-outline",
        value_fn=lambda d, _s: d.last_sync_latency_ms if d.last_seen > 0 else None,
    ),
)

WBS05_SENSORS: tuple[OpenThingsSensorDescription, ...] = (
    OpenThingsSensorDescription(
        key="weight",
        name="Weight",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:scale-bathroom",
        value_fn=lambda d, _s: d.scale_state.get("weight"),
    ),
    OpenThingsSensorDescription(
        key="fat_ratio",
        name="Body fat",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:percent",
        value_fn=lambda d, _s: d.scale_state.get("fat_ratio"),
    ),
    OpenThingsSensorDescription(
        key="fat_mass",
        name="Fat mass",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:scale",
        value_fn=lambda d, _s: d.scale_state.get("fat_mass"),
    ),
    OpenThingsSensorDescription(
        key="muscle_mass",
        name="Muscle mass",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:arm-flex",
        value_fn=lambda d, _s: d.scale_state.get("muscle_mass"),
    ),
    OpenThingsSensorDescription(
        key="bone_mass",
        name="Bone mass",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:bone",
        value_fn=lambda d, _s: d.scale_state.get("bone_mass"),
    ),
    # Withings measurement 77 is the body's water mass in kilograms, not a percentage. It has
    # its own key (so Home Assistant never sees one statistics id change from % to kg).
    OpenThingsSensorDescription(
        key="hydration_mass",
        name="Hydration mass",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:water",
        value_fn=lambda d, _s: d.scale_state.get("hydration"),
    ),
    OpenThingsSensorDescription(
        key="pulse_wave_velocity",
        name="Pulse wave velocity",
        native_unit_of_measurement="m/s",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:pulse",
        value_fn=lambda d, _s: d.scale_state.get("pulse_wave_velocity"),
    ),
    OpenThingsSensorDescription(
        key="scale_heart_rate",
        name="Heart rate",
        native_unit_of_measurement="bpm",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:heart-pulse",
        value_fn=lambda d, _s: d.scale_state.get("heart_rate"),
    ),
    OpenThingsSensorDescription(
        key="last_weigh_in",
        name="Last weigh-in",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:clock-check-outline",
        numeric=False,
        value_fn=lambda d, _s: _ts_to_dt(d.scale_state.get("last_weigh_in")),
    ),
    _LAST_SYNC,
)

SCT01_SENSORS: tuple[OpenThingsSensorDescription, ...] = (
    OpenThingsSensorDescription(
        key="body_temperature",
        name="Body temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer",
        value_fn=lambda d, _s: d.thermo_state.get("body_temperature"),
    ),
    OpenThingsSensorDescription(
        key="ambient_temperature",
        name="Ambient temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:home-thermometer-outline",
        value_fn=lambda d, _s: d.thermo_state.get("ambient_temperature"),
    ),
    OpenThingsSensorDescription(
        key="last_measurement",
        name="Last measurement",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:clock-check-outline",
        numeric=False,
        value_fn=lambda d, _s: _ts_to_dt(d.thermo_state.get("last_measurement")),
    ),
    _LAST_SYNC,
)


class OpenThingsSensor(OpenThingsEntity, SensorEntity):
    """Live local-push sensor for WSM02, WBS05, or SCT01 devices."""

    entity_description: OpenThingsSensorDescription

    def __init__(
        self,
        hub: OpenThingsHub,
        mac: str,
        description: OpenThingsSensorDescription,
    ) -> None:
        super().__init__(hub, mac, description.key)
        self.entity_description = description
        self._expires_when_stale = description.expires_when_stale

    @property
    def native_value(self) -> Any:
        dev = self.hub.devices.get(self.mac)
        if dev is None:
            return None
        snap = self.hub.get_sleep_snapshot(self.mac) if dev.model == MODEL_WSM02 else {}
        val = self.entity_description.value_fn(dev, snap)
        if val is not None:
            return val
        if dev.last_seen == 0 and self._restored_state is not None:
            if self.entity_description.device_class == SensorDeviceClass.TIMESTAMP:
                try:
                    return datetime.fromisoformat(self._restored_state)
                except ValueError:
                    return None
            if self.entity_description.numeric:
                try:
                    fval = float(self._restored_state)
                    return int(fval) if fval.is_integer() else fval
                except ValueError:
                    return None
            return self._restored_state
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        dev = self.hub.devices.get(self.mac)
        if dev is None or self.entity_description.attrs_fn is None:
            return None
        snap = self.hub.get_sleep_snapshot(self.mac) if dev.model == MODEL_WSM02 else {}
        return self.entity_description.attrs_fn(dev, snap)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up OpenThings sensors filtered by device model."""

    def _build(hub: OpenThingsHub, mac: str) -> list[SensorEntity]:
        dev = hub.devices.get(mac)
        if dev is None:
            return []
        if dev.model == MODEL_WBS05:
            # Hydration used to be a "%" sensor under this key; drop its registry entry so the
            # kg sensor never inherits its statistics (old history stays in the database).
            registry = er.async_get(hass)
            old = registry.async_get_entity_id("sensor", DOMAIN, f"{mac}_hydration")
            if old is not None:
                registry.async_remove(old)
            descs = WBS05_SENSORS
        elif dev.model == MODEL_SCT01:
            descs = SCT01_SENSORS
        else:
            descs = WSM02_SENSORS
        return [OpenThingsSensor(hub, mac, desc) for desc in descs]

    register_platform_devices(hass, entry, async_add_entities, _build)
