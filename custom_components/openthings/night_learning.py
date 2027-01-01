"""What the stored nights teach a mat about its sleeper and the partner beside them.

Once a night is over its report knows more than the mat did: it has both mats and all that came
after, so it can tell the sleeper from the partner felt through the mattress. The mat has to decide
alone and at once. So the report is the teacher: the stored minutes are played through the mat's own
rule (`presence_model.py`) with many partner limits, and the ones that repeat the report best win.

Two things are proven before anything is offered. Every night is also played with limits learned from
the *other* nights only, and those numbers count: a night never grades what it taught. And no night may
come out worse: above all the sleeper is never missed more than without limits, and the limits that are
sent must keep to that on every night even when made a good deal stricter. Minutes the report cannot judge count against new limits that would call the sleeper
away in them, never against the ones in use.

Pure functions; the hub runs them in an executor thread. Weights are in 0.01 mmHg.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from statistics import median
from typing import NamedTuple

from .const import DP_ENTER_MAX, DP_ENTER_MAX_PARTNER
from .presence_model import (
    ASLEEP_STAGES,
    WEIGHT_UNIT,
    Minute,
    PresenceSettings,
    night_weights,
    replay_night,
)

Limits = tuple[int, int, int]  # (ratio, weight in 0.25 mmHg, entry in 0.01 mmHg), as the mat takes them


class Wrong(NamedTuple):
    """Minutes the mat's rule and the report disagree on."""

    away: int  # called away while in bed
    stayed: int  # called in bed while away
    unsure: int  # called away while nobody can say

    @property
    def missed(self) -> int:
        """Minutes the sleeper was missed, or may have been."""
        return self.away + self.unsure


RULES = 2  # raise it when the report or the search changes, so that every bed learns again after the update

MAX_NIGHTS = 21  # naps included; the detail rows only reach back 14 days (`debug_streams.KEEP_SECONDS`)
MIN_NIGHTS = 7
MIN_ASLEEP = 60  # asleep minutes with a detail row a night needs, and so many the report can judge to count as one

MIN_MISTAKEN = 20  # minutes in all the mat must have been wrong, or there is nothing to gain
MAX_LEFT = 0.6  # of those minutes may stay wrong
NOTICEABLE = 5  # minutes: a night that differs by less does not count as one that does
STEADY_NIGHTS = 2  # nights that must do better before limits are renewed without asking

MARGIN = 1.25  # limits must also miss nobody with this much more weight and half the ratio
# The limits start from a careful default and move only as far as the nights clearly ask: the option nearest
# to it (listed first) wins that reaches this much of the best one's gain over it, or all but NOTICEABLE
# minutes. The weight shares are of the sleeper's lightest night; a higher share, or a lower ratio, takes
# more for the partner.
ENOUGH = 0.7
ENTRY_SHARES = (0.4, 0.35, 0.3, 0.25)  # of what the sleeper weighs on a usual night; the most careful first
WEIGHT_SHARES = (0.2, 0.3, 0.4, 0.5)  # this and the next: the most careful first
RATIOS = (48, 32, 16, 8)
DEFAULT_PAIR = (1, 1)  # places in the two lists above: 0.3 of the weight, ratio 32

# At the edges of a stay the report is no judge. It can be late with the start, when the mat already
# carries the sleeper, or early, when it took the partner getting in for them, and late with the end.
ENTRY_GRACE_S = 180
EXIT_GRACE_S = 120


class Stopped(Exception):
    """Nobody waits for the lesson any more."""


@dataclass(frozen=True, slots=True)
class Night:
    """One finished night of one mat: what the mat felt, and what the report made of it."""

    night_id: str
    minutes: tuple[Minute, ...]
    rows: Mapping[int, tuple[int, int, int]]  # minute -> (score, movement, heart peak)
    own: Mapping[int, bool | None]  # minute -> the sleeper was in bed, says the report; None: it cannot know
    empty: float
    lying: float
    counts: bool  # the report can judge enough of it


@dataclass(frozen=True, slots=True)
class Lesson:
    """What one mat's nights taught, and how that did on nights it was not learned from."""

    limits: Limits | None  # None: none miss nobody, or this sleeper lies too lightly for any
    lying: float
    nights: int
    used: Limits | None  # the partner limits the mat held when it was judged
    now: tuple[int, int]  # wrong minutes (away, stayed) with those, or with none
    after: tuple[int, int]  # ... with limits learned from the other nights
    better_nights: int
    ready: bool  # clearly better than now on some night, worse on none
    misses: bool  # the limits it holds now would have missed the sleeper


def build_night(
    night_id: str,
    minutes: Iterable[Minute],
    rows: Mapping[int, tuple[int, int, int]],
    own: Mapping[int, bool | None],
) -> Night | None:
    """None for a night without an empty bed to measure from, or with too few detail rows.

    Around an entry the weight on the mat decides which minutes of the report are believed: none
    that says nobody with the sleeper's weight on it, and in the first ones of a stay none that says
    somebody without it.
    """
    ordered = tuple(sorted(minutes))
    weights = night_weights(ordered)
    asleep = [t for t, stage, _ in ordered if stage in ASLEEP_STAGES and t - t % 60 in rows]
    if weights is None or weights[1] <= 0 or len(asleep) < MIN_ASLEEP:
        return None
    empty, lying = weights
    heavy = {t for t, _, press in ordered if press is not None and press - empty > lying / 2}
    believed: dict[int, bool | None] = {}
    since: int | None = None  # when the stay began
    for t in sorted(own):
        mine = own[t]
        if mine is not None:
            since = None if not mine else t if since is None else since
        if mine is None or ((t not in heavy) if since is None else (t in heavy or t - since >= ENTRY_GRACE_S)):
            believed[t] = mine
    counts = sum(own.get(t) is not None for t in asleep) >= MIN_ASLEEP
    return Night(night_id, ordered, rows, believed, empty, lying, counts)


def wrong_minutes(night: Night, settings: PresenceSettings) -> Wrong:
    """Where the mat's rule with these settings and the report disagree."""
    away = stayed = unsure = 0
    missed: list[int] = []  # minutes of this stay the mat called away, newest last
    for t, (any_in, left) in replay_night(night.minutes, night.rows, night.empty, night.lying, settings).items():
        if t not in night.own:
            continue
        own, in_bed = night.own[t], any_in and not left
        if own is None:
            unsure += not in_bed
        elif own:
            away += sum(t - m >= EXIT_GRACE_S for m in missed)
            missed = [m for m in missed if t - m < EXIT_GRACE_S]
            if not in_bed:
                missed.append(t)
        else:
            missed = []
            stayed += in_bed
    return Wrong(away, stayed, unsure)


def limited(plain: PresenceSettings, limits: Limits) -> PresenceSettings:
    ratio, weight, entry = limits
    return replace(plain, cal_enabled=True, ratio=ratio, weight=weight, dp_enter_min=entry)


def stricter(limits: Limits) -> Limits:
    """The same limits, taking the sleeper for the partner sooner."""
    ratio, weight, entry = limits
    return (
        max(1, ratio // 2),
        min(255, round(weight * MARGIN)),
        min(DP_ENTER_MAX_PARTNER, int(entry * MARGIN)),
    )


class _Tries:
    """Every setting tried on a night so far."""

    def __init__(self, plain: PresenceSettings, stopped: Callable[[], bool] = lambda: False) -> None:
        self.plain = plain
        self.stopped = stopped
        self._tried: dict[tuple[str, Limits | None], Wrong] = {}

    def wrong(self, night: Night, limits: Limits | None) -> Wrong:
        key = (night.night_id, limits)
        if key not in self._tried:
            if self.stopped():
                raise Stopped
            settings = self.plain if limits is None else limited(self.plain, limits)
            self._tried[key] = wrong_minutes(night, settings)
        return self._tried[key]

    def stayed(self, nights: Iterable[Night], limits: Limits | None) -> int:
        return sum(self.wrong(night, limits).stayed for night in nights)

    def misses(self, nights: Iterable[Night], limits: Limits) -> bool:
        """These limits, or stricter ones, call the sleeper away where the plain rule does not."""
        return any(
            self.wrong(night, tried).missed > self.wrong(night, None).missed
            for night in nights
            for tried in (limits, stricter(limits))
        )

    def _pick(self, nights: Sequence[Night], options: Sequence[Limits]) -> Limits | None:
        """Of the options that miss nobody, the first that does about as well as the best of them."""
        safe = [option for option in options if not self.misses(nights, option)]
        if not safe:
            return None
        stayed = [self.stayed(nights, option) for option in safe]
        best = min(stayed)
        enough = best + max(NOTICEABLE, (1 - ENOUGH) * (stayed[0] - best))
        return next(option for option, minutes in zip(safe, stayed, strict=True) if minutes <= enough)

    def best(self, nights: Sequence[Night]) -> Limits | None:
        """The limits these nights teach: first the one for getting in, next to the most careful pair for
        staying, then that pair."""
        lying = min(night.lying for night in nights)
        weights = [max(1, min(255, round(share * lying / WEIGHT_UNIT))) for share in WEIGHT_SHARES]
        # Up to DP_ENTER_MAX the mat takes the entry limit as its plain one, which does not look for a partner.
        usual = median(night.lying for night in nights)
        entries = [min(DP_ENTER_MAX_PARTNER, int(share * usual)) for share in ENTRY_SHARES]
        # Also on a night whose first minutes have no detail rows, so that its replay begins in bed.
        entries = [entry for entry in entries if entry > DP_ENTER_MAX and entry * MARGIN <= lying]
        found = self._pick(nights, [(RATIOS[0], weights[0], entry) for entry in entries])
        if found is None:
            return None
        at, to = DEFAULT_PAIR
        pairs = sorted(  # nearest to the default first, then the more careful one
            ((i, j) for i in range(len(weights)) for j in range(len(RATIOS))),
            key=lambda cell: (abs(cell[0] - at) + abs(cell[1] - to), sum(cell)),
        )
        return self._pick(nights, [(RATIOS[j], weights[i], found[2]) for i, j in pairs])


def learn(
    nights: Sequence[Night],
    plain: PresenceSettings,
    used: Limits | None = None,
    stopped: Callable[[], bool] = lambda: False,
) -> Lesson | None:
    """Limits for one mat, tested night by night; None without a night.

    ``plain`` is its rule without partner limits, ``used`` the partner limits it holds now. One night is
    enough to say that those would have missed the sleeper.
    """
    if not nights:
        return None
    tries = _Tries(plain, stopped)
    limits = tries.best(nights)
    was_away = was_stayed = away = stayed = better_nights = 0
    never_worse = limits is not None
    for night in nights:
        rest = [other for other in nights if other is not night]
        others = tries.best(rest) if rest else None
        bare, was, one, final = (tries.wrong(night, tried) for tried in (None, used, others, limits))
        was_away, was_stayed = was_away + was.away, was_stayed + was.stayed
        away, stayed = away + one.away, stayed + one.stayed
        better_nights += one.stayed <= was.stayed - NOTICEABLE
        if others is None or one.missed > bare.missed or max(one.stayed, final.stayed) >= was.stayed + NOTICEABLE:
            never_worse = False
    count = sum(night.counts for night in nights)
    return Lesson(
        limits=limits,
        lying=median(night.lying for night in nights),
        nights=count,
        used=used,
        now=(was_away, was_stayed),
        after=(away, stayed),
        better_nights=better_nights,
        ready=never_worse
        and better_nights > 0
        and count >= MIN_NIGHTS
        and was_stayed >= MIN_MISTAKEN
        and stayed <= MAX_LEFT * was_stayed,
        misses=used is not None
        and any(tries.wrong(night, used).away - tries.wrong(night, None).away >= NOTICEABLE for night in nights),
    )
