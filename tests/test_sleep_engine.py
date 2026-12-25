"""Tests for the OpenThings error-corrected sleep & recovery engine."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings.sleep_engine import MinuteSample, NightSession, SleepEngine, vitals_coverage


HEADER = (
    "userid,start_time,sleep_stage,sleep_stage_bef_rewrite,still_awake,"
    "hr_median,rr_median,snoring,hrrr_gain,press_mean,mcu_temp,mic_rms,"
    "breathing_event_probability,apnea_hypopnea_index,hrv_sdnn_1,hrv_rmssd,"
    "afib_proba,mvt_score,hrv_quality_score"
)


def _sample_row(ts: int, stage: int, hr: float, rr: float, **kw: object) -> str:
    vals = {
        "uid": kw.get("uid", 999999),
        "ts": ts,
        "st": stage,
        "sr": kw.get("sr", stage),
        "sa": kw.get("sa", 1 if stage == 0 else 0),
        "hr": hr,
        "rr": rr,
        "sn": kw.get("sn", 0),
        "g": kw.get("g", 255),
        "pm": kw.get("pm", 4050),
        "mt": kw.get("mt", 28.5),
        "mic": kw.get("mic", 620),
        "bp": kw.get("bp", 0),
        "ahi": kw.get("ahi", 0),
        "sd": kw.get("sd", 48),
        "rm": kw.get("rm", 36),
        "af": kw.get("af", 0),
        "mv": kw.get("mv", 12),
        "hq": kw.get("hq", 80),
    }
    return (
        f"{vals['uid']},{vals['ts']},{vals['st']},{vals['sr']},{vals['sa']},"
        f"{vals['hr']},{vals['rr']},{vals['sn']},{vals['g']},{vals['pm']},"
        f"{vals['mt']},{vals['mic']},{vals['bp']},{vals['ahi']},{vals['sd']},"
        f"{vals['rm']},{vals['af']},{vals['mv']},{vals['hq']}"
    )


def test_csv_parsing_median_artifact_rejection_and_storage() -> None:
    eng = SleepEngine()
    base = 1796600000
    rows = [
        HEADER,
        # Awful corrupted line must be skipped cleanly
        "bad,line,only,four",
        # Valid wake / sleep progression + injected single-minute HR/RR glitch + gain=0 glitch
        _sample_row(base + 0, 0, 72.0, 17.0, rm=26, sd=35, g=255, mic=15985, pm=4054, mt=28.8),
        _sample_row(base + 60, 0, 70.0, 16.5, rm=28, sd=37, g=255),
        _sample_row(base + 120, 1, 60.0, 15.0, rm=32, sd=42, mv=18),
        # Motion spike in single epoch: 122 bpm gets smoothed by 3-point median back to ~60 bpm
        _sample_row(base + 180, 1, 122.0, 29.0, rm=34, sd=44, sn=1),
        _sample_row(base + 240, 2, 58.0, 14.5, rm=38, sd=50, g=255),
        # Out-of-range HR (210) and gain=0 RR glitch must be rejected cleanly
        _sample_row(base + 300, 2, 210.0, 48.0, rm=240, sd=300, hq=0, g=0),
        _sample_row(base + 360, 3, 56.0, 14.0, rm=44, sd=55, g=255),
        _sample_row(base + 420, 3, 55.0, 14.2, rm=46, sd=58, g=255),
        # Out of bed
        _sample_row(base + 480, 15, 65.4, 31.2, g=255, pm=4039, mt=28.7, mv=55),
    ]
    count = eng.ingest_maint_csv("\n".join(rows))
    assert count == 9
    # Duplicate ingest must preserve deduplicated count
    assert eng.ingest_maint_csv("\n".join(rows[:3])) == 1

    snap = eng.current_snapshot()
    assert snap["in_bed"] is False
    assert snap["bladder_pressure"] == 4039
    assert snap["mat_temperature"] == 28.7
    assert snap["movement_score"] == 55

    detail = eng.get_night_detail()
    assert detail is not None
    # Sample at base+180 must be median-smoothed between [60.0, 122.0, 58.0] -> 60.0
    idx_180 = detail["series"]["t"].index(base + 180)
    assert detail["series"]["hr"][idx_180] == 60.0
    assert detail["series"]["rr"][idx_180] == 15.0

    # Round-trip storage preserves all nights cleanly
    raw = eng.to_storage_dict()
    restored = SleepEngine.from_storage_dict(json.loads(json.dumps(raw)))
    assert restored.in_bed is False
    assert restored.user_id == 999999
    assert len(restored.nights) == 1
    assert restored.get_night_detail()["series"]["hr"][idx_180] == 60.0


def test_monotonic_presence_storewamhf_and_dual_scoring() -> None:
    eng = SleepEngine()
    t0 = 1796600000
    # Event in_bed (74) at t0 + 120 must not be reversed by older out_of_bed (75) at t0 + 60
    eng.ingest_event(74, t0 + 120)
    assert eng.in_bed is True
    eng.ingest_event(75, t0 + 60)
    assert eng.in_bed is True
    # Non-presence hardware telemetry events (99, 100, 101) must be ignored
    for tel_type in (99, 100, 101):
        eng.ingest_event(tel_type, t0 + 999)
        assert eng.in_bed is True
        assert eng.last_presence_ts == t0 + 120

    # Ingest rich CSV for first minute, then storewamhf for same + next minutes
    eng.ingest_maint_csv(
        HEADER + "\n" + _sample_row(t0 + 120, 1, 59.0, 15.0, pm=4111, mt=29.1, mic=900)
    )
    groups = [
        {
            "model": 63,
            "format": "byvasistas",
            "types": [44, 11, 57, 66, 121, 129, 132, 153, 154, 206, 233],
            "dates": [t0 + 120, t0 + 180, t0 + 240],
            "vasistas": [
                [1, 99.0, 25.0, 0, 0, 10, 10, 0, 99, 0, 0],
                [2, 56.0, 14.0, 0, 0, 50, 42, 0, 5, 0, 0],
                [3, 55.0, 14.0, 1, 0, 55, 48, 0, 8, 0, 0],
            ],
        }
    ]
    assert eng.ingest_storewamhf(groups) == 3
    detail = eng.get_night_detail()
    assert detail is not None
    # CSV-only hardware fields at t0+120 must be preserved
    assert detail["series"]["press_mean"][0] == 4111
    assert detail["series"]["mic_rms"][0] == 900

    # Activity store + update produces realistic 6-pillar Withings + Recovery scores
    aid = eng.ingest_activity(
        "store",
        {
            "startdate": t0,
            "enddate": t0 + 8 * 3600,
            "completed": "1",
            "inprogress": "0",
            "awake": "900",
            "sleep_light": "14400",
            "sleep_deep": "6300",
            "sleep_rem": "6300",
            "night_events": json.dumps(
                {
                    "wakeupcount": 1,
                    "durationtosleep": 600,
                    "durationtowakeup": 300,
                    "hr_average": 58,
                    "hr_min": 50,
                    "hr_max": 72,
                    "rr_average": 14,
                    "snoring": 300,
                    "snoringepisodecount": 1,
                    "apnea_hypopnea_index": 1.2,
                    "rmssd_start_avg": 34,
                    "rmssd_end_avg": 46,
                }
            ),
        },
    )
    assert aid > 0
    snap = eng.current_snapshot()
    assert snap["sleep_score"] >= 85
    assert snap["recovery_score"] >= 80
    assert "duration" in snap["withings_pillars"]
    assert "hrv_recovery" in snap["recovery_pillars"]
    assert any("HRV rebound" in item for item in snap["recovery_insights"])


def test_thirty_night_eviction() -> None:
    from custom_components.openthings.const import MAX_STORED_NIGHTS

    eng = SleepEngine()
    day = 86400
    for i in range(MAX_STORED_NIGHTS + 5):
        start = 1790000000 + i * day
        eng.ingest_event(74, start)
        eng.ingest_maint_csv(HEADER + "\n" + _sample_row(start + 60, 2, 57.0, 14.5))
        eng.ingest_event(75, start + 25000)
    assert len(eng.nights) == MAX_STORED_NIGHTS
    assert len(eng.to_storage_dict(max_nights=30)["nights"]) == 30


def test_in_bed_stage_never_shows_not_in_bed() -> None:
    eng = SleepEngine()
    t0 = 1796600000
    eng.ingest_maint_csv(HEADER + "\n" + _sample_row(t0, 15, 58.0, 15.0))
    eng.ingest_event(74, t0 + 60)
    snap = eng.current_snapshot()
    assert snap["in_bed"] is True
    assert snap["sleep_stage"] == "awake"
    assert snap["asleep"] is False

    eng.ingest_maint_csv(HEADER + "\n" + _sample_row(t0 + 120, 2, 56.0, 14.0))
    snap2 = eng.current_snapshot()
    assert snap2["in_bed"] is True
    assert snap2["sleep_stage"] == "deep"
    assert snap2["asleep"] is True


def test_storewamhf_row_lands_in_the_same_fields_as_the_csv() -> None:
    # Real WSM02 wire layout: the live upload and the 6-hourly CSV of one asleep
    # minute must agree field by field, and the live row carries no AFib value.
    eng = SleepEngine()
    t0 = 1797246900
    eng.ingest_event(74, t0 - 3600)
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "format": "byvasistas",
                "types": [44, 11, 57, 66, 121, 129, 132, 153, 154, 206, 233],
                "dates": [t0],
                "vasistas": [[1, 59, 15, 7612, 100, -22, -11, 55, 64, 3, 87]],
            }
        ]
    )
    live = eng._latest_night().samples[t0]
    assert live.afib_proba is None
    assert live.still_awake is None
    eng.ingest_maint_csv(
        HEADER
        + "\n"
        + _sample_row(t0, 1, 59.7, 15.9, pm=7612, sn=1, bp=-22, ahi=-11, sd=55, rm=64, mv=3, hq=87, af=0)
    )
    csv = eng._latest_night().samples[t0]
    for attr in ("stage", "press_mean", "snoring", "breathing_prob", "ahi", "hrv_sdnn", "hrv_rmssd", "mvt_score", "hrv_quality"):
        assert getattr(live, attr) == getattr(csv, attr), attr


def test_storewamhf_type66_snapshot_cache_and_merge_imported_nights() -> None:
    from custom_components.openthings.sleep_engine import NightSession

    eng = SleepEngine()
    t0 = 1796600000
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "format": "byvasistas",
                "types": [44, 11, 57, 66],
                "dates": [t0],
                "vasistas": [[2, 54.0, 14.0, 4215]],
            }
        ]
    )
    detail = eng.get_night_detail()
    assert detail is not None
    assert detail["series"]["press_mean"][0] == 4215
    assert detail["series"]["snoring"][0] is None

    # Versioned snapshot cache returns identical object until mutation
    snap_a = eng.current_snapshot()
    snap_b = eng.current_snapshot()
    assert snap_a is snap_b

    # Active in_bed session must not be clobbered even when overwrite_existing=True
    eng.ingest_event(74, t0 + 120)
    snap_c = eng.current_snapshot()
    assert snap_c is not snap_a

    overlapping = NightSession(
        night_id="2026-12-01_2200",
        start_ts=t0,
        end_ts=t0 + 1000,
        completed=True,
        activity_summary={"startdate": t0, "enddate": t0 + 1000, "sleep_score": 77},
    )
    historical = NightSession(
        night_id="2026-11-10_2300",
        start_ts=t0 - 10 * 86400,
        end_ts=t0 - 10 * 86400 + 27000,
        completed=True,
        activity_summary={"startdate": t0 - 10 * 86400, "enddate": t0 - 10 * 86400 + 27000, "sleep_score": 91},
    )
    merged = eng.merge_imported_nights([overlapping, historical], overwrite_existing=True)
    assert merged == 1
    assert eng.in_bed is True
    assert "2026-11-10_2300" in eng.nights


def test_stage_15_idle_does_not_create_phantom_zero_night() -> None:
    eng = SleepEngine()
    t_idle = 1796654640

    # Brand-new mat sending daytime empty-bed stage=15 maintenance telemetry
    eng.ingest_maint_csv(HEADER + "\n" + _sample_row(t_idle, 15, 0.0, 0.0, pm=2863, mt=26.5, mic=410, mv=0))
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "format": "byvasistas",
                "types": [44, 66, 154],
                "dates": [t_idle + 60],
                "vasistas": [[15, 2875, 0]],
            }
        ]
    )
    assert len(eng.nights) == 0
    empty_snap = eng.current_snapshot()
    assert empty_snap["sleep_score"] is None
    assert empty_snap["recovery_score"] is None
    assert empty_snap["bladder_pressure"] == 2875
    assert empty_snap["mat_temperature"] == 26.5

    # Ingest a real prior sleep night, then daytime stage=15 rows hours later
    t_night = t_idle - 8 * 3600
    eng.ingest_event(74, t_night)
    rows = [HEADER]
    for m in range(180):
        rows.append(_sample_row(t_night + m * 60, 2 if m % 3 else 1, 56.0, 14.0, pm=4120, mt=29.2, rm=44))
    eng.ingest_maint_csv("\n".join(rows))
    eng.ingest_event(75, t_night + 180 * 60)

    real_score = eng.current_snapshot()["sleep_score"]
    assert real_score is not None and real_score > 0
    eng.ingest_maint_csv(HEADER + "\n" + _sample_row(t_idle + 3600, 15, 0.0, 0.0, pm=2899, mt=25.8, mic=350, mv=1))
    assert len(eng.nights) == 1
    after_snap = eng.current_snapshot()
    assert after_snap["sleep_score"] == real_score
    assert after_snap["bladder_pressure"] == 2899
    assert after_snap["mat_temperature"] == 25.8

    # Legacy phantom night with only stage=15 samples is pruned cleanly on restore
    phantom_raw = eng.to_storage_dict()
    phantom_raw["nights"].append(
        {
            "night_id": "2026-12-07_0944",
            "start_ts": t_idle + 3600,
            "end_ts": t_idle + 7200,
            "in_progress": True,
            "completed": False,
            "samples": [{"t": t_idle + 3600, "st": 15}],
        }
    )
    restored = SleepEngine.from_storage_dict(phantom_raw)
    assert "2026-12-07_0944" not in restored.nights
    assert restored.current_snapshot()["sleep_score"] == real_score


def test_snapshot_temp_fallback_and_series_outlier_gating() -> None:
    eng = SleepEngine()
    t0 = 1796600000
    eng.ingest_event(74, t0)
    rows = [
        HEADER,
        _sample_row(t0 + 60, 1, 60.0, 15.0, pm=4100, mt=31.7, mic=458, rm=42),
        _sample_row(t0 + 120, 2, 58.0, 14.0, pm=4120, mt=31.7, mic=458, rm=44),
        # Corrupt raw HR spike & out-of-range HRV that must be gated out of detail series
        _sample_row(t0 + 180, 1, 4241.0, 14.5, pm=4110, mt=31.7, mic=458, rm=0),
    ]
    eng.ingest_maint_csv("\n".join(rows))
    # Subsequent storewamhf frames omit mcu_temp and mic_rms and include a stage=15 0.0 HR sample
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "format": "byvasistas",
                "types": [44, 11, 57, 66],
                "dates": [t0 + 240, t0 + 300],
                "vasistas": [
                    [2, 57.0, 14.0, 4130],
                    [15, 0.0, 0.0, 3700],
                ],
            }
        ]
    )
    eng.ingest_event(75, t0 + 300)

    # Even if in-memory last_idle_temp is cleared across reload, latest non-None night sample is recovered
    saved = eng.to_storage_dict()
    saved["last_idle_temp"] = None
    saved["last_idle_mic"] = None
    eng0 = SleepEngine()
    eng0.last_idle_press = 3636
    s0 = eng0.current_snapshot()
    assert s0["bladder_pressure"] == 3636
    assert s0["bladder_pressure_mmhg"] == 36.4
    # A latest idle reading is not a reference for an empty bed: none was ever observed.
    assert s0["idle_baseline_pressure"] is None
    assert s0["hrrr_gain"] is None
    assert s0["hrv_quality_score"] is None

    reloaded = SleepEngine.from_storage_dict(saved)
    snap = reloaded.current_snapshot()
    assert snap["mat_temperature"] == 31.7
    assert snap["mic_sound_level"] == 458
    assert snap["bladder_pressure_mmhg"] == round(snap["bladder_pressure"] / 100.0, 1)
    assert snap["idle_baseline_pressure"] == reloaded.empty_bed_reference()
    assert snap["hrrr_gain"] == 255
    assert snap["hrv_quality_score"] == 80

    detail = reloaded.get_night_detail()
    assert detail is not None
    hr_series = detail["series"]["hr"]
    assert all(v is None or (35.0 <= v <= 150.0) for v in hr_series), hr_series
    assert detail["series"]["hrv_rmssd"][2] is None


def _feed_rows(eng: SleepEngine, rows: list[tuple[int, int]]) -> None:
    """Live rows as (epoch, stage); an occupied minute carries a heart rate, an empty one 0."""
    eng.ingest_storewamhf([{
        "model": 63,
        "types": [44, 11, 57, 66],
        "dates": [t for t, _ in rows],
        "vasistas": [[s, 0.0 if s == 15 else 76.0, 0.0 if s == 15 else 16.0, 7640] for _, s in rows],
    }])


def _light_sleeper() -> tuple[SleepEngine, int]:
    """Firmware >= 111, in bed by event; returns the engine and the epoch of the last occupied row."""
    eng = SleepEngine()
    eng.mat_ends_stay = True
    t0 = 1796700000
    eng.ingest_event(74, t0)
    _feed_rows(eng, [(t0 + 60 * i, 1) for i in range(1, 31)])
    return eng, t0 + 1800


def test_empty_rows_do_not_end_a_stay_the_mat_still_holds() -> None:
    """A sleeper lying lightly reads empty in the stock rows for 27 min; only the mat's event is the exit."""
    eng, last = _light_sleeper()
    _feed_rows(eng, [(last + 60 * i, 15) for i in range(1, 28)])
    assert eng.in_bed is True
    restored = SleepEngine.from_storage_dict(eng.to_storage_dict())  # a restart changes nothing
    _feed_rows(restored, [(last + 28 * 60, 15)])
    assert restored.in_bed is True
    for engine in (eng, restored):
        engine.ingest_event(75, last + 29 * 60)
        assert engine.in_bed is False


def test_empty_rows_end_the_stay_after_an_hour_when_the_exit_event_was_lost() -> None:
    eng, last = _light_sleeper()
    _feed_rows(eng, [(last + 60 * i, 15) for i in range(1, 60)])
    assert eng.in_bed is True
    _feed_rows(eng, [(last + 3600, 15)])
    assert eng.in_bed is False


def _feed_minutes(eng: SleepEngine, rows: list[tuple[int, int, int, int]]) -> None:
    """Live rows as (epoch, stage, pressure, movement)."""
    eng.ingest_storewamhf([{
        "model": 63,
        "types": [44, 11, 66, 206],
        "dates": [t for t, *_ in rows],
        "vasistas": [[s, 0.0 if s == 15 else 76.0, p, m] for _, s, p, m in rows],
    }])


def _firm_mat_sleeper() -> tuple[SleepEngine, int]:
    """Firmware >= 111, in bed by event, lying at 91.2 mmHg; returns the last occupied row too."""
    eng = SleepEngine()
    eng.mat_ends_stay = True
    t0 = 1796700000
    eng.ingest_event(74, t0)
    _feed_minutes(eng, [(t0 + 60 * i, 1, 9120, 3) for i in range(1, 31)])
    return eng, t0 + 1800


def test_a_firm_mat_that_misses_the_exit_is_empty_after_three_still_minutes(monkeypatch) -> None:
    """The mat stays firmer than before the night and sends no exit event (2026-12-23)."""
    settling = [(60, 8440), (120, 8250), (180, 8240), (240, 8240)]
    eng, last = _firm_mat_sleeper()
    _feed_minutes(eng, [(last + dt, 15, p, 0) for dt, p in settling[:3]])
    assert eng.in_bed is True  # the first of the three was still falling
    _feed_minutes(eng, [(last + dt, 15, p, 0) for dt, p in settling[3:]])
    assert eng.in_bed is False

    night = eng._latest_night()
    end = night.end_ts
    eng.ingest_event(75, last + 1800)  # the mat lets go half an hour later: the night does not grow
    assert eng.in_bed is False and night.end_ts == end
    _feed_minutes(eng, [(last + 2400, 0, 11000, 40)])
    assert eng.in_bed is True

    # A stay an older version left stuck is cleared when the stored data loads.
    stuck, last = _firm_mat_sleeper()
    with monkeypatch.context() as patch:
        patch.setattr(SleepEngine, "_rows_show_exit", lambda *_: False)
        _feed_minutes(stuck, [(last + dt, 15, p, 0) for dt, p in settling])
    assert stuck.in_bed is True
    assert SleepEngine.from_storage_dict(stuck.to_storage_dict()).in_bed is False


@pytest.mark.parametrize(
    ("holds_edge", "empty", "lying", "left", "in_bed"),
    [
        (True, 2980, 6632, 3460, True),  # on the edge (2026-12-25, the rows say 0 movement): the mat decides
        (False, 2980, 6632, 3460, False),  # older firmware cannot tell this from an empty mat
        (True, 7450, 9120, 8240, False),  # a mat that stays firm after an exit still needs the rows
    ],
)
def test_still_minutes_with_little_weight_are_left_to_a_mat_that_feels_the_edge(
    holds_edge, empty, lying, left, in_bed
) -> None:
    eng = SleepEngine()
    eng.mat_ends_stay, eng.mat_holds_edge = True, holds_edge
    t0 = 1796700000
    _feed_minutes(eng, [(t0 - 60 * i, 15, empty, 0) for i in range(5, 0, -1)])
    eng.ingest_event(74, t0)
    _feed_minutes(eng, [(t0 + 60 * i, 1, lying, 3) for i in range(1, 31)])
    assert eng.stay_empty_press == empty
    eng = SleepEngine.from_storage_dict(eng.to_storage_dict())
    _feed_minutes(eng, [(t0 + 1800 + 60 * i, 15, left, 0) for i in range(1, 6)])
    assert eng.in_bed is in_bed


@pytest.mark.parametrize(
    "rows",
    [
        [(7640, 1), (7640, 1), (7640, 1), (7640, 1), (7640, 0)],  # lying lightly, moving a little
        [(8900, 0), (8900, 0), (8900, 0), (8900, 0), (8900, 0)],  # hardly any weight gone
        [(8500, 0), (8420, 0), (8340, 0), (8260, 0), (8180, 0)],  # weight still shifting
    ],
)
def test_empty_minutes_that_do_not_show_an_exit_keep_the_stay(rows: list[tuple[int, int]]) -> None:
    eng, last = _firm_mat_sleeper()
    _feed_minutes(eng, [(last + 60 * i, 15, p, m) for i, (p, m) in enumerate(rows, 1)])
    assert eng.in_bed is True


def test_late_occupied_rows_after_the_exit_event_do_not_hold_the_bed() -> None:
    """The stock rows lag the mat's exit by a minute or two; the next empty row must clear that."""
    exit_event = lambda e, last: e.ingest_event(75, last + 30)  # noqa: E731
    late_rows = lambda e, last: _feed_rows(e, [(last + 60, 1), (last + 120, 1)])  # noqa: E731
    for order in ((exit_event, late_rows), (late_rows, exit_event)):
        eng, last = _light_sleeper()
        for step in order:
            step(eng, last)
        _feed_rows(eng, [(last + 180, 15)])
        assert eng.in_bed is False
    # The empty rows came in the same batch, before the delayed event.
    eng, last = _light_sleeper()
    late_rows(eng, last)
    _feed_rows(eng, [(last + 180, 15), (last + 240, 15)])
    assert eng.in_bed is True
    exit_event(eng, last)
    assert eng.in_bed is False
    _feed_rows(eng, [(last + 150, 1)])  # a row older than the empty ones does not reopen the stay
    assert eng.in_bed is False


def test_a_new_entry_after_a_lost_exit_starts_awake() -> None:
    """The exit event is lost, the sleeper is back 20 min later: last stay's sleep does not carry over."""
    eng, last = _light_sleeper()
    eng.set_sleep_push_supported(True)
    eng.ingest_event(76, last - 1200)
    eng.tick(last)
    assert eng.current_snapshot()["asleep"] is True
    _feed_rows(eng, [(last + 60 * i, 15) for i in range(1, 20)])
    back = last + 1200
    eng.ingest_event(74, back)
    assert eng.in_bed is True and eng.bed_entry_ts == back
    assert eng.current_snapshot()["asleep"] is False
    eng.ingest_event(74, back)  # the same event delivered twice is not another entry
    assert eng.in_bed is True and eng.bed_entry_ts == back


def test_heart_rate_counts_at_every_amplifier_step() -> None:
    """Gain 0 is the strongest signal, not a missing one; only a rate of 0 means no reading."""
    t0 = 1796700000
    rows = [(t0, 72.0, 0), (t0 + 60, 74.0, 1), (t0 + 120, 76.0, 2), (t0 + 180, 78.0, 255), (t0 + 240, 0.0, 0)]
    night = NightSession(night_id="n", start_ts=t0, end_ts=t0 + 300)
    night.samples = {t: MinuteSample(t=t, stage=1, hr=hr, rr=hr / 5, hrrr_gain=g) for t, hr, g in rows}
    cover = vitals_coverage(list(night.samples.values()))
    assert (cover["hr_valid_min"], cover["rr_valid_min"], cover["asleep_min"]) == (4, 4, 5)


def test_storewamhf_stage15_clears_in_bed_no_idle_creep_and_no_stale_live_hr() -> None:
    """stage=15 after occupied epoch clears in_bed, stops end_ts creep, and hides stale HR while in_bed."""
    eng = SleepEngine()
    t0 = 1796700000
    eng.ingest_event(74, t0)
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "types": [44, 11, 57, 66],
                "dates": [t0 + 60, t0 + 120],
                "vasistas": [
                    [0, 61.0, 19.5, 7300],
                    [15, 0.0, 0.0, 7270],
                ],
            }
        ]
    )
    # Transitioning from stage=0 to stage=15 in storewamhf clears in_bed immediately.
    assert eng.in_bed is False
    snap_away = eng.current_snapshot()
    assert snap_away["in_bed"] is False
    assert snap_away["sleep_stage"] == "not_in_bed"

    # Empty stage=15 rows arriving 10-60 minutes later must NOT keep extending the old night's end_ts.
    old_night = eng._latest_night()
    assert old_night is not None
    old_end = old_night.end_ts
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "types": [44, 11, 57, 66],
                "dates": [t0 + 600, t0 + 1800, t0 + 3600],
                "vasistas": [
                    [15, 0.0, 0.0, 7270],
                    [15, 0.0, 0.0, 7271],
                    [15, 0.0, 0.0, 7269],
                ],
            }
        ]
    )
    assert old_night.end_ts == old_end
    assert (t0 + 3600) not in old_night.samples

    # When a brand-new in_bed event fires later, live heart_rate/respiratory_rate must NOT leak old avg_hr.
    t_new = t0 + 3700
    eng.ingest_event(74, t_new)
    assert eng.in_bed is True
    # An early warm-up stage=15 row 60s after in_bed must NOT falsely clear in_bed.
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "types": [44, 11, 57, 66],
                "dates": [t_new + 60],
                "vasistas": [[15, 0.0, 0.0, 8020]],
            }
        ]
    )
    assert eng.in_bed is True
    snap_new = eng.current_snapshot()
    assert snap_new["heart_rate"] is None
    assert snap_new["respiratory_rate"] is None


def test_maint_type1_summary_metrics_and_ahi_sentinel_scaling() -> None:
    """maint type=1 JSON in activity_summary drives AHI, HRV delta, snoring, and -1 sentinels cleanly."""
    eng = SleepEngine()
    t0 = 1796707200
    # 70 minutes of sleep with per-minute raw s.ahi in 1/60-event units (sum=210 over 4200s -> 3.00/hr)
    rows = [HEADER]
    for i in range(70):
        rows.append(
            _sample_row(t0 + i * 60, 1, 65.0, 16.0, pm=8000, ahi=3, hq=0, rm=0)
        )
    eng.ingest_maint_csv("\n".join(rows))
    snap_before = eng.current_snapshot()
    # Fallback asleep AHI uses 1/60th scaling: (210 * 60) / 4200 == 3.0
    assert snap_before["apnea_hypopnea_index"] == 3.0

    # Firmware maint type=1 JSON summary arrives with valid AHI, HRV rebound, and completed=1
    eng.ingest_maint_summary(
        json.dumps(
            {
                "apnea_hypopnea_index": 4.98,
                "breathing_event_probability": 9,
                "rmssd_start_avg": 24,
                "rmssd_end_avg": 43,
                "mvt_score_avg": 2,
                "snoring": 600,
                "wakeupcount": 2,
                "completed": 1,
                "in_progress": 0,
            }
        )
    )
    snap_after = eng.current_snapshot()
    assert snap_after["apnea_hypopnea_index"] == 4.98
    assert snap_after["breathing_disturbances"] == 9
    assert snap_after["hrv_recovery_delta"] == 19.0
    assert snap_after["snoring_minutes"] == 10.0
    assert snap_after["wakeup_count"] == 2
    assert eng._latest_night().completed is True
    assert eng._latest_night().in_progress is False

    # Firmware -1.0 AHI / -1 breathing_prob sentinels must clear to None, never fall back to raw sum
    eng.ingest_maint_summary(
        json.dumps({"apnea_hypopnea_index": -1.0, "breathing_event_probability": -1})
    )
    snap_sentinel = eng.current_snapshot()
    assert snap_sentinel["apnea_hypopnea_index"] is None
    assert snap_sentinel["breathing_disturbances"] is None


def test_stale_activity_update_cannot_stretch_night_across_days_and_reconcile_heals() -> None:
    """Reused activity_id updates and detached brief blips must not stretch a night into the next day."""
    eng = SleepEngine()
    # Night 1: Dec 6 11:58 PM -> Dec 7 05:57 AM (360 min sleep)
    t_night1 = 1796619480  # 2026-12-06 23:58 EST
    rows = [HEADER]
    for i in range(360):
        rows.append(_sample_row(t_night1 + i * 60, 1 if i % 4 else 2, 65.0, 15.0, pm=8000))
    eng.ingest_maint_csv("\n".join(rows))

    # Attach activity_id 42 to Night 1
    aid = eng.ingest_activity(
        "store",
        {"startdate": t_night1, "enddate": t_night1 + 360 * 60, "completed": 1},
        activity_id=42,
    )
    assert aid == 42
    n1_id = eng._ordered_night_ids()[0]

    # Night 2 starts 24h later (Dec 8 00:00 AM -> 05:00 AM)
    t_night2 = t_night1 + 24 * 3600
    rows2 = [HEADER]
    for i in range(300):
        rows2.append(_sample_row(t_night2 + i * 60, 1, 68.0, 16.0, pm=8000))
    eng.ingest_maint_csv("\n".join(rows2))
    assert len(eng.nights) == 2

    # Firmware sends a stale activity update reusing activity_id=42 with enddate inside Night 2!
    eng.ingest_activity(
        "update",
        {"startdate": t_night1, "enddate": t_night2 + 290 * 60, "completed": 1},
        activity_id=42,
    )
    # Night 1 must NOT be stretched into Night 2!
    n1 = eng.nights[n1_id]
    assert n1.end_ts < t_night2

    # Simulate loading a previously-corrupted 33h completed night (with brief detached
    # leading/trailing daytime sitting blips) + stale in_progress night from storage
    from custom_components.openthings.sleep_engine import MinuteSample

    for i in range(5):
        t_lead = t_night1 - 10800 + i * 60
        t_trail = t_night1 + 360 * 60 + 21600 + i * 60
        eng.nights[n1_id].samples[t_lead] = MinuteSample(t=t_lead, stage=0)
        eng.nights[n1_id].samples[t_trail] = MinuteSample(t=t_trail, stage=0)
    raw = eng.to_storage_dict()
    raw["in_bed"] = False
    raw["last_idle_ts"] = t_night2 + 300 * 60 + 7200  # 2h after Night 2 ended
    raw["nights"][0]["start_ts"] = t_night1 - 14400
    raw["nights"][0]["end_ts"] = t_night2 + 18000  # corrupted 33h stretch!
    raw["nights"][0]["completed"] = True
    raw["nights"][1]["in_progress"] = True
    raw["nights"][1]["completed"] = False

    healed = SleepEngine.from_storage_dict(raw)
    ids = healed._ordered_night_ids()
    h1, h2 = healed.nights[ids[0]], healed.nights[ids[1]]
    # Night 1 healed: detached 5-min blips removed, end_ts clamped to real wake time, efficiency realistic (>80%)
    assert h1.start_ts == t_night1
    assert h1.end_ts == t_night1 + 359 * 60
    assert h1.withings_score["metrics"]["efficiency"] >= 80.0
    # Night 2 auto-finalized since mat has been empty > 45 min
    assert h2.in_progress is False
    assert h2.completed is True


def test_persistent_sleep_onset_ignores_presleep_projector_and_activity_flickers() -> None:
    """Brief Light flickers during pre-sleep TV/activity must not trigger premature sleep onset."""
    from custom_components.openthings.sleep_engine import MinuteSample, NightSession

    eng = SleepEngine()
    t0 = 1796791500  # 11:45 PM
    samples: dict[int, MinuteSample] = {}

    def add_run(start_min: int, length: int, stage: int, mvt: int = 2, hr: float = 68.0) -> None:
        for i in range(length):
            ts = t0 + (start_min + i) * 60
            samples[ts] = MinuteSample(
                t=ts, stage=stage, hr=hr, hr_filtered=hr, rr=16.0, rr_filtered=16.0,
                hrrr_gain=120, press_mean=7500, mvt_score=mvt,
            )

    # 98 min pre-sleep: 43m awake (projector), 2m light flicker, 8m awake, 8m light flicker,
    # 10m awake (high mvt), 3m light flicker, 24m awake (high mvt/HR)
    add_run(0, 43, 0, mvt=3, hr=65.0)
    add_run(43, 2, 1, mvt=1, hr=68.0)
    add_run(45, 8, 0, mvt=25, hr=70.0)
    add_run(53, 8, 1, mvt=2, hr=74.0)
    add_run(61, 10, 0, mvt=55, hr=78.0)
    add_run(71, 3, 1, mvt=2, hr=79.0)
    add_run(74, 24, 0, mvt=60, hr=82.0)
    # Actual sustained sleep starting at minute 98 (1:23 AM): 360 min asleep + 15 min mid-sleep awake
    add_run(98, 180, 2, mvt=1, hr=68.0)
    add_run(278, 15, 0, mvt=10, hr=66.0)
    add_run(293, 180, 1, mvt=1, hr=64.0)

    night = NightSession(
        night_id="2026-12-08_2345",
        start_ts=t0,
        end_ts=t0 + 472 * 60,
        in_progress=False,
        completed=True,
        samples=samples,
        activity_summary={
            "awake": 100 * 60,
            "sleep_light": 193 * 60,
            "sleep_deep": 180 * 60,
            "wakeupcount": 6,
            "durationtosleep": 43 * 60,
        },
    )
    eng.nights[night.night_id] = night
    eng._recompute_night(night)

    m = night.withings_score["metrics"]
    assert m["sleep_start_ts"] == t0 + 98 * 60
    assert m["sleep_end_ts"] == t0 + 472 * 60
    assert m["pre_sleep_s"] == 98 * 60
    assert m["pre_sleep_active"] is True
    # Pre-sleep flickers (2+8+3=13m) must NOT count as sleep or mid-sleep wakeups!
    assert m["total_sleep_s"] == 360 * 60
    assert m["wakeup_count"] == 1
    assert m["waso_s"] == 15 * 60
    # Active sleep-window efficiency = 360 / 375 = 96% (not dragged down by 98m movie time)
    assert m["efficiency"] >= 95.0
    # Interruptions pillar is realistic (not crushed to 0 by pre-sleep awake time)
    assert night.withings_score["pillars"]["interruptions"] >= 80.0
    # Hypnogram detail reclassifies pre-sleep flickers as Awake (0)
    det = eng.get_night_detail(night.night_id)
    assert det is not None
    assert det["sleep_start_ts"] == t0 + 98 * 60
    for idx in range(98):
        assert det["series"]["stage"][idx] == 0


def test_presnack_restless_try_resets_onset_and_daytime_exit_never_stretches_night() -> None:
    """Short Light-only restless try before a >=20m out-of-bed break resets onset; daytime exit never stretches old night."""
    from custom_components.openthings.sleep_engine import MinuteSample, NightSession

    eng = SleepEngine()
    t0 = 1796800000
    samples: dict[int, MinuteSample] = {}

    def add_run(start_min: int, length: int, stage: int, mvt: int = 2) -> None:
        for i in range(length):
            ts = t0 + (start_min + i) * 60
            samples[ts] = MinuteSample(
                t=ts, stage=stage, hr=72.0 if stage != 15 else None,
                hr_filtered=72.0 if stage != 15 else None,
                rr=16.0 if stage != 15 else None,
                rr_filtered=16.0 if stage != 15 else None,
                hrrr_gain=120 if stage != 15 else None,
                press_mean=7500 if stage != 15 else 4500,
                mvt_score=mvt,
            )

    # 10m awake, then 19m restless Light-only try (mvt=90), then 35m out-of-bed snack break (15-min EMP + 20m gap),
    # then 10m awake, then 180m real sustained sleep (starting at minute 74)
    add_run(0, 10, 0, mvt=5)
    add_run(10, 19, 1, mvt=90)
    add_run(29, 5, 15, mvt=0)
    # 30-min missing-sample hole from min 34 -> min 64
    add_run(64, 10, 0, mvt=4)
    add_run(74, 180, 2, mvt=1)

    night = NightSession(
        night_id="2026-12-10_0000",
        start_ts=t0,
        end_ts=t0 + 253 * 60,
        in_progress=False,
        completed=False,
        samples=samples,
    )
    eng.nights[night.night_id] = night
    eng._recompute_night(night)

    m = night.withings_score["metrics"]
    assert m["sleep_start_ts"] == t0 + 74 * 60
    assert m["total_sleep_s"] == 180 * 60

    # Daytime mat handling (EVENT_OUT_OF_BED 12 hours later) must NOT stretch end_ts!
    orig_end = night.end_ts
    eng.ingest_event(75, orig_end + 12 * 3600)
    assert night.end_ts == orig_end


def test_zero_sleep_awake_sitdown_filtered_and_pruned() -> None:
    """Completed 0-minute awake-only sit-downs are excluded from history and pruned,
    while an active live in-bed awake session remains visible."""
    from custom_components.openthings.sleep_engine import MinuteSample, NightSession

    eng = SleepEngine()
    base = 1796870000

    # Real completed sleep night
    sleep_samples = {
        base + i * 60: MinuteSample(t=base + i * 60, stage=2 if i >= 5 else 0, hr=56.0, rr=14.0, hrrr_gain=0)
        for i in range(60)
    }
    real_night = NightSession(
        night_id="2026-12-10_2338",
        start_ts=base,
        end_ts=base + 59 * 60,
        in_progress=False,
        completed=True,
        samples=sleep_samples,
    )
    eng.nights[real_night.night_id] = real_night
    eng._recompute_night(real_night)

    # Active live in-bed awake sit-down (no sleep yet, user currently in bed)
    sit_start = base + 8 * 3600
    sit_samples = {
        sit_start + i * 60: MinuteSample(t=sit_start + i * 60, stage=0, hr=72.0, rr=16.0, hrrr_gain=0)
        for i in range(20)
    }
    sit_night = NightSession(
        night_id="2026-12-11_0738",
        start_ts=sit_start,
        end_ts=sit_start + 19 * 60,
        in_progress=True,
        completed=False,
        samples=sit_samples,
    )
    eng.nights[sit_night.night_id] = sit_night
    eng._active_night_id = sit_night.night_id
    eng.in_bed = True
    eng.last_presence_ts = sit_night.end_ts
    eng._recompute_night(sit_night)

    # While actively in bed, live awake session stays visible
    assert eng._latest_night().night_id == sit_night.night_id
    live_ids = [item["night_id"] for item in eng.get_overview(nights=14)["nights"]]
    assert sit_night.night_id in live_ids
    assert real_night.night_id in live_ids

    # User gets out of bed: _latest_night() immediately falls back to real sleep night
    eng.in_bed = False
    eng.last_presence_ts = sit_night.end_ts + 60
    assert eng._latest_night().night_id == real_night.night_id
    out_ids = [item["night_id"] for item in eng.get_overview(nights=14)["nights"]]
    assert out_ids == [real_night.night_id]

    # Once idle passes the gap, _finalize_stale_nights prunes the 0-sleep sit-down
    eng._finalize_stale_nights(sit_night.end_ts + 3600)
    assert sit_night.night_id not in eng.nights
    assert real_night.night_id in eng.nights

    # Reloading storage containing a completed 0-sleep sit-down also prunes it
    stale_sit = NightSession(
        night_id="2026-12-09_1921",
        start_ts=base - 24 * 3600,
        end_ts=base - 24 * 3600 + 600,
        in_progress=False,
        completed=True,
        samples={
            base - 24 * 3600 + i * 60: MinuteSample(
                t=base - 24 * 3600 + i * 60, stage=0, hr=75.0, rr=17.0, hrrr_gain=0
            )
            for i in range(6)
        },
    )
    eng.nights[stale_sit.night_id] = stale_sit
    reloaded = SleepEngine.from_storage_dict(eng.to_storage_dict())
    assert stale_sit.night_id not in reloaded.nights
    assert list(reloaded.nights.keys()) == [real_night.night_id]


def test_overnight_split_merges_and_preserves_afternoon_naps() -> None:
    """Overnight sleep halves separated by <= 3h merge into one night, while afternoon naps (> 3h) stay separate."""
    from custom_components.openthings.sleep_engine import MinuteSample, NightSession

    eng = SleepEngine()
    t0 = 1796963880  # main sleep start

    # Part 1: 10m awake + 300m sleep (with stale single-part activity_summary)
    part1_samples = {
        t0 + i * 60: MinuteSample(
            t=t0 + i * 60,
            stage=0 if i < 10 else (2 if i < 110 else 1),
            hr=58.0,
            rr=14.0,
            hrrr_gain=100,
        )
        for i in range(310)
    }
    part1 = NightSession(
        night_id="2026-12-10_2338",
        start_ts=t0,
        end_ts=t0 + 309 * 60,
        in_progress=False,
        completed=True,
        samples=part1_samples,
        activity_summary={"sleep_light": 12000, "sleep_deep": 6000, "sleep_rem": 0, "awake": 600},
    )

    # Part 2: 2h 14m gap later, 10m awake + 46m sleep
    t2 = t0 + (309 + 134) * 60
    part2_samples = {
        t2 + i * 60: MinuteSample(
            t=t2 + i * 60,
            stage=0 if i < 10 else 1,
            hr=60.0,
            rr=14.5,
            hrrr_gain=100,
        )
        for i in range(56)
    }
    part2 = NightSession(
        night_id="2026-12-11_0730",
        start_ts=t2,
        end_ts=t2 + 55 * 60,
        in_progress=False,
        completed=False,
        samples=part2_samples,
    )

    # Afternoon nap 6 hours after part 2 ends (must stay separate)
    t3 = part2.end_ts + 6 * 3600
    nap_samples = {
        t3 + i * 60: MinuteSample(t=t3 + i * 60, stage=1, hr=62.0, rr=15.0, hrrr_gain=100)
        for i in range(40)
    }
    nap = NightSession(
        night_id="2026-12-11_1435",
        start_ts=t3,
        end_ts=t3 + 39 * 60,
        in_progress=False,
        completed=True,
        samples=nap_samples,
    )

    eng.nights[part1.night_id] = part1
    eng.nights[part2.night_id] = part2
    eng.nights[nap.night_id] = nap

    reloaded = SleepEngine.from_storage_dict(eng.to_storage_dict())
    ids = reloaded._ordered_sleep_history_ids()
    assert ids == ["2026-12-10_2338", "2026-12-11_1435"]

    merged = reloaded.nights["2026-12-10_2338"]
    m = merged.withings_score["metrics"]
    assert m["total_sleep_s"] == 346 * 60
    assert merged.end_ts == part2.end_ts
    assert merged.completed is True
    assert m["efficiency"] >= 85.0

    # A delayed firmware activity update covering only the 46m morning chunk must NOT overwrite the merged 346m total
    reloaded.ingest_activity(
        "update",
        {
            "activityid": merged.activity_id or 42,
            "startdate": t2,
            "enddate": part2.end_ts,
            "sleep_light": 2760,
            "sleep_deep": 0,
            "sleep_rem": 0,
            "awake": 600,
            "completed": 1,
        },
        activity_id=merged.activity_id or 42,
    )
    assert reloaded.nights["2026-12-10_2338"].withings_score["metrics"]["total_sleep_s"] == 346 * 60

    # Even if a partial summary was already stored on disk before this fix, loading heals it from samples
    reloaded.nights["2026-12-10_2338"].activity_summary.update(
        {"sleep_light": 2760, "sleep_deep": 0, "sleep_rem": 0, "awake": 600}
    )
    healed = SleepEngine.from_storage_dict(reloaded.to_storage_dict())
    hm = healed.nights["2026-12-10_2338"].withings_score["metrics"]
    assert hm["total_sleep_s"] == 346 * 60
    assert hm["efficiency"] >= 85.0










def test_live_only_minutes_are_pending_not_valid_until_the_csv_arrives() -> None:
    """B6: coverage counts only CSV-delivered minutes."""
    eng = SleepEngine()
    base = 1797100000
    # 100 asleep minutes reach the hub live; heart rate reads 60 in all of them.
    _rows(eng, [(base + i * 60, 1, 60.0, 14.0, 4000) for i in range(100)])
    detail = eng.get_night_detail()
    cov = detail["vitals_coverage"]
    assert cov["asleep_min"] == 100 and cov["pending_min"] == 100 and cov["confirmed_min"] == 0
    assert cov["hr_valid_pct"] is None  # nothing confirmed yet, not "100 %"
    assert detail["series"]["pending"] == [1] * 100
    # The values are on the card and in the live heart rate all the same.
    assert detail["series"]["hr"][-1] == 60.0
    assert eng.current_snapshot()["heart_rate"] == 60.0

    # The CSV covers the first 60 minutes; 15 of them have no reading (rates of 0).
    rows = [
        _sample_row(base + i * 60, 1, *((0.0, 0.0) if 10 <= i < 25 else (60.0, 14.0)), g=0)
        for i in range(60)
    ]
    eng.ingest_maint_csv(HEADER + "\n" + "\n".join(rows))
    detail = eng.get_night_detail()
    cov = detail["vitals_coverage"]
    assert (cov["confirmed_min"], cov["pending_min"]) == (60, 40)
    assert (cov["hr_valid_min"], cov["hr_valid_pct"]) == (45, 75.0)
    assert (cov["rr_valid_min"], cov["rr_valid_pct"]) == (45, 75.0)
    assert detail["series"]["pending"] == [0] * 60 + [1] * 40
    assert detail["series"]["hr"][12] is None  # judged invalid by the CSV
    assert detail["series"]["hr"][-1] == 60.0  # the tail is still shown

    # The flag survives a restart, and the next CSV settles the tail.
    again = SleepEngine.from_storage_dict(eng.to_storage_dict())
    assert again.get_night_detail()["vitals_coverage"]["pending_min"] == 40
    rest = [_sample_row(base + i * 60, 1, 60.0, 14.0) for i in range(60, 100)]
    again.ingest_maint_csv(HEADER + "\n" + "\n".join(rest))
    cov = again.get_night_detail()["vitals_coverage"]
    assert (cov["pending_min"], cov["confirmed_min"], cov["hr_valid_pct"]) == (0, 100, 85.0)


def _csv_run(start: int, stages: list[int]) -> list[str]:
    """One CSV row per minute; stage 15 is an empty bed."""
    return [
        _sample_row(start + i * 60, st, 0.0 if st == 15 else 58.0, 0.0 if st == 15 else 14.0)
        for i, st in enumerate(stages)
    ]


def _feed(eng: SleepEngine, rows: list[str], batch: int = 30) -> None:
    """Upload rows the way a mat in bed does: a batch of minutes every half hour."""
    for i in range(0, len(rows), batch):
        eng.ingest_maint_csv(HEADER + "\n" + "\n".join(rows[i : i + batch]))


def _morning_nap_rows(start: int, break_min: int, nap_sleep_min: int) -> tuple[list[str], int, int]:
    """A 7 h night (10 awake, 5 h 50 sleep, awake 20), an empty bed, then a nap.

    Returns the rows, the start of the break and the start of the nap.
    """
    night = [0] * 10 + [1] * 200 + [2] * 90 + [3] * 60 + [0] * 20
    nap = [0] * 5 + [1] * nap_sleep_min + [0] * 5 + [15] * 6
    rows = _csv_run(start, night)
    break_ts = start + len(night) * 60
    rows += _csv_run(break_ts, [15] * break_min)
    nap_ts = break_ts + break_min * 60
    rows += _csv_run(nap_ts, nap)
    return rows, break_ts, nap_ts


def _sleep_min(night) -> int:
    return sum(1 for s in night.samples.values() if s.stage in (1, 2, 3))


def test_nap_after_a_short_break_is_its_own_session_and_not_last_night() -> None:
    """B21: out of bed 37 min after the morning wake, then a nap: not part of the night."""
    eng = SleepEngine()
    start = 1797000000
    rows, break_ts, nap_ts = _morning_nap_rows(start, 37, 118)
    _feed(eng, rows)

    ids = eng._ordered_night_ids()
    assert len(ids) == 2
    night, nap = eng.nights[ids[0]], eng.nights[ids[1]]
    assert _sleep_min(night) == 350 and _sleep_min(nap) == 118
    assert night.end_ts < break_ts and nap.start_ts >= nap_ts - 300
    assert night.completed and not night.in_progress
    # Last night's totals and score are the night's, not the nap's.
    assert eng._latest_night() is night
    # The newest history night is the nap; the card's Last Night follows the main night.
    assert eng.history_ids()[-1] == nap.night_id and eng.main_night_id() == night.night_id
    assert eng.current_snapshot()["sleep_score"] == night.withings_score["score"]
    assert night.withings_score["metrics"]["total_sleep_s"] == 350 * 60
    # Stored and loaded again, the sessions stay as they are.
    again = SleepEngine.from_storage_dict(eng.to_storage_dict())
    assert [_sleep_min(again.nights[i]) for i in again._ordered_night_ids()] == [350, 118]
    assert again._latest_night() is again.nights[again._ordered_night_ids()[0]]


def test_a_night_stored_with_its_nap_merged_is_repaired_on_load() -> None:
    eng = SleepEngine()
    start = 1797000000
    rows, _, _ = _morning_nap_rows(start, 37, 118)
    eng.ingest_maint_csv(HEADER + "\n" + "\n".join(rows))
    stored = eng.to_storage_dict()
    # Rebuild the old state: one night holding every minute.
    first, second = stored["nights"]
    merged = SleepEngine()
    merged.nights.clear()
    from custom_components.openthings.sleep_engine import NightSession

    night = NightSession.from_dict(first)
    night.samples.update(NightSession.from_dict(second).samples)
    night.end_ts = max(night.samples)
    merged.nights[night.night_id] = night
    assert len(merged.nights) == 1 and _sleep_min(night) == 468

    healed = SleepEngine.from_storage_dict(merged.to_storage_dict())
    assert [_sleep_min(healed.nights[i]) for i in healed._ordered_night_ids()] == [350, 118]


def test_breaks_that_are_not_a_nap_leave_the_night_whole() -> None:
    start = 1797000000
    # Under 30 min out of bed: a trip, not the morning wake.
    eng = SleepEngine()
    rows, _, _ = _morning_nap_rows(start, 25, 118)
    _feed(eng, rows)
    assert len(eng._ordered_night_ids()) == 1

    # A few minutes on the mat after getting up is not a nap.
    eng = SleepEngine()
    rows, _, _ = _morning_nap_rows(start, 37, 10)
    _feed(eng, rows)
    assert len(eng._ordered_night_ids()) == 1

    # A 40 min break in the small hours of a short stay stays inside the night.
    eng = SleepEngine()
    first = _csv_run(start, [0] * 5 + [1] * 200 + [2] * 40 + [0] * 5)
    gap = _csv_run(start + 250 * 60, [15] * 40)
    second = _csv_run(start + 290 * 60, [0] * 5 + [1] * 150 + [0] * 5)
    _feed(eng, first + gap + second)
    ids = eng._ordered_night_ids()
    assert len(ids) == 1
    assert _sleep_min(eng.nights[ids[0]]) == 390


def test_nap_in_progress_becomes_the_live_session() -> None:
    """The nap is split off as soon as it holds sleep, and then it is what is live."""
    from custom_components.openthings.sleep_engine import EVENT_IN_BED

    eng = SleepEngine()
    start = 1797000000
    rows, break_ts, nap_ts = _morning_nap_rows(start, 37, 118)
    night_rows = rows[: 380 + 37]
    _feed(eng, night_rows)
    assert len(eng._ordered_night_ids()) == 1
    eng.ingest_event(EVENT_IN_BED, nap_ts + 10)
    assert eng.in_bed
    nap_rows = rows[380 + 37 :]
    _feed(eng, nap_rows[:40])
    ids = eng._ordered_night_ids()
    assert len(ids) == 2
    assert eng._active_night_id == ids[1]
    assert eng._latest_night() is eng.nights[ids[1]]
    assert eng.nights[ids[1]].in_progress and eng.nights[ids[0]].completed
    # The rest of the nap lands in the nap, not in the night.
    _feed(eng, nap_rows[40:])
    assert [_sleep_min(eng.nights[i]) for i in eng._ordered_night_ids()] == [350, 118]


def _rows(eng: SleepEngine, rows: list[tuple[int, int, float, float, int]]) -> None:
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "types": [44, 11, 57, 66],
                "dates": [r[0] for r in rows],
                "vasistas": [[r[1], r[2], r[3], r[4]] for r in rows],
            }
        ]
    )


def test_back_into_bed_after_a_long_break_is_not_ended_by_lagging_empty_rows() -> None:
    """Timings of a real morning: out of bed for 21 min, back in, then the mat uploads the
    first minutes after getting back in as empty (its own presence agrees about 2 min after
    the fast in-bed event). Those rows used to end the new stay 3 min after getting back in."""
    eng = SleepEngine()
    entry = 1797690644 - 7 * 3600  # 02:30:44, the night starts
    eng.ingest_event(74, entry)
    occupied_end = 1797689340  # 09:09:00, last occupied minute
    _rows(eng, [(t, 1, 60.0, 15.0, 6880) for t in range(occupied_end - 600, occupied_end + 1, 60)])
    eng.ingest_event(75, 1797689376)  # out of bed 09:09:36
    _rows(eng, [(t, 15, 0.0, 0.0, 3010) for t in range(1797689400, 1797689640 + 1, 60)])
    assert eng.in_bed is False

    back_in = 1797690644  # 09:30:44, back into bed (more than 5 min after the last occupied row)
    eng.ingest_event(74, back_in)
    assert eng.in_bed is True
    night = eng._latest_night()
    # Minutes 09:31 and 09:32 still read empty, uploaded at the next sync.
    _rows(eng, [(1797690660, 15, 0.0, 0.0, 6890), (1797690720, 15, 0.0, 0.0, 6895)])
    assert eng.in_bed is True
    assert eng._latest_night() is night  # the same night goes on
    _rows(eng, [(1797690780, 1, 61.0, 16.0, 6900)])
    assert eng.in_bed is True


def test_empty_rows_still_end_a_stay_when_the_out_of_bed_event_is_lost() -> None:
    eng = SleepEngine()
    t0 = 1797660000
    eng.ingest_event(74, t0)
    _rows(eng, [(t0 + 60 * i, 1, 60.0, 15.0, 7000) for i in range(1, 30)])
    back_in = t0 + 3600
    eng.ingest_event(74, back_in)  # repeated in-bed event, no out-of-bed in between
    # No occupied row after the event and no out-of-bed event: empty rows end the stay once
    # they are past the grace period, not before.
    _rows(eng, [(back_in + 120, 15, 0.0, 0.0, 3000)])
    assert eng.in_bed is True
    _rows(eng, [(back_in + 360, 15, 0.0, 0.0, 3000)])
    assert eng.in_bed is False


def _push_engine_asleep(t0: int) -> SleepEngine:
    """A mat on firmware with the sleep push, one hour into a night, confirmed asleep."""
    from custom_components.openthings.const import ASLEEP_CONFIRM_S

    eng = SleepEngine()
    eng.set_sleep_push_supported(True)
    eng.ingest_event(74, t0)
    eng.ingest_sleep_event(True, t0 + 600)
    _rows(eng, [(t0 + 60 * i, 2, 58.0, 14.0, 7000) for i in range(2, 61)])
    eng.tick(t0 + 600 + ASLEEP_CONFIRM_S + 5)
    assert eng.asleep_latch is True and eng.push_asleep is True
    return eng


def test_sample_rows_that_start_a_new_stay_forget_the_earlier_asleep_state() -> None:
    t0 = 1797600000
    eng = _push_engine_asleep(t0)
    exit_ts = t0 + 3700
    # The out-of-bed event is lost: the rows show an empty bed, then someone back, awake.
    _rows(eng, [(exit_ts + 60 * i, 15, 0.0, 0.0, 3000) for i in range(0, 5)])
    assert eng.in_bed is False
    back = exit_ts + 1800
    _rows(eng, [(back + 60 * i, 0, 62.0, 16.0, 7000) for i in range(0, 3)])
    assert eng.in_bed is True
    assert (eng.push_asleep, eng.asleep_latch) == (None, False)
    snap = eng.current_snapshot()
    assert snap["asleep"] is False and snap["likely_asleep"] is False


def test_a_completed_activity_ends_the_stay_and_its_asleep_state() -> None:
    t0 = 1797600000
    eng = _push_engine_asleep(t0)
    eng.ingest_activity(
        "update",
        {"startdate": t0, "enddate": t0 + 3700, "completed": 1},
        activity_id=7,
    )
    assert eng.in_bed is False
    assert (eng.push_asleep, eng.asleep_latch) == (None, False)


def test_lost_push_is_not_healed_from_rows_of_the_settling_minutes() -> None:
    from custom_components.openthings.const import BED_ENTRY_SETTLE_S

    t0 = 1797600000
    eng = SleepEngine()
    eng.set_sleep_push_supported(True)
    eng.ingest_event(74, t0)
    # A sleep stage in the minute after getting in is the mat's false start, not sleep.
    _rows(eng, [(t0 + 60, 2, 58.0, 14.0, 7000)])
    eng.tick(t0 + 90)
    assert eng.push_asleep is None
    # A sleep stage after the settling period still heals a push the hub missed.
    _rows(eng, [(t0 + BED_ENTRY_SETTLE_S + 120, 2, 58.0, 14.0, 7000)])
    eng.tick(t0 + BED_ENTRY_SETTLE_S + 150)
    assert eng.push_asleep is True


def _night_with_samples(eng: SleepEngine, start: int, minutes: int) -> str:
    eng.ingest_maint_csv(HEADER + "\n" + "\n".join(_csv_run(start, [1] * minutes)))
    return eng._ordered_night_ids()[-1]


def test_overwrite_import_keeps_everything_when_it_meets_the_active_night() -> None:
    from custom_components.openthings.sleep_engine import NightSession

    t0 = 1797600000
    eng = SleepEngine()
    done = _night_with_samples(eng, t0, 120)
    eng.nights[done].completed, eng.nights[done].in_progress = True, False
    eng.ingest_event(74, t0 + 6 * 3600)
    _feed(eng, _csv_run(t0 + 6 * 3600, [1] * 30))
    assert eng.in_bed and eng._active_night_id != done
    # One imported night that reaches both the completed night and the active one.
    src = NightSession(night_id="imp", start_ts=t0 + 60, end_ts=t0 + 6 * 3600 + 1800)
    assert eng.merge_imported_nights([src], overwrite_existing=True) == 0
    assert done in eng.nights and eng._active_night_id in eng.nights


def test_a_row_older_than_every_kept_night_is_dropped_not_a_crash() -> None:
    from custom_components.openthings.const import MAX_STORED_NIGHTS

    eng = SleepEngine()
    day = 86400
    first = 1790000000
    for i in range(MAX_STORED_NIGHTS):
        start = first + i * day
        eng.ingest_event(74, start)
        eng.ingest_maint_csv(HEADER + "\n" + _sample_row(start + 60, 2, 57.0, 14.5))
        eng.ingest_event(75, start + 25000)
    assert len(eng.nights) == MAX_STORED_NIGHTS
    old = first - 30 * day
    assert eng.ingest_maint_csv(HEADER + "\n" + _sample_row(old, 2, 57.0, 14.5)) == 0
    _rows(eng, [(old, 2, 57.0, 14.5, 7000)])
    assert len(eng.nights) == MAX_STORED_NIGHTS
    assert min(n.start_ts for n in eng.nights.values()) > old


def test_a_night_with_firmware_totals_only_in_night_events_is_not_merged_away() -> None:
    t0 = 1797600000
    eng = SleepEngine()
    first = _night_with_samples(eng, t0, 120)
    # Firmware says 6 h of sleep for this part; the minute rows cover 2 h of it.
    eng.nights[first].night_events["lightsleepduration"] = 6 * 3600
    eng.ingest_maint_csv(HEADER + "\n" + "\n".join(_csv_run(t0 + 4 * 3600, [1] * 60)))
    assert len(eng.nights) == 2
    assert eng.nights[first].night_events["lightsleepduration"] == 6 * 3600


def _old_night_then_new_night_batch(eng: SleepEngine) -> tuple[int, int, int]:
    """A full history, and the timestamps (oldest night, a new night, the oldest night's row)."""
    from custom_components.openthings.const import MAX_STORED_NIGHTS

    day = 86400
    first = 1790000000
    for i in range(MAX_STORED_NIGHTS):
        start = first + i * day
        eng.ingest_event(74, start)
        eng.ingest_maint_csv(HEADER + "\n" + _sample_row(start + 60, 2, 57.0, 14.5))
        eng.ingest_event(75, start + 25000)
    assert len(eng.nights) == MAX_STORED_NIGHTS
    return first, first + MAX_STORED_NIGHTS * day, first + 120


def test_one_csv_upload_touching_the_oldest_night_and_creating_a_new_one(tmp_path) -> None:
    """Retention runs once per batch: the new night must not evict one this batch touched."""
    from custom_components.openthings.const import MAX_STORED_NIGHTS

    eng = SleepEngine()
    first, new_start, old_row = _old_night_then_new_night_batch(eng)
    rows = [_sample_row(old_row, 2, 57.0, 14.5), _sample_row(new_start, 2, 58.0, 14.0)]
    assert eng.ingest_maint_csv(HEADER + "\n" + "\n".join(rows)) == 2
    assert len(eng.nights) == MAX_STORED_NIGHTS
    starts = sorted(n.start_ts for n in eng.nights.values())
    assert starts[0] > first and starts[-1] == new_start, "the oldest night is evicted, the new one kept"


def test_one_high_frequency_upload_touching_the_oldest_night_and_creating_a_new_one() -> None:
    from custom_components.openthings.const import MAX_STORED_NIGHTS

    eng = SleepEngine()
    first, new_start, old_row = _old_night_then_new_night_batch(eng)
    group = {
        "model": 63,
        "format": "byvasistas",
        "types": [44, 11, 57],
        "dates": [old_row, new_start],
        "vasistas": [[2, 57, 14], [2, 58, 14]],
    }
    assert eng.ingest_storewamhf([group]) == 2
    assert len(eng.nights) == MAX_STORED_NIGHTS
    starts = sorted(n.start_ts for n in eng.nights.values())
    assert starts[0] > first and starts[-1] == new_start
