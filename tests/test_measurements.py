"""Scale and thermometer uploads: chronological order, honest timestamps, hydration in kg."""

from __future__ import annotations

import json
from datetime import datetime

from custom_components.openthings.const import MODEL_SCT01, MODEL_WBS05
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.sensor import SCT01_SENSORS, WBS05_SENSORS, OpenThingsSensor

SCALE = "aa:bb:cc:dd:ee:61"
THERMO = "aa:bb:cc:dd:ee:62"


def _hub() -> OpenThingsHub:
    return OpenThingsHub(
        None,
        device_configs=[
            {"mac": SCALE, "name": "Scale", "model": MODEL_WBS05, "secret": "s" * 32},
            {"mac": THERMO, "name": "Thermo", "model": MODEL_SCT01, "secret": "t" * 32},
        ],
    )


def _grp(date: int, *measures: tuple[int, float]) -> dict:
    return {"date": date, "measures": [{"type": t, "value": int(v * 1000), "unit": -3} for t, v in measures]}


def _upload(hub: OpenThingsHub, mac: str, *groups: dict) -> None:
    hub._ingest_device_measures(hub.devices[mac], {"measuregrps": json.dumps(list(groups))})


def _sensor(hub: OpenThingsHub, mac: str, descs, key: str) -> OpenThingsSensor:
    return OpenThingsSensor(hub, mac, next(d for d in descs if d.key == key))


def test_a_backlog_in_any_order_keeps_the_newest_values() -> None:
    hub = _hub()
    dev = hub.devices[SCALE]
    # Newest first, as an offline scale may flush its queue.
    _upload(hub, SCALE, _grp(2000, (1, 71.0)), _grp(1000, (1, 80.0), (6, 22.0)), _grp(1500, (1, 75.0)))
    assert dev.scale_state["weight"] == 71.0
    assert dev.scale_state["fat_ratio"] == 22.0  # only the oldest group carries it
    assert dev.scale_state["last_weigh_in"] == 2000
    # A later, older upload cannot roll anything back.
    _upload(hub, SCALE, _grp(500, (1, 99.0), (6, 40.0)))
    assert dev.scale_state["weight"] == 71.0
    assert dev.scale_state["fat_ratio"] == 22.0
    assert dev.scale_state["last_weigh_in"] == 2000


def test_a_check_in_without_measurements_is_not_a_measurement() -> None:
    hub = _hub()
    dev = hub.devices[THERMO]
    _upload(hub, THERMO, _grp(1000, (71, 36.8)))
    _upload(hub, THERMO, {"date": 5000, "measures": []}, _grp(4000, (999, 1.0)))
    assert dev.thermo_state["last_measurement"] == 1000
    assert dev.thermo_state["body_temperature"] == 36.8


def test_last_measurement_is_not_last_contact() -> None:
    hub = _hub()
    dev = hub.devices[SCALE]
    assert _sensor(hub, SCALE, WBS05_SENSORS, "last_weigh_in").native_value is None
    dev.last_seen = 1_900_000_000.0
    assert _sensor(hub, SCALE, WBS05_SENSORS, "last_weigh_in").native_value is None
    _upload(hub, SCALE, _grp(1_800_000_000, (1, 70.0)))
    weigh_in = _sensor(hub, SCALE, WBS05_SENSORS, "last_weigh_in").native_value
    sync = _sensor(hub, SCALE, WBS05_SENSORS, "last_sync").native_value
    assert weigh_in == datetime.fromtimestamp(1_800_000_000, tz=weigh_in.tzinfo)
    assert sync > weigh_in
    assert _sensor(hub, THERMO, SCT01_SENSORS, "last_measurement").native_value is None


def test_hydration_is_a_mass_in_kilograms() -> None:
    hub = _hub()
    _upload(hub, SCALE, _grp(1000, (77, 43.2)))
    assert not any(d.key == "hydration" for d in WBS05_SENSORS)
    sensor = _sensor(hub, SCALE, WBS05_SENSORS, "hydration_mass")
    assert sensor.native_value == 43.2
    assert sensor.native_unit_of_measurement == "kg"
    assert sensor.device_class == "weight"
