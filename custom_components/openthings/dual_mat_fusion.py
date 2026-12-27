"""Non-destructive hub-side dual-mat cross-correlation fusion for shared beds.

When two WSM02 sleep mats share a bed_id (Left + Right), mechanical vibrations,
ballistocardiographic pulses, and acoustic snoring energy can bleed across the
mattress. This module pairs both SleepEngine instances read-only at query time
and produces fused snapshots, night details, and multi-night overviews without
mutating raw MinuteSample records stored on disk.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, replace
import statistics
from types import SimpleNamespace
from typing import Any

from .const import MAX_STORED_NIGHTS, SLEEP_STAGE_MAP
from .presence import STALE_IN_BED_S
from .sleep_engine import (
    MinuteSample,
    NightSession,
    SleepEngine,
    _derive_night_metrics,
    _opt_int,
    _valid_hr,
    _valid_hrv,
    _valid_rr,
    compute_recovery_score,
    compute_withings_score,
    history_page,
    regularity_peers,
    vitals_coverage,
)

# Timestamp alignment window between partner mats (seconds).
EPOCH_MATCH_WINDOW_S = 60

# Rule 1: Snoring attribution thresholds.
SNORE_MIC_DOMINANCE_RATIO = 1.25
SNORE_SECONDARY_MARGIN = 15.0

# Rule 2: Partner-motion crosstalk dampening thresholds.
PARTNER_MOTION_MIN_SCORE = 25
PARTNER_MOTION_RATIO = 2.5
SELF_CALM_MAX_MVT = 12
MOTION_HR_SPIKE_BPM = 12.0
MOTION_RR_SPIKE_BRM = 4.0
NEIGHBOR_MAX_GAP_S = 180

# `hrrr_gain`: the mat's amplifier step. 0 is the lowest (strong signal), 2 the highest (weak);
# 255 means the step changed within the minute and says nothing about the signal.
GAIN_WEAK = 2

# Rule 3: Ghost heartbeat / bleed-through rejection thresholds.
GHOST_HR_DIFF_MAX = 1.5
GHOST_RR_DIFF_MAX = 1.0
GHOST_MIN_CONSECUTIVE = 2

# Rule 4: Shared-bed partner-side drift ("cuddle gap") bridging thresholds.
CUDDLE_GAP_MIN_EPOCHS = 2
CUDDLE_GAP_MAX_EPOCHS = 25
CUDDLE_MAX_STEP_GAP_S = 300
CUDDLE_SELF_DELTA_MIN_MMHG = 2.5
CUDDLE_PARTNER_DELTA_MIN_MMHG = 2.5
CUDDLE_PARTNER_IN_BED_MIN_RATIO = 0.75
CUDDLE_FLANK_WINDOW = 8

# Rule 5: Partner-cuddle HR-lockout recovery thresholds.
CUDDLE_LOCKOUT_MIN_EPOCHS = 10
CUDDLE_LOCKOUT_MAX_EPOCHS = 90
CUDDLE_LOCKOUT_PARTNER_ASLEEP_MIN_RATIO = 0.80
CUDDLE_LOCKOUT_DELTA_MIN_MMHG = 3.0
CUDDLE_LOCKOUT_PRESSURE_SPREAD_MAX_MMHG = 3.0
CUDDLE_LOCKOUT_MVT_MEDIAN_MAX = 12.0
CUDDLE_LOCKOUT_MVT_CALM_MAX = 25
CUDDLE_LOCKOUT_MVT_CALM_MIN_RATIO = 0.85
CUDDLE_LOCKOUT_MVT_BURST_MAX = 50
CUDDLE_LOCKOUT_MVT_COVERAGE_MIN_RATIO = 0.80
CUDDLE_LOCKOUT_MIC_MEDIAN_MAX = 1200.0
CUDDLE_LOCKOUT_POST_ASLEEP_WINDOW = 15
CUDDLE_LOCKOUT_POST_ASLEEP_MIN = 10
CUDDLE_LOCKOUT_PRE_WINDOW = 15
CUDDLE_LOCKOUT_FLANK_WINDOW = 10


def _raw_valid_hr(sample: MinuteSample) -> float | None:
    val = sample.hr if sample.hr is not None else sample.hr_filtered
    return val if _valid_hr(val, sample.stage) else None


def _raw_valid_rr(sample: MinuteSample) -> float | None:
    val = sample.rr if sample.rr is not None else sample.rr_filtered
    return val if _valid_rr(val, sample.stage) else None


def _effective_hr(sample: MinuteSample) -> float | None:
    val = sample.hr_filtered if sample.hr_filtered is not None else sample.hr
    return val if _valid_hr(val, sample.stage) else None


def _effective_rr(sample: MinuteSample) -> float | None:
    val = sample.rr_filtered if sample.rr_filtered is not None else sample.rr
    return val if _valid_rr(val, sample.stage) else None


def _build_partner_index(
    partner_engine: SleepEngine,
    start_ts: int,
    end_ts: int,
) -> dict[int, list[MinuteSample]]:
    """Index partner samples overlapping [start_ts - 60, end_ts + 60] by 60s bucket."""
    lo = start_ts - EPOCH_MATCH_WINDOW_S
    hi = end_ts + EPOCH_MATCH_WINDOW_S
    buckets: dict[int, list[MinuteSample]] = {}
    for pnight in partner_engine.nights.values():
        if pnight.end_ts < lo or pnight.start_ts > hi:
            continue
        for ts, psample in pnight.samples.items():
            if lo <= ts <= hi:
                b = ts // 60
                buckets.setdefault(b, []).append(psample)
    return buckets


def _match_partner_sample(
    ts: int,
    buckets: dict[int, list[MinuteSample]],
) -> MinuteSample | None:
    """Find the closest partner MinuteSample within EPOCH_MATCH_WINDOW_S."""
    b = ts // 60
    best: MinuteSample | None = None
    best_dt = EPOCH_MATCH_WINDOW_S + 1
    for kb in (b - 1, b, b + 1):
        candidates = buckets.get(kb)
        if not candidates:
            continue
        for cand in candidates:
            dt = abs(cand.t - ts)
            if dt < best_dt:
                best_dt = dt
                best = cand
    return best


def _gain_step(sample: MinuteSample) -> int | None:
    """Amplifier step of the minute (0 strong signal to 2 weak), or None when it is not known."""
    gain = sample.hrrr_gain
    return gain if gain is not None and 0 <= gain <= GAIN_WEAK else None


def _better_coupled(sample: MinuteSample, than: MinuteSample) -> bool:
    """The first mat needed less amplification than the second in this minute."""
    a, b = _gain_step(sample), _gain_step(than)
    return a is not None and b is not None and a < b


def _snore_dominance_secondary(sample: MinuteSample, other: MinuteSample) -> float:
    """Secondary pneumatic + breathing cue score used only when mic_rms is close."""
    bp = float(sample.breathing_prob or 0)
    gain_bonus = 20.0 if _better_coupled(sample, other) else 0.0
    mvt_bonus = min(30.0, float(sample.mvt_score or 0)) * 0.5
    return bp + gain_bonus + mvt_bonus


def _should_reassign_snoring(self_s: MinuteSample, partner_s: MinuteSample) -> bool:
    """Return True if partner is clearly the primary snorer for this shared epoch."""
    if self_s.stage == 15 or partner_s.stage == 15:
        return False
    if not (self_s.snoring and self_s.snoring > 0 and partner_s.snoring and partner_s.snoring > 0):
        return False

    s_mic = self_s.mic_rms
    p_mic = partner_s.mic_rms
    if s_mic is not None and p_mic is not None and s_mic > 0 and p_mic > 0:
        if p_mic >= s_mic * SNORE_MIC_DOMINANCE_RATIO:
            return True
        if s_mic >= p_mic * SNORE_MIC_DOMINANCE_RATIO:
            return False
        # Close acoustic RMS (within 25%): apply symmetric secondary tie-breaker.
        return _snore_dominance_secondary(partner_s, self_s) >= (
            _snore_dominance_secondary(self_s, partner_s) + SNORE_SECONDARY_MARGIN
        )

    # Fallback when mic_rms is unavailable: require strong breathing + better coupling.
    if self_s.breathing_prob is None or partner_s.breathing_prob is None:
        return False
    s_bp = self_s.breathing_prob
    p_bp = partner_s.breathing_prob
    return p_bp >= 40 and s_bp <= 10 and _better_coupled(partner_s, self_s)


def _is_partner_motion_burst(self_s: MinuteSample, partner_s: MinuteSample) -> bool:
    """Return True when partner moves sharply while self is calm in bed."""
    if self_s.stage == 15:
        return False
    p_mvt = partner_s.mvt_score
    if p_mvt is None or p_mvt < PARTNER_MOTION_MIN_SCORE:
        return False
    s_mvt = self_s.mvt_score
    if s_mvt is None:
        return False
    if s_mvt > SELF_CALM_MAX_MVT:
        return False
    return float(p_mvt) >= max(float(PARTNER_MOTION_MIN_SCORE), PARTNER_MOTION_RATIO * max(1.0, float(s_mvt)))


def _is_ghost_bleed_candidate(self_s: MinuteSample, partner_s: MinuteSample) -> bool:
    """Return True when weakly coupled self vitals mirror strongly coupled partner."""
    if self_s.stage == 15 or partner_s.stage == 15:
        return False
    if _gain_step(self_s) != GAIN_WEAK or not _better_coupled(partner_s, self_s):
        return False

    # The smoothed rates can meet the partner's by chance, so the mat's own readings must match too.
    for rate, limit in (
        (_effective_hr, GHOST_HR_DIFF_MAX),
        (_raw_valid_hr, GHOST_HR_DIFF_MAX),
        (_effective_rr, GHOST_RR_DIFF_MAX),
        (_raw_valid_rr, GHOST_RR_DIFF_MAX),
    ):
        own, partner = rate(self_s), rate(partner_s)
        if own is None or partner is None or abs(own - partner) > limit:
            return False
    return True


def _recompute_filtered_vitals(samples: dict[int, MinuteSample]) -> None:
    """Recompute 3-point median hr_filtered and rr_filtered on an ephemeral sample map."""
    ordered_ts = sorted(samples)
    valid_hr_pts: list[tuple[int, float]] = []
    valid_rr_pts: list[tuple[int, float]] = []
    for t in ordered_ts:
        s = samples[t]
        s.hr_filtered = None
        s.rr_filtered = None
        if _valid_hr(s.hr, s.stage) and s.hr is not None:
            valid_hr_pts.append((t, s.hr))
        if _valid_rr(s.rr, s.stage) and s.rr is not None:
            valid_rr_pts.append((t, s.rr))

    for series, attr in ((valid_hr_pts, "hr_filtered"), (valid_rr_pts, "rr_filtered")):
        vals = [v for _, v in series]
        for idx, (t, _) in enumerate(series):
            lo = max(0, idx - 1)
            hi = min(len(vals), idx + 2)
            setattr(samples[t], attr, round(statistics.median(vals[lo:hi]), 1))


def _percentile(vals: list[float], p: float) -> float:
    """Return linear-interpolated percentile p in [0, 1] for a non-empty list."""
    ordered = sorted(vals)
    if len(ordered) == 1:
        return ordered[0]
    pos = max(0.0, min(1.0, p)) * (len(ordered) - 1)
    lo = int(pos)
    hi = min(len(ordered) - 1, lo + 1)
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _detect_cuddle_gap_runs(
    ordered: list[MinuteSample],
    matched: list[MinuteSample | None],
) -> tuple[dict[int, int], int]:
    """Detect interior stage=15 ('Empty') gaps caused by rolling onto partner's side.

    Confirms a mirror-image pressure transfer across either the entry or exit
    boundary of the gap (self pressure drops while partner pressure rises, or
    self jumps back up while partner drops at the exact return boundary) while
    the partner remains continuously in bed.
    """
    n = len(ordered)
    if n < CUDDLE_GAP_MIN_EPOCHS + 2:
        return {}, 0

    max_span_s = (CUDDLE_GAP_MAX_EPOCHS + 2) * 60
    targets: dict[int, int] = {}
    run_count = 0
    idx = 0
    while idx < n:
        if ordered[idx].stage != 15:
            idx += 1
            continue
        s_idx = idx
        e_idx = idx
        has_upload_hole = False
        while (
            e_idx + 1 < n
            and ordered[e_idx + 1].stage == 15
            and (ordered[e_idx + 1].t - ordered[s_idx].t) <= max_span_s
        ):
            if (ordered[e_idx + 1].t - ordered[e_idx].t) > CUDDLE_MAX_STEP_GAP_S:
                has_upload_hole = True
            e_idx += 1
        idx = e_idx + 1

        run_len = e_idx - s_idx + 1
        if run_len < CUDDLE_GAP_MIN_EPOCHS or run_len > CUDDLE_GAP_MAX_EPOCHS:
            continue
        if s_idx == 0 or e_idx == n - 1:
            continue
        prev_occ = ordered[s_idx - 1]
        next_occ = ordered[e_idx + 1]
        if prev_occ.stage == 15 or next_occ.stage == 15:
            continue
        if (next_occ.t - prev_occ.t) > max_span_s:
            continue
        # Never bridge across a real out-of-bed idle period with a > 5 min upload hole.
        if (
            has_upload_hole
            or (ordered[s_idx].t - prev_occ.t) > CUDDLE_MAX_STEP_GAP_S
            or (next_occ.t - ordered[e_idx].t) > CUDDLE_MAX_STEP_GAP_S
        ):
            continue

        gap_partners = [
            matched[i]
            for i in range(s_idx, e_idx + 1)
            if matched[i] is not None and matched[i].stage != 15
        ]
        if len(gap_partners) / run_len < CUDDLE_PARTNER_IN_BED_MIN_RATIO:
            continue

        self_gap_p = [
            ordered[i].press_mean / 100.0
            for i in range(s_idx, e_idx + 1)
            if ordered[i].press_mean is not None
        ]
        partner_gap_p = [
            p.press_mean / 100.0
            for p in gap_partners
            if p is not None and p.press_mean is not None
        ]
        if not self_gap_p or not partner_gap_p:
            continue

        # Use p25 of self pressure and p75 of partner pressure inside the gap so
        # a 1-2 minute firmware re-entry lag at the gap tail doesn't hide the shift.
        self_gap_low = _percentile(self_gap_p, 0.25)
        partner_gap_high = _percentile(partner_gap_p, 0.75)

        # Pre-gap occupied flank
        self_pre_p: list[float] = []
        partner_pre_p: list[float] = []
        j = s_idx - 1
        while (
            j >= 0
            and len(self_pre_p) < CUDDLE_FLANK_WINDOW
            and ordered[j].stage != 15
            and (ordered[j + 1].t - ordered[j].t) <= NEIGHBOR_MAX_GAP_S
        ):
            if ordered[j].press_mean is not None:
                self_pre_p.append(ordered[j].press_mean / 100.0)
            pm = matched[j]
            if pm is not None and pm.stage != 15 and pm.press_mean is not None:
                partner_pre_p.append(pm.press_mean / 100.0)
            j -= 1

        # Post-gap occupied flank
        self_post_p: list[float] = []
        partner_post_p: list[float] = []
        j = e_idx + 1
        while (
            j < n
            and len(self_post_p) < CUDDLE_FLANK_WINDOW
            and ordered[j].stage != 15
            and (ordered[j].t - ordered[j - 1].t) <= NEIGHBOR_MAX_GAP_S
        ):
            if ordered[j].press_mean is not None:
                self_post_p.append(ordered[j].press_mean / 100.0)
            pm = matched[j]
            if pm is not None and pm.stage != 15 and pm.press_mean is not None:
                partner_post_p.append(pm.press_mean / 100.0)
            j += 1

        entry_mirror = False
        if len(self_pre_p) >= 2 and len(partner_pre_p) >= 2:
            entry_self_drop = statistics.median(self_pre_p) - self_gap_low
            entry_partner_rise = partner_gap_high - statistics.median(partner_pre_p)
            entry_mirror = (
                entry_self_drop >= CUDDLE_SELF_DELTA_MIN_MMHG
                and entry_partner_rise >= CUDDLE_PARTNER_DELTA_MIN_MMHG
            )

        exit_mirror = False
        if len(self_post_p) >= 2 and len(partner_post_p) >= 2:
            exit_self_rise = statistics.median(self_post_p) - self_gap_low
            exit_partner_drop = partner_gap_high - statistics.median(partner_post_p)
            # Confirm partner did not actually lose pressure during the gap vs pre-gap
            partner_not_lower = (
                not partner_pre_p
                or partner_gap_high >= statistics.median(partner_pre_p) - 1.5
            )
            exit_mirror = (
                partner_not_lower
                and exit_self_rise >= CUDDLE_SELF_DELTA_MIN_MMHG
                and exit_partner_drop >= CUDDLE_PARTNER_DELTA_MIN_MMHG
            )

        if not (entry_mirror or exit_mirror):
            continue

        # Bridge as Awake only when flanked on both sides by Awake; otherwise Light sleep.
        target_stage = 0 if (prev_occ.stage == 0 and next_occ.stage == 0) else 1
        for i in range(s_idx, e_idx + 1):
            targets[ordered[i].t] = target_stage
        run_count += 1

    return targets, run_count


def _detect_cuddle_hr_lockout_runs(
    ordered: list[MinuteSample],
    matched: list[MinuteSample | None],
) -> tuple[dict[int, int], int]:
    """Rule 5: Detect partner-cuddle HR-lockout runs falsely labeled Awake (stage 0).

    When a sleeping partner shifts weight onto self's mat (cuddling/overlapping),
    dual-body ballistocardiogram interference can blank out HR/RR extraction
    (hr=None, rr=None), causing WSM02 firmware to default to Awake even though
    both sleepers are still and asleep.

    Requires ALL seven independent physical gates to avoid false positives on
    awake lounging, TV watching, or restless insomnia:
      1. Contiguous stage=0 run of 10-90 min with lost HR and RR lock (no >5m gaps).
      2. Partner is actively asleep (stage 1/2/3) for >= 80% of the run.
      3. Mirrored opposite-direction pressure shift (>= 3 mmHg) proving physical
         partner weight transfer onto self's mat (self UP while partner DOWN).
      4. Flat posture (interior pressure p90-p10 <= 3 mmHg) and calm movement
         (interior median mvt <= 12, >= 85% <= 25, max < 50).
      5. Quiet acoustics when mic data is present (interior median mic_rms <= 1200).
      6. Directly followed by confirmed sustained sleep (>= 10 of next 15 min asleep).
      7. Preceded by sleep (>= 3 asleep epochs) or calm stillness (>= 70% mvt <= 12
         and median mvt <= 6 in the prior 15 occupied minutes).
    """
    n = len(ordered)
    if n < CUDDLE_LOCKOUT_MIN_EPOCHS + CUDDLE_LOCKOUT_POST_ASLEEP_MIN:
        return {}, 0

    targets: dict[int, int] = {}
    run_count = 0
    idx = 0

    def _is_lockout_epoch(s: MinuteSample) -> bool:
        return s.stage == 0 and _raw_valid_hr(s) is None and _raw_valid_rr(s) is None

    while idx < n:
        if not _is_lockout_epoch(ordered[idx]):
            idx += 1
            continue
        s_idx = idx
        e_idx = idx
        has_hole = False
        while e_idx + 1 < n and _is_lockout_epoch(ordered[e_idx + 1]):
            if (ordered[e_idx + 1].t - ordered[e_idx].t) > CUDDLE_MAX_STEP_GAP_S:
                has_hole = True
                break
            e_idx += 1
        idx = e_idx + 1

        run_len = e_idx - s_idx + 1
        run_span_s = ordered[e_idx].t - ordered[s_idx].t + 60
        if (
            has_hole
            or run_len < CUDDLE_LOCKOUT_MIN_EPOCHS
            or run_span_s > CUDDLE_LOCKOUT_MAX_EPOCHS * 60
        ):
            continue
        if s_idx == 0 or e_idx >= n - 1:
            continue

        # Gate 2: Partner must be genuinely asleep during the overlap.
        partner_asleep_cnt = 0
        run_partner_p: list[float] = []
        for i in range(s_idx, e_idx + 1):
            ps = matched[i]
            if ps is not None and ps.stage in (1, 2, 3):
                partner_asleep_cnt += 1
                if ps.press_mean is not None:
                    run_partner_p.append(ps.press_mean / 100.0)
        if partner_asleep_cnt / run_len < CUDDLE_LOCKOUT_PARTNER_ASLEEP_MIN_RATIO:
            continue

        # Interior skips the first transition tick (when partner rolls over and settles).
        interior = ordered[s_idx + 1 : e_idx + 1] if run_len >= 4 else ordered[s_idx : e_idx + 1]
        self_run_p = [s.press_mean / 100.0 for s in interior if s.press_mean is not None]
        if len(self_run_p) < 4 or len(run_partner_p) < 4:
            continue

        # Gate 4: Flat posture + calm low movement inside the interior.
        p_spread = _percentile(self_run_p, 0.90) - _percentile(self_run_p, 0.10)
        if p_spread > CUDDLE_LOCKOUT_PRESSURE_SPREAD_MAX_MMHG:
            continue
        mvt_vals = [s.mvt_score for s in interior if s.mvt_score is not None]
        if not mvt_vals or len(mvt_vals) / len(interior) < CUDDLE_LOCKOUT_MVT_COVERAGE_MIN_RATIO:
            continue
        if (
            statistics.median(mvt_vals) > CUDDLE_LOCKOUT_MVT_MEDIAN_MAX
            or max(mvt_vals) >= CUDDLE_LOCKOUT_MVT_BURST_MAX
            or (sum(1 for m in mvt_vals if m <= CUDDLE_LOCKOUT_MVT_CALM_MAX) / len(mvt_vals))
            < CUDDLE_LOCKOUT_MVT_CALM_MIN_RATIO
        ):
            continue

        # Gate 5: Quiet room acoustics (excludes TV/talking).
        mic_vals = [s.mic_rms for s in interior if s.mic_rms is not None and s.mic_rms >= 0]
        if mic_vals and statistics.median(mic_vals) > CUDDLE_LOCKOUT_MIC_MEDIAN_MAX:
            continue

        # Gate 6: Directly followed by confirmed sustained sleep.
        post_deadline = ordered[e_idx].t + CUDDLE_LOCKOUT_POST_ASLEEP_WINDOW * 60
        post_slice = [
            s
            for s in ordered[e_idx + 1 : min(n, e_idx + 1 + CUDDLE_LOCKOUT_POST_ASLEEP_WINDOW)]
            if s.t <= post_deadline
        ]
        if (
            not post_slice
            or (post_slice[0].t - ordered[e_idx].t) > NEIGHBOR_MAX_GAP_S
            or post_slice[0].stage not in (1, 2, 3)
        ):
            continue
        post_asleep_cnt = sum(1 for s in post_slice if s.stage in (1, 2, 3))
        if post_asleep_cnt < CUDDLE_LOCKOUT_POST_ASLEEP_MIN:
            continue

        # Gate 7: Preceded by sleep or calm stillness (skip 1-2 rollover ticks right before s_idx).
        pre_anchor = s_idx - 1
        while pre_anchor >= 0 and (ordered[pre_anchor].mvt_score or 0) >= 40 and (s_idx - pre_anchor) <= 2:
            pre_anchor -= 1
        pre_occ: list[MinuteSample] = []
        j = pre_anchor
        while j >= 0 and len(pre_occ) < CUDDLE_LOCKOUT_PRE_WINDOW:
            if (ordered[pre_anchor].t - ordered[j].t) > CUDDLE_LOCKOUT_PRE_WINDOW * 60:
                break
            if ordered[j].stage != 15:
                if pre_occ and (pre_occ[-1].t - ordered[j].t) > CUDDLE_MAX_STEP_GAP_S:
                    break
                pre_occ.append(ordered[j])
            j -= 1
        if len(pre_occ) < 5:
            continue
        pre_asleep = sum(1 for s in pre_occ if s.stage in (1, 2, 3))
        pre_mvt = [s.mvt_score for s in pre_occ if s.mvt_score is not None]
        pre_calm = bool(
            pre_mvt
            and statistics.median(pre_mvt) <= 6.0
            and (sum(1 for m in pre_mvt if m <= SELF_CALM_MAX_MVT) / len(pre_mvt)) >= 0.70
        )
        if pre_asleep < 3 and not pre_calm:
            continue

        # Gate 3: Mirrored opposite-direction pressure shift on entry and/or exit.
        self_run_med = statistics.median(self_run_p)
        partner_run_med = statistics.median(run_partner_p)

        self_pre_p: list[float] = []
        partner_pre_p: list[float] = []
        j = pre_anchor
        while j >= 0 and len(self_pre_p) < CUDDLE_LOCKOUT_FLANK_WINDOW:
            if ordered[j].stage == 15:
                break
            if j < pre_anchor and (ordered[j + 1].t - ordered[j].t) > NEIGHBOR_MAX_GAP_S:
                break
            if ordered[j].press_mean is not None:
                self_pre_p.append(ordered[j].press_mean / 100.0)
            pm = matched[j]
            if pm is not None and pm.stage != 15 and pm.press_mean is not None:
                partner_pre_p.append(pm.press_mean / 100.0)
            j -= 1

        # For post-run flank, advance past up to 4 min if HR is still locked out right after REM/Light starts.
        post_anchor = e_idx + 1
        while (
            post_anchor < n
            and (post_anchor - e_idx) <= 4
            and (_raw_valid_hr(ordered[post_anchor]) is None or (ordered[post_anchor].mvt_score or 0) >= 40)
        ):
            post_anchor += 1
        self_post_p: list[float] = []
        partner_post_p: list[float] = []
        j = post_anchor
        while j < n and len(self_post_p) < CUDDLE_LOCKOUT_FLANK_WINDOW:
            if ordered[j].stage == 15:
                break
            if j > post_anchor and (ordered[j].t - ordered[j - 1].t) > NEIGHBOR_MAX_GAP_S:
                break
            if ordered[j].press_mean is not None:
                self_post_p.append(ordered[j].press_mean / 100.0)
            pm = matched[j]
            if pm is not None and pm.stage != 15 and pm.press_mean is not None:
                partner_post_p.append(pm.press_mean / 100.0)
            j += 1

        entry_mirror = False
        if len(self_pre_p) >= 3 and len(partner_pre_p) >= 3:
            entry_self_rise = self_run_med - statistics.median(self_pre_p)
            entry_partner_drop = statistics.median(partner_pre_p) - partner_run_med
            entry_mirror = (
                entry_self_rise >= CUDDLE_LOCKOUT_DELTA_MIN_MMHG
                and entry_partner_drop >= CUDDLE_LOCKOUT_DELTA_MIN_MMHG
            )

        exit_mirror = False
        if len(self_post_p) >= 3 and len(partner_post_p) >= 3:
            exit_self_drop = self_run_med - statistics.median(self_post_p)
            exit_partner_rise = statistics.median(partner_post_p) - partner_run_med
            exit_mirror = (
                exit_self_drop >= CUDDLE_LOCKOUT_DELTA_MIN_MMHG
                and exit_partner_rise >= CUDDLE_LOCKOUT_DELTA_MIN_MMHG
            )

        if not (entry_mirror or exit_mirror):
            continue

        for i in range(s_idx, e_idx + 1):
            targets[ordered[i].t] = 1
        run_count += 1

    return targets, run_count


def _format_crosstalk_insight(
    snore_reassigned: int,
    motion_epochs: int,
    ghost_epochs: int,
    cuddle_epochs: int = 0,
    cuddle_lockout_epochs: int = 0,
    partner_signal_epochs: int = 0,
) -> str | None:
    """Build a concise human-readable insight line when crosstalk was filtered."""
    total = (
        snore_reassigned + motion_epochs + ghost_epochs + cuddle_epochs + cuddle_lockout_epochs + partner_signal_epochs
    )
    if total <= 0:
        return None
    if partner_signal_epochs == total:
        return f"{partner_signal_epochs} min not counted as sleep: the mat was reading your partner"
    parts: list[str] = []
    if partner_signal_epochs > 0:
        parts.append(f"{partner_signal_epochs}m reading partner")
    if cuddle_epochs > 0:
        parts.append(f"{cuddle_epochs}m partner-side drift")
    if cuddle_lockout_epochs > 0:
        parts.append(f"{cuddle_lockout_epochs}m cuddle HR-lockout")
    if snore_reassigned > 0:
        parts.append(f"{snore_reassigned}m snoring")
    if motion_epochs > 0:
        parts.append(f"{motion_epochs}m motion")
    if ghost_epochs > 0:
        parts.append(f"{ghost_epochs}m ghost HR")
    if (cuddle_epochs > 0 or cuddle_lockout_epochs > 0) and len(parts) == 1:
        return f"Dual-mat fusion recovered {parts[0]}"
    return f"Dual-mat fusion filtered {', '.join(parts)}"


# A mat must read its own sleeper. On a two-mat bed a sleeper who sits up or lies off
# their mat leaves it lightly loaded, and it then reports the partner's heartbeat and
# the partner's sleep as its own (live rows have no gain column, so the check uses load
# and vitals). Numbers from 9 stored two-mat nights plus the night a sleeper sat up
# against the headboard: load fell to 28-38 % and heart rate matched the partner's
# within 1 bpm for 35 min; on the other nights the live rule held in under 0.6 % of
# asleep minutes, in runs of at most 7 min.
LIVE_MIRROR_HR_MAX = 3.0  # bpm
LIVE_MIRROR_RR_MAX = 1.5  # breaths/min
LIVE_MIRROR_MINUTES = 3  # newest minutes that both mats have
LIVE_MIRROR_MAX_AGE_S = 900  # ... no older than this against the mat's newest minute
LIVE_WEAK_LOAD_RATIO = 0.5  # of the load when lying on the mat
# The night report rewrites only an episode this long; shorter ones stay as the mat wrote them.
REPORT_PARTNER_MIN_EPOCHS = 10
# ... and only when the weight did not go to the partner's mat (share of this mat's change).
REPORT_PARTNER_TRANSFER_SHARE = 0.25
# The sleeper left, and the mat still reports someone in bed because the partner lies close enough to be
# felt. Then nearly every minute mirrors the partner and most of the weight is gone. Both are needed: lying
# close to the partner left 18 to 29 % of the weight with the sleeper's own heartbeat, sitting up
# against the headboard 27 % and more with the partner's.
LEFT_LOAD_SHARE = 0.25  # of the lying load
LEFT_MIN_MINUTES = 10  # mirrored minutes; also keeps a short trip that is over when its minutes arrive out of it
LEFT_MIRROR_SHARE = 0.9  # of the minutes with a reading on both mats
LEFT_PARTNER_ALONE_MAX = 1.1  # of the partner's lying load, in a night's first minutes: more could be both on that mat
# Firmware totals that describe the partner in part once such an episode is found.
_PARTNER_SIGNAL_STALE_KEYS = (
    "awake", "wakeupduration", "sleep_light", "lightsleepduration", "sleep_deep", "deepsleepduration",
    "sleep_rem", "remsleepduration", "wakeupcount", "durationtosleep",
    "hr_average", "hr_min", "hr_max", "rr_average", "rr_min", "rr_max",
    "rmssd", "sdnn", "sdnn_1", "rmssd_start_avg", "rmssd_end_avg",
)


def _mirrors_partner(own: MinuteSample, other: MinuteSample | None) -> bool | None:
    """Heart and breathing rate equal on both mats; None when either has no valid reading."""
    if other is None:
        return None
    rates = (_raw_valid_hr(own), _raw_valid_hr(other), _raw_valid_rr(own), _raw_valid_rr(other))
    if None in rates:
        return None
    hr, other_hr, rr, other_rr = rates
    return abs(hr - other_hr) <= LIVE_MIRROR_HR_MAX and abs(rr - other_rr) <= LIVE_MIRROR_RR_MAX


def _weakly_loaded(load: float, ref: float, partner_load: float | None, partner_ref: float | None) -> bool:
    """Under half the lying load, and relatively less than the partner's mat carries."""
    ratio = load / ref
    return ratio < LIVE_WEAK_LOAD_RATIO and (
        not partner_ref or partner_load is None or ratio < partner_load / partner_ref
    )


def _partner_signal_verdict(was: bool, judged: list[tuple[bool, bool]]) -> bool:
    """Verdict from the newest LIVE_MIRROR_MINUTES minutes, each (mirrors partner, weakly loaded)."""
    mirrors = sum(m for m, _ in judged)
    weak = sum(w for _, w in judged)
    if was:
        return mirrors >= 2 and weak >= 1
    return mirrors == LIVE_MIRROR_MINUTES and weak == LIVE_MIRROR_MINUTES


def _median_at(values: dict[int, int], indices: Iterable[int]) -> float | None:
    found = [values[i] for i in indices if i in values]
    return statistics.median(found) if found else None


def _moved_to_partner(
    own: dict[int, int], partner: dict[int, int], outside: Iterable[int], inside: Iterable[int]
) -> bool | None:
    """Whether the weight this mat lost went onto the partner's mat; None without the readings to tell."""
    own_out, own_in = _median_at(own, outside), _median_at(own, inside)
    partner_out, partner_in = _median_at(partner, outside), _median_at(partner, inside)
    if own_out is None or own_in is None or partner_out is None or partner_in is None:
        return None
    left_own = own_out - own_in
    return left_own >= CUDDLE_SELF_DELTA_MIN_MMHG * 100 and partner_in - partner_out >= max(
        CUDDLE_PARTNER_DELTA_MIN_MMHG * 100, REPORT_PARTNER_TRANSFER_SHARE * left_own
    )


def _nobody_left_on_mat(mirrors: list[bool | None]) -> bool:
    """Whether minutes with most of the weight gone carry the partner's heartbeat and no one else's."""
    judged = [m for m in mirrors if m is not None]
    return sum(judged) >= max(LEFT_MIN_MINUTES, LEFT_MIRROR_SHARE * len(judged))


def _partner_reading_ts(
    ordered: list[MinuteSample],
    matched: list[MinuteSample | None],
    partner_samples: list[MinuteSample],
) -> tuple[set[int], set[int]]:
    """Minutes of a night in which this mat reported the partner instead of its sleeper.

    Returns all of them, and those of them in which the sleeper was out of bed.

    The live rule (live_partner_signal) walked over the whole night, with what only
    hindsight allows: the lying load is the night's own, the minutes that triggered the
    verdict are included, and an episode counts only when it lasted
    REPORT_PARTNER_MIN_EPOCHS and the weight did not move onto the partner's mat (that is
    lying on the partner's side, which the cuddle rules handle). `partner_samples` are
    the partner's minutes for the same hours, oldest first.
    """
    own_empty = min((s.press_mean for s in ordered if s.stage == 15 and s.press_mean is not None), default=None)
    if own_empty is None:
        return set(), set()
    occupied = [i for i, s in enumerate(ordered) if s.stage != 15 and s.press_mean is not None]
    loads = {i: ordered[i].press_mean - own_empty for i in occupied}
    ref = SleepEngine.full_load([loads[i] for i in occupied])
    if ref is None or ref <= 0:
        return set(), set()
    partner_empty = min(
        (p.press_mean for p in partner_samples if p.stage == 15 and p.press_mean is not None), default=None
    )
    partner_press = {
        i: p.press_mean for i in occupied if (p := matched[i]) and p.stage != 15 and p.press_mean is not None
    }
    partner_loads: dict[int, int] = {}
    partner_ref: float | None = None
    if partner_empty is not None:
        partner_ref = SleepEngine.full_load(
            [p.press_mean - partner_empty for p in partner_samples if p.stage != 15 and p.press_mean is not None]
        )
        partner_loads = {i: press - partner_empty for i, press in partner_press.items()}
    weak = {i: _weakly_loaded(loads[i], ref, partner_loads.get(i), partner_ref) for i in occupied}
    mirror = {i: _mirrors_partner(ordered[i], matched[i]) for i in occupied}

    episodes: list[tuple[int, int]] = []
    recent: list[int] = []  # newest minutes with a reading on both mats
    start: int | None = None
    prev: int | None = None
    for i in occupied:
        if prev is not None and (i != prev + 1 or ordered[i].t - ordered[prev].t > NEIGHBOR_MAX_GAP_S):
            # Out of bed, or a hole in the data: whatever was going on ends there.
            if start is not None:
                episodes.append((start, prev))
            start, recent = None, []
        if mirror[i] is not None:
            recent = [*recent[-(LIVE_MIRROR_MINUTES - 1) :], i]
        window = [j for j in recent if ordered[i].t - ordered[j].t <= LIVE_MIRROR_MAX_AGE_S]
        if len(window) == LIVE_MIRROR_MINUTES:
            active = _partner_signal_verdict(start is not None, [(bool(mirror[j]), weak[j]) for j in window])
            if active and start is None:
                start = window[0]
            elif not active and start is not None and prev is not None:
                episodes.append((start, prev))
                start = None
        prev = i
    if start is not None and prev is not None:
        episodes.append((start, prev))

    found: set[int] = set()
    left: set[int] = set()
    flank = CUDDLE_FLANK_WINDOW
    for first, last in episodes:
        while last > first and not (weak[last] and mirror[last] is not False):
            last -= 1
        # Minutes with the full load back in between (lying down for a while) are the sleeper's own.
        off_mat = [i for i in range(first, last + 1) if weak[i]]
        if len(off_mat) < REPORT_PARTNER_MIN_EPOCHS:
            continue
        went_to_partner = any(
            _moved_to_partner(loads, partner_press, outside, inside)
            for outside, inside in (
                (range(first - flank, first), range(first, first + flank)),
                (range(last + 1, last + 1 + flank), range(last - flank + 1, last + 1)),
            )
        )
        if went_to_partner:
            continue
        found.update(ordered[i].t for i in off_mat)
        # Most of the weight gone as well: out of bed, not sitting up in it. The minutes are taken from
        # where the weight went, which the verdict can lag by a minute or two.
        gone = {i for i, load in loads.items() if load < LEFT_LOAD_SHARE * ref}
        low = first
        while low - 1 in gone and ordered[low].t - ordered[low - 1].t <= NEIGHBOR_MAX_GAP_S:
            low -= 1
        run: list[int] = []
        for i in range(low, last + 2):
            if i <= last and i in gone:
                run.append(i)
                continue
            if _nobody_left_on_mat([mirror[j] for j in run]):
                if all(j in gone for j in loads if j < run[0]):  # never lay down before: the partner got in first
                    partner_load = _median_at(partner_loads, run)
                    # What the partner weighs alone: later, with this sleeper lying on their own mat.
                    alone = SleepEngine.full_load(
                        [p for j, p in partner_loads.items() if j > run[-1] and loads[j] >= LIVE_WEAK_LOAD_RATIO * ref]
                    )
                    out = bool(alone) and partner_load is not None and partner_load <= LEFT_PARTNER_ALONE_MAX * alone
                else:
                    before = range(run[0] - flank, run[0])
                    out = _moved_to_partner(loads, partner_press, before, run[:flank]) is False
                if out:
                    left.update(ordered[j].t for j in run)
            run = []
    return found | left, left


@dataclass
class FusedNightView:
    """Non-destructive fused representation of one NightSession."""

    night: NightSession
    withings_score: dict[str, Any]
    recovery_score: dict[str, Any]
    crosstalk: dict[str, Any]
    snore_reassigned_ts: set[int]
    motion_stage_smoothed_ts: set[int]
    vital_suppressed_ts: set[int]
    cuddle_gap_bridged_ts: set[int] = None  # type: ignore[assignment]
    cuddle_lockout_ts: set[int] = None  # type: ignore[assignment]
    partner_signal_ts: set[int] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.cuddle_gap_bridged_ts is None:
            self.cuddle_gap_bridged_ts = set()
        if self.cuddle_lockout_ts is None:
            self.cuddle_lockout_ts = set()
        if self.partner_signal_ts is None:
            self.partner_signal_ts = set()


def fuse_night_session(
    night: NightSession,
    partner_engine: SleepEngine,
    partner_mac: str,
    peer_nights: list[NightSession] | None = None,
) -> FusedNightView:
    """Compute a non-destructive fused view of night using partner_engine."""
    raw_ws = night.withings_score or compute_withings_score(night, peer_nights=peer_nights)
    raw_rs = night.recovery_score or compute_recovery_score(night)
    raw_m = raw_ws.get("metrics") or _derive_night_metrics(night)

    if not night.samples:
        crosstalk = {
            "enabled": True,
            "partner_mac": partner_mac,
            "partner_motion_epochs": 0,
            "partner_motion_stage_smoothed": 0,
            "partner_motion_vital_filtered": 0,
            "shared_snore_reassigned_min": 0,
            "ghost_hr_epochs": 0,
            "cuddle_gap_epochs": 0,
            "cuddle_gap_runs": 0,
            "cuddle_lockout_epochs": 0,
            "cuddle_lockout_runs": 0,
            "partner_signal_epochs": 0,
            "total_filtered_epochs": 0,
            "raw_snoring_s": raw_m["snoring_s"],
            "fused_snoring_s": raw_m["snoring_s"],
            "raw_wakeup_count": raw_m["wakeup_count"],
            "fused_wakeup_count": raw_m["wakeup_count"],
            "raw_hr_avg": raw_m["hr_avg"],
            "fused_hr_avg": raw_m["hr_avg"],
            "live_snore_reassigned": False,
        }
        return FusedNightView(
            night=night,
            withings_score=raw_ws,
            recovery_score=raw_rs,
            crosstalk=crosstalk,
            snore_reassigned_ts=set(),
            motion_stage_smoothed_ts=set(),
            vital_suppressed_ts=set(),
        )

    ordered_ts = sorted(night.samples)
    ordered = [night.samples[t] for t in ordered_ts]
    buckets = _build_partner_index(partner_engine, ordered_ts[0], ordered_ts[-1])

    matched: list[MinuteSample | None] = [
        _match_partner_sample(s.t, buckets) for s in ordered
    ]

    snore_reassigned_ts: set[int] = set()
    motion_stage_smoothed_ts: set[int] = set()
    motion_stage_target: dict[int, int] = {}
    motion_hr_filtered_ts: set[int] = set()
    motion_rr_filtered_ts: set[int] = set()
    ghost_candidate_indices: list[int] = []

    # Pre-extract raw valid HR/RR for neighbor spike comparison (before 3-pt median smoothing).
    raw_hrs = [_raw_valid_hr(s) for s in ordered]
    raw_rrs = [_raw_valid_rr(s) for s in ordered]

    for idx, s in enumerate(ordered):
        ps = matched[idx]
        if ps is None:
            continue

        # Rule 1: Shared-bed snoring attribution.
        if _should_reassign_snoring(s, ps):
            snore_reassigned_ts.add(s.t)

        # Rule 2: Partner-motion crosstalk dampening.
        if _is_partner_motion_burst(s, ps):
            # 2a: Isolated 1-minute awake blip sandwiched between asleep epochs.
            if s.stage == 0 and 0 < idx < len(ordered) - 1:
                prev_s = ordered[idx - 1]
                next_s = ordered[idx + 1]
                if (
                    prev_s.stage in (1, 2, 3)
                    and next_s.stage in (1, 2, 3)
                    and (s.t - prev_s.t) <= NEIGHBOR_MAX_GAP_S
                    and (next_s.t - s.t) <= NEIGHBOR_MAX_GAP_S
                ):
                    target_stage = prev_s.stage if prev_s.stage == next_s.stage else 1
                    motion_stage_smoothed_ts.add(s.t)
                    motion_stage_target[s.t] = target_stage

            # 2b: Single-epoch HR or RR spike compared against local neighbor median.
            cur_hr = raw_hrs[idx]
            if cur_hr is not None:
                neigh_hr = [
                    raw_hrs[j]
                    for j in range(max(0, idx - 2), min(len(ordered), idx + 3))
                    if j != idx
                    and raw_hrs[j] is not None
                    and abs(ordered[j].t - s.t) <= 2 * NEIGHBOR_MAX_GAP_S
                ]
                if len(neigh_hr) >= 2:
                    med_hr = statistics.median(neigh_hr)
                    if abs(cur_hr - med_hr) > MOTION_HR_SPIKE_BPM:
                        motion_hr_filtered_ts.add(s.t)

            cur_rr = raw_rrs[idx]
            if cur_rr is not None:
                neigh_rr = [
                    raw_rrs[j]
                    for j in range(max(0, idx - 2), min(len(ordered), idx + 3))
                    if j != idx
                    and raw_rrs[j] is not None
                    and abs(ordered[j].t - s.t) <= 2 * NEIGHBOR_MAX_GAP_S
                ]
                if len(neigh_rr) >= 2:
                    med_rr = statistics.median(neigh_rr)
                    if abs(cur_rr - med_rr) > MOTION_RR_SPIKE_BRM:
                        motion_rr_filtered_ts.add(s.t)

        # Rule 3: Ghost heartbeat / bleed-through candidate detection.
        if _is_ghost_bleed_candidate(s, ps):
            ghost_candidate_indices.append(idx)

    # Confirm ghost bleed-through runs of >= GHOST_MIN_CONSECUTIVE adjacent epochs.
    ghost_hr_ts: set[int] = set()
    run: list[int] = []
    for idx in ghost_candidate_indices:
        if not run:
            run = [idx]
            continue
        prev_idx = run[-1]
        if idx == prev_idx + 1 and (ordered[idx].t - ordered[prev_idx].t) <= NEIGHBOR_MAX_GAP_S:
            run.append(idx)
        else:
            if len(run) >= GHOST_MIN_CONSECUTIVE:
                for r_idx in run:
                    ghost_hr_ts.add(ordered[r_idx].t)
            run = [idx]
    if len(run) >= GHOST_MIN_CONSECUTIVE:
        for r_idx in run:
            ghost_hr_ts.add(ordered[r_idx].t)

    # Rule 4: Shared-bed partner-side drift ("cuddle gap") bridging.
    cuddle_stage_target, cuddle_run_count = _detect_cuddle_gap_runs(ordered, matched)
    cuddle_bridged_ts: set[int] = set(cuddle_stage_target)

    # Rule 6: the mat was reading the partner (its sleeper sat up or lay off the mat).
    partner_signal_ts, left_ts = _partner_reading_ts(
        ordered, matched, sorted((p for bucket in buckets.values() for p in bucket), key=lambda p: p.t)
    )
    # Those minutes are nobody's sleep on this mat: no other rule turns them into sleep.
    motion_stage_smoothed_ts -= partner_signal_ts

    # Rule 5: Partner-cuddle HR-lockout recovery (Awake -> Light when sleeping partner overlaps).
    cuddle_lockout_target, cuddle_lockout_run_count = _detect_cuddle_hr_lockout_runs(ordered, matched)
    cuddle_lockout_ts: set[int] = (
        set(cuddle_lockout_target) - cuddle_bridged_ts - motion_stage_smoothed_ts - partner_signal_ts
    )

    motion_vital_ts = motion_hr_filtered_ts | motion_rr_filtered_ts
    motion_epochs_ts = motion_stage_smoothed_ts | motion_vital_ts
    vital_suppressed_ts = motion_vital_ts | ghost_hr_ts | partner_signal_ts
    filtered_ts = (
        snore_reassigned_ts | motion_epochs_ts | ghost_hr_ts | cuddle_bridged_ts | cuddle_lockout_ts | partner_signal_ts
    )

    if not filtered_ts:
        crosstalk = {
            "enabled": True,
            "partner_mac": partner_mac,
            "partner_motion_epochs": 0,
            "partner_motion_stage_smoothed": 0,
            "partner_motion_vital_filtered": 0,
            "shared_snore_reassigned_min": 0,
            "ghost_hr_epochs": 0,
            "cuddle_gap_epochs": 0,
            "cuddle_gap_runs": 0,
            "cuddle_lockout_epochs": 0,
            "cuddle_lockout_runs": 0,
            "partner_signal_epochs": 0,
            "total_filtered_epochs": 0,
            "raw_snoring_s": raw_m["snoring_s"],
            "fused_snoring_s": raw_m["snoring_s"],
            "raw_wakeup_count": raw_m["wakeup_count"],
            "fused_wakeup_count": raw_m["wakeup_count"],
            "raw_hr_avg": raw_m["hr_avg"],
            "fused_hr_avg": raw_m["hr_avg"],
            "live_snore_reassigned": False,
        }
        return FusedNightView(
            night=night,
            withings_score=raw_ws,
            recovery_score=raw_rs,
            crosstalk=crosstalk,
            snore_reassigned_ts=set(),
            motion_stage_smoothed_ts=set(),
            vital_suppressed_ts=set(),
            cuddle_gap_bridged_ts=set(),
        )

    # Construct an ephemeral cloned NightSession with fused samples (raw night untouched).
    cloned_samples: dict[int, MinuteSample] = {}
    stage_add_s = {0: 0, 1: 0, 2: 0, 3: 0}
    for s in ordered:
        cs = replace(s)
        if s.t in snore_reassigned_ts:
            cs.snoring = 0
        if s.t in motion_stage_smoothed_ts:
            target_st = motion_stage_target[s.t]
            cs.stage = target_st
            stage_add_s[target_st] += 60
        if s.t in cuddle_bridged_ts:
            target_st = cuddle_stage_target[s.t]
            cs.stage = target_st
            stage_add_s[target_st] += 60
        if s.t in cuddle_lockout_ts:
            target_st = cuddle_lockout_target[s.t]
            cs.stage = target_st
            stage_add_s[target_st] += 60
        if s.t in motion_hr_filtered_ts or s.t in ghost_hr_ts:
            cs.hr = None
            cs.hr_filtered = None
        if s.t in motion_rr_filtered_ts or s.t in ghost_hr_ts:
            cs.rr = None
            cs.rr_filtered = None
        if s.t in partner_signal_ts:
            # The stage and vitals of these minutes are the partner's. This sleeper was in
            # bed and not on the mat (awake), or out of bed: no readings either way.
            cs.stage = 15 if s.t in left_ts else 0
            cs.hr = cs.hr_filtered = cs.rr = cs.rr_filtered = None
            cs.hrv_rmssd = cs.hrv_sdnn = None
        cloned_samples[s.t] = cs

    if vital_suppressed_ts or motion_stage_smoothed_ts:
        _recompute_filtered_vitals(cloned_samples)

    cloned_summary = dict(night.activity_summary)
    cloned_events = dict(night.night_events)

    # Adjust firmware summary/event overrides only for categories actually fused.
    if snore_reassigned_ts:
        delta_snore_s = len(snore_reassigned_ts) * 60
        for src in (cloned_events, cloned_summary):
            raw_snore = _opt_int(src.get("snoring"))
            if raw_snore is not None:
                src["snoring"] = max(0, raw_snore - delta_snore_s)
        cloned_summary.pop("snoring_episodes", None)
        cloned_events.pop("snoringepisodecount", None)

    if motion_stage_smoothed_ts or cuddle_bridged_ts or cuddle_lockout_ts:
        awake_to_sleep_ts = motion_stage_smoothed_ts | cuddle_lockout_ts
        if awake_to_sleep_ts:
            smoothed_s = len(awake_to_sleep_ts) * 60
            if _opt_int(cloned_summary.get("awake")) is not None:
                cloned_summary["awake"] = max(0, int(cloned_summary["awake"]) - smoothed_s)
            if _opt_int(cloned_events.get("wakeupduration")) is not None:
                cloned_events["wakeupduration"] = max(
                    0, int(cloned_events["wakeupduration"]) - smoothed_s
                )
        if cuddle_lockout_ts:
            for k in ("durationtosleep", "wakeupcount"):
                cloned_summary.pop(k, None)
                cloned_events.pop(k, None)
        if stage_add_s[0] > 0:
            if _opt_int(cloned_summary.get("awake")) is not None:
                cloned_summary["awake"] = int(cloned_summary["awake"]) + stage_add_s[0]
            if _opt_int(cloned_events.get("wakeupduration")) is not None:
                cloned_events["wakeupduration"] = (
                    int(cloned_events["wakeupduration"]) + stage_add_s[0]
                )
        stage_summary_keys = (
            (1, "sleep_light", "lightsleepduration"),
            (2, "sleep_deep", "deepsleepduration"),
            (3, "sleep_rem", "remsleepduration"),
        )
        for st_code, sum_key, ev_key in stage_summary_keys:
            add_s = stage_add_s[st_code]
            if add_s <= 0:
                continue
            if _opt_int(cloned_summary.get(sum_key)) is not None:
                cloned_summary[sum_key] = int(cloned_summary[sum_key]) + add_s
            if _opt_int(cloned_events.get(ev_key)) is not None:
                cloned_events[ev_key] = int(cloned_events[ev_key]) + add_s
        if motion_stage_smoothed_ts:
            for src in (cloned_events, cloned_summary):
                if _opt_int(src.get("wakeupcount")) is not None:
                    src["wakeupcount"] = max(
                        0, int(src["wakeupcount"]) - len(motion_stage_smoothed_ts)
                    )

    if motion_hr_filtered_ts or ghost_hr_ts:
        for k in ("hr_average", "hr_min", "hr_max"):
            cloned_events.pop(k, None)
            cloned_summary.pop(k, None)
    if motion_rr_filtered_ts or ghost_hr_ts:
        for k in ("rr_average", "rr_min", "rr_max"):
            cloned_events.pop(k, None)
            cloned_summary.pop(k, None)
    if partner_signal_ts:
        # The mat's own totals for the night include the partner's sleep: use the fused minutes.
        for k in _PARTNER_SIGNAL_STALE_KEYS:
            cloned_events.pop(k, None)
            cloned_summary.pop(k, None)

    start_ts, end_ts = night.start_ts, night.end_ts
    if left_ts and (in_bed_ts := [t for t, s in cloned_samples.items() if s.stage != 15]):
        if min(left_ts) < min(in_bed_ts):
            start_ts = max(start_ts, min(in_bed_ts))  # the partner got in first and set this mat off
        if max(left_ts) > max(in_bed_ts):
            end_ts = min(end_ts, max(in_bed_ts) + 60)  # the mat noticed the exit only later
            for src in (cloned_events, cloned_summary):
                src.pop("durationtowakeup", None)
                src.pop("durationtobedout", None)

    fused_night = NightSession(
        night_id=night.night_id,
        start_ts=start_ts,
        end_ts=end_ts,
        in_progress=night.in_progress,
        completed=night.completed,
        activity_id=night.activity_id,
        samples=cloned_samples,
        activity_summary=cloned_summary,
        night_events=cloned_events,
    )

    fused_ws = compute_withings_score(fused_night, peer_nights=peer_nights)
    fused_rs = compute_recovery_score(fused_night)
    fused_m = fused_ws.get("metrics") or _derive_night_metrics(fused_night)

    insight_line = _format_crosstalk_insight(
        len(snore_reassigned_ts),
        len(motion_epochs_ts),
        len(ghost_hr_ts),
        len(cuddle_bridged_ts),
        len(cuddle_lockout_ts),
        len(partner_signal_ts),
    )
    if insight_line:
        insights = list(fused_rs.get("insights") or [])
        if insight_line not in insights:
            if len(insights) >= 4:
                insights[-1] = insight_line
            else:
                insights.append(insight_line)
        fused_rs = {**fused_rs, "insights": insights}

    latest_ts = ordered_ts[-1]
    crosstalk = {
        "enabled": True,
        "partner_mac": partner_mac,
        "partner_motion_epochs": len(motion_epochs_ts),
        "partner_motion_stage_smoothed": len(motion_stage_smoothed_ts),
        "partner_motion_vital_filtered": len(motion_vital_ts),
        "shared_snore_reassigned_min": len(snore_reassigned_ts),
        "ghost_hr_epochs": len(ghost_hr_ts),
        "cuddle_gap_epochs": len(cuddle_bridged_ts),
        "cuddle_gap_runs": cuddle_run_count,
        "cuddle_lockout_epochs": len(cuddle_lockout_ts),
        "cuddle_lockout_runs": cuddle_lockout_run_count,
        "partner_signal_epochs": len(partner_signal_ts),
        "total_filtered_epochs": len(filtered_ts),
        "raw_snoring_s": raw_m["snoring_s"],
        "fused_snoring_s": fused_m["snoring_s"],
        "raw_wakeup_count": raw_m["wakeup_count"],
        "fused_wakeup_count": fused_m["wakeup_count"],
        "raw_hr_avg": raw_m["hr_avg"],
        "fused_hr_avg": fused_m["hr_avg"],
        "live_snore_reassigned": latest_ts in snore_reassigned_ts,
    }

    return FusedNightView(
        night=fused_night,
        withings_score=fused_ws,
        recovery_score=fused_rs,
        crosstalk=crosstalk,
        snore_reassigned_ts=snore_reassigned_ts,
        motion_stage_smoothed_ts=motion_stage_smoothed_ts,
        vital_suppressed_ts=vital_suppressed_ts,
        cuddle_gap_bridged_ts=cuddle_bridged_ts,
        cuddle_lockout_ts=cuddle_lockout_ts,
        partner_signal_ts=partner_signal_ts,
    )


def live_left_since(self_engine: SleepEngine, partner_engine: SleepEngine) -> int:
    """The minute this sleeper left while the mat still reports them in bed; 0 = no sign of it.

    Only while the partner is in bed: a lone heartbeat is this sleeper's own, however little weight
    is on the mat. Every missing reading speaks for staying in bed.
    """
    if not (self_engine.in_bed and partner_engine.in_bed):
        return 0
    night, partner_night = self_engine._latest_night(), partner_engine._latest_night()
    empty, partner_empty = self_engine.stay_empty_press, partner_engine.stay_empty_press
    stay = [load for _, load in self_engine.stay_loads()]
    ref, lay = self_engine.load_reference(stay), self_engine.full_load(stay)
    partner_loads = dict(partner_engine.stay_loads())
    partner_ref = partner_engine.load_reference(list(partner_loads.values()))
    if None in (night, partner_night, empty, partner_empty, ref, lay, partner_ref):
        return 0
    if lay < LIVE_WEAK_LOAD_RATIO * ref:
        # Not lain down in this stay: the partner getting in set this mat off. Calling that "away" would be
        # right, but the mat sends no new event when the sleeper does get in, and the minutes that show it
        # come 10 to 40 minutes later. The night report corrects it (`_partner_reading_ts`).
        return 0

    rows = [(t, s) for t, s in sorted(night.samples.items()) if t >= self_engine.bed_entry_ts - 60]
    loads = {t: s.press_mean - empty for t, s in rows if s.press_mean is not None}
    run: list[int] = []  # newest first
    for t, _ in reversed(rows):
        if loads.get(t, ref) >= LEFT_LOAD_SHARE * ref or (run and run[-1] - t > NEIGHBOR_MAX_GAP_S):
            break
        run.append(t)
    mirrors = {t: _mirrors_partner(night.samples[t], partner_night.samples.get(t)) for t in run}
    if not _nobody_left_on_mat(list(mirrors.values())):
        return 0
    if run[0] - max(t for t, m in mirrors.items() if m is not None) > STALE_IN_BED_S:
        return 0  # the partner's mat went silent: nothing newer to compare with
    partner_load = _median_at(partner_loads, run)
    if partner_load is None or partner_load < LIVE_WEAK_LOAD_RATIO * partner_ref:
        return 0  # the partner is not lying on their own mat: whose heartbeat it is stays open
    start = run[-1]
    before = range(start - 60 * CUDDLE_FLANK_WINDOW, start, 60)
    after = range(start, start + 60 * CUDDLE_FLANK_WINDOW, 60)
    return start if _moved_to_partner(loads, partner_loads, before, after) is False else 0


def live_partner_signal(self_engine: SleepEngine, partner_engine: SleepEngine) -> bool:
    """True when this mat's newest minutes carry the partner's heartbeat, not its sleeper's.

    Starts when the newest LIVE_MIRROR_MINUTES minutes present on both mats all show
    heart and breathing rate equal to the partner's while this mat carries less than
    half its lying load (and relatively less than the partner's mat). Ends when the
    rates differ in at least two of those minutes or the load is back in all of them.
    Without enough data the previous verdict stands.
    """
    was = self_engine.partner_signal
    if not (self_engine.in_bed and partner_engine.in_bed):
        return False
    night = self_engine._latest_night()
    partner_night = partner_engine._latest_night()
    loads = self_engine.stay_loads()
    ref = self_engine.load_reference([load for _, load in loads])
    if night is None or partner_night is None or not loads or ref is None:
        return was
    partner_loads = dict(partner_engine.stay_loads())
    partner_ref = partner_engine.load_reference(list(partner_loads.values()))

    newest = loads[-1][0]
    judged: list[tuple[bool, bool]] = []
    for t, load in reversed(loads):
        if len(judged) == LIVE_MIRROR_MINUTES or newest - t > LIVE_MIRROR_MAX_AGE_S:
            break
        mirrors = _mirrors_partner(night.samples[t], partner_night.samples.get(t))
        if mirrors is not None:
            judged.append((mirrors, _weakly_loaded(load, ref, partner_loads.get(t), partner_ref)))
    if len(judged) < LIVE_MIRROR_MINUTES:
        return was
    return _partner_signal_verdict(was, judged)


def build_fused_snapshot(
    self_engine: SleepEngine,
    partner_engine: SleepEngine,
    partner_mac: str,
    cache: FusionCache | None = None,
    scope: str = "",
) -> dict[str, Any]:
    """Build a current_snapshot dict enhanced with dual-mat fusion."""
    base_snap = dict(self_engine.current_snapshot())
    night = self_engine._latest_night()
    if night is None:
        base_snap["crosstalk"] = {
            "enabled": True,
            "partner_mac": partner_mac,
            "partner_motion_epochs": 0,
            "partner_motion_stage_smoothed": 0,
            "partner_motion_vital_filtered": 0,
            "shared_snore_reassigned_min": 0,
            "ghost_hr_epochs": 0,
            "cuddle_gap_epochs": 0,
            "cuddle_gap_runs": 0,
            "cuddle_lockout_epochs": 0,
            "cuddle_lockout_runs": 0,
            "total_filtered_epochs": 0,
            "raw_snoring_s": 0,
            "fused_snoring_s": 0,
            "raw_wakeup_count": 0,
            "fused_wakeup_count": 0,
            "raw_hr_avg": None,
            "fused_hr_avg": None,
            "live_snore_reassigned": False,
        }
        return base_snap

    peers = [self_engine.nights[nid] for nid in self_engine._ordered_night_ids()]
    view = cached_fused_view(cache, scope, night, partner_engine, partner_mac, peers)
    base_snap["crosstalk"] = view.crosstalk

    if view.crosstalk["total_filtered_epochs"] == 0:
        return base_snap

    ws = view.withings_score
    rs = view.recovery_score
    m = ws.get("metrics") or _derive_night_metrics(view.night)
    latest_sample = (
        view.night.samples[max(view.night.samples)] if view.night.samples else None
    )
    sample_is_fresh = (
        latest_sample is not None
        and latest_sample.t >= self_engine.last_presence_ts
        and latest_sample.stage != 15
    )

    cur_stage = (
        SLEEP_STAGE_MAP.get(latest_sample.stage, "awake")
        if (self_engine.occupied and sample_is_fresh)
        else ("awake" if self_engine.occupied else "not_in_bed")
    )
    # Push-capable mats keep the engine's confirmed/likely asleep values; only
    # sample-based mats take the fused latest-sample value.
    sample_asleep = bool(
        self_engine.occupied and sample_is_fresh and latest_sample is not None and latest_sample.stage in (1, 2, 3)
    )
    asleep_fields = self_engine._sleep_signal_fields(sample_asleep)
    snoring_now = bool(
        self_engine.occupied
        and sample_is_fresh
        and latest_sample is not None
        and (latest_sample.snoring or 0) > 0
    )

    cur_hr = (
        _effective_hr(latest_sample)
        if (latest_sample is not None and (not self_engine.occupied or sample_is_fresh))
        else None
    )
    cur_rr = (
        _effective_rr(latest_sample)
        if (latest_sample is not None and (not self_engine.occupied or sample_is_fresh))
        else None
    )

    base_snap.update(
        {
            **asleep_fields,
            "snoring_active": snoring_now,
            "sleep_stage": cur_stage,
            "sleep_score": ws.get("score"),
            "withings_pillars": ws.get("pillars"),
            "recovery_score": rs.get("score"),
            "recovery_pillars": rs.get("pillars"),
            "recovery_insights": rs.get("insights"),
            "total_sleep_minutes": round(m["total_sleep_s"] / 60.0, 1),
            "time_in_bed_minutes": round(m["time_in_bed_s"] / 60.0, 1),
            "sleep_efficiency": m["efficiency"],
            "light_sleep_minutes": round(m["light_s"] / 60.0, 1),
            "deep_sleep_minutes": round(m["deep_s"] / 60.0, 1),
            "rem_sleep_minutes": round(m["rem_s"] / 60.0, 1),
            "awake_minutes": round(m["awake_s"] / 60.0, 1),
            "wakeup_count": m["wakeup_count"],
            "time_to_sleep_minutes": round(m["duration_to_sleep_s"] / 60.0, 1)
            if m["duration_to_sleep_s"] is not None
            else None,
            "time_to_wakeup_minutes": round(m["duration_to_wakeup_s"] / 60.0, 1)
            if m["duration_to_wakeup_s"] is not None
            else None,
            # A live reading only (no fallback to the last sample or the nightly average).
            "heart_rate": cur_hr if self_engine.occupied else None,
            "average_heart_rate": m["hr_avg"],
            "minimum_heart_rate": m["hr_min"],
            "maximum_heart_rate": m["hr_max"],
            "respiratory_rate": cur_rr if self_engine.occupied else None,
            "average_respiratory_rate": m["rr_avg"],
            "hrv_rmssd": m["hrv_rmssd"],
            "hrv_sdnn": m["hrv_sdnn"],
            "hrv_recovery_delta": m["hrv_recovery_delta"],
            "snoring_minutes": round(m["snoring_s"] / 60.0, 1),
            "snoring_episodes": m["snoring_episodes"],
            "hr_dip_pct": m["hr_dip_pct"],
            "afib_probability": m.get("afib_max"),
            "afib_high_minutes": m.get("afib_high_minutes", 0),
        }
    )
    return base_snap


def _estimated_sleep_ts(view: Any) -> set[int]:
    """Minutes whose sleep stage was guessed by Rule 4 (gap) or Rule 5 (HR lockout)."""
    return set(view.cuddle_gap_bridged_ts or ()) | set(view.cuddle_lockout_ts or ())


def _estimated_sleep_s(view: Any) -> int:
    est = _estimated_sleep_ts(view)
    return 60 * sum(1 for t, s in view.night.samples.items() if t in est and s.stage in (1, 2, 3))


def build_fused_night_detail(
    self_engine: SleepEngine,
    partner_engine: SleepEngine,
    partner_mac: str,
    night_id: str | None = None,
    cache: FusionCache | None = None,
    scope: str = "",
) -> dict[str, Any] | None:
    """Build a get_night_detail payload enhanced with dual-mat fusion."""
    night = self_engine.nights.get(night_id) if night_id else self_engine._latest_night()
    if night is None:
        return None
    peers = [self_engine.nights[nid] for nid in self_engine._ordered_night_ids()]
    return fused_night_detail(cached_fused_view(cache, scope, night, partner_engine, partner_mac, peers))


def fused_night_detail(view: FusedNightView) -> dict[str, Any]:
    """The get_night_detail payload of one fused night."""
    fn = view.night
    ordered = [fn.samples[t] for t in sorted(fn.samples)]
    m = view.withings_score.get("metrics") or _derive_night_metrics(fn)
    sleep_start_ts = m.get("sleep_start_ts")
    est_ts = _estimated_sleep_ts(view)
    stages = [
        0
        if (sleep_start_ts is not None and s.t < sleep_start_ts and s.stage in (1, 2, 3))
        else s.stage
        for s in ordered
    ]
    estimated = [1 if (s.t in est_ts and st in (1, 2, 3)) else 0 for s, st in zip(ordered, stages)]
    return {
        "night_id": fn.night_id,
        "start_ts": fn.start_ts,
        "end_ts": fn.end_ts,
        "sleep_start_ts": sleep_start_ts,
        "sleep_end_ts": m.get("sleep_end_ts"),
        "pre_sleep_s": m.get("pre_sleep_s", 0),
        "pre_sleep_active": bool(m.get("pre_sleep_active", False)),
        "in_progress": fn.in_progress,
        "completed": fn.completed,
        "withings_score": view.withings_score,
        "recovery_score": view.recovery_score,
        "crosstalk": view.crosstalk,
        "estimated_sleep_s": sum(estimated) * 60,
        "vitals_coverage": vitals_coverage(ordered),
        "series": {
            "t": [s.t for s in ordered],
            "pending": [1 if (s.live_only and s.stage != 15) else 0 for s in ordered],
            "stage": stages,
            "estimated": estimated,
            "hr": [
                s.hr_filtered
                if s.hr_filtered is not None
                else (s.hr if _valid_hr(s.hr, s.stage) else None)
                for s in ordered
            ],
            "rr": [
                s.rr_filtered
                if s.rr_filtered is not None
                else (s.rr if _valid_rr(s.rr, s.stage) else None)
                for s in ordered
            ],
            "hrv_rmssd": [
                s.hrv_rmssd if _valid_hrv(s.hrv_rmssd, s.hrv_quality, s.stage) else None
                for s in ordered
            ],
            "hrv_sdnn": [
                s.hrv_sdnn if _valid_hrv(s.hrv_sdnn, s.hrv_quality, s.stage) else None
                for s in ordered
            ],
            "snoring": [s.snoring for s in ordered],
            "mic_rms": [s.mic_rms for s in ordered],
            "breathing_prob": [s.breathing_prob for s in ordered],
            "ahi": [s.ahi for s in ordered],
            "press_mean": [s.press_mean for s in ordered],
            "mcu_temp": [s.mcu_temp for s in ordered],
            "mvt_score": [s.mvt_score for s in ordered],
            "afib": [s.afib_proba for s in ordered],
        },
    }


def fused_overview_row(n: NightSession, view: FusedNightView) -> dict[str, Any]:
    """One night of the fused overview payload."""
    ws = view.withings_score
    rs = view.recovery_score
    m = ws.get("metrics") or _derive_night_metrics(view.night)
    return {
        "night_id": n.night_id,
        "start_ts": view.night.start_ts,
        "end_ts": view.night.end_ts,
        "in_progress": n.in_progress,
        "completed": n.completed,
        "withings_score": ws.get("score"),
        "withings_pillars": ws.get("pillars"),
        "recovery_score": rs.get("score"),
        "recovery_pillars": rs.get("pillars"),
        "recovery_insights": rs.get("insights"),
        "total_sleep_s": m["total_sleep_s"],
        "estimated_sleep_s": _estimated_sleep_s(view),
        "time_in_bed_s": m["time_in_bed_s"],
        "sleep_start_ts": m.get("sleep_start_ts"),
        "sleep_end_ts": m.get("sleep_end_ts"),
        "pre_sleep_s": m.get("pre_sleep_s", 0),
        "pre_sleep_active": bool(m.get("pre_sleep_active", False)),
        "waso_s": m.get("waso_s", 0),
        "efficiency": m["efficiency"],
        "light_s": m["light_s"],
        "deep_s": m["deep_s"],
        "rem_s": m["rem_s"],
        "awake_s": m["awake_s"],
        "wakeup_count": m["wakeup_count"],
        "duration_to_sleep_s": m["duration_to_sleep_s"],
        "duration_to_wakeup_s": m["duration_to_wakeup_s"],
        "hr_avg": m["hr_avg"],
        "hr_min": m["hr_min"],
        "hr_max": m["hr_max"],
        "hr_dip_pct": m["hr_dip_pct"],
        "rr_avg": m["rr_avg"],
        "rr_min": m["rr_min"],
        "rr_max": m["rr_max"],
        "hrv_rmssd": m["hrv_rmssd"],
        "hrv_sdnn": m["hrv_sdnn"],
        "hrv_recovery_delta": m["hrv_recovery_delta"],
        "snoring_s": m["snoring_s"],
        "snoring_episodes": m["snoring_episodes"],
        "ahi": m["ahi"],
        "afib_max": m.get("afib_max"),
        "afib_high_minutes": m.get("afib_high_minutes", 0),
        "crosstalk": view.crosstalk,
    }


class FusionCache:
    """Bounded caches of fused nights, keyed per night by the revisions that decide the result.

    A night's fused result depends on its own stored data, on the partner nights that overlap
    it and on the preceding nights the regularity pillar compares against. `fusion_key` folds
    exactly those into one comparable value; a stale entry simply fails the comparison and is
    replaced. Eviction is oldest-first, so a busy overview never throws away everything else.
    Touched on the event loop only.
    """

    def __init__(self, max_rows: int = 2 * MAX_STORED_NIGHTS + 32, max_views: int = 12) -> None:
        self._max = {"rows": max_rows, "views": max_views}
        self._store: dict[str, OrderedDict[Any, tuple[Any, Any]]] = {
            "rows": OrderedDict(),
            "views": OrderedDict(),
        }

    def get(self, kind: str, ident: Any, key: Any) -> Any | None:
        store = self._store[kind]
        hit = store.get(ident)
        if hit is None or hit[0] != key:
            return None
        store.move_to_end(ident)
        return hit[1]

    def put(self, kind: str, ident: Any, key: Any, value: Any) -> None:
        store = self._store[kind]
        store[ident] = (key, value)
        store.move_to_end(ident)
        while len(store) > self._max[kind]:
            store.popitem(last=False)

    def size(self, kind: str) -> int:
        return len(self._store[kind])


_OVERLAP_MARGIN_S = 3600


def _overlapping_partner_nights(
    night: NightSession, partner_engine: Any
) -> list[NightSession]:
    lo = night.start_ts - _OVERLAP_MARGIN_S
    hi = night.end_ts + _OVERLAP_MARGIN_S
    return [p for p in partner_engine.nights.values() if p.end_ts >= lo and p.start_ts <= hi]


def fusion_key(night: NightSession, partner_engine: Any, peers: list[NightSession]) -> tuple[Any, ...]:
    """Everything the fused result of ``night`` depends on, as one comparable value."""
    return (
        night.rev,
        night.start_ts,
        night.end_ts,
        night.in_progress,
        night.completed,
        len(night.samples),
        tuple(sorted((p.night_id, p.rev, len(p.samples)) for p in _overlapping_partner_nights(night, partner_engine))),
        tuple((p.night_id, p.start_ts, p.end_ts) for p in regularity_peers(night, peers)),
    )


@dataclass
class FrozenFusionInput:
    """A private copy of what fusing one night reads, safe to hand to an executor thread."""

    night: NightSession
    partner_engine: Any
    peers: list[NightSession]


def _copy_sample(s: MinuteSample) -> MinuteSample:
    # A minute sample holds plain numbers only, so a shallow __dict__ copy is a full copy and
    # about ten times cheaper than dataclasses.replace.
    c = object.__new__(MinuteSample)
    c.__dict__.update(s.__dict__)
    return c


def _copy_night(night: NightSession, *, samples: bool = True, window: tuple[int, int] | None = None) -> NightSession:
    if not samples:
        kept: dict[int, MinuteSample] = {}
    elif window is None:
        kept = {t: _copy_sample(s) for t, s in night.samples.items()}
    else:
        kept = {t: _copy_sample(s) for t, s in night.samples.items() if window[0] <= t <= window[1]}
    return NightSession(
        night_id=night.night_id,
        start_ts=night.start_ts,
        end_ts=night.end_ts,
        in_progress=night.in_progress,
        completed=night.completed,
        activity_id=night.activity_id,
        samples=kept,
        activity_summary=dict(night.activity_summary),
        night_events=dict(night.night_events),
        withings_score=night.withings_score,
        recovery_score=night.recovery_score,
        rev=night.rev,
    )


def freeze_fusion_input(
    night: NightSession, partner_engine: Any, peers: list[NightSession]
) -> FrozenFusionInput:
    """Copy the night, the partner samples near it and the regularity peers (event loop)."""
    window = (night.start_ts - _OVERLAP_MARGIN_S, night.end_ts + _OVERLAP_MARGIN_S)
    partner_nights = {
        p.night_id: _copy_night(p, window=window)
        for p in _overlapping_partner_nights(night, partner_engine)
    }
    return FrozenFusionInput(
        night=_copy_night(night),
        partner_engine=SimpleNamespace(nights=partner_nights),
        peers=[_copy_night(p, samples=False) for p in regularity_peers(night, peers)],
    )


def fuse_frozen(frozen: FrozenFusionInput, partner_mac: str) -> FusedNightView:
    return fuse_night_session(
        frozen.night, frozen.partner_engine, partner_mac, peer_nights=frozen.peers
    )


def cached_fused_view(
    cache: FusionCache | None,
    scope: str,
    night: NightSession,
    partner_engine: SleepEngine,
    partner_mac: str,
    peers: list[NightSession],
) -> FusedNightView:
    """The fused view of one night, reused while nothing it depends on has changed."""
    if cache is None:
        return fuse_night_session(night, partner_engine, partner_mac, peer_nights=peers)
    ident = (scope, night.night_id)
    key = fusion_key(night, partner_engine, peers)
    view = cache.get("views", ident, key)
    if view is None:
        view = fuse_night_session(night, partner_engine, partner_mac, peer_nights=peers)
        cache.put("views", ident, key, view)
    return view


def build_fused_overview(
    self_engine: SleepEngine,
    partner_engine: SleepEngine,
    partner_mac: str,
    nights: int = 14,
    skip: int = 0,
    cache: FusionCache | None = None,
    scope: str = "",
) -> dict[str, Any]:
    """Build a multi-night get_overview payload enhanced with dual-mat fusion."""
    ordered_ids = self_engine._ordered_sleep_history_ids()
    peers = [self_engine.nights[nid] for nid in ordered_ids]
    history: list[dict[str, Any]] = []
    for nid in reversed(history_page(ordered_ids, nights, skip)):
        n = self_engine.nights[nid]
        if cache is None:
            history.append(
                fused_overview_row(n, fuse_night_session(n, partner_engine, partner_mac, peer_nights=peers))
            )
            continue
        ident = (scope, nid)
        key = fusion_key(n, partner_engine, peers)
        row = cache.get("rows", ident, key)
        if row is None:
            view = cache.get("views", ident, key) or fuse_night_session(
                n, partner_engine, partner_mac, peer_nights=peers
            )
            row = fused_overview_row(n, view)
            cache.put("rows", ident, key, row)
        history.append(row)
    return {
        "in_bed": self_engine.occupied,
        "snapshot": build_fused_snapshot(self_engine, partner_engine, partner_mac),
        "nights": history,
    }
