"""Night detail derived from the mat's debug streams: pure maths and hub exposure."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings.const import BED_SIDE_LEFT, BED_SIDE_RIGHT, MODEL_WSM02
from custom_components.openthings.debug_streams import (
    MIN_DETAIL_MINUTES,
    derive_night_detail,
    index_rows,
    merge_payload,
    payload_to_night_rows,
)
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.sensor import WSM02_SENSORS, OpenThingsSensor
from custom_components.openthings.switch import SWITCH_DESCRIPTIONS

T0 = 1_796_605_500 - 1_796_605_500 % 60
LEFT = "aa:bb:cc:dd:ee:11"
RIGHT = "aa:bb:cc:dd:ee:22"
SOLO = "aa:bb:cc:dd:ee:33"


def _asleep_row(light: int = 200, deep: int = 20, rem: int = 20, awake: int = 15, **extra: int) -> dict[str, int]:
    return {
        "wokeup_forest_proba": 3,
        "score_awake": awake,
        "score_light": light,
        "score_deep": deep,
        "score_rem": rem,
        "presence": 1,
        **extra,
    }


def _hrv_row(quality: int = 80, censored: int = 0, base: int = 40) -> dict[str, int]:
    return {
        "sdnn": base + 2,
        "sdann": base + 4,
        "rmssd_5_instant": base,
        "pnn50_5_instant": 10,
        "quality_score": quality,
        "is_censored": censored,
    }


def _rows(minutes: int, **overrides: dict[int, dict[str, int]]) -> dict[str, dict[int, dict[str, int]]]:
    """`minutes` of ASLEEP / HRV / SNORING / LM rows; overrides replace one section's row."""
    out: dict[str, dict[int, dict[str, int]]] = {n: {} for n in ("ASLEEP", "HRV", "SNORING", "LM")}
    for i in range(minutes):
        ts = T0 + 60 * i
        out["ASLEEP"][ts] = _asleep_row()
        out["HRV"][ts] = _hrv_row()
        out["SNORING"][ts] = {"snor_forest_output": 94, "snor_intensity": 0}
        out["LM"][ts] = {"count_1min": 0}
    for name, rows in overrides.items():
        out[name].update(rows)
    return out


def _ts(n: int) -> list[int]:
    return [T0 + 60 * i for i in range(n)]


def _moving(n: int, **at: int) -> dict[int, int]:
    """A sleeper who lies still (movement score 4) but for ``m<minute>=score``."""
    return {T0 + 60 * i: at.get(f"m{i}", 4) for i in range(n)}


# ---------------------------------------------------------------- pure derivation


def test_series_alignment_and_missing_minutes() -> None:
    rows = _rows(10)
    for name in rows:
        del rows[name][T0 + 120]  # minute 2 has no debug row at all
    minute_ts = _ts(5) + [T0 + 60 * 99]  # last minute is outside the stored rows
    out = derive_night_detail(rows, minute_ts, None, None, {})
    for key, values in out["series"].items():
        assert len(values) == len(minute_ts), key
        assert values[2] is None and values[5] is None, key
        assert values[0] is not None or key == "wake_probability", key
    assert out["series"]["limb_movements"][1] == 0
    assert out["series"]["snore_intensity"][1] == 0


def test_confidence_and_probability_math() -> None:
    rows = _rows(1)
    rows["ASLEEP"][T0] = {
        "wokeup_forest_proba": 512,
        "score_awake": 25,
        "score_light": 150,
        "score_deep": 50,
        "score_rem": 30,
        "presence": 1,
    }
    rows["SNORING"][T0] = {"snor_forest_output": 512, "snor_intensity": 77}
    s = derive_night_detail(rows, [T0], None, None, {})["series"]
    assert s["confidence"] == [round(150 / 255 * 100, 1)]
    assert s["p_awake"] == [round(25 / 255 * 100, 1)]
    assert s["p_light"] == [round(150 / 255 * 100, 1)]
    assert s["p_deep"] == [round(50 / 255 * 100, 1)]
    assert s["p_rem"] == [round(30 / 255 * 100, 1)]
    assert s["wake_probability"] == [50.0]
    assert s["snore_probability"] == [50.0]
    assert s["snore_intensity"] == [77]


def test_empty_bed_minutes_do_not_count_as_in_bed() -> None:
    empty = {
        "wokeup_forest_proba": 0,
        "score_awake": 255,
        "score_light": 0,
        "score_deep": 0,
        "score_rem": 0,
        "presence": 0,
    }

    def build(n: int) -> dict[str, Any]:
        rows = _rows(n)
        for ts in _ts(n)[:10]:
            rows["ASLEEP"][ts] = empty
        return derive_night_detail(rows, _ts(n), T0, T0 + 60 * n, {})

    just_enough = build(MIN_DETAIL_MINUTES + 10)  # exactly 30 in-bed minutes
    assert just_enough["detail"]["available"] is True
    # The empty-bed 100 % never leaks into the average.
    assert just_enough["detail"]["confidence_avg"] == round(200 / 255 * 100, 1)
    assert build(MIN_DETAIL_MINUTES + 9)["detail"]["available"] is False


def test_asleep_window_filtering_and_counts() -> None:
    n = 120
    rows = _rows(n)
    window_start, window_end = T0 + 60 * 20, T0 + 60 * 99  # 80 minutes
    # Low confidence (< 45) inside the window: 5 minutes; outside the window: 3 minutes.
    low = _asleep_row(light=60, deep=60, rem=60, awake=60)  # 25 %
    for i in (30, 31, 32, 33, 34, 5, 6, 110):
        rows["ASLEEP"][T0 + 60 * i] = low
    # Snoring: 4 minutes inside, a louder one outside the window.
    for i, v in ((40, 10), (41, 30), (42, 120), (43, 5), (2, 250)):
        rows["SNORING"][T0 + 60 * i] = {"snor_forest_output": 700, "snor_intensity": v}
    # Limb movements: 1+3+2 inside, 3 outside.
    for i, c in ((50, 1), (60, 3), (70, 2), (10, 3)):
        rows["LM"][T0 + 60 * i] = {"count_1min": c}
    moved = _moving(n, m50=20, m60=30, m70=9, m10=40)
    d = derive_night_detail(rows, _ts(n), window_start, window_end, moved)["detail"]
    assert d["available"] is True
    assert d["low_confidence_minutes"] == 5
    assert d["snore_intensity_max"] == 120
    assert d["snore_minutes"] == 4
    assert d["limb_movements"] == 6
    assert d["limb_movements_per_hour"] == round(6 / (80 / 60), 1)
    # Mean confidence over the 80 window minutes: 75 good minutes at 200/255, 5 at 25 %.
    good = round(200 / 255 * 100, 1)
    expected = round((75 * good + 5 * 25.0) / 80, 1)
    assert abs(d["confidence_avg"] - expected) <= 0.1


def test_a_limb_count_needs_a_movement_over_lying_still() -> None:
    """The mat counts breathing and heartbeats too; those minutes look like lying still."""
    n = 60
    rows = _rows(n, LM={T0 + 60 * i: {"count_1min": 2} for i in (10, 20, 30, 40)})
    moved = _moving(n, m20=8, m30=9)
    del moved[T0 + 60 * 40]  # no score for this minute: unknown, not zero
    out = derive_night_detail(rows, _ts(n), T0, T0 + 60 * n, moved)
    counts = out["series"]["limb_movements"]
    assert [counts[i] for i in (10, 20, 30, 40)] == [0, 0, 2, None]
    assert out["detail"]["limb_movements"] == 2
    assert out["detail"]["limb_movements_per_hour"] == round(2 / (59 / 60), 1)


def test_the_partners_movement_is_not_the_sleepers() -> None:
    """The mattress carries a movement over: it belongs to the side that moved more."""
    n = 60
    rows = _rows(n, LM={T0 + 60 * i: {"count_1min": 1} for i in (10, 20, 30, 40)})
    #          partner alone  both     sleeper alone  just over half of the partner's
    mine = _moving(n, m10=14, m20=44, m30=44, m40=25)
    beside = _moving(n, m10=64, m20=54, m30=9, m40=45)
    counts = derive_night_detail(rows, _ts(n), T0, T0 + 60 * n, mine, beside)["series"]["limb_movements"]
    assert [counts[i] for i in (10, 20, 30, 40)] == [0, 1, 1, 1]
    alone = derive_night_detail(rows, _ts(n), T0, T0 + 60 * n, mine)["series"]["limb_movements"]
    assert [alone[i] for i in (10, 20, 30, 40)] == [1, 1, 1, 1]


def test_loud_minutes_without_a_snore_verdict_are_not_snoring() -> None:
    """Sound level alone is not snoring: only minutes the mat scores as probable snoring count."""
    n = 60
    rows = _rows(n)
    # Room noise: loud, but the mat's snore probability is low (14 %, 49.9 %).
    rows["SNORING"][T0 + 60 * 10] = {"snor_forest_output": 143, "snor_intensity": 150}
    rows["SNORING"][T0 + 60 * 11] = {"snor_forest_output": 511, "snor_intensity": 90}
    # Real snoring: 50 % exactly, and 90 %.
    rows["SNORING"][T0 + 60 * 20] = {"snor_forest_output": 512, "snor_intensity": 12}
    rows["SNORING"][T0 + 60 * 21] = {"snor_forest_output": 922, "snor_intensity": 40}
    out = derive_night_detail(rows, _ts(n), T0, T0 + 60 * (n - 1), {})
    d = out["detail"]
    assert d["snore_minutes"] == 2
    assert d["snore_intensity_max"] == 40
    s = out["series"]["snore_intensity"]
    assert s[10] == 0 and s[11] == 0 and s[20] == 12 and s[21] == 40

    # A night with sound but no probable snoring: zero snoring minutes, no loudness peak.
    quiet = _rows(n, SNORING={T0 + 60 * 5: {"snor_forest_output": 100, "snor_intensity": 200}})
    d = derive_night_detail(quiet, _ts(n), T0, T0 + 60 * (n - 1), {})["detail"]
    assert d["snore_minutes"] == 0 and d["snore_intensity_max"] is None


def test_hrv_uses_only_clean_minutes_and_medians() -> None:
    n = 60
    rows = _rows(n)
    # Quality 49 / censored minutes carry wild values that must be ignored.
    rows["HRV"][T0 + 60 * 10] = _hrv_row(quality=49, base=500)
    rows["HRV"][T0 + 60 * 11] = _hrv_row(censored=1, base=900)
    rows["HRV"][T0 + 60 * 12] = _hrv_row(quality=50, base=60)  # exactly the threshold counts
    d = derive_night_detail(rows, _ts(n), T0, T0 + 60 * (n - 1), {})["detail"]
    assert d["hrv"] == {"sdnn": 42.0, "sdann": 44.0, "rmssd": 40.0, "pnn50": 10.0, "quality": 80.0}
    # No qualifying minute at all: every value is None.
    bad = {"HRV": {T0 + 60 * i: _hrv_row(quality=10) for i in range(n)}}
    d = derive_night_detail(_rows(n, **bad), _ts(n), T0, T0 + 60 * (n - 1), {})["detail"]
    assert d["available"] is True
    assert d["hrv"] == {"sdnn": None, "sdann": None, "rmssd": None, "pnn50": None, "quality": None}


def test_unavailable_below_thirty_in_bed_minutes() -> None:
    n = MIN_DETAIL_MINUTES - 1
    out = derive_night_detail(_rows(n), _ts(n), T0, T0 + 60 * n, {})
    d = out["detail"]
    assert d["available"] is False
    assert d["confidence_avg"] is None and d["limb_movements"] is None
    assert d["hrv"]["rmssd"] is None
    assert d["matched_minutes"] == n
    assert out["series"]["confidence"][0] is not None  # the series is still given
    ok = derive_night_detail(_rows(MIN_DETAIL_MINUTES), _ts(MIN_DETAIL_MINUTES), T0, T0 + 60 * 40, {})
    assert ok["detail"]["available"] is True


def test_missing_sleep_window_gives_series_but_no_window_stats() -> None:
    n = 40
    d = derive_night_detail(_rows(n), _ts(n), None, None, {})["detail"]
    assert d["available"] is True
    assert d["confidence_avg"] is None
    assert d["limb_movements"] is None and d["snore_intensity_max"] is None


def test_payload_view_keeps_only_night_detail_columns() -> None:
    parsed = {
        "ASLEEP": {T0: {**_asleep_row(), "asleep_forest_proba": 744}},
        "PSG": {T0: {"hr_1": 60}},
        "LM": {T0: {"count_1min": 2}},
    }
    rows = payload_to_night_rows(merge_payload(None, parsed, T0 + 600))
    assert set(rows) == {"ASLEEP", "LM"}
    assert "asleep_forest_proba" not in rows["ASLEEP"][T0]
    assert rows["LM"][T0] == {"count_1min": 2}
    assert payload_to_night_rows(None) == {}


# ---------------------------------------------------------------------- hub level


def _csv(minutes: int, t0: int = T0, moved: int = 30) -> str:
    """Two hours in bed; minute 60 moves with a score of ``moved``, the others with 4."""
    lines = [
        "userid,ts,stage,stage_raw,still_awake,hr,rr,snoring,hrrr_gain,press_mean,mcu_temp,"
        "mic_rms,breathing_prob,ahi,hrv_sdnn,hrv_rmssd,afib_proba,mvt_score,hrv_quality"
    ]
    for i in range(minutes):
        stage = 0 if i < 6 else (1, 2, 3, 1)[(i // 15) % 4]
        lines.append(
            f"1,{t0 + 60 * i},{stage},{stage},0,{58 + i % 4},14,0,120,7500,29.0,400,5,0,55,42,0,"
            f"{moved if i == 60 else 4},80"
        )
    return "\n".join(lines)


def _hub(*, shared: bool) -> OpenThingsHub:
    cfgs: list[dict[str, Any]] = (
        [
            {"mac": LEFT, "name": "L", "model": MODEL_WSM02, "secret": "a", "user_id": 1,
             "bed_id": "bed", "bed_side": BED_SIDE_LEFT},
            {"mac": RIGHT, "name": "R", "model": MODEL_WSM02, "secret": "b", "user_id": 2,
             "bed_id": "bed", "bed_side": BED_SIDE_RIGHT},
        ]
        if shared
        else [{"mac": SOLO, "name": "S", "model": MODEL_WSM02, "secret": "c", "user_id": 3}]
    )
    hub = OpenThingsHub(None, device_configs=cfgs)
    for mac in ([LEFT, RIGHT] if shared else [SOLO]):
        hub.devices[mac].engine.ingest_maint_csv(_csv(120))
    return hub


def _strip(value: Any) -> Any:
    """Everything the sleep maths produce, without the debug-stream additions."""
    extra = {
        "detail", "detail_available", "sleep_confidence", "snoring_intensity", "limb_movements",
        "limb_movements_per_hour", "hrv_pnn50", "hrv_sdann", "hrv_quality", "confidence_avg",
        "snore_intensity_max", "p_awake", "p_light", "p_deep", "p_rem", "confidence",
        "wake_probability", "snore_intensity", "snore_probability",
    }
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in extra}
    if isinstance(value, (list, tuple)):
        return [_strip(v) for v in value]
    return value


def _give_rows(hub: OpenThingsHub, mac: str) -> None:
    rows = _rows(120)
    for i in (50, 51, 52):
        rows["SNORING"][T0 + 60 * i] = {"snor_forest_output": 600, "snor_intensity": 40 + i}
    rows["LM"][T0 + 60 * 60] = {"count_1min": 2}
    hub._apply_debug_rows(mac, rows)


def _assert_detail_exposed(hub: OpenThingsHub, mac: str) -> None:
    detail = hub.get_night_detail(mac)
    assert detail["detail"]["available"] is True
    n = len(detail["series"]["t"])
    for key in ("confidence", "p_awake", "p_light", "p_deep", "p_rem", "wake_probability",
                "snore_intensity", "snore_probability", "limb_movements"):
        assert len(detail["series"][key]) == n, key
    assert detail["detail"]["snore_intensity_max"] == 92
    assert detail["detail"]["limb_movements"] == 2

    row = hub.get_sleep_overview(mac)["nights"][0]
    assert row["snore_intensity_max"] == 92 and row["limb_movements"] == 2
    assert row["limb_movements_per_hour"] is not None and row["confidence_avg"] is not None
    assert row["hrv_pnn50"] == 10.0

    snap = hub.get_sleep_snapshot(mac)
    assert snap["detail_available"] is True
    assert snap["sleep_confidence"] == row["confidence_avg"]
    assert snap["snoring_intensity"] == 92
    assert snap["limb_movements"] == 2 and snap["hrv_pnn50"] == 10.0
    assert snap["hrv_sdann"] == 44.0 and snap["hrv_quality"] == 80.0
    assert hub.get_sleep_overview(mac)["snapshot"]["detail_available"] is True


def test_solo_mat_detail_everywhere_and_sleep_maths_untouched() -> None:
    hub = _hub(shared=False)
    before = (
        hub.get_night_detail(SOLO),
        hub.get_sleep_overview(SOLO),
        dict(hub.get_sleep_snapshot(SOLO)),
    )
    assert "detail" not in before[0] and "detail_available" in before[2]
    assert before[2]["detail_available"] is False and "sleep_confidence" not in before[2]
    assert "confidence_avg" not in before[1]["nights"][0]

    _give_rows(hub, SOLO)
    _assert_detail_exposed(hub, SOLO)
    after = (
        hub.get_night_detail(SOLO),
        hub.get_sleep_overview(SOLO),
        dict(hub.get_sleep_snapshot(SOLO)),
    )
    assert _strip(after) == _strip(before)
    # The engine's own cached snapshot is never edited.
    assert "detail_available" not in hub.devices[SOLO].engine.current_snapshot()


def test_shared_bed_only_the_mat_with_rows_gets_detail() -> None:
    hub = _hub(shared=True)
    before = {
        m: (hub.get_night_detail(m), hub.get_sleep_overview(m), dict(hub.get_sleep_snapshot(m)))
        for m in (LEFT, RIGHT)
    }
    _give_rows(hub, LEFT)
    _assert_detail_exposed(hub, LEFT)

    assert "detail" not in hub.get_night_detail(RIGHT)
    assert "confidence" not in hub.get_night_detail(RIGHT)["series"]
    assert "limb_movements" not in hub.get_sleep_overview(RIGHT)["nights"][0]
    right_snap = hub.get_sleep_snapshot(RIGHT)
    assert right_snap["detail_available"] is False and "sleep_confidence" not in right_snap

    for m in (LEFT, RIGHT):
        after = (hub.get_night_detail(m), hub.get_sleep_overview(m), dict(hub.get_sleep_snapshot(m)))
        assert _strip(after) == _strip(before[m])


def test_a_partners_later_upload_takes_their_movement_out_everywhere() -> None:
    hub = _hub(shared=True)
    _give_rows(hub, LEFT)
    _assert_detail_exposed(hub, LEFT)  # both moved alike: it counts
    hub.devices[RIGHT].engine.ingest_maint_csv(_csv(120, moved=200))  # the partner did, much more
    assert hub.get_night_detail(LEFT)["detail"]["limb_movements"] == 0
    assert hub.get_sleep_overview(LEFT)["nights"][0]["limb_movements"] == 0
    assert hub.get_sleep_snapshot(LEFT)["limb_movements"] == 0


def test_new_rows_refresh_the_cached_snapshot() -> None:
    hub = _hub(shared=False)
    _give_rows(hub, SOLO)
    first = hub.get_sleep_snapshot(SOLO)
    assert hub.get_sleep_snapshot(SOLO) is first  # cached while nothing changed
    rows = _rows(120)
    rows["LM"][T0 + 60 * 60] = {"count_1min": 3}
    hub._apply_debug_rows(SOLO, rows)
    assert hub.get_sleep_snapshot(SOLO)["limb_movements"] == 3


def test_entities_follow_the_snapshot_and_switch_exists() -> None:
    hub = _hub(shared=False)
    by_key = {d.key: d for d in WSM02_SENSORS}
    conf = OpenThingsSensor(hub, SOLO, by_key["sleep_confidence"])
    limb = OpenThingsSensor(hub, SOLO, by_key["limb_movements_per_hour"])
    snore = OpenThingsSensor(hub, SOLO, by_key["snoring_intensity"])
    rmssd = OpenThingsSensor(hub, SOLO, by_key["hrv_rmssd"])
    assert conf.native_value is None and limb.native_value is None and snore.native_value is None
    assert limb.extra_state_attributes is None and rmssd.extra_state_attributes is None

    _give_rows(hub, SOLO)
    assert 0 < conf.native_value <= 100
    assert snore.native_value == 92
    assert limb.native_value > 0 and limb.extra_state_attributes == {"total": 2}
    assert rmssd.extra_state_attributes == {"pnn50": 10.0, "sdann": 44.0, "quality": 80.0}
    assert conf.entity_description.native_unit_of_measurement == "%"
    assert limb.entity_description.native_unit_of_measurement == "events/h"

    sw = next(d for d in SWITCH_DESCRIPTIONS if d.key == "debug_streams")
    assert sw.setting_key == "debug_streams" and sw.name == "Detailed night data"
    assert sw.entity_category is None


def test_rows_survive_a_restart_through_the_store(tmp_path: Path) -> None:
    import asyncio

    from custom_components.openthings.debug_streams import SECTION_HEADERS
    from custom_components.openthings.storage import DebugStreamStore

    def section(name: str, cells: list[int]) -> str:
        lines = [f"--- Begin of CSV for debug : {name} ---", SECTION_HEADERS[name]]
        lines += [",".join(["42", str(T0 + 60 * m), *map(str, cells)]) for m in range(3)]
        lines += [f"--- End of CSV for debug : {name} ---", ""]
        return "\n".join(lines) + "\n"

    body = section("ASLEEP", [744, 3, 15, 200, 20, 20, 1]) + section("LM", [2]) + section("PSG", [1] * 15)
    store = DebugStreamStore(tmp_path)
    summary = store.ingest_sync(SOLO, body.encode(), T0 + 600)
    assert set(summary["night_rows"]) == {"ASLEEP", "LM"}

    hub = _hub(shared=False)
    hub._debug_store = store
    asyncio.run(hub._load_debug_rows())
    assert hub._debug_rows[SOLO] == index_rows(summary["night_rows"])
    assert hub._debug_rows[SOLO]["ASLEEP"][T0]["score_light"] == 200
