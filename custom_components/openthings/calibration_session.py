"""Guided bed calibration: the session, the firmware presence model and the limit fit.

The hub (`hub.py`) owns one :class:`CalibrationManager`. Nothing here imports Home Assistant: the
hub is the only outside world, so tests drive the manager with a fake clock and fake mats.
See docs/ARCHITECTURE.md, "Bed calibration".
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import median
from typing import Any

from .calibration import OP_RESET_CALIB, OP_SET_CALIB
from .const import (
    DP_ENTER_MAX,
    DP_ENTER_MAX_PARTNER,
    DP_ENTER_MIN,
    MODEL_WSM02,
    PARTNER_RULE_MIN_FIRMWARE,
    firmware_at_least,
    normalize_mac,
)
from .storage import _atomic_write_bytes, decode_envelope_gz, encode_envelope_gz

_LOGGER = logging.getLogger(__name__)

# Timing of a session (seconds).
TICK_S = 0.5
SESSION_MAX_S = 2400  # a session ends by itself after 40 minutes
RENEW_EVERY_S = 240  # the mat caps a live stream at 15 minutes; START with flag 1 restarts it
CONNECT_SETTLE_S = 3
CONNECT_TIMEOUT_S = 150  # the mat only learns of the stream at its next check-in (about 2 min)
MOVE_MIN_S = 6
MOVE_UNSEEN_S = 20  # in-bed position changes the mat cannot see by weight are waited out this long
MOVE_MAX_S = 45
HOLD_S = 45
STEADY_S = 5
LINK_STALE_S = 10  # no frame this long: the link is lost and the hold pauses
LINK_LOST_S = 60  # ... and after this long the step fails
VIOLATION_S = 10  # the position may break this long during a hold
CHECK_WAIT_S = 90
CHECK_EXIT_MAX_S = 120
CHECK_EMPTY_S = 600  # after a restart the partner rule needs the mat empty for 255 ticks (4.25 min); with room
YOUNG_UPTIME_MS = 12 * 60 * 1000  # a mat started this recently may not have its partner rule on yet
CHECK_END_S = 300  # after the last exit, the session ends by itself
APPLY_LEAD_S = 180  # settings are not sent with less of the session left
SAVE_POLL_S = 0.2  # how often an unload looks whether the old settings are back
HOLD_MAX_S = 150  # a hold that never collects its steady seconds fails
MIN_SIGNAL_SETS = 15  # changed signal sets a mat with someone on it must send during a hold
ALIVE_S = 10  # how often a running session notes on disk that the hub still runs
CHECKIN_EVERY_S = 60  # guards and pending switch-offs are looked at this often per mat
URGENT_TRIES = 5  # 10 s: the one switch-off that may run while someone lies on the mat
MANDATORY_STEPS = frozenset({"empty", "normal", "middle", "out", "both_normal", "first_out", "second_out"})
_GUARDED_ACTIONS = frozenset({"begin", "redo", "skip", "cancel", "apply", "discard", "finish"})
NIGHT_MIN_ASLEEP = 60  # asleep minutes with detail rows a night needs to be checked
RESTART_SLACK_MS = 5000  # an uptime this much lower than the last frame's means the mat restarted
EXIT_PASS_S = 60  # an exit the mat notices within this passes
APPLY_RETRY_S = 2
APPLY_TIMEOUT_S = 10
OFF_RETRY_S = 2
OFF_TRIES = 30
HEAL_CHECKINS = 3  # check-ins that try to reset limits dropped after older firmware
KEEP_DONE_S = 600  # a finished session stays readable this long
PUSH_MIN_S = 0.5  # at most two state pushes a second
RECENT_S = 6  # pressure kept per mat for the live readings
MODEL_GAP_S = 4  # a longer hole in the pressure stream is not modelled
RAW_SESSIONS_KEEP = 6
PART_MAX_AGE_S = 14 * 86400

# Weights in 0.01 mmHg.
PRESENT = 150  # a sleeper on their own mat shows at least this much
STEADY_ABS = 80
STEADY_REL = 0.08
MOVED_BY = 50
MIN_GAP = 300  # the sleeper's lightest lying weight must beat the partner-only weight by this

RATE_HZ = 10

PLACEMENTS = ("mattress", "topper", "other")
PARTS = ("solo", "together")
LYING_STEPS = ("normal", "middle", "sitting")
IN_BED_STEPS = ("normal", "edge", "middle", "sitting")

# The partner rule's grid (firmware 125). The weight limit is fixed, in 0.25 mmHg units, and tried as
# fractions of the sleeper's lightest steady lying weight; `ratio` is in sixteenths.
WEIGHT_FRACTIONS = (0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 0.75, 0.9)
RATIOS = (4, 8, 12, 16, 20, 24, 32, 48)
PREFERRED_FRACTION, PREFERRED_RATIO = 0.35, 16
WEIGHT_UNIT = 25  # 0.01 mmHg per unit of `weight`

RUNNING_PHASES = ("connecting", "ready", "move", "hold", "failed_step", "analysing", "result", "checking")
TERMINAL_PHASES = ("done", "cancelled", "error")
_STEP_PHASES = ("move", "hold", "failed_step")
_RECORDING_PHASES = ("connecting", "ready", "move", "hold", "failed_step")

# Night replay: a night counts only when its lying weight is within this of the session's.
NIGHT_WEIGHT_TOLERANCE = 0.30
NIGHT_LIMIT = 40
NIGHT_MIN_MINUTES = 30
MAT_TICK_S = 1  # the mat decides once a second (measured; taken for 2 s before 0.13.3)
MAT_TICK_JITTER_S = 0.35
NIGHT_TICKS_PER_MINUTE = 60 // MAT_TICK_S
STAGE_EMPTY = 15
ASLEEP_STAGES = (1, 2, 3)

# Recalibration: the mat moved when the last nights weigh this much more or less than calibrated.
RECALIBRATION_NIGHTS = 3
RECALIBRATION_SHIFT = 0.35
NIGHT_DONE_AFTER_S = 4 * 3600

# Live guard: minutes, within the window, with a heart rate that is not the partner's while the mat says out.
GUARD_WINDOW_S = 45 * 60
GUARD_MINUTES = 20
GUARD_HR_MARGIN = 3  # bpm from the partner's that still counts as the partner felt through the mattress
GUARD_HR_RANGE = (30, 150)

# The firmware presence hook's constants (firmware/wsm02_v107, presence_v111.h and v101_features.c).
V111_FLOOR = 400
V111_STEP = 400
V111_ADOPT_TICKS = 30
V124_PARTIAL_MAX = 1792  # 29.9 minutes
V124_NOBODY = 50
V127_CLEAR = 240
HOUR_ENDS_STAY_MIN_FIRMWARE = 127
V128_AIR = 1600
V128_HOUR = 3584  # 59.7 minutes
V128_SILENT = 14  # steps of the silence count at which such weight stops holding (about 3 minutes)
AIR_IS_NOBODY_MIN_FIRMWARE = 128
REF_SEEN = 255
SAMPLES_PER_TICK = 250


@dataclass(frozen=True, slots=True)
class PresenceSettings:
    """What a mat decides presence with: its option switch and the calibration it holds."""

    sensitive: bool = False
    dp_enter_min: int = 0  # 0.01 mmHg
    p_forest_enter: int = 0
    exit_empty_ticks: int = 0
    cal_enabled: bool = False
    ratio: int = 0
    weight: int = 0  # units of 0.25 mmHg
    cal_anchor: int = 0  # captured empty level while the anchor is active
    hour_ends: bool = False  # firmware 127: half an hour without a clear heartbeat ends a stay
    air_is_nobody: bool = False  # firmware 128: that is an hour, and a little silent weight holds for 3 minutes only

    @property
    def thresholds(self) -> tuple[int, int, int]:
        """(entry weight, entry score, empty ticks that end a stay), as the hook picks them."""
        dp_min = 300 if self.sensitive else 400
        p_enter = 580 if self.sensitive else 650
        req_empty = 12 if self.sensitive else 18
        if self.cal_enabled:
            if DP_ENTER_MIN <= self.dp_enter_min <= DP_ENTER_MAX:
                dp_min = self.dp_enter_min
            if 450 <= self.p_forest_enter <= 800:
                p_enter = self.p_forest_enter
            if 8 <= self.exit_empty_ticks <= 30:
                req_empty = self.exit_empty_ticks
        return dp_min, p_enter, req_empty


class PresenceModel:
    """Port of `yow_presence_hook` (builds 125 to 128, `presence_v111.h`) stepping one tick (1 s) at a time.

    The pump rule of build 126 is left out: no calibration and no night runs during a refill.

    One :meth:`step` is 250 samples of the hook with constant inputs: 249 quiet samples and the
    one that runs the tick. Weights are in 0.01 mmHg. The boot warm-up is taken as over.

    ``loaded`` is the firmware's ``nv_loaded`` counter: from 1 after a start it counts the ticks in
    a row on which the mat was empty, and the partner rule waits for ``REF_SEEN`` (8.5 minutes).
    A replay of recorded data starts there (``ref_seen``).
    """

    __slots__ = (
        "anchor",
        "dead",
        "empty",
        "enter_drop",
        "enter_high",
        "exit_ema",
        "forest_in",
        "hour",
        "idle_hold",
        "idle_ref",
        "in_bed",
        "partial",
        "loaded",
        "prev_bcg",
        "quiet",
        "settings",
        "stay_lie",
        "stay_ref",
        "stock_prev",
        "stock_seen",
    )

    def __init__(self, settings: PresenceSettings, *, ref_seen: bool = False) -> None:
        self.settings = settings
        self.loaded = REF_SEEN if ref_seen else 1
        self.in_bed = False
        self.stock_seen = False
        self.stock_prev = False
        self.empty = 0
        self.dead = 0
        self.exit_ema = 0
        self.stay_ref = 0
        self.stay_lie = 0
        self.partial = 0
        self.quiet = 0
        self.hour = 0
        self.idle_ref = 0
        self.idle_hold = 0
        self.enter_high = 0
        self.enter_drop = 0
        self.forest_in = 0
        self.prev_bcg = 0
        self.anchor = settings.cal_anchor

    def state_key(self) -> tuple[int, ...]:
        """Everything a tick reads and writes: equal before and after means a fixed point."""
        return (
            self.in_bed,
            self.stock_seen,
            self.stock_prev,
            self.empty,
            self.dead,
            self.exit_ema,
            self.stay_ref,
            self.stay_lie,
            self.partial,
            self.quiet,
            self.hour,
            self.idle_ref,
            self.idle_hold,
            self.enter_high,
            self.enter_drop,
            self.forest_in,
            self.prev_bcg,
            self.anchor,
            self.loaded,
        )

    def step(
        self,
        p_dc: int,
        p_forest: int,
        stock: bool = False,
        *,
        dc_min: int = 0,
        dc_max: int = 0,
        hr_peak: int = 0,
        movement: int = 0,
        dp_norm: int = 0,
        hr2: int = 0,
        bcg_amp: int = 0,
        ready: bool = True,
        samples: int = SAMPLES_PER_TICK,
    ) -> bool:
        """Run one tick; returns the mat's own in-bed decision."""
        base_p = self.anchor or dc_min
        dc_span = dc_max - dc_min if dc_min > 0 and dc_max >= dc_min else 0
        if samples > 1:
            self._quiet(samples - 1, p_dc, base_p, stock, hr_peak, movement, dp_norm, ready)
        self._tick(p_dc, p_forest, stock, base_p, dc_min, dc_span, hr_peak, movement, dp_norm, hr2, bcg_amp, ready)
        return self.in_bed

    def _ready(self) -> bool:
        """`v125_ready`: the rule is set up and the empty level it measures from is proven."""
        return self.settings.cal_enabled and self.settings.ratio != 0 and self.loaded == REF_SEEN

    def _partner(self, p_dc: int, hr_peak: int, movement: int) -> bool:
        """`yow_v125_partner`: is what the mat feels only the partner?"""
        if not self._ready():
            return False
        s = self.settings
        if not self.in_bed:
            entry = s.dp_enter_min
            return entry > DP_ENTER_MAX and self.idle_ref != 0 and p_dc - self.idle_ref < entry
        if self.stay_ref == 0 or p_dc - self.stay_ref >= s.weight * WEIGHT_UNIT:
            return False
        if not hr_peak:
            return False
        return ((hr_peak * 16) & 0xFFFFFFFF) >= (((movement & 0xFFFFFFFF) * s.ratio) & 0xFFFFFFFF)

    def _count_weight(self, samples: int, delta: int, base_p: int, ready: bool) -> None:
        """The per-sample weight counters while out of bed."""
        if not (ready or self.anchor) or base_p <= 0:
            return
        dp_min = self.settings.thresholds[0]
        if delta >= dp_min:
            self.enter_drop = 0
            self.enter_high = min(1000, self.enter_high + samples)
        elif delta < dp_min - 80:
            if self.enter_high:
                if samples >= 6 - self.enter_drop:
                    self.enter_high = self.enter_drop = self.forest_in = 0
                else:
                    self.enter_drop += samples
            else:
                self.enter_drop = 0

    def _quiet(
        self,
        samples: int,
        p_dc: int,
        base_p: int,
        stock: bool,
        hr_peak: int,
        movement: int,
        dp_norm: int,
        ready: bool,
    ) -> None:
        """The samples between two ticks: weight counting and the stock detector's entry edge."""
        rising = stock and not self.stock_prev
        if not self.in_bed:
            partner = self._partner(p_dc, hr_peak, movement)
            delta = p_dc - base_p if base_p > 0 else 0
            self._count_weight(1, delta, base_p, ready)
            if not partner and rising and (base_p <= 0 or delta >= 120 or dp_norm >= 300):
                self._enter(rising, base_p, p_dc)
            elif samples > 1:
                self._count_weight(samples - 1, delta, base_p, ready)
        elif rising:
            self.stock_seen = True
        self.stock_prev = stock

    def _tick(
        self,
        p_dc: int,
        p_forest: int,
        stock: bool,
        base_p: int,
        dc_min: int,
        dc_span: int,
        hr_peak: int,
        movement: int,
        dp_norm: int,
        hr2: int,
        bcg_amp: int,
        ready: bool,
    ) -> None:
        rising = stock and not self.stock_prev
        falling = self.stock_prev and not stock
        self.stock_prev = stock
        if self.anchor and ready and dc_min > 0 and not self.in_bed and not stock and abs(dc_min - self.anchor) <= 80:
            self.anchor = 0
        partner = self._partner(p_dc, hr_peak, movement)
        pf = 0 if partner else p_forest
        if partner:
            falling = False  # the stay ends by the count of quiet ticks, never at once
            if self.settings.air_is_nobody and self.in_bed and p_forest >= V124_NOBODY:
                self.quiet = min(self.quiet, 8)  # it may still be the sleeper: the silence is broken
        nobody = False
        if self.settings.hour_ends and self.in_bed:
            if pf > V127_CLEAR:
                self.hour = 0
            elif self.hour < (V128_HOUR if self.settings.air_is_nobody else V124_PARTIAL_MAX):
                self.hour += 1
            else:
                nobody, pf = True, 0
        delta = p_dc - base_p if base_p > 0 else 0
        _, p_enter, req_empty = self.settings.thresholds

        if not self.in_bed:
            self._count_weight(1, delta, base_p, ready)
            free_decay = (
                hr2 > 3971
                and 148 < self.prev_bcg < 20_000_000
                and 0 < bcg_amp < 20_000_000
                and bcg_amp * 100 <= self.prev_bcg * 89
            )
            if pf >= p_enter:
                if not free_decay and self.forest_in < 255:
                    self.forest_in += 1
            else:
                self.forest_in = 0
            self.prev_bcg = bcg_amp
            weighed = (ready or bool(self.anchor)) and base_p > 0
            enter = weighed and (
                (self.enter_high >= 375 and self.forest_in >= 2) or (delta >= 150 and self.forest_in >= 3 and pf >= 680)
            )
            if not partner and rising and (base_p <= 0 or delta >= 120 or dp_norm >= 300):
                enter = True
            if enter:
                self._enter(rising, base_p, p_dc)
            else:
                self._idle_track(p_dc, p_forest)
            return

        if rising:
            self.stock_seen = True
        quiet_bcg = bcg_amp <= 148
        decaying = 0 < self.prev_bcg < 20_000_000 and 0 <= bcg_amp < 20_000_000 and bcg_amp * 100 <= self.prev_bcg * 93
        self.prev_bcg = bcg_amp
        if (
            (delta >= 180 and pf > 200)
            or (delta >= 120 and pf >= 500)
            or (dp_norm > 250 and pf >= 500)
            or (dc_span < 300 and pf >= 500)
        ):
            self.empty = self.dead = 0
            self.exit_ema = ((self.exit_ema + max(pf, 768)) >> 1) & 0xFFFF
            self._alive(p_dc)
        elif not partner and self._stay_tick(p_dc, p_forest) and not nobody:
            self.empty = self.dead = 0
            falling = False
        elif dc_min > 0 and dc_span >= 300 and delta < 100 and dp_norm <= 120 and pf < 780:
            score = (pf if pf > 0 else 0) if pf <= 220 else 60
            self._ema_fast(score)
            self.empty = min(255, self.empty + 1)
        elif delta < 200 and (pf <= 220 or (dp_norm <= 250 and pf < 500 and (quiet_bcg or decaying))):
            score = (pf if pf > 0 else 0) if pf <= 220 else 80
            self._ema_fast(score)
            self.empty = min(255, self.empty + 1)
        elif delta >= 200 and pf <= 150:
            self._ema_fast(max(pf, 0))
            self.dead = min(255, self.dead + 1)
        else:
            self.exit_ema = ((self.exit_ema * 940 + max(pf, 0) * 84) >> 10) & 0xFFFF

        req_dead = req_empty + 4 if self.stock_seen else 12
        quiet = self.empty + self.dead
        low = self.exit_ema <= 180
        if (
            (self.empty >= req_empty and low)
            or (self.dead >= req_dead and low)
            or (delta < 200 and quiet >= req_empty and low)
            or (delta >= 200 and quiet >= req_dead and low)
            or (self.stock_seen and falling and pf <= 220 and delta < 220)
        ):
            self.in_bed = self.stock_seen = False
            self.empty = self.dead = self.idle_hold = 0
            self.idle_ref = self.stay_ref
            self.stay_ref = self.stay_lie = self.partial = self.quiet = self.hour = 0
            self.enter_high = self.enter_drop = self.forest_in = 0

    def _ema_fast(self, score: int) -> None:
        self.exit_ema = ((self.exit_ema * 820 + score * 204) >> 10) & 0xFFFF

    def _enter(self, rising: bool, base_p: int, p_dc: int) -> None:
        """Getting into bed: reset the counters and start the stay (`yow_v111_stay_begin`)."""
        self.in_bed = True
        self.stock_seen = rising
        self.empty = self.dead = 0
        ref = self.idle_ref
        if ref == 0 and 0 < base_p <= 65535:
            ref = base_p
        if self.loaded != REF_SEEN:
            self.loaded = 1  # getting in starts an unfinished count over
        self.exit_ema = 1024
        self.stay_ref = ref & 0xFFFF
        load = p_dc - ref if ref else 0
        self.stay_lie = max(0, min(65535, load))
        self.partial = self.quiet = self.hour = 0

    def _idle_track(self, p_dc: int, p_forest: int) -> None:
        """`yow_v111_idle_track`: follow the empty level while the score shows nobody."""
        if p_dc <= 0 or p_dc > 65535:
            if self.loaded != REF_SEEN:
                self.loaded = 1
            return
        if self.loaded != REF_SEEN:
            nobody = p_forest < V124_NOBODY and p_dc - self.idle_ref <= V111_STEP
            self.loaded = self.loaded + 1 if nobody else 1
        if p_forest > 150:
            self.idle_hold = 0
            return
        ref = self.idle_ref
        if ref == 0:
            self.idle_ref, self.idle_hold = p_dc, 0
            return
        diff = p_dc - ref
        if diff < 0:
            ref += (diff - 3) >> 2
            self.idle_hold = 0
        elif diff <= V111_STEP:
            ref += diff // 16
            self.idle_hold = 0
        else:
            self.idle_hold = min(255, self.idle_hold + 1)
            entry = self.settings.dp_enter_min
            wait = 255 if self._ready() and entry > DP_ENTER_MAX and diff >= entry else V111_ADOPT_TICKS
            if self.idle_hold >= wait:
                ref += diff // 8
        self.idle_ref = ref & 0xFFFF

    def _alive(self, p_dc: int) -> None:
        """`yow_v111_alive`: the score shows someone: follow the weight they lie with."""
        self.partial = self.quiet = 0
        load = p_dc - self.stay_ref
        if self.stay_ref == 0 or load <= 0:
            return
        lie = self.stay_lie
        if load < lie:
            lie += (load - lie - 3) >> 2
        else:
            lie += (load - lie) >> 4
        self.stay_lie = max(0, min(65535, lie))

    def _stay_tick(self, p_dc: int, p_forest: int) -> bool:
        """`yow_v124_stay_tick`: the weight hold for someone lying still or on the edge."""
        if p_forest > 200:
            self._alive(p_dc)
        if self.stay_ref == 0:
            return False
        load = p_dc - self.stay_ref
        threshold = max(self.stay_lie >> 2, V111_FLOOR)
        ticks = self.partial
        if ticks >= V124_PARTIAL_MAX and not self.settings.hour_ends:
            return False
        silent = self.settings.air_is_nobody and p_forest < V124_NOBODY and load < V128_AIR
        if not silent:
            self.quiet = min(self.quiet, 8)
        if load >= threshold:
            if p_forest > 150:
                return True
            if self.quiet < V128_SILENT:
                p_forest = V124_NOBODY
        self.partial = ticks + 1
        if self.quiet < 8 or (silent and self.quiet < V128_SILENT and self.hour % 32 == 0):
            self.quiet += 1
        return p_forest >= V124_NOBODY


# ---------------------------------------------------------------------------
# Recordings. A part's recording is plain JSON:
#   {"part", "placement", "recorded_at", "session_id",
#    "mats": {mac: {"empty", "pressure": [[t, p_dc]], "signals": [[t, *SIGNAL_KEYS]]}},
#    "windows": [{"id", "in": [mac], "leavers": [mac], "move_start", "start", "end"}]}
# `t` counts seconds from the session's start; weights are 0.01 mmHg.
# ---------------------------------------------------------------------------

SIGNAL_KEYS = (
    "p_forest",
    "stock_in_bed",
    "hr2",
    "bcg_amp",
    "hr_peak",
    "movement",
    "dp_norm",
    "base_p",
    "baseline_ready",
)


def signal_values(frame: Mapping[str, Any]) -> list[int]:
    return [int(frame.get(key) or 0) for key in SIGNAL_KEYS]


def window_weight(rec: Mapping[str, Any], mac: str, window: Mapping[str, Any]) -> float | None:
    """Median weight a mat showed during a window's hold, 0.01 mmHg."""
    mat = rec["mats"].get(mac)
    if not mat or mat.get("empty") is None:
        return None
    values = [p for t, p in mat["pressure"] if usable(window, t)]
    return median(values) - mat["empty"] if values else None


def usable(window: Mapping[str, Any], t: float) -> bool:
    """``t`` is in a stretch of the hold with the position held still."""
    return any(start <= t <= end for start, end in window["good"])


def leave_time(rec: Mapping[str, Any], mac: str, index: int) -> float:
    """When a leaving sleeper's weight first passed halfway from before to after the move."""
    window = rec["windows"][index]
    after = window_weight(rec, mac, window)
    before = None
    for previous in reversed(rec["windows"][:index]):
        before = window_weight(rec, mac, previous)
        if before is not None:
            break
    if after is None or before is None:
        return window["move_start"]
    mat = rec["mats"][mac]
    threshold = mat["empty"] + (before + after) / 2
    for t, p in mat["pressure"]:
        if window["move_start"] <= t <= window["end"] and p < threshold:
            return t
    return window["move_start"]


def model_ticks(mat: Mapping[str, Any]) -> Iterator[tuple[float, int, list[int]]]:
    """The recording tick by tick: (time, pressure, signals) for every tick it covers.

    The mat works in batches, so its ticks come 0.8 and 1.2 s apart in turn. A changed reading
    marks one; without a change the next is taken a second later.
    """
    pressure, signals = mat["pressure"], mat["signals"]
    if not pressure or not signals:
        return
    t = max(pressure[0][0], signals[0][0]) + MAT_TICK_S
    i = j = 0
    while t <= pressure[-1][0]:
        while i + 1 < len(pressure) and pressure[i + 1][0] <= t:
            i += 1
        while j + 1 < len(signals) and signals[j + 1][0] <= t:
            j += 1
        if t - pressure[i][0] <= MODEL_GAP_S:
            yield t, pressure[i][1], signals[j][1:]
        k = j + 1
        while k < len(signals) and signals[k][0] < t + MAT_TICK_S - MAT_TICK_JITTER_S:
            k += 1
        changed = k < len(signals) and signals[k][0] <= t + MAT_TICK_S + MAT_TICK_JITTER_S
        t = signals[k][0] if changed else t + MAT_TICK_S


def run_model(rec: Mapping[str, Any], mac: str, settings: PresenceSettings) -> list[tuple[float, bool]]:
    """The mat's in-bed decision, tick by tick, over one recording."""
    mat = rec["mats"].get(mac)
    if not mat:
        return []
    model = PresenceModel(settings, ref_seen=True)
    out = []
    for t, p_dc, values in model_ticks(mat):
        p_forest, stock, hr2, bcg_amp, hr_peak, movement, dp_norm, base_p, ready = values
        out.append(
            (
                t,
                model.step(
                    p_dc,
                    p_forest,
                    bool(stock),
                    dc_min=base_p,
                    # The frame has no highest level: a mat in use always shows 3 mmHg of span.
                    dc_max=base_p + 1000,
                    hr_peak=hr_peak,
                    movement=movement,
                    dp_norm=dp_norm,
                    hr2=hr2,
                    bcg_amp=bcg_amp,
                    ready=bool(ready),
                ),
            )
        )
    return out


Check = tuple[str, bool, str]  # (kind, read right, step id)


def run_checks(recordings: Sequence[Mapping[str, Any]], mac: str, settings: PresenceSettings) -> list[Check]:
    """Every labelled position as a yes/no check: "stay" (in bed), "exit", "away" (partner only)."""
    checks: list[Check] = []
    for rec in recordings:
        decisions = run_model(rec, mac, settings)
        if not decisions:
            continue
        for index, window in enumerate(rec["windows"]):
            if mac in window["in"]:
                kind = "stay"
            elif mac in window["leavers"]:
                kind = "exit"
            elif window["in"]:
                kind = "away"
            else:
                continue
            if kind == "exit":
                leave = leave_time(rec, mac, index)
                until = min(leave + EXIT_PASS_S, window["end"])
                gone = next((t for t, in_bed in decisions if leave < t <= until and not in_bed), None)
                ok = gone is not None and not any(
                    in_bed for t, in_bed in decisions if t >= gone and usable(window, t)
                )
            else:
                seen = [in_bed for t, in_bed in decisions if usable(window, t)]
                ok = bool(seen) and (all(seen) if kind == "stay" else not any(seen))
            checks.append((kind, ok, window["id"]))
    return checks


@dataclass(slots=True)
class MatFit:
    """What `fit_limits` found for one mat."""

    reason: str | None = None  # None: accepted. Else "missing", "weak", "light", "overlap" or "grid".
    limits: tuple[int, int, int] | None = None  # (ratio, weight in 0.25 mmHg, entry in 0.01 mmHg)
    lying: float | None = None  # the sleeper's lightest lying weight, 0.01 mmHg
    normal: float | None = None  # their smallest steady weight in their normal spot
    before: list[Check] = field(default_factory=list)
    after: list[Check] = field(default_factory=list)
    stuck: tuple[str, str] | None = None  # (kind, step id) of a position no limits read right


def relevant_recordings(recordings: Mapping[str, Any], mats: Sequence[str]) -> list[Mapping[str, Any]]:
    out = [recordings["solo"][mac] for mac in mats if mac in recordings["solo"]]
    if recordings.get("together") and len(mats) > 1:
        out.append(recordings["together"])
    return out


def _lying_and_partner_weight(
    recordings: Mapping[str, Any], mac: str, mats: Sequence[str]
) -> tuple[float | None, float]:
    """(lightest weight of the mat's own sleeper lying, heaviest weight the partner alone puts on it)."""
    own = recordings["solo"].get(mac)
    lying = []
    if own:
        lying = [
            w
            for window in own["windows"]
            if window["id"] in LYING_STEPS and mac in window["in"]
            if (w := window_weight(own, mac, window)) is not None
        ]
    partner: list[float] = []
    for other in mats:
        rec = recordings["solo"].get(other)
        if other != mac and rec:
            partner += [
                w
                for window in rec["windows"]
                if window["id"] in IN_BED_STEPS and other in window["in"]
                if (w := window_weight(rec, mac, window)) is not None
            ]
    together = recordings.get("together")
    if together and len(mats) > 1:
        partner += [
            w
            for window in together["windows"]
            if mac in window["leavers"] and window["in"]
            if (w := window_weight(together, mac, window)) is not None
        ]
    return (min(lying) if lying else None), max(partner, default=0.0)


def _right(checks: Sequence[Check]) -> int:
    return sum(ok for _, ok, _ in checks)


def _search_grid(
    recordings: Sequence[Mapping[str, Any]],
    mac: str,
    settings: PresenceSettings,
    reference: float,
) -> tuple[tuple[int, int] | None, list[Check]]:
    """((ratio, weight), its checks) with the most room to the nearest pair that fails.

    Weights are tried as fractions of ``reference``, the sleeper's lightest steady lying weight,
    and stay below it. A pair is valid when every labelled position and exit reads right,
    partner-only positions included. The one farthest (Chebyshev, in grid steps) from the nearest
    invalid pair wins; ties go to the pair nearest 35 % of the reference, ratio 16 (1.0).
    Without a valid pair: None and the checks of the pair that came closest.
    """
    weights = sorted(
        {w for f in WEIGHT_FRACTIONS if 0 < (w := min(255, round(f * reference / WEIGHT_UNIT)))
         and w * WEIGHT_UNIT < reference}
    )
    if not weights:
        return None, []
    good: dict[tuple[int, int], list[Check]] = {}
    closest: list[Check] = []
    for i, weight in enumerate(weights):
        for j, ratio in enumerate(RATIOS):
            checks = run_checks(recordings, mac, replace(settings, ratio=ratio, weight=weight))
            if all(ok for _, ok, _ in checks):
                good[(i, j)] = checks
            elif _right(checks) > _right(closest):
                closest = checks
    if not good:
        return None, closest
    outside = [(i, j) for i in range(len(weights)) for j in range(len(RATIOS)) if (i, j) not in good]
    preferred = PREFERRED_FRACTION * reference / WEIGHT_UNIT
    home = (min(range(len(weights)), key=lambda i: abs(weights[i] - preferred)), RATIOS.index(PREFERRED_RATIO))

    def rank(cell: tuple[int, int]) -> tuple[int, int, int]:
        margin = min((max(abs(cell[0] - i), abs(cell[1] - j)) for i, j in outside), default=len(weights))
        di, dj = abs(cell[0] - home[0]), abs(cell[1] - home[1])
        return (-margin, max(di, dj), di + dj)

    i, j = min(good, key=rank)
    return (RATIOS[j], weights[i]), good[(i, j)]


def _steady_weight(recordings: Mapping[str, Any], mac: str) -> float | None:
    """The smallest steady weight of the mat's own sleeper in their normal spot, alone or together."""
    weights = []
    for rec, step in ((recordings["solo"].get(mac), "normal"), (recordings.get("together"), "both_normal")):
        if rec:
            weights += [
                w
                for window in rec["windows"]
                if window["id"] == step and mac in window["in"]
                if (w := window_weight(rec, mac, window)) is not None
            ]
    return min(weights, default=None)


def fit_limits(recordings: Mapping[str, Any], mac: str, mats: Sequence[str], current: PresenceSettings) -> MatFit:
    """The limits one mat needs, from the labelled positions.

    ``recordings`` is ``{"solo": {mac: recording}, "together": recording or None}``; ``current``
    is what the mat decides with now. A mat that reads every position and exit right already is
    left as it is. Limits are offered only when they read every one of them right.
    """
    takes = relevant_recordings(recordings, mats)
    fit = MatFit(before=run_checks(takes, mac, current))
    fit.after = fit.before
    lying, partner = _lying_and_partner_weight(recordings, mac, mats)
    fit.lying = lying
    if lying is None or not fit.before:
        fit.reason = "missing"
        return fit
    fit.normal = _steady_weight(recordings, mac) or lying
    if all(ok for _, ok, _ in fit.before):
        return fit  # nothing the limits could improve

    def refuse(reason: str, checks: Sequence[Check] = ()) -> MatFit:
        fit.reason = reason
        fit.stuck = next(((kind, step) for kind, ok, step in (checks or fit.before) if not ok), None)
        return fit

    base = replace(current, ratio=0, weight=0)
    if len(mats) == 1:
        if lying < MIN_GAP:
            return refuse("weak")
        entry = max(DP_ENTER_MIN, int(lying / 2))
        after = run_checks(takes, mac, replace(base, dp_enter_min=entry, cal_enabled=True))
        if not all(ok for _, ok, _ in after):
            return refuse("grid", after)
        fit.limits, fit.after = (0, 0, entry), after
        return fit
    if lying - partner < MIN_GAP:
        return refuse("overlap")
    # Up to 8 mmHg the mat also takes the entry limit as its plain one, so the rule's limit is kept
    # above that, above what the partner alone puts on the mat, and below the sleeper's own weight.
    low, high = DP_ENTER_MAX + 1, min(DP_ENTER_MAX_PARTNER, int(lying - 150))
    if high < low:
        return refuse("light")
    if high <= partner:
        return refuse("overlap")
    entry = max(low, min(high, max(int((partner + lying) / 2), min(850, high))))
    pair, checks = _search_grid(takes, mac, replace(base, dp_enter_min=entry, cal_enabled=True), fit.normal)
    if pair is None:
        return refuse("grid", checks)
    fit.limits, fit.after = (*pair, entry), checks
    return fit


# ---------------------------------------------------------------------------
# Stored nights: minutes are (t, stage, press_mean), rows {minute: (score, movement, hr_peak)}.
# ---------------------------------------------------------------------------

Minute = tuple[int, int, int | None]

_POSITIONS = {
    "empty": "the empty bed",
    "normal": "lying in the normal spot",
    "edge": "lying at the outer edge",
    "middle": "lying towards the middle",
    "sitting": "sitting up",
    "out": "getting out of bed",
    "both_normal": "both lying in their normal spots",
    "both_close": "both lying close together",
    "first_out": "one getting out while the other stays",
    "first_back": "getting back into bed",
    "second_out": "one getting out while the other stays",
    "both_out": "everyone out of bed",
}


def _stuck_text(fit: MatFit, name: str, others: str) -> str:
    if fit.stuck is None:
        return ""
    kind, step = fit.stuck
    where = f"{_POSITIONS[step]}, with only {others} on the bed" if kind == "away" else _POSITIONS[step]
    return f" The position {name}'s mat could not read right: {where}."


def night_weights(minutes: Iterable[Minute]) -> tuple[float, float] | None:
    """(empty level, lying weight while asleep) of one night, 0.01 mmHg; None without both."""
    minutes = list(minutes)
    empty = [p for _, stage, p in minutes if stage == STAGE_EMPTY and p is not None]
    if not empty:
        return None
    level = median(empty)
    lying = [p - level for _, stage, p in minutes if stage in ASLEEP_STAGES and p is not None]
    return (level, median(lying)) if lying else None


def _replay_night(
    minutes: Sequence[Minute],
    rows: Mapping[int, tuple[int, int, int]],
    empty: float,
    lying: float,
    settings: PresenceSettings,
) -> dict[int, tuple[bool, bool]]:
    """Per minute with a detail row: (in bed on at least one tick, got up during it).

    After the start or a gap in the rows the replay begins in bed when the first row says asleep
    with more than half the lying weight on the mat: the mat's own entry is not in the rows.
    """
    base = int(empty)
    model: PresenceModel | None = None
    previous = 0
    out: dict[int, tuple[bool, bool]] = {}
    for t, stage, press in minutes:
        row = rows.get(t - t % 60)
        if row is None or press is None:
            model = None
            continue
        if model is None or t - previous > 90:
            model = PresenceModel(settings, ref_seen=True)
            model.idle_ref = base & 0xFFFF
            if stage in ASLEEP_STAGES and press - empty > lying / 2:
                model._enter(False, base, press)
        previous = t
        score, movement, hr_peak = row
        was = any_in = model.in_bed
        left = False
        for _ in range(NIGHT_TICKS_PER_MINUTE):
            key = model.state_key()
            in_bed = model.step(press, score, dc_min=base, dc_max=base + 1000, hr_peak=hr_peak, movement=movement)
            left |= was and not in_bed
            was = in_bed
            any_in |= in_bed
            if model.state_key() == key:
                break  # the same input again changes nothing
        out[t] = (any_in, left)
    return out


def check_nights(
    nights: Sequence[Sequence[Minute]],
    rows: Mapping[int, tuple[int, int, int]],
    lying: float,
    off: PresenceSettings,
    on: PresenceSettings,
) -> tuple[int, int, int]:
    """Replay the newest stored nights with the current and the new settings: (checked, worse, unusable).

    A night is looked at when its lying weight is within 30 % of this session's (a moved mat is
    another bed). It counts as checked only when the replay with the current settings was in bed in
    an hour of its asleep minutes with detail rows, else as unusable. It is worse when, in a minute
    the mat's rows say asleep with more than half the lying weight on it, the new settings get up,
    however briefly, or are not in bed at all, and the current ones do not do the same.
    """
    checked = worse = unusable = 0
    for minutes in nights:
        if checked >= NIGHT_LIMIT:
            break
        weights = night_weights(minutes)
        if weights is None or abs(weights[1] - lying) > NIGHT_WEIGHT_TOLERANCE * lying:
            continue
        empty = weights[0]
        minutes = sorted(minutes)
        without = _replay_night(minutes, rows, empty, lying, off)
        asleep = [(t, press) for t, stage, press in minutes if stage in ASLEEP_STAGES and t in without]
        if sum(without[t][0] for t, _ in asleep) < NIGHT_MIN_ASLEEP:
            unusable += 1
            continue
        checked += 1
        with_limits = _replay_night(minutes, rows, empty, lying, on)
        for t, press in asleep:
            (in_new, left_new), (in_old, left_old) = with_limits[t], without[t]
            if press - empty > lying / 2 and ((left_new and not left_old) or (not in_new and in_old)):
                worse += 1
                break
    return checked, worse, unusable


def recalibration_reason(
    nights: Iterable[Sequence[Minute]], calibrated_lying: float, since: float, now: float, name: str
) -> str | None:
    """Why the calibration no longer fits: the last 3 finished nights weigh very differently."""
    recent: list[tuple[int, float]] = []
    for minutes in nights:
        if not minutes:
            continue
        start = min(t for t, _, _ in minutes)
        if start < since or max(t for t, _, _ in minutes) > now - NIGHT_DONE_AFTER_S:
            continue
        if sum(stage in ASLEEP_STAGES for _, stage, _ in minutes) < NIGHT_MIN_MINUTES:
            continue
        weights = night_weights(minutes)
        if weights is not None:
            recent.append((start, weights[1]))
    if len(recent) < RECALIBRATION_NIGHTS:
        return None
    lying = median(w for _, w in sorted(recent)[-RECALIBRATION_NIGHTS:])
    if abs(lying - calibrated_lying) <= RECALIBRATION_SHIFT * calibrated_lying:
        return None
    return (
        f"{name}'s mat feels a very different weight than when it was calibrated. "
        "Calibrate this bed again."
    )


def analyse(
    recordings: Mapping[str, Any],
    mats: Sequence[tuple[str, str]],
    settings: Mapping[str, PresenceSettings],
    nights: Mapping[str, Sequence[Sequence[Minute]]],
    rows: Mapping[str, Mapping[int, tuple[int, int, int]]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fit every mat and replay its nights: (result for the card, limits to send per mac).

    ``mats`` is ``[(mac, name)]``. Nothing is offered unless every mat is accepted.
    """
    macs = [mac for mac, _ in mats]
    reasons: list[str] = []
    notes: list[str] = []
    entries: list[dict[str, Any]] = []
    limits: dict[str, Any] = {}
    for mac, name in mats:
        current = settings[mac]
        fit = fit_limits(recordings, mac, macs, current)
        others = " and ".join(n for m, n in mats if m != mac)
        checked = worse = unusable = 0
        if fit.reason == "missing":
            reasons.append(f"We could not measure {name} lying down. Do {name}'s own part again.")
        elif fit.reason == "weak":
            reasons.append(f"{name}'s mat barely feels {name}. Move it under the chest and try again.")
        elif fit.reason == "overlap":
            reasons.append(
                f"We could not tell {name} apart from {others}: {others} alone presses on {name}'s mat "
                f"about as much as {name} does."
            )
        elif fit.reason == "grid":
            reasons.append(f"We found no settings that read every position right for {name}.")
        elif fit.reason == "light":
            reasons.append(
                f"{name} presses too lightly on their mat to tell apart from {others}. "
                "Move the mat under the chest and try again."
            )
        elif fit.limits is not None:
            ratio, weight, entry = fit.limits
            on = replace(current, ratio=ratio, weight=weight, dp_enter_min=entry, cal_enabled=True, cal_anchor=0)
            checked, worse, unusable = check_nights(
                nights.get(mac, ()), rows.get(mac, {}), fit.normal, replace(current, cal_anchor=0), on
            )
            if worse:
                reasons.append(
                    f"Checked against past nights, the new settings would have missed {name} sleeping."
                )
        else:
            notes.append(f"{name}'s mat already notices them well, so it needs no new limit.")
        if fit.stuck is not None:
            reasons[-1] += _stuck_text(fit, name, others)
        limits[mac] = {"limits": fit.limits, "lying": fit.normal}
        entries.append(
            {
                "mac": mac,
                "name": name,
                "limits": None
                if fit.limits is None
                else {
                    "ratio": fit.limits[0],
                    "weight_mmhg": fit.limits[1] * WEIGHT_UNIT / 100,
                    "entry_mmhg": round(fit.limits[2] / 100, 2),
                },
                "right_before": _right(fit.before),
                "right_after": _right(fit.after),
                "checked": len(fit.after),
                "nights_checked": checked,
                "nights_worse": worse,
                "nights_unusable": unusable,
            }
        )
    accepted = not reasons and any(fit["limits"] is not None for fit in limits.values())
    reason = " ".join(reasons or notes)
    if reasons:
        reason = f"Nothing changed. {reason}"
    if not accepted:
        limits = {}
        for entry in entries:
            entry["limits"] = None
        if not reasons:
            reason = f"Nothing changed. {reason}"
    result = {
        "accepted": accepted,
        "reason": reason,
        "mats": entries,
    }
    return result, limits


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Step:
    """One position: who has to move, who lies in bed after it, who has got out in it."""

    id: str
    title: str
    instruction: str
    who: list[str]
    in_bed: frozenset[str]
    leavers: frozenset[str] = frozenset()
    state: str = "todo"


def solo_steps(mac: str, mats: Sequence[str]) -> list[Step]:
    me, nobody = frozenset({mac}), frozenset()
    two = len(mats) > 1
    steps = [
        Step(
            "empty",
            "Get out of bed",
            "Get out of bed and leave it empty." + (" Everyone else stays out until the end." if two else ""),
            [mac],
            nobody,
        ),
        Step("normal", "Lie in your normal spot", "Lie the way you usually fall asleep.", [mac], me),
        Step("edge", "Move to the outer edge", "Lie close to the outer edge of your side.", [mac], me),
    ]
    if two:
        steps.append(Step("middle", "Move towards the middle", "Lie close to the middle of the bed.", [mac], me))
    steps += [
        Step("sitting", "Sit up", "Sit up in bed, where you usually sit.", [mac], me),
        Step("out", "Get out of bed", "Get out and keep the bed empty.", [mac], nobody, me),
    ]
    return steps


def together_steps(first: tuple[str, str], second: tuple[str, str]) -> list[Step]:
    (a, an), (b, bn) = first, second
    both = frozenset({a, b})
    return [
        Step("both_normal", "Lie in your normal spots", f"{an} and {bn}, lie the way you usually fall asleep.", [a, b], both),
        Step("both_close", "Move close together", f"{an} and {bn}, move to the middle and lie close.", [a, b], both),
        Step("first_out", f"{an} gets out", f"{an}, get out of bed. {bn}, stay in the middle.", [a], frozenset({b}), frozenset({a})),
        Step("first_back", f"{an} gets back in", f"{an}, get back into bed next to {bn}.", [a], both),
        Step("second_out", f"{bn} gets out", f"{bn}, get out of bed. {an}, stay in the middle.", [b], frozenset({a}), frozenset({b})),
        Step("both_out", "Get out of bed", "Everyone gets out. Keep the bed empty.", [a, b], frozenset(), frozenset({a})),
    ]


class CalibrationError(Exception):
    """A refused command; ``code`` goes to the card as is."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class _Mat:
    mac: str
    name: str
    side: str
    sub_id: int | None = None
    frame: dict[str, Any] | None = None
    rx: float | None = None
    first_rx: float | None = None
    empty: float | None = None
    prev_weight: float = 0.0
    recent: deque[tuple[float, int]] = field(default_factory=deque)
    pressure: list[list[float]] = field(default_factory=list)
    signals: list[list[float]] = field(default_factory=list)
    restarted: bool = False  # its uptime fell during the session
    young: bool = False  # it had started shortly before the session

    def level(self, now: float, span: float = 1.0) -> float | None:
        values = [p for t, p in self.recent if now - t <= span]
        return median(values) if values else None

    def weight(self, now: float) -> float | None:
        level = self.level(now)
        return None if level is None or self.empty is None else level - self.empty

    def steady(self, now: float) -> bool:
        """Weight steady for the last STEADY_S seconds, one median per second."""
        seconds: list[float] = []
        for back in range(STEADY_S):
            values = [p for t, p in self.recent if back < now - t <= back + 1 or (back == 0 and now - t <= 1)]
            if not values:
                return False
            seconds.append(median(values))
        weight = (seconds[0] - self.empty) if self.empty is not None else 0
        return max(seconds) - min(seconds) <= max(STEADY_ABS, STEADY_REL * abs(weight))


@dataclass(slots=True)
class _Session:
    session_id: str
    part: str
    placement: str
    starter: str
    bed_id: str
    mats: list[_Mat]
    steps: list[Step]
    started: float
    started_wall: float
    renewed: float
    last_tick: float
    phase: str = "connecting"
    error: dict[str, str] | None = None
    ended: float | None = None
    index: int = 0
    move_start: float = 0.0
    move_elapsed: float = 0.0
    hold_start: float = 0.0
    hold_elapsed: float = 0.0
    moved: bool = False
    bad_since: float | None = None
    quality: str = "waiting"
    hint: str = ""
    windows: list[dict[str, Any]] = field(default_factory=list)
    raw_saved: bool = False
    result: dict[str, Any] | None = None
    limits: dict[str, Any] = field(default_factory=dict)
    # {"state": "sending" | "restoring" | "failed", "since", "targets": {mac: ...}, "then", "mats": report}
    apply: dict[str, Any] | None = None
    old: dict[str, tuple[dict[str, Any], dict[str, Any]]] = field(default_factory=dict)  # mac -> (on the mat, profile)
    # mac -> {"held", "profile"}: mats that may not hold those old settings and are not confirmed new.
    unrestored: dict[str, dict[str, Any]] = field(default_factory=dict)
    applied: bool = False  # every mat confirmed the new settings
    good: list[list[float]] = field(default_factory=list)  # stretches of this hold held still
    rev: int = 0
    signature: tuple[Any, ...] = ()
    hold_since: float = 0.0
    chosen: str | None = None  # "out": waiting for the empty bed after the last exit
    alive_at: float = 0.0
    plan: list[tuple[str, list[str]]] = field(default_factory=list)
    plan_index: int = 0
    plan_since: float = 0.0
    left_at: float | None = None
    in_weight: dict[str, float] = field(default_factory=dict)
    check: list[dict[str, Any]] = field(default_factory=list)
    wait_empty: bool = False  # the check waits for the bed to have been empty (a mat restarted)
    empty_since: float | None = None
    task: asyncio.Task[None] | None = None

    def mat(self, mac: str) -> _Mat:
        return next(m for m in self.mats if m.mac == mac)


@dataclass(slots=True)
class _Listener:
    callback: Callable[[dict[str, Any]], None]
    mac: str | None
    last: dict[str, Any] | None = None
    sent_at: float = float("-inf")
    timer: asyncio.TimerHandle | None = None


def _lost_reason(dev: Any) -> str:
    return f"{_person(dev)}'s mat lost its calibration to older firmware. Calibrate this bed again."


def _attention(dev: Any) -> str | None:
    """What the card should say about this mat's stored calibration, if anything."""
    if dev.calibration_profile.get("pending_off") == "restore":
        return (
            f"{_person(dev)}'s mat still has to get its old settings back. "
            "That happens by itself while the bed is empty."
        )
    return dev.calibration_profile.get("needs_recalibration")


def _person(dev: Any) -> str:
    name = str(dev.user_name or "").strip()
    return name if name and name != "User" else str(dev.name)


class CalibrationManager:
    """The one calibration session of a hub, its stored parts and the limits still to switch off."""

    def __init__(
        self,
        hub: Any,
        data_dir: Path | None,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.hub = hub
        self.data_dir = data_dir
        self.clock = clock
        self.wall = wall
        self.auto_tick = True
        self._stopping = False
        self._session: _Session | None = None
        self._loop_task: asyncio.Task[None] | None = None
        self._listeners: list[_Listener] = []
        self._beds: dict[str, dict[str, Any]] = {}  # bed key -> {"placement", "solo", "together"}
        self._offs: dict[str, tuple[int, asyncio.Task[None]]] = {}
        self._lock = asyncio.Lock()  # one command at a time
        self._files = asyncio.Lock()  # one file operation at a time, in the order asked
        self._tasks: set[asyncio.Task[Any]] = set()
        self._checked: dict[str, float] = {}  # mac -> when its guards were last looked at

    # -- lifecycle ---------------------------------------------------------

    async def async_load(self) -> None:
        if self.data_dir is None:
            return
        self._beds = await self.hub._run_blocking(self._load_parts)
        active = await self.hub._run_blocking(self._take_active)
        if active:
            # A restart cut a session short: its window ends where the hub was last known to run.
            for mac in active["macs"]:
                if dev := self.hub.devices.get(mac):
                    dev.engine.ignore_between(active["started"], active["alive"])
            for mac, saved in active["restore"].items():
                self._pend_restore(mac, saved)
            if await self.hub.async_save_storage():
                await self.hub._run_blocking(self._active_path().unlink, True)

    async def async_stop(self) -> None:
        """Hub unload: end the session, release the hold and stop every background task."""
        self._stopping = True
        session = self._session
        if session is not None and session.phase in RUNNING_PHASES:
            if self._loop_task is not None:
                self._loop_task.cancel()
            if session.apply is not None and session.apply["state"] != "failed":
                # Settings are on their way: take them back while the mats still stream.
                session.apply["then"] = "cancel"
                if session.apply["state"] == "sending":
                    self._restore(session, self.clock())
                for _ in range(round(APPLY_TIMEOUT_S / SAVE_POLL_S)):
                    if session.phase not in RUNNING_PHASES:
                        break
                    await asyncio.sleep(SAVE_POLL_S)
                    self._await_echo(session, self.clock())
            self._finish(session, "cancelled")
        tasks = [t for _, t in self._offs.values()]
        if self._loop_task is not None:
            tasks.append(self._loop_task)
        for task in tasks:
            task.cancel()
        # The analysis and the file writes are left to finish: they check who owns the session.
        tasks += list(self._tasks)
        if session is not None and session.task is not None:
            tasks.append(session.task)
        await asyncio.gather(*tasks, return_exceptions=True)
        self._loop_task = None
        for mac, (sub_id, _) in list(self._offs.items()):
            self.hub.unsubscribe_calibration(mac, sub_id)
        self._offs.clear()
        for listener in self._listeners:
            if listener.timer is not None:
                listener.timer.cancel()
        self._listeners.clear()

    def running(self, mac: str | None = None) -> bool:
        """A session is running (on this mat's bed, when ``mac`` is given)."""
        s = self._session
        if s is None or s.phase not in RUNNING_PHASES:
            return False
        return mac is None or any(m.mac == normalize_mac(mac) for m in s.mats)

    # -- beds --------------------------------------------------------------

    def _bed(self, mac: str | None) -> tuple[str, list[tuple[str, str]]] | None:
        """(bed id, [(mac, side)]) with the left mat first; without a mac, the first two-mat bed."""
        beds = self.hub.list_beds()
        if mac:
            norm = normalize_mac(mac)
            bed = next((b for b in beds if norm in b["device_macs"]), None)
        else:
            bed = next((b for b in beds if len(b["device_macs"]) > 1), beds[0] if beds else None)
        if bed is None:
            return None
        if bed["layout"] == "king":
            sides = [(bed["left_mac"], "left"), (bed["right_mac"], "right")]
            mats = [(m, side) for m, side in sides if m]
        else:
            mats = [(bed["device_macs"][0], "single")]
        return bed["bed_id"], mats

    # -- commands ----------------------------------------------------------

    def start(self, part: str, mac: str, placement: str) -> dict[str, Any]:
        """Begin a session: check the bed, subscribe to its mats and hold its presence."""
        if part not in PARTS or placement not in PLACEMENTS:
            raise CalibrationError("not_found", "Unknown part or placement.")
        if self._lock.locked() or (self._session is not None and self._session.phase in RUNNING_PHASES):
            raise CalibrationError("already_running", "A calibration is already running.")
        found = self._bed(mac)
        if found is None and part == "together":
            found = self._bed(None)
        if found is None:
            raise CalibrationError("not_found", "That sleep mat is not set up here.")
        bed_id, sides = found
        devs = [self.hub.devices[m] for m, _ in sides]
        starter = normalize_mac(mac)
        if part == "together":
            if len(sides) < 2:
                raise CalibrationError("not_found", "This bed has one mat, so there is no part for two.")
            starter = sides[0][0]
        elif starter not in [m for m, _ in sides]:
            raise CalibrationError("not_found", "That sleep mat is not set up here.")
        old = [d for d in devs if not firmware_at_least(d.firmware_version, PARTNER_RULE_MIN_FIRMWARE)]
        if old:
            names = " and ".join(f"{_person(d)}'s mat" for d in old)
            raise CalibrationError(
                "firmware_upgrade_required",
                f"Update {names} to firmware {PARTNER_RULE_MIN_FIRMWARE} first.",
            )
        offline = [d for d in devs if not d.secret or d.last_seen <= 0 or self.hub.is_mat_stale(d.mac)]
        if offline:
            names = " and ".join(f"{_person(d)}'s mat" for d in offline)
            raise CalibrationError("mat_offline", f"Could not reach {names}. Check it has power and Wi-Fi.")
        if any(d.engine.occupied for d in devs):
            raise CalibrationError("bed_occupied", "Get everyone out of bed first.")
        key = _bed_key(bed_id)
        if part == "together":
            done = self.parts_done(key, [d.mac for d in devs], placement)["solo"]
            if len(done) < len(devs):
                raise CalibrationError("needs_solo_first", "Each person does their own part first.")
        now, wall = self.clock(), self.wall()
        mats = [_Mat(d.mac, _person(d), side) for d, (_, side) in zip(devs, sides, strict=True)]
        if part == "together":
            steps = together_steps((mats[0].mac, mats[0].name), (mats[1].mac, mats[1].name))
        else:
            steps = solo_steps(starter, [m.mac for m in mats])
        session = _Session(
            session_id=secrets.token_hex(8),
            part=part,
            placement=placement,
            starter=starter,
            bed_id=bed_id,
            mats=mats,
            steps=steps,
            started=now,
            started_wall=wall,
            renewed=now,
            last_tick=now,
        )
        self._cancel_offs([m.mac for m in mats])
        self._session = session
        try:
            self.hub.hold_presence([m.mac for m in mats], SESSION_MAX_S + 60)
            for mat in mats:
                engine = self.hub.devices[mat.mac].engine
                engine.ignore_between(int(wall), int(wall) + SESSION_MAX_S + 60)
                # Data from before the session may still arrive; it must not put anyone in the empty bed.
                engine.live_cutoff = max(engine.live_cutoff, int(wall))
                mat.sub_id = self.hub.subscribe_calibration(
                    mat.mac, self._frame_callback(session, mat), rate_hz=RATE_HZ
                )
            self._mark_alive(session, now)
            self.hub._schedule_save()
        except Exception:
            self._finish(session, "error", ("internal", "The calibration could not start."))
            raise
        if self.auto_tick:
            self._loop_task = asyncio.get_running_loop().create_task(self._run(session))
        self._changed()
        return self.state(starter)

    async def action(
        self,
        action: str,
        mac: str | None = None,
        *,
        session_id: str | None = None,
        rev: int | None = None,
        value: str | None = None,
    ) -> dict[str, Any]:
        """A button on the card; returns the state after it."""
        async with self._lock:
            if action == "apply":
                await self._note_old(session_id, rev)
            if action == "reset":
                if self._session is not None and self._session.phase in RUNNING_PHASES:
                    raise CalibrationError("already_running", "Finish or cancel the running calibration first.")
                await self._reset(mac)
                return self.state(mac)
            return self._button(action, session_id, rev, value)

    def _button(self, action: str, session_id: str | None, rev: int | None, value: str | None) -> dict[str, Any]:
        session = self._session
        if session is None:
            raise CalibrationError("not_found", "No calibration is running.")
        if action in _GUARDED_ACTIONS:
            self._sync_rev(session)
            if session_id != session.session_id or rev != session.rev:
                raise CalibrationError("stale", "The calibration moved on. Look at the screen again.")
        phase = session.phase
        applying = session.apply is not None and session.apply["state"] != "failed"
        ending = phase == "checking" and session.plan_index >= len(session.plan)
        if action == "cancel" and applying:
            if session.apply["state"] == "sending":
                self._restore(session, self.clock())
            session.apply["then"] = "cancel"
        elif action == "cancel" and phase in RUNNING_PHASES:
            self._finish(session, "cancelled")
        elif action == "discard" and phase == "result" and not applying:
            self._finish(session, "cancelled")
        elif action == "discard" and phase in TERMINAL_PHASES:
            self._session = None
        elif action == "begin" and phase == "ready":
            self._start_step(session, 0)
        elif action == "redo" and phase in _STEP_PHASES:
            self._start_step(session, session.index)
        elif action == "redo" and phase == "checking" and not ending:
            session.plan_since = self.clock()
            session.left_at = None
        elif action == "skip" and phase in _STEP_PHASES:
            if session.steps[session.index].id in MANDATORY_STEPS:
                raise CalibrationError("not_skippable", "This position is needed. Do it again or cancel.")
            self._skip_step(session)
        elif action == "skip" and phase == "checking" and not ending:
            self._skip_check(session)
        elif action == "finish" and ending and value == "stay":
            self._finish(session, "done")
        elif action == "finish" and ending and value == "out":
            session.chosen = "out"
        elif action == "apply" and self._can_apply(session):
            if self.clock() - session.started > SESSION_MAX_S - APPLY_LEAD_S:
                raise CalibrationError("too_late", "Too little time is left to send the settings. Calibrate again.")
            self._apply(session)
        else:
            raise CalibrationError("not_found", "That is not possible right now.")
        self._changed()
        return self.state(session.starter)

    def _can_apply(self, s: _Session) -> bool:
        applying = s.apply is not None and s.apply["state"] != "failed"
        return s.phase == "result" and not applying and bool(s.result and s.result["accepted"])

    async def _note_old(self, session_id: str | None, rev: int | None) -> None:
        """Before the first settings packet: have what every mat holds now on disk."""
        s = self._session
        if s is None or self.data_dir is None or not self._can_apply(s):
            return
        self._sync_rev(s)
        if session_id != s.session_id or rev != s.rev:
            return  # `_button` answers
        self._hold_old(s)
        try:
            await self._write_note(s, self._old_of_targets(s))
        except OSError as err:
            raise CalibrationError("storage", "Could not save the current settings, so nothing was sent.") from err

    def _hold_old(self, s: _Session) -> None:
        for mac, fit in s.limits.items():
            if fit["limits"] is None or mac in s.old:
                continue  # a retry still goes back to what the mat held before the first try
            frame = s.mat(mac).frame or {}
            held = {
                "dp": int(frame.get("dp_enter_min") or 0),
                "pf": int(frame.get("p_forest_enter") or 0),
                "exit": int(frame.get("exit_empty_ticks") or 0),
                "ratio": int(frame.get("partner_ratio") or 0),
                "weight": int(frame.get("partner_weight") or 0),
                "cal": bool(frame.get("cal_enabled")),
            }
            s.old[mac] = (held, dict(self.hub.devices[mac].calibration_profile))

    def _old_of_targets(self, s: _Session) -> dict[str, dict[str, Any]]:
        return {mac: {"held": held, "profile": profile} for mac, (held, profile) in s.old.items()}

    # -- session loop ------------------------------------------------------

    async def _run(self, session: _Session) -> None:
        try:
            while self._session is session:
                await asyncio.sleep(TICK_S)
                self.tick()
        finally:
            # Whatever stops the loop, the bed must not stay held. An unload ends the session itself.
            if not self._stopping and self._session is session and session.phase in RUNNING_PHASES:
                self._finish(session, "error", ("internal", "The calibration stopped. Nothing was changed."))

    def tick(self) -> None:
        """Advance the session; called every TICK_S."""
        session = self._session
        if session is None:
            return
        now = self.clock()
        if session.phase in TERMINAL_PHASES:
            if session.ended is not None and now - session.ended >= KEEP_DONE_S:
                self._session = None
                self._changed()
            return
        dt, session.last_tick = now - session.last_tick, now
        try:
            self._advance(session, now, dt)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Bed calibration failed")
            self._abort(session, ("internal", "The calibration stopped. Nothing was changed."))
        self._changed()

    def _advance(self, s: _Session, now: float, dt: float) -> None:
        if now - s.alive_at >= ALIVE_S:
            self._mark_alive(s, now)
        if s.phase == "result" and s.apply is not None and s.apply["then"]:
            self._await_echo(s, now)  # putting the old settings back before the session ends
            return
        if now - s.started >= SESSION_MAX_S:
            if s.phase == "checking":
                for entry in s.check:
                    if entry["state"] == "waiting":
                        entry["state"] = "failed"
                self._finish(s, "done")
            elif s.apply is not None:
                self._abort(s, ("timeout", "The calibration took too long and ended."))
            else:
                self._finish(s, "error", ("timeout", "The calibration took too long and ended. Nothing was changed."))
            return
        if now - s.renewed >= RENEW_EVERY_S:
            s.renewed = now
            for mat in s.mats:
                if mat.sub_id is not None:
                    self.hub.set_calibration_rate(mat.mac, mat.sub_id, RATE_HZ)
        if s.phase == "connecting":
            self._connecting(s, now)
        elif s.phase == "ready":
            self._track_empty(s, now)
        elif s.phase == "move":
            self._move(s, now, dt)
        elif s.phase == "hold":
            self._hold(s, now, dt)
        elif s.phase == "result" and s.apply is not None:
            self._await_echo(s, now)
        elif s.phase == "checking":
            self._checking(s, now)

    def _abort(self, s: _Session, error: tuple[str, str]) -> None:
        """End on a fault; settings still being sent are put back first."""
        if s.apply is not None and s.apply["state"] != "failed" and not s.apply["then"]:
            try:
                s.apply["then"] = error
                if s.apply["state"] == "sending":
                    self._restore(s, self.clock())
                return
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Could not put the old settings back")
        self._finish(s, "error", error)

    def _frame_callback(self, session: _Session, mat: _Mat) -> Callable[[dict[str, Any]], None]:
        def on_frame(frame: dict[str, Any]) -> None:
            if self._session is not session or session.phase not in RUNNING_PHASES:
                return
            now = self.clock()
            if mat.frame and frame.get("uptime_ms", 0) + RESTART_SLACK_MS < mat.frame.get("uptime_ms", 0):
                mat.restarted = True
            mat.frame = frame
            mat.rx = now
            if mat.first_rx is None:
                mat.first_rx = now
                mat.young = frame.get("uptime_ms", 0) < YOUNG_UPTIME_MS
            p_dc = int(frame["p_dc"])
            mat.recent.append((now, p_dc))
            while mat.recent and now - mat.recent[0][0] > RECENT_S:
                mat.recent.popleft()
            if session.phase in _RECORDING_PHASES:
                t = round(now - session.started, 2)
                mat.pressure.append([t, p_dc])
                values = signal_values(frame)
                if not mat.signals or mat.signals[-1][1:] != values:
                    mat.signals.append([t, *values])

        return on_frame

    def _lost(self, mat: _Mat, now: float) -> float:
        """Seconds since the mat's last frame."""
        return now - (mat.rx if mat.rx is not None else 0.0)

    def _track_empty(self, s: _Session, now: float) -> None:
        for mat in s.mats:
            level = mat.level(now, 3.0)
            if level is not None and (mat.empty is None or level < mat.empty):
                mat.empty = level

    def _connecting(self, s: _Session, now: float) -> None:
        self._track_empty(s, now)
        if all(
            m.first_rx is not None and now - m.first_rx >= CONNECT_SETTLE_S and self._lost(m, now) < LINK_STALE_S
            for m in s.mats
        ):
            busy = [m.name for m in s.mats if m.frame and m.frame.get("in_bed")]
            if busy:
                self._finish(s, "error", ("bed_occupied", f"Someone is on {busy[0]}'s mat. Get out of bed first."))
            else:
                s.phase = "ready"
        elif now - s.started >= CONNECT_TIMEOUT_S:
            names = " and ".join(f"{m.name}'s mat" for m in s.mats if m.first_rx is None) or "the mats"
            self._finish(s, "error", ("mat_offline", f"Could not reach {names}. Check it has power and Wi-Fi."))

    # -- steps -------------------------------------------------------------

    def _start_step(self, s: _Session, index: int) -> None:
        now = self.clock()
        s.index = index
        step = s.steps[index]
        step.state = "active"
        s.windows = [w for w in s.windows if w["id"] != step.id]
        s.phase = "move"
        s.move_start = round(now - s.started, 2)
        s.move_elapsed = s.hold_elapsed = 0.0
        s.good = []
        s.moved = False
        s.bad_since = None
        s.quality = "waiting"
        s.hint = ""

    def _position(self, s: _Session, now: float) -> str:
        """Why the current step's position is not there yet; "" when it is."""
        step = s.steps[s.index]
        for mat in s.mats:
            weight = mat.weight(now)
            if weight is None:
                return f"Waiting for {mat.name}'s mat."
            if mat.mac in step.in_bed:
                if weight < PRESENT:
                    return f"We do not feel {mat.name} yet. Lie flat on your side of the mat."
            elif mat.mac in step.leavers:
                if weight >= max(PRESENT, (0.6 if step.in_bed else 0.15) * mat.prev_weight):
                    return f"We still feel {mat.name}. Get fully out of bed."
            elif not step.in_bed and weight >= max(PRESENT, 0.15 * mat.prev_weight):
                return f"We still feel someone on {mat.name}'s mat. Get out of bed."
        return ""

    def _move(self, s: _Session, now: float, dt: float) -> None:
        if any(self._lost(m, now) >= LINK_LOST_S for m in s.mats):
            self._fail_step(s, "The mat stopped answering. Check it has power and try again.")
            return
        lost = [m.name for m in s.mats if self._lost(m, now) >= LINK_STALE_S]
        if lost:
            s.quality, s.hint = "poor", f"Waiting for {lost[0]}'s mat."
            return
        s.move_elapsed += dt
        hint = self._position(s, now)
        for mat in s.mats:
            weight = mat.weight(now)
            if weight is not None and abs(weight - mat.prev_weight) > MOVED_BY:
                s.moved = True
        step = s.steps[s.index]
        previous = s.steps[s.index - 1].in_bed if s.index else frozenset()
        unseen = bool(step.in_bed) and step.in_bed == previous and not s.moved and s.move_elapsed < MOVE_UNSEEN_S
        steady = all(m.steady(now) for m in s.mats)
        if not hint and steady and s.move_elapsed >= MOVE_MIN_S and not unseen:
            s.phase = "hold"
            s.hold_start = round(now - s.started, 2)
            s.hold_since = now
            s.quality, s.hint = "good", ""
        elif s.move_elapsed >= MOVE_MAX_S:
            self._fail_step(s, hint or "Hold still for a few seconds.")
        else:
            s.quality = "waiting" if hint else "good"
            s.hint = hint

    def _hold(self, s: _Session, now: float, dt: float) -> None:
        if any(self._lost(m, now) >= LINK_LOST_S for m in s.mats):
            self._fail_step(s, "The mat stopped answering. Check it has power and try again.")
            return
        lost = [m.name for m in s.mats if self._lost(m, now) >= LINK_STALE_S]
        if lost:
            s.quality, s.hint = "poor", f"Waiting for {lost[0]}'s mat."
            return
        hint = self._position(s, now)
        if hint:
            s.bad_since = now if s.bad_since is None else s.bad_since
            if now - s.bad_since >= VIOLATION_S:
                self._fail_step(s, hint)
                return
        else:
            s.bad_since = None
        steady = all(m.steady(now) for m in s.mats)
        s.quality = "good" if steady and not hint else "poor"
        s.hint = hint or ("" if steady else "Hold still.")
        if s.quality == "good":
            s.hold_elapsed += dt
            end = round(now - s.started, 2)
            start = round(end - dt, 2)
            if s.good and start <= s.good[-1][1]:
                s.good[-1][1] = end
            else:
                s.good.append([start, end])
        if s.hold_elapsed >= HOLD_S:
            self._finish_step(s, now)
        elif now - s.hold_since >= HOLD_MAX_S:
            self._fail_step(s, "We could not get a steady reading. Hold still and try again.")

    def _fail_step(self, s: _Session, hint: str) -> None:
        s.phase = "failed_step"
        s.steps[s.index].state = "failed"
        s.quality, s.hint = "poor", hint

    def _finish_step(self, s: _Session, now: float) -> None:
        step = s.steps[s.index]
        held = {"good": s.good}
        for mat in s.mats:
            if mat.mac in step.in_bed and sum(usable(held, row[0]) for row in mat.signals) < MIN_SIGNAL_SETS:
                self._fail_step(s, f"Not enough readings from {mat.name}'s mat. Try this position again.")
                return
        step.state = "done"
        window = {
            "id": step.id,
            "in": sorted(step.in_bed),
            "leavers": sorted(step.leavers),
            "move_start": s.move_start,
            "start": s.hold_start,
            "end": round(now - s.started, 2),
            "good": s.good,
        }
        s.windows.append(window)
        for mat in s.mats:
            values = [p for t, p in mat.pressure if usable(window, t)]
            if not values:
                continue
            if step.id == "empty":
                mat.empty = median(values)
            if mat.empty is not None:
                mat.prev_weight = median(values) - mat.empty
        self._next_step(s)

    def _skip_step(self, s: _Session) -> None:
        s.steps[s.index].state = "skipped"
        s.windows = [w for w in s.windows if w["id"] != s.steps[s.index].id]
        self._next_step(s)

    def _next_step(self, s: _Session) -> None:
        if s.index + 1 < len(s.steps):
            self._start_step(s, s.index + 1)
            return
        s.phase = "analysing"
        s.task = asyncio.get_running_loop().create_task(self._analyse(s))

    # -- analysis ----------------------------------------------------------

    def _recording(self, s: _Session) -> dict[str, Any]:
        return {
            "part": s.part,
            "placement": s.placement,
            "recorded_at": s.started_wall,
            "session_id": s.session_id,
            "mats": {
                m.mac: {"empty": m.empty, "pressure": m.pressure, "signals": m.signals} for m in s.mats
            },
            "windows": s.windows,
        }

    async def _analyse(self, s: _Session) -> None:
        try:
            record = self._recording(s)
            async with self._files:
                await self.hub._run_blocking(self._save_raw, record)
            s.raw_saved = True
            if not any(w["in"] for w in s.windows):
                self._finish(s, "error", ("nothing_recorded", "No position was recorded. Try again."))
                return
            key, macs = _bed_key(s.bed_id), [m.mac for m in s.mats]
            bed = await self._store_part(s, key, record)
            if bed is None:
                return
            if not _complete(bed, macs):
                self._finish(s, "done")
                return
            settings = {m.mac: self._settings(m) for m in s.mats}
            nights = {mac: _night_minutes(self.hub.devices[mac]) for mac in macs}
            rows = {}
            for mac in macs:
                stored = await self.hub.async_query_debug_streams(mac, section="PRESENCE")
                rows[mac] = _presence_rows(stored)
            result, limits = await self.hub._run_blocking(
                analyse, bed, [(m.mac, m.name) for m in s.mats], settings, nights, rows
            )
            if self._session is not s or s.phase != "analysing":
                return
            s.result, s.limits, s.phase = result, limits, "result"
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Bed calibration analysis failed")
            if self._session is s:
                self._finish(
                    s, "error", ("analysis_failed", "We could not work out your settings. Nothing was changed.")
                )
        self._changed()

    def _settings(self, mat: _Mat) -> PresenceSettings:
        frame = mat.frame or {}
        dev = self.hub.devices[mat.mac]
        anchor = int(frame.get("base_p") or 0) if frame.get("cal_anchor_active") else 0
        return PresenceSettings(
            sensitive=bool(dev.hardware_settings.get("sensitive_presence")),
            dp_enter_min=int(frame.get("dp_enter_min") or 0),
            p_forest_enter=int(frame.get("p_forest_enter") or 0),
            exit_empty_ticks=int(frame.get("exit_empty_ticks") or 0),
            cal_enabled=bool(frame.get("cal_enabled")),
            ratio=int(frame.get("partner_ratio") or 0),
            weight=int(frame.get("partner_weight") or 0),
            cal_anchor=anchor,
            hour_ends=firmware_at_least(dev.firmware_version, HOUR_ENDS_STAY_MIN_FIRMWARE),
            air_is_nobody=firmware_at_least(dev.firmware_version, AIR_IS_NOBODY_MIN_FIRMWARE),
        )

    # -- apply and check ---------------------------------------------------

    def _apply(self, s: _Session) -> None:
        s.error = None
        now = self.clock()
        targets = {}
        self._hold_old(s)
        s.unrestored = self._old_of_targets(s)
        for mac, fit in s.limits.items():
            if fit["limits"] is None:
                continue
            ratio, weight, entry = fit["limits"]
            frame = s.mat(mac).frame or {}
            dev = self.hub.devices[mac]
            new = {
                "ratio": ratio,
                "weight": weight,
                "dp": entry,
                "pf": int(frame.get("p_forest_enter") or 0),
                "exit": int(frame.get("exit_empty_ticks") or 0),
                "cal": True,
            }
            targets[mac] = {"new": new, "want": new, "first": None, "sent": 0.0, "done": False}
            # From here the mat may hold these limits, whatever happens to the echo.
            profile = {k: v for k, v in dev.calibration_profile.items() if k != "limits_cleared"}
            dev.calibration_profile = profile | _limit_fields(new)
        self.hub._schedule_save()
        s.apply = {"state": "sending", "since": now, "targets": targets, "then": None, "mats": []}
        self._await_echo(s, now)

    def _send(self, mac: str, op: int, **limits: int) -> None:
        self.hub._send_udp_control(mac, op=op, rate_hz=RATE_HZ, ttl_s=12, **limits)

    def _await_echo(self, s: _Session, now: float) -> None:
        """Send settings until every mat echoes them and has written them to flash.

        The new ones first; if a mat does not take them, the old ones go back to every mat. A mat
        saves on its next tick, and every SET marks it unsaved again, so once the echo is right the
        hub only waits.
        """
        apply = s.apply
        if apply is None or apply["state"] == "failed":
            return
        for mac, target in apply["targets"].items():
            if target["done"]:
                continue
            mat, want = s.mat(mac), target["want"]
            frame = mat.frame or {}
            echoed = _echoes(frame, want)
            first = target["first"]
            if echoed and first is not None and mat.rx is not None and mat.rx > first and not frame.get("nv_dirty"):
                target["done"] = True
            elif first is None or (not echoed and now - target["sent"] >= APPLY_RETRY_S):
                target["first"] = now if first is None else first
                target["sent"] = now
                self._send(
                    mac,
                    OP_SET_CALIB,
                    dp_enter_min=want["dp"],
                    p_forest_enter=want["pf"],
                    exit_empty_ticks=want["exit"],
                    calib_flags=1 if want["cal"] else 0,
                    ratio=want["ratio"],
                    weight=want["weight"],
                )
        done = all(t["done"] for t in apply["targets"].values())
        if apply["state"] == "sending":
            if done:
                s.apply, s.applied = None, True
                for mac in s.unrestored:
                    self._store_profile(s, mac)
                self._background(self._commit_applied(s))
                self._start_check(s)
            elif now - apply["since"] >= APPLY_TIMEOUT_S:
                self._restore(s, now)
        elif done or now - apply["since"] >= APPLY_TIMEOUT_S:
            self._apply_failed(s, now)

    def _restore(self, s: _Session, now: float) -> None:
        """Put every mat back to what it held before `apply`."""
        s.apply["state"], s.apply["since"] = "restoring", now
        for mac, target in s.apply["targets"].items():
            target.update(want=s.old[mac][0], first=None, done=False)
        self._await_echo(s, now)

    def _apply_report(self, s: _Session) -> list[dict[str, str]]:
        texts = {
            "new": "{}'s mat has the new settings.",
            "old": "{}'s mat has its old settings.",
            "unknown": "We could not confirm which settings {}'s mat has.",
        }
        report = []
        for mac, target in s.apply["targets"].items():
            mat = s.mat(mac)
            confirmed = "new" if s.apply["state"] == "sending" else "old"
            if target["done"]:
                settings = confirmed
            elif (
                s.apply["state"] == "restoring"
                and mat.rx is not None
                and self._lost(mat, self.clock()) < LINK_STALE_S
                and _echoes(mat.frame or {}, target["new"])
            ):
                settings = "new"
            else:
                settings = "unknown"
            report.append({"mac": mac, "name": mat.name, "settings": settings, "text": texts[settings].format(mat.name)})
        return report

    def _apply_failed(self, s: _Session, now: float) -> None:
        report = self._apply_report(s)
        for entry in report:
            if entry["settings"] == "old":
                s.unrestored.pop(entry["mac"], None)
                self.hub.devices[entry["mac"]].calibration_profile = dict(s.old[entry["mac"]][1])
                self.hub._notify_update(entry["mac"])
        self.hub._schedule_save()
        if all(entry["settings"] == "old" for entry in report):
            error = ("apply_failed", "A mat did not take the new settings. Your old settings are back.")
        else:
            error = ("apply_partial", " ".join(entry["text"] for entry in report) + " Try again.")
        then = s.apply["then"]
        s.apply = {"state": "failed", "mats": report, "then": None}
        s.error = {"code": error[0], "message": error[1]}
        if then == "cancel":
            self._finish(s, "cancelled", None if error[0] == "apply_failed" else error)
        elif then:
            self._finish(s, "error", then if error[0] == "apply_failed" else error)
        else:
            self._mark_alive(s, now)

    def _store_profile(self, s: _Session, mac: str) -> None:
        """The mat holds what this session worked out for it: remember when and how."""
        dev = self.hub.devices[mac]
        lying = (s.limits.get(mac) or {}).get("lying")
        stale = ("needs_recalibration", "pending_off", "limits_lost", "resets_left", "restore")
        profile = {k: v for k, v in dev.calibration_profile.items() if k not in stale}
        profile.pop("urgent", None)
        profile.update(
            calibrated_lying_mmhg=None if lying is None else round(lying / 100, 2),
            calibrated_at=self.wall(),
            placement=s.placement,
        )
        dev.calibration_profile = profile
        self.hub._schedule_save()
        self.hub._notify_update(mac)

    def _start_check(self, s: _Session) -> None:
        macs = [m.mac for m in s.mats]
        if len(macs) == 1:
            s.plan = [("in", macs), ("out", macs)]
        else:
            a, b = macs
            s.plan = [("in", macs), ("out", [a]), ("in", [a]), ("out", [b])]
        s.check = [{"mac": m.mac, "name": m.name, "seconds": None, "state": "waiting"} for m in s.mats]
        s.plan_index, s.plan_since, s.left_at = 0, self.clock(), None
        # A mat that restarted leaves the partner rule off until it has been empty for a while.
        s.wait_empty = any(
            (m.restarted or m.young) and (limits := (s.limits.get(m.mac) or {}).get("limits")) and limits[0]
            for m in s.mats
        )
        s.chosen = None
        s.empty_since = None
        s.phase = "checking"

    def _check_entry(self, s: _Session, mac: str) -> dict[str, Any]:
        return next(e for e in s.check if e["mac"] == mac)

    def _checking(self, s: _Session, now: float) -> None:
        if s.wait_empty:
            if any((weight := m.weight(now)) is None or weight >= PRESENT for m in s.mats):
                s.empty_since = None
            elif s.empty_since is None:
                s.empty_since = now
            elif now - s.empty_since >= CHECK_EMPTY_S:
                s.wait_empty, s.plan_since = False, now
            return
        if s.plan_index >= len(s.plan):
            empty = all(
                not (m.frame or {}).get("in_bed") and (weight := m.weight(now)) is not None and weight < PRESENT
                for m in s.mats
            )
            if (s.chosen == "out" and empty) or now - s.plan_since >= CHECK_END_S:
                self._finish(s, "done")
            return
        kind, who = s.plan[s.plan_index]
        elapsed = now - s.plan_since
        if kind == "in":
            waiting = [
                m
                for m in (s.mat(mac) for mac in who)
                if not (m.frame and m.frame.get("in_bed") and (m.weight(now) or 0) >= PRESENT)
            ]
            if waiting and elapsed < CHECK_WAIT_S:
                return
            for mat in s.mats:
                if mat.mac in who:
                    s.in_weight[mat.mac] = mat.weight(now) or 0.0
            for mat in waiting:
                entry = self._check_entry(s, mat.mac)
                if entry["state"] == "waiting":
                    entry["state"] = "failed"
            self._next_check(s)
            return
        mat = s.mat(who[0])
        weight = mat.weight(now)
        if s.left_at is None:
            if weight is not None and weight < 0.6 * s.in_weight.get(mat.mac, 0.0):
                s.left_at = now
            elif elapsed >= CHECK_WAIT_S:
                self._check_entry(s, mat.mac)["state"] = "failed"
                self._next_check(s)
            return
        entry = self._check_entry(s, mat.mac)
        seconds = now - s.left_at
        if mat.frame and not mat.frame.get("in_bed"):
            entry["seconds"] = round(seconds, 1)
            entry["state"] = "passed" if seconds <= EXIT_PASS_S else "failed"
            self._next_check(s)
        elif seconds >= CHECK_EXIT_MAX_S:
            entry["state"] = "failed"
            self._next_check(s)

    def _skip_check(self, s: _Session) -> None:
        now = self.clock()
        if s.wait_empty:
            s.wait_empty, s.plan_since = False, now
            return
        kind, who = s.plan[s.plan_index]
        for mac in who:
            if kind == "in":
                s.in_weight[mac] = s.mat(mac).weight(now) or 0.0
            elif self._check_entry(s, mac)["state"] == "waiting":
                self._check_entry(s, mac)["state"] = "failed"
        self._next_check(s)

    def _next_check(self, s: _Session) -> None:
        s.plan_index += 1
        s.plan_since, s.left_at = self.clock(), None
        # A mat that never noticed its sleeper getting in cannot be asked to notice them leaving.
        while s.plan_index < len(s.plan):
            kind, who = s.plan[s.plan_index]
            if kind == "out" and self._check_entry(s, who[0])["state"] == "failed":
                s.plan_index += 1
            else:
                return
        # Every exit is timed: the card now asks whether the bed stays empty.

    # -- ending ------------------------------------------------------------

    def _finish(self, s: _Session, phase: str, error: tuple[str, str] | None = None) -> None:
        """End the session: stop the streams, release the bed and keep the raw ticks.

        A mat not confirmed to hold either the new or its old settings gets the old ones back at a
        check-in with the bed empty.
        """
        if s.phase in TERMINAL_PHASES:
            return
        s.phase = phase
        s.error = None if error is None else {"code": error[0], "message": error[1]}
        s.ended = self.clock()
        if s.apply is not None and s.apply["state"] != "failed":
            s.apply = None
        restore = {} if s.applied else s.unrestored
        for mac, saved in restore.items():
            self._pend_restore(mac, saved)
        macs = [m.mac for m in s.mats]
        for mat in s.mats:
            if mat.sub_id is not None:
                try:
                    self.hub.unsubscribe_calibration(mat.mac, mat.sub_id)
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Could not stop the live stream")
                mat.sub_id = None
        wall = int(self.wall())
        for mac in macs:
            try:
                self.hub.devices[mac].engine.ignore_between(int(s.started_wall), wall)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Could not close the calibration window")
        try:
            self.hub.end_presence_hold(macs, int(s.started_wall), wall + 1)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not update presence after the calibration")
        self._background(self._close_note(self._note(s, wall, restore)))
        if not self._stopping:
            for mac in restore:
                self._deliver_pending(self.hub.devices[mac])
        if self.data_dir is not None:
            if not s.raw_saved and s.windows:
                s.raw_saved = True
                self._background(self._file_job(self._save_raw, self._recording(s)))
        self._changed()

    def _background(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            _LOGGER.warning("A bed calibration file could not be written")

    async def _file_job(self, fn: Callable[..., Any], *args: Any) -> None:
        async with self._files:
            await self.hub._run_blocking(fn, *args)

    def _pend_restore(self, mac: str, saved: Mapping[str, Any]) -> None:
        if (dev := self.hub.devices.get(mac)) is None:
            return
        dev.calibration_profile = {
            **dev.calibration_profile,
            "pending_off": "restore",
            "restore": dict(saved),
            "resets_left": HEAL_CHECKINS,
            "urgent": False,
        }
        self.hub._notify_update(mac)

    def _note(self, s: _Session, alive: int, restore: Mapping[str, Any]) -> dict[str, Any]:
        """What a restart needs: the window to close and settings not yet known to be right."""
        return {
            "macs": [m.mac for m in s.mats],
            "started": int(s.started_wall),
            "alive": alive,
            "restore": dict(restore),
        }

    async def _write_note(self, s: _Session, restore: Mapping[str, Any] | None = None) -> None:
        async with self._files:
            if self._session is s and s.phase in RUNNING_PHASES:
                # Read here, not when the write was asked for: a queued write must not undo a newer one.
                await self._store_note(self._note(s, int(self.wall()), s.unrestored if restore is None else restore))

    async def _store_note(self, note: Mapping[str, Any]) -> None:
        await self.hub._run_blocking(_atomic_write_bytes, self._active_path(), json.dumps(note).encode())

    async def _close_note(self, note: Mapping[str, Any]) -> None:
        """Drop the recovery note only once the closed window and pending settings are saved."""
        async with self._files:
            if self.data_dir is not None:
                await self._store_note(note)
            if await self.hub.async_save_storage() and self.data_dir is not None:
                await self.hub._run_blocking(self._active_path().unlink, True)

    async def _commit_applied(self, s: _Session) -> None:
        """The old settings are forgotten once the new profiles are saved."""
        async with self._files:
            if await self.hub.async_save_storage():
                s.unrestored = {}
        if self.data_dir is not None:
            await self._write_note(s)

    def _mark_alive(self, s: _Session, now: float) -> None:
        """Note on disk which bed a session holds and that the hub still runs."""
        s.alive_at = now
        if self.data_dir is None:
            return
        self._background(self._write_note(s))

    # -- storage (the file helpers run in the executor) --------------------

    def _active_path(self) -> Path:
        return self.data_dir / "active.json"

    def _take_active(self) -> dict[str, Any] | None:
        """The note of a session the last run never ended or saved."""
        path = self._active_path()
        try:
            note = json.loads(path.read_bytes())
            return {
                "macs": list(note["macs"]),
                "started": int(note["started"]),
                "alive": int(note["alive"]),
                "restore": dict(note["restore"]),
            }
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            _LOGGER.warning("Ignoring an unreadable note of an interrupted bed calibration")
        path.unlink(missing_ok=True)
        return None

    def _save_raw(self, record: Mapping[str, Any]) -> None:
        if self.data_dir is None:
            return
        blob, _ = encode_envelope_gz(dict(record))
        _atomic_write_bytes(self.data_dir / f"{record['session_id']}.json.gz", blob)
        raw = sorted(
            (p for p in self.data_dir.glob("*.json.gz") if not p.name.startswith("parts_")),
            key=lambda p: (p.stat().st_mtime, p.name),
            reverse=True,
        )
        for path in raw[RAW_SESSIONS_KEEP:]:
            path.unlink(missing_ok=True)

    def _load_parts(self) -> dict[str, dict[str, Any]]:
        beds: dict[str, dict[str, Any]] = {}
        for path in self.data_dir.glob("parts_*.json.gz") if self.data_dir else ():
            try:
                payload, _ = decode_envelope_gz(path.read_bytes())
            except (OSError, ValueError, EOFError):
                # Neither the name nor the error: both can carry a mat's address into a report.
                _LOGGER.warning("Ignoring an unreadable calibration part")
                continue
            beds[path.name.removeprefix("parts_").removesuffix(".json.gz")] = payload
        return beds

    async def _store_part(self, s: _Session, key: str, record: Mapping[str, Any]) -> dict[str, Any] | None:
        """Keep a finished part with the bed's others of the same placement and age.

        It counts only once written, and only while its session still waits for the result.
        """
        placement = record["placement"]
        oldest = self.wall() - PART_MAX_AGE_S

        def usable(rec: Mapping[str, Any] | None) -> bool:
            return rec is not None and rec["placement"] == placement and rec["recorded_at"] >= oldest

        def owned() -> bool:
            return self._session is s and s.phase == "analysing"

        async with self._files:
            if not owned():
                return None
            previous = self._beds.get(key)
            stored = previous or {"solo": {}, "together": None}
            bed = {
                "placement": placement,
                "solo": {m: r for m, r in stored["solo"].items() if usable(r)},
                "together": stored["together"] if usable(stored["together"]) else None,
            }
            if s.part == "solo":
                bed["solo"][s.starter] = record
            else:
                bed["together"] = record
            if self.data_dir is not None:
                await self.hub._run_blocking(self._write_parts, key, bed)
                if not owned():
                    await self.hub._run_blocking(self._write_parts, key, previous)
                    return None
            self._beds[key] = bed
            return bed

    def _write_parts(self, key: str, bed: Mapping[str, Any] | None) -> None:
        path = self.data_dir / f"parts_{key}.json.gz"
        if bed is None:
            path.unlink(missing_ok=True)
            return
        blob, _ = encode_envelope_gz(dict(bed))
        _atomic_write_bytes(path, blob)

    def parts_done(self, key: str, macs: Sequence[str], placement: str | None = None) -> dict[str, Any]:
        bed = self._beds.get(key)
        oldest = self.wall() - PART_MAX_AGE_S

        def fresh(rec: Mapping[str, Any] | None) -> bool:
            return rec is not None and rec["recorded_at"] >= oldest and placement in (None, rec["placement"])

        if bed is None:
            return {"solo": [], "together": False}
        return {
            "solo": [m for m in macs if fresh(bed["solo"].get(m))],
            "together": fresh(bed["together"]),
        }

    # -- limits to switch off ----------------------------------------------

    def after_upload(self, mac: str) -> None:
        """A check-in brought rows or events: look at the guards, at most once a minute per mat."""
        now = self.clock()
        if now - self._checked.get(mac, float("-inf")) >= CHECKIN_EVERY_S:
            self._checked[mac] = now
            self.on_checkin(mac)

    def on_checkin(self, mac: str) -> None:
        """Notice limits that no longer fit and deliver ones still to switch off."""
        dev = self.hub.devices.get(mac)
        if dev is None or dev.model != MODEL_WSM02 or self.running(mac):
            return
        profile = dev.calibration_profile
        version = dev.firmware_version or 0
        if profile.get("limits_lost") and firmware_at_least(version, PARTNER_RULE_MIN_FIRMWARE):
            profile = {k: v for k, v in profile.items() if k != "limits_lost"}
            profile = dev.calibration_profile = {**profile, "needs_recalibration": _lost_reason(dev)}
            self.hub._schedule_save()
            self.hub._notify_update(mac)
            self._changed()
        elif 0 < version < PARTNER_RULE_MIN_FIRMWARE and _holds_partner_limits(profile):
            self._drop_limits(dev, f"runs firmware {version}, which cannot keep its partner limits")
            profile = dev.calibration_profile
        if not profile.get("needs_recalibration") and profile.get("pending_off") != "restore":
            urgent = False
            reason = self._unseen_sleeper_reason(dev) if profile.get("partner_ratio") else None
            if reason:
                urgent = True
            else:
                lying = profile.get("calibrated_lying_mmhg")
                since = profile.get("calibrated_at")
                if lying and since and (profile.get("partner_ratio") or profile.get("dp_enter_min")):
                    reason = recalibration_reason(
                        _night_minutes(dev), lying * 100, since, self.wall(), _person(dev)
                    )
            if reason:
                dev.calibration_profile = {
                    **profile,
                    "needs_recalibration": reason,
                    "pending_off": "limits",
                    "resets_left": HEAL_CHECKINS,
                    "urgent": urgent,
                }
                self.hub._schedule_save()
                self.hub._notify_update(mac)
                self._changed()
        self._deliver_pending(dev)

    def _deliver_pending(self, dev: Any) -> None:
        """Start sending a switch-off or reset the mat has not confirmed yet.

        Three check-ins try, each with the bed empty on both sides; after that the flag stays. Only
        the live guard's switch-off may reach a mat that says it is empty while someone lies on it,
        and only for a short attempt.
        """
        profile = dev.calibration_profile
        if not profile.get("pending_off") or dev.mac in self._offs or self.running(dev.mac):
            return
        left = profile.get("resets_left", HEAL_CHECKINS)
        urgent = bool(profile.get("urgent")) and dev.engine.mat_in_bed is False
        empty = self.hub.bed_occupied_blocker(dev.mac) is None
        if left <= 0 or not (empty or urgent):
            return
        dev.calibration_profile = {**profile, "resets_left": left - 1}
        self.hub._schedule_save()
        self._switch_off(dev.mac, urgent=urgent and not empty)

    def rearm(self, mac: str) -> None:
        """A new request from a person (an update staged again): three more check-ins may try."""
        dev = self.hub.devices.get(mac)
        if dev is not None and dev.calibration_profile.get("pending_off"):
            dev.calibration_profile = {**dev.calibration_profile, "resets_left": HEAL_CHECKINS}

    def _drop_limits(self, dev: Any, cause: str) -> None:
        """Forget partner limits older firmware cannot keep, and have the mat's calibration reset."""
        _LOGGER.warning("mat=%s %s; resetting its calibration, the bed needs calibrating again", dev.mac, cause)
        lost = ("partner_ratio", "partner_weight_mmhg", "partner_entry_mmhg", "limits_cleared", "urgent", "restore")
        profile = {k: v for k, v in dev.calibration_profile.items() if k not in lost}
        profile.update(
            cal_enabled=False,
            dp_enter_min=0,
            dp_enter_min_mmhg=None,
            pending_off="reset",
            resets_left=HEAL_CHECKINS,
        )
        if firmware_at_least(dev.firmware_version, PARTNER_RULE_MIN_FIRMWARE):
            profile["needs_recalibration"] = _lost_reason(dev)
        else:
            profile["limits_lost"] = True
        dev.calibration_profile = profile
        self.hub._schedule_save()
        self.hub._notify_update(dev.mac)
        self._changed()

    def _unseen_sleeper_reason(self, dev: Any) -> str | None:
        """The live guard: the mat calls its bed empty while its rows keep showing its own sleeper.

        Counted are the last minutes since the mat left, with a heart rate that is not the partner's
        (a partner felt through the mattress shows the partner's). An empty mat's rows show none.
        """
        engine = dev.engine
        found = self._bed(dev.mac)
        # The mat's own last word, not the engine's: the very rows counted here put the engine in bed.
        if engine.mat_in_bed is not False or found is None:
            return None
        partners = [self.hub.devices[mac].engine for mac, _ in found[1] if mac != dev.mac]
        if not partners:
            return None
        partner = partners[0]
        since = max(engine.mat_empty_since, self.wall() - GUARD_WINDOW_S)
        recent = _recent_rows(engine, since)
        if len(recent) < GUARD_MINUTES:
            return None
        other = _recent_rows(partner, since - 60)
        unexplained = 0
        for minute, sample in recent.items():
            if not sample.hr or not GUARD_HR_RANGE[0] <= sample.hr <= GUARD_HR_RANGE[1]:
                continue
            near = [row for m in (minute, minute - 60, minute + 60) if (row := other.get(m)) is not None]
            present = [row for row in near if row.stage != STAGE_EMPTY]
            if present:
                unexplained += all(row.hr and abs(row.hr - sample.hr) > GUARD_HR_MARGIN for row in present)
            else:
                unexplained += bool(near) or partner.mat_in_bed is not True
        if unexplained < GUARD_MINUTES:
            return None
        return (
            f"{_person(dev)}'s mat read an empty bed while it still measured a heartbeat. "
            "Calibrate this bed again."
        )

    def ready_for_build(self, mac: str, version: int) -> bool:
        """True when the mat may be offered firmware build ``version`` now.

        Builds below 125 know nothing of the partner limits and would read an entry limit above
        8 mmHg as 8 mmHg, so the limits are reset first and the mat must confirm it.
        """
        dev = self.hub.devices.get(mac)
        if (
            dev is None
            or firmware_at_least(version, PARTNER_RULE_MIN_FIRMWARE)
            or not firmware_at_least(dev.firmware_version, PARTNER_RULE_MIN_FIRMWARE)
            or dev.calibration_profile.get("limits_cleared")
        ):
            return True
        profile = dev.calibration_profile
        if profile.get("pending_off") != "reset":
            if not (_holds_partner_limits(profile) or profile.get("pending_off")):
                return True
            dev.calibration_profile = {**profile, "pending_off": "reset", "resets_left": HEAL_CHECKINS}
            self.hub._schedule_save()
            self.hub._notify_update(mac)
        self._deliver_pending(dev)
        return False

    def _switch_off(self, mac: str, *, urgent: bool = False) -> None:
        """Subscribe now, so this check-in's reply starts the stream, and send until echoed."""
        frames: deque[dict[str, Any]] = deque(maxlen=1)
        sub_id = self.hub.subscribe_calibration(mac, frames.append, rate_hz=1)
        task = asyncio.get_running_loop().create_task(self._deliver_off(mac, sub_id, frames, urgent))
        self._offs[mac] = (sub_id, task)

    async def _deliver_off(
        self, mac: str, sub_id: int, frames: deque[dict[str, Any]], urgent: bool
    ) -> None:
        try:
            for _ in range(URGENT_TRIES if urgent else OFF_TRIES):
                dev = self.hub.devices.get(mac)
                if dev is None or not dev.calibration_profile.get("pending_off"):
                    return
                kind = dev.calibration_profile["pending_off"]
                frame = frames[-1] if frames else None
                says_in = bool(frame and frame.get("in_bed"))
                if urgent:
                    if says_in or dev.engine.mat_in_bed is not False:
                        return  # the mat sees its sleeper again
                elif says_in or self.hub.bed_occupied_blocker(mac) is not None:
                    return  # someone got in
                restore = dev.calibration_profile.get("restore")
                if kind == "restore":
                    off = frame is not None and _echoes(frame, restore["held"])
                else:
                    off = frame is not None and _is_off(kind, frame)
                if off and not frame.get("nv_dirty") and kind == "restore":
                    dev.calibration_profile = dict(restore["profile"])
                    self.hub._schedule_save()
                    self.hub._notify_update(mac)
                    self._changed()
                    return
                if off and not frame.get("nv_dirty"):
                    done = {
                        k: v
                        for k, v in dev.calibration_profile.items()
                        if k not in ("pending_off", "resets_left", "urgent", "restore")
                    }
                    done.update(
                        limits_cleared=True,
                        partner_ratio=0,
                        partner_weight_mmhg=None,
                        partner_entry_mmhg=None,
                        dp_enter_min=0,
                        dp_enter_min_mmhg=None,
                    )
                    if kind == "reset":
                        done["cal_enabled"] = False
                    dev.calibration_profile = done
                    self.hub._schedule_save()
                    self.hub._notify_update(mac)
                    self._changed()
                    return
                if off:
                    pass  # echoed; only the flash write is still outstanding
                elif kind == "restore":
                    held = restore["held"]
                    self._send(
                        mac,
                        OP_SET_CALIB,
                        dp_enter_min=held["dp"],
                        p_forest_enter=held["pf"],
                        exit_empty_ticks=held["exit"],
                        calib_flags=1 if held["cal"] else 0,
                        ratio=held["ratio"],
                        weight=held["weight"],
                    )
                elif kind == "reset":
                    self._send(mac, OP_RESET_CALIB)
                elif frame:
                    self._send(
                        mac,
                        OP_SET_CALIB,
                        dp_enter_min=0,
                        p_forest_enter=int(frame.get("p_forest_enter") or 0),
                        exit_empty_ticks=int(frame.get("exit_empty_ticks") or 0),
                        calib_flags=1,
                    )
                await asyncio.sleep(OFF_RETRY_S)
        finally:
            if self._offs.get(mac, (None,))[0] == sub_id:
                del self._offs[mac]
                self.hub.unsubscribe_calibration(mac, sub_id)

    def _cancel_offs(self, macs: Sequence[str]) -> None:
        for mac in macs:
            entry = self._offs.pop(mac, None)
            if entry is not None:
                entry[1].cancel()
                self.hub.unsubscribe_calibration(mac, entry[0])

    async def _reset(self, mac: str | None) -> None:
        """Forget the bed's stored parts and switch calibration off on its mats."""
        found = self._bed(mac)
        if mac is None or found is None:
            raise CalibrationError("not_found", "That sleep mat is not set up here.")
        bed_id, sides = found
        key = _bed_key(bed_id)
        async with self._files:
            self._beds.pop(key, None)
            if self.data_dir is not None:
                await self.hub._run_blocking(self._write_parts, key, None)
        self._session = None
        for bed_mac, _ in sides:
            dev = self.hub.devices[bed_mac]
            self._cancel_offs([bed_mac])
            dev.calibration_profile = {
                "cal_enabled": False,
                "pending_off": "reset",
                "resets_left": HEAL_CHECKINS,
                "reset_at": self.wall(),
            }
            self.hub._schedule_save()
            self.hub._notify_update(bed_mac)
        for bed_mac, _ in sides:
            self._deliver_pending(self.hub.devices[bed_mac])
        self._changed()

    # -- state -------------------------------------------------------------

    def subscribe(self, callback: Callable[[dict[str, Any]], None], mac: str | None = None) -> Callable[[], None]:
        """Send the state now and at every change (at most twice a second)."""
        listener = _Listener(callback, mac)
        self._listeners.append(listener)
        self._push(listener)

        def unsubscribe() -> None:
            if listener.timer is not None:
                listener.timer.cancel()
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def hub_changed(self) -> None:
        """A mat's state changed: the idle screen shows who is in bed."""
        if self._listeners and self._session is None:
            self._changed()

    def _sync_rev(self, s: _Session) -> None:
        """Count every phase or step change, so a button belongs to the screen it was pressed on."""
        signature = (
            s.phase,
            s.index,
            s.plan_index,
            s.wait_empty,
            s.chosen,
            s.apply and s.apply["state"],
            s.error and s.error["code"],
        )
        if signature != s.signature:
            s.signature = signature
            s.rev += 1

    def _changed(self) -> None:
        for listener in list(self._listeners):
            if listener.timer is None:
                self._push(listener)

    def _push(self, listener: _Listener) -> None:
        listener.timer = None
        if listener not in self._listeners:
            return
        loop = asyncio.get_running_loop()
        wait = listener.sent_at + PUSH_MIN_S - loop.time()
        if wait > 0:
            listener.timer = loop.call_later(wait, self._push, listener)
            return
        state = self.state(listener.mac)
        if state == listener.last:
            return
        listener.last, listener.sent_at = state, loop.time()
        try:
            listener.callback(state)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Calibration state listener failed")

    def state(self, mac: str | None = None) -> dict[str, Any]:
        """The state object the card renders; idle describes the bed of ``mac``."""
        s = self._session
        now = self.clock()
        if s is not None:
            bed_id, macs = s.bed_id, [m.mac for m in s.mats]
        else:
            found = self._bed(mac) or self._bed(None)
            if found is None:
                bed_id, sides = "", []
            else:
                bed_id, sides = found
            macs = [m for m, _ in sides]
        devs = [self.hub.devices[m] for m in macs]
        people = [{"mac": d.mac, "name": _person(d)} for d in devs]
        if s is not None:
            mats = [self._mat_state(m, now, s.phase in RUNNING_PHASES) for m in s.mats]
        else:
            mats = [
                {
                    "mac": d.mac,
                    "name": _person(d),
                    "side": side,
                    "link": "waiting",
                    "weight_mmhg": None,
                    "empty_mmhg": None,
                    "in_bed": bool(self.hub.presence_occupied(d.mac)),
                }
                for d, (_, side) in zip(devs, sides, strict=True)
            ]
        calibrated = [d.calibration_profile.get("calibrated_at") for d in devs]
        apply = None
        if s is not None:
            self._sync_rev(s)
            if s.apply is not None:
                report = s.apply["mats"] if s.apply["state"] == "failed" else self._apply_report(s)
                apply = {"state": s.apply["state"], "mats": report}
        return {
            "phase": s.phase if s else "idle",
            "session_id": s.session_id if s else "",
            "rev": s.rev if s else 0,
            "apply": apply,
            "part": s.part if s else None,
            "bed_id": bed_id,
            "started_at": s.started_wall if s else None,
            "error": s.error if s else None,
            "mats": mats,
            "people": people,
            "step": self._step_state(s) if s else None,
            "steps": [{"id": p.id, "title": p.title, "state": p.state} for p in s.steps] if s else [],
            "result": s.result if s else None,
            "check": [dict(c) for c in s.check] if s else [],
            "parts_done": self.parts_done(_bed_key(bed_id), macs),
            "calibrated_at": max((c for c in calibrated if c), default=None),
            "needs_recalibration": {
                d.mac: text for d in devs if (text := _attention(d)) is not None
            },
        }

    def _mat_state(self, mat: _Mat, now: float, live: bool) -> dict[str, Any]:
        link = "waiting"
        if live and mat.rx is not None:
            link = "streaming" if self._lost(mat, now) < LINK_STALE_S else "lost"
        weight = mat.weight(now) if link == "streaming" else None
        return {
            "mac": mat.mac,
            "name": mat.name,
            "side": mat.side,
            "link": link,
            "weight_mmhg": None if weight is None else round(weight / 100, 1),
            "empty_mmhg": None if mat.empty is None else round(mat.empty / 100, 1),
            "in_bed": bool(mat.frame and mat.frame.get("in_bed")),
        }

    def _step_state(self, s: _Session) -> dict[str, Any] | None:
        """The position on screen: the first one as a preview while ready, then each in turn."""
        if s.phase == "checking" and s.wait_empty:
            waited = 0 if s.empty_since is None else self.clock() - s.empty_since
            return {
                "index": 0,
                "total": len(s.plan),
                "id": "check_wait",
                "who": [],
                "title": "Keep the bed empty",
                "instruction": "A mat restarted. Leave the bed empty for 10 minutes, then the check starts.",
                "seconds_left": max(0, round(CHECK_EMPTY_S - waited)),
                "hold_s": CHECK_EMPTY_S,
                "quality": "waiting" if s.empty_since is None else "good",
                "hint": "",
                "can_skip": True,
            }
        if s.phase == "checking" and s.plan_index >= len(s.plan):
            ask = "Both out of bed" if len(s.mats) > 1 else "Get out of bed"
            return {
                "index": len(s.plan),
                "total": len(s.plan),
                "id": "check_end",
                "who": [m.mac for m in s.mats],
                "title": f"{ask}, or stay in",
                "instruction": f"{ask}, or stay in if you are going to sleep now.",
                "seconds_left": None,
                "hold_s": None,
                "quality": "waiting" if s.chosen is None else "good",
                "hint": "Waiting for the bed to be empty." if s.chosen == "out" else "",
                "can_skip": False,
                "chosen": s.chosen,
            }
        if s.phase == "checking":
            kind, who = s.plan[s.plan_index]
            names = [s.mat(m).name for m in who]
            if kind == "in":
                title = "Get back into bed"
                instruction = (
                    "Get back into bed and lie down."
                    if len(s.mats) == 1
                    else f"{' and '.join(names)}, get back into bed and lie down."
                )
            elif len(s.mats) == 1:
                title, instruction = "Get out of bed", "Get out of bed and keep it empty."
            else:
                stayer = next(m.name for m in s.mats if m.mac not in who)
                title = f"{names[0]} gets out"
                instruction = f"{names[0]}, get out of bed. {stayer}, stay in the middle."
            return {
                "index": s.plan_index,
                "total": len(s.plan),
                "id": f"check_{kind}",
                "who": list(who),
                "title": title,
                "instruction": instruction,
                "seconds_left": None,
                "hold_s": None,
                "quality": "waiting" if s.left_at is None else "good",
                "hint": "",
                "can_skip": True,
            }
        if s.phase != "ready" and s.phase not in _STEP_PHASES:
            return None
        index = 0 if s.phase == "ready" else s.index
        step = s.steps[index]
        seconds_left = max(0, round(HOLD_S - s.hold_elapsed)) if s.phase == "hold" else None
        return {
            "index": index,
            "total": len(s.steps),
            "id": step.id,
            "who": list(step.who),
            "title": step.title,
            "instruction": step.instruction,
            "seconds_left": seconds_left,
            "hold_s": HOLD_S,
            "quality": s.quality,
            "hint": s.hint,
            "can_skip": step.id not in MANDATORY_STEPS,
        }


def _bed_key(bed_id: str) -> str:
    return re.sub(r"[^a-z0-9_-]", "_", bed_id.lower())


def _is_off(kind: str, frame: Mapping[str, Any]) -> bool:
    off = not frame.get("partner_ratio") and not frame.get("dp_enter_min")
    return off and (kind != "reset" or not frame.get("cal_enabled"))


def _holds_partner_limits(profile: Mapping[str, Any]) -> bool:
    """This hub set limits a build below 125 would misread."""
    return bool(profile.get("partner_ratio")) or (profile.get("dp_enter_min") or 0) > DP_ENTER_MAX


def _echoes(frame: Mapping[str, Any], want: Mapping[str, Any]) -> bool:
    return (
        bool(frame)
        and bool(frame.get("cal_enabled")) == want["cal"]
        and (frame.get("dp_enter_min") or 0) == want["dp"]
        and (frame.get("partner_ratio") or 0) == want["ratio"]
        and (frame.get("partner_weight") or 0) == want["weight"]
    )


def _complete(bed: Mapping[str, Any], macs: Sequence[str]) -> bool:
    """Every part a fit needs is there: each mat's own, and with two mats the shared one."""
    if any(mac not in bed["solo"] for mac in macs):
        return False
    together = bed["together"]
    return len(macs) == 1 or (together is not None and all(mac in together["mats"] for mac in macs))


def _limit_fields(sent: Mapping[str, Any]) -> dict[str, Any]:
    """The profile keys for the limits of one `apply`."""
    partner = bool(sent["ratio"])
    return {
        "cal_enabled": True,
        "dp_enter_min": sent["dp"],
        "dp_enter_min_mmhg": round(sent["dp"] / 100, 2),
        "p_forest_enter": sent["pf"],
        "exit_empty_ticks": sent["exit"],
        "partner_ratio": sent["ratio"],
        "partner_weight_mmhg": sent["weight"] * WEIGHT_UNIT / 100 if partner else None,
        "partner_entry_mmhg": round(sent["dp"] / 100, 2) if partner else None,
    }


def _recent_rows(engine: Any, since: float) -> dict[int, Any]:
    """Minute -> stored minute row, newer than ``since``."""
    return {
        t - t % 60: sample
        for night in engine.nights.values()
        for t, sample in night.samples.items()
        if t > since
    }


def _night_minutes(dev: Any) -> list[list[Minute]]:
    """The mat's stored nights as plain tuples, newest first."""
    nights = [
        [(s.t, s.stage, s.press_mean) for s in night.samples.values()]
        for night in dev.engine.nights.values()
        if night.samples
    ]
    nights.sort(key=lambda minutes: max(t for t, _, _ in minutes), reverse=True)
    return nights[: NIGHT_LIMIT * 2]


def _presence_rows(stored: Mapping[str, Any]) -> dict[int, tuple[int, int, int]]:
    """Minute -> (score, movement, heart peak) from the stored PRESENCE detail rows."""
    out: dict[int, tuple[int, int, int]] = {}
    for row in (stored.get("PRESENCE") or {}).get("rows", ()):
        score, movement, hr_peak = (
            row.get("presence_forest_proba"),
            row.get("pft_mvt_dsp"),
            row.get("pft_hr_buffer_max"),
        )
        if score is None or movement is None or hr_peak is None:
            continue
        t = int(row["start_time"])
        out[t - t % 60] = (int(score), int(movement), int(hr_peak))
    return out
