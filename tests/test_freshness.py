"""A mat that has not reported, or went quiet, is never shown as asleep, in bed or live."""

from __future__ import annotations

import time

from custom_components.openthings.binary_sensor import BINARY_DESCRIPTIONS, OpenThingsBinarySensor
from custom_components.openthings.const import MODEL_WSM02
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.presence import (
    STALE_EMPTY_S,
    STALE_IN_BED_S,
    mat_freshness,
)
from custom_components.openthings.sensor import WSM02_SENSORS, OpenThingsSensor
from custom_components.openthings.websocket_api import _serialize_device_summary

MAC = "aa:bb:cc:dd:ee:51"
T0 = 1770000000
HEADER = (
    "userid,ts,stage,stage_raw,still_awake,hr,rr,snoring,hrrr_gain,press_mean,mcu_temp,"
    "mic_rms,breathing_prob,ahi,hrv_sdnn,hrv_rmssd,afib_proba,mvt_score,hrv_quality"
)


def _csv(minutes: int) -> str:
    rows = [HEADER]
    for i in range(minutes):
        rows.append(f"1,{T0 + 60 * i},2,2,0,58.5,14.0,0,255,7500,29.0,400,0,0,55,42,0,4,80")
    return "\n".join(rows)


def _hub() -> OpenThingsHub:
    return OpenThingsHub(
        None,
        device_configs=[{"mac": MAC, "name": "Mat", "model": MODEL_WSM02, "secret": "s" * 32}],
    )


def _sensor(hub: OpenThingsHub, key: str) -> OpenThingsSensor:
    return OpenThingsSensor(hub, MAC, next(d for d in WSM02_SENSORS if d.key == key))


def test_freshness_words() -> None:
    now = 1_000_000.0
    assert mat_freshness(0.0, False, now) == "never_seen"
    assert mat_freshness(now - 5, True, now) == "fresh"
    assert mat_freshness(now - STALE_EMPTY_S - 1, False, now) == "stale"
    # A bed in use is allowed a longer silence than an empty one.
    assert mat_freshness(now - STALE_EMPTY_S - 1, True, now) == "fresh"
    assert mat_freshness(now - STALE_IN_BED_S - 1, True, now) == "stale"


def test_imported_history_does_not_make_a_mat_seen() -> None:
    hub = _hub()
    dev = hub.devices[MAC]
    dev.engine.ingest_maint_csv(_csv(90))
    assert dev.engine.nights  # history exists, yet the mat never checked in
    assert hub.mat_freshness(MAC) == "never_seen"
    assert _serialize_device_summary(dev, None, hub)["freshness"] == "never_seen"
    assert _sensor(hub, "bed_state").native_value is None
    assert _sensor(hub, "sleep_stage").native_value is None
    in_bed = next(d for d in BINARY_DESCRIPTIONS if d.key == "in_bed")
    assert OpenThingsBinarySensor(hub, MAC, in_bed).is_on is None

    dev.last_seen = time.time()
    assert hub.mat_freshness(MAC) == "fresh"
    assert _sensor(hub, "sleep_stage").native_value is not None


def test_heart_and_breathing_expire_with_a_silent_mat() -> None:
    hub = _hub()
    dev = hub.devices[MAC]
    dev.engine.ingest_maint_csv(_csv(90))
    dev.last_seen = time.time() - STALE_EMPTY_S - STALE_IN_BED_S - 60
    assert hub.mat_freshness(MAC) == "stale"
    assert _serialize_device_summary(dev, None, hub)["freshness"] == "stale"
    for key in ("heart_rate", "respiratory_rate"):
        assert _sensor(hub, key).available is False
    dev.last_seen = time.time()
    for key in ("heart_rate", "respiratory_rate"):
        assert _sensor(hub, key).available is True


def test_out_of_bed_mat_reports_no_live_vitals() -> None:
    hub = _hub()
    dev = hub.devices[MAC]
    dev.engine.ingest_maint_csv(_csv(90))
    dev.engine.ingest_event(75, T0 + 90 * 60 + 30)  # out of bed
    dev.last_seen = time.time()
    snap = hub.get_sleep_snapshot(MAC)
    assert snap["in_bed"] is False
    assert snap["heart_rate"] is None and snap["respiratory_rate"] is None
    assert snap["average_heart_rate"] is not None  # last night's figures stay, labelled as averages


def test_a_remembered_sensor_value_is_not_shown_for_a_mat_that_never_checked_in() -> None:
    hub = _hub()
    assert hub.devices[MAC].last_seen <= 0
    for key, remembered in (("heart_rate", "62"), ("sleep_stage", "deep"), ("bed_state", "in_bed")):
        sensor = _sensor(hub, key)
        sensor._restored_state = remembered  # what Home Assistant remembered from before the restart
        assert sensor.native_value is None, key
