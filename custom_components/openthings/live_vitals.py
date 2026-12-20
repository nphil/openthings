"""Live heart rate and breathing estimate from the mat's pressure stream.

Pure Python, no Home Assistant imports. One ``LiveVitalsEstimator`` per mat is fed the
pressure sample of each live telemetry frame (``uptime_ms``, ``press_mmhg100``,
``in_bed``) and returns a fresh result about once per second.

Method, in short:

* Per frame (cheap, O(1)): resample onto a 10 Hz grid from ``uptime_ms`` by linear
  interpolation, then run the new grid sample through two streaming filter chains
  (heart band 0.7-2.5 Hz, breathing band 0.1-0.5 Hz) and a movement check.
* Once per second: normalised autocorrelation of the filtered window (20 s for the
  heart, 30 s for breathing), parabolic peak interpolation, confidence from peak
  prominence, and a stability vote over the last five estimates.
* Honesty gate: a number is only reported when the bed is occupied, the stream rate is
  high enough, there was no large movement in the window, the band holds more than
  quantisation noise, the confidence clears a threshold and recent estimates agree.
  Otherwise the state says why there is no number.

Nothing here is persisted and nothing writes Home Assistant state. Accuracy on a real
body is not yet validated; the thresholds below are starting points.
"""

from __future__ import annotations

import math
from collections import deque
from itertools import accumulate
from operator import mul
from statistics import median
from typing import Any

GRID_HZ = 10.0
GRID_MS = 100.0
PRESS_STEP_MMHG = 0.01

# Stream handling.
REORDER_MS = 5000  # a frame this much older than the newest is a late packet, not a restart
GAP_BREAK_MS = 1000  # a hole longer than this breaks the series (never interpolated over)
MIN_FRAME_RATE_HZ = 4.5  # below this the 10 Hz grid is mostly invented samples
UPDATE_EVERY = 10  # grid samples between estimates (1 s)
RECENT_FRAMES = 60  # frames used for the effective frame-rate figure

# Windows, in grid samples (heart) or seconds (breathing).
HR_WINDOW_S = 20.0
HR_MIN_WINDOW_S = 10.0
RR_WINDOW_S = 30.0
RR_MIN_WINDOW_S = 16.0
HR_BPM_RANGE = (42.0, 150.0)  # 0.7 - 2.5 Hz
RR_BPM_RANGE = (6.0, 30.0)  # 0.1 - 0.5 Hz
RR_DECIMATE = 2  # breathing band is analysed at 5 Hz

# Filters (second-order Butterworth sections at the 10 Hz grid).
HR_HP_HZ = 0.65  # four sections: strong rejection of breathing and its harmonics
HR_LP_HZ = 2.8
RR_HP_HZ = 0.08
RR_LP_HZ = 0.6  # two sections

# Movement: a pressure shift or a turn is far larger than a pulse.
MOVE_HEART_MIN_MMHG = 0.20
MOVE_HEART_FACTOR = 8.0
MOVE_BREATH_MIN_MMHG = 1.0
MOVE_BREATH_FACTOR = 4.0
MOVE_HOLD_S = 6.0  # state stays "moving" this long after the last large swing
HR_SETTLE_S = 4.0  # clean data starts this long after a disturbance
RR_SETTLE_S = 8.0
EMPTY_HOLD_S = 3.0

# Honesty gate.
HR_MIN_RMS_MMHG = 0.010  # one quantisation step; below this the band is only rounding noise
RR_MIN_RMS_MMHG = 0.020
HR_MIN_CONF = 58
RR_MIN_CONF = 80
HR_AGREE_TOL = 0.08
RR_AGREE_TOL = 0.12
VOTE_SIZE = 5
VOTE_MIN = 3

WAVE_POINTS = 100  # 10 s of each trace at 10 Hz

STATE_OK = "ok"
STATE_MEASURING = "measuring"
STATE_NO_SIGNAL = "no_signal"
STATE_MOVING = "moving"
STATE_EMPTY = "empty_bed"
STATE_RATE_LOW = "rate_too_low"


def _biquad_coeffs(kind: str, fc: float) -> tuple[float, float, float, float, float]:
    """RBJ Butterworth (Q = 1/sqrt 2) section, normalised so a0 = 1."""
    w0 = 2.0 * math.pi * fc / GRID_HZ
    cw = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * math.sqrt(0.5))
    if kind == "lp":
        b0 = (1.0 - cw) / 2.0
        b1 = 1.0 - cw
    else:
        b0 = (1.0 + cw) / 2.0
        b1 = -(1.0 + cw)
    a0 = 1.0 + alpha
    return b0 / a0, b1 / a0, b0 / a0, -2.0 * cw / a0, (1.0 - alpha) / a0


class _Chain:
    """Cascade of biquad sections run one sample at a time (transposed direct form II)."""

    __slots__ = ("_c", "_z")

    def __init__(self, sections: list[tuple[str, float]]) -> None:
        self._c = [_biquad_coeffs(kind, fc) for kind, fc in sections]
        self._z = [[0.0, 0.0] for _ in sections]

    def reset(self) -> None:
        for z in self._z:
            z[0] = z[1] = 0.0

    def step(self, x: float) -> float:
        for (b0, b1, b2, a1, a2), z in zip(self._c, self._z):
            y = b0 * x + z[0]
            z[0] = b1 * x - a1 * y + z[1]
            z[1] = b2 * x - a2 * y
            x = y
        return x


def _analyse(
    x: list[float], fs: float, bpm_lo: float, bpm_hi: float
) -> tuple[float, int, float] | None:
    """Rate in bpm, confidence 0-100 and band RMS of ``x``, or None without a usable peak.

    Normalised autocorrelation with peak interpolation. The peak with the shortest lag
    among those within 85 % of the best one wins, so a harmonic never beats the base rate.
    """
    n = len(x)
    if n < 8:
        return None
    mean = sum(x) / n
    x = [v - mean for v in x]
    cs = [0.0, *accumulate(v * v for v in x)]
    rms = math.sqrt(cs[n] / n)
    if rms <= 0.0:
        return None
    kmin = max(2, int(math.floor(fs * 60.0 / bpm_hi)))
    kmax = min(int(math.ceil(fs * 60.0 / bpm_lo)), n // 2 - 2)
    if kmax <= kmin + 2:
        return None

    r = [0.0] * (kmax + 2)
    for k in range(1, kmax + 2):
        e = (cs[n - k]) * (cs[n] - cs[k])
        r[k] = sum(map(mul, x, x[k:])) / math.sqrt(e) if e > 0.0 else 0.0

    peaks = [
        k
        for k in range(kmin, kmax + 1)
        if r[k] > 0.0 and r[k] > r[k - 1] and r[k] >= r[k + 1]
    ]
    if not peaks:
        return None
    best = max(r[k] for k in peaks)
    k0 = next(k for k in peaks if r[k] >= 0.85 * best)
    denom = r[k0 - 1] - 2.0 * r[k0] + r[k0 + 1]
    delta = 0.5 * (r[k0 - 1] - r[k0 + 1]) / denom if denom < 0.0 else 0.0
    lag = k0 + max(-1.0, min(1.0, delta))
    bpm = 60.0 * fs / lag
    prominence = r[k0] - min(r[1 : k0 + 1])
    conf = int(round(100.0 * max(0.0, min(1.0, 0.5 * prominence))))
    return bpm, conf, rms


def _strip_harmonics(x: list[float], rr_bpm: float) -> list[float]:
    """Remove the 2nd to 4th breathing harmonics that land inside the heart band.

    Breathing is not a pure sine; at 20+ breaths per minute its 2nd harmonic sits at
    heart-rate frequencies and can be larger than the pulse itself.
    """
    n = len(x)
    f1 = rr_bpm / 60.0
    for m in (2, 3, 4):
        f = m * f1
        if f < 0.6 or f > HR_LP_HZ:
            continue
        w = 2.0 * math.pi * f / GRID_HZ
        c = [math.cos(w * i) for i in range(n)]
        s = [math.sin(w * i) for i in range(n)]
        a = 2.0 / n * sum(map(mul, x, c))
        b = 2.0 / n * sum(map(mul, x, s))
        x = [v - a * ci - b * si for v, ci, si in zip(x, c, s)]
    return x


class _Vote:
    """Median of recent agreeing estimates; stops single-second jumps."""

    __slots__ = ("_hist", "_tol")

    def __init__(self, tol: float) -> None:
        self._hist: deque[tuple[float, int] | None] = deque(maxlen=VOTE_SIZE)
        self._tol = tol

    def clear(self) -> None:
        self._hist.clear()

    def push(self, est: tuple[float, int] | None) -> None:
        self._hist.append(est)

    @property
    def attempts(self) -> int:
        return len(self._hist)

    def result(self) -> tuple[float, int] | None:
        vals = [h for h in self._hist if h is not None]
        if len(vals) < VOTE_MIN:
            return None
        med = median(v for v, _ in vals)
        agree = [h for h in vals if abs(h[0] - med) <= self._tol * med]
        if len(agree) < VOTE_MIN:
            return None
        return median(v for v, _ in agree), int(round(median(c for _, c in agree)))


class LiveVitalsEstimator:
    """Streaming heart rate and breathing estimate for one mat."""

    def __init__(self) -> None:
        self._hr_chain = _Chain(
            [("hp", HR_HP_HZ)] * 4 + [("lp", HR_LP_HZ)],
        )
        self._rr_chain = _Chain([("hp", RR_HP_HZ), ("lp", RR_LP_HZ), ("lp", RR_LP_HZ)])
        self._hr_vote = _Vote(HR_AGREE_TOL)
        self._rr_vote = _Vote(RR_AGREE_TOL)
        self._hb: deque[float] = deque(maxlen=int(HR_WINDOW_S * GRID_HZ) + 20)
        self._bb: deque[float] = deque(maxlen=int(RR_WINDOW_S * GRID_HZ) + 20)
        self._frames: deque[int] = deque(maxlen=RECENT_FRAMES)
        self._idx = -1  # absolute grid index of the newest sample; never rewinds
        self.latest: dict[str, Any] | None = None
        self._ema_h = 0.0
        self._ema_b = 0.0
        self._prev: tuple[int, float] | None = None
        self._next_grid_ms = 0.0
        self._ref = 0.0
        self._start_idx = 0
        self._last_move = -10**9
        self._last_empty = -10**9
        self._last_update = -1

    # -- per frame ---------------------------------------------------------------

    def add_frame(self, uptime_ms: int, press_mmhg100: int, in_bed: bool) -> dict[str, Any] | None:
        """Feed one frame; returns a new result about once per second, else None."""
        p = press_mmhg100 * PRESS_STEP_MMHG
        t = int(uptime_ms)
        prev = self._prev
        if prev is not None:
            dt = t - prev[0]
            if dt == 0:
                return None
            if -REORDER_MS <= dt < 0:
                # A packet that overtook a newer one on the network: skip it, the series is intact.
                return None
            if dt < 0 or dt > GAP_BREAK_MS:
                # mat restarted or the stream had a hole: never bridge it with a ramp
                self._break(max(0, dt) // int(GRID_MS) + 20)
                prev = None
        if prev is None:
            self._begin(t, p)
            self._push(0.0, in_bed)
        else:
            self._frames.append(t)
            span = float(t - prev[0])
            pv = prev[1]
            g = self._next_grid_ms
            while g <= t:
                self._push(pv + (p - pv) * (g - prev[0]) / span - self._ref, in_bed)
                g += GRID_MS
            self._next_grid_ms = g
        self._prev = (t, p)
        if self._idx - self._last_update >= UPDATE_EVERY:
            self._last_update = self._idx
            self.latest = self._estimate()
            return self.latest
        return None

    def _break(self, skip: int) -> None:
        self._prev = None
        self._frames.clear()
        self._hb.clear()
        self._bb.clear()
        self._hr_chain.reset()
        self._rr_chain.reset()
        self._hr_vote.clear()
        self._rr_vote.clear()
        self._idx += int(skip)
        self._last_update = self._idx
        self._last_move = -10**9
        self._last_empty = -10**9

    def _begin(self, t: int, p: float) -> None:
        self._ref = p
        self._next_grid_ms = t + GRID_MS
        self._frames.append(t)
        self._start_idx = self._idx + 1

    def _push(self, x: float, in_bed: bool) -> None:
        self._idx += 1
        idx = self._idx
        h = self._hr_chain.step(x)
        b = self._rr_chain.step(x)
        self._hb.append(h)
        self._bb.append(b)
        if not in_bed:
            self._last_empty = idx
        ah = abs(h)
        ab = abs(b)
        thr_h = max(MOVE_HEART_MIN_MMHG, MOVE_HEART_FACTOR * self._ema_h)
        thr_b = max(MOVE_BREATH_MIN_MMHG, MOVE_BREATH_FACTOR * self._ema_b)
        if ah > thr_h or ab > thr_b:
            self._last_move = idx
        else:
            self._ema_h += (ah - self._ema_h) * 0.005
            self._ema_b += (ab - self._ema_b) * 0.005

    # -- once per second ----------------------------------------------------------

    def _frame_rate(self) -> float | None:
        f = self._frames
        if len(f) < 8:
            return None
        span = f[-1] - f[0]
        return (len(f) - 1) * 1000.0 / span if span > 0 else None

    def _estimate(self) -> dict[str, Any]:
        idx = self._idx
        rate = self._frame_rate()
        hz = GRID_HZ
        empty = (idx - self._last_empty) < EMPTY_HOLD_S * hz
        low = rate is not None and rate < MIN_FRAME_RATE_HZ
        moving = (idx - self._last_move) < MOVE_HOLD_S * hz

        rr_state, rr_est = self._signal(
            self._rr_vote, self._bb, RR_DECIMATE, RR_WINDOW_S, RR_MIN_WINDOW_S, RR_SETTLE_S,
            RR_BPM_RANGE, RR_MIN_RMS_MMHG, RR_MIN_CONF, empty, low, moving, None,
        )
        hr_state, hr_est = self._signal(
            self._hr_vote, self._hb, 1, HR_WINDOW_S, HR_MIN_WINDOW_S, HR_SETTLE_S,
            HR_BPM_RANGE, HR_MIN_RMS_MMHG, HR_MIN_CONF, empty, low, moving,
            rr_est[0] if rr_est else None,
        )

        states = (hr_state, rr_state)
        if STATE_EMPTY in states:
            state = STATE_EMPTY
        elif STATE_RATE_LOW in states:
            state = STATE_RATE_LOW
        elif STATE_MOVING in states:
            state = STATE_MOVING
        elif STATE_OK in states:
            state = STATE_OK
        elif STATE_MEASURING in states:
            state = STATE_MEASURING
        else:
            state = STATE_NO_SIGNAL

        show = state in (STATE_OK, STATE_MEASURING, STATE_NO_SIGNAL, STATE_MOVING)
        n_hr = len(self._hb)
        clean_hr = max(0, min(n_hr, idx - max(self._start_idx, self._last_move + int(HR_SETTLE_S * hz), self._last_empty + int(HR_SETTLE_S * hz)) + 1))
        return {
            "state": state,
            "hr_state": hr_state,
            "rr_state": rr_state,
            "hr_bpm": round(hr_est[0], 1) if hr_est else None,
            "hr_confidence": hr_est[1] if hr_est else 0,
            "rr_bpm": round(rr_est[0], 1) if rr_est else None,
            "rr_confidence": rr_est[1] if rr_est else 0,
            "window_s": round(min(HR_WINDOW_S, clean_hr / hz), 1),
            "sample_rate_hz": round(rate, 1) if rate is not None else None,
            "grid_hz": int(hz),
            "wave_end_idx": idx,
            "wave": [round(v, 3) for v in list(self._bb)[-WAVE_POINTS:]] if show else [],
            "pulse": [round(v, 4) for v in list(self._hb)[-WAVE_POINTS:]] if show else [],
        }

    def _signal(
        self,
        vote: _Vote,
        buf: deque[float],
        decimate: int,
        window_s: float,
        min_s: float,
        settle_s: float,
        bpm_range: tuple[float, float],
        min_rms: float,
        min_conf: int,
        empty: bool,
        low: bool,
        moving: bool,
        strip_rr: float | None,
    ) -> tuple[str, tuple[float, int] | None]:
        if empty:
            vote.clear()
            return STATE_EMPTY, None
        if low:
            vote.clear()
            return STATE_RATE_LOW, None
        if moving:
            vote.clear()
            return STATE_MOVING, None
        hz = GRID_HZ
        idx = self._idx
        clean_from = max(
            self._start_idx + int(settle_s * hz) // 2,
            self._last_move + int(settle_s * hz),
            self._last_empty + int(settle_s * hz),
        )
        avail = min(len(buf), idx - clean_from + 1)
        if avail < min_s * hz:
            vote.clear()
            return STATE_MEASURING, None
        n = int(min(avail, window_s * hz))
        seg = list(buf)[-n:]
        if decimate > 1:
            seg = seg[::decimate]
        if strip_rr is not None:
            seg = _strip_harmonics(seg, strip_rr)
        res = _analyse(seg, hz / decimate, bpm_range[0], bpm_range[1])
        if res is None or res[2] < min_rms or res[1] < min_conf:
            vote.push(None)
        else:
            vote.push((res[0], res[1]))
        out = vote.result()
        if out is not None:
            return STATE_OK, out
        return (STATE_MEASURING if vote.attempts < VOTE_MIN else STATE_NO_SIGNAL), None
