"""WP3 presence freshness helpers (pure; run without Home Assistant)."""

from __future__ import annotations

from custom_components.openthings.presence import (
    STALE_EMPTY_S,
    STALE_IN_BED_S,
    mat_is_stale,
    newer_presence,
    shared_bed_available,
    shared_bed_in_bed,
)

NOW = 1_800_000_000.0


def test_never_seen_mat_is_not_stale():
    assert mat_is_stale(0.0, True, NOW) is False
    assert mat_is_stale(0.0, False, NOW) is False


def test_sleeping_mat_survives_normal_30_min_report_gap():
    assert mat_is_stale(NOW - 33 * 60, True, NOW) is False
    assert mat_is_stale(NOW - STALE_IN_BED_S, True, NOW) is False


def test_occupied_mat_stale_after_45_min():
    assert mat_is_stale(NOW - STALE_IN_BED_S - 1, True, NOW) is True


def test_empty_mat_stale_after_10_min():
    assert mat_is_stale(NOW - 9 * 60, False, NOW) is False
    assert mat_is_stale(NOW - STALE_EMPTY_S - 1, False, NOW) is True


def test_same_silence_is_stale_only_when_empty():
    # 20 min of silence: fine while sleeping, stale while empty.
    last = NOW - 20 * 60
    assert mat_is_stale(last, True, NOW) is False
    assert mat_is_stale(last, False, NOW) is True


def test_shared_bed_unavailable_until_both_seen():
    assert shared_bed_available([(NOW - 60, True), (0.0, False)], 2, NOW) is False
    assert shared_bed_available([(NOW - 60, True), (NOW - 60, False)], 2, NOW) is True


def test_shared_bed_unavailable_if_any_member_stale():
    fresh = (NOW - 60, True)
    stale = (NOW - 3 * 3600, True)
    assert shared_bed_available([fresh, stale], 2, NOW) is False


def test_shared_bed_unavailable_if_member_missing_or_single():
    assert shared_bed_available([(NOW - 60, True)], 2, NOW) is False
    assert shared_bed_available([(NOW - 60, True)], 1, NOW) is False


def test_shared_bed_modes():
    assert shared_bed_in_bed("anyone", [True, False]) is True
    assert shared_bed_in_bed("both", [True, False]) is False
    assert shared_bed_in_bed("both", [True, True]) is True
    assert shared_bed_in_bed("both", [True]) is False
    assert shared_bed_in_bed("anyone", []) is None


def test_mirror_with_later_exit_event_wins():
    # Archive says in bed at t=1000; mirror saw the exit at t=1500.
    assert newer_presence(1000, 1500, False) == (False, 1500)


def test_mirror_not_later_keeps_current_presence():
    assert newer_presence(1500, 1500, False) is None
    assert newer_presence(1500, 1000, True) is None
