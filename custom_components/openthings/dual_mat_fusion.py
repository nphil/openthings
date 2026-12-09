"""Non-destructive hub-side dual-mat cross-correlation fusion for shared beds.

When two WSM02 sleep mats share a bed_id (Left + Right), mechanical vibrations,
ballistocardiographic pulses, and acoustic snoring energy can bleed across the
mattress. This module pairs both SleepEngine instances read-only at query time
and produces fused snapshots, night details, and multi-night overviews without
mutating raw MinuteSample records stored on disk.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import statistics
from typing import Any

from .const import MAX_STORED_NIGHTS, SLEEP_STAGE_MAP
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

# Rule 3: Ghost heartbeat / bleed-through rejection thresholds.
SELF_WEAK_GAIN_MIN = 240
SELF_MARGINAL_GAIN_MIN = 200
PARTNER_GAIN_ADVANTAGE_MIN = 15
GHOST_HR_DIFF_MAX = 1.5
GHOST_RR_DIFF_MAX = 1.0
GHOST_MIN_CONSECUTIVE = 2


def _raw_valid_hr(sample: MinuteSample) -> float | None:
    val = sample.hr if sample.hr is not None else sample.hr_filtered
    return val if _valid_hr(val, sample.hrrr_gain, sample.stage) else None


def _raw_valid_rr(sample: MinuteSample) -> float | None:
    val = sample.rr if sample.rr is not None else sample.rr_filtered
    return val if _valid_rr(val, sample.hrrr_gain, sample.stage) else None


def _effective_hr(sample: MinuteSample) -> float | None:
    val = sample.hr_filtered if sample.hr_filtered is not None else sample.hr
    return val if _valid_hr(val, sample.hrrr_gain, sample.stage) else None


def _effective_rr(sample: MinuteSample) -> float | None:
    val = sample.rr_filtered if sample.rr_filtered is not None else sample.rr
    return val if _valid_rr(val, sample.hrrr_gain, sample.stage) else None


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


def _snore_dominance_secondary(sample: MinuteSample) -> float:
    """Secondary pneumatic + breathing cue score used only when mic_rms is close."""
    bp = float(sample.breathing_prob or 0)
    gain_bonus = 20.0 if (sample.hrrr_gain is not None and 0 < sample.hrrr_gain < 240) else 0.0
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
        return _snore_dominance_secondary(partner_s) >= (
            _snore_dominance_secondary(self_s) + SNORE_SECONDARY_MARGIN
        )

    # Fallback when mic_rms is unavailable: require strong breathing + better coupling.
    s_bp = self_s.breathing_prob or 0
    p_bp = partner_s.breathing_prob or 0
    if (
        p_bp >= 40
        and s_bp <= 10
        and partner_s.hrrr_gain is not None
        and self_s.hrrr_gain is not None
        and partner_s.hrrr_gain + PARTNER_GAIN_ADVANTAGE_MIN <= self_s.hrrr_gain
    ):
        return True
    return False


def _is_partner_motion_burst(self_s: MinuteSample, partner_s: MinuteSample) -> bool:
    """Return True when partner moves sharply while self is calm in bed."""
    if self_s.stage == 15:
        return False
    p_mvt = partner_s.mvt_score
    if p_mvt is None or p_mvt < PARTNER_MOTION_MIN_SCORE:
        return False
    s_mvt = self_s.mvt_score if self_s.mvt_score is not None else 0
    if s_mvt > SELF_CALM_MAX_MVT:
        return False
    return float(p_mvt) >= max(float(PARTNER_MOTION_MIN_SCORE), PARTNER_MOTION_RATIO * max(1.0, float(s_mvt)))


def _is_ghost_bleed_candidate(self_s: MinuteSample, partner_s: MinuteSample) -> bool:
    """Return True when weakly coupled self vitals mirror strongly coupled partner."""
    if self_s.stage == 15 or partner_s.stage == 15:
        return False
    s_gain = self_s.hrrr_gain
    p_gain = partner_s.hrrr_gain
    if s_gain is None or p_gain is None or p_gain <= 0:
        return False
    weak_self = s_gain >= SELF_WEAK_GAIN_MIN or (
        s_gain >= SELF_MARGINAL_GAIN_MIN
        and self_s.hrv_quality is not None
        and self_s.hrv_quality == 0
    )
    if not weak_self:
        return False
    if p_gain + PARTNER_GAIN_ADVANTAGE_MIN > s_gain:
        return False

    s_hr = _effective_hr(self_s)
    p_hr = _effective_hr(partner_s)
    if s_hr is None or p_hr is None:
        return False
    if abs(s_hr - p_hr) > GHOST_HR_DIFF_MAX:
        return False

    s_rr = _effective_rr(self_s)
    p_rr = _effective_rr(partner_s)
    if s_rr is not None and p_rr is not None and abs(s_rr - p_rr) > GHOST_RR_DIFF_MAX:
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
        if _valid_hr(s.hr, s.hrrr_gain, s.stage) and s.hr is not None:
            valid_hr_pts.append((t, s.hr))
        if _valid_rr(s.rr, s.hrrr_gain, s.stage) and s.rr is not None:
            valid_rr_pts.append((t, s.rr))

    for series, attr in ((valid_hr_pts, "hr_filtered"), (valid_rr_pts, "rr_filtered")):
        vals = [v for _, v in series]
        for idx, (t, _) in enumerate(series):
            lo = max(0, idx - 1)
            hi = min(len(vals), idx + 2)
            setattr(samples[t], attr, round(statistics.median(vals[lo:hi]), 1))


def _format_crosstalk_insight(
    snore_reassigned: int,
    motion_epochs: int,
    ghost_epochs: int,
) -> str | None:
    """Build a concise human-readable insight line when crosstalk was filtered."""
    total = snore_reassigned + motion_epochs + ghost_epochs
    if total <= 0:
        return None
    parts: list[str] = []
    if snore_reassigned > 0:
        parts.append(f"{snore_reassigned}m snoring")
    if motion_epochs > 0:
        parts.append(f"{motion_epochs}m motion")
    if ghost_epochs > 0:
        parts.append(f"{ghost_epochs}m ghost HR")
    return f"Dual-mat fusion filtered {', '.join(parts)}"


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
                    if j != idx and raw_hrs[j] is not None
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
                    if j != idx and raw_rrs[j] is not None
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

    motion_vital_ts = motion_hr_filtered_ts | motion_rr_filtered_ts
    motion_epochs_ts = motion_stage_smoothed_ts | motion_vital_ts
    vital_suppressed_ts = motion_vital_ts | ghost_hr_ts
    filtered_ts = snore_reassigned_ts | motion_epochs_ts | ghost_hr_ts

    if not filtered_ts:
        crosstalk = {
            "enabled": True,
            "partner_mac": partner_mac,
            "partner_motion_epochs": 0,
            "partner_motion_stage_smoothed": 0,
            "partner_motion_vital_filtered": 0,
            "shared_snore_reassigned_min": 0,
            "ghost_hr_epochs": 0,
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

    # Construct an ephemeral cloned NightSession with fused samples (raw night untouched).
    cloned_samples: dict[int, MinuteSample] = {}
    stage_add_s = {1: 0, 2: 0, 3: 0}
    for s in ordered:
        cs = replace(s)
        if s.t in snore_reassigned_ts:
            cs.snoring = 0
        if s.t in motion_stage_smoothed_ts:
            target_st = motion_stage_target[s.t]
            cs.stage = target_st
            stage_add_s[target_st] += 60
        if s.t in motion_hr_filtered_ts or s.t in ghost_hr_ts:
            cs.hr = None
            cs.hr_filtered = None
        if s.t in motion_rr_filtered_ts or s.t in ghost_hr_ts:
            cs.rr = None
            cs.rr_filtered = None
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

    if motion_stage_smoothed_ts:
        smoothed_s = len(motion_stage_smoothed_ts) * 60
        if _opt_int(cloned_summary.get("awake")) is not None:
            cloned_summary["awake"] = max(0, int(cloned_summary["awake"]) - smoothed_s)
        if _opt_int(cloned_events.get("wakeupduration")) is not None:
            cloned_events["wakeupduration"] = max(
                0, int(cloned_events["wakeupduration"]) - smoothed_s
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

    fused_night = NightSession(
        night_id=night.night_id,
        start_ts=night.start_ts,
        end_ts=night.end_ts,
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
    )


def build_fused_snapshot(
    self_engine: SleepEngine,
    partner_engine: SleepEngine,
    partner_mac: str,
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
    view = fuse_night_session(night, partner_engine, partner_mac, peer_nights=peers)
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
        if (self_engine.in_bed and sample_is_fresh)
        else ("awake" if self_engine.in_bed else "not_in_bed")
    )
    asleep = bool(
        self_engine.in_bed and sample_is_fresh and latest_sample is not None and latest_sample.stage in (1, 2, 3)
    )
    snoring_now = bool(
        self_engine.in_bed
        and sample_is_fresh
        and latest_sample is not None
        and (latest_sample.snoring or 0) > 0
    )

    cur_hr = (
        _effective_hr(latest_sample)
        if (latest_sample is not None and (not self_engine.in_bed or sample_is_fresh))
        else None
    )
    cur_rr = (
        _effective_rr(latest_sample)
        if (latest_sample is not None and (not self_engine.in_bed or sample_is_fresh))
        else None
    )

    base_snap.update(
        {
            "asleep": asleep,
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
            "heart_rate": cur_hr if self_engine.in_bed else (cur_hr if cur_hr is not None else m["hr_avg"]),
            "average_heart_rate": m["hr_avg"],
            "minimum_heart_rate": m["hr_min"],
            "maximum_heart_rate": m["hr_max"],
            "respiratory_rate": cur_rr if self_engine.in_bed else (cur_rr if cur_rr is not None else m["rr_avg"]),
            "average_respiratory_rate": m["rr_avg"],
            "snoring_minutes": round(m["snoring_s"] / 60.0, 1),
            "snoring_episodes": m["snoring_episodes"],
            "hr_dip_pct": m["hr_dip_pct"],
        }
    )
    return base_snap


def build_fused_night_detail(
    self_engine: SleepEngine,
    partner_engine: SleepEngine,
    partner_mac: str,
    night_id: str | None = None,
) -> dict[str, Any] | None:
    """Build a get_night_detail payload enhanced with dual-mat fusion."""
    night = self_engine.nights.get(night_id) if night_id else self_engine._latest_night()
    if night is None:
        return None
    peers = [self_engine.nights[nid] for nid in self_engine._ordered_night_ids()]
    view = fuse_night_session(night, partner_engine, partner_mac, peer_nights=peers)
    fn = view.night
    ordered = [fn.samples[t] for t in sorted(fn.samples)]
    return {
        "night_id": fn.night_id,
        "start_ts": fn.start_ts,
        "end_ts": fn.end_ts,
        "in_progress": fn.in_progress,
        "completed": fn.completed,
        "withings_score": view.withings_score,
        "recovery_score": view.recovery_score,
        "crosstalk": view.crosstalk,
        "series": {
            "t": [s.t for s in ordered],
            "stage": [s.stage for s in ordered],
            "hr": [
                s.hr_filtered
                if s.hr_filtered is not None
                else (s.hr if _valid_hr(s.hr, s.hrrr_gain, s.stage) else None)
                for s in ordered
            ],
            "rr": [
                s.rr_filtered
                if s.rr_filtered is not None
                else (s.rr if _valid_rr(s.rr, s.hrrr_gain, s.stage) else None)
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
        },
    }


def build_fused_overview(
    self_engine: SleepEngine,
    partner_engine: SleepEngine,
    partner_mac: str,
    nights: int = 14,
) -> dict[str, Any]:
    """Build a multi-night get_overview payload enhanced with dual-mat fusion."""
    ordered_ids = self_engine._ordered_night_ids()
    peers = [self_engine.nights[nid] for nid in ordered_ids]
    ids = ordered_ids[-max(1, min(MAX_STORED_NIGHTS, nights)) :]
    history: list[dict[str, Any]] = []
    for nid in reversed(ids):
        n = self_engine.nights[nid]
        view = fuse_night_session(n, partner_engine, partner_mac, peer_nights=peers)
        ws = view.withings_score
        rs = view.recovery_score
        m = ws.get("metrics") or _derive_night_metrics(view.night)
        history.append(
            {
                "night_id": n.night_id,
                "start_ts": n.start_ts,
                "end_ts": n.end_ts,
                "in_progress": n.in_progress,
                "completed": n.completed,
                "withings_score": ws.get("score"),
                "withings_pillars": ws.get("pillars"),
                "recovery_score": rs.get("score"),
                "recovery_pillars": rs.get("pillars"),
                "recovery_insights": rs.get("insights"),
                "total_sleep_s": m["total_sleep_s"],
                "time_in_bed_s": m["time_in_bed_s"],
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
                "crosstalk": view.crosstalk,
            }
        )
    return {
        "in_bed": self_engine.in_bed,
        "snapshot": build_fused_snapshot(self_engine, partner_engine, partner_mac),
        "nights": history,
    }
