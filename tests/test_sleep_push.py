"""Push-based sleep state (firmware >= 105 events 76/77) in the pure engine."""

from __future__ import annotations

from custom_components.openthings.const import (
    ASLEEP_CONFIRM_S,
    AWAKE_CONFIRM_S,
    BED_ASLEEP_CONFIRM_S,
    BED_ENTRY_SETTLE_S,
    EVENT_ASLEEP,
    EVENT_AWAKE,
    EVENT_IN_BED,
    EVENT_OUT_OF_BED,
)
from custom_components.openthings.sleep_engine import MinuteSample, SleepEngine

T0 = 1_800_000_000


def _in_bed(push: bool = True, t: int = T0) -> SleepEngine:
    eng = SleepEngine()
    eng.set_sleep_push_supported(push)
    # In bed 10 minutes before t, so pushes at t are past the bed-entry settle time.
    eng.ingest_event(EVENT_IN_BED, t - 600)
    return eng


def _add_sample(eng: SleepEngine, t: int, stage: int, still_awake: int | None) -> None:
    night = eng._latest_night()
    assert night is not None
    night.samples[t] = MinuteSample(t=t, stage=stage, still_awake=still_awake, hr=60.0, rr=14.0)
    eng._bump_rev()


def test_push_asleep_likely_at_once_confirmed_after_600s() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0 + 120)
    snap = eng.current_snapshot()
    assert snap["likely_asleep"] is True
    assert snap["asleep"] is False
    assert snap["asleep_since_ts"] == T0 + 120
    assert snap["sleep_signal"] == "push"

    assert eng.tick(T0 + 120 + BED_ASLEEP_CONFIRM_S) is True  # the Bed state sensor is quicker
    assert eng.tick(T0 + 120 + ASLEEP_CONFIRM_S - 1) is False
    assert eng.current_snapshot()["asleep"] is False
    assert eng.tick(T0 + 120 + ASLEEP_CONFIRM_S) is True
    snap = eng.current_snapshot()
    assert snap["asleep"] is True and snap["likely_asleep"] is True
    assert eng.tick(T0 + 120 + ASLEEP_CONFIRM_S + 60) is False


def test_asleep_push_at_bed_entry_shows_only_if_it_stands() -> None:
    # What a mat sends: in bed at :40, "asleep" stamped :00 of the same
    # minute (arrives after), "awake" 2 minutes later, real sleep onset later on.
    eng = SleepEngine()
    eng.set_sleep_push_supported(True)
    eng.ingest_event(EVENT_IN_BED, T0 + 40)
    eng.ingest_event(EVENT_ASLEEP, T0)
    assert eng.current_snapshot()["likely_asleep"] is False
    eng.ingest_event(EVENT_ASLEEP, T0 + 100)
    assert eng.current_snapshot()["likely_asleep"] is False
    eng.ingest_event(EVENT_AWAKE, T0 + 120)
    assert eng.current_snapshot()["likely_asleep"] is False
    eng.ingest_event(EVENT_ASLEEP, T0 + 2100)
    assert eng.current_snapshot()["likely_asleep"] is True
    assert eng.current_snapshot()["asleep_since_ts"] == T0 + 2100

    # Getting out and back in starts a new settle time.
    eng.ingest_event(EVENT_OUT_OF_BED, T0 + 5000)
    eng.ingest_event(EVENT_IN_BED, T0 + 5600)
    eng.ingest_event(EVENT_ASLEEP, T0 + 5660)
    eng.tick(T0 + 5600 + BED_ENTRY_SETTLE_S - 1)
    assert eng.current_snapshot()["likely_asleep"] is False
    # Not taken back: this time it is true, someone went straight back to sleep.
    eng.tick(T0 + 5600 + BED_ENTRY_SETTLE_S)
    snap = eng.current_snapshot()
    assert snap["likely_asleep"] is True and snap["asleep_since_ts"] == T0 + 5600 + BED_ENTRY_SETTLE_S


def test_an_asleep_push_the_mat_itself_does_not_believe_is_ignored() -> None:
    """Back from a trip the mat had missed: it says "asleep" while 99.4 % sure of the opposite."""
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0, 99.4)
    assert eng.current_snapshot()["likely_asleep"] is False
    assert eng.tick(T0 + ASLEEP_CONFIRM_S) is False and not eng.bed_asleep
    eng.ingest_event(EVENT_AWAKE, T0 + 180, 99.4)
    eng.ingest_event(EVENT_ASLEEP, T0 + 1200, 68.7)  # the highest a real onset had so far
    assert eng.current_snapshot()["likely_asleep"] is True


def test_a_late_message_about_the_stay_before_is_not_this_stays_sleep() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_OUT_OF_BED, T0)
    eng.ingest_event(EVENT_IN_BED, T0 + 300)
    eng.ingest_event(EVENT_ASLEEP, T0 - 120)
    eng.tick(T0 + 2000)
    assert eng.push_asleep is None and eng.current_snapshot()["asleep"] is False


def test_the_settling_minutes_survive_a_restart() -> None:
    eng = SleepEngine()
    eng.set_sleep_push_supported(True)
    eng.ingest_event(EVENT_IN_BED, T0)
    eng.ingest_event(EVENT_ASLEEP, T0 + 30)
    back = SleepEngine.from_storage_dict(eng.to_storage_dict())
    back.set_sleep_push_supported(True)
    assert back.current_snapshot()["likely_asleep"] is False
    back.tick(T0 + BED_ENTRY_SETTLE_S)
    assert back.current_snapshot()["likely_asleep"] is True


def test_a_message_the_mat_doubts_counts_as_awake_so_older_rows_cannot_bring_sleep_back() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0 + 60, 99.4)
    _add_sample(eng, T0 + 60, 1, None)
    eng.tick(T0 + 90)
    assert eng.current_snapshot()["likely_asleep"] is False
    # It also ends a sleep shown until then: whoever just lay down again is awake.
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0, 40.0)
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    eng.ingest_event(EVENT_ASLEEP, T0 + 4000, 99.8)
    eng.tick(T0 + 4000 + AWAKE_CONFIRM_S)
    assert eng.current_snapshot()["asleep"] is False


def test_awake_evidence_right_after_a_missed_trip_still_ends_the_sleep() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    for i in range(3):
        _add_sample(eng, T0 + 1200 + 60 * i, 15, None)
    _add_sample(eng, T0 + 1380, 0, 1)  # the 6-hourly rows say "still awake" in so many words
    eng.tick(T0 + 1400)
    assert eng.current_snapshot()["likely_asleep"] is False


def test_short_false_start_never_confirms() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0 + 60)
    eng.ingest_event(EVENT_AWAKE, T0 + 60 + 420)
    eng.tick(T0 + 60 + ASLEEP_CONFIRM_S + 600)
    snap = eng.current_snapshot()
    assert snap["asleep"] is False and snap["likely_asleep"] is False


def test_awake_push_turns_off_after_300s() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    wake = T0 + 2000
    eng.ingest_event(EVENT_AWAKE, wake)
    snap = eng.current_snapshot()
    assert snap["likely_asleep"] is False
    assert snap["asleep"] is True  # still latched until 300 s
    assert snap["asleep_since_ts"] is None
    assert eng.tick(wake + AWAKE_CONFIRM_S - 1) is False
    assert eng.tick(wake + AWAKE_CONFIRM_S) is True
    assert eng.current_snapshot()["asleep"] is False


def test_brief_awake_blip_keeps_latch() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    eng.ingest_event(EVENT_AWAKE, T0 + 1000)
    eng.ingest_event(EVENT_ASLEEP, T0 + 1100)
    eng.tick(T0 + 1000 + AWAKE_CONFIRM_S + 60)
    assert eng.current_snapshot()["asleep"] is True


def test_bed_exit_clears_at_once() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    assert eng.current_snapshot()["asleep"] is True
    eng.ingest_event(EVENT_OUT_OF_BED, T0 + 900)
    snap = eng.current_snapshot()
    assert snap["asleep"] is False and snap["likely_asleep"] is False
    assert eng.push_asleep is None


def test_stale_order_events_ignored() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_AWAKE, T0 + 600)
    eng.ingest_event(EVENT_ASLEEP, T0 + 300)  # older than the last event
    assert eng.push_asleep is False
    eng.ingest_event(EVENT_ASLEEP, T0 + 900)
    assert eng.push_asleep is True and eng.push_since == T0 + 900
    eng.ingest_event(EVENT_ASLEEP, T0 + 960)  # duplicate state keeps its start
    assert eng.push_since == T0 + 900


def test_events_after_bed_exit_do_not_resurrect() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.ingest_event(EVENT_OUT_OF_BED, T0 + 100)
    eng.ingest_event(EVENT_ASLEEP, T0 + 50)  # older and out of bed
    eng.tick(T0 + 5000)
    snap = eng.current_snapshot()
    assert snap["likely_asleep"] is False and snap["asleep"] is False


def test_self_heal_awake_sample() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    assert eng.current_snapshot()["asleep"] is True
    _add_sample(eng, T0 + 1200, 0, 1)  # the awake push was lost
    assert eng.tick(T0 + 1200 + 10) is True
    assert eng.push_asleep is False and eng.push_since == T0 + 1200
    assert eng.current_snapshot()["likely_asleep"] is False
    eng.tick(T0 + 1200 + AWAKE_CONFIRM_S)
    assert eng.current_snapshot()["asleep"] is False


def test_self_heal_asleep_sample() -> None:
    eng = _in_bed()
    _add_sample(eng, T0 + 600, 1, 0)  # asleep push was lost
    assert eng.tick(T0 + 700) is True
    assert eng.push_asleep is True and eng.push_since == T0 + 600
    assert eng.current_snapshot()["likely_asleep"] is True
    eng.tick(T0 + 600 + ASLEEP_CONFIRM_S)
    assert eng.current_snapshot()["asleep"] is True


def test_self_heal_from_live_row_without_still_awake() -> None:
    # Home Assistant was down when the asleep push came; the next half-hourly live
    # upload (stage only, no still_awake) must still bring Asleep on.
    eng = _in_bed()
    _add_sample(eng, T0 + 600, 1, None)
    assert eng.tick(T0 + 600 + ASLEEP_CONFIRM_S) is True
    assert eng.current_snapshot()["asleep"] is True

    # An awake stage without the flag is not proof of waking: stay asleep.
    _add_sample(eng, T0 + 1800, 0, None)
    eng.tick(T0 + 1800 + 900)
    assert eng.current_snapshot()["asleep"] is True


def test_self_heal_ignores_older_samples_and_empty_minutes() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_AWAKE, T0 + 1000)
    _add_sample(eng, T0 + 900, 2, 0)  # older than the push
    assert eng.tick(T0 + 1100) is False
    assert eng.push_asleep is False
    _add_sample(eng, T0 + 1500, 15, 0)  # empty bed row never counts
    assert eng.tick(T0 + 1600) is False


def test_persistence_round_trip() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0 + 30)
    eng.tick(T0 + 30 + ASLEEP_CONFIRM_S)
    clone = SleepEngine.from_storage_dict(eng.to_storage_dict())
    clone.set_sleep_push_supported(True)
    assert (clone.push_asleep, clone.push_ts, clone.push_since, clone.asleep_latch) == (
        True,
        T0 + 30,
        T0 + 30,
        True,
    )
    snap = clone.current_snapshot()
    assert snap["asleep"] is True and snap["asleep_since_ts"] == T0 + 30
    clone.ingest_event(EVENT_AWAKE, T0 + 10)  # older than the restored push
    assert clone.push_asleep is True


def test_firmware_104_behaves_as_before() -> None:
    eng = _in_bed(push=False)
    eng.ingest_event(EVENT_ASLEEP, T0 + 60)  # never sent by <= 104, must not matter
    assert eng.tick(T0 + 10_000) is False
    _add_sample(eng, T0 + 120, 2, 0)
    snap = eng.current_snapshot()
    assert snap["sleep_signal"] == "samples"
    assert snap["asleep"] is True and snap["likely_asleep"] is True
    assert snap["asleep_since_ts"] is None
    _add_sample(eng, T0 + 180, 0, 1)
    snap = eng.current_snapshot()
    assert snap["asleep"] is False and snap["likely_asleep"] is False


def test_capability_change_bumps_snapshot() -> None:
    eng = _in_bed(push=False)
    assert eng.current_snapshot()["sleep_signal"] == "samples"
    eng.set_sleep_push_supported(True)
    assert eng.current_snapshot()["sleep_signal"] == "push"


def test_push_evidence_scales_and_rejects_junk() -> None:
    import pytest

    pytest.importorskip("aiohttp")
    from custom_components.openthings.hub import parse_sleep_push_evidence

    got = parse_sleep_push_evidence('{"a":744,"w":3,"hf":61234,"hm":40120,"mp":123456}')
    assert got == {
        "still_awake_pct": 72.7,
        "woke_up_pct": 0.3,
        "heap_free": 61234,
        "heap_min_free": 40120,
        "mic_peak": 123456,
    }
    assert parse_sleep_push_evidence('{"a":0}') == {"still_awake_pct": 0.0}
    # Firmware 108: free heap with Wi-Fi down; 0 means "not sampled yet" and is left out.
    assert parse_sleep_push_evidence('{"hf":22592,"fi":61000,"mi":58000}') == {
        "heap_free": 22592,
        "heap_idle_free": 61000,
        "heap_idle_min": 58000,
    }
    assert parse_sleep_push_evidence('{"hf":22592,"fi":0,"mi":0}') == {"heap_free": 22592}
    # Firmware 109: sc (largest sync cost so far) replaces mi; 0 means none measured yet.
    assert parse_sleep_push_evidence('{"hf":22592,"hm":22000,"fi":24152,"sc":10968}') == {
        "heap_free": 22592,
        "heap_min_free": 22000,
        "heap_idle_free": 24152,
        "heap_sync_cost": 10968,
    }
    assert parse_sleep_push_evidence('{"hf":22592,"fi":0,"sc":0}') == {"heap_free": 22592}
    for junk in (None, "", "not json", "[1,2]", '{"a":"x","hf":-5}'):
        assert parse_sleep_push_evidence(junk) == {}
