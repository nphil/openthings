"""Sleep Score, Recovery and efficiency on short nights, naps and missing data (B14)."""

from __future__ import annotations

from types import SimpleNamespace

from custom_components.openthings import sleep_engine as se
from custom_components.openthings.dual_mat_fusion import freeze_fusion_input, fuse_frozen, fuse_night_session
from custom_components.openthings.sleep_engine import MinuteSample, NightSession

DAY = 86400
T = 1765864800  # start of the first night
H = 3600


def night(start: int, *runs: tuple[int, int], **summary: float) -> NightSession:
    """A finished night from (stage, minutes) runs."""
    samples: dict[int, MinuteSample] = {}
    ts = start
    for stage, minutes in runs:
        for _ in range(minutes):
            samples[ts] = MinuteSample(
                t=ts, stage=stage, hr=60.0, hr_filtered=60.0, rr=15.0, rr_filtered=15.0, mvt_score=3
            )
            ts += 60
    return NightSession(
        night_id=str(start), start_ts=start, end_ts=ts, completed=True, samples=samples,
        activity_summary=dict(summary),
    )


def stay(start: int, hours: float) -> NightSession:
    return NightSession(night_id=str(start), start_ts=start, end_ts=start + int(hours * H), completed=True)


def week() -> list[NightSession]:
    return [stay(T + i * DAY, 8) for i in range(6)]


def test_a_nap_does_not_make_the_next_nights_irregular() -> None:
    nights = week()
    tonight = stay(T + 6 * DAY, 8)
    morning_nap = stay(T + 5 * DAY + 8 * H + 1800, 3)
    evening_nap = stay(T + 6 * DAY - 4 * H, 1.5)
    peers = [*nights, morning_nap, evening_nap, tonight]
    assert se._regularity_score(tonight, peers) == 100.0
    assert [n.night_id for n in se.regularity_peers(tonight, peers)] == [n.night_id for n in nights]


def test_a_real_short_night_still_counts_as_a_bedtime() -> None:
    nights = week()
    short = stay(T + 6 * DAY + 3 * H, 3.5)  # to bed 3 h late, 16 h or more from any other night
    later = stay(T + 7 * DAY, 8)
    assert short in se.regularity_peers(later, [*nights, short, later])
    assert se._regularity_score(short, [*nights, short]) < 100.0


def test_a_nap_has_no_regularity_on_a_shared_bed_either() -> None:
    nights = week()
    nap = night(T + 5 * DAY + 8 * H + 1800, (1, 60), (2, 40))
    peers = [*nights, nap]
    alone = se.compute_withings_score(nap, peers)
    assert "regularity" not in alone["pillars"]
    partner = SimpleNamespace(nights={})
    live = fuse_night_session(nap, partner, "p", peer_nights=peers)
    frozen = fuse_frozen(freeze_fusion_input(nap, partner, peers), "p")
    assert frozen.withings_score == live.withings_score
    assert "regularity" not in frozen.withings_score["pillars"]


def test_deep_and_rem_count_in_minutes_not_as_a_share_of_a_short_night() -> None:
    # 137 min asleep, more than half of it deep and REM
    short = night(T, (1, 62), (2, 61), (3, 14))
    assert se.compute_withings_score(short)["pillars"]["depth"] == 41.7  # 75 of 180 min
    full = night(T, (1, 270), (2, 81), (3, 99))
    assert se.compute_withings_score(full)["pillars"]["depth"] == 100.0
    assert se.compute_recovery_score(full)["pillars"]["architecture"] == 100.0
    # light sleep past 7.5 h takes nothing away
    long = night(T, (1, 390), (2, 81), (3, 99))
    assert se.compute_withings_score(long)["pillars"]["depth"] == 100.0


def test_efficiency_counts_awake_time_before_and_after_the_sleep() -> None:
    n = night(T, (0, 120), (1, 240), (0, 120))
    m = se.compute_withings_score(n)["metrics"]
    assert m["efficiency"] == 50.0


def test_recovery_leaves_out_missing_breathing_data() -> None:
    runs = ((1, 270), (2, 81), (3, 99))
    missing = se.compute_recovery_score(night(T, *runs, apnea_hypopnea_index=-1))
    assert "breathing_acoustics" not in missing["pillars"]
    measured = se.compute_recovery_score(night(T, *runs, apnea_hypopnea_index=0.0))
    assert measured["pillars"]["breathing_acoustics"] == 100.0
    assert missing["score"] < measured["score"]


def test_without_sleep_there_is_nothing_to_score() -> None:
    n = night(T, (0, 60))
    score = se.compute_withings_score(n)
    assert score["score"] is None and score["pillars"] == {}
    assert score["metrics"]["efficiency"] == 0.0 and score["metrics"]["hr_dip_pct"] is None
    assert se.compute_recovery_score(n) == {"score": None, "pillars": {}, "insights": []}
    dozed_off = night(T, (0, 60), (1, 20))
    assert se.compute_withings_score(dozed_off)["score"] is not None
    # A score from the vendor's own history stays, whatever its minutes say.
    assert se.compute_withings_score(night(T, (0, 60), **{se.IMPORTED_SCORE_KEY: 71}))["score"] == 71


def test_a_running_night_is_scored_from_three_hours_of_sleep() -> None:
    n = night(T, (0, 20), (1, 179))
    n.completed = False
    assert n.in_progress
    assert se.compute_withings_score(n)["score"] is None and se.compute_recovery_score(n)["score"] is None
    last = max(n.samples) + 60
    n.samples[last] = MinuteSample(t=last, stage=1, hr=60.0, rr=15.0)
    assert se.compute_withings_score(n)["score"] and se.compute_recovery_score(n)["score"]
