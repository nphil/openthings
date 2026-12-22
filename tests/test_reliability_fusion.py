"""Reliability tests for dual-mat fusion (Rule 5 gates, wake-up recount, fused snapshot)."""

from __future__ import annotations

import copy

from custom_components.openthings.dual_mat_fusion import build_fused_snapshot, fuse_night_session
from fusion_fixtures import build_cuddle_lockout_pair
from custom_components.openthings.sleep_engine import MinuteSample, SleepEngine

MAC = "aa:bb:cc:dd:ee:11"


build = build_cuddle_lockout_pair


def _recovered(sn, pe) -> int:
    return fuse_night_session(sn, pe, MAC).crosstalk["cuddle_lockout_epochs"]


def _retime(sn, pe, new_t):
    """Move row i (timestamp t0+i*60) to new_t(i) in both mats."""
    t0 = min(sn.samples)
    for night in (sn, pe.nights[next(iter(pe.nights))]):
        old = night.samples
        night.samples = {}
        for t, s in old.items():
            nt = new_t((t - t0) // 60)
            s.t = nt
            night.samples[nt] = s
        night.start_ts = min(night.samples)
        night.end_ts = max(night.samples)


def test_baseline_recovers_33() -> None:
    sn, pe, _ = build()
    assert _recovered(sn, pe) == 33


def test_h_post_window_is_bounded_by_elapsed_time() -> None:
    sn, pe, t0 = build()
    for i in range(50, 70):
        sn.samples.pop(t0 + i * 60)
    for i in range(90, 99):
        sn.samples[t0 + i * 60] = MinuteSample(
            t=t0 + i * 60, stage=1, hr=66.0, hr_filtered=66.0, rr=18.0, rr_filtered=18.0,
            hrrr_gain=120, press_mean=6590, mvt_score=2, mic_rms=200,
        )
    sn.end_ts = t0 + 98 * 60
    assert _recovered(sn, pe) == 0


def test_h_pre_window_is_bounded_by_elapsed_time() -> None:
    sn, pe, t0 = build()
    # Pre-run rows spaced 290 s: only ~4 of them fall in the last 15 minutes.
    _retime(sn, pe, lambda i: t0 + i * 60 if i >= 15 else t0 + 15 * 60 - (15 - i) * 290)
    assert _recovered(sn, pe) == 0


def test_h_run_length_cap_is_bounded_by_elapsed_time() -> None:
    sn, pe, t0 = build()
    # 33 lockout rows at 180 s spacing = 96 min, above the 90 min cap.
    def nt(i):
        if i < 16:
            return t0 + i * 60
        if i <= 48:
            return t0 + 16 * 60 + (i - 16) * 180
        return t0 + 16 * 60 + 33 * 180 + (i - 49) * 60
    _retime(sn, pe, nt)
    assert _recovered(sn, pe) == 0


def test_h2_calm_requires_movement_coverage() -> None:
    sn, pe, t0 = build()
    for i in range(18, 49):
        sn.samples[t0 + i * 60].mvt_score = None
    assert _recovered(sn, pe) == 0


def test_j_rule5_recounts_wakeups_from_samples() -> None:
    sn, pe, t0 = build()
    for i in range(16):  # sleep before the run, rollover tick included
        sn.samples[t0 + i * 60].stage = 1
    sn.activity_summary = {"awake": 34 * 60, "sleep_light": 36 * 60}
    sn.night_events = {"wakeupcount": 1}
    view = fuse_night_session(sn, pe, MAC)
    assert view.crosstalk["cuddle_lockout_epochs"] > 0
    assert view.withings_score["metrics"]["wakeup_count"] == 0


def test_j_recount_replaces_stale_firmware_count() -> None:
    sn, pe, t0 = build()
    for i in range(15):  # rollover tick at row 15 stays awake: one real wake-up
        sn.samples[t0 + i * 60].stage = 1
    sn.activity_summary = {"awake": 34 * 60, "sleep_light": 36 * 60}
    sn.night_events = {"wakeupcount": 3}
    view = fuse_night_session(sn, pe, MAC)
    assert view.withings_score["metrics"]["wakeup_count"] == 1


def test_t_fused_snapshot_reports_fused_time_to_sleep() -> None:
    sn, pe, t0 = build()
    eng = SleepEngine()
    eng.nights[sn.night_id] = sn
    snap = build_fused_snapshot(eng, pe, MAC)
    assert snap["crosstalk"]["cuddle_lockout_epochs"] == 33
    assert snap["time_to_sleep_minutes"] == 16



# ---- R1-R4 ---------------------------------------------------------------


def _ms(t, **kw) -> MinuteSample:
    base = dict(
        stage=1, hr=60.0, hr_filtered=60.0, rr=15.0, rr_filtered=15.0,
        hrrr_gain=120, press_mean=7000, mvt_score=3, mic_rms=200,
    )
    base.update(kw)
    return MinuteSample(t=t, **base)


def _pair(self_samples, partner_samples):
    from custom_components.openthings.sleep_engine import NightSession

    def mk(nid, samples):
        ts = sorted(s.t for s in samples)
        return NightSession(
            night_id=nid, start_ts=ts[0], end_ts=ts[-1], in_progress=False, completed=True,
            samples={s.t: s for s in samples},
        )

    sn, pn = mk("s", self_samples), mk("p", partner_samples)
    se_, pe_ = SleepEngine(), SleepEngine()
    se_.nights[sn.night_id] = sn
    pe_.nights[pn.night_id] = pn
    se_._recompute_night(sn)
    pe_._recompute_night(pn)
    return sn, pe_


def test_r1_snoring_fallback_needs_self_breathing_probability() -> None:
    from custom_components.openthings.dual_mat_fusion import _should_reassign_snoring

    t = 1797000000
    me = _ms(t, snoring=60, mic_rms=None, breathing_prob=None, hrrr_gain=2)
    other = _ms(t, snoring=60, mic_rms=None, breathing_prob=60, hrrr_gain=0)
    assert _should_reassign_snoring(me, other) is False


def test_r2_missing_movement_is_not_calm() -> None:
    from custom_components.openthings.dual_mat_fusion import _is_partner_motion_burst

    t = 1797000000
    assert _is_partner_motion_burst(_ms(t, mvt_score=None), _ms(t, mvt_score=80)) is False


def test_r2_spike_neighbours_must_be_adjacent_in_time() -> None:
    t0 = 1797000000
    offs = [-1200, -600, 0, 600, 1200]
    me = [_ms(t0 + o, hr=95.0 if o == 0 else 60.0) for o in offs]
    other = [_ms(t0 + o, mvt_score=80 if o == 0 else 3) for o in offs]
    sn, pe = _pair(me, other)
    view = fuse_night_session(sn, pe, MAC)
    assert view.crosstalk["partner_motion_vital_filtered"] == 0


def test_r3_smoothing_alone_does_not_make_a_ghost() -> None:
    """The median of 70, 75, 65, 70 is 70, the partner's rate; the readings themselves differ."""
    t0 = 1797000000
    me = [_ms(t0 + i * 60, hr=hr, hrrr_gain=g) for i, (hr, g) in enumerate(((70.0, 1), (75.0, 2), (65.0, 2), (70.0, 1)))]
    other = [_ms(t0 + i * 60, hr=70.0, hrrr_gain=0) for i in range(4)]
    sn, pe = _pair(me, other)
    assert fuse_night_session(sn, pe, MAC).crosstalk["ghost_hr_epochs"] == 0


def test_r1_unknown_gain_does_not_decide_who_snored() -> None:
    from custom_components.openthings.dual_mat_fusion import _should_reassign_snoring

    t = 1797000000
    me = _ms(t, snoring=60, mic_rms=2000, breathing_prob=20, hrrr_gain=255)
    other = _ms(t, snoring=60, mic_rms=2000, breathing_prob=20, hrrr_gain=0)
    assert _should_reassign_snoring(me, other) is False


def test_r3_ghost_bleed_needs_comparable_breathing() -> None:
    t0 = 1797000000
    me = [_ms(t0 + i * 60, hr=60.0, rr=None, rr_filtered=None, hrrr_gain=2) for i in range(4)]
    other = [_ms(t0 + i * 60, hr=60.5, rr=15.0, hrrr_gain=0) for i in range(4)]
    sn, pe = _pair(me, other)
    view = fuse_night_session(sn, pe, MAC)
    assert view.crosstalk["ghost_hr_epochs"] == 0
