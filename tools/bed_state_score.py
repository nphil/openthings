#!/usr/bin/env python3
"""Bed-state scorecard: how well does the live state per person match the mat's own data?

The live state of one sleeper is one of three: Away, In bed awake, Asleep. This tool
builds the "truth" for every minute from the mat's own per-minute rows (weight and sleep
stage), compares it with what Home Assistant showed (or what a replay of the hub code
shows, see ``--replay``) and prints a scorecard.

    python tools/bed_state_score.py export.json --notes truth.txt \
        --entity-prefix right=<prefix> --entity-prefix left=<prefix> [--replay]

Input is an export JSON (``mats.<right|left>.nights[]`` with ``summary`` and
``detail.series``, ``ha_history`` and optionally ``hub_log``; see docs/BED_STATE.md for
how to produce one read-only). Notes are optional ground-truth intervals, one per line:

    <mat> <start> <end> <away|awake|asleep|ignore>   # free text

with ISO times (``2026-12-19T09:01``; a time without offset is read at ``--utc-offset``).

Standard library only. The replay mode imports the integration's ``sleep_engine`` and
``dual_mat_fusion`` straight from the checkout (or from ``--engine-root``).
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

AWAY, AWAKE, ASLEEP = "away", "awake", "asleep"
UNAVAILABLE = "unavailable"
STATE_LABEL = {AWAY: "Away", AWAKE: "In bed awake", ASLEEP: "Asleep", UNAVAILABLE: "Unavailable"}
NO_PERSON_STAGE = 15  # the stock firmware's "nobody detected" stage

# ---- ground-truth rules (pressure in mmHg x 100, the unit of the rows) -----------------
LOAD_FRACTION = 0.25  # a minute is loaded at this share of the stay's lying load ...
LOAD_FLOOR = 800  # ... but never below 8 mmHg (the empty bed itself moves by about 9 mmHg)
MIN_CONTRAST = 2000  # weight rule only on nights where lying load is 20 mmHg or more
EMPTY_DRIFT_MAX = 1000  # an exit reference more than 10 mmHg above the entry one is still loaded
GAP_FILL_MIN = 3  # missing minutes up to this long inherit the minute before
MIN_AWAY_MIN = 3  # an away run shorter than this inside a stay is a weight dropout
WAKE_MIN = 5  # an awake run inside sleep shorter than this is not a wake-up
MIN_SLEEP_EPISODE_MIN = 15  # sleep episodes shorter than this are not scored for onset lag
WAKE_SCORE_MIN = 10  # a wake-up is scored (Asleep must turn off) when awake at least this long;
# the mat's own stage reads awake for 5 to 12 min while its sleep flag still says asleep
LONG_FLAT_MIN = 20  # a loaded stage-15 stretch this long is flagged as uncertain truth
EDGE_ENTRY_MIN = 2  # the first minutes of a stay belong to the entry metric, not to false Away
EDGE_EXIT_MIN = 3  # the first minutes after an exit belong to the exit metric

# ---- targets (seconds) -------------------------------------------------------------------
# Minute rows have a half-minute resolution, and the hub's latches tick once a minute, so
# the stated targets get these allowances. Everything is reported as measured as well.
RESOLUTION_S = 30
TICK_S = 60
TARGET_ENTRY_S = 60 + RESOLUTION_S
TARGET_EXIT_S = 120 + RESOLUTION_S
TARGET_ASLEEP_ON_S = 600 + TICK_S
TARGET_ASLEEP_OFF_S = 300 + TICK_S
TARGET_LIKELY_ON_S = 120 + TICK_S  # no owner target; the push is instant, so one settle + tick
MISSING_AFTER_S = 15 * 60  # nothing shown within this long counts as missed


def local(ts: float, off: float) -> str:
    return (datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=off)).strftime("%m-%d %H:%M")


def local_s(ts: float, off: float) -> str:
    return (datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=off)).strftime("%m-%d %H:%M:%S")


def parse_iso(text: str, off: float) -> float:
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=off)))
    return dt.timestamp()


# =========================================================================================
# Input
# =========================================================================================


@dataclass
class Row:
    t: int
    stage: int
    hr: float | None
    rr: float | None
    press: int | None
    mvt: int | None


@dataclass
class Night:
    mat: str
    night_id: str
    start: int
    end: int
    sleep_start: int | None
    sleep_end: int | None
    in_progress: bool
    rows: list[Row]


@dataclass
class Note:
    mat: str
    start: int
    end: int
    state: str
    text: str


def load_export(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_nights(export: dict[str, Any]) -> dict[str, list[Night]]:
    out: dict[str, list[Night]] = {}
    for mat, block in export["mats"].items():
        nights = []
        for n in block["nights"]:
            s, ser = n["summary"], n["detail"]["series"]
            rows = [
                Row(int(t), int(g), hr, rr, p, mv)
                for t, g, hr, rr, p, mv in zip(
                    ser["t"], ser["stage"], ser["hr"], ser["rr"], ser["press_mean"], ser["mvt_score"]
                )
            ]
            rows.sort(key=lambda r: r.t)
            nights.append(
                Night(
                    mat,
                    s["night_id"],
                    int(s["start_ts"]),
                    int(s["end_ts"]),
                    s.get("sleep_start_ts"),
                    s.get("sleep_end_ts"),
                    bool(s.get("in_progress")),
                    rows,
                )
            )
        nights.sort(key=lambda n: n.start)
        out[mat] = nights
    return out


def load_notes(path: str | Path | None, off: float) -> list[Note]:
    if not path:
        return []
    notes = []
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line, _, text = raw.partition("#")
        parts = line.split()
        if not parts:
            continue
        if len(parts) != 4 or parts[3] not in (AWAY, AWAKE, ASLEEP, "ignore"):
            raise ValueError(f"bad notes line (mat start end away|awake|asleep|ignore): {raw!r}")
        notes.append(Note(parts[0], int(parse_iso(parts[1], off)), int(parse_iso(parts[2], off)), parts[3], text.strip()))
    return notes


# =========================================================================================
# Ground truth
# =========================================================================================


@dataclass
class NightInfo:
    night_id: str
    start: int
    end: int
    empty_pre: int | None = None
    empty_post: int | None = None
    lying: int | None = None  # typical pressure while lying (stage 1-3 median)
    load_thr: int | None = None  # None: weight rule not usable on this night
    weight_rule: bool = False
    contrast: float | None = None
    provisional_from: int | None = None  # rows newer than this came live, no 6-hourly CSV yet
    minutes: int = 0


@dataclass
class MatTruth:
    mat: str
    state: dict[int, str] = field(default_factory=dict)  # minute start -> AWAY/AWAKE/ASLEEP
    rows: dict[int, Row] = field(default_factory=dict)
    load: dict[int, int | None] = field(default_factory=dict)  # pressure above the empty bed
    night_of: dict[int, str] = field(default_factory=dict)
    override: set[int] = field(default_factory=set)  # minutes decided by the notes file
    note_text: dict[int, str] = field(default_factory=dict)  # the note's own words, per such minute
    provisional: set[int] = field(default_factory=set)
    info: dict[str, NightInfo] = field(default_factory=dict)
    night_order: list[str] = field(default_factory=list)


def _median(vals: list[int]) -> float:
    return statistics.median(vals)


def empty_references(rows: list[Row]) -> tuple[int | None, int | None]:
    """Empty-bed pressure before entry and after exit, from the stage-15 rows at the ends.

    Before: the leading empty rows up to the first one that has already started to rise.
    After: the trailing empty rows without the first (it still carries the leaving weight).
    The exit reference is dropped when it sits more than EMPTY_DRIFT_MAX above the entry one:
    that is a person still on the mat (a false exit), not an empty bed.
    """
    pre = post = None
    lead: list[int] = []
    for r in rows:
        if r.stage != NO_PERSON_STAGE or r.press is None:
            break
        if lead and r.press - lead[0] >= 300:
            break
        lead.append(r.press)
    if lead:
        pre = int(_median(lead))
    tail: list[int] = []
    for r in reversed(rows):
        if r.stage != NO_PERSON_STAGE or r.press is None:
            break
        tail.append(r.press)
    tail.reverse()
    if len(tail) >= 4:
        post = int(_median(tail[1:]))
    if post is not None and pre is not None and post > pre + EMPTY_DRIFT_MAX:
        post = None
    return pre, post


def _runs(minutes: list[int], pred) -> list[tuple[int, int]]:
    """Index ranges [i, j) of consecutive minutes (no holes) where pred(minute) holds."""
    out, i = [], 0
    while i < len(minutes):
        if pred(minutes[i]):
            j = i
            while j + 1 < len(minutes) and pred(minutes[j + 1]) and minutes[j + 1] - minutes[j] == 60:
                j += 1
            out.append((i, j + 1))
            i = j + 1
        else:
            i += 1
    return out


def build_night_truth(truth: MatTruth, night: Night, params: dict[str, Any]) -> None:
    rows = night.rows
    if not rows:
        return
    pre, post = empty_references(rows)
    sleepers = [r.press for r in rows if r.stage in (1, 2, 3) and r.press is not None]
    lying = int(_median(sleepers)) if sleepers else None
    ref = pre if pre is not None else post
    info = NightInfo(night.night_id, night.start, night.end, pre, post, lying)
    if ref is not None and lying is not None:
        info.contrast = (lying - ref) / 100
        if lying - ref >= params["min_contrast"]:
            info.weight_rule = True
            info.load_thr = max(params["load_floor"], int(params["load_fraction"] * (lying - ref)))
    t0, t1 = rows[0].t, rows[-1].t

    def empty_at(t: int) -> float | None:
        if pre is not None and post is not None and t1 > t0:
            return pre + (post - pre) * min(1.0, max(0.0, (t - t0) / (t1 - t0)))
        return pre if pre is not None else post

    # One entry per minute from the first to the last row; short holes inherit.
    by_t = {r.t - r.t % 60: r for r in rows}
    first, last = min(by_t), max(by_t)
    present: dict[int, bool] = {}
    known: dict[int, bool] = {}
    prev_present = None
    for m in range(first, last + 60, 60):
        r = by_t.get(m)
        if r is None:
            continue
        e = empty_at(m)
        load = None if (r.press is None or e is None) else int(r.press - e)
        truth.rows[m] = r
        truth.load[m] = load
        loaded = info.weight_rule and load is not None and load >= info.load_thr
        present[m] = r.stage != NO_PERSON_STAGE or loaded
        known[m] = True
    # Holes: short ones inherit the minute before; a long one is away only when both sides are.
    ordered = sorted(present)
    for a, b in zip(ordered, ordered[1:]):
        gap = (b - a) // 60 - 1
        if gap <= 0:
            continue
        if gap <= GAP_FILL_MIN:
            val = present[a]
        elif not present[a] and not present[b]:
            val = False
        else:
            continue
        for k in range(1, gap + 1):
            present[a + 60 * k] = val
            truth.load.setdefault(a + 60 * k, None)
    ordered = sorted(present)
    # A short away run between two present stretches is a weight dropout, not an exit.
    for i, j in _runs(ordered, lambda m: not present[m]):
        if 0 < i and j < len(ordered) and j - i < params["min_away"]:
            if ordered[j] - ordered[j - 1] == 60 and ordered[i] - ordered[i - 1] == 60:
                for m in ordered[i:j]:
                    present[m] = True
    ss, se = night.sleep_start, night.sleep_end
    state: dict[int, str] = {}
    for m in ordered:
        r = by_t.get(m)
        stage = r.stage if r is not None else None
        if not present[m]:
            state[m] = AWAY
        elif ss is not None and se is not None and ss <= m < se and stage in (1, 2, 3):
            state[m] = ASLEEP
        else:
            state[m] = AWAKE
    # Awake runs shorter than WAKE_MIN between sleep are not wake-ups.
    for i, j in _runs(ordered, lambda m: state[m] == AWAKE):
        if 0 < i and j < len(ordered) and j - i < params["wake_min"]:
            before, after = ordered[i - 1], ordered[j]
            if state[before] == ASLEEP and state[after] == ASLEEP and after - before == (j - i + 1) * 60:
                for m in ordered[i:j]:
                    state[m] = ASLEEP
    for m in ordered:
        truth.state[m] = state[m]
        truth.night_of[m] = night.night_id
    info.minutes = len(ordered)
    truth.info[night.night_id] = info
    truth.night_order.append(night.night_id)


def hub_tail_starts(export: dict[str, Any]) -> dict[str, int]:
    """Per mat: rows newer than this reached the hub live only (the newest 6-hourly CSV
    arrived at that time and the mat holds about 10 minutes back), from the hub log."""
    log = export.get("hub_log") or []
    macs = _mat_macs(export)
    out: dict[str, int] = {}
    pat = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?([+-]\d\d:\d\d).*Maint ingested mac=(\S+) type=4 rows=(\d+)")
    for line in log:
        m = pat.match(line if isinstance(line, str) else json.dumps(line))
        if not m:
            continue
        ts = datetime.fromisoformat(m.group(1) + m.group(2)).timestamp()
        for mat, mac in macs.items():
            if mac and mac.lower() == m.group(3).lower() and int(m.group(4)) > 0:
                out[mat] = int(ts) - 600
    return out


def _mat_macs(export: dict[str, Any]) -> dict[str, str]:
    """MAC of each mat, read from the partner MAC that each mat's night report carries."""
    macs: dict[str, str] = {}
    mats = list(export["mats"])
    for mat in mats:
        for n in export["mats"][mat]["nights"]:
            partner = (n["summary"].get("crosstalk") or {}).get("partner_mac")
            if partner:
                others = [o for o in mats if o != mat]
                if len(others) == 1:
                    macs[others[0]] = partner
                break
    return macs


def build_truth(
    nights: dict[str, list[Night]],
    notes: list[Note],
    export: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, MatTruth]:
    p = {
        "load_fraction": LOAD_FRACTION,
        "load_floor": LOAD_FLOOR,
        "min_contrast": MIN_CONTRAST,
        "min_away": MIN_AWAY_MIN,
        "wake_min": WAKE_MIN,
    }
    p.update(params or {})
    tails = hub_tail_starts(export) if export else {}
    out: dict[str, MatTruth] = {}
    for mat, ns in nights.items():
        tr = MatTruth(mat)
        for n in ns:
            if not n.rows or n.rows[0].t - n.rows[0].t % 60 in tr.state:
                continue  # a night that starts inside an earlier one adds nothing
            build_night_truth(tr, n, p)
        tail = tails.get(mat)
        if tail is not None:
            for nid, info in tr.info.items():
                if info.end >= tail:
                    info.provisional_from = tail
            tr.provisional = {m for m, nid in tr.night_of.items() if tr.info[nid].provisional_from and m >= tail}
        for note in notes:
            if note.mat != mat:
                continue
            for m in range(note.start - note.start % 60, note.end, 60):
                if note.state == "ignore":
                    tr.state.pop(m, None)
                    tr.override.discard(m)
                    continue
                tr.state[m] = note.state
                tr.override.add(m)
                tr.note_text[m] = note.text
                tr.provisional.discard(m)
                if m not in tr.night_of:
                    tr.night_of[m] = _nearest_night(tr, m)
        out[mat] = tr
    return out


def _nearest_night(tr: MatTruth, m: int) -> str:
    best = None
    for nid, info in tr.info.items():
        if info.start - 3 * 3600 <= m <= info.end + 6 * 3600:
            if best is None or abs(m - info.end) < abs(m - tr.info[best].end):
                best = nid
    return best or "notes"


# =========================================================================================
# What the system showed
# =========================================================================================


class Timeline:
    """Transitions of one on/off/unavailable entity; ``at(t)`` is the state in force at t."""

    def __init__(self, transitions: Iterable[tuple[float, str]] = ()):
        pts = sorted((float(t), s) for t, s in transitions)
        self.times = [t for t, _ in pts]
        self.values = [s for _, s in pts]

    def at(self, t: float) -> str | None:
        i = bisect.bisect_right(self.times, t) - 1
        return self.values[i] if i >= 0 else None

    def changes(self) -> list[tuple[float, str]]:
        return list(zip(self.times, self.values))

    @property
    def first(self) -> float | None:
        return self.times[0] if self.times else None


@dataclass
class Shown:
    """The live entities of one mat: in_bed, likely_asleep, asleep."""

    in_bed: Timeline
    likely: Timeline
    asleep: Timeline

    def state_at(self, t: float) -> str | None:
        ib = self.in_bed.at(t)
        if ib is None:
            return None
        if ib == UNAVAILABLE or ib not in ("on", "off"):
            return UNAVAILABLE
        if ib == "off":
            return AWAY
        a = self.asleep.at(t)
        if a == UNAVAILABLE:
            return UNAVAILABLE
        return ASLEEP if a == "on" else AWAKE

    def likely_at(self, t: float) -> bool | None:
        v = self.likely.at(t)
        if v in ("on", "off") and self.in_bed.at(t) == "on":
            return v == "on"
        return None


def ha_shown(export: dict[str, Any], prefixes: dict[str, str]) -> dict[str, Shown]:
    hist = export["ha_history"]
    out = {}
    for mat, prefix in prefixes.items():
        def tl(domain_entity: str) -> Timeline:
            key = domain_entity.replace("{p}", prefix)
            return Timeline((datetime.fromisoformat(t).timestamp(), s) for t, s in hist.get(key, []))

        out[mat] = Shown(
            tl("binary_sensor.{p}_in_bed"),
            tl("binary_sensor.{p}_likely_asleep"),
            tl("binary_sensor.{p}_asleep"),
        )
    return out


def detect_prefixes(export: dict[str, Any]) -> list[str]:
    found = []
    for key in export["ha_history"]:
        m = re.fullmatch(r"binary_sensor\.(.+)_in_bed", key)
        if m and m.group(1).endswith("sleep_mat"):
            found.append(m.group(1))
    return sorted(found)


def history_end(export: dict[str, Any]) -> float:
    """The newest instant the export knows about: where "still unavailable" stops counting."""
    best = 0.0
    for series in export["ha_history"].values():
        if series:
            best = max(best, datetime.fromisoformat(series[-1][0]).timestamp())
    for line in export.get("hub_log") or []:
        m = re.match(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?([+-]\d\d:\d\d)", line)
        if m:
            best = max(best, datetime.fromisoformat(m.group(1) + m.group(2)).timestamp())
    return best


# =========================================================================================
# Metrics
# =========================================================================================


@dataclass
class Episode:
    mat: str
    night: str
    kind: str
    start: int
    end: int  # exclusive
    minutes: int
    detail: str = ""
    cause: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Lag:
    mat: str
    night: str
    kind: str  # entry, exit, asleep_on, asleep_off, likely_on, likely_off
    truth_ts: int
    lag_s: float | None  # None: never shown within MISSING_AFTER_S
    target_s: int
    cause: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.lag_s is not None and self.lag_s <= self.target_s


@dataclass
class MatScore:
    mat: str
    scored: dict[int, tuple[str, str]] = field(default_factory=dict)  # minute -> (truth, shown)
    likely: dict[int, tuple[str, bool]] = field(default_factory=dict)
    episodes: list[Episode] = field(default_factory=list)
    lags: list[Lag] = field(default_factory=list)
    unscored_on: list[tuple[int, int]] = field(default_factory=list)  # shown in bed with no mat rows
    night_of: dict[int, str] = field(default_factory=dict)


def since_view(sc: MatScore, since: int) -> MatScore:
    """The same score restricted to what happened at or after ``since`` (epoch seconds)."""
    out = MatScore(sc.mat)
    out.scored = {m: v for m, v in sc.scored.items() if m >= since}
    out.likely = {m: v for m, v in sc.likely.items() if m >= since}
    out.night_of = {m: v for m, v in sc.night_of.items() if m >= since}
    out.episodes = [e for e in sc.episodes if e.start >= since]
    out.lags = [l for l in sc.lags if l.truth_ts >= since]
    out.unscored_on = [(a, b) for a, b in sc.unscored_on if b >= since]
    return out


def shown_minute(shown: Shown, m: int, horizon: float) -> str | None:
    if m + 30 > horizon:
        return None
    return shown.state_at(m + 30)


def score_mat(truth: MatTruth, shown: Shown, horizon: float, partner: tuple[MatTruth, Shown] | None = None) -> MatScore:
    sc = MatScore(truth.mat)
    first = shown.in_bed.first
    for m, t_state in truth.state.items():
        if first is None or m < first:
            continue
        s = shown_minute(shown, m, horizon)
        if s is None:
            continue
        sc.scored[m] = (t_state, s)
        sc.night_of[m] = truth.night_of.get(m, "notes")
        lk = shown.likely_at(m + 30)
        if lk is not None and shown.likely.first is not None and m >= shown.likely.first:
            sc.likely[m] = (t_state, lk)
    minutes = sorted(sc.scored)

    def eps(pred) -> list[tuple[int, int]]:
        return [(minutes[i], minutes[j - 1] + 60) for i, j in _runs(minutes, pred)]

    entry_edge: set[int] = set()
    exit_edge: set[int] = set()
    for m in minutes:
        if truth.state[m] != AWAY and truth.state.get(m - 60, AWAY) == AWAY and m - 60 not in truth.override:
            entry_edge.update(m + 60 * k for k in range(EDGE_ENTRY_MIN))
        if truth.state[m] == AWAY and truth.state.get(m - 60) not in (None, AWAY) and m not in truth.override:
            exit_edge.update(m + 60 * k for k in range(EDGE_EXIT_MIN))
    for kind, pred in (
        ("false_away", lambda m: sc.scored[m][0] != AWAY and sc.scored[m][1] == AWAY and m not in entry_edge),
        ("false_in_bed", lambda m: sc.scored[m][0] == AWAY and sc.scored[m][1] in (AWAKE, ASLEEP) and m not in exit_edge),
        ("false_asleep", lambda m: sc.scored[m][0] == AWAKE and sc.scored[m][1] == ASLEEP),
        ("missed_asleep", lambda m: sc.scored[m][0] == ASLEEP and sc.scored[m][1] == AWAKE),
        ("unavailable_in_bed", lambda m: sc.scored[m][0] != AWAY and sc.scored[m][1] == UNAVAILABLE),
        ("unavailable_away", lambda m: sc.scored[m][0] == AWAY and sc.scored[m][1] == UNAVAILABLE),
    ):
        for a, b in eps(pred):
            nid = sc.night_of.get(a, "notes")
            sc.episodes.append(Episode(truth.mat, nid, kind, a, b, (b - a) // 60))
    add_unscored(sc, truth, shown, horizon)
    add_lags(sc, truth, shown, horizon)
    for ep in sc.episodes:
        explain_episode(ep, truth, shown, partner)
    return sc


def add_unscored(sc: MatScore, truth: MatTruth, shown: Shown, horizon: float) -> None:
    """Stretches the system showed 'in bed' where the export has no mat rows at all."""
    pts = shown.in_bed.changes()
    for (t, v), nxt in zip(pts, pts[1:] + [(horizon, "end")]):
        if v != "on" or nxt[0] - t < 60:
            continue
        start = int(t) - int(t) % 60 + 60
        mins = [m for m in range(start, int(nxt[0]) - 60, 60) if m not in truth.state]
        if len(mins) >= 1 and len(mins) * 60 >= (nxt[0] - t) * 0.9:
            sc.unscored_on.append((int(t), int(nxt[0])))


def _first_change(tl: Timeline, want: set[str], a: float, b: float) -> float | None:
    """First instant in [a, b] when the entity is in one of ``want`` (a itself if already so)."""
    if tl.at(a) in want:
        return a
    for t, v in tl.changes():
        if a < t <= b and v in want:
            return t
    return None


def add_lags(sc: MatScore, truth: MatTruth, shown: Shown, horizon: float) -> None:
    minutes = sorted(truth.state)
    for i, j in _runs(minutes, lambda m: truth.state[m] != AWAY):
        _stay_lags(sc, truth, shown, minutes[i:j], horizon, shown.in_bed.first)


def _stay_lags(sc: MatScore, truth: MatTruth, shown: Shown, run: list[int], horizon: float, first: float | None) -> None:
    ms, me = run[0], run[-1] + 60
    nid = truth.night_of.get(ms, "notes")
    prev = ms - 60
    entry_known = prev in truth.state and truth.state[prev] == AWAY  # a real away minute before
    if entry_known and first is not None and ms >= first and ms + TARGET_ENTRY_S < horizon and prev not in truth.override:
        t = _first_change(shown.in_bed, {"on"}, ms - 300, ms + MISSING_AFTER_S)
        lag = None if t is None else max(0.0, t - ms)
        # shown in bed long before? count as 0
        sc.lags.append(Lag(sc.mat, nid, "entry", ms, lag, TARGET_ENTRY_S))
    nxt = me
    exit_known = nxt in truth.state and truth.state[nxt] == AWAY
    if exit_known and nxt not in truth.override and me + TARGET_EXIT_S < horizon:
        t = _first_change(shown.in_bed, {"off"}, me - 300, me + MISSING_AFTER_S)
        lag = None if t is None else max(0.0, t - me)
        sc.lags.append(Lag(sc.mat, nid, "exit", me, lag, TARGET_EXIT_S))
    # sleep episodes and wake-ups inside the stay
    for i, j in _runs(run, lambda m: truth.state[m] == ASLEEP):
        a, b = run[i], run[j - 1] + 60
        if (b - a) // 60 < MIN_SLEEP_EPISODE_MIN:
            continue
        if a + TARGET_ASLEEP_ON_S + 60 > horizon:
            continue
        for kind, tl_pick, target in (("asleep_on", shown.asleep, TARGET_ASLEEP_ON_S), ("likely_on", shown.likely, TARGET_LIKELY_ON_S)):
            if tl_pick.at(a) not in ("on", "off"):
                continue  # entity did not exist or was unavailable at that moment
            t = _first_change(tl_pick, {"on"}, a, min(b, a + MISSING_AFTER_S + 1800))
            if tl_pick.at(a) == "on" and shown.in_bed.at(a) != "on":
                t = None  # stale 'on' from before the stay does not count
            lag = None if t is None else max(0.0, t - a)
            sc.lags.append(Lag(sc.mat, nid, kind, a, lag, target))
        # the wake-up that ends the episode, when the stay goes on awake afterwards
        if b < me and truth.state.get(b) == AWAKE:
            k = j
            while k < len(run) and truth.state[run[k]] == AWAKE:
                k += 1
            awake_min = k - j
            if awake_min >= WAKE_SCORE_MIN and b + TARGET_ASLEEP_OFF_S < horizon:
                for kind, tl_pick, target in (("asleep_off", shown.asleep, TARGET_ASLEEP_OFF_S), ("likely_off", shown.likely, TARGET_ASLEEP_OFF_S)):
                    if tl_pick.at(b - 1) != "on":
                        continue
                    t = _first_change(tl_pick, {"off", UNAVAILABLE}, b, b + MISSING_AFTER_S)
                    lag = None if t is None else max(0.0, t - b)
                    sc.lags.append(Lag(sc.mat, nid, kind, b, lag, target))


# ---- explaining the misses ---------------------------------------------------------------


def _row_facts(truth: MatTruth, a: int, b: int) -> dict[str, Any]:
    ms = [m for m in range(a, b, 60) if m in truth.rows]
    rows = [truth.rows[m] for m in ms]
    loads = [truth.load.get(m) for m in ms if truth.load.get(m) is not None]
    stages: dict[int, int] = {}
    for r in rows:
        stages[r.stage] = stages.get(r.stage, 0) + 1
    return {
        "rows": len(rows),
        "load_min": min(loads) / 100 if loads else None,
        "load_med": statistics.median(loads) / 100 if loads else None,
        "load_max": max(loads) / 100 if loads else None,
        "stages": stages,
        "hr_valid": sum(1 for r in rows if r.hr),
    }


def _facts_text(f: dict[str, Any]) -> str:
    if not f["rows"]:
        return "no mat rows"
    st = ", ".join(f"stage {k} x{v}" for k, v in sorted(f["stages"].items()))
    load = "" if f["load_med"] is None else f"load {f['load_min']:.0f} to {f['load_max']:.0f} mmHg (median {f['load_med']:.0f}), "
    return f"{load}{st}, heart rate on {f['hr_valid']} of {f['rows']}"


def explain_episode(ep: Episode, truth: MatTruth, shown: Shown, partner: tuple[MatTruth, Shown] | None) -> None:
    f = _row_facts(truth, ep.start, ep.end)
    ep.extra["facts"] = f
    ep.detail = _facts_text(f)
    notes = bool(set(range(ep.start, ep.end, 60)) & truth.override)
    before = shown.in_bed.at(ep.start - 1)
    changes = shown.in_bed.changes()
    last_on = max((t for t, v in changes if v == "on" and t <= ep.start + 30), default=None)
    last_off = max((t for t, v in changes if v == "off" and t <= ep.start + 30), default=None)
    first3 = [truth.rows.get(m) for m in range(ep.start, ep.start + 180, 60)]
    first3 = [r for r in first3 if r is not None]
    if ep.kind == "false_away":
        if before == UNAVAILABLE:
            ep.cause = "state rebuilt as away after an unavailable gap (restart or silent mat)"
        elif last_on is not None and last_off is not None and last_off > last_on and last_off - last_on <= 8 * 60 and (ep.start - last_on) <= 8 * 60 and first3 and all(r.stage == NO_PERSON_STAGE for r in first3):
            ep.cause = "B20: back in bed, first minutes uploaded as empty ended the stay"
        elif first3 and sum(r.stage == NO_PERSON_STAGE for r in first3) >= 2 and (f["load_med"] or 0) > 0:
            ep.cause = "B17: sitting up on the mat lost the heartbeat, the mat reported out of bed"
        elif f["rows"] and (f["stages"].get(NO_PERSON_STAGE, 0) < f["rows"] / 2) and (f["load_med"] or 0) >= 1500:
            ep.cause = "stay ended by the hub while the mat's rows show the sleeper (stale or late rows, B20 family)"
        elif notes and not f["rows"]:
            ep.cause = "owner-reported in bed; no mat rows for these minutes"
        else:
            ep.cause = "unclassified, read the rows"
        if ep.minutes >= LONG_FLAT_MIN and f["stages"].get(NO_PERSON_STAGE, 0) >= 0.9 * max(f["rows"], 1) and not notes:
            ep.cause += " [truth uncertain: a long flat load with no heartbeat could be someone sitting on the edge or an object]"
    elif ep.kind == "false_asleep":
        mirror = _partner_mirror_share(truth, partner, ep.start, ep.end)
        if mirror >= 0.6:
            ep.cause = f"B5: this mat carried the partner's heart and breathing rate on {mirror:.0%} of minutes"
        elif notes:
            why = truth.note_text.get(ep.start - ep.start % 60, "")
            ep.cause = "owner-reported awake; the mat data read as asleep" + (f" ({why})" if why else "")
        else:
            ep.cause = "shown asleep while the mat's data says awake: its awake push had not arrived, or is inside the 5 min confirm (B8/B4)"
    elif ep.kind == "missed_asleep":
        if ep.minutes <= 12 and truth.state.get(ep.start - 60) != ASLEEP:
            ep.cause = "sleep onset: Asleep waits 10 min after the mat's asleep push (by design)"
        elif shown.likely.at(ep.start + 30) not in ("on", "off"):
            ep.cause = "firmware without the sleep push: Asleep followed the uploaded rows, which arrive 10 to 40 min late"
        elif shown.likely_at(ep.start + 30) is False:
            ep.cause = "no asleep push accepted (B4/B7 pattern) or still waiting for the 10 min confirm"
        else:
            ep.cause = "asleep push on but not confirmed"
    elif ep.kind == "unavailable_in_bed":
        prev = shown.in_bed.at(ep.start - 1)
        if prev == "off":
            ep.cause = "no contact after a stay the hub ended early (empty bed expected to check in, B20)"
        elif prev == "on":
            ep.cause = "no contact for 45 min while occupied (silent mat or hub restart)"
        else:
            ep.cause = "restart gap"
    elif ep.kind == "false_in_bed":
        ep.cause = "bed shown occupied after the mat's weight and stage say empty"
    elif ep.kind == "unavailable_away":
        ep.cause = "unavailable while the bed was empty"


def _partner_mirror_share(truth: MatTruth, partner: tuple[MatTruth, Shown] | None, a: int, b: int) -> float:
    if partner is None:
        return 0.0
    ptruth = partner[0]
    n = hit = 0
    for m in range(a, b, 60):
        r, p = truth.rows.get(m), ptruth.rows.get(m)
        if r is None or p is None or r.hr is None or p.hr is None or r.rr is None or p.rr is None:
            continue
        n += 1
        if abs(r.hr - p.hr) <= 3.0 and abs(r.rr - p.rr) <= 1.5:
            hit += 1
    return hit / n if n else 0.0


def explain_lag(lag: Lag, truth: MatTruth, shown: Shown) -> None:
    if lag.ok:
        return
    ts = lag.truth_ts
    state = shown.state_at(ts + 30)
    if lag.kind in ("asleep_on", "likely_on"):
        lk_lag = None
        t = _first_change(shown.likely, {"on"}, ts, ts + MISSING_AFTER_S + 1800)
        if t is not None:
            lk_lag = t - ts
        if state == UNAVAILABLE:
            lag.cause = "unavailable at the onset (restart gap or silent mat)"
        elif state == AWAY:
            lag.cause = "shown away at the onset (false away)"
        elif lag.kind == "asleep_on" and lk_lag is not None and lk_lag <= TARGET_LIKELY_ON_S + 60:
            lag.cause = "design: push on time, the 10 min confirm plus a tick runs over" if lag.lag_s and lag.lag_s <= TARGET_ASLEEP_ON_S + 120 else "asleep push was on time but withdrawn or re-sent, so the 10 min confirm restarted"
        elif lk_lag is None:
            lag.cause = "no asleep push accepted at all (B4 pattern or partner signal)"
        else:
            lag.cause = f"asleep push {lk_lag / 60:.0f} min late (hub fallback from rows or B4)"
    elif lag.kind in ("asleep_off", "likely_off"):
        if lag.lag_s is None:
            lag.cause = "no awake push before bed exit (B8)"
        else:
            lag.cause = "awake push late or confirm delay"
    elif lag.kind == "entry":
        lag.cause = "entry shown late" if lag.lag_s is not None else "bed entry never shown"
    elif lag.kind == "exit":
        lag.cause = "exit shown late" if lag.lag_s is not None else "bed exit never shown"
    f = _row_facts(truth, ts, ts + 300)
    lag.detail = _facts_text(f)


# =========================================================================================
# Report
# =========================================================================================


def _pct(a: int, b: int) -> str:
    return "n/a" if b == 0 else f"{100 * a / b:.1f}%"


def mat_summary(sc: MatScore, night: str | None = None) -> dict[str, Any]:
    scored = {m: v for m, v in sc.scored.items() if night is None or sc.night_of.get(m) == night}
    conf: dict[tuple[str, str], int] = {}
    for t, s in scored.values():
        conf[(t, s)] = conf.get((t, s), 0) + 1
    lags = [l for l in sc.lags if night is None or l.night == night]
    eps = [e for e in sc.episodes if night is None or e.night == night]

    def lag_stats(kind: str) -> dict[str, Any]:
        ls = [l for l in lags if l.kind == kind]
        ok = sum(1 for l in ls if l.ok)
        vals = [l.lag_s for l in ls if l.lag_s is not None]
        return {
            "n": len(ls),
            "ok": ok,
            "missed": sum(1 for l in ls if l.lag_s is None),
            "median_s": statistics.median(vals) if vals else None,
            "max_s": max(vals) if vals else None,
        }

    in_bed_truth = sum(v for (t, _), v in conf.items() if t != AWAY)
    fa = [e for e in eps if e.kind == "false_away"]
    return {
        "minutes_scored": len(scored),
        "confusion": {f"{t}>{s}": v for (t, s), v in sorted(conf.items())},
        "in_bed_minutes": in_bed_truth,
        "false_away_episodes": len(fa),
        "false_away_minutes": sum(e.minutes for e in fa),
        "unavailable_in_bed_minutes": sum(e.minutes for e in eps if e.kind == "unavailable_in_bed"),
        "false_asleep_minutes": sum(e.minutes for e in eps if e.kind == "false_asleep"),
        "missed_asleep_minutes": sum(e.minutes for e in eps if e.kind == "missed_asleep"),
        "false_in_bed_minutes": sum(e.minutes for e in eps if e.kind == "false_in_bed"),
        "lags": {k: lag_stats(k) for k in ("entry", "exit", "asleep_on", "asleep_off", "likely_on", "likely_off")},
    }


def _fmt_s(v: float | None) -> str:
    return "never" if v is None else (f"{v / 60:.1f} min" if v >= 90 else f"{v:.0f} s")


def format_scorecard(scores: dict[str, MatScore], truths: dict[str, MatTruth], off: float, title: str, full: bool = True, causes: bool = True) -> str:
    out: list[str] = [f"== {title} =="]
    tz = f"UTC{off:+g}"
    for mat, sc in scores.items():
        tr = truths[mat]
        s = mat_summary(sc)
        out.append("")
        out.append(f"-- {mat} mat ({s['minutes_scored']} minutes scored, {s['in_bed_minutes']} of them in bed; times {tz}) --")
        rows = []
        L = s["lags"]

        def lagrow(label: str, kind: str, target: str) -> None:
            d = L[kind]
            if d["n"] == 0:
                rows.append((label, "no events", target, "-"))
                return
            rows.append((label, f"{d['ok']}/{d['n']} on time, median {_fmt_s(d['median_s'])}, max {_fmt_s(d['max_s'])}, missed {d['missed']}", target, "met" if d["ok"] == d["n"] else "NOT met"))

        lagrow("Entry shown", "entry", "within 1 min")
        lagrow("Exit shown", "exit", "within 2 min")
        rows.append(("False Away while in bed", f"{s['false_away_episodes']} episodes, {s['false_away_minutes']} min", "0", "met" if not s["false_away_episodes"] else "NOT met"))
        lagrow("Asleep turns on", "asleep_on", "within 10 min of onset")
        lagrow("Asleep turns off", "asleep_off", "within 5 min of waking")
        lagrow("Likely asleep turns on (info)", "likely_on", "none set")
        lagrow("Likely asleep turns off (info)", "likely_off", "none set")
        rows.append(("Unavailable while in bed", f"{s['unavailable_in_bed_minutes']} min", "0", "met" if not s["unavailable_in_bed_minutes"] else "NOT met"))
        rows.append(("Shown asleep, really awake", f"{s['false_asleep_minutes']} min", "-", "-"))
        rows.append(("Shown awake, really asleep", f"{s['missed_asleep_minutes']} min", "-", "-"))
        rows.append(("Shown in bed, really away", f"{s['false_in_bed_minutes']} min", "-", "-"))
        w = max(len(r[0]) for r in rows)
        w2 = max(len(r[1]) for r in rows)
        w3 = max(len(r[2]) for r in rows)
        for r in rows:
            out.append(f"  {r[0]:<{w}}  {r[1]:<{w2}}  target {r[2]:<{w3}}  {r[3]}")
        conf = s["confusion"]
        out.append("  Minutes, truth > shown: " + ", ".join(f"{k.replace('>', ' > ')} {v}" for k, v in conf.items()))
        prov = [m for m in tr.provisional if m in sc.scored]
        if prov:
            out.append(f"  Provisional truth (live rows only, no 6-hourly CSV yet): {len(prov)} min")
        weak = [i.night_id for i in tr.info.values() if not i.weight_rule]
        if weak:
            out.append(f"  Weight rule off (lying load under 20 mmHg or no empty reference; stage only): {', '.join(weak)}")
        if sc.unscored_on:
            tot = sum(b - a for a, b in sc.unscored_on) // 60
            out.append(f"  Shown in bed with no mat rows to judge ({len(sc.unscored_on)} stretches, {tot} min): " + "; ".join(f"{local(a, off)} to {local(b, off)}" for a, b in sc.unscored_on[:8]))
        if not full:
            continue
        out.append("  Per night (minutes scored, false away, unavailable in bed, false asleep, missed asleep, entry/exit/asleep-on ok):")
        for nid in tr.night_order + (["notes"] if any(v == "notes" for v in sc.night_of.values()) else []):
            n = mat_summary(sc, nid)
            if not n["minutes_scored"]:
                continue
            Ln = n["lags"]
            out.append(
                f"    {nid:<16} {n['minutes_scored']:>4} min  false-away {n['false_away_episodes']}/{n['false_away_minutes']:>3}  "
                f"unavail {n['unavailable_in_bed_minutes']:>3}  false-asleep {n['false_asleep_minutes']:>3}  missed-asleep {n['missed_asleep_minutes']:>3}  "
                f"entry {Ln['entry']['ok']}/{Ln['entry']['n']}  exit {Ln['exit']['ok']}/{Ln['exit']['n']}  asleep-on {Ln['asleep_on']['ok']}/{Ln['asleep_on']['n']}  asleep-off {Ln['asleep_off']['ok']}/{Ln['asleep_off']['n']}"
            )
    out.append("")
    if full:
        out.extend(_episode_lists(scores, truths, off))
    out.extend(_ranking(scores, causes))
    return "\n".join(out)


def _episode_lists(scores: dict[str, MatScore], truths: dict[str, MatTruth], off: float) -> list[str]:
    out: list[str] = []
    labels = {
        "false_away": "False Away while in bed",
        "unavailable_in_bed": "Unavailable while in bed",
        "false_asleep": "Shown asleep while awake in bed",
        "missed_asleep": "Shown awake while asleep",
        "false_in_bed": "Shown in bed while away",
    }
    for kind, label in labels.items():
        eps = [e for sc in scores.values() for e in sc.episodes if e.kind == kind and (e.minutes >= (3 if kind in ("false_asleep", "missed_asleep") else 1))]
        out.append(f"## {label} ({len(eps)} episodes)")
        for e in sorted(eps, key=lambda e: (e.mat, e.start)):
            out.append(f"  {e.mat:<5} {local(e.start, off)} to {local(e.end, off)} ({e.minutes} min): {e.detail}")
            out.append(f"        cause: {e.cause}")
        out.append("")
    late = [l for sc in scores.values() for l in sc.lags if not l.ok]
    for l in late:
        explain_lag(l, truths[l.mat], _SHOWN_FOR_LAGS[l.mat])
    out.append(f"## Late or missed events ({len(late)})")
    names = {"entry": "entry", "exit": "exit", "asleep_on": "Asleep on", "asleep_off": "Asleep off", "likely_on": "Likely asleep on", "likely_off": "Likely asleep off"}
    for l in sorted(late, key=lambda l: (l.mat, l.truth_ts)):
        if l.kind in ("likely_on", "likely_off") and not l.lag_s is None and l.lag_s < 15 * 60:
            pass
        out.append(f"  {l.mat:<5} {names[l.kind]:<16} truth {local(l.truth_ts, off)}: shown {_fmt_s(l.lag_s)} late (target {_fmt_s(l.target_s)}); {l.detail}")
        out.append(f"        cause: {l.cause}")
    out.append("")
    return out


_SHOWN_FOR_LAGS: dict[str, Shown] = {}


def _ranking(scores: dict[str, MatScore], causes: bool = True) -> list[str]:
    tot: dict[str, int] = {}
    cause: dict[str, int] = {}
    for sc in scores.values():
        for e in sc.episodes:
            tot[e.kind] = tot.get(e.kind, 0) + e.minutes
            key = f"{e.kind}: {e.cause}"
            cause[key] = cause.get(key, 0) + e.minutes
    out = ["## Wrong minutes by kind (both mats)"]
    for k, v in sorted(tot.items(), key=lambda kv: -kv[1]):
        out.append(f"  {k:<20} {v:>5} min")
    if not causes:
        return out
    out.append("## Biggest error sources by minutes")
    for k, v in sorted(cause.items(), key=lambda kv: -kv[1])[:8]:
        out.append(f"  {v:>5} min  {k}")
    return out


def run_score(
    export: dict[str, Any],
    notes: list[Note],
    shown: dict[str, Shown],
    horizon: float,
    params: dict[str, Any] | None = None,
) -> tuple[dict[str, MatScore], dict[str, MatTruth]]:
    nights = load_nights(export)
    truths = build_truth(nights, notes, export, params)
    mats = list(truths)
    scores = {}
    for mat in mats:
        other = [o for o in mats if o != mat]
        partner = (truths[other[0]], shown[other[0]]) if other else None
        scores[mat] = score_mat(truths[mat], shown[mat], horizon, partner)
    _SHOWN_FOR_LAGS.clear()
    _SHOWN_FOR_LAGS.update(shown)
    return scores, truths


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", help="export JSON (mats, ha_history, hub_log)")
    ap.add_argument("--notes", help="ground-truth intervals file")
    ap.add_argument("--entity-prefix", action="append", default=[], metavar="MAT=PREFIX", help="entity prefix of a mat, e.g. right=bedroom_x_sleep_mat (default: auto when unambiguous)")
    ap.add_argument("--utc-offset", type=float, default=0.0, help="hours; shown times and notes without offset")
    ap.add_argument("--since", help="ISO time: the headline scorecard covers this time on (e.g. the nights of the current build)")
    ap.add_argument("--load-fraction", type=float, default=LOAD_FRACTION, help=f"share of the lying load that counts as someone on the mat (default {LOAD_FRACTION})")
    ap.add_argument("--load-floor", type=int, default=LOAD_FLOOR, help=f"smallest load over empty that counts, mmHg x 100 (default {LOAD_FLOOR})")
    ap.add_argument("--replay", action="store_true", help="also score a replay of the hub code on the same rows")
    ap.add_argument("--engine-root", help="checkout whose custom_components/openthings is replayed (default: this one)")
    ap.add_argument("--json", help="write the numbers as JSON to this file")
    args = ap.parse_args(argv)

    export = load_export(args.export)
    off = args.utc_offset
    prefixes = dict(p.split("=", 1) for p in args.entity_prefix)
    if not prefixes:
        found = detect_prefixes(export)
        mats = list(export["mats"])
        if len(found) != len(mats):
            sys.exit(f"cannot match entities to mats automatically ({found}); pass --entity-prefix MAT=PREFIX")
        sys.exit("pass --entity-prefix MAT=PREFIX for each mat; entity prefixes in the export: " + ", ".join(found))
    notes = load_notes(args.notes, off)
    horizon = history_end(export)
    shown = ha_shown(export, prefixes)
    params = {"load_fraction": args.load_fraction, "load_floor": args.load_floor}
    scores, truths = run_score(export, notes, shown, horizon, params)
    result: dict[str, Any] = {}
    since = int(parse_iso(args.since, off)) if args.since else None
    if since is not None:
        view = {m: since_view(sc, since) for m, sc in scores.items()}
        print(format_scorecard(view, truths, off, f"What Home Assistant showed, since {args.since}"))
        print()
        print(format_scorecard(scores, truths, off, "What Home Assistant showed, every night in the export", full=False))
        result["ha_since"] = {m: mat_summary(s) for m, s in view.items()}
    else:
        print(format_scorecard(scores, truths, off, "What Home Assistant showed"))
    result["ha"] = {m: mat_summary(s) for m, s in scores.items()}
    if args.replay:
        from bed_state_replay import replay_report

        text, rep = replay_report(export, notes, prefixes, shown, horizon, truths, off, args.engine_root, since)
        print()
        print(text)
        result["replay"] = rep
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
