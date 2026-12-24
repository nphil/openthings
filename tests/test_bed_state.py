"""Bed state (away / awake_in_bed / asleep) of the pure engine, on synthetic pushes and rows."""

from __future__ import annotations

import pytest

from custom_components.openthings.const import (
    ASLEEP_CONFIRM_S,
    AWAKE_CONFIRM_S,
    BED_ASLEEP_CONFIRM_S,
    BED_ROWS,
    EVENT_ASLEEP,
    EVENT_AWAKE,
    EVENT_IN_BED,
    EVENT_OUT_OF_BED,
    LONG_AWAKE_S,
)
from custom_components.openthings.sleep_engine import MinuteSample, SleepEngine

T0 = 1_800_000_000


def _in_bed(push: bool = True) -> SleepEngine:
    eng = SleepEngine()
    eng.set_sleep_push_supported(push)
    eng.ingest_event(EVENT_IN_BED, T0 - 600)  # pushes at T0 are past the entry settle time
    return eng


def _rows(eng: SleepEngine, first: int, stages: list[int], still_awake: int | None = None) -> None:
    night = eng._latest_night()
    assert night is not None
    for i, stage in enumerate(stages):
        t = first + 60 * i
        night.samples[t] = MinuteSample(t=t, stage=stage, still_awake=still_awake, hr=60.0, rr=14.0)
    eng._bump_rev()


def _state(eng: SleepEngine) -> tuple[str, str | None, int | None]:
    snap = eng.current_snapshot()
    return snap["bed_state"], snap["bed_state_reason"], snap["bed_state_since_ts"]


def test_push_confirms_after_three_minutes_and_exit_is_away() -> None:
    eng = _in_bed()
    assert _state(eng) == ("awake_in_bed", "entry", T0 - 600)
    eng.ingest_event(EVENT_ASLEEP, T0)
    assert eng.tick(T0 + BED_ASLEEP_CONFIRM_S - 1) is False
    assert _state(eng)[0] == "awake_in_bed"
    assert eng.tick(T0 + BED_ASLEEP_CONFIRM_S) is True
    assert _state(eng) == ("asleep", "push", T0)
    # The older Asleep entity keeps its own, slower rule.
    assert eng.current_snapshot()["asleep"] is False
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    assert eng.current_snapshot()["asleep"] is True

    eng.ingest_event(EVENT_OUT_OF_BED, T0 + 900)
    assert _state(eng) == ("away", "out_of_bed", T0 + 900)
    eng.tick(T0 + 5000)
    assert _state(eng)[0] == "away"
    eng.ingest_event(EVENT_IN_BED, T0 + 6000)
    assert _state(eng) == ("awake_in_bed", "entry", T0 + 6000)


def test_away_since_is_the_exit_not_the_newest_empty_minute() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_OUT_OF_BED, T0 + 900)
    eng._apply_row_presence(T0 + 1800, 15, eng._latest_night())  # the empty mat keeps uploading
    assert eng.last_presence_ts == T0 + 1800
    assert _state(eng) == ("away", "out_of_bed", T0 + 900)
    eng.ingest_event(EVENT_OUT_OF_BED, T0 + 2400)  # the mat says it again, late
    assert _state(eng)[2] == T0 + 900
    assert _state(SleepEngine.from_storage_dict(eng.to_storage_dict()))[2] == T0 + 900


def test_a_mat_never_seen_is_away() -> None:
    assert SleepEngine().current_snapshot()["bed_state"] == "away"


def test_push_withdrawn_soon_after_it_began_is_a_false_start() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.ingest_event(EVENT_AWAKE, T0 + 100)  # withdrawn before the 3 minutes
    eng.tick(T0 + 1000)
    assert _state(eng)[0] == "awake_in_bed"

    # Already asleep when a young push is withdrawn: off at once, not after 5 minutes.
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + 200)
    assert _state(eng)[0] == "asleep"
    eng.ingest_event(EVENT_AWAKE, T0 + 300)
    assert eng.tick(T0 + 300) is True
    assert _state(eng) == ("awake_in_bed", "awake_push", T0 + 300)


def test_established_sleep_waits_for_the_awake_push_to_hold() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + 200)
    wake = T0 + ASLEEP_CONFIRM_S + 2000
    eng.ingest_event(EVENT_AWAKE, wake)
    eng.tick(wake + AWAKE_CONFIRM_S - 1)
    assert _state(eng)[0] == "asleep"
    eng.tick(wake + AWAKE_CONFIRM_S)
    assert _state(eng) == ("awake_in_bed", "awake_push", wake)
    # A blip that is taken back never turned it off.
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + 200)
    eng.ingest_event(EVENT_AWAKE, T0 + 2000)
    eng.ingest_event(EVENT_ASLEEP, T0 + 2100)
    eng.tick(T0 + 2000 + AWAKE_CONFIRM_S + 60)
    assert _state(eng)[0] == "asleep"


def test_a_long_awake_run_ends_sleep_when_the_mat_never_says_awake() -> None:
    long = LONG_AWAKE_S // 60
    wake = T0 + 7200
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    _rows(eng, T0 + 60, [2] * 119 + [0] * (long - 1))  # shorter awake runs are normal within sleep
    eng.tick(wake + LONG_AWAKE_S + 600)
    assert _state(eng)[0] == "asleep" and eng.current_snapshot()["asleep"] is True

    _rows(eng, wake + 60 * (long - 1), [0])
    assert eng.tick(wake + LONG_AWAKE_S + 660) is True
    assert _state(eng) == ("awake_in_bed", "awake_rows", wake)
    snap = eng.current_snapshot()
    assert snap["asleep"] is False and snap["likely_asleep"] is False

    # The mat missed the wake-up, so it sends no push for falling asleep again either.
    again = wake + LONG_AWAKE_S
    _rows(eng, again, [1] * 5)
    eng.tick(again + 600)
    eng.tick(again + 240 + ASLEEP_CONFIRM_S)
    assert _state(eng)[0] == "asleep" and eng.current_snapshot()["asleep"] is True


def test_a_rewritten_minute_takes_a_long_awake_run_back_but_not_a_real_push() -> None:
    long = LONG_AWAKE_S // 60
    first = T0 + 3600
    last = first + 60 * (long - 1)

    def woken() -> SleepEngine:
        eng = _in_bed()
        eng.ingest_event(EVENT_ASLEEP, T0)
        eng.tick(T0 + ASLEEP_CONFIRM_S)
        _rows(eng, first, [0] * long)
        eng.tick(last + 600)
        assert _state(eng) == ("awake_in_bed", "awake_rows", first)
        return eng

    # The CSV corrects the newest minute to sleep and adds none; also after a restart.
    restored = SleepEngine.from_storage_dict(woken().to_storage_dict())
    restored.set_sleep_push_supported(True)  # as the hub does for every mat it loads
    for eng in (woken(), restored):
        _rows(eng, last, [2], still_awake=0)
        assert eng.tick(last + 660) is True
        assert _state(eng) == ("asleep", "push", last) and eng.current_snapshot()["asleep"] is True
        assert eng.tick(last + 720) is False  # settled, no flapping

    # The CSV confirms the minute as awake: nothing changes, however often it is looked at.
    eng = woken()
    _rows(eng, last, [0], still_awake=1)
    assert eng.tick(last + 660) is False and eng.tick(last + 720) is False

    # A push stamped with that minute is the mat's own word, either way: no row undoes it.
    eng = woken()
    eng.ingest_event(EVENT_ASLEEP, last)
    eng.tick(last + 660)
    assert eng.current_snapshot()["likely_asleep"] is True
    eng = woken()
    eng.ingest_event(EVENT_AWAKE, last)
    _rows(eng, last, [2], still_awake=0)
    assert eng.tick(last + 660) is False
    assert _state(eng) == ("awake_in_bed", "awake_push", first)


def test_a_long_awake_run_must_be_unbroken_and_newer_than_the_last_push() -> None:
    long = LONG_AWAKE_S // 60
    first = T0 + 3600
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    _rows(eng, first, [0] * (long - 1))
    _rows(eng, first + 60 * long, [0] * (long - 1))  # one minute never arrived in between
    eng.tick(first + 3 * LONG_AWAKE_S)
    assert _state(eng)[0] == "asleep"

    # The mat repeats "asleep" ten minutes into the awake rows: only later minutes count.
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + ASLEEP_CONFIRM_S)
    eng.ingest_event(EVENT_ASLEEP, first + 600)
    _rows(eng, first, [0] * (long + 10))
    eng.tick(first + 2 * LONG_AWAKE_S)
    assert _state(eng)[0] == "asleep"
    _rows(eng, first + 60 * (long + 10), [0])
    eng.tick(first + 2 * LONG_AWAKE_S + 60)
    assert _state(eng) == ("awake_in_bed", "awake_rows", first + 660)


def test_a_lost_asleep_push_is_healed_by_the_rows() -> None:
    eng = _in_bed()
    _rows(eng, T0 + 600, [2])  # the push never arrived; the upload shows sleep
    eng.tick(T0 + 700)
    assert _state(eng)[0] == "awake_in_bed"
    eng.tick(T0 + 600 + BED_ASLEEP_CONFIRM_S)
    assert _state(eng) == ("asleep", "push", T0 + 600)


def test_partner_signal_is_never_asleep_and_old_minutes_do_not_return() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + 200)
    assert _state(eng)[0] == "asleep"

    eng.set_partner_signal(True)
    eng.tick(T0 + 300)
    assert _state(eng)[0:2] == ("awake_in_bed", "partner")
    _rows(eng, T0 + 300, [2, 2, 2, 2, 2, 2])  # the partner's sleep, read through the mattress
    eng.ingest_event(EVENT_ASLEEP, T0 + 700)  # the mat's own flag follows the partner
    eng.tick(T0 + 2000)
    assert _state(eng)[0] == "awake_in_bed"

    eng.set_partner_signal(False)
    eng.tick(T0 + 2100)
    assert _state(eng)[0] == "awake_in_bed"  # nothing newer than the episode yet
    _rows(eng, T0 + 2400, [2])
    eng.tick(T0 + 2500)
    eng.tick(T0 + 2400 + BED_ASLEEP_CONFIRM_S)
    assert _state(eng) == ("asleep", "push", T0 + 2400)


def test_getting_up_and_sitting_back_on_the_mat_is_not_asleep() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + 200)
    eng.ingest_event(EVENT_OUT_OF_BED, T0 + 2000)
    assert _state(eng)[0] == "away"
    # Loaded minutes right after the exit event: the mat called it wrong (sat up, lost the
    # heartbeat). The stay restarts awake and needs fresh evidence.
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "types": [44, 11, 57, 66],
                "dates": [T0 + 2100, T0 + 2160, T0 + 2220],
                "vasistas": [[0, 70.0, 16.0, 9000]] * 3,
            }
        ]
    )
    assert eng.in_bed is True
    eng.tick(T0 + 3000)
    assert _state(eng)[0] == "awake_in_bed"


def test_state_survives_a_restart() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    eng.tick(T0 + 200)
    clone = SleepEngine.from_storage_dict(eng.to_storage_dict())
    clone.set_sleep_push_supported(True)
    assert _state(clone) == ("asleep", "push", T0)
    assert clone.tick(T0 + 300) is False
    clone.ingest_event(EVENT_OUT_OF_BED, T0 + 900)
    assert _state(clone)[0] == "away"

    awake = SleepEngine.from_storage_dict(_in_bed().to_storage_dict())
    awake.set_sleep_push_supported(True)
    awake.tick(T0 + 5000)
    assert _state(awake)[0] == "awake_in_bed"


def test_a_store_from_before_the_sensor_keeps_asleep_on_the_push() -> None:
    eng = _in_bed()
    eng.ingest_event(EVENT_ASLEEP, T0)
    stored = eng.to_storage_dict()
    for key in ("bed_asleep", "bed_since", "bed_reason", "bed_partner_ts"):
        stored.pop(key, None)
    clone = SleepEngine.from_storage_dict(stored)
    clone.set_sleep_push_supported(True)
    assert _state(clone)[0] == "awake_in_bed"
    clone.tick(T0 + 900)
    assert _state(clone) == ("asleep", "push", T0)


def test_firmware_without_the_push_follows_the_rows() -> None:
    eng = _in_bed(push=False)
    _rows(eng, T0, [2] * (BED_ROWS - 1))
    eng.tick(T0 + 3600)
    assert _state(eng)[0] == "awake_in_bed"
    _rows(eng, T0 + 60 * (BED_ROWS - 1), [2])
    assert eng.tick(T0 + 3600) is True
    assert _state(eng) == ("asleep", "rows", T0)

    # Stage 0 rows turn it off only when they are the newest minutes in a run.
    _rows(eng, T0 + 600, [0] * (BED_ROWS - 1))
    eng.tick(T0 + 3600)
    assert _state(eng)[0] == "asleep"
    _rows(eng, T0 + 600 + 60 * (BED_ROWS - 1), [0])
    eng.tick(T0 + 3600)
    assert _state(eng) == ("awake_in_bed", "rows", T0 + 600)


def test_rows_in_the_first_two_minutes_of_a_stay_and_still_awake_flags_never_count() -> None:
    eng = _in_bed(push=False)
    _rows(eng, T0 - 600, [2] * BED_ROWS)  # minutes 0 to 4 of the stay
    eng.tick(T0)
    assert _state(eng)[0] == "awake_in_bed"
    _rows(eng, T0 + 600, [2] * BED_ROWS, still_awake=1)  # the mat itself calls it awake
    eng.tick(T0 + 3600)
    assert _state(eng)[0] == "awake_in_bed"


def test_firmware_without_the_push_ignores_minutes_that_belonged_to_the_partner() -> None:
    eng = _in_bed(push=False)
    _rows(eng, T0, [2] * BED_ROWS)
    eng.tick(T0 + 3600)
    assert _state(eng)[0] == "asleep"
    eng.set_partner_signal(True)
    eng.tick(T0 + 3600)
    assert _state(eng)[0:2] == ("awake_in_bed", "partner")
    eng.set_partner_signal(False)
    eng.tick(T0 + 3700)
    assert _state(eng)[0] == "awake_in_bed"  # the rows are all older than the episode
    _rows(eng, T0 + 3600, [2] * BED_ROWS)
    eng.tick(T0 + 7200)
    assert _state(eng) == ("asleep", "rows", T0 + 3600)


def test_sensor_is_unknown_not_away_until_the_mat_has_been_seen() -> None:
    pytest.importorskip("homeassistant")
    from types import SimpleNamespace

    from custom_components.openthings.sensor import WSM02_SENSORS

    desc = next(d for d in WSM02_SENSORS if d.key == "bed_state")
    eng = SleepEngine()
    snap = eng.current_snapshot()
    fresh = SimpleNamespace(last_seen=0, engine=eng)
    assert desc.value_fn(fresh, snap) is None
    seen = SimpleNamespace(last_seen=T0, engine=eng)
    assert desc.value_fn(seen, snap) == "away"
    assert set(desc.options or []) == {"away", "awake_in_bed", "asleep"}
