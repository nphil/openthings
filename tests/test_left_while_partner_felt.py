"""Shared bed: the sleeper left, the partner lies close, and the mat goes on reporting someone in bed.

Covered: the sleeper left and is reported late, lies against the partner, sits up against the headboard,
and the partner gets in first.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_partner_signal import EMPTY_A, EMPTY_B, LYING_A, LYING_B, _feed, _minute, _two_in_bed

from custom_components.openthings.const import EVENT_OUT_OF_BED
from custom_components.openthings.dual_mat_fusion import (
    fuse_night_session,
    fused_overview_row,
    live_partner_signal,
)
from custom_components.openthings.sleep_engine import SleepEngine

GONE_A = EMPTY_A + 1000  # 16 % of the lying load: the partner's arm
N = 40  # both lie asleep until this minute


def _judge(a: SleepEngine, b: SleepEngine) -> None:
    for own, other in ((a, b), (b, a)):
        own.set_partner_signal(live_partner_signal(own, other))


def _asleep_together() -> tuple[SleepEngine, SleepEngine]:
    a, b = _two_in_bed()
    for eng in (a, b):
        eng.mat_ends_stay = True
    _feed(a, 1, [(1, 80 + n % 4, 18, LYING_A) for n in range(N - 1)])
    _feed(b, 4, [(1, 64 + n % 3, 15, LYING_B) for n in range(N - 4)])
    _judge(a, b)
    return a, b


def _after(a: SleepEngine, b: SleepEngine, minutes: int, press: int, hr: float, rr: float, partner_press: int = LYING_B) -> None:
    _feed(a, N, [(1, hr, rr, press)] * minutes)
    _feed(b, N, [(1, 65, 15, partner_press)] * minutes)
    _judge(a, b)


def test_a_mat_set_off_by_the_partner_is_corrected_in_the_report_only() -> None:
    a, b = _two_in_bed()
    a.load_ref_hist = [LYING_A - EMPTY_A] * 3
    _feed(a, 1, [(0, 65, 15, GONE_A)] * 60)
    _feed(b, 4, [(0, 65, 15, LYING_B)] * 57)
    _judge(a, b)
    # He may get in at any moment, and the mat would not say so.
    assert a.in_bed is True

    _feed(a, 61, [(1, 80 + n % 4, 18, LYING_A) for n in range(60)])
    _feed(b, 61, [(1, 64 + n % 3, 15, LYING_B) for n in range(60)])
    for eng, empty in ((a, EMPTY_A), (b, EMPTY_B)):
        _feed(eng, 121, [(15, 0, 0, empty)] * 3)  # both up: every night ends with an empty mat
    night = a._latest_night()
    view = fuse_night_session(night, b, "partner")
    assert view.night.start_ts == _minute(61)
    assert {view.night.samples[_minute(n)].stage for n in range(4, 61)} == {15}
    assert view.withings_score["metrics"]["time_in_bed_s"] == 60 * 60


def test_both_on_the_partners_mat_at_first_stay_in_bed_in_the_report() -> None:
    a, b = _two_in_bed()
    _feed(a, 1, [(0, 65, 15, GONE_A)] * 60)
    _feed(b, 4, [(0, 65, 15, LYING_B + 2500)] * 57)  # heavier than the partner alone later
    _feed(a, 61, [(1, 80 + n % 4, 18, LYING_A) for n in range(60)])
    _feed(b, 61, [(1, 64 + n % 3, 15, LYING_B) for n in range(60)])
    for eng, empty in ((a, EMPTY_A), (b, EMPTY_B)):
        _feed(eng, 121, [(15, 0, 0, empty)] * 3)
    night = a._latest_night()
    view = fuse_night_session(night, b, "partner")
    assert view.night.start_ts == night.start_ts
    assert view.night.samples[_minute(30)].stage == 0


def test_the_night_ends_when_the_sleeper_left() -> None:
    a, b = _asleep_together()
    _after(a, b, 38, GONE_A, 65, 15)
    a.ingest_event(EVENT_OUT_OF_BED, _minute(N + 38))
    _feed(a, N + 38, [(15, 0, 0, EMPTY_A)] * 3)
    night = a._latest_night()
    night.night_events["durationtobedout"] = 38 * 60  # the mat's own idea of getting up
    view = fuse_night_session(night, b, "partner")
    assert view.withings_score["metrics"]["duration_to_wakeup_s"] == 0
    assert view.night.end_ts == fused_overview_row(night, view)["end_ts"] == _minute(N)
    assert view.withings_score["metrics"]["awake_s"] == 0
    assert night.samples[_minute(N + 5)].stage == 1 and night.end_ts == _minute(N + 38)  # the stored night is untouched
