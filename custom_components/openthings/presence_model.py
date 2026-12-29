"""The mat's own in-bed decision, ported from its firmware, and stored nights played through it.

Weights are in 0.01 mmHg. The calibration (`calibration_session.py`) and the learning from the
nights (`night_learning.py`) try settings here before a mat gets them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from statistics import median

from .const import DP_ENTER_MAX, DP_ENTER_MIN

MAT_TICK_S = 1  # the mat decides once a second (measured; taken for 2 s before 0.13.3)
NIGHT_TICKS_PER_MINUTE = 60 // MAT_TICK_S
STAGE_EMPTY = 15
ASLEEP_STAGES = (1, 2, 3)
WEIGHT_UNIT = 25  # 0.01 mmHg per unit of `weight`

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


# Stored nights: minutes are (t, stage, press_mean), rows {minute: (score, movement, hr_peak)}.
Minute = tuple[int, int, int | None]


def night_weights(minutes: Iterable[Minute]) -> tuple[float, float] | None:
    """(empty level, lying weight while asleep) of one night, 0.01 mmHg; None without both."""
    minutes = list(minutes)
    empty = [p for _, stage, p in minutes if stage == STAGE_EMPTY and p is not None]
    if not empty:
        return None
    level = median(empty)
    lying = [p - level for _, stage, p in minutes if stage in ASLEEP_STAGES and p is not None]
    return (level, median(lying)) if lying else None


def replay_night(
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
