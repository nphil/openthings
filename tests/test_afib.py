"""AFib probability metrics count asleep minutes only."""

from __future__ import annotations

from custom_components.openthings.const import EVENT_IN_BED
from custom_components.openthings.sleep_engine import MinuteSample, SleepEngine

T0 = 1_800_000_000


def _engine(afib_by_minute: dict[int, int | None], stage_by_minute: dict[int, int]) -> SleepEngine:
    eng = SleepEngine()
    eng.ingest_event(EVENT_IN_BED, T0)
    night = eng._latest_night()
    assert night is not None
    for minute in range(60):
        t = T0 + minute * 60
        night.samples[t] = MinuteSample(
            t=t,
            stage=stage_by_minute.get(minute, 1),
            hr=58.0,
            rr=14.0,
            afib_proba=afib_by_minute.get(minute),
        )
    eng._recompute_night(night)
    eng._bump_rev()
    return eng


def test_afib_counts_asleep_minutes_only() -> None:
    # Awake handling minutes 0-2 spike to 99 and must be ignored; asleep minutes
    # 20/21/22 are 10/60/85.
    stages = {0: 0, 1: 0, 2: 0}
    afib = {0: 99, 1: 95, 2: 90, 20: 10, 21: 60, 22: 85}
    eng = _engine(afib, stages)
    ov = eng.get_overview()
    row = ov["nights"][0]
    assert row["afib_max"] == 85
    assert row["afib_high_minutes"] == 2
    snap = eng.current_snapshot()
    assert snap["afib_probability"] == 85
    assert snap["afib_high_minutes"] == 2
    series = eng.get_night_detail()["series"]
    assert len(series["afib"]) == len(series["t"])
    assert series["afib"][0] == 99  # raw series is not filtered
    assert series["afib"][5] is None


def test_afib_none_when_no_asleep_values() -> None:
    eng = _engine({0: 99}, {0: 0})
    row = eng.get_overview()["nights"][0]
    assert row["afib_max"] is None
    assert row["afib_high_minutes"] == 0
    assert eng.current_snapshot()["afib_probability"] is None
