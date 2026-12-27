"""`openthings.get_nights`: the answer other apps build on."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from homeassistant.exceptions import ServiceValidationError

from custom_components.openthings import nights as nights_mod
from custom_components.openthings.const import BED_SIDE_LEFT, BED_SIDE_RIGHT, DOMAIN, MODEL_WBS05, MODEL_WSM02
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.nights import GET_NIGHTS_SCHEMA, async_get_nights
from custom_components.openthings.sleep_engine import (
    EVENT_IN_BED,
    EVENT_OUT_OF_BED,
    NightSession,
    SleepEngine,
)

T0 = 1_790_000_000 - 1_790_000_000 % 60
DAY = 86_400
LEFT = "aa:bb:cc:dd:ee:41"
RIGHT = "aa:bb:cc:dd:ee:42"
SCALE = "aa:bb:cc:dd:ee:43"
HEADER = (
    "userid,ts,stage,stage_raw,still_awake,hr,rr,snoring,hrrr_gain,press_mean,mcu_temp,"
    "mic_rms,breathing_prob,ahi,hrv_sdnn,hrv_rmssd,afib_proba,mvt_score,hrv_quality"
)


def _row(ts: int, stage: int, *, hr: int = 58, snoring: int = 0) -> str:
    return f"1,{ts},{stage},{stage},0,{hr},14,{snoring},0,7500,29.0,400,5,0,55,42,0,4,80"


def _night(t0: int) -> str:
    """10 min awake, 60 light, 5 out of bed, 5 without data, 40 deep (2 without a pulse), 30 REM."""
    rows = [_row(t0 + 60 * i, 0) for i in range(10)]
    rows += [_row(t0 + 60 * i, 1, snoring=1 if i < 13 else 0) for i in range(10, 70)]
    rows += [_row(t0 + 60 * i, 15, hr=0) for i in range(70, 75)]
    rows += [_row(t0 + 60 * i, 2, hr=0 if i in (90, 91) else 52) for i in range(80, 120)]
    rows += [_row(t0 + 60 * i, 3) for i in range(120, 150)]
    return "\n".join([HEADER, *rows])


def _hub(*, shared: bool = False, days: int = 1) -> OpenThingsHub:
    bed = {"bed_id": "bed"} if shared else {}
    cfgs: list[dict[str, Any]] = [
        {"mac": LEFT, "name": "Left mat", "model": MODEL_WSM02, "secret": "a", "user_id": 1,
         "bed_side": BED_SIDE_LEFT, "person_entity_id": "person.alex", **bed},
        {"mac": RIGHT, "name": "Right mat", "model": MODEL_WSM02, "secret": "b", "user_id": 2,
         "bed_side": BED_SIDE_RIGHT, **bed},
        {"mac": SCALE, "name": "Scale", "model": MODEL_WBS05, "secret": "c"},
    ]
    hub = OpenThingsHub(None, device_configs=cfgs)
    for mac in (LEFT, RIGHT):
        engine = hub.devices[mac].engine
        for d in range(days):
            engine.ingest_maint_csv(_night(T0 + d * DAY))
            engine.ingest_event(EVENT_OUT_OF_BED, T0 + d * DAY + 150 * 60)
            engine._finalize_stale_nights(T0 + d * DAY + 200 * 60)
    return hub


@pytest.fixture
def ask(monkeypatch: pytest.MonkeyPatch) -> Any:
    def _devices(identifiers: set[tuple[str, str]]) -> list[Any]:
        ((domain, mac),) = identifiers
        assert domain == DOMAIN
        return [SimpleNamespace(id=f"device-{mac[-2:]}", name_by_user=None, name=f"Mat {mac[-2:]}")]

    monkeypatch.setattr(nights_mod.dr, "async_get", lambda _h: SimpleNamespace(async_get_devices=_devices))
    people = {"person.alex": SimpleNamespace(name="Alex")}
    hass: Any = SimpleNamespace(states=SimpleNamespace(get=people.get))

    def _ask(hub: OpenThingsHub, **data: Any) -> dict[str, Any]:
        return asyncio.run(async_get_nights(hass, hub, GET_NIGHTS_SCHEMA(data)))

    return _ask


def test_one_night_with_a_trip_a_gap_and_minutes_without_a_pulse(ask: Any) -> None:
    left, right = ask(_hub())["mats"]
    assert (left["id"], left["name"], left["sleeper"], left["side"]) == ("device-41", "Mat 41", "Alex", "left")
    assert "sleeper" not in right and right["side"] == "right"
    (night,) = left["nights"]

    def at(minute: int) -> int:
        return T0 + 60 * minute

    assert night["stages"] == [
        [at(0), at(10), "awake"],
        [at(10), at(70), "light"],
        [at(80), at(120), "deep"],
        [at(120), at(150), "rem"],
    ]
    assert night["out_of_bed"] == [[at(70), at(75)]]  # minutes 75 to 80 have no data: in neither list
    assert (night["in_bed_from"], night["in_bed_to"]) == (at(0), at(150))
    assert (night["asleep_from"], night["asleep_to"]) == (at(10), at(150))
    assert (night["light_minutes"], night["deep_minutes"], night["rem_minutes"]) == (60, 40, 30)
    assert (night["asleep_minutes"], night["snoring_minutes"], night["in_progress"]) == (130, 3, False)
    assert isinstance(night["score"], int)
    with_pulse = {t for t, _bpm in night["heart_rate"]}
    assert {at(89), at(92)} <= with_pulse and not with_pulse & {at(72), at(77), at(90), at(91)}
    json.dumps(left, allow_nan=False)


def test_no_mac_address_leaves_the_home(ask: Any) -> None:
    text = json.dumps(ask(_hub(shared=True))).lower()
    for mac in (LEFT, RIGHT):
        assert mac not in text and mac.replace(":", "") not in text


def test_a_shared_bed_gives_the_corrected_night_of_the_card(ask: Any) -> None:
    hub = _hub(shared=True)
    (night,) = ask(hub, device_id="device-41")["mats"][0]["nights"]
    card = hub.get_night_detail(LEFT, night["id"])
    assert card is not None
    assert night["score"] == card["withings_score"]["score"]
    assert night["heart_rate"] == [[t, v] for t, v in zip(card["series"]["t"], card["series"]["hr"]) if v is not None]


def test_a_running_night_says_so_and_has_no_score(ask: Any) -> None:
    hub = _hub()
    engine = hub.devices[LEFT].engine
    engine.ingest_event(EVENT_IN_BED, T0 + DAY)
    engine.ingest_maint_csv("\n".join([HEADER, *(_row(T0 + DAY + 60 * i, 1) for i in range(30))]))
    running, finished = ask(hub, device_id=["device-41"])["mats"][0]["nights"]
    assert running["in_progress"] is True and "score" not in running
    assert finished["in_progress"] is False and "score" in finished


def test_unknown_values_are_left_out(ask: Any) -> None:
    hub = _hub()
    engine = hub.devices[LEFT].engine
    engine.merge_imported_nights(
        [NightSession("imported", T0 - DAY, T0 - DAY + 25_200,
                      activity_summary={"imported_total_sleep": 21_600, "imported_sleep_score": 71})]
    )
    engine.nights[engine.history_ids()[-1]].activity_summary["mic_muted"] = 1
    muted, imported = ask(hub, device_id="device-41")["mats"][0]["nights"]
    assert "snoring_minutes" not in muted
    assert (imported["score"], imported["asleep_minutes"]) == (71, 360)
    unknown = {"stages", "heart_rate", "breathing", "hrv_rmssd", "mat_temperature", "estimated", "out_of_bed",
               "light_minutes", "deep_minutes", "rem_minutes", "snoring_minutes", "asleep_from"}
    assert not unknown & set(imported)


def test_since_and_limit_pick_the_newest_nights(ask: Any) -> None:
    hub = _hub(shared=True, days=5)
    all_nights = ask(hub)["mats"][0]["nights"]
    assert [n["in_bed_from"] for n in all_nights] == [T0 + d * DAY for d in (4, 3, 2, 1, 0)]
    assert ask(hub, limit=2)["mats"][0]["nights"] == all_nights[:2]
    # `since` goes by the end of a night: one that began before it but ended after it is included
    assert ask(hub, since=T0 + 3 * DAY + 3600)["mats"][0]["nights"] == all_nights[:2]
    assert ask(hub, since=T0 + 9 * DAY)["mats"][0]["nights"] == []


def test_the_revision_changes_with_the_night_and_survives_a_restart(ask: Any) -> None:
    hub = _hub(days=2)
    before = [n["revision"] for n in ask(hub)["mats"][0]["nights"]]
    dev = hub.devices[LEFT]
    dev.engine = SleepEngine.from_storage_dict(json.loads(json.dumps(dev.engine.to_storage_dict())))
    assert [n["revision"] for n in ask(hub)["mats"][0]["nights"]] == before
    dev.engine.ingest_maint_csv("\n".join([HEADER, _row(T0 + DAY + 60 * 130, 0)]))
    after = [n["revision"] for n in ask(hub)["mats"][0]["nights"]]
    assert after[0] != before[0] and after[1] == before[1]


def test_nights_that_change_while_the_answer_is_built_are_not_reported_twice(ask: Any) -> None:
    hub = _hub(shared=True, days=3)
    engine = hub.devices[LEFT].engine
    real, calls = hub._run_blocking, 0

    async def _drop_the_middle_night(fn: Any, *args: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            engine.nights.pop(engine.history_ids()[1])
        return await real(fn, *args)

    hub._run_blocking = _drop_the_middle_night  # type: ignore[method-assign]
    nights = ask(hub, device_id="device-41")["mats"][0]["nights"]
    assert [n["in_bed_from"] for n in nights] == [T0 + 2 * DAY, T0]


def test_wrong_input_is_refused(ask: Any) -> None:
    hub = _hub()
    for bad in ("nope", "device-43"):  # unknown, and the scale
        with pytest.raises(ServiceValidationError):
            ask(hub, device_id=bad)
    for data in ({"limit": 0}, {"limit": 51}, {"since": -1}, {"mac": LEFT}):
        with pytest.raises(nights_mod.vol.Invalid):
            GET_NIGHTS_SCHEMA(data)
