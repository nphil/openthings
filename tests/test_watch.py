"""A sleeper's own watch or sensors beside the mat: what it may correct, and how it is fetched."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.openthings import watch
from custom_components.openthings.config_flow import OpenThingsOptionsFlow
from custom_components.openthings.const import (
    CONF_AWAKE_ENTITY_ID,
    CONF_DEVICES,
    CONF_HEART_ENTITY_ID,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    MODEL_WBS05,
    MODEL_WSM02,
)
from custom_components.openthings.dual_mat_fusion import build_fused_night_detail
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.sleep_engine import MinuteSample, NightSession, SleepEngine
from test_partner_signal import _minute, _night_with_a_sitting_spell

A, B = "aa:bb:cc:dd:ee:51", "aa:bb:cc:dd:ee:52"
T0 = int(time.time()) // 60 * 60 - 12 * 3600


def pulse(i: int) -> float:
    """A heart that keeps changing, so that only one shift of the clocks fits."""
    return 60.0 + (i * 7 % 13) + (i // 9 % 5)


def engine(minutes: int = 200, wrong: dict[int, float | None] | None = None, **summary: Any) -> SleepEngine:
    """One finished night of light sleep; ``wrong`` replaces the mat's heart rate of some minutes."""
    eng = SleepEngine()
    samples = {}
    for i in range(minutes):
        t = T0 + 60 * i
        hr = (wrong or {}).get(i, pulse(i))
        samples[t] = MinuteSample(t=t, stage=1, hr=hr, rr=14.0, press_mean=6000, mvt_score=4)
    night = NightSession("n", T0, T0 + 60 * minutes, in_progress=False, completed=True, samples=samples,
                         activity_summary=dict(summary))
    eng.nights["n"] = night
    eng._recompute_night(night)
    return eng


def worn(minutes: int = 200, late: int = 0, gaps: tuple[int, ...] = ()) -> dict[int, float]:
    """The same heart on a wrist whose minutes are dated ``late`` minutes later."""
    return {T0 + 60 * (i + late): pulse(i) for i in range(minutes) if i not in gaps}


def record(eng: SleepEngine, heart: dict[int, float], awake: tuple[tuple[int, int], ...] = ()) -> dict[str, Any]:
    return {**watch.night_record(eng.nights["n"].samples, heart, awake), "source": "s", "as_of": 1}


@pytest.mark.parametrize("late", [-3, 0, 1, 5])
def test_the_two_clocks_are_laid_over_each_other(late: int) -> None:
    mat = {T0 + 60 * i: pulse(i) for i in range(200)}
    assert watch.clock_shift(mat, worn(late=late)) == late


def test_too_few_common_minutes_say_nothing() -> None:
    eng = engine()
    heart = worn(watch.MIN_COMPARED - 1)
    made = record(eng, heart)
    assert "hr" not in made
    before = eng.get_night_detail("n")
    eng.set_watch("n", made)
    after = eng.get_night_detail("n")
    assert after["series"] == before["series"]
    assert after["watch"] == {"compared": 0, "agreed": 0, "corrected": 0, "awake_min": 0}


def test_only_readings_far_from_the_wrist_are_replaced() -> None:
    #            half the rate       just inside    none at all
    wrong = {50: pulse(50) / 2, 80: pulse(80) + 7, 120: None}
    eng = engine(wrong=wrong)
    raw = dict(eng.nights["n"].samples)
    eng.set_watch("n", record(eng, worn(late=1, gaps=tuple(range(150, 170)))))
    detail = eng.get_night_detail("n")
    hr = dict(zip(detail["series"]["t"], detail["series"]["hr"]))
    assert abs(hr[T0 + 60 * 50] - pulse(50)) <= 8 and abs(hr[T0 + 60 * 120] - pulse(120)) <= 8
    stats = detail["watch"]
    assert stats["corrected"] == 2
    assert stats["compared"] == stats["agreed"] + 2 and 180 <= stats["compared"] < 200  # not where the watch was off
    # The mat's own rows stay what they were, and without the watch so does the report.
    assert eng.nights["n"].samples == raw and raw[T0 + 60 * 50].hr == pulse(50) / 2
    assert eng.set_watch("n", {})
    assert eng.get_night_detail("n")["series"]["hr"] == engine(wrong=wrong).get_night_detail("n")["series"]["hr"]


def test_the_mats_own_heart_totals_move_only_when_proven_wrong() -> None:
    low = {i: 36.0 for i in range(50, 56)}
    right = min(pulse(i) for i in range(200))
    eng = engine(wrong=low, hr_average=70, hr_min=36, hr_max=80)
    eng.set_watch("n", record(eng, worn()))
    metrics = eng.nights["n"].withings_score["metrics"]
    assert metrics["hr_min"] >= right  # 36 was a missed heartbeat
    assert 70 < metrics["hr_avg"] < 72 and metrics["hr_max"] == 80
    # Nothing was wrong: the mat smooths in its own way, and its totals stand.
    calm = engine(hr_average=70, hr_min=63, hr_max=71)
    calm.set_watch("n", record(calm, worn()))
    metrics = calm.nights["n"].withings_score["metrics"]
    assert (metrics["hr_avg"], metrics["hr_min"], metrics["hr_max"]) == (70, 63, 71)


@pytest.mark.parametrize("off", [25, -25])
def test_the_heart_totals_stay_in_order_whichever_way_the_mat_was_wrong(off: int) -> None:
    """A mat that read the partner's heart can be too high as well."""
    rates = [pulse(i) for i in range(200)]
    low, high, average = min(rates), max(rates), sum(rates) / len(rates)
    eng = engine(wrong={i: rate + off for i, rate in enumerate(rates)},
                 hr_average=average + off, hr_min=low + off, hr_max=high + off)
    made = {"awake": [], "shift": 0, "t0": T0, "hr": rates, "source": "s", "as_of": 1}
    eng.set_watch("n", made)
    metrics = eng.nights["n"].withings_score["metrics"]
    assert metrics["hr_min"] <= metrics["hr_avg"] <= metrics["hr_max"]
    assert abs(metrics["hr_avg"] - average) <= 1
    assert abs(metrics["hr_min"] - low) <= 8 and abs(metrics["hr_max"] - high) <= 8


def test_the_heart_totals_stay_in_order_when_the_mat_was_wrong_both_ways() -> None:
    """The mat smooths its totals in its own way, so its minutes can go further out than they do."""
    eng = engine(wrong={i: 50.0 if i % 60 < 30 else 100.0 for i in range(200)}, hr_average=80, hr_min=70, hr_max=90)
    eng.set_watch("n", {"awake": [], "shift": 0, "t0": T0, "hr": [65.0] * 200, "source": "s", "as_of": 1})
    metrics = eng.nights["n"].withings_score["metrics"]
    assert metrics["hr_min"] <= metrics["hr_avg"] <= metrics["hr_max"] < 90
    only_average = engine(wrong={i: 50.0 if i % 60 < 30 else 100.0 for i in range(200)}, hr_average=80)
    only_average.set_watch("n", {"awake": [], "shift": 0, "t0": T0, "hr": [65.0] * 200, "source": "s", "as_of": 1})
    metrics = only_average.nights["n"].withings_score["metrics"]
    assert metrics["hr_min"] <= metrics["hr_avg"] <= metrics["hr_max"]


def test_a_restored_backup_keeps_what_the_watch_said() -> None:
    eng = engine(wrong={50: pulse(50) / 2})
    eng.set_watch("n", record(eng, worn(), ((T0 + 6000, T0 + 6600),)))
    backup = json.loads(json.dumps(eng.to_storage_dict()))
    other = SleepEngine()
    assert other.restore_native_nights(list(SleepEngine.from_storage_dict(backup).nights.values())) == (1, 0)
    assert other.nights["n"].watch == eng.nights["n"].watch
    assert other.get_night_detail("n")["watch"] == eng.get_night_detail("n")["watch"]


def test_proof_of_being_awake_takes_sleep_away_and_never_adds_any() -> None:
    eng = engine(sleep_light=200 * 60, sleep_deep=0, sleep_rem=0, awake=0, wakeupcount=0)
    assert eng.nights["n"].withings_score["metrics"]["total_sleep_s"] == 200 * 60
    # From the middle of minute 100 into minute 109, and a stretch before the night.
    proof = ((T0 + 100 * 60 + 30, T0 + 109 * 60 + 5), (T0 - 900, T0 - 600))
    eng.set_watch("n", record(eng, {}, proof))
    metrics = eng.nights["n"].withings_score["metrics"]
    assert metrics["total_sleep_s"] == 190 * 60 and metrics["awake_s"] == 10 * 60 and metrics["wakeup_count"] == 1
    detail = eng.get_night_detail("n")
    assert detail["watch"]["awake_min"] == 10
    assert detail["series"]["stage"][99:111] == [1, *[0] * 10, 1]


def test_a_watch_does_not_hide_that_the_mat_felt_the_partner() -> None:
    """The sleeper sits up beside a sleeping partner; their wrist tells their own rate all along."""
    a, b = _night_with_a_sitting_spell()
    nid = next(iter(a.nights))
    plain = build_fused_night_detail(a, b, "partner")
    wrist = {_minute(n): 90.0 + n % 5 if 36 <= n <= 75 else (80.0 if n < 76 else 70.0) for n in range(1, 202)}
    a.set_watch(nid, {**watch.night_record(a.nights[nid].samples, wrist, ()), "source": "s", "as_of": 1})
    detail = build_fused_night_detail(a, b, "partner")
    assert detail["crosstalk"]["partner_signal_epochs"] == plain["crosstalk"]["partner_signal_epochs"] == 40
    assert detail["series"]["stage"] == plain["series"]["stage"]
    spell = [i for i, t in enumerate(detail["series"]["t"]) if _minute(36) <= t <= _minute(75)]
    assert all(88 <= detail["series"]["hr"][i] <= 95 for i in spell[2:-2])  # and shows theirs, not the partner's
    assert detail["watch"]["corrected"] >= 36


def test_the_witness_survives_storage_new_rows_and_a_longer_night() -> None:
    eng = engine(wrong={50: 30.0})
    eng.set_watch("n", record(eng, worn()))
    stored = json.loads(json.dumps(eng.to_storage_dict()))
    back = SleepEngine.from_storage_dict(stored)
    assert back.get_night_detail("n") == eng.get_night_detail("n")
    # The 6-hourly upload brings the same minutes again: the mat's own value, corrected as before.
    t = T0 + 60 * 50
    eng.nights["n"].samples[t] = MinuteSample(t=t, stage=1, hr=30.0, rr=14.0, press_mean=6000, mvt_score=4)
    eng._recompute_night(eng.nights["n"])
    assert eng.get_night_detail("n")["watch"]["corrected"] == 1
    assert "watch" not in engine().nights["n"].to_dict()  # and costs nothing without one


# ---------------------------------------------------------------- fetching


class Home:
    """The two calls to LibreWatch, and nothing else of Home Assistant."""

    def __init__(self, heart: dict[int, float], awake: list[dict[str, int]]) -> None:
        self.heart, self.awake = heart, awake
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.broken = False
        self.services = SimpleNamespace(async_call=self._call)

    async def _call(self, domain: str, service: str, data: dict[str, Any], **kwargs: Any) -> Any:
        assert domain == "librewatch" and kwargs == {"blocking": True, "return_response": True}
        self.asked.append((service, data))
        if self.broken:
            raise RuntimeError("not loaded")
        if service == "get_sleep":
            return {"nights": [], "awake": self.awake}
        first, last = data["start"].timestamp(), data["end"].timestamp()
        return {"metrics": {"heart_rate": {"samples": [[t, v] for t, v in self.heart.items() if first <= t <= last]}}}


def linked(monkeypatch: Any, home: Any, platform: str = "librewatch", **entities: str) -> tuple[OpenThingsHub, Any]:
    from homeassistant.helpers import entity_registry as er

    entry = SimpleNamespace(platform=platform, device_id="w1")
    monkeypatch.setattr(er, "async_get", lambda _hass: SimpleNamespace(async_get=lambda _eid: entry))
    hub = OpenThingsHub(None, device_configs=[{"mac": A, "name": "A", "model": MODEL_WSM02, "secret": "a", **entities}])
    dev = hub.devices[A]
    dev.engine = engine(wrong={50: 30.0})
    hub.watch_links.hub = SimpleNamespace(
        hass=home, devices=hub.devices, night_corrected=lambda mac: hub.corrected.append(mac)
    )
    hub.corrected = []  # type: ignore[attr-defined]
    return hub, dev


async def _round(hub: OpenThingsHub) -> None:
    hub.watch_links.tick()
    if hub.watch_links._task is not None:
        await hub.watch_links._task


def test_a_librewatch_sensor_stands_for_its_whole_watch(monkeypatch: Any) -> None:
    home = Home(worn(late=1), [{"start": T0 + 6000, "end": T0 + 6120}])
    hub, dev = linked(monkeypatch, home, **{CONF_HEART_ENTITY_ID: "sensor.watch_heart_rate"})
    asyncio.run(_round(hub))
    assert dev.engine.nights["n"].watch["shift"] == 1
    assert dev.engine.get_night_detail("n")["watch"] | {"compared": 0, "agreed": 0} == {
        "compared": 0, "agreed": 0, "corrected": 1, "awake_min": 2,
    }
    assert [service for service, _ in home.asked] == ["get_samples", "get_sleep"]
    asked = home.asked[0][1]
    assert asked["device_id"] == "w1" and asked["metrics"] == ["heart_rate"]
    assert asked["start"] == datetime.fromtimestamp(T0 - 600, UTC) and asked["end"].tzinfo is UTC
    assert hub.corrected == [A]


def test_a_night_is_asked_for_again_until_the_watch_had_a_day(monkeypatch: Any) -> None:
    home = Home({}, [])
    hub, dev = linked(monkeypatch, home, **{CONF_HEART_ENTITY_ID: "sensor.watch_heart_rate"})
    asyncio.run(_round(hub))
    asyncio.run(_round(hub))
    assert len(home.asked) == 2 and hub.corrected == [A]  # one round; the second comes half an hour later
    home.heart = worn()  # synced at last
    hub.watch_links._tried.clear()
    asyncio.run(_round(hub))
    assert dev.engine.get_night_detail("n")["watch"]["corrected"] == 1
    dev.engine.nights["n"].watch["as_of"] = dev.engine.nights["n"].end_ts + watch.SETTLED_S
    hub.watch_links._tried.clear()
    asyncio.run(_round(hub))
    assert len(home.asked) == 4


def test_a_fault_of_the_other_integration_changes_nothing_and_is_retried(monkeypatch: Any) -> None:
    home = Home(worn(), [])
    home.broken = True
    hub, dev = linked(monkeypatch, home, **{CONF_HEART_ENTITY_ID: "sensor.watch_heart_rate"})
    asyncio.run(_round(hub))
    assert dev.engine.nights["n"].watch == {} and hub.corrected == []
    home.broken = False
    asyncio.run(_round(hub))
    assert len(home.asked) == 1  # not every minute
    hub.watch_links._tried.clear()
    asyncio.run(_round(hub))
    assert dev.engine.get_night_detail("n")["watch"]["corrected"] == 1


def test_another_sensor_replaces_the_witness_and_none_removes_it(monkeypatch: Any) -> None:
    home = Home(worn(), [])
    hub, dev = linked(monkeypatch, home, **{CONF_HEART_ENTITY_ID: "sensor.one"})
    before = engine(wrong={50: 30.0}).get_night_detail("n")
    asyncio.run(_round(hub))
    dev.engine.nights["n"].watch["as_of"] = 2_000_000_000
    dev.heart_entity_id = "sensor.two"
    asyncio.run(_round(hub))
    assert dev.engine.nights["n"].watch["source"] == "sensor.two|"
    dev.heart_entity_id = ""
    asyncio.run(_round(hub))
    assert dev.engine.nights["n"].watch == {}
    assert dev.engine.get_night_detail("n") == before


def test_other_sensors_are_read_from_the_recorder(monkeypatch: Any) -> None:
    hub, dev = linked(
        monkeypatch, object(), "polar", **{CONF_HEART_ENTITY_ID: "sensor.hr", CONF_AWAKE_ENTITY_ID: "binary_sensor.phone"}
    )
    # An unchanged rate is not written again, so every third minute is missing here.
    rates = [(float(T0 + 60 * i), str(pulse(i))) for i in range(200) if i % 3]
    phone = [(float(T0 - 600), "off"), (float(T0 + 6000), "on"), (float(T0 + 6300), "off"), (float(T0 + 9000), "unavailable")]

    async def history(entity_id: str, _start: Any, _end: Any) -> list[tuple[float, str]]:
        return rates if entity_id == "sensor.hr" else phone

    monkeypatch.setattr(hub.watch_links, "_history", history)
    asyncio.run(_round(hub))
    stats = dev.engine.get_night_detail("n")["watch"]
    assert stats["corrected"] == 1 and stats["compared"] > 190 and stats["awake_min"] == 5


def test_an_unavailable_sensor_gives_no_readings(monkeypatch: Any) -> None:
    hub, dev = linked(monkeypatch, object(), "polar", **{CONF_HEART_ENTITY_ID: "sensor.hr"})

    async def history(*_a: Any) -> list[tuple[float, str]]:
        return [(float(T0 - 600), "70"), (float(T0), "unavailable"), (float(T0 + 60), "unknown")]

    monkeypatch.setattr(hub.watch_links, "_history", history)
    asyncio.run(_round(hub))
    assert "hr" not in dev.engine.nights["n"].watch


# ---------------------------------------------------------------- choosing the sensors


def _options(devices: list[dict[str, Any]]) -> Any:
    entry = SimpleNamespace(options={CONF_DEVICES: devices}, data={})

    class Flow(OpenThingsOptionsFlow):
        config_entry = entry  # type: ignore[assignment]

    flow = Flow()
    flow.hass = SimpleNamespace()  # type: ignore[assignment]
    return flow


def test_the_sensors_are_chosen_per_mat_and_can_be_taken_away() -> None:
    mat = {CONF_MAC: A, CONF_NAME: "Ann's mat", CONF_MODEL: MODEL_WSM02}
    other = {CONF_MAC: B, CONF_NAME: "Ben's mat", CONF_MODEL: MODEL_WSM02}
    scale = {CONF_MAC: "aa:bb:cc:dd:ee:53", CONF_NAME: "Scale", CONF_MODEL: MODEL_WBS05}
    menu = asyncio.run(_options([mat]).async_step_init())
    assert "watch" in menu["menu_options"]
    # One mat: straight to its sensors. Two: which one first, and never the scale.
    assert asyncio.run(_options([mat, scale]).async_step_watch())["step_id"] == "watch_sensors"
    flow = _options([mat, other, scale])
    form = asyncio.run(flow.async_step_watch())
    assert form["step_id"] == "watch"
    choices = next(iter(form["data_schema"].schema.values())).container
    assert set(choices.values()) == {"Ann's mat", "Ben's mat"}
    form = asyncio.run(flow.async_step_watch({CONF_MAC: B}))
    assert form["description_placeholders"] == {"mat": "Ben's mat"}
    saved = asyncio.run(flow.async_step_watch_sensors({CONF_HEART_ENTITY_ID: "sensor.hr"}))["data"][CONF_DEVICES]
    assert [d.get(CONF_HEART_ENTITY_ID) for d in saved] == [None, "sensor.hr", None]
    flow = _options(saved)
    flow._selected_mac = B
    cleared = asyncio.run(flow.async_step_watch_sensors({}))["data"][CONF_DEVICES]
    assert cleared[1][CONF_HEART_ENTITY_ID] == "" and cleared[1][CONF_AWAKE_ENTITY_ID] == ""
    assert asyncio.run(_options([scale]).async_step_watch())["type"] == "abort"
