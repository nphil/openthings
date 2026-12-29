"""Error-corrected sleep and biometric analytics engine for OpenThings WSM02."""

from __future__ import annotations

import copy
import csv
import io
import itertools
import json
import math
import statistics
import time
from dataclasses import dataclass, field, replace
from typing import Any

from .const import (
    ASLEEP_CONFIRM_S,
    AWAKE_CONFIRM_S,
    BED_ASLEEP_CONFIRM_S,
    BED_ENTRY_SETTLE_S,
    BED_ROWS,
    EVENT_ASLEEP,
    EVENT_AWAKE,
    EVENT_IN_BED,
    EVENT_OUT_OF_BED,
    LONG_AWAKE_S,
    MAX_STORED_NIGHTS,
    EMPTY_LOAD_PRESS,
    ROW_EXIT_DROP_PRESS,
    ROW_EXIT_GRACE_S,
    ROW_EXIT_LOST_EVENT_S,
    ROW_EXIT_STILL_PRESS,
    ROW_EXIT_STILL_ROWS,
    ROW_OPENS_LOAD_SHARE,
    SLEEP_STAGE_MAP,
    STILL_AWAKE_MAX_PCT,
    UP_MAX_S,
    UP_MIN_IN_BED_S,
    UP_SLEPT_ENOUGH_S,
)
from .watch import apply_watch

AFIB_HIGH_PROBA = 50  # afib_proba (0-100) counted as "high" in asleep minutes
NEW_NIGHT_GAP_S = 45 * 60
# What a summary says about a night without adding anything up.
_SUMMARY_STATE_KEYS = ("startdate", "enddate", "completed", "in_progress", "inprogress", "mic_muted")
OVERNIGHT_MERGE_MAX_GAP_S = 3 * 3600
OVERNIGHT_MERGE_MAX_SPAN_S = 14 * 3600
# A nap after the main night: an empty stretch of at least NAP_MIN_BREAK_S that follows a
# stay of at least NAP_MIN_MAIN_STAY_S with at least NAP_MIN_MAIN_SLEEP_S of sleep, and
# that is followed by at least NAP_MIN_SLEEP_S of sleep, ends the night (see _nap_break).
NAP_MIN_BREAK_S = 30 * 60
NAP_MIN_MAIN_STAY_S = 6 * 3600
NAP_MIN_MAIN_SLEEP_S = 4 * 3600
NAP_MIN_SLEEP_S = 20 * 60
# For the regularity pillar: a stay under REGULARITY_NAP_MAX_STAY_S that lies within
# REGULARITY_NAP_NEAR_S of a longer one is a nap, not a bedtime (see _is_nap_by_times).
REGULARITY_NAP_MAX_STAY_S = 4 * 3600
REGULARITY_NAP_NEAR_S = 10 * 3600
# Deep and REM are judged in minutes against this night, so a short night cannot reach the
# full mark with a good share of very little sleep.
FULL_NIGHT_S = 450 * 60


def _nap_break(stay_s: int, sleep_before_s: int, break_s: int, sleep_after_s: int) -> bool:
    """True when an empty stretch ends the main night and what follows is a nap.

    A bathroom trip or a short spell awake in the small hours stays inside the night:
    the break must come after a long stay with real sleep (the morning wake) and be
    followed by real sleep, so a blip on the mat after getting up does not count.
    """
    return (
        break_s >= NAP_MIN_BREAK_S
        and stay_s >= NAP_MIN_MAIN_STAY_S
        and sleep_before_s >= NAP_MIN_MAIN_SLEEP_S
        and sleep_after_s >= NAP_MIN_SLEEP_S
    )


EVENT_EPOCH_SKEW_S = 300  # a mat's clock may run a little ahead; more than this is not "now"
# An empty mat normally sits between about 30 and 50 mmHg (its own daily refill stops near 40).
# At or above this level several restarts have each pumped in more air. Unit of the rows: mmHg * 100.
HIGH_EMPTY_PRESS = 6500


def clamp_event_epoch(epoch: int, now: float | None = None) -> int:
    """An event time never lies in the future: a later stamp would make the gate in
    `ingest_event` reject every real event until that time (the bed would stay "occupied" or
    "empty" for days). A stamp more than a few minutes ahead counts as "now"."""
    now_s = int(time.time() if now is None else now)
    epoch = int(epoch)
    return now_s if epoch > now_s + EVENT_EPOCH_SKEW_S else epoch


def _opt_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _opt_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, val))


# `hrrr_gain` says nothing about whether a rate is valid: it is the step of the mat's amplifier
# (0 lowest, for a strong signal, to 2) or 255 when the step changed within the minute. A minute
# without a rate carries 0 in the rate itself.
def _valid_hr(hr: float | None, stage: int) -> bool:
    return stage != 15 and hr is not None and 35.0 <= hr <= 150.0


def _valid_rr(rr: float | None, stage: int) -> bool:
    return stage != 15 and rr is not None and 6.0 <= rr <= 40.0


def _valid_hrv(val: float | None, quality: int | None, stage: int) -> bool:
    if stage == 15 or val is None:
        return False
    if quality is not None and quality <= 0:
        return False
    return 5.0 <= val <= 250.0


def vitals_coverage(ordered: list[MinuteSample]) -> dict[str, Any]:
    """How much of the asleep minutes carry a heart and breathing rate.

    The percentages cover the minutes the 6-hourly CSV has delivered; ``pending_min`` says
    how many have come only from the live upload so far.
    """
    asleep = [s for s in ordered if s.stage in (1, 2, 3)]
    confirmed = [s for s in asleep if not s.live_only]
    hr_n = sum(1 for s in confirmed if _valid_hr(s.hr, s.stage))
    rr_n = sum(1 for s in confirmed if _valid_rr(s.rr, s.stage))

    def pct(n: int) -> float | None:
        return round(100.0 * n / len(confirmed), 1) if confirmed else None

    return {
        "asleep_min": len(asleep),
        "confirmed_min": len(confirmed),
        "pending_min": len(asleep) - len(confirmed),
        "hr_valid_min": hr_n,
        "hr_valid_pct": pct(hr_n),
        "rr_valid_min": rr_n,
        "rr_valid_pct": pct(rr_n),
    }


@dataclass
class MinuteSample:
    """Single 60-second biometric epoch from WSM02."""

    t: int
    stage: int = 15
    stage_raw: int | None = None
    still_awake: int | None = None
    hr: float | None = None
    hr_filtered: float | None = None
    rr: float | None = None
    rr_filtered: float | None = None
    snoring: int | None = None
    hrrr_gain: int | None = None
    press_mean: int | None = None
    mcu_temp: float | None = None
    mic_rms: int | None = None
    breathing_prob: int | None = None
    ahi: int | None = None
    hrv_sdnn: int | None = None
    hrv_rmssd: int | None = None
    afib_proba: int | None = None
    mvt_score: int | None = None
    hrv_quality: int | None = None
    # 1 while the minute came only from the live upload, which has no microphone level, mat
    # temperature, gain or AFib column; the 6-hourly CSV replaces it.
    live_only: int | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        """Serialize non-None sample fields compactly."""
        out: dict[str, Any] = {"t": self.t, "s": self.stage}
        fields = (
            ("sr", self.stage_raw),
            ("sa", self.still_awake),
            ("hr", self.hr),
            ("hrf", self.hr_filtered),
            ("rr", self.rr),
            ("rrf", self.rr_filtered),
            ("sn", self.snoring),
            ("g", self.hrrr_gain),
            ("pm", self.press_mean),
            ("mt", self.mcu_temp),
            ("mic", self.mic_rms),
            ("bp", self.breathing_prob),
            ("ahi", self.ahi),
            ("sd", self.hrv_sdnn),
            ("rm", self.hrv_rmssd),
            ("af", self.afib_proba),
            ("mv", self.mvt_score),
            ("hq", self.hrv_quality),
            ("lv", self.live_only),
        )
        for key, val in fields:
            if val is not None:
                out[key] = val
        return out

    @classmethod
    def from_compact_dict(cls, raw: dict[str, Any]) -> MinuteSample:
        return cls(
            t=int(raw["t"]),
            stage=int(raw.get("s", 15)),
            stage_raw=_opt_int(raw.get("sr")),
            still_awake=_opt_int(raw.get("sa")),
            hr=_opt_float(raw.get("hr")),
            hr_filtered=_opt_float(raw.get("hrf")),
            rr=_opt_float(raw.get("rr")),
            rr_filtered=_opt_float(raw.get("rrf")),
            snoring=_opt_int(raw.get("sn")),
            hrrr_gain=_opt_int(raw.get("g")),
            press_mean=_opt_int(raw.get("pm")),
            mcu_temp=_opt_float(raw.get("mt")),
            mic_rms=_opt_int(raw.get("mic")),
            breathing_prob=_opt_int(raw.get("bp")),
            ahi=_opt_int(raw.get("ahi")),
            hrv_sdnn=_opt_int(raw.get("sd")),
            hrv_rmssd=_opt_int(raw.get("rm")),
            afib_proba=_opt_int(raw.get("af")),
            mvt_score=_opt_int(raw.get("mv")),
            hrv_quality=_opt_int(raw.get("hq")),
            live_only=_opt_int(raw.get("lv")),
        )


_SAMPLE_COL_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("sr", "stage_raw", "int"),
    ("sa", "still_awake", "int"),
    ("hr", "hr", "float"),
    ("hrf", "hr_filtered", "float"),
    ("rr", "rr", "float"),
    ("rrf", "rr_filtered", "float"),
    ("sn", "snoring", "int"),
    ("g", "hrrr_gain", "int"),
    ("pm", "press_mean", "int"),
    ("mt", "mcu_temp", "float"),
    ("mic", "mic_rms", "int"),
    ("bp", "breathing_prob", "int"),
    ("ahi", "ahi", "int"),
    ("sd", "hrv_sdnn", "int"),
    ("rm", "hrv_rmssd", "int"),
    ("af", "afib_proba", "int"),
    ("mv", "mvt_score", "int"),
    ("hq", "hrv_quality", "int"),
    ("lv", "live_only", "int"),
)


def _encode_samples_columnar(samples: dict[int, MinuteSample]) -> dict[str, Any]:
    """Encode minute samples as delta-timestamped sparse columnar arrays for high compression."""
    if not samples:
        return {}
    ordered_ts = sorted(samples)
    t0 = ordered_ts[0]
    dts: list[int] = []
    stages: list[int] = []
    prev_t = t0
    ordered_samples: list[MinuteSample] = []
    for ts in ordered_ts:
        dts.append(ts - prev_t)
        prev_t = ts
        s = samples[ts]
        ordered_samples.append(s)
        stages.append(s.stage)

    col: dict[str, Any] = {"t0": t0, "dt": dts, "s": stages}
    for key, attr, _kind in _SAMPLE_COL_FIELDS:
        vals = [getattr(s, attr) for s in ordered_samples]
        if any(v is not None for v in vals):
            col[key] = vals
    return col


def _decode_samples_columnar(col: dict[str, Any]) -> dict[int, MinuteSample]:
    """Decode delta-timestamped columnar sample arrays back into MinuteSample objects."""
    dts = col.get("dt")
    if not isinstance(dts, list) or not dts:
        return {}
    t0 = int(col.get("t0", 0))
    stages = col.get("s") or []
    samples: dict[int, MinuteSample] = {}
    cur_t = t0
    for idx, dt_val in enumerate(dts):
        cur_t += int(dt_val)
        st = int(stages[idx]) if idx < len(stages) and stages[idx] is not None else 15
        kwargs: dict[str, Any] = {}
        for key, attr, kind in _SAMPLE_COL_FIELDS:
            arr = col.get(key)
            if isinstance(arr, list) and idx < len(arr) and arr[idx] is not None:
                kwargs[attr] = _opt_int(arr[idx]) if kind == "int" else _opt_float(arr[idx])
        samples[cur_t] = MinuteSample(t=cur_t, stage=st, **kwargs)
    return samples


# One representation for a night's summary, whoever wrote it (mat firmware, Withings
# cloud, a Withings export, a native backup). The firmware totals are `activity_summary`
# seconds: sleep_light, sleep_deep, sleep_rem, awake, rmssd, sdnn. Imports add two keys the
# mat never sends: the cloud's own score and, for a night that has no stage split, the
# total time asleep in seconds.
IMPORTED_SCORE_KEY = "imported_sleep_score"
IMPORTED_TOTAL_KEY = "imported_total_sleep"
# Names 0.10.18 and older imports stored in `activity_summary` -> canonical name.
_LEGACY_IMPORT_SUMMARY_KEYS: dict[str, str] = {
    "lightsleepduration": "sleep_light",
    "deepsleepduration": "sleep_deep",
    "remsleepduration": "sleep_rem",
    "wakeupduration": "awake",
    "sleep_score": IMPORTED_SCORE_KEY,
    "hrv_rmssd": "rmssd",
    "hrv_sdnn": "sdnn",
    "total_sleep_time": IMPORTED_TOTAL_KEY,
}
# Only those imports wrote one of these into the summary (the mat keeps such names in
# `night_events`), so their presence marks a night to migrate.
_LEGACY_IMPORT_SIGNATURE = ("lightsleepduration", "deepsleepduration", "remsleepduration", "total_sleep_time", "sleep_score")


def migrate_imported_summary(summary: dict[str, Any]) -> bool:
    """Rename a stored import's old summary keys to the canonical ones, in place."""
    if not any(k in summary for k in _LEGACY_IMPORT_SIGNATURE):
        return False
    for old, new in _LEGACY_IMPORT_SUMMARY_KEYS.items():
        if old in summary:
            value = summary.pop(old)
            summary.setdefault(new, value)
    return True


_NIGHT_REVS = itertools.count(1)


@dataclass
class NightSession:
    """One sleep session containing minute epochs and activity summaries.

    ``rev`` is a process-wide, ever-increasing stamp set every time the night is recomputed, so
    "same night, same rev" means "same stored data" for caches. It is not persisted.
    """

    night_id: str
    start_ts: int
    end_ts: int
    in_progress: bool = True
    completed: bool = False
    activity_id: int | None = None
    samples: dict[int, MinuteSample] = field(default_factory=dict)
    activity_summary: dict[str, Any] = field(default_factory=dict)
    night_events: dict[str, Any] = field(default_factory=dict)
    withings_score: dict[str, Any] = field(default_factory=dict)
    recovery_score: dict[str, Any] = field(default_factory=dict)
    # What a linked watch or sensor said about this night (watch.py). The rows above stay the mat's own.
    watch: dict[str, Any] = field(default_factory=dict)
    rev: int = field(default=0, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        """A stable snapshot: nothing in it is shared with the live session, so another
        thread can serialize it while the engine keeps changing."""
        return {
            "night_id": self.night_id,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "in_progress": self.in_progress,
            "completed": self.completed,
            "activity_id": self.activity_id,
            "samples_col": _encode_samples_columnar(self.samples),
            "activity_summary": copy.deepcopy(self.activity_summary),
            "night_events": copy.deepcopy(self.night_events),
            "withings_score": copy.deepcopy(self.withings_score),
            "recovery_score": copy.deepcopy(self.recovery_score),
            **({"watch": copy.deepcopy(self.watch)} if self.watch else {}),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> NightSession:
        samples: dict[int, MinuteSample] = {}
        col = raw.get("samples_col")
        if isinstance(col, dict) and col:
            samples = _decode_samples_columnar(col)
        else:
            for item in raw.get("samples", []):
                sample = MinuteSample.from_compact_dict(item)
                samples[sample.t] = sample
        activity_summary = dict(raw.get("activity_summary") or {})
        migrate_imported_summary(activity_summary)
        return cls(
            night_id=str(raw["night_id"]),
            start_ts=int(raw["start_ts"]),
            end_ts=int(raw.get("end_ts", raw["start_ts"])),
            in_progress=bool(raw.get("in_progress", False)),
            completed=bool(raw.get("completed", False)),
            activity_id=_opt_int(raw.get("activity_id")),
            samples=samples,
            activity_summary=activity_summary,
            night_events=dict(raw.get("night_events") or {}),
            withings_score=dict(raw.get("withings_score") or {}),
            recovery_score=dict(raw.get("recovery_score") or {}),
            watch=dict(raw.get("watch") or {}),
        )


def filter_vitals(samples: dict[int, MinuteSample]) -> None:
    """Fill `hr_filtered` and `rr_filtered` with the median of each valid rate and its neighbours."""
    ordered = [samples[t] for t in sorted(samples)]
    for attr, valid in (("hr", _valid_hr), ("rr", _valid_rr)):
        points = []
        for s in ordered:
            setattr(s, f"{attr}_filtered", None)
            if valid(getattr(s, attr), s.stage):
                points.append(s)
        rates = [getattr(s, attr) for s in points]
        for i, s in enumerate(points):
            setattr(s, f"{attr}_filtered", round(statistics.median(rates[max(0, i - 1) : i + 2]), 1))


def correct_by_watch(
    samples: dict[int, MinuteSample], summary: dict[str, Any], events: dict[str, Any], record: dict[str, Any]
) -> dict[str, int]:
    """Apply a watch to this copy of a night, and correct the heart totals the mat worked out itself.

    The mat smooths in its own way, so its totals are not replaced by ones taken from the minutes. The
    average moves by what the corrections change; the lowest and highest only change when the minutes'
    own lowest or highest did.
    """

    def rates() -> list[float]:
        filter_vitals(samples)
        return [s.hr_filtered for s in samples.values() if s.hr_filtered is not None]

    def moved(total: float, was: float, now: float) -> float:
        return total if now == was else max(total, now) if now > was else min(total, now)

    before = rates()
    stats = apply_watch(samples, summary, events, record)
    after = rates()
    if stats["corrected"] and before and after:
        for totals in (summary, events):
            hr = {key: _opt_float(totals.get(key)) or 0.0 for key in ("hr_average", "hr_min", "hr_max")}
            hr = {key: total for key, total in hr.items() if total >= 35.0}
            if "hr_min" in hr:
                hr["hr_min"] = moved(hr["hr_min"], min(before), min(after))
            if "hr_max" in hr:
                hr["hr_max"] = moved(hr["hr_max"], max(before), max(after))
            if "hr_average" in hr:
                hr["hr_average"] += statistics.fmean(after) - statistics.fmean(before)
                if "hr_min" not in hr or "hr_max" not in hr:  # those then come from the minutes
                    hr["hr_average"] = min(max(hr["hr_average"], min(after)), max(after))
            # The mat's totals and its minutes are smoothed differently, so keep the three in order.
            low, high = min(hr.values(), default=0.0), max(hr.values(), default=0.0)
            hr |= {key: total for key, total in (("hr_min", low), ("hr_max", high)) if key in hr}
            totals.update({key: round(total, 1) for key, total in hr.items()})
    return stats


def with_watch(night: NightSession) -> NightSession:
    """The night as its watch corrects it: the night itself without one, else a corrected copy."""
    if not night.watch:
        return night
    view = replace(
        night,
        samples={t: replace(s) for t, s in night.samples.items()},
        activity_summary=dict(night.activity_summary),
        night_events=dict(night.night_events),
    )
    stats = correct_by_watch(view.samples, view.activity_summary, view.night_events, night.watch)
    view.watch = {**night.watch, "stats": stats}
    return view


PERSISTENT_SLEEP_MIN_EPOCHS = 15  # First sustained sleep block (>= 15 asleep min)
PRE_SLEEP_LOUNGE_MIN_S = 35 * 60  # >35m awake in bed before onset = pre-sleep lounging
PRE_EXIT_OUT_OF_BED_MIN_S = 20 * 60  # >=20m out-of-bed gap invalidates a short Light-only try


def _find_sustained_block_from(ordered: list[MinuteSample], start_idx: int) -> tuple[int, int] | None:
    """Return (idx, ts) of the first sustained >=15-min asleep block at or after start_idx."""
    n = len(ordered)
    for idx in range(start_idx, n):
        s = ordered[idx]
        if s.stage not in (1, 2, 3):
            continue
        asleep_cnt = 0
        awake_blips = 0
        prev_t = s.t
        for j in range(idx, n):
            cur = ordered[j]
            if j > idx and (cur.t - prev_t) > 180:
                break
            prev_t = cur.t
            if cur.stage in (1, 2, 3):
                asleep_cnt += 1
                if asleep_cnt >= PERSISTENT_SLEEP_MIN_EPOCHS:
                    return idx, s.t
            elif cur.stage == 0 and awake_blips == 0:
                awake_blips += 1
            else:
                break
    return None


def _find_persistent_sleep_onset(ordered: list[MinuteSample]) -> int | None:
    """Return timestamp of first sustained sleep block (>= 15 asleep min in a contiguous span).

    Prevents brief 2-8 minute false Light-sleep flickers while sitting still in bed
    watching TV or during pre-sleep activity from triggering premature sleep onset.
    Also ignores a short (< 30m) Light-only restless try immediately followed by an
    extended (>= 20m) out-of-bed exit (e.g., getting up for snacks before really sleeping).
    Falls back to the first asleep sample for short sessions (< 15 total asleep epochs).
    """
    asleep_all = [s for s in ordered if s.stage in (1, 2, 3)]
    if not asleep_all:
        return None
    if len(asleep_all) < PERSISTENT_SLEEP_MIN_EPOCHS:
        return asleep_all[0].t

    n = len(ordered)
    search_idx = 0
    while search_idx < n:
        cand = _find_sustained_block_from(ordered, search_idx)
        if cand is None:
            return None if search_idx > 0 else asleep_all[0].t
        onset_idx, onset_ts = cand

        # Check if an extended out-of-bed exit (>= 20m of stage=15 or missing-sample hole)
        # occurs right after a short (< 30m) Light-only restless try.
        asleep_before_exit = 0
        has_deep_or_rem = False
        max_mvt = 0
        exit_resume_idx: int | None = None

        j = onset_idx
        while j < n:
            cur = ordered[j]
            # Check for missing-sample hole >= 20m
            if j > onset_idx and (cur.t - ordered[j - 1].t) >= PRE_EXIT_OUT_OF_BED_MIN_S:
                exit_resume_idx = j
                break
            # Check for contiguous stage=15 run (possibly spanning a missing hole) >= 20m
            if cur.stage == 15:
                k = j
                while k + 1 < n and ordered[k + 1].stage == 15:
                    k += 1
                gap_end_t = ordered[k + 1].t if k + 1 < n else ordered[k].t
                if (gap_end_t - cur.t) >= PRE_EXIT_OUT_OF_BED_MIN_S:
                    exit_resume_idx = k + 1
                    break
                j = k + 1
                continue
            if cur.stage in (1, 2, 3):
                asleep_before_exit += 1
                if cur.stage in (2, 3):
                    has_deep_or_rem = True
                if cur.mvt_score is not None and cur.mvt_score > max_mvt:
                    max_mvt = cur.mvt_score
            elif cur.stage == 0 and cur.mvt_score is not None and cur.mvt_score > max_mvt:
                max_mvt = cur.mvt_score
            if asleep_before_exit >= 30 or has_deep_or_rem:
                break
            j += 1

        if (
            exit_resume_idx is not None
            and not has_deep_or_rem
            and asleep_before_exit < 30
            and (max_mvt >= 35 or asleep_before_exit < 25)
        ):
            # Advance search past the extended out-of-bed break (e.g. snack break)
            search_idx = exit_resume_idx
            continue

        return onset_ts

    return None


def _derive_night_metrics(night: NightSession) -> dict[str, Any]:
    """Combine firmware activity_summary and night_events with minute-level fallbacks."""
    summary = night.activity_summary
    events = night.night_events
    ordered = [night.samples[t] for t in sorted(night.samples)]
    in_bed_samples = [s for s in ordered if s.stage != 15]
    sleep_start_ts = _find_persistent_sleep_onset(ordered)
    asleep_samples = (
        []
        if sleep_start_ts is None
        else [s for s in ordered if s.stage in (1, 2, 3) and s.t >= sleep_start_ts]
    )
    sleep_end_ts = asleep_samples[-1].t if asleep_samples else None
    presleep_flicker_count = (
        sum(
            1
            for s in ordered
            if sleep_start_ts is not None and s.t < sleep_start_ts and s.stage in (1, 2, 3)
        )
        if sleep_start_ts is not None
        else 0
    )
    first_in_bed_ts = in_bed_samples[0].t if in_bed_samples else night.start_ts
    pre_sleep_s = (
        max(0, sleep_start_ts - first_in_bed_ts)
        if (sleep_start_ts is not None and first_in_bed_ts > 0)
        else 0
    )
    pre_sleep_samples = (
        [s for s in in_bed_samples if sleep_start_ts is not None and s.t < sleep_start_ts]
        if sleep_start_ts is not None
        else []
    )
    pre_sleep_mvt_max = max(
        (s.mvt_score for s in pre_sleep_samples if s.mvt_score is not None),
        default=0,
    )
    is_presleep_lounging = pre_sleep_s > PRE_SLEEP_LOUNGE_MIN_S
    pre_sleep_active = is_presleep_lounging and (
        pre_sleep_mvt_max >= 20 or pre_sleep_s >= 60 * 60
    )

    waso_s = (
        sum(
            1
            for s in ordered
            if s.stage == 0
            and sleep_start_ts is not None
            and sleep_end_ts is not None
            and sleep_start_ts <= s.t <= sleep_end_ts
        )
        * 60
        if (sleep_start_ts is not None and sleep_end_ts is not None)
        else 0
    )
    post_sleep_awake_s = (
        sum(
            1
            for s in ordered
            if s.stage == 0 and sleep_end_ts is not None and s.t > sleep_end_ts
        )
        * 60
        if sleep_end_ts is not None
        else 0
    )

    sample_sleep_s = len(asleep_samples) * 60
    summary_light_s = _opt_int(summary.get("sleep_light"))
    if summary_light_s is None:
        summary_light_s = _opt_int(events.get("lightsleepduration"))
    summary_deep_s = _opt_int(summary.get("sleep_deep"))
    if summary_deep_s is None:
        summary_deep_s = _opt_int(events.get("deepsleepduration"))
    summary_rem_s = _opt_int(summary.get("sleep_rem"))
    if summary_rem_s is None:
        summary_rem_s = _opt_int(events.get("remsleepduration"))
    summary_sleep_parts = [v for v in (summary_light_s, summary_deep_s, summary_rem_s) if v is not None and v >= 0]
    summary_sleep_s = sum(summary_sleep_parts) if summary_sleep_parts else None
    # If minute samples contain substantially more sleep than the firmware summary
    # (e.g. a delayed single-part summary uploaded after merging a split night),
    # ignore the partial summary and derive all metrics from the complete samples.
    summary_is_partial = bool(
        sample_sleep_s > 0
        and summary_sleep_s is not None
        and summary_sleep_s + 900 < sample_sleep_s
    )

    def _pick_int(*keys: str, min_val: int | None = None) -> int | None:
        if summary_is_partial:
            return None
        for src in (events, summary):
            for key in keys:
                val = _opt_int(src.get(key))
                if val is not None and (min_val is None or val >= min_val):
                    return val
        return None

    def _pick_float(*keys: str, min_val: float | None = None) -> float | None:
        if summary_is_partial:
            return None
        for src in (events, summary):
            for key in keys:
                val = _opt_float(src.get(key))
                if val is not None and (min_val is None or val >= min_val):
                    return val
        return None

    # When minute samples show pre-sleep lounging, false pre-sleep Light flickers,
    # or a partial single-chunk firmware summary on a merged night, derive stages
    # and wakeups from minute samples instead of the raw firmware summary.
    prefer_samples_for_stages = bool(
        ordered and (presleep_flicker_count > 0 or is_presleep_lounging or summary_is_partial)
    )

    awake_s = None if prefer_samples_for_stages else _opt_int(summary.get("awake"))
    if awake_s is None and not prefer_samples_for_stages:
        awake_s = _opt_int(events.get("wakeupduration"))
    if awake_s is None:
        if is_presleep_lounging and sleep_start_ts is not None:
            # Exclude extended pre-sleep lounging (e.g. watching TV in bed)
            # from the sleep-period Awake total; pre_sleep_s tracks it separately.
            awake_s = waso_s + min(post_sleep_awake_s, 1800)
        else:
            awake_s = (sum(1 for s in ordered if s.stage == 0) + presleep_flicker_count) * 60

    light_s = None if prefer_samples_for_stages else _opt_int(summary.get("sleep_light"))
    if light_s is None and not prefer_samples_for_stages:
        light_s = _opt_int(events.get("lightsleepduration"))
    if light_s is None:
        light_s = sum(1 for s in asleep_samples if s.stage == 1) * 60

    deep_s = None if prefer_samples_for_stages else _opt_int(summary.get("sleep_deep"))
    if deep_s is None and not prefer_samples_for_stages:
        deep_s = _opt_int(events.get("deepsleepduration"))
    if deep_s is None:
        deep_s = sum(1 for s in asleep_samples if s.stage == 2) * 60

    rem_s = None if prefer_samples_for_stages else _opt_int(summary.get("sleep_rem"))
    if rem_s is None and not prefer_samples_for_stages:
        rem_s = _opt_int(events.get("remsleepduration"))
    if rem_s is None:
        rem_s = sum(1 for s in asleep_samples if s.stage == 3) * 60

    total_sleep_s = light_s + deep_s + rem_s
    # A cloud summary can carry only the total time asleep. With no stage split from
    # either the summary or minute samples, that total is the night's sleep, and the
    # stages stay unknown (0 here, flagged below) instead of being guessed.
    stages_unknown = False
    imported_total_s = _opt_int(summary.get(IMPORTED_TOTAL_KEY))
    if total_sleep_s == 0 and imported_total_s is not None and imported_total_s > 0:
        total_sleep_s = imported_total_s
        stages_unknown = True
    span_s = max(0, night.end_ts - night.start_ts)
    derived_bed_s = len(in_bed_samples) * 60
    # Use raw wall-clock span only when no minute-level occupied samples exist, or
    # when the span closely tracks actual occupied minutes (prevents multi-hour
    # daytime out-of-bed gaps from artificially crashing sleep efficiency).
    use_span = night.completed and (
        derived_bed_s == 0 or span_s <= derived_bed_s + 3600
    )
    time_in_bed_s = max(
        total_sleep_s + awake_s,
        derived_bed_s,
        span_s if use_span else derived_bed_s,
    )

    # Time asleep over all time in bed, awake time before and after the sleep included.
    efficiency = (
        round(_clamp((total_sleep_s / time_in_bed_s) * 100.0), 1)
        if time_in_bed_s > 0
        else None
    )

    wakeup_count = None if prefer_samples_for_stages else _pick_int("wakeupcount", min_val=0)
    if wakeup_count is None and ordered:
        count = 0
        prev_asleep = False
        for s in ordered:
            if sleep_start_ts is not None and s.t < sleep_start_ts:
                continue
            if sleep_end_ts is not None and s.t > sleep_end_ts:
                break
            if s.stage in (1, 2, 3):
                prev_asleep = True
            elif s.stage == 0 and prev_asleep:
                count += 1
                prev_asleep = False
        wakeup_count = count

    duration_to_sleep_s = _pick_int("durationtosleep", min_val=0)
    if (duration_to_sleep_s is None or presleep_flicker_count > 0) and in_bed_samples and sleep_start_ts is not None:
        duration_to_sleep_s = max(0, sleep_start_ts - in_bed_samples[0].t)

    duration_to_wakeup_s = _pick_int("durationtowakeup", "durationtobedout", min_val=0)
    if duration_to_wakeup_s is None and in_bed_samples and sleep_end_ts is not None:
        duration_to_wakeup_s = max(0, in_bed_samples[-1].t - sleep_end_ts)

    hr_vals = [
        s.hr_filtered if s.hr_filtered is not None else s.hr
        for s in ordered
        if _valid_hr(s.hr_filtered if s.hr_filtered is not None else s.hr, s.stage)
    ]
    rr_vals = [
        s.rr_filtered if s.rr_filtered is not None else s.rr
        for s in ordered
        if _valid_rr(s.rr_filtered if s.rr_filtered is not None else s.rr, s.stage)
    ]
    rmssd_vals = [s.hrv_rmssd for s in ordered if _valid_hrv(s.hrv_rmssd, s.hrv_quality, s.stage)]
    sdnn_vals = [s.hrv_sdnn for s in ordered if _valid_hrv(s.hrv_sdnn, s.hrv_quality, s.stage)]

    hr_avg = _pick_float("hr_average", min_val=35.0)
    if hr_avg is None and hr_vals:
        hr_avg = round(statistics.fmean(hr_vals), 1)
    hr_min = _pick_float("hr_min", min_val=35.0)
    if hr_min is None and hr_vals:
        hr_min = round(min(hr_vals), 1)
    hr_max = _pick_float("hr_max", min_val=35.0)
    if hr_max is None and hr_vals:
        hr_max = round(max(hr_vals), 1)

    rr_avg = _pick_float("rr_average", min_val=6.0)
    if rr_avg is None and rr_vals:
        rr_avg = round(statistics.fmean(rr_vals), 1)
    rr_min = _pick_float("rr_min", min_val=6.0)
    if rr_min is None and rr_vals:
        rr_min = round(min(rr_vals), 1)
    rr_max = _pick_float("rr_max", min_val=6.0)
    if rr_max is None and rr_vals:
        rr_max = round(max(rr_vals), 1)

    snoring_s = _pick_int("snoring", min_val=0)
    if snoring_s is None:
        snoring_s = sum(1 for s in ordered if s.snoring and s.snoring > 0 and s.stage != 15) * 60

    snoring_episodes = _pick_int("snoring_episodes", "snoringepisodecount", min_val=0)
    if snoring_episodes is None and ordered:
        eps = 0
        prev_sn = False
        for s in ordered:
            cur_sn = bool(s.snoring and s.snoring > 0 and s.stage != 15)
            if cur_sn and not prev_sn:
                eps += 1
            prev_sn = cur_sn
        snoring_episodes = eps

    # Respect WSM02 -1 insufficient-data sentinels for breathing_prob and AHI.
    raw_bp = _pick_int("breathing_event_probability")
    if raw_bp is not None:
        breathing_prob: int | None = int(_clamp(float(raw_bp))) if raw_bp >= 0 else None
    else:
        bp_vals = [
            s.breathing_prob
            for s in asleep_samples
            if s.breathing_prob is not None and 0 <= s.breathing_prob <= 100
        ]
        breathing_prob = int(round(max(bp_vals))) if bp_vals else None

    raw_ahi = _pick_float("apnea_hypopnea_index")
    if raw_ahi is not None:
        ahi: float | None = round(raw_ahi, 2) if raw_ahi >= 0.0 else None
    else:
        # Per-minute WSM02 s.ahi is stored in 1/60th-event units (verified against
        # firmware apnea_medical_result == ahi_asleep_sum * 60 / total_sleep_s).
        ahi_vals = [s.ahi for s in asleep_samples if s.ahi is not None and s.ahi >= 0]
        if ahi_vals and total_sleep_s >= 3600:
            ahi = round((sum(ahi_vals) * 60.0) / float(total_sleep_s), 2)
        else:
            ahi = None

    mvt_vals = [s.mvt_score for s in in_bed_samples if s.mvt_score is not None and s.mvt_score >= 0]
    mvt_avg = _pick_float("mvt_score_avg", min_val=0.0)
    if mvt_avg is None and mvt_vals:
        mvt_avg = round(statistics.fmean(mvt_vals), 1)

    mic_vals = [s.mic_rms for s in ordered if s.mic_rms is not None and s.mic_rms >= 0]
    # Asleep minutes only: awake/handling minutes legitimately spike to 75-99.
    afib_vals = [s.afib_proba for s in asleep_samples if s.afib_proba is not None]

    hrv_rmssd_med = (
        round(statistics.median(rmssd_vals), 1)
        if rmssd_vals
        else _pick_float("rmssd", min_val=5.0)
    )
    hrv_sdnn_med = (
        round(statistics.median(sdnn_vals), 1)
        if sdnn_vals
        else _pick_float("sdnn", "sdnn_1", min_val=5.0)
    )

    hrv_delta: float | None = None
    rmssd_start = _pick_float("rmssd_start_avg", min_val=1.0)
    rmssd_end = _pick_float("rmssd_end_avg", min_val=1.0)
    if rmssd_start is not None and rmssd_end is not None:
        hrv_delta = round(rmssd_end - rmssd_start, 1)
    elif len(rmssd_vals) >= 6:
        third = max(2, len(rmssd_vals) // 3)
        hrv_delta = round(statistics.fmean(rmssd_vals[-third:]) - statistics.fmean(rmssd_vals[:third]), 1)

    hr_bedtime = round(statistics.fmean(hr_vals[: min(15, len(hr_vals))]), 1) if hr_vals else None
    hr_dip_pct: float | None = None
    if total_sleep_s and hr_bedtime and hr_min and hr_bedtime > 0:  # a dip is one during sleep
        hr_dip_pct = round(((hr_bedtime - hr_min) / hr_bedtime) * 100.0, 1)

    return {
        "total_sleep_s": total_sleep_s,
        "stages_unknown": stages_unknown,
        "time_in_bed_s": time_in_bed_s,
        "sleep_start_ts": sleep_start_ts,
        "sleep_end_ts": sleep_end_ts,
        "pre_sleep_s": pre_sleep_s,
        "pre_sleep_active": pre_sleep_active,
        "waso_s": waso_s,
        "awake_s": awake_s,
        "light_s": light_s,
        "deep_s": deep_s,
        "rem_s": rem_s,
        "efficiency": efficiency,
        "wakeup_count": wakeup_count or 0,
        "duration_to_sleep_s": duration_to_sleep_s,
        "duration_to_wakeup_s": duration_to_wakeup_s,
        "hr_avg": hr_avg,
        "hr_min": hr_min,
        "hr_max": hr_max,
        "hr_bedtime": hr_bedtime,
        "hr_dip_pct": hr_dip_pct,
        "rr_avg": rr_avg,
        "rr_min": rr_min,
        "rr_max": rr_max,
        "snoring_s": snoring_s,
        "snoring_episodes": snoring_episodes or 0,
        "breathing_prob": breathing_prob,
        "ahi": ahi,
        "mvt_avg": mvt_avg,
        "mic_avg": round(statistics.fmean(mic_vals), 1) if mic_vals else None,
        "mic_max": max(mic_vals) if mic_vals else None,
        "hrv_rmssd": hrv_rmssd_med,
        "hrv_sdnn": hrv_sdnn_med,
        "hrv_recovery_delta": hrv_delta,
        "in_bed_minutes": len(in_bed_samples),
        "asleep_minutes": len(asleep_samples),
        "afib_max": max(afib_vals) if afib_vals else None,
        "afib_high_minutes": sum(1 for v in afib_vals if v >= AFIB_HIGH_PROBA),
    }


def _is_nap_by_times(night: NightSession, nights: list[NightSession]) -> bool:
    """True when ``night`` is a short stay close to a full night in ``nights``.

    Judged from start and end alone: the peers of a frozen fusion input carry no minutes,
    so `_nap_break` cannot be used here.
    """
    return night.end_ts - night.start_ts < REGULARITY_NAP_MAX_STAY_S and any(
        n.end_ts - n.start_ts >= REGULARITY_NAP_MAX_STAY_S
        and max(n.start_ts - night.end_ts, night.start_ts - n.end_ts) <= REGULARITY_NAP_NEAR_S
        for n in nights
    )


def regularity_peers(night: NightSession, peer_nights: list[NightSession]) -> list[NightSession]:
    """The up-to-7 preceding substantial nights, without naps, the regularity pillar compares against."""
    earlier = [
        n for n in peer_nights if n.night_id != night.night_id and n.start_ts < night.start_ts
    ]
    known = [*earlier, night]
    return [
        n
        for n in earlier
        if (n.end_ts - n.start_ts) >= 3600 and not _is_nap_by_times(n, known)
    ][-7:]


def _regularity_score(night: NightSession, peer_nights: list[NightSession]) -> float | None:
    """Compare bedtime and wake time consistency against recent substantial nights (None for a nap)."""
    others = regularity_peers(night, peer_nights)
    if _is_nap_by_times(night, others):
        return None
    if not others:
        return 85.0

    def _tod_minutes(ts: int) -> float:
        lt = time.localtime(ts)
        return lt.tm_hour * 60.0 + lt.tm_min

    def _circ_diff(a: float, b: float) -> float:
        diff = abs(a - b) % 1440.0
        return min(diff, 1440.0 - diff)

    cur_start = _tod_minutes(night.start_ts)
    cur_end = _tod_minutes(night.end_ts)
    start_diffs = [_circ_diff(cur_start, _tod_minutes(n.start_ts)) for n in others]
    end_diffs = [_circ_diff(cur_end, _tod_minutes(n.end_ts)) for n in others]
    mean_shift = (statistics.fmean(start_diffs) + statistics.fmean(end_diffs)) / 2.0
    if mean_shift <= 20.0:
        return 100.0
    return round(_clamp(100.0 - ((mean_shift - 20.0) / 100.0) * 70.0), 1)


# A score judges sleep. Without any, or early in a night, the parts that count interruptions or the time to
# fall asleep are full anyway and add up to a number that means nothing.
SCORE_MIN_SLEEP_S = 20 * 60
SCORE_RUNNING_MIN_SLEEP_S = 3 * 3600


def _can_be_scored(night: NightSession, metrics: dict[str, Any]) -> bool:
    running = night.in_progress and not night.completed
    return metrics["total_sleep_s"] >= (SCORE_RUNNING_MIN_SLEEP_S if running else SCORE_MIN_SLEEP_S)


def compute_withings_score(
    night: NightSession,
    peer_nights: list[NightSession] | None = None,
) -> dict[str, Any]:
    """Compute Withings-style 6-pillar sleep score (0-100), None while there is no sleep to judge."""
    m = _derive_night_metrics(night)
    imported_score = _opt_int(night.activity_summary.get(IMPORTED_SCORE_KEY)) or 0
    if imported_score <= 0 and not _can_be_scored(night, m):
        return {"score": None, "pillars": {}, "metrics": m}
    total_min = m["total_sleep_s"] / 60.0

    if total_min >= 450.0:
        duration_p = 100.0
    elif total_min <= 120.0:
        duration_p = _clamp((total_min / 120.0) * 25.0)
    else:
        duration_p = 25.0 + ((total_min - 120.0) / 330.0) * 75.0

    depth_p: float | None
    if m["stages_unknown"]:
        depth_p = None  # no stage split to judge: left out of the score, not scored as 0
    elif m["total_sleep_s"] > 0:
        depth_p = _clamp((m["deep_s"] + m["rem_s"]) / (0.40 * FULL_NIGHT_S) * 100.0)
    else:
        depth_p = 0.0

    regularity_p = _regularity_score(night, peer_nights or [])

    wake_count = m["wakeup_count"]
    # Score interruptions using mid-sleep awake (WASO) when samples exist, so
    # pre-sleep lounging (watching TV) never crushes Interruptions to 0.
    mid_awake_min = (
        m["waso_s"] / 60.0
        if (m.get("sleep_start_ts") is not None and m.get("sleep_end_ts") is not None)
        else m["awake_s"] / 60.0
    )
    inter_p = _clamp(100.0 - wake_count * 12.0 - max(0.0, mid_awake_min - 15.0) * 1.1)

    tts_min = (m["duration_to_sleep_s"] or 0) / 60.0
    if m.get("pre_sleep_active"):
        # Extended active in-bed lounging (watching TV) is not
        # sleep-onset insomnia; keep Time To Sleep neutral-high rather than 0.
        tts_p = 80.0
    else:
        tts_p = 100.0 if tts_min <= 20.0 else _clamp(100.0 - (tts_min - 20.0) * 2.0)

    ttw_min = (m["duration_to_wakeup_s"] or 0) / 60.0
    ttw_p = 100.0 if ttw_min <= 15.0 else _clamp(100.0 - (ttw_min - 15.0) * 2.0)

    weights = [
        (duration_p, 0.35),
        (depth_p, 0.25),
        (regularity_p, 0.15),
        (inter_p, 0.10),
        (tts_p, 0.075),
        (ttw_p, 0.075),
    ]
    scored = [(v, w) for v, w in weights if v is not None]
    weighted = sum(v * w for v, w in scored) / sum(w for _v, w in scored)
    score = int(_clamp(float(imported_score))) if imported_score > 0 else int(round(_clamp(weighted)))

    pillars = {
        "duration": round(duration_p, 1),
        "depth": None if depth_p is None else round(depth_p, 1),
        "regularity": None if regularity_p is None else round(regularity_p, 1),
        "interruptions": round(inter_p, 1),
        "time_to_sleep": round(tts_p, 1),
        "time_to_wakeup": round(ttw_p, 1),
    }
    return {
        "score": score,
        "pillars": {k: v for k, v in pillars.items() if v is not None},
        "metrics": m,
    }


def compute_recovery_score(night: NightSession) -> dict[str, Any]:
    """Compute local physiological recovery score (0-100) from WSM02 raw metrics, None without sleep to judge."""
    m = _derive_night_metrics(night)
    if not _can_be_scored(night, m):
        return {"score": None, "pillars": {}, "insights": []}
    insights: list[str] = []

    arch_p: float | None
    if m["stages_unknown"]:
        arch_p = None  # no stage split: left out of the score, not scored as 0
    elif m["total_sleep_s"] > 0:
        deep_pct = (m["deep_s"] / m["total_sleep_s"]) * 100.0
        rem_pct = (m["rem_s"] / m["total_sleep_s"]) * 100.0
        deep_sub = _clamp(m["deep_s"] / (0.18 * FULL_NIGHT_S) * 100.0)
        rem_sub = _clamp(m["rem_s"] / (0.22 * FULL_NIGHT_S) * 100.0)
        arch_p = _clamp(deep_sub * 0.35 + rem_sub * 0.35 + m["efficiency"] * 0.30)
        if deep_pct + rem_pct >= 38.0:
            insights.append(f"Deep+REM ratio {round(deep_pct + rem_pct)}%")
    else:
        arch_p = 0.0

    if m["hrv_rmssd"] is not None:
        rmssd_base = _clamp(((m["hrv_rmssd"] - 15.0) / 55.0) * 85.0 + 15.0)
        delta = m["hrv_recovery_delta"] or 0.0
        slope_bonus = _clamp(delta * 1.5, -15.0, 20.0)
        hrv_p = _clamp(rmssd_base * 0.8 + (50.0 + slope_bonus * 2.5) * 0.2)
        if delta >= 4.0:
            insights.append(f"Strong HRV rebound (+{delta:.1f} ms)")
        elif delta <= -5.0:
            insights.append(f"HRV dipped overnight ({delta:.1f} ms)")
    else:
        hrv_p = 70.0

    if m["hr_dip_pct"] is not None:
        dip = m["hr_dip_pct"]
        if 10.0 <= dip <= 22.0:
            dip_p = 100.0
            insights.append(f"Healthy nocturnal HR dip ({dip:.1f}%)")
        elif dip < 10.0:
            dip_p = _clamp(40.0 + max(0.0, dip) * 6.0)
            if dip < 5.0:
                insights.append(f"Minimal HR dip ({dip:.1f}%)")
        else:
            dip_p = _clamp(100.0 - (dip - 22.0) * 2.5)
    else:
        dip_p = 75.0

    ahi = m["ahi"]
    snore_pct = (
        ((m["snoring_s"] / max(60, m["total_sleep_s"])) * 100.0)
        if m["total_sleep_s"] > 0
        else 0.0
    )
    bp = m["breathing_prob"] or 0
    mic_max = m["mic_max"] or 0
    breath_p: float | None = None  # no breathing result: left out of the score, not scored as perfect
    if ahi is not None:
        breath_p = _clamp(100.0 - ahi * 4.5 - snore_pct * 1.4 - max(0, bp - 20) * 0.5)
        breath_p = _clamp(breath_p - min(12.0, max(0, mic_max - 8000) / 1000.0))
    if mic_max > 8000:
        insights.append("Acoustic spike detected during session")
    if ahi is not None and ahi >= 5.0:
        insights.append(f"Elevated AHI ({ahi:.1f}/hr)")
    elif snore_pct >= 15.0:
        insights.append(f"Snoring {round(snore_pct)}% of sleep")

    mvt = m["mvt_avg"] if m["mvt_avg"] is not None else 20.0
    waso_pct = (
        ((m["awake_s"] / max(60, m["time_in_bed_s"])) * 100.0)
        if m["time_in_bed_s"] > 0
        else 0.0
    )
    rest_p = _clamp(100.0 - max(0.0, mvt - 15.0) * 0.9 - waso_pct * 1.8)

    scored = [
        (v, w)
        for v, w in ((arch_p, 0.30), (hrv_p, 0.25), (dip_p, 0.20), (breath_p, 0.15), (rest_p, 0.10))
        if v is not None
    ]
    weighted = sum(v * w for v, w in scored) / sum(w for _v, w in scored)
    score = int(round(_clamp(weighted)))

    pillars = {
        "architecture": None if arch_p is None else round(arch_p, 1),
        "hrv_recovery": round(hrv_p, 1),
        "cardiac_dip": round(dip_p, 1),
        "breathing_acoustics": None if breath_p is None else round(breath_p, 1),
        "restfulness": round(rest_p, 1),
    }
    return {
        "score": score,
        "pillars": {k: v for k, v in pillars.items() if v is not None},
        "insights": insights[:4],
    }


def history_page(ids_oldest_first: list[str], nights: int, skip: int = 0) -> list[str]:
    """Ids (oldest first) of one overview page: the newest ``nights`` after skipping ``skip``."""
    take = max(1, min(MAX_STORED_NIGHTS, nights))
    end = len(ids_oldest_first) - max(0, skip)
    if end <= 0:
        return []
    return ids_oldest_first[max(0, end - take) : end]


def overview_row(n: NightSession) -> dict[str, Any]:
    """One night of the overview payload, from the night's stored scores."""
    ws = n.withings_score or compute_withings_score(n)
    rs = n.recovery_score or compute_recovery_score(n)
    m = ws.get("metrics") or _derive_night_metrics(n)
    return {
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
    }


class SleepEngine:
    """Maintains multi-night WSM02 sleep sessions with artifact rejection and snapshot cache."""

    def __init__(self) -> None:
        self.in_bed: bool = False
        self.last_presence_ts: int = 0
        self.user_id: int | None = None
        self.last_idle_press: int | None = None
        self.last_idle_temp: float | None = None
        self.last_idle_mic: int | None = None
        self.last_idle_mvt: int | None = None
        self.last_idle_ts: int = 0
        self.nights: dict[str, NightSession] = {}
        self._active_night_id: str | None = None
        self._next_activity_id: int = 1000
        self._rev: int = 0
        self._snapshot_cache_rev: int = -1
        self._snapshot_cache: dict[str, Any] | None = None
        # Push-based sleep state (firmware >= 105 sends v2/event 76/77).
        self.push_supported: bool = False
        # The mat ends a stay itself, with an out_of_bed event (firmware >= 111).
        self.mat_ends_stay: bool = False
        # The mat keeps someone lying on its edge in bed (firmware >= 124).
        self.mat_holds_edge: bool = False
        self.stay_event_ts: int = 0  # epoch of the in_bed event holding this stay; 0 = none
        self.push_asleep: bool | None = None  # None = no push since last bed exit
        self.push_ts: int = 0  # epoch of the newest push event (stale-order gate)
        self.push_since: int = 0  # epoch the current push state started
        self.push_settling: bool = False  # "asleep" from the first minutes of a stay, not shown yet
        self.asleep_latch: bool = False  # confirmed asleep (debounced)
        self.bed_entry_ts: int = 0  # epoch of the in_bed event that started this stay
        # Bed state sensor: asleep or awake while in bed (away is not being in bed).
        self.bed_asleep: bool = False
        self.bed_since: int = 0  # epoch the current state (away, awake, asleep) began, 0 = unknown
        self.bed_reason: str = ""  # why: entry, push, rows, awake_push, awake_rows, partner
        self.bed_run_ts: int = 0  # first entry of the stays with no longer break than UP_MAX_S between them
        self.bed_run_slept_s: int = 0  # asleep in the finished ones of them
        self.up: bool = False  # out of bed for the moment (`_is_up`), kept current by `tick`
        self.bed_partner_ts: int = 0  # newest minute that described the partner, not this sleeper
        # Shared-bed check that the mat really carries its own sleeper (see
        # dual_mat_fusion.live_partner_signal). Pressures are raw units (mmHg x 100).
        self._empty_press_recent: list[int] = []  # last empty-bed pressures seen
        self.stay_empty_press: int | None = None  # empty-bed pressure when this stay began
        self.load_ref_hist: list[int] = []  # full load of recent long stays
        self.partner_signal: bool = False  # newest minutes carry the partner's heartbeat
        # Calibration sessions, [start, end]: nothing the mat saw in them enters a night.
        self.ignored: list[list[int]] = []
        self.partner_in_bed: bool = False  # on a two-mat bed, told by the hub
        self.mat_in_bed: bool | None = None  # what the mat itself last said, by event or live frame
        self.mat_report_ts: int = 0
        self.mat_empty_since: int = 0  # when the mat's current run of "empty" reports began
        # Rows and events up to here are history only: a calibration began or ended with newer word.
        self.live_cutoff: int = 0

    def _bump_rev(self) -> None:
        self._rev += 1
        self._snapshot_cache = None

    def note_mat_report(self, in_bed: bool, ts: int) -> None:
        """The mat's own last word on presence, from an event or a live frame."""
        if ts >= self.mat_report_ts:
            if not in_bed and self.mat_in_bed is not False:
                self.mat_empty_since = ts
            self.mat_in_bed, self.mat_report_ts = in_bed, ts

    def ignore_between(self, start: int, end: int) -> None:
        """Keep rows and events with a time in [start, end] out of every night (a calibration session)."""
        self.ignored = [w for w in self.ignored if w[0] != start][-19:] + [[int(start), int(end)]]

    def _ignored(self, ts: int, span: int = 0) -> bool:
        """``ts`` (a minute row: ``span`` 59) falls in a calibration session."""
        return any(ts + span >= start and ts <= end for start, end in self.ignored)

    def _outside_ignored(self, start: int | None, end: int | None) -> tuple[int | None, int | None] | None:
        """A summary's times cut back to outside the calibration sessions; None when nothing is left."""
        for first, last in self.ignored:
            if start is not None and first <= start <= last:
                start = last + 1
            if end is not None and first <= end <= last:
                end = first - 1
        return None if start is not None and end is not None and end < start else (start, end)

    def _spans_ignored(self, start: int | None, end: int | None) -> bool:
        """A summary from ``start`` to ``end`` covers part of a calibration session."""
        return start is not None and end is not None and any(start <= b and end >= a for a, b in self.ignored)

    @staticmethod
    def _drop_aggregates(night: NightSession) -> None:
        night.activity_summary = {k: v for k, v in night.activity_summary.items() if k in _SUMMARY_STATE_KEYS}
        night.night_events = {}

    def _is_real_night(self, night: NightSession) -> bool:
        """Return True when night contains real sleep/in-bed data rather than only stage=15 idle noise."""
        if night.completed:
            return True
        if night.night_id == self._active_night_id and self.in_bed:
            return True
        if any(s.stage != 15 for s in night.samples.values()):
            return True
        if any(
            (_opt_int(night.activity_summary.get(k)) or 0) > 0
            for k in ("sleep_light", "sleep_deep", "sleep_rem", "awake", IMPORTED_SCORE_KEY, IMPORTED_TOTAL_KEY)
        ):
            return True
        if any(
            (_opt_int(night.night_events.get(k)) or 0) > 0
            for k in ("lightsleepduration", "deepsleepduration", "remsleepduration", "wakeupduration")
        ):
            return True
        return False

    @staticmethod
    def _has_sleep(night: NightSession) -> bool:
        """Return True when the session contains any actual sleep (Light/Deep/REM)."""
        if any(s.stage in (1, 2, 3) for s in night.samples.values()):
            return True
        if any(
            (_opt_int(night.activity_summary.get(k)) or 0) > 0
            for k in ("sleep_light", "sleep_deep", "sleep_rem", IMPORTED_SCORE_KEY, IMPORTED_TOTAL_KEY)
        ):
            return True
        if any(
            (_opt_int(night.night_events.get(k)) or 0) > 0
            for k in ("lightsleepduration", "deepsleepduration", "remsleepduration")
        ):
            return True
        return False

    def _is_sleep_history_night(self, night: NightSession) -> bool:
        """Keep sessions with actual sleep, plus the active live in-bed session."""
        if not self._is_real_night(night):
            return False
        if self._has_sleep(night):
            return True
        if self.in_bed and night.night_id == self._active_night_id:
            return True
        return False

    def _ordered_night_ids(self) -> list[str]:
        return sorted(
            (nid for nid, n in self.nights.items() if self._is_real_night(n)),
            key=lambda nid: (self.nights[nid].start_ts, nid),
        )

    def _ordered_sleep_history_ids(self) -> list[str]:
        return sorted(
            (nid for nid, n in self.nights.items() if self._is_sleep_history_night(n)),
            key=lambda nid: (self.nights[nid].start_ts, nid),
        )

    def main_night_id(self) -> str | None:
        """Id of last night's main sleep: the newest history night that is not a nap after another."""
        hist_ids = self._ordered_sleep_history_ids()
        # Last night, not the nap after it (a nap only shows while someone is in it).
        while len(hist_ids) > 1 and self._is_nap_after(
            self.nights[hist_ids[-2]], self.nights[hist_ids[-1]]
        ):
            hist_ids.pop()
        return hist_ids[-1] if hist_ids else None

    def _latest_night(self) -> NightSession | None:
        if (
            self.in_bed
            and self._active_night_id
            and self._active_night_id in self.nights
            and self._is_real_night(self.nights[self._active_night_id])
        ):
            return self.nights[self._active_night_id]
        main_id = self.main_night_id()
        if main_id is not None:
            return self.nights[main_id]
        ids = self._ordered_night_ids()
        if not ids:
            return None
        return self.nights[ids[-1]]

    def _drop_phantom_nights(self) -> None:
        for nid in list(self.nights):
            n = self.nights[nid]
            is_stale_zero_sleep = (
                not n.in_progress
                and not self._has_sleep(n)
                and (not self.in_bed or nid != self._active_night_id)
            )
            if not self._is_real_night(n) or is_stale_zero_sleep:
                self.nights.pop(nid, None)
                if self._active_night_id == nid:
                    self._active_night_id = None

    def _prune_nights(self) -> None:
        ids = sorted(self.nights.keys(), key=lambda nid: (self.nights[nid].start_ts, nid))
        while len(ids) > MAX_STORED_NIGHTS:
            drop_id = ids.pop(0)
            if drop_id == self._active_night_id and ids:
                continue
            self.nights.pop(drop_id, None)

    def _beyond_retention(self, epoch: int) -> bool:
        """True when a row would start a night older than all MAX_STORED_NIGHTS kept ones.

        Such a night is pruned the moment it is created, so the row is dropped instead.
        """
        if len(self.nights) < MAX_STORED_NIGHTS:
            return False
        oldest = min(n.start_ts for n in self.nights.values())
        return epoch < oldest - NEW_NIGHT_GAP_S

    def _first_occupied_ts(self, night: NightSession) -> int | None:
        occ = [t for t, s in night.samples.items() if s.stage != 15]
        return min(occ) if occ else None

    def _last_occupied_ts(self, night: NightSession) -> int | None:
        occ = [t for t, s in night.samples.items() if s.stage != 15]
        return max(occ) if occ else None

    def _find_existing_real_night_for_ts(
        self, epoch: int, max_gap_s: int = 300
    ) -> NightSession | None:
        for nid in reversed(self._ordered_night_ids()):
            n = self.nights[nid]
            ref_end = self._last_occupied_ts(n)
            if n.night_id == self._active_night_id and self.in_bed:
                # Getting back into bed counts as occupied: rows after a re-entry
                # belong to this stay even when the last occupied row is older.
                ref_end = max(ref_end or n.start_ts, self.last_presence_ts)
            elif ref_end is None:
                continue
            if n.start_ts - max_gap_s <= epoch <= ref_end + max_gap_s:
                return n
        return None

    def _ensure_night_for_ts(
        self, epoch: int, force_new: bool = False, *, prune: bool = True
    ) -> NightSession:
        if not force_new:
            for nid in reversed(self._ordered_night_ids()):
                n = self.nights[nid]
                if n.start_ts - NEW_NIGHT_GAP_S <= epoch <= n.end_ts + NEW_NIGHT_GAP_S:
                    if epoch < n.start_ts:
                        n.start_ts = epoch
                    if epoch > n.end_ts:
                        n.end_ts = epoch
                    return n

        lt = time.localtime(epoch)
        base_id = time.strftime("%Y-%m-%d_%H%M", lt)
        night_id = base_id
        suffix = 1
        while night_id in self.nights:
            night_id = f"{base_id}_{suffix}"
            suffix += 1
        night = NightSession(night_id=night_id, start_ts=epoch, end_ts=epoch, in_progress=True)
        self.nights[night_id] = night
        # A delayed upload of an old minute must not become the live night.
        if epoch >= self.last_presence_ts - NEW_NIGHT_GAP_S:
            self._active_night_id = night_id
        if prune:
            self._prune_nights()
        return night

    def _recompute_night(self, night: NightSession) -> None:
        filter_vitals(night.samples)
        view = with_watch(night)
        peers = [self.nights[nid] for nid in self._ordered_night_ids()]
        night.withings_score = compute_withings_score(view, peer_nights=peers)
        night.recovery_score = compute_recovery_score(view)
        night.rev = next(_NIGHT_REVS)

    def set_watch(self, night_id: str, record: dict[str, Any]) -> bool:
        """Keep what a watch said about a night (empty: nothing); True when that changes the night."""
        night = self.nights.get(night_id)
        if night is None:
            return False
        old, night.watch = night.watch, record
        if {**old, "as_of": 0} == {**record, "as_of": 0}:
            return False
        self._recompute_night(night)
        self._bump_rev()
        return True

    def repair_future_presence(self, now: float | None = None) -> bool:
        """Pull a stored `last_presence_ts` that lies in the future back to now (see `clamp_event_epoch`)."""
        fixed = clamp_event_epoch(self.last_presence_ts, now)
        if fixed == self.last_presence_ts:
            return False
        self.last_presence_ts = fixed
        self._bump_rev()
        return True

    def ingest_event(self, event_type: int, epoch: int, still_awake_pct: float | None = None) -> None:
        """Process real-time v2/event presence fire with monotonic epoch gating.

        ``still_awake_pct`` is the mat's own certainty that comes with an asleep or awake event.
        """
        if event_type in (EVENT_ASLEEP, EVENT_AWAKE):
            # The mat sends these only while it has someone in bed: this also makes up for a lost entry event.
            self.note_mat_report(True, int(epoch))
            self.ingest_sleep_event(event_type == EVENT_ASLEEP, epoch, still_awake_pct)
            return
        if event_type not in (EVENT_IN_BED, EVENT_OUT_OF_BED):
            return
        ts = int(epoch)
        # What the mat itself said, kept apart from what rows make of it.
        self.note_mat_report(event_type == EVENT_IN_BED, ts)
        if self._ignored(ts):
            return
        if ts < max(self.last_presence_ts, self.live_cutoff):
            if event_type == EVENT_OUT_OF_BED and ts >= self.stay_event_ts:
                # The stock rows lag the mat's exit, so an occupied row stamped after the exit
                # can arrive first. The empty row that follows it, here already or next, ends the stay.
                self.stay_event_ts = 0
                if self.in_bed and (empty_ts := self._newest_row_if_empty()):
                    self.last_presence_ts = max(self.last_presence_ts, empty_ts)
                    self._end_stay(ts)
                    self.in_bed = False
                    self._bump_rev()
            return
        if (
            event_type == EVENT_IN_BED
            and self.in_bed
            and self.mat_ends_stay
            and ts > self.stay_event_ts > 0
            and self._newest_row_if_empty()
        ):
            # The mat announces a second entry only after an exit: that event was lost.
            self._end_stay(ts)
            self.in_bed = False
        prev_in_bed = self.in_bed
        prev_ts = self.last_presence_ts
        self.last_presence_ts = ts

        if event_type == EVENT_IN_BED:
            if not prev_in_bed:
                self._begin_stay(ts)
            self.in_bed = True
            self.stay_event_ts = ts
            gap = ts - prev_ts if prev_ts > 0 else NEW_NIGHT_GAP_S + 1
            force_new = not prev_in_bed and gap >= NEW_NIGHT_GAP_S
            night = self._ensure_night_for_ts(ts, force_new=force_new)
            night.in_progress = True
            night.completed = False
            self._active_night_id = night.night_id
            self._recompute_night(night)
        elif event_type == EVENT_OUT_OF_BED:
            self._end_stay(ts)
            self.in_bed = False
            night = self._latest_night()
            if night is not None and ts >= night.start_ts:
                ref_end = self._last_occupied_ts(night) or night.end_ts
                # Only extend end_ts when the exit belongs to this active session
                # (within NEW_NIGHT_GAP_S of last occupied sample); never let
                # daytime mat handling stretch an older or completed night, nor a
                # late event one whose rows already showed the exit.
                if prev_in_bed and not night.completed and ts <= ref_end + NEW_NIGHT_GAP_S:
                    night.end_ts = max(night.end_ts, ts)
                    self._recompute_night(night)
        self._bump_rev()

    def set_sleep_push_supported(self, supported: bool) -> None:
        """Set whether the mat's firmware sends sleep push events."""
        supported = bool(supported)
        if supported != self.push_supported:
            self.push_supported = supported
            self._bump_rev()

    def _newest_row_if_empty(self) -> int | None:
        """Epoch of the newest minute row when that row reads empty."""
        night = self._latest_night()
        ts = max(night.samples) if night is not None and night.samples else None
        return ts if ts is not None and night.samples[ts].stage == 15 else None

    def _empty_row_ends_stay(
        self, ts: int, occupied_since_event: bool, night: NightSession | None
    ) -> bool:
        """Whether an empty minute row at ``ts`` is enough to say the sleeper left.

        A stay opened by rows keeps the short rule: the stock rows still read occupied for
        a minute or two after the mat's out_of_bed event, and no second event would end it.
        """
        if self.in_bed and self.mat_ends_stay and self.stay_event_ts:
            return ts >= self.last_presence_ts + ROW_EXIT_LOST_EVENT_S or (
                night is not None and self._rows_show_exit(ts, night)
            )
        return occupied_since_event or ts >= self.last_presence_ts + ROW_EXIT_GRACE_S

    def _rows_show_exit(self, ts: int, night: NightSession) -> bool:
        """Whether the minutes up to ``ts`` show the sleeper getting up, though the mat did not say so.

        The pressure fell from the last lying minutes and nothing has moved since. Someone lying
        lightly on the mat also reads empty, but keeps moving it a little. A mat that can tell the two
        apart decides itself while little weight is left.
        """
        left = self._last_occupied_ts(night)
        if left is None or left < self.stay_event_ts or ts > left + ROW_EXIT_GRACE_S:
            return False
        still: list[int] = []
        for i in range(ROW_EXIT_STILL_ROWS):
            row = night.samples.get(ts - 60 * i)
            if row is None or row.stage != 15 or row.mvt_score != 0 or row.press_mean is None:
                return False
            still.append(row.press_mean)
        lying = [
            s.press_mean
            for i in range(5)
            if (s := night.samples.get(left - 60 * i)) and s.stage != 15 and s.press_mean is not None
        ]
        if len(lying) < 3:
            return False
        lying_press = statistics.median(lying)
        empty = self.stay_empty_press
        if self.mat_holds_edge and empty is not None:
            if max(still) - empty < max(EMPTY_LOAD_PRESS, (lying_press - empty) / 4):
                return False
        return (
            max(still) - min(still) <= ROW_EXIT_STILL_PRESS
            and lying_press - max(still) >= ROW_EXIT_DROP_PRESS
        )

    def _clear_push_state(self) -> None:
        # push_ts is kept so late, older events are still rejected.
        self.push_asleep = None
        self.push_since = 0
        self.push_settling = False
        self.asleep_latch = False

    def ingest_sleep_event(self, asleep: bool, epoch: int, still_awake_pct: float | None = None) -> None:
        """Apply a real-time asleep (76) / awake (77) push; older events are ignored."""
        ts = int(epoch)
        if ts < self.push_ts or ts <= self.live_cutoff or not self.in_bed or self._ignored(ts):
            return
        asleep = bool(asleep)
        if (still_awake_pct or 0) >= STILL_AWAKE_MAX_PCT:
            asleep = False  # by its own certainty an "asleep" says the opposite
        if asleep and ts < self.bed_entry_ts // 60 * 60:
            return  # about the stay before this one
        if asleep and self.partner_signal:
            # The mat is reading the partner, so this is the partner's sleep.
            return
        self.push_ts = ts
        if self.push_asleep is not asleep:
            self.push_asleep = asleep
            # Whenever someone lies down the mat starts over and says "asleep" until it has looked at them;
            # it takes that back within 3 minutes. What still stands after the settling time counts from then.
            self.push_since = max(ts, self.bed_entry_ts + BED_ENTRY_SETTLE_S) if asleep else ts
            self.push_settling = self.push_since > ts
        if not asleep and self.bed_reason == "awake_rows":
            self.bed_reason = "awake_push"  # the mat says so itself now: no minute row undoes it
        self._bump_rev()

    def _heal_push_from_samples(self) -> bool:
        """Recover a lost push from the newest occupied minute sample."""
        night = self._latest_night()
        if night is None or not night.samples:
            return False
        s = night.samples[max(night.samples)]
        # The 6-hourly CSV may turn the very minute that ended a long awake run into sleep.
        corrected = (
            s.t == self.push_ts
            and s.stage in (1, 2, 3)
            and s.still_awake != 1
            and self.push_asleep is False
            and self.bed_reason == "awake_rows"
        )
        if s.stage == 15 or (s.t <= self.push_ts and not corrected) or s.t < self.last_presence_ts - 60 or s.t <= self.live_cutoff:
            return False
        if s.t < self.bed_entry_ts + BED_ENTRY_SETTLE_S:
            # Rows of an earlier stay, or of the settling minutes of this one (the mat
            # pushes a false "asleep" for the minute of every bed entry): no evidence.
            return False
        if self.partner_signal:
            # These minutes describe the partner. Skip them for good, so only a
            # minute newer than the episode can count as this sleeper's sleep.
            self.push_ts = s.t
            return False
        if s.still_awake == 1:
            new_state = False
        elif s.still_awake in (0, None) and s.stage in (1, 2, 3):
            # The half-hourly live row has no still_awake; a sleep stage alone means
            # asleep (5,386 of 5,386 stored CSV minutes). An awake stage alone proves
            # nothing: it also occurs for 6-12 min runs with the flag still asleep.
            new_state = True
        elif s.stage == 0 and self.push_asleep is True and (since := self._long_awake_since(night, s.t)):
            # Most mornings the mat never takes its asleep push back, although its own
            # stages read awake until the sleeper gets up. A run this long is believed.
            self.push_ts, self.push_asleep, self.push_since = s.t, False, since
            self.asleep_latch = False
            self._set_bed_state(False, since, "awake_rows")
            return True
        else:
            return False
        self.push_ts = s.t
        if self.push_asleep is not new_state:
            self.push_asleep = new_state
            self.push_since = s.t
        return True

    def _long_awake_since(self, night: NightSession, newest: int) -> int | None:
        """Start of the unbroken run of awake minutes ending at ``newest``, if it is long enough.

        Minutes up to the last push do not count: the mat said something newer about them.
        """
        since = newest
        while (row := night.samples.get(since - 60)) is not None and row.stage == 0 and row.t > self.push_ts:
            since -= 60
        return since if newest - since >= LONG_AWAKE_S - 60 else None

    def tick(self, now: int) -> bool:
        """Advance the confirmed-asleep latch and the Bed state; True when anything changed."""
        changed = False
        if self.push_supported:
            if not self.in_bed:
                if self.push_asleep is not None or self.asleep_latch:
                    self._clear_push_state()
                    changed = True
            else:
                changed = self._heal_push_from_samples()
                if self.push_settling and now >= self.push_since:
                    self.push_settling = False
                    changed = True
                if (
                    self.push_asleep is True
                    and not self.asleep_latch
                    and now - self.push_since >= ASLEEP_CONFIRM_S
                ):
                    self.asleep_latch = True
                    changed = True
                elif (
                    self.push_asleep is False
                    and self.asleep_latch
                    and now - self.push_since >= AWAKE_CONFIRM_S
                ):
                    self.asleep_latch = False
                    changed = True
        if self._advance_bed_state(now):
            changed = True
        if (up := self._is_up(now)) is not self.up:
            self.up = up
            changed = True
        if changed:
            self._bump_rev()
        return changed

    def _stay_rows(self) -> list[MinuteSample]:
        """Occupied minute rows of this stay, oldest first."""
        night = self._latest_night()
        if night is None or not self.in_bed:
            return []
        start = self.bed_entry_ts - 60
        return [s for t, s in sorted(night.samples.items()) if t >= start and s.stage != 15]

    def _set_bed_state(self, asleep: bool, since: int, reason: str) -> bool:
        if asleep == self.bed_asleep:
            # Same state: only the reason may move (and only while awake).
            if asleep or reason == self.bed_reason:
                return False
            self.bed_reason = reason
            return True
        self.bed_asleep, self.bed_since, self.bed_reason = asleep, since, reason
        return True

    def _advance_bed_state(self, now: int) -> bool:
        """Move the Bed state between awake_in_bed and asleep; True when it changed.

        Fail-safe: when the evidence is missing or the mat reads the partner, the
        state is awake_in_bed, never asleep. Firmware with the push (>= 105) is
        followed by its asleep and awake events; minute rows only heal a lost push
        (``_heal_push_from_samples``) because they arrive 10 to 40 minutes late.
        Firmware without the push has nothing but rows.
        """
        if not self.in_bed:
            return False  # away: nothing to track, _end_stay reset the state
        if self.partner_signal:
            # The newest minutes describe the partner. Only newer ones may count later.
            rows = self._stay_rows()
            if rows:
                self.bed_partner_ts = max(self.bed_partner_ts, rows[-1].t)
            return self._set_bed_state(False, now, "partner")
        if not self.push_supported:
            return self._advance_bed_state_from_rows()
        if self.bed_asleep:
            if self.push_asleep is False:
                # Withdrawn soon after it began: a false start, no debounce needed.
                withdrawn = self.push_since - self.bed_since < ASLEEP_CONFIRM_S
                if withdrawn or now - self.push_since >= AWAKE_CONFIRM_S:
                    return self._set_bed_state(False, self.push_since, "awake_push")
            return False
        if self.push_asleep is True and now - self.push_since >= BED_ASLEEP_CONFIRM_S:
            return self._set_bed_state(True, self.push_since, "push")
        return False

    def _advance_bed_state_from_rows(self) -> bool:
        """Firmware without the push: BED_ROWS newest minutes in the same state decide."""
        floor = max(self.bed_partner_ts, self.bed_entry_ts + BED_ENTRY_SETTLE_S - 1)
        if self.bed_asleep:
            floor = max(floor, self.bed_since)
        tail = self._stay_rows()[-BED_ROWS:]
        if len(tail) < BED_ROWS or tail[0].t <= floor:
            return False
        if self.bed_asleep:
            if all(s.stage == 0 for s in tail):
                return self._set_bed_state(False, tail[0].t, "rows")
        elif all(s.stage in (1, 2, 3) and s.still_awake != 1 for s in tail):
            return self._set_bed_state(True, tail[0].t, "rows")
        return False

    def _bed_state_fields(self) -> dict[str, Any]:
        """bed_state / bed_state_since_ts / bed_state_reason for snapshots."""
        if not self.in_bed:
            return {
                "bed_state": "away",
                "bed_state_since_ts": self.bed_since or self.last_presence_ts or None,
                "bed_state_reason": "out_of_bed",
            }
        return {
            "bed_state": "asleep" if self.bed_asleep else "awake_in_bed",
            "bed_state_since_ts": self.bed_since or None,
            "bed_state_reason": self.bed_reason or None,
        }

    def _sleep_signal_fields(self, sample_asleep: bool) -> dict[str, Any]:
        """Asleep signal fields plus the Bed state, for snapshots."""
        return {**self._asleep_fields(sample_asleep), **self._bed_state_fields()}

    def _asleep_fields(self, sample_asleep: bool) -> dict[str, Any]:
        """likely_asleep / asleep / asleep_since_ts / sleep_signal for snapshots."""
        if self.partner_signal and self.in_bed:
            return {
                "likely_asleep": False,
                "asleep": False,
                "asleep_since_ts": None,
                "sleep_signal": "partner",
            }
        if not self.push_supported:
            return {
                "likely_asleep": bool(sample_asleep),
                "asleep": bool(sample_asleep),
                "asleep_since_ts": None,
                "sleep_signal": "samples",
            }
        likely = self.in_bed and self.push_asleep is True and not self.push_settling
        return {
            "likely_asleep": likely,
            "asleep": self.in_bed and self.asleep_latch,
            "asleep_since_ts": self.push_since if likely else None,
            "sleep_signal": "push",
        }

    def _note_empty_press(self, ts: int, press: int | None) -> None:
        """Remember empty-bed pressure rows; the last few give the stay's baseline."""
        if press is None:
            return
        if self.in_bed:
            # A late row from just before this stay began may still set or lower the
            # baseline; the minute of getting in is already partly loaded and is left out.
            if self.bed_entry_ts - 600 <= ts <= self.bed_entry_ts - 60:
                known = self.stay_empty_press
                self.stay_empty_press = press if known is None else min(known, press)
            return
        self._empty_press_recent = [*self._empty_press_recent[-2:], press]

    # What goes on right now, as one piece; the nights are apart from it.
    _LIVE_STATE = (
        "in_bed", "last_presence_ts", "stay_event_ts", "bed_entry_ts", "bed_run_ts", "bed_run_slept_s", "bed_since",
        "bed_asleep", "bed_reason", "bed_partner_ts", "push_asleep", "push_ts", "push_since", "push_settling",
        "asleep_latch", "stay_empty_press", "_empty_press_recent", "load_ref_hist", "mat_in_bed", "mat_report_ts",
        "mat_empty_since",
    )

    def adopt_live_state(self, other: SleepEngine) -> None:
        for name in self._LIVE_STATE:
            setattr(self, name, copy.copy(getattr(other, name)))

    def _begin_stay(self, ts: int) -> None:
        """Start of a stay, from an event, a sample row or an import: one place resets the state."""
        self._clear_push_state()
        self.stay_event_ts = 0
        if not self.bed_run_ts or ts - self.bed_since > UP_MAX_S:
            self.bed_run_ts, self.bed_run_slept_s = ts, 0
        self.up = False
        self.bed_entry_ts = ts
        self.stay_empty_press = min(self._empty_press_recent) if self._empty_press_recent else None
        self.partner_signal = False
        self.bed_asleep, self.bed_since, self.bed_reason, self.bed_partner_ts = False, ts, "entry", 0

    def _end_stay(self, ts: int) -> None:
        """End of a stay at ``ts``, from an event, a sample row or a completed activity.

        Keeps the full load of a long stay as a reference for later nights.
        """
        self._clear_push_state()
        loads = [load for _, load in self.stay_loads()]
        full = self.full_load(loads) if len(loads) >= 60 else None
        if full is not None and full > 0:
            self.load_ref_hist = [*self.load_ref_hist[-6:], full]
        self.partner_signal = False
        if self.in_bed:  # a second exit of the same stay does not move it
            self.bed_since = ts
            self.bed_run_slept_s += 60 * sum(s.stage in (1, 2, 3) for s in self._stay_rows() if self.bed_entry_ts <= s.t < ts)
            self.up = ts - (self.bed_run_ts or self.bed_entry_ts) >= UP_MIN_IN_BED_S
        self.bed_asleep, self.bed_reason, self.bed_partner_ts = False, "", 0

    def _is_up(self, now: int) -> bool:
        """Got up during the night and not gone for good: awake, although not in bed."""
        since = self.bed_run_ts or self.bed_entry_ts
        if self.in_bed or not since or self.bed_since - since < UP_MIN_IN_BED_S:
            return False
        return now - self.bed_since < (UP_MAX_S if self.bed_run_slept_s < UP_SLEPT_ENOUGH_S else NEW_NIGHT_GAP_S)

    def stay_loads(self) -> list[tuple[int, int]]:
        """(minute, pressure above the empty bed) for occupied minutes of this stay."""
        night = self._latest_night()
        if night is None or not self.in_bed or self.stay_empty_press is None:
            return []
        start = self.bed_entry_ts - 60
        return [
            (t, s.press_mean - self.stay_empty_press)
            for t, s in sorted(night.samples.items())
            if t >= start and s.stage != 15 and s.press_mean is not None
        ]

    @staticmethod
    def full_load(loads: list[int]) -> int | None:
        """Highest 5-minute median load: the sleeper lying fully on the mat."""
        if len(loads) < 5:
            return None
        return max(int(statistics.median(loads[i - 4 : i + 1])) for i in range(4, len(loads)))

    def load_reference(self, loads: list[int]) -> float | None:
        """Load that counts as lying on the mat: this stay's, or recent nights' if higher."""
        stay = self.full_load(loads)
        typical = statistics.median(self.load_ref_hist) if len(self.load_ref_hist) >= 3 else None
        known = [v for v in (stay, typical) if v is not None and v > 0]
        return max(known) if known else None

    def set_partner_signal(self, active: bool) -> bool:
        """Hub verdict on a shared bed; True when it changed.

        While active the mat's sleep signal is not this sleeper's: asleep is withdrawn
        and only evidence newer than the episode can bring it back.
        """
        active = bool(active)
        if active == self.partner_signal:
            return False
        self.partner_signal = active
        if active:
            self._clear_push_state()
            night = self._latest_night()
            if night is not None and night.samples:
                self.push_ts = max(self.push_ts, max(night.samples))
        self._bump_rev()
        return True

    def _row_opens_stay(self, ts: int, night: NightSession | None) -> bool:
        """Whether an occupied minute row may start a stay the mat did not announce.

        A mat that ends its stays itself judges every second, with the heartbeat and the weight. Its minute rows
        come from the vendor's classifier, which also takes a partner lying close for the sleeper. So against the
        mat's own last word "nobody" a row counts, while the partner is in bed, only with the sleeper's weight on
        it: then the event was lost.
        """
        if not (self.mat_ends_stay and self.partner_in_bed) or self.mat_in_bed is not False:
            return True
        press = night.samples[ts].press_mean if night is not None and ts in night.samples else None
        # The lower of the two: a sleeper the mat has missed may already have passed for an empty minute.
        empty = min((p for p in (self.empty_bed_reference(), self.stay_empty_press) if p is not None), default=None)
        if press is None or empty is None or not self.load_ref_hist:
            return True
        return press - empty >= ROW_OPENS_LOAD_SHARE * statistics.median(self.load_ref_hist)

    def _apply_row_presence(self, ts: int, stage: int | None, night: NightSession | None) -> None:
        """Shared presence rule for sample rows (maint CSV and high-frequency uploads).

        Explicit events win ties: an occupied row must be strictly newer than the
        last presence timestamp. When an empty row ends the stay: `_empty_row_ends_stay`.
        """
        if ts <= self.live_cutoff:
            return
        if stage in (0, 1, 2, 3):
            if ts > self.last_presence_ts and (self.in_bed or self._row_opens_stay(ts, night)):
                self.last_presence_ts = ts
                if not self.in_bed:
                    self._begin_stay(ts)
                self.in_bed = True
        elif stage == 15 and ts >= self.last_presence_ts:
            had_occupied_since_event = night is not None and any(
                t >= self.last_presence_ts and t < ts and s.stage != 15
                for t, s in night.samples.items()
            )
            if self._empty_row_ends_stay(ts, had_occupied_since_event, night):
                self.last_presence_ts = ts
                if self.in_bed:
                    self._end_stay(ts)
                self.in_bed = False

    def ingest_maint_csv(self, csv_text: str) -> int:
        """Ingest 19-column WSM02 maint?action=store&type=4 CSV rows."""
        if not csv_text or not csv_text.strip():
            return 0

        reader = csv.reader(io.StringIO(csv_text.strip()))
        rows_added = 0
        touched: set[str] = set()
        latest_ts: int = -1

        for row in reader:
            if not row or len(row) < 12:
                continue
            head = row[0].strip().lower()
            if head == "userid" or head.startswith("---"):
                continue

            uid = _opt_int(row[0])
            ts = _opt_int(row[1])
            stage = _opt_int(row[2])
            if ts is None or stage is None or self._ignored(ts, 59):
                continue

            if uid is not None and self.user_id is None:
                self.user_id = uid

            padded = list(row) + [""] * max(0, 19 - len(row))
            sample = MinuteSample(
                t=ts,
                stage=stage,
                stage_raw=_opt_int(padded[3]),
                still_awake=_opt_int(padded[4]),
                hr=_opt_float(padded[5]),
                rr=_opt_float(padded[6]),
                snoring=_opt_int(padded[7]),
                hrrr_gain=_opt_int(padded[8]),
                press_mean=_opt_int(padded[9]),
                mcu_temp=_opt_float(padded[10]),
                mic_rms=_opt_int(padded[11]),
                breathing_prob=_opt_int(padded[12]),
                ahi=_opt_int(padded[13]),
                hrv_sdnn=_opt_int(padded[14]),
                hrv_rmssd=_opt_int(padded[15]),
                afib_proba=_opt_int(padded[16]),
                mvt_score=_opt_int(padded[17]),
                hrv_quality=_opt_int(padded[18]),
            )

            if ts >= self.last_idle_ts:
                self.last_idle_ts = ts
                if sample.press_mean is not None:
                    self.last_idle_press = sample.press_mean
                if sample.mcu_temp is not None:
                    self.last_idle_temp = sample.mcu_temp
                if sample.mic_rms is not None:
                    self.last_idle_mic = sample.mic_rms
                if sample.mvt_score is not None:
                    self.last_idle_mvt = sample.mvt_score

            if ts > latest_ts:
                latest_ts = ts

            if sample.stage == 15:
                self._note_empty_press(ts, sample.press_mean)
                existing_night = self._find_existing_real_night_for_ts(ts, max_gap_s=300)
                if existing_night is not None:
                    ref_end = self._last_occupied_ts(existing_night) or existing_night.start_ts
                    if ts > existing_night.end_ts and ts <= ref_end + 300:
                        existing_night.end_ts = ts
                    existing_night.samples[ts] = sample
                    touched.add(existing_night.night_id)
                self._apply_row_presence(ts, 15, existing_night)
                rows_added += 1
                continue

            if self._beyond_retention(ts):
                continue
            # Retention is applied once the whole batch is in (below): a night created here
            # must not evict one that this same batch has already touched.
            night = self._ensure_night_for_ts(ts, prune=False)
            night.samples[ts] = sample
            self._apply_row_presence(ts, sample.stage, night)
            touched.add(night.night_id)
            rows_added += 1

        for nid in touched:
            self._recompute_night(self.nights[nid])
        self._prune_nights()

        self._finalize_stale_nights(max(latest_ts, self.last_presence_ts, self.last_idle_ts))
        self._merge_overnight_splits()
        self._split_nap_breaks()

        if rows_added > 0 or touched:
            self._bump_rev()
        return rows_added

    def ingest_storewamhf(self, measuregrps_raw: list[Any] | str) -> int:
        """Ingest v2/measure?action=storewamhf high-frequency vasistas arrays."""
        if isinstance(measuregrps_raw, str):
            try:
                groups = json.loads(measuregrps_raw)
            except ValueError:
                return 0
        else:
            groups = measuregrps_raw

        if not isinstance(groups, list):
            return 0

        # WSM02 storewamhf type IDs, read from the stock v6201 builder (types at 0x47252,
        # row at 0x473C6) and matched minute by minute against the /maint CSV of the same
        # record. The row carries no still_awake and no afib_proba; 121 is the snoring
        # flag sent as 0 or 100.
        type_field_map = {
            44: "stage",
            11: "hr",
            57: "rr",
            66: "press_mean",
            121: "snoring",
            129: "breathing_prob",
            132: "ahi",
            153: "hrv_sdnn",
            154: "hrv_rmssd",
            206: "mvt_score",
            233: "hrv_quality",
        }
        rows_added = 0
        touched: set[str] = set()

        for grp in groups:
            if not isinstance(grp, dict):
                continue
            types = grp.get("types") or []
            dates = grp.get("dates") or []
            vasistas = grp.get("vasistas") or []
            for ts_raw, row in zip(dates, vasistas):
                ts = _opt_int(ts_raw)
                if ts is None or not isinstance(row, list) or self._ignored(ts, 59):
                    continue
                parsed_fields: dict[str, Any] = {}
                for tid_raw, val_raw in zip(types, row):
                    tid = _opt_int(tid_raw)
                    attr = type_field_map.get(tid) if tid is not None else None
                    if not attr:
                        continue
                    parsed = _opt_float(val_raw) if attr in ("hr", "rr") else _opt_int(val_raw)
                    if parsed is None:
                        continue
                    if attr == "snoring":
                        parsed = 1 if parsed > 0 else 0
                    parsed_fields[attr] = parsed

                if ts >= self.last_idle_ts and parsed_fields:
                    self.last_idle_ts = ts
                    if "press_mean" in parsed_fields:
                        self.last_idle_press = parsed_fields["press_mean"]
                    if "mvt_score" in parsed_fields:
                        self.last_idle_mvt = parsed_fields["mvt_score"]

                has_vitals = any((parsed_fields.get(k) or 0) > 0 for k in ("hr", "rr", "hrv_rmssd", "hrv_sdnn"))
                is_idle_row = parsed_fields.get("stage") in (None, 15) and not has_vitals
                if is_idle_row:
                    if parsed_fields.get("stage") == 15:
                        self._note_empty_press(ts, parsed_fields.get("press_mean"))
                    night = self._find_existing_real_night_for_ts(ts, max_gap_s=300)
                    if night is None:
                        if parsed_fields.get("stage") == 15:
                            self._apply_row_presence(ts, 15, None)
                        rows_added += 1
                        continue
                else:
                    if self._beyond_retention(ts):
                        continue
                    night = self._ensure_night_for_ts(ts, prune=False)

                existing = night.samples.get(ts)
                sample = existing if existing is not None else MinuteSample(t=ts, live_only=1)
                for attr, parsed in parsed_fields.items():
                    cur = getattr(sample, attr)
                    if cur is not None and existing is not None and attr != "stage":
                        continue
                    setattr(sample, attr, parsed)

                night.samples[ts] = sample
                stage_val = parsed_fields.get("stage")
                if stage_val in (0, 1, 2, 3) or (is_idle_row and stage_val == 15):
                    self._apply_row_presence(ts, stage_val, night)
                touched.add(night.night_id)
                rows_added += 1

        for nid in touched:
            self._recompute_night(self.nights[nid])
        self._prune_nights()
        self._finalize_stale_nights(max(self.last_presence_ts, self.last_idle_ts))
        self._merge_overnight_splits()
        self._split_nap_breaks()
        if rows_added > 0 or touched:
            self._bump_rev()
        return rows_added

    def ingest_activity(
        self,
        action: str,
        params: dict[str, Any],
        activity_id: int | None = None,
    ) -> int:
        """Ingest v2/activity?action=store or action=update summary payloads."""
        if activity_id is None:
            raw_aid = _opt_int(params.get("activityid"))
            if raw_aid is not None:
                activity_id = raw_aid
            else:
                self._next_activity_id += 1
                activity_id = self._next_activity_id
        else:
            self._next_activity_id = max(self._next_activity_id, activity_id)

        raw_start, raw_end = _opt_int(params.get("startdate")), _opt_int(params.get("enddate"))
        outside = self._outside_ignored(raw_start, raw_end)
        if outside is None:
            return activity_id
        start_ts, end_ts = outside
        spans_session = self._spans_ignored(raw_start, raw_end)

        target: NightSession | None = None
        if action == "update":
            for n in self.nights.values():
                if n.activity_id == activity_id:
                    target = n
                    break
            # Guard against firmware reusing an old activity_id across days:
            # if target already has occupied samples far earlier than end_ts,
            # redirect to a newer night covering end_ts rather than stretching
            # the old night across multiple days.
            if target is not None and end_ts is not None:
                last_occ = self._last_occupied_ts(target)
                if last_occ is not None and end_ts > last_occ + 2 * NEW_NIGHT_GAP_S:
                    newer = self._find_existing_real_night_for_ts(
                        end_ts, max_gap_s=2 * NEW_NIGHT_GAP_S
                    )
                    if newer is not None and newer.night_id != target.night_id:
                        target = newer

        if target is None and start_ts is not None:
            # If start_ts and end_ts span an implausible multi-day gap (> 18h),
            # prefer matching the night near end_ts when minute samples exist there.
            if end_ts is not None and (end_ts - start_ts) > 18 * 3600:
                target = self._find_existing_real_night_for_ts(
                    end_ts, max_gap_s=2 * NEW_NIGHT_GAP_S
                )
            if target is None:
                target = self._ensure_night_for_ts(start_ts, force_new=False)
        elif target is None:
            target = self._latest_night()

        if target is None:
            now_ts = int(time.time())
            target = self._ensure_night_for_ts(now_ts, force_new=True)

        target.activity_id = activity_id
        first_occ = self._first_occupied_ts(target)
        last_occ = self._last_occupied_ts(target)
        if start_ts is not None:
            if first_occ is not None and start_ts < first_occ - NEW_NIGHT_GAP_S:
                target.start_ts = min(target.start_ts, first_occ)
            else:
                target.start_ts = min(target.start_ts, start_ts) if target.samples else start_ts
        if end_ts is not None:
            if last_occ is not None and end_ts > last_occ + NEW_NIGHT_GAP_S:
                target.end_ts = max(target.start_ts, min(end_ts, last_occ + 300))
            else:
                target.end_ts = max(target.end_ts, end_ts)

        completed_raw = _opt_int(params.get("completed"))
        in_prog_raw = _opt_int(params.get("inprogress") or params.get("in_progress"))
        if completed_raw is not None:
            target.completed = bool(completed_raw)
        if in_prog_raw is not None:
            target.in_progress = bool(in_prog_raw)
        elif target.completed:
            target.in_progress = False

        summary_keys = (
            "startdate",
            "enddate",
            "awake",
            "sleep_light",
            "sleep_deep",
            "sleep_rem",
            "durationtobedout",
            "completed",
            "mic_muted",
            "in_progress",
            "snoring_episodes",
            "sdann",
            "sdnn",
            "sdnn_1",
            "sdnn_5",
            "rmssd",
            "apnea_medical_result",
            "apnea_medical_status",
            "ahi_asleep_sum",
            "ahi_awake_sum",
        )
        is_partial_summary = bool(
            (first_occ is not None and start_ts is not None and start_ts > first_occ + NEW_NIGHT_GAP_S)
            or (last_occ is not None and end_ts is not None and end_ts < last_occ - NEW_NIGHT_GAP_S)
        )
        if spans_session:
            # Its totals count the calibration and cannot be taken apart: the minute rows decide.
            self._drop_aggregates(target)
        elif not is_partial_summary:
            for key in summary_keys:
                if key in params and params[key] != "":
                    num = _opt_float(params[key])
                    target.activity_summary[key] = (
                        int(num)
                        if (num is not None and num.is_integer())
                        else (num if num is not None else params[key])
                    )

            raw_events = params.get("night_events")
            if isinstance(raw_events, str) and raw_events.strip().startswith("{"):
                try:
                    raw_events = json.loads(raw_events)
                except ValueError:
                    raw_events = None
            if isinstance(raw_events, dict):
                target.night_events.update(raw_events)

        if (
            target.completed
            and not target.in_progress
            and end_ts
            and end_ts >= max(self.last_presence_ts, self.live_cutoff)
        ):
            self.last_presence_ts = end_ts
            if self.in_bed:
                self._end_stay(end_ts)
            self.in_bed = False

        self._recompute_night(target)
        if target.completed and not target.in_progress and not self._has_sleep(target):
            self._drop_phantom_nights()
        self._merge_overnight_splits()
        self._bump_rev()
        return activity_id

    def ingest_maint_summary(self, data_raw: str) -> None:
        """Ingest maint?action=store&type=1 supplementary key/value or JSON fields."""
        if not data_raw:
            return
        parsed: dict[str, Any] = {}
        stripped = data_raw.strip()
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
                if isinstance(obj, dict):
                    parsed = obj
            except ValueError:
                return
        if parsed:
            night = None
            start_raw = _opt_int(parsed.get("startdate"))
            end_raw = _opt_int(parsed.get("enddate"))
            if self._outside_ignored(start_raw, end_raw) is None:
                return
            if start_raw is not None or end_raw is not None:
                # Route a (possibly delayed) summary to the night it describes.
                for ref in (start_raw, end_raw):
                    if ref is not None:
                        night = self._find_existing_real_night_for_ts(ref, max_gap_s=NEW_NIGHT_GAP_S)
                        if night is not None:
                            break
            else:
                night = self._latest_night()
            if night is None:
                return
            if self._spans_ignored(start_raw, end_raw):
                self._drop_aggregates(night)
                night.activity_summary.update({k: v for k, v in parsed.items() if k in _SUMMARY_STATE_KEYS})
            else:
                night.activity_summary.update(parsed)
            completed_raw = _opt_int(parsed.get("completed"))
            in_prog_raw = _opt_int(parsed.get("inprogress") or parsed.get("in_progress"))
            if completed_raw is not None:
                night.completed = bool(completed_raw)
            if in_prog_raw is not None:
                night.in_progress = bool(in_prog_raw)
            elif night.completed:
                night.in_progress = False
            self._recompute_night(night)
            self._bump_rev()

    def merge_imported_nights(
        self,
        imported: list[NightSession],
        *,
        overwrite_existing: bool = False,
    ) -> int:
        """Merge imported NightSessions into local card history without clobbering active sessions."""
        if not imported:
            return 0
        merged = 0
        # Keep most recent MAX_STORED_NIGHTS candidates while protecting local sessions when overwrite_existing=False.
        for src in sorted(imported, key=lambda n: n.start_ts):
            if src.start_ts <= 0 or src.end_ts < src.start_ts:
                continue
            overlap_ids = [
                nid
                for nid, cur in self.nights.items()
                if not (src.end_ts < cur.start_ts - NEW_NIGHT_GAP_S or src.start_ts > cur.end_ts + NEW_NIGHT_GAP_S)
            ]
            if overlap_ids and not overwrite_existing:
                continue
            if overlap_ids and overwrite_existing:
                # Decide the whole replacement first: an actively running in-bed session
                # is never overwritten, and then nothing else is deleted either.
                if self.in_bed and self._active_night_id in overlap_ids:
                    continue
                for nid in overlap_ids:
                    self.nights.pop(nid, None)

            lt = time.localtime(src.start_ts)
            base_id = src.night_id or time.strftime("%Y-%m-%d_%H%M", lt)
            nid = base_id
            suffix = 1
            while nid in self.nights:
                nid = f"{base_id}_{suffix}"
                suffix += 1
            cloned = NightSession(
                night_id=nid,
                start_ts=src.start_ts,
                end_ts=src.end_ts,
                in_progress=False,
                completed=True,
                activity_id=src.activity_id,
                samples=dict(src.samples),
                activity_summary=dict(src.activity_summary),
                night_events=dict(src.night_events),
                withings_score=dict(src.withings_score),
                recovery_score=dict(src.recovery_score),
            )
            self.nights[nid] = cloned
            self._recompute_night(cloned)
            merged += 1

        if merged > 0:
            self._prune_nights()
            self._bump_rev()
        return merged

    def restore_native_nights(
        self,
        restored: list[NightSession],
        *,
        overwrite_existing: bool = False,
    ) -> tuple[int, int]:
        """Put back nights from an OpenThings backup, each as the session it was.

        Unlike ``merge_imported_nights`` (cloud summaries, matched loosely by time), a
        backup's sessions are distinct on purpose: a night and the nap 37 minutes after
        it are two sessions. A session conflicts only with a night that was here before
        the restore, never with another session of the same backup. A conflict is the same
        night id or overlapping minutes. It is skipped, or with ``overwrite_existing``
        it replaces that night (a night in bed right now is never replaced).

        Returns ``(restored count, skipped because of a conflict)``. Retention is applied
        once, after every session is in.
        """
        before = dict(self.nights)
        done: list[NightSession] = []
        skipped = 0
        for src in sorted(restored, key=lambda n: (n.start_ts, n.night_id)):
            if src.start_ts <= 0 or src.end_ts < src.start_ts:
                skipped += 1
                continue
            conflicts = [
                nid
                for nid, cur in before.items()
                if nid in self.nights
                and (nid == src.night_id or (src.start_ts <= cur.end_ts and src.end_ts >= cur.start_ts))
            ]
            if conflicts:
                if not overwrite_existing or (self.in_bed and self._active_night_id in conflicts):
                    skipped += 1
                    continue
                for nid in conflicts:
                    self.nights.pop(nid, None)
                    if self._active_night_id == nid:
                        self._active_night_id = None

            base_id = src.night_id or time.strftime("%Y-%m-%d_%H%M", time.localtime(src.start_ts))
            nid = base_id
            suffix = 1
            while nid in self.nights:
                nid = f"{base_id}_{suffix}"
                suffix += 1
            activity_id = src.activity_id
            if activity_id is not None and any(n.activity_id == activity_id for n in self.nights.values()):
                self._next_activity_id += 1
                activity_id = self._next_activity_id
            clone = NightSession(
                night_id=nid,
                start_ts=src.start_ts,
                end_ts=src.end_ts,
                in_progress=False,
                # A session that was still running when exported has ended by now.
                completed=bool(src.completed or src.in_progress),
                activity_id=activity_id,
                samples=dict(src.samples),
                activity_summary=dict(src.activity_summary),
                night_events=dict(src.night_events),
                withings_score=dict(src.withings_score),
                recovery_score=dict(src.recovery_score),
                watch=dict(src.watch),
            )
            self.nights[nid] = clone
            done.append(clone)
        for night in done:
            self._recompute_night(night)
        if done:
            self._prune_nights()
            self._bump_rev()
        return len(done), skipped

    def empty_bed_reference(self) -> int | None:
        """Pressure of the bed with nobody on it, or None when none has been seen.

        In bed this is the empty-bed level from just before the stay began. Out of bed it
        is the lowest of the recent empty-bed readings. The latest pressure reading is not
        a reference: while someone lies on the mat it is the body's load.
        """
        if self.in_bed:
            return self.stay_empty_press
        return min(self._empty_press_recent) if self._empty_press_recent else None

    def empty_pressure_high(self) -> bool:
        """The mat holds far more air than its own target; a body's load never counts."""
        reference = self.empty_bed_reference()
        return reference is not None and reference >= HIGH_EMPTY_PRESS

    def current_snapshot(self) -> dict[str, Any]:
        """Return flat current biometric snapshot for HA sensors (version-cached)."""
        if self._snapshot_cache is not None and self._snapshot_cache_rev == self._rev:
            return self._snapshot_cache

        night = self._latest_night()
        if night is None:
            snap: dict[str, Any] = {
                "in_bed": self.in_bed,
                "asleep": False,
                "likely_asleep": False,
                "asleep_since_ts": None,
                "sleep_signal": "push" if self.push_supported else "samples",
                **self._bed_state_fields(),
                "afib_probability": None,
                "afib_high_minutes": 0,
                "snoring_active": False,
                "sleep_stage": "not_in_bed" if not self.in_bed else "awake",
                "sleep_score": None,
                "recovery_score": None,
                "bladder_pressure": self.last_idle_press,
                "bladder_pressure_mmhg": (
                    round(self.last_idle_press / 100.0, 1)
                    if self.last_idle_press is not None
                    else None
                ),
                "idle_baseline_pressure": self.empty_bed_reference(),
                "empty_pressure_high": self.empty_pressure_high(),
                "hrrr_gain": None,
                "hrv_quality_score": None,
                "mat_temperature": self.last_idle_temp,
                "mic_sound_level": self.last_idle_mic,
                "movement_score": self.last_idle_mvt,
            }
            self._snapshot_cache = snap
            self._snapshot_cache_rev = self._rev
            return snap

        latest_sample: MinuteSample | None = (
            night.samples[max(night.samples)] if night.samples else None
        )
        ws = night.withings_score or compute_withings_score(night)
        rs = night.recovery_score or compute_recovery_score(night)
        m = ws.get("metrics") or _derive_night_metrics(night)

        sample_is_fresh = (
            latest_sample is not None
            and latest_sample.t >= self.last_presence_ts
            and latest_sample.stage != 15
        )
        cur_stage = (
            SLEEP_STAGE_MAP.get(latest_sample.stage, "awake")
            if (self.in_bed and sample_is_fresh)
            else ("awake" if self.in_bed else "not_in_bed")
        )
        sample_asleep = bool(
            self.in_bed and sample_is_fresh and latest_sample.stage in (1, 2, 3)
        )
        snoring_now = bool(
            self.in_bed and sample_is_fresh and (latest_sample.snoring or 0) > 0
        )

        cur_hr: float | None = None
        cur_rr: float | None = None
        if latest_sample is not None and (not self.in_bed or sample_is_fresh):
            if _valid_hr(latest_sample.hr_filtered or latest_sample.hr, latest_sample.stage):
                cur_hr = (
                    latest_sample.hr_filtered
                    if latest_sample.hr_filtered is not None
                    else latest_sample.hr
                )
            if _valid_rr(latest_sample.rr_filtered or latest_sample.rr, latest_sample.stage):
                cur_rr = (
                    latest_sample.rr_filtered
                    if latest_sample.rr_filtered is not None
                    else latest_sample.rr
                )

        ordered_keys: list[int] | None = None

        def _latest_attr(attr_name: str) -> Any:
            nonlocal ordered_keys
            if not night.samples:
                return None
            if ordered_keys is None:
                ordered_keys = sorted(night.samples, reverse=True)
            for ts_key in ordered_keys:
                val = getattr(night.samples[ts_key], attr_name, None)
                if val is not None:
                    return val
            return None

        use_idle = self.last_idle_ts > (latest_sample.t if latest_sample is not None else 0)
        mic_level = (
            self.last_idle_mic
            if use_idle and self.last_idle_mic is not None
            else (
                latest_sample.mic_rms
                if (latest_sample is not None and latest_sample.mic_rms is not None)
                else _latest_attr("mic_rms")
            )
        )
        if mic_level is None:
            mic_level = self.last_idle_mic if self.last_idle_mic is not None else m["mic_avg"]

        mvt_level = (
            self.last_idle_mvt
            if use_idle and self.last_idle_mvt is not None
            else (
                latest_sample.mvt_score
                if (latest_sample is not None and latest_sample.mvt_score is not None)
                else m["mvt_avg"]
            )
        )
        press_level = (
            self.last_idle_press
            if use_idle and self.last_idle_press is not None
            else (
                latest_sample.press_mean
                if (latest_sample is not None and latest_sample.press_mean is not None)
                else _latest_attr("press_mean")
            )
        )
        if press_level is None:
            press_level = self.last_idle_press

        temp_level = (
            self.last_idle_temp
            if use_idle and self.last_idle_temp is not None
            else (
                latest_sample.mcu_temp
                if (latest_sample is not None and latest_sample.mcu_temp is not None)
                else _latest_attr("mcu_temp")
            )
        )
        if temp_level is None:
            temp_level = self.last_idle_temp

        snap = {
            "night_id": night.night_id,
            "in_bed": self.in_bed,
            **self._sleep_signal_fields(sample_asleep),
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
            # A live reading only: never last night's last sample or the nightly average.
            "heart_rate": cur_hr if self.in_bed else None,
            "average_heart_rate": m["hr_avg"],
            "minimum_heart_rate": m["hr_min"],
            "maximum_heart_rate": m["hr_max"],
            "respiratory_rate": cur_rr if self.in_bed else None,
            "average_respiratory_rate": m["rr_avg"],
            "hrv_rmssd": m["hrv_rmssd"],
            "hrv_sdnn": m["hrv_sdnn"],
            "hrv_recovery_delta": m["hrv_recovery_delta"],
            "snoring_minutes": round(m["snoring_s"] / 60.0, 1),
            "snoring_episodes": m["snoring_episodes"],
            "mic_sound_level": mic_level,
            "breathing_disturbances": m["breathing_prob"],
            "apnea_hypopnea_index": m["ahi"],
            "movement_score": mvt_level,
            "bladder_pressure": press_level,
            "bladder_pressure_mmhg": (
                round(press_level / 100.0, 1) if press_level is not None else None
            ),
            "idle_baseline_pressure": self.empty_bed_reference(),
            "empty_pressure_high": self.empty_pressure_high(),
            "hrrr_gain": _latest_attr("hrrr_gain"),
            "hrv_quality_score": _latest_attr("hrv_quality"),
            "mat_temperature": temp_level,
            "hr_dip_pct": m["hr_dip_pct"],
            "sample_count": len(night.samples),
            "afib_probability": m.get("afib_max"),
            "afib_high_minutes": m.get("afib_high_minutes", 0),
        }
        self._snapshot_cache = snap
        self._snapshot_cache_rev = self._rev
        return snap

    def history_ids(self) -> list[str]:
        """Night ids of the sleep history, oldest first."""
        return self._ordered_sleep_history_ids()

    def get_overview(self, nights: int = 14, skip: int = 0) -> dict[str, Any]:
        """Return multi-night trends, newest first: ``nights`` rows after skipping the newest ``skip``."""
        ids = history_page(self._ordered_sleep_history_ids(), nights, skip)
        return {
            "in_bed": self.in_bed,
            "snapshot": self.current_snapshot(),
            "nights": [overview_row(self.nights[nid]) for nid in reversed(ids)],
        }

    def get_night_detail(self, night_id: str | None = None) -> dict[str, Any] | None:
        """Return compact time-series arrays for one night for chart rendering."""
        night = self.nights.get(night_id) if night_id else self._latest_night()
        if night is None:
            return None
        night = with_watch(night)
        ordered = [night.samples[t] for t in sorted(night.samples)]
        ws = night.withings_score or compute_withings_score(night)
        rs = night.recovery_score or compute_recovery_score(night)
        m = ws.get("metrics") or _derive_night_metrics(night)
        sleep_start_ts = m.get("sleep_start_ts")
        return {
            "night_id": night.night_id,
            "start_ts": night.start_ts,
            "end_ts": night.end_ts,
            "sleep_start_ts": sleep_start_ts,
            "sleep_end_ts": m.get("sleep_end_ts"),
            "pre_sleep_s": m.get("pre_sleep_s", 0),
            "pre_sleep_active": bool(m.get("pre_sleep_active", False)),
            "in_progress": night.in_progress,
            "completed": night.completed,
            "withings_score": ws,
            "recovery_score": rs,
            "vitals_coverage": vitals_coverage(ordered),
            "watch": night.watch.get("stats"),
            "series": {
                "t": [s.t for s in ordered],
                "pending": [1 if (s.live_only and s.stage != 15) else 0 for s in ordered],
                "stage": [
                    0
                    if (sleep_start_ts is not None and s.t < sleep_start_ts and s.stage in (1, 2, 3))
                    else s.stage
                    for s in ordered
                ],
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

    def to_storage_dict(self, max_nights: int | None = None) -> dict[str, Any]:
        self._drop_phantom_nights()
        self._prune_nights()
        ids = self._ordered_night_ids()
        if max_nights is not None and max_nights > 0:
            ids = ids[-max_nights:]
        return {
            "in_bed": self.in_bed,
            "bed_entry_ts": self.bed_entry_ts if self.in_bed else 0,
            "last_presence_ts": self.last_presence_ts,
            "user_id": self.user_id,
            "last_idle_press": self.last_idle_press,
            "last_idle_temp": self.last_idle_temp,
            "last_idle_mic": self.last_idle_mic,
            "last_idle_mvt": self.last_idle_mvt,
            "last_idle_ts": self.last_idle_ts,
            "active_night_id": self._active_night_id,
            "next_activity_id": self._next_activity_id,
            "mat_ends_stay": self.mat_ends_stay,
            "mat_holds_edge": self.mat_holds_edge,
            "stay_event_ts": self.stay_event_ts,
            "push_asleep": self.push_asleep,
            "push_ts": self.push_ts,
            "push_since": self.push_since,
            "asleep_latch": self.asleep_latch,
            "bed_asleep": self.bed_asleep,
            "bed_since": self.bed_since,
            "bed_reason": self.bed_reason,
            "bed_partner_ts": self.bed_partner_ts,
            "bed_entry_ts": self.bed_entry_ts,
            "bed_run_ts": self.bed_run_ts,
            "bed_run_slept_s": self.bed_run_slept_s,
            "empty_press_recent": list(self._empty_press_recent),
            "stay_empty_press": self.stay_empty_press,
            "load_ref_hist": list(self.load_ref_hist),
            "partner_signal": self.partner_signal,
            **({"ignored_windows": self.ignored} if self.ignored else {}),
            **(
                {"mat_report": [self.mat_report_ts, self.mat_in_bed, self.mat_empty_since]}
                if self.mat_in_bed is not None
                else {}
            ),
            **({"live_cutoff": self.live_cutoff} if self.live_cutoff else {}),
            "nights": [self.nights[nid].to_dict() for nid in ids],
        }

    def _finalize_stale_nights(self, ref_ts: int) -> None:
        """Auto-complete in_progress nights once the mat has been empty past the gap."""
        if self.in_bed or ref_ts <= 0:
            return
        finalized = False
        for night in list(self.nights.values()):
            if night.in_progress and not night.completed:
                last_occ = self._last_occupied_ts(night)
                anchor = last_occ if last_occ is not None else night.end_ts
                if anchor > 0 and (ref_ts - anchor) >= NEW_NIGHT_GAP_S:
                    night.in_progress = False
                    night.completed = True
                    if last_occ is not None and night.end_ts > last_occ + 300:
                        night.end_ts = max(night.start_ts, last_occ)
                    self._recompute_night(night)
                    finalized = True
        if finalized:
            self._drop_phantom_nights()

    @staticmethod
    def _sleep_minutes_s(night: NightSession) -> int:
        return 60 * sum(1 for s in night.samples.values() if s.stage in (1, 2, 3))

    def _is_nap_after(self, prev: NightSession, nxt: NightSession) -> bool:
        """True when nxt is a nap that follows the main night prev (see _nap_break)."""
        if nxt.start_ts - prev.end_ts > OVERNIGHT_MERGE_MAX_GAP_S + NEW_NIGHT_GAP_S:
            return False
        prev_occ = [t for t, s in prev.samples.items() if s.stage != 15]
        nxt_occ = [t for t, s in nxt.samples.items() if s.stage != 15]
        if not prev_occ or not nxt_occ:
            return False
        break_s = min(nxt_occ) - max(prev_occ)
        if break_s > OVERNIGHT_MERGE_MAX_GAP_S:
            return False
        return _nap_break(
            max(prev_occ) - min(prev_occ),
            self._sleep_minutes_s(prev),
            break_s,
            self._sleep_minutes_s(nxt),
        )

    def _nap_cut(self, night: NightSession) -> int | None:
        """First occupied minute of a nap inside night (the break before it), or None."""
        occ = sorted(t for t, s in night.samples.items() if s.stage != 15)
        if len(occ) < 2:
            return None
        total_sleep = self._sleep_minutes_s(night)
        sleep_before = 0
        for prev_t, t in zip(occ, occ[1:]):
            if night.samples[prev_t].stage in (1, 2, 3):
                sleep_before += 60
            if t - prev_t >= NAP_MIN_BREAK_S and _nap_break(
                prev_t - occ[0], sleep_before, t - prev_t, total_sleep - sleep_before
            ):
                return t
        return None

    def _split_nap_breaks(self) -> bool:
        """Cut a nap that was merged into the night before it into its own session.

        Minute rows of a nap after a break shorter than NEW_NIGHT_GAP_S join the night
        before (the night extends 45 min past its last occupied row). Run after every
        ingest and on load, so a nap is split as soon as it holds enough sleep and a
        night stored before this rule is repaired.
        """
        changed = False
        for nid in self._ordered_night_ids():
            night = self.nights[nid]
            while True:
                cut = self._nap_cut(night)
                if cut is None:
                    break
                # Firmware totals the minute rows cannot back would be lost by a split.
                if self._firmware_sleep_s(night) > self._sleep_minutes_s(night) + 15 * 60:
                    break
                night = self._split_night_at(night, cut)
                changed = True
        if changed:
            self._prune_nights()
        return changed

    def _split_night_at(self, night: NightSession, cut: int) -> NightSession:
        """Split night so that the occupied minute `cut` starts a new session; return it."""
        before_last = max(t for t, s in night.samples.items() if s.stage != 15 and t < cut)
        late = {t: s for t, s in night.samples.items() if t >= cut - 300}
        early = {t: s for t, s in night.samples.items() if t <= before_last + 300}
        base_id = time.strftime("%Y-%m-%d_%H%M", time.localtime(cut))
        nap_id = base_id
        suffix = 1
        while nap_id in self.nights:
            nap_id = f"{base_id}_{suffix}"
            suffix += 1
        nap = NightSession(
            night_id=nap_id,
            start_ts=min(late),
            end_ts=max(night.end_ts, max(late)),
            in_progress=night.in_progress,
            completed=night.completed,
            samples=late,
        )
        night.samples = early
        night.watch = {}  # its watch is asked again for the new span
        night.end_ts = before_last
        night.in_progress = False
        night.completed = True
        night.activity_summary.clear()
        night.night_events.clear()
        self.nights[nap_id] = nap
        if self._active_night_id == night.night_id and self.in_bed:
            self._active_night_id = nap_id
        self._recompute_night(night)
        self._recompute_night(nap)
        return nap

    def _merge_overnight_splits(self) -> bool:
        """Merge adjacent sleep sessions separated by <= 3h within a <= 14h window.

        Prevents mid-night off-mat drift, bathroom/insomnia breaks, or rolling back
        onto the mat in the morning from splitting one night into two separate
        sessions where a short morning chunk replaces the full night's score.
        Never merges afternoon naps (> 3h gap) or summary-only cloud imports.
        """
        ids = self._ordered_night_ids()
        if len(ids) < 2:
            return False
        changed = False
        i = 0
        while i + 1 < len(ids):
            prev_id = ids[i]
            nxt_id = ids[i + 1]
            prev = self.nights.get(prev_id)
            nxt = self.nights.get(nxt_id)
            if prev is None or nxt is None:
                i += 1
                continue
            if (
                not prev.samples
                or not nxt.samples
                or not self._has_sleep(prev)
                or not self._has_sleep(nxt)
            ):
                i += 1
                continue
            prev_end = self._last_occupied_ts(prev) or prev.end_ts
            nxt_start = self._first_occupied_ts(nxt) or nxt.start_ts
            gap_s = nxt_start - prev_end
            combined_start = min(prev.start_ts, nxt.start_ts)
            combined_end = max(prev.end_ts, nxt.end_ts)
            if (
                -300 <= gap_s <= OVERNIGHT_MERGE_MAX_GAP_S
                and (combined_end - combined_start) <= OVERNIGHT_MERGE_MAX_SPAN_S
                and not self._merge_would_lose_firmware_totals(prev, nxt)
                and not self._is_nap_after(prev, nxt)
            ):
                for ts, sample in nxt.samples.items():
                    if ts not in prev.samples or prev.samples[ts].stage == 15:
                        prev.samples[ts] = sample
                prev.watch = {}  # its watch is asked again for the longer span
                prev.start_ts = combined_start
                prev.end_ts = combined_end
                prev.in_progress = nxt.in_progress
                prev.completed = (not prev.in_progress) and (prev.completed or nxt.completed)
                prev.activity_summary.clear()
                prev.night_events.clear()
                if nxt.activity_id is not None:
                    prev.activity_id = nxt.activity_id
                if self._active_night_id == nxt_id:
                    self._active_night_id = prev_id
                self.nights.pop(nxt_id, None)
                self._recompute_night(prev)
                ids.pop(i + 1)
                changed = True
                continue
            i += 1
        return changed

    @staticmethod
    def _firmware_sleep_s(night: NightSession) -> int:
        """Firmware sleep total of a night, read as scoring reads it (`_derive_night_metrics`):
        each stage from `activity_summary`, else from `night_events`."""
        total = 0
        for summary_key, event_key in (
            ("sleep_light", "lightsleepduration"),
            ("sleep_deep", "deepsleepduration"),
            ("sleep_rem", "remsleepduration"),
        ):
            val = _opt_int(night.activity_summary.get(summary_key))
            if val is None:
                val = _opt_int(night.night_events.get(event_key))
            if val is not None and val > 0:
                total += val
        return total

    def _merge_would_lose_firmware_totals(self, prev: NightSession, nxt: NightSession) -> bool:
        """True when merging would discard firmware totals that minute samples cannot replace."""
        for n in (prev, nxt):
            minutes_s = 60 * sum(1 for s in n.samples.values() if s.stage in (1, 2, 3))
            if self._firmware_sleep_s(n) > minutes_s + 15 * 60:
                return True
        return False

    def _trim_detached_blips(self, night: NightSession) -> bool:
        """Trim brief (<= 20 min) leading/trailing occupied blips separated from the
        main sleep block by >= 90 min of empty bed, plus any stale stage=15 padding."""
        occ_ts = sorted(t for t, s in night.samples.items() if s.stage != 15)
        if len(occ_ts) < 2:
            return False

        # Group occupied timestamps into clusters separated by > 2 * NEW_NIGHT_GAP_S (90 min)
        gap_limit = 2 * NEW_NIGHT_GAP_S
        clusters: list[list[int]] = [[occ_ts[0]]]
        for ts in occ_ts[1:]:
            if ts - clusters[-1][-1] > gap_limit:
                clusters.append([ts])
            else:
                clusters[-1].append(ts)

        changed = False
        if len(clusters) > 1:
            main_len = max(len(c) for c in clusters)
            active = self.in_bed and night is self._latest_night()
            if main_len >= 60 and not active:
                # Drop brief leading/trailing detached blips (<= 20 occupied minutes),
                # never one that holds a Light/Deep/REM sample (raw sleep data).
                def _has_sleep_sample(cluster: list[int]) -> bool:
                    return any(night.samples[t].stage in (1, 2, 3) for t in cluster)

                while (
                    len(clusters) > 1
                    and len(clusters[0]) <= 20
                    and not _has_sleep_sample(clusters[0])
                ):
                    clusters.pop(0)
                    changed = True
                while (
                    len(clusters) > 1
                    and len(clusters[-1]) <= 20
                    and not _has_sleep_sample(clusters[-1])
                ):
                    clusters.pop()
                    changed = True

        keep_start = clusters[0][0]
        keep_end = clusters[-1][-1]

        drop_ts = [
            t
            for t in night.samples
            if t < keep_start - 300 or t > keep_end + 300
        ]
        if drop_ts:
            for t in drop_ts:
                night.samples.pop(t, None)
            changed = True

        # Tightly clamp start_ts and end_ts when detached blips or stale activity
        # payloads stretched them far beyond actual occupied samples.
        if night.start_ts < keep_start - NEW_NIGHT_GAP_S:
            night.start_ts = keep_start
            changed = True
        if night.end_ts > keep_end + NEW_NIGHT_GAP_S:
            night.end_ts = max(night.start_ts, keep_end)
            changed = True

        return changed

    def _reconcile_trailing_idle(self) -> None:
        """Trim trailing empty stage=15 creep, detached blips, and stale in_progress state on load."""
        latest_night = self._latest_night()
        if self.in_bed and latest_night is not None and latest_night.samples:
            max_ts = max(latest_night.samples)
            max_s = latest_night.samples[max_ts]
            if max_s.stage == 15 and max_ts >= self.last_presence_ts and max_ts > self.live_cutoff:
                had_occ = any(
                    t >= self.last_presence_ts and t < max_ts and s.stage != 15
                    for t, s in latest_night.samples.items()
                )
                if self._empty_row_ends_stay(max_ts, had_occ, latest_night):
                    self._end_stay(max_ts)
                    self.in_bed = False
                    self.last_presence_ts = max_ts

        ordered_ids = self._ordered_night_ids()
        for idx, nid in enumerate(ordered_ids):
            night = self.nights[nid]
            last_occ = self._last_occupied_ts(night)
            if last_occ is None:
                continue
            modified = self._trim_detached_blips(night)
            last_occ = self._last_occupied_ts(night) or last_occ
            stale_ts = [
                t for t, s in night.samples.items()
                if s.stage == 15 and t > last_occ + 300
            ]
            if stale_ts:
                for t in stale_ts:
                    night.samples.pop(t, None)
                modified = True
            if night.end_ts > last_occ + 300:
                if not night.completed or night.end_ts > last_occ + NEW_NIGHT_GAP_S:
                    night.end_ts = max(night.start_ts, last_occ)
                    modified = True
            # Never allow an older night's end_ts to overlap a newer night's start_ts
            if idx + 1 < len(ordered_ids):
                next_night = self.nights[ordered_ids[idx + 1]]
                if night.end_ts > next_night.start_ts and last_occ <= next_night.start_ts:
                    night.end_ts = max(night.start_ts, last_occ)
                    modified = True
            if modified:
                self._recompute_night(night)

        self._finalize_stale_nights(max(self.last_presence_ts, self.last_idle_ts))

    @classmethod
    def from_storage_dict(cls, raw: dict[str, Any] | None) -> SleepEngine:
        eng = cls()
        if not raw:
            return eng
        eng.in_bed = bool(raw.get("in_bed", False))
        eng.last_presence_ts = int(raw.get("last_presence_ts", 0))
        eng.user_id = _opt_int(raw.get("user_id"))
        eng.last_idle_press = _opt_int(raw.get("last_idle_press"))
        eng.last_idle_temp = _opt_float(raw.get("last_idle_temp"))
        eng.last_idle_mic = _opt_int(raw.get("last_idle_mic"))
        eng.last_idle_mvt = _opt_int(raw.get("last_idle_mvt"))
        eng.last_idle_ts = int(raw.get("last_idle_ts", 0))
        eng._active_night_id = raw.get("active_night_id")
        eng._next_activity_id = int(raw.get("next_activity_id", 1000))
        eng.mat_ends_stay = bool(raw.get("mat_ends_stay", False))
        eng.mat_holds_edge = bool(raw.get("mat_holds_edge", False))
        eng.stay_event_ts = int(raw.get("stay_event_ts", 0) or 0)
        pa = raw.get("push_asleep")
        eng.push_asleep = None if pa is None else bool(pa)
        eng.push_ts = int(raw.get("push_ts", 0) or 0)
        eng.push_since = int(raw.get("push_since", 0) or 0)
        eng.push_settling = bool(eng.push_asleep) and eng.push_since > eng.push_ts  # the next tick ends it in time
        eng.asleep_latch = bool(raw.get("asleep_latch", False))
        eng.bed_asleep = bool(raw.get("bed_asleep", False)) and eng.in_bed
        eng.bed_since = int(raw.get("bed_since", 0) or 0)
        eng.bed_run_ts = int(raw.get("bed_run_ts", 0) or 0)
        eng.bed_run_slept_s = int(raw.get("bed_run_slept_s", 0) or 0)
        eng.bed_reason = str(raw.get("bed_reason") or "")
        eng.bed_partner_ts = int(raw.get("bed_partner_ts", 0) or 0)
        eng.bed_entry_ts = int(raw.get("bed_entry_ts", 0) or 0)
        eng._empty_press_recent = [
            int(v) for v in raw.get("empty_press_recent") or [] if isinstance(v, (int, float))
        ][-3:]
        eng.stay_empty_press = _opt_int(raw.get("stay_empty_press"))
        eng.load_ref_hist = [int(v) for v in raw.get("load_ref_hist") or [] if isinstance(v, (int, float))][-7:]
        eng.partner_signal = bool(raw.get("partner_signal", False))
        eng.ignored = [[int(a), int(b)] for a, b in raw.get("ignored_windows") or []]
        if report := raw.get("mat_report"):
            eng.mat_report_ts, eng.mat_in_bed = int(report[0]), bool(report[1])
            eng.mat_empty_since = int(report[2])
        eng.live_cutoff = int(raw.get("live_cutoff", 0))
        for item in raw.get("nights", []):
            night = NightSession.from_dict(item)
            eng.nights[night.night_id] = night
        eng._drop_phantom_nights()
        eng._reconcile_trailing_idle()
        eng._drop_phantom_nights()
        eng._merge_overnight_splits()
        eng._split_nap_breaks()
        for nid in eng._ordered_night_ids():
            eng._recompute_night(eng.nights[nid])
        eng._prune_nights()
        eng._bump_rev()
        return eng
