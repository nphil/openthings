"""Ground-truth rules and metrics of tools/bed_state_score.py, on synthetic mat rows.

Pressure is mmHg x 100 like the real rows. The synthetic night: 5 empty minutes, a stay with
sleep, a sit-up (stage 15 but the body still loads the mat), more sleep, a real exit.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import bed_state_replay as replay  # noqa: E402
import bed_state_score as sc  # noqa: E402

T0 = 1_800_000_020 - 1_800_000_020 % 60  # a minute boundary
EMPTY, LYING, SITTING = 5000, 9000, 6500  # lying load 40 mmHg, a sit-up still 15 mmHg


def at(minute: int) -> int:
    return T0 + minute * 60


def row(minute: int, stage: int, press: int, hr: float | None = None) -> sc.Row:
    return sc.Row(at(minute), stage, hr, 15.0 if hr else None, press, 0)


def make_night(segments: list[tuple[int, int, int, int]], sleep: tuple[int, int] | None = None, mat: str = "right") -> sc.Night:
    """segments: (first minute, last minute inclusive, stage, pressure)."""
    rows = [row(m, stage, press, 55.0 if stage in (1, 2, 3) else None) for a, b, stage, press in segments for m in range(a, b + 1)]
    return sc.Night(
        mat, "n1", rows[0].t, rows[-1].t,
        at(sleep[0]) if sleep else None, at(sleep[1]) if sleep else None, False, rows,
    )


def standard_night() -> sc.Night:
    return make_night(
        [
            (0, 4, 15, EMPTY),  # empty bed
            (5, 6, 15, 8000),  # getting in: loaded, no heartbeat yet
            (7, 39, 1, LYING),  # lying
            (40, 44, 15, SITTING),  # sitting up: no stage, the body still loads the mat
            (45, 69, 1, LYING),
            (70, 75, 15, EMPTY + 100),  # got out
        ],
        sleep=(12, 70),
    )


def truth_of(night: sc.Night, notes: list[sc.Note] | None = None) -> sc.MatTruth:
    return sc.build_truth({night.mat: [night]}, notes or [])[night.mat]


def shown_from(in_bed: list[tuple[int, str]], asleep: list[tuple[int, str]] | None = None, likely: list[tuple[int, str]] | None = None) -> sc.Shown:
    def tl(points: list[tuple[int, str]] | None) -> sc.Timeline:
        return sc.Timeline([(at(m) if m >= 0 else at(0) - 1, s) for m, s in (points or [])])

    return sc.Shown(tl(in_bed), tl(likely), tl(asleep))


def kinds(score: sc.MatScore) -> dict[str, list[sc.Episode]]:
    out: dict[str, list[sc.Episode]] = {}
    for e in score.episodes:
        out.setdefault(e.kind, []).append(e)
    return out


def lag(score: sc.MatScore, kind: str) -> list[sc.Lag]:
    return [l for l in score.lags if l.kind == kind]


# ---------------------------------------------------------------- ground truth


def test_sit_up_with_load_and_stage_15_is_still_in_bed() -> None:
    truth = truth_of(standard_night())
    assert {truth.state[at(m)] for m in range(40, 45)} == {sc.AWAKE}


def test_real_exit_is_away() -> None:
    truth = truth_of(standard_night())
    assert truth.state[at(69)] == sc.ASLEEP
    assert {truth.state[at(m)] for m in range(70, 76)} == {sc.AWAY}
    assert {truth.state[at(m)] for m in range(0, 5)} == {sc.AWAY}


def test_empty_bed_minutes_before_getting_in_are_away_and_loaded_entry_minutes_are_in_bed() -> None:
    truth = truth_of(standard_night())
    assert truth.state[at(4)] == sc.AWAY
    assert truth.state[at(5)] == sc.AWAKE


def test_asleep_needs_a_sleep_stage_inside_the_sleep_window() -> None:
    truth = truth_of(standard_night())
    assert truth.state[at(7)] == sc.AWAKE  # lying, but before the night report's sleep start
    assert truth.state[at(12)] == sc.ASLEEP
    assert truth.state[at(42)] == sc.AWAKE  # sit-up inside the window: stage 15 is not sleep


def test_a_short_weight_dropout_inside_a_stay_is_not_an_exit() -> None:
    night = make_night(
        [(0, 4, 15, EMPTY), (5, 20, 1, LYING), (21, 22, 15, EMPTY), (23, 40, 1, LYING), (41, 46, 15, EMPTY)], sleep=(8, 41)
    )
    truth = truth_of(night)
    assert truth.state[at(21)] != sc.AWAY and truth.state[at(22)] != sc.AWAY


def test_a_real_break_inside_a_stay_is_away() -> None:
    night = make_night(
        [(0, 4, 15, EMPTY), (5, 20, 1, LYING), (21, 30, 15, EMPTY), (31, 50, 1, LYING), (51, 56, 15, EMPTY)], sleep=(8, 51)
    )
    truth = truth_of(night)
    assert {truth.state[at(m)] for m in range(21, 31)} == {sc.AWAY}


def test_weight_rule_is_off_on_a_low_contrast_night() -> None:
    # Lying adds only 10 mmHg over empty: weight is not trusted, so stage 15 means away.
    night = make_night([(0, 4, 15, EMPTY), (5, 30, 1, EMPTY + 1000), (31, 40, 15, EMPTY + 700), (41, 60, 1, EMPTY + 1000), (61, 66, 15, EMPTY)], sleep=(8, 61))
    truth = truth_of(night)
    assert not truth.info["n1"].weight_rule
    assert truth.state[at(35)] == sc.AWAY


def test_awake_run_shorter_than_five_minutes_between_sleep_is_not_a_wake_up() -> None:
    night = make_night(
        [(0, 4, 15, EMPTY), (5, 30, 1, LYING), (31, 33, 0, LYING), (34, 60, 1, LYING), (61, 66, 15, EMPTY)], sleep=(8, 61)
    )
    truth = truth_of(night)
    assert {truth.state[at(m)] for m in range(31, 34)} == {sc.ASLEEP}


def test_notes_override_the_rows_and_ignore_drops_minutes() -> None:
    night = standard_night()
    notes = [
        sc.Note("right", at(20), at(25), sc.AWAKE, "awake by account"),
        sc.Note("right", at(50), at(52), "ignore", "unknown"),
    ]
    truth = truth_of(night, notes)
    assert truth.state[at(21)] == sc.AWAKE and at(21) in truth.override
    assert at(50) not in truth.state and at(52) in truth.state


def test_notes_file_is_parsed_with_utc_offset() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "truth.txt"
        path.write_text("# comment\nright 2026-12-19T09:01 2026-12-19T09:45 awake  # propped up\n", encoding="utf-8")
        (note,) = sc.load_notes(str(path), -5.0)
    assert note.state == sc.AWAKE and note.text == "propped up"
    assert note.end - note.start == 44 * 60
    assert sc.local(note.start, -5.0) == "12-19 09:01"


# ---------------------------------------------------------------- metrics


HORIZON = at(200)


def perfect_in_bed() -> list[tuple[int, str]]:
    return [(-1, "off"), (5, "on"), (70, "off")]


def test_perfect_shown_state_has_no_errors_and_meets_entry_and_exit() -> None:
    night = standard_night()
    truth = truth_of(night)
    shown = shown_from(perfect_in_bed(), asleep=[(-1, "off"), (22, "on"), (40, "off"), (55, "on"), (70, "off")])
    score = sc.score_mat(truth, shown, HORIZON, None)
    assert not kinds(score).get("false_away") and not kinds(score).get("false_in_bed")
    (entry,) = lag(score, "entry")
    (exit_,) = lag(score, "exit")
    assert entry.ok and exit_.ok


def test_sit_up_shown_as_away_is_a_false_away_episode_with_the_b17_cause() -> None:
    night = standard_night()
    truth = truth_of(night)
    shown = shown_from([(-1, "off"), (5, "on"), (40, "off"), (45, "on"), (70, "off")])
    score = sc.score_mat(truth, shown, HORIZON, None)
    (ep,) = kinds(score)["false_away"]
    assert (ep.start, ep.end, ep.minutes) == (at(40), at(45), 5)
    sc.explain_episode(ep, truth, shown, None)
    assert ep.cause.startswith("B17")
    assert "load" in ep.detail


def test_entry_two_minutes_late_misses_the_target_but_is_not_a_false_away() -> None:
    truth = truth_of(standard_night())
    shown = shown_from([(-1, "off"), (7, "on"), (70, "off")])
    score = sc.score_mat(truth, shown, HORIZON, None)
    (entry,) = lag(score, "entry")
    assert not entry.ok and 110 <= entry.lag_s <= 130
    assert not kinds(score).get("false_away")


def test_exit_shown_five_minutes_late_misses_the_target() -> None:
    truth = truth_of(standard_night())
    shown = shown_from([(-1, "off"), (5, "on"), (75, "off")])
    score = sc.score_mat(truth, shown, HORIZON, None)
    (exit_,) = lag(score, "exit")
    assert not exit_.ok and exit_.lag_s >= 240


def test_asleep_onset_within_ten_minutes_is_on_time_and_twelve_is_late() -> None:
    truth = truth_of(standard_night())
    for asleep_on, ok in ((22, True), (24, False)):
        shown = shown_from(perfect_in_bed(), asleep=[(-1, "off"), (asleep_on, "on"), (70, "off")])
        score = sc.score_mat(truth, shown, HORIZON, None)
        onset = [l for l in lag(score, "asleep_on") if l.truth_ts == at(12)]
        assert len(onset) == 1 and onset[0].ok is ok
        assert abs(onset[0].lag_s - (asleep_on - 12) * 60) <= 60


def test_wake_up_is_scored_and_a_latch_that_never_lets_go_is_missed() -> None:
    night = make_night(
        [(0, 4, 15, EMPTY), (5, 40, 1, LYING), (41, 60, 0, LYING), (61, 100, 1, LYING), (101, 106, 15, EMPTY)], sleep=(8, 101)
    )
    truth = truth_of(night)
    late = shown_from([(-1, "off"), (5, "on"), (101, "off")], asleep=[(-1, "off"), (18, "on"), (50, "off"), (71, "on"), (101, "off")])
    (wake,) = [l for l in lag(sc.score_mat(truth, late, HORIZON, None), "asleep_off") if l.truth_ts == at(41)]
    assert not wake.ok and wake.lag_s is not None and wake.lag_s > 8 * 60
    never = shown_from([(-1, "off"), (5, "on"), (101, "off")], asleep=[(-1, "off"), (18, "on"), (101, "off")])
    (wake,) = [l for l in lag(sc.score_mat(truth, never, HORIZON, None), "asleep_off") if l.truth_ts == at(41)]
    assert wake.lag_s is None and not wake.ok
    assert kinds(sc.score_mat(truth, never, HORIZON, None))["false_asleep"][0].minutes >= 20


def test_unavailable_while_in_bed_is_its_own_outcome() -> None:
    truth = truth_of(standard_night())
    shown = shown_from([(-1, "off"), (5, "on"), (30, "unavailable"), (50, "on"), (70, "off")])
    score = sc.score_mat(truth, shown, HORIZON, None)
    (ep,) = kinds(score)["unavailable_in_bed"]
    assert ep.minutes == 20
    assert not kinds(score).get("false_away")


def test_minutes_before_the_first_home_assistant_record_are_not_scored() -> None:
    truth = truth_of(standard_night())
    shown = shown_from([(20, "on"), (70, "off")])
    score = sc.score_mat(truth, shown, HORIZON, None)
    assert min(score.scored) >= at(20)


# ---------------------------------------------------------------- replay helpers


def test_row_arrival_is_read_from_pressure_updates_and_falls_back_to_a_model() -> None:
    rows = [row(0, 15, 5000), row(1, 15, 5011), row(2, 15, 5022), row(3, 15, 5033)]
    # One upload at minute 3 plus 10 s showed the pressure of the row at minute 2.
    updates = [(at(3) + 10.0, 50.2)]
    arrival, observed, modelled, unmatched = replay.row_arrivals(rows, updates)
    assert arrival[at(0)] == arrival[at(1)] == arrival[at(2)] == at(3) + 10.0
    assert arrival[at(3)] == at(3) + replay.IDLE_ARRIVAL_S
    assert (observed, modelled, unmatched) == (3, 1, [])


def test_idle_rows_between_nights_are_rebuilt_from_unmatched_updates_only_outside_nights() -> None:
    night = make_night([(0, 9, 1, LYING)])
    inside = (at(5) + 20.0, 90.0)  # inside the night: ignored
    outside = (at(14) + 5.0, 50.5)  # the upload of minute 14 carries its own minute
    rows, arrival = replay.idle_rows_between_nights([night], [inside, outside])
    assert [r.t for r in rows] == [at(14)]
    assert rows[0].stage == 15 and rows[0].press == 5050 and arrival[at(14)] == outside[0]


def test_push_epoch_is_the_minute_before_the_one_it_arrives_in() -> None:
    assert replay.push_epoch(at(10) + 1.6) == at(9)


def test_bed_state_is_scored_as_presence_and_asleep() -> None:
    from types import SimpleNamespace

    from custom_components.openthings.sleep_engine import SleepEngine

    hub = replay.HubModel(SimpleNamespace(SleepEngine=SleepEngine), ["right"], {"right": None}, {"right": []})
    assert hub.bed_shown() is None  # nothing recorded yet
    states = [(at(0), "away"), (at(10), "awake_in_bed"), (at(20), "asleep"), (at(30), sc.UNAVAILABLE)]
    hub.timelines["right"]["bed"] = states
    shown = hub.bed_shown()["right"]
    minutes = (5, 15, 25, 35)
    assert [shown.in_bed.at(at(m)) for m in minutes] == ["off", "on", "on", sc.UNAVAILABLE]
    assert [shown.asleep.at(at(m)) for m in minutes] == ["off", "off", "on", sc.UNAVAILABLE]
