"""Shared builders for the shared-bed (dual mat) fusion tests."""

from __future__ import annotations

from typing import Any

from custom_components.openthings.sleep_engine import MinuteSample, NightSession, SleepEngine


def build_cuddle_lockout_pair(
    *,
    partner_stage: int = 1,
    interior_mvt: int = 6,
    interior_mic: int = 205,
    self_overlap_p: int = 7150,
    partner_overlap_p: int = 7020,
    post_stage: int = 1,
) -> tuple[Any, Any, int]:
    """Build synthetic shared-bed pair for Rule 5 positive and negative tests."""
    t0 = 1797055000
    self_eng = SleepEngine()
    partner_eng = SleepEngine()
    s_samples: dict[int, MinuteSample] = {}
    p_samples: dict[int, MinuteSample] = {}

    # 0..14: 15m calm stillness before overlap (self 61.0 mmHg, partner 76.5 mmHg asleep)
    for i in range(15):
        t = t0 + i * 60
        s_samples[t] = MinuteSample(
            t=t, stage=0, hr=67.5, hr_filtered=67.5, rr=18.5, rr_filtered=18.5,
            hrrr_gain=120, press_mean=6100, mvt_score=3, mic_rms=240,
        )
        p_samples[t] = MinuteSample(
            t=t, stage=1, hr=78.0, hr_filtered=78.0, rr=16.0, rr_filtered=16.0,
            hrrr_gain=120, press_mean=7650, mvt_score=6, mic_rms=220,
        )

    # 15: rollover transition tick
    t = t0 + 15 * 60
    s_samples[t] = MinuteSample(
        t=t, stage=0, hr=75.0, hr_filtered=75.0, rr=20.0, rr_filtered=20.0,
        hrrr_gain=120, press_mean=6914, mvt_score=105, mic_rms=15000,
    )
    p_samples[t] = MinuteSample(
        t=t, stage=partner_stage, hr=77.0, hr_filtered=77.0, rr=16.0, rr_filtered=16.0,
        hrrr_gain=120, press_mean=7320, mvt_score=28, mic_rms=12000,
    )

    # 16..48: 33m HR/RR lockout run labeled Awake (stage=0)
    for i in range(16, 49):
        t = t0 + i * 60
        s_samples[t] = MinuteSample(
            t=t, stage=0, hr=None, hr_filtered=None, rr=None, rr_filtered=None,
            hrrr_gain=0, press_mean=self_overlap_p, mvt_score=27 if i == 16 else interior_mvt,
            mic_rms=interior_mic,
        )
        p_samples[t] = MinuteSample(
            t=t, stage=partner_stage, hr=78.0, hr_filtered=78.0, rr=16.0, rr_filtered=16.0,
            hrrr_gain=120, press_mean=partner_overlap_p, mvt_score=7, mic_rms=200,
        )

    # 49..69: 21m post-overlap (partner rolls back at 51, self locks HR back on)
    for i in range(49, 70):
        t = t0 + i * 60
        still_over = i < 51
        s_samples[t] = MinuteSample(
            t=t,
            stage=post_stage,
            hr=None if still_over else 66.0,
            hr_filtered=None if still_over else 66.0,
            rr=None if still_over else 18.0,
            rr_filtered=None if still_over else 18.0,
            hrrr_gain=0 if still_over else 120,
            press_mean=self_overlap_p if still_over else 6590,
            mvt_score=6 if still_over else 2,
            mic_rms=200,
        )
        p_samples[t] = MinuteSample(
            t=t, stage=1, hr=77.0, hr_filtered=77.0, rr=16.0, rr_filtered=16.0,
            hrrr_gain=120, press_mean=partner_overlap_p if still_over else 7770,
            mvt_score=7, mic_rms=200,
        )

    sn = NightSession(
        night_id="2026-12-12_s", start_ts=t0, end_ts=t0 + 69 * 60,
        in_progress=False, completed=True, samples=s_samples,
        activity_summary={"awake": 49 * 60, "sleep_light": 21 * 60, "durationtosleep": 49 * 60},
    )
    pn = NightSession(
        night_id="2026-12-12_p", start_ts=t0, end_ts=t0 + 69 * 60,
        in_progress=False, completed=True, samples=p_samples,
    )
    self_eng.nights[sn.night_id] = sn
    partner_eng.nights[pn.night_id] = pn
    self_eng._recompute_night(sn)
    partner_eng._recompute_night(pn)
    return sn, partner_eng, t0
