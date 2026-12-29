"""Replay of the hub's live bed-state code on the rows of an export (see docs/BED_STATE.md).

``bed_state_score.py --replay`` calls :func:`replay_report`. The real ``SleepEngine`` and
``dual_mat_fusion.live_partner_signal`` run on the exported rows and events, driven in the
same order ``hub.py`` drives them, and the resulting in_bed / likely_asleep / asleep
timelines are scored exactly like the Home Assistant history. The result says how much of
what Home Assistant showed this code explains, and where it cannot.

What is reconstructed, and how well (the report repeats this):

* Rows: the export's per-minute rows, fed through ``ingest_storewamhf``. When Home Assistant
  history has the mat pressure sensor, the time each row reached the hub is read from its
  updates (the sensor shows the newest row of every upload); other rows get a modelled time
  (idle rows a minute after their minute, occupied rows ten minutes plus one upload slot).
* Events (in bed, out of bed, asleep, awake push): exact where the hub log has them (the log
  window); elsewhere rebuilt from the Home Assistant transitions, which cannot tell an event
  from a row-derived change.
* Not replayed: the 6-hourly CSV uploads, hub restarts, activity/summary uploads, and the mat going silent (Home Assistant's own unavailable stretches are copied in). The export
  series are the finished (fused) nights, so the live path here sees corrected stages.

The hub is not imported (it needs Home Assistant): :class:`HubModel` mirrors its live paths
(``_handle_event``, ``_handle_maint``, ``_handle_measure``, ``_tick_sleep``,
``_refresh_partner_signal``, the 60 s ``_check_mat_staleness`` timer).
"""

from __future__ import annotations

import bisect
import importlib
import re
import sys
import types
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import bed_state_score as sc

EVENT_IN_BED, EVENT_OUT_OF_BED, EVENT_ASLEEP, EVENT_AWAKE = 74, 75, 76, 77
ROW_TYPES = [44, 11, 57, 66, 206]  # stage, heart rate, breathing rate, pressure, movement
IDLE_ARRIVAL_S = 60  # fallback: an idle (stage 15) row reaches the hub this long after its minute
OCCUPIED_ARRIVAL_S = 720  # fallback: ten minutes for the firmware to finish the row plus an upload slot


# =========================================================================================
# Loading the engine of a checkout
# =========================================================================================


@dataclass
class Engine:
    SleepEngine: Any
    live_partner_signal: Any
    root: Path
    live_left_since: Any = None  # only in versions before 0.14.0


def load_engine(root: str | Path | None) -> Engine:
    """Import the integration's pure-logic modules without Home Assistant.

    ``custom_components`` and ``custom_components.openthings`` are registered as bare
    namespace packages (the way ``tests/conftest.py`` does), so ``sleep_engine``,
    ``dual_mat_fusion`` load from the checkout at ``root``.
    """
    root = Path(root) if root else Path(__file__).resolve().parents[1]
    pkg = root / "custom_components" / "openthings"
    if not (pkg / "sleep_engine.py").is_file():
        raise SystemExit(f"no custom_components/openthings/sleep_engine.py under {root}")
    for name in [n for n in sys.modules if n == "custom_components" or n.startswith("custom_components.")]:
        del sys.modules[name]
    for name, path in (("custom_components", root / "custom_components"), ("custom_components.openthings", pkg)):
        mod = types.ModuleType(name)
        mod.__path__ = [str(path)]
        sys.modules[name] = mod
    sys.path.insert(0, str(root))
    try:
        engine = importlib.import_module("custom_components.openthings.sleep_engine")
        fusion = importlib.import_module("custom_components.openthings.dual_mat_fusion")
    finally:
        sys.path.remove(str(root))
    return Engine(engine.SleepEngine, fusion.live_partner_signal, root, getattr(fusion, "live_left_since", None))


# =========================================================================================
# Reconstructing what reached the hub
# =========================================================================================

_LOG_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?)([+-]\d\d:\d\d)")


def _log_time(line: str) -> float | None:
    m = _LOG_TS.match(line)
    return datetime.fromisoformat(m.group(1) + m.group(2)).timestamp() if m else None


@dataclass
class HubLog:
    first: float | None
    last: float | None
    start: float | None  # when the hub started (its 60 s timer phase)
    events: dict[str, list[tuple[float, int, int]]]  # mat -> (arrival, type, epoch)
    maints: dict[str, list[float]]  # mat -> arrival of every maint upload (it ticks the hub)


def parse_hub_log(export: dict[str, Any]) -> HubLog:
    macs = {mac.lower(): mat for mat, mac in sc._mat_macs(export).items() if mac}
    events: dict[str, list[tuple[float, int, int]]] = {m: [] for m in export["mats"]}
    maints: dict[str, list[float]] = {m: [] for m in export["mats"]}
    first = last = start = None
    for line in export.get("hub_log") or []:
        ts = _log_time(line)
        if ts is None:
            continue
        first = ts if first is None else first
        last = ts
        if "hub listening" in line:
            start = ts
        m = re.search(r"Event ingested mac=(\S+) type=(\d+) .*?epoch=(\d+)", line)
        if m and m.group(1).lower() in macs:
            events[macs[m.group(1).lower()]].append((ts, int(m.group(2)), int(m.group(3))))
        m = re.search(r"Maint ingested mac=(\S+) type=(\d+)", line)
        if m and m.group(1).lower() in macs:
            maints[macs[m.group(1).lower()]].append(ts)
    return HubLog(first, last, start, events, maints)


def push_epoch(arrival: float) -> int:
    """The asleep/awake push carries the minute before the one it arrives in (seen in the hub log)."""
    return int(arrival) - int(arrival) % 60 - 60


def ha_events(export: dict[str, Any], prefix: str, log: HubLog) -> tuple[list[tuple[float, int, int]], int]:
    """Events rebuilt from Home Assistant transitions outside the hub log window."""
    hist = export["ha_history"]

    def series(kind: str) -> list[tuple[float, str]]:
        return [(datetime.fromisoformat(t).timestamp(), s) for t, s in hist.get(f"binary_sensor.{prefix}_{kind}", [])]

    def in_window(t: float) -> bool:
        return log.first is not None and log.first <= t <= (log.last or t)

    in_bed = series("in_bed")
    unavailable = [t for t, s in in_bed if s == sc.UNAVAILABLE]
    out: list[tuple[float, int, int]] = []
    prev = None
    for t, s in in_bed:
        if s in ("on", "off") and prev in ("on", "off") and s != prev and not in_window(t):
            out.append((t, EVENT_IN_BED if s == "on" else EVENT_OUT_OF_BED, int(t)))
        prev = s
    ends = [t for t, s in in_bed if s == "off"]
    prev = None
    for t, s in series("likely_asleep"):
        if s in ("on", "off") and prev in ("on", "off") and s != prev and not in_window(t):
            if s == "on":
                out.append((t, EVENT_ASLEEP, push_epoch(t)))
            elif not any(abs(t - e) <= 5 for e in ends) and not any(abs(t - u) <= 5 for u in unavailable):
                out.append((t, EVENT_AWAKE, push_epoch(t)))
        prev = s
    return sorted(out), len(unavailable)


def silent_intervals(export: dict[str, Any], prefix: str, horizon: float) -> list[tuple[float, float]]:
    """Stretches where the in-bed entity was unavailable for at least a minute (not restart blips)."""
    rows = [(datetime.fromisoformat(t).timestamp(), s) for t, s in export["ha_history"].get(f"binary_sensor.{prefix}_in_bed", [])]
    out = []
    for i, (t, s) in enumerate(rows):
        if s == sc.UNAVAILABLE:
            end = rows[i + 1][0] if i + 1 < len(rows) else horizon
            if end - t >= 60:
                out.append((t, end))
    return out


def push_from(export: dict[str, Any], prefix: str) -> float | None:
    """First moment the likely-asleep entity existed (the mat had push-capable firmware)."""
    for t, s in export["ha_history"].get(f"binary_sensor.{prefix}_likely_asleep", []):
        if s in ("on", "off"):
            return datetime.fromisoformat(t).timestamp()
    return None


def row_arrivals(
    rows: list[sc.Row], updates: list[tuple[float, float]]
) -> tuple[dict[int, float], int, int, list[tuple[float, float]]]:
    """Time each row reached the hub.

    ``updates`` are the Home Assistant mat-pressure updates (time, mmHg to 1 decimal); each
    shows the newest row of one upload, so every older row not yet seen arrived then.
    Returns (arrival by row time, rows from updates, rows from the fallback model, the
    updates that matched no row).
    """
    by_value: dict[float, list[int]] = {}
    for r in rows:
        if r.press is not None:
            by_value.setdefault(round(r.press / 100.0, 1), []).append(r.t)
    stage = {r.t: r.stage for r in rows}
    times = [r.t for r in rows]
    arrival: dict[int, float] = {}
    last_i = -1
    matched = 0
    unmatched: list[tuple[float, float]] = []
    for u, v in sorted(updates):
        cands = by_value.get(round(v, 1), [])
        best = None
        for t in reversed(cands[bisect.bisect_left(cands, u - 2600): bisect.bisect_right(cands, u - 50)]):
            lag = u - t
            ok = (50 <= lag <= 400) if stage[t] == 15 else (560 <= lag <= 2600)
            if ok and bisect.bisect_left(times, t) > last_i:
                best = t
                break
        if best is None:
            unmatched.append((u, v))
            continue
        i = bisect.bisect_left(times, best)
        for j in range(last_i + 1, i + 1):
            arrival.setdefault(times[j], u)
        last_i = i
        matched += 1
    modelled = 0
    out: dict[int, float] = {}
    for r in rows:
        if r.t in arrival:
            out[r.t] = arrival[r.t]
        else:
            out[r.t] = r.t + (IDLE_ARRIVAL_S if r.stage == 15 else OCCUPIED_ARRIVAL_S)
            modelled += 1
    return out, len(rows) - modelled, modelled, unmatched


SYNTH_FILL_MAX_S = 600  # idle rows are made up for at most this long before an upload


def idle_rows_between_nights(
    nights: list[sc.Night], unmatched: list[tuple[float, float]]
) -> tuple[list[sc.Row], dict[int, float]]:
    """Idle (stage 15) rows the export does not carry, rebuilt from the pressure updates.

    The export's series stop at the end of each night, but the mat keeps uploading idle rows,
    the newest being the minute of the upload itself. An idle row decides presence (an empty
    row ends a stay after the grace period), so the hub needs them. Each pressure update that
    matched no exported row, outside every night's span, stands for the idle minutes since
    the previous one, all with that update's pressure.
    """
    spans = [(n.rows[0].t, n.rows[-1].t) for n in nights if n.rows]
    have = {r.t for n in nights for r in n.rows}
    rows: list[sc.Row] = []
    arrival: dict[int, float] = {}
    last = None
    for u, v in unmatched:
        newest = int(u) - int(u) % 60
        if any(a <= newest <= b for a, b in spans):
            continue
        first = newest if last is None or newest - last > SYNTH_FILL_MAX_S else last + 60
        for t in range(first, newest + 1, 60):
            if t in have or t in arrival or any(a <= t <= b for a, b in spans):
                continue
            rows.append(sc.Row(t, 15, None, None, int(round(v * 100)), None))
            arrival[t] = u
        last = newest
    return rows, arrival


def collect_rows(nights: list[sc.Night]) -> list[sc.Row]:
    seen: dict[int, sc.Row] = {}
    for n in nights:
        for r in n.rows:
            seen.setdefault(r.t, r)
    return [seen[t] for t in sorted(seen)]


# =========================================================================================
# The hub
# =========================================================================================


class HubModel:
    """Two mats on one bed, driven the way ``hub.py`` drives them."""

    def __init__(
        self,
        engine: Engine,
        mats: list[str],
        push_start: dict[str, float | None],
        silent: dict[str, list[tuple[float, float]]],
        stay_end_start: dict[str, float] | None = None,
    ) -> None:
        self.e = engine
        self.stay_end_start = stay_end_start or {}
        self.silent = silent
        self.engines = {m: engine.SleepEngine() for m in mats}
        self.last_seen = {m: 0.0 for m in mats}
        self.push_start = push_start
        self.now = 0.0
        self.timelines: dict[str, dict[str, list[tuple[float, str]]]] = {
            m: {"in_bed": [], "likely": [], "asleep": [], "bed": []} for m in mats
        }

    def partner(self, mat: str) -> str | None:
        others = [m for m in self.engines if m != mat]
        return others[0] if len(others) == 1 else None

    # hub._tick_sleep and hub._refresh_partner_signal
    def tick_sleep(self, mat: str) -> None:
        eng = self.engines[mat]
        start = self.push_start.get(mat)
        eng.set_sleep_push_supported(start is not None and self.now >= start)
        eng.mat_ends_stay = self.now >= self.stay_end_start.get(mat, float("inf"))
        self.refresh_partner_signal(mat)
        eng.tick(int(self.now))

    def refresh_partner_signal(self, mat: str) -> None:
        other = self.partner(mat)
        if other is None:
            self.engines[mat].set_partner_signal(False)
            return
        for a, b in ((mat, other), (other, mat)):
            self.engines[a].partner_in_bed = self.engines[b].in_bed
            self.engines[a].set_partner_signal(self.e.live_partner_signal(self.engines[a], self.engines[b]))
            if self.e.live_left_since is not None:
                self.engines[a].set_left_since(self.e.live_left_since(self.engines[a], self.engines[b]))

    def event(self, mat: str, etype: int, epoch: int) -> None:  # hub._handle_event
        self.tick_sleep(mat)
        self.engines[mat].ingest_event(etype, epoch)
        self.tick_sleep(mat)
        self.last_seen[mat] = self.now

    def maint(self, mat: str) -> None:  # hub._handle_maint (CSV rows are not replayed)
        self.tick_sleep(mat)
        self.last_seen[mat] = self.now

    def rows(self, mat: str, rows: list[sc.Row]) -> None:  # hub._handle_measure: no tick
        dates, vas = [], []
        for r in rows:
            dates.append(r.t)
            vas.append([r.stage, r.hr, r.rr, r.press, r.mvt])
        self.engines[mat].ingest_storewamhf([{"model": 63, "format": "byvasistas", "types": ROW_TYPES, "dates": dates, "vasistas": vas}])
        self.refresh_partner_signal(mat)
        self.last_seen[mat] = self.now

    def timer(self) -> None:  # hub._check_mat_staleness
        for mat in self.engines:
            self.tick_sleep(mat)

    def entity_states(self, mat: str) -> tuple[str, str, str]:
        eng = self.engines[mat]
        in_bed = bool(getattr(eng, "occupied", eng.in_bed))
        if eng._latest_night() is None:
            likely = asleep = False
        else:
            fields = eng._sleep_signal_fields(False)
            likely, asleep = bool(fields["likely_asleep"]), bool(fields["asleep"])
        # Silence is not replayed: the mat's keepalive traffic is not in the export, so the
        # hub's own last_seen is unknown. Home Assistant's unavailable stretches stand in.
        if any(a <= self.now < b for a, b in self.silent[mat]):
            return sc.UNAVAILABLE, sc.UNAVAILABLE, sc.UNAVAILABLE
        onoff = lambda v: "on" if v else "off"  # noqa: E731
        return onoff(in_bed), onoff(likely), onoff(asleep)

    def bed_state(self, mat: str) -> str | None:
        """The Bed state sensor, or None when the replayed engine predates it."""
        eng = self.engines[mat]
        if not hasattr(eng, "bed_asleep"):
            return None
        if any(a <= self.now < b for a, b in self.silent[mat]):
            return sc.UNAVAILABLE
        return eng._bed_state_fields()["bed_state"]

    def record(self) -> None:
        for mat in self.engines:
            for key, value in zip(("in_bed", "likely", "asleep"), self.entity_states(mat)):
                tl = self.timelines[mat][key]
                if not tl or tl[-1][1] != value:
                    tl.append((self.now, value))
            bed = self.bed_state(mat)
            tl = self.timelines[mat]["bed"]
            if bed is not None and (not tl or tl[-1][1] != bed):
                tl.append((self.now, bed))

    def shown(self) -> dict[str, sc.Shown]:
        return {
            mat: sc.Shown(sc.Timeline(t["in_bed"]), sc.Timeline(t["likely"]), sc.Timeline(t["asleep"]))
            for mat, t in self.timelines.items()
        }

    def bed_shown(self) -> dict[str, sc.Shown] | None:
        """The Bed state sensor in the scorer's terms: in bed = awake_in_bed or asleep."""
        if not all(t["bed"] for t in self.timelines.values()):
            return None
        out: dict[str, sc.Shown] = {}
        for mat, t in self.timelines.items():
            unavailable = lambda v, on: sc.UNAVAILABLE if v == sc.UNAVAILABLE else ("on" if on else "off")  # noqa: E731
            presence = [(ts, unavailable(v, v != "away")) for ts, v in t["bed"]]
            asleep = [(ts, unavailable(v, v == "asleep")) for ts, v in t["bed"]]
            out[mat] = sc.Shown(sc.Timeline(presence), sc.Timeline(), sc.Timeline(asleep))
        return out


def run_replay(
    engine: Engine,
    export: dict[str, Any],
    prefixes: dict[str, str],
    horizon: float,
) -> tuple[dict[str, sc.Shown], dict[str, Any], dict[str, sc.Shown] | None]:
    """Replay the hub; returns the baseline entities, the info, and the Bed state sensor (None for an engine without it)."""
    nights = sc.load_nights(export)
    mats = list(prefixes)
    log = parse_hub_log(export)
    hist = export["ha_history"]
    info: dict[str, Any] = {"log_window": (log.first, log.last)}
    actions: list[tuple[float, int, str, str, Any]] = []  # time, order, mat, kind, payload
    first_row = None
    for mat in mats:
        rows = collect_rows(nights[mat])
        updates = [
            (datetime.fromisoformat(t).timestamp(), float(v))
            for t, v in hist.get(f"sensor.{prefixes[mat]}_mat_pressure", [])
            if re.fullmatch(r"-?\d+(\.\d+)?", str(v))
        ]
        arrival, from_updates, modelled, unmatched = row_arrivals(rows, updates)
        idle, idle_arrival = idle_rows_between_nights(nights[mat], unmatched)
        rows = sorted(rows + idle, key=lambda r: r.t)
        arrival.update(idle_arrival)
        evs, n_unavail = ha_events(export, prefixes[mat], log)
        info[mat] = {"rows": len(rows), "rows_arrival_observed": from_updates, "rows_arrival_modelled": modelled, "idle_rows_rebuilt": len(idle),
                     "events_from_log": len(log.events[mat]), "events_from_home_assistant": len(evs), "unavailable_transitions": n_unavail}
        if rows:
            first_row = rows[0].t if first_row is None else min(first_row, rows[0].t)
        # rows that arrive together are one upload
        batches: dict[float, list[sc.Row]] = {}
        for r in rows:
            batches.setdefault(round(arrival[r.t], 3), []).append(r)
        for at, rs in batches.items():
            if at <= horizon:
                actions.append((at, 2, mat, "rows", rs))
        for ts, etype, epoch in log.events[mat]:
            actions.append((ts, 0, mat, "event", (etype, epoch)))
        for ts, etype, epoch in evs:
            actions.append((ts, 0, mat, "event", (etype, epoch)))
        for ts in log.maints[mat]:
            actions.append((ts, 1, mat, "maint", None))
    actions.sort(key=lambda a: (a[0], a[1]))
    push = {m: push_from(export, prefixes[m]) for m in mats}
    stay_end = {
        m: datetime.fromisoformat(since).timestamp() for m in mats if (since := export["mats"][m].get("stay_end_since"))
    }
    hub = HubModel(engine, mats, push, {m: silent_intervals(export, prefixes[m], horizon) for m in mats}, stay_end)
    if first_row is None:
        return hub.shown(), info, hub.bed_shown()
    phase = (log.start or 0.0) % 60.0
    t_start = first_row - 600
    next_tick = t_start - t_start % 60 + phase
    if next_tick < t_start:
        next_tick += 60
    info["tick_phase_s"] = round(phase, 1)
    hub.now = t_start
    hub.record()
    i = 0
    while True:
        a = actions[i][0] if i < len(actions) else None
        if a is None and next_tick > horizon:
            break
        if a is None or next_tick <= a:
            if next_tick > horizon:
                break
            hub.now = next_tick
            hub.timer()
            next_tick += 60
        else:
            hub.now = a
            _, _, mat, kind, payload = actions[i]
            if kind == "event":
                hub.event(mat, *payload)
            elif kind == "maint":
                hub.maint(mat)
            else:
                hub.rows(mat, payload)
            i += 1
        hub.record()
    info["start"] = t_start
    return hub.shown(), info, hub.bed_shown()


# =========================================================================================
# Comparing with Home Assistant
# =========================================================================================


def agreement(
    ha: dict[str, sc.Shown],
    rep: dict[str, sc.Shown],
    start: float,
    horizon: float,
    window: tuple[float | None, float | None],
    since: float | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for mat in ha:
        lo = max(start, ha[mat].in_bed.first or start, since or 0)
        counts = {"all": [0, 0], "log_window": [0, 0], "outside": [0, 0]}
        likely_counts = [0, 0]
        ha_unavailable = 0
        diffs: list[tuple[int, str, str, bool]] = []
        m = int(lo) - int(lo) % 60 + 60
        while m + 60 <= horizon:
            t = m + 30
            h, r = ha[mat].state_at(t), rep[mat].state_at(t)
            if h is None:
                m += 60
                continue
            if h == sc.UNAVAILABLE:
                ha_unavailable += 1
                m += 60
                continue
            inside = window[0] is not None and window[0] <= t <= (window[1] or t)
            ok = h == r
            for key in ("all", "log_window" if inside else "outside"):
                counts[key][0] += ok
                counts[key][1] += 1
            hl, rl = ha[mat].likely_at(t), rep[mat].likely_at(t)
            if hl is not None and r != sc.UNAVAILABLE:
                likely_counts[0] += hl == rl
                likely_counts[1] += 1
            diffs.append((m, h, r or "-", ok))
            m += 60
        out[mat] = {"counts": counts, "likely": likely_counts, "ha_unavailable_min": ha_unavailable, "diffs": diffs}
    return out


def disagreement_episodes(diffs: list[tuple[int, str, str, bool]]) -> list[tuple[int, int, str, str]]:
    eps: list[tuple[int, int, str, str]] = []
    cur = None
    for m, h, r, ok in diffs:
        if ok:
            cur = None
            continue
        if cur and cur[1] == m and cur[2] == h and cur[3] == r:
            cur = (cur[0], m + 60, h, r)
            eps[-1] = cur
        else:
            cur = (m, m + 60, h, r)
            eps.append(cur)
    return eps


def explain_disagreement(
    ep: tuple[int, int, str, str],
    ha: sc.Shown,
    truth: sc.MatTruth,
    window: tuple[float | None, float | None],
    unavailable_times: list[float],
) -> str:
    a, b, h, r = ep
    if any(a - 300 <= u <= a + 300 for u in unavailable_times):
        return "Home Assistant lost the mat or restarted just then; the replay has no restarts"
    if h in (sc.AWAKE, sc.ASLEEP) and not any(m in truth.rows for m in range(a, b, 60)):
        return "Home Assistant held In bed with no mat rows (a missed exit or a restored state); not reproducible"
    if (b - a) / 60 <= 2:
        return "within 2 min: row or event arrival time approximated"
    inside = window[0] is not None and window[0] <= a <= (window[1] or a) + 60
    if inside:
        return "events are exact here, so the engine differs from the one Home Assistant ran (a code change since) or row timing is approximated"
    return "outside the hub log window: events rebuilt from Home Assistant history, so a row-derived change cannot be told from an event"


STATE_NAME = sc.STATE_LABEL


def replay_report(
    export: dict[str, Any],
    notes: list[sc.Note],
    prefixes: dict[str, str],
    shown: dict[str, sc.Shown],
    horizon: float,
    truths: dict[str, sc.MatTruth],
    off: float,
    engine_root: str | None,
    since: int | None = None,
) -> tuple[str, dict[str, Any]]:
    engine = load_engine(engine_root)
    rep_shown, info, bed_shown = run_replay(engine, export, prefixes, horizon)
    window = tuple(info["log_window"])
    scores, rep_truths = sc.run_score(export, notes, rep_shown, horizon)
    start = info.get("start", 0)
    agree = agreement(shown, rep_shown, start, horizon, window, since)
    # run_score replaced the lag explanations' shown source; restore Home Assistant's for later use
    out: list[str] = []
    title = "What the replayed hub code shows" + (f" (engine from {engine.root})" if engine_root else " (this checkout)")
    view = {m: (sc.since_view(s, since) if since else s) for m, s in scores.items()}
    out.append(sc.format_scorecard(view, rep_truths, off, title + (f", since {sc.local(since, off)}" if since else ""), full=False))
    out.append("")
    result: dict[str, Any] = {"info": {k: v for k, v in info.items() if k != "log_window"}, "agreement": {}, "scores": {m: sc.mat_summary(s) for m, s in view.items()}}
    if bed_shown:
        # The Bed state sensor, scored like the entities: in bed = anything but "away", asleep = "asleep".
        bed_scores, _ = sc.run_score(export, notes, bed_shown, horizon)
        bed_view = {m: (sc.since_view(s, since) if since else s) for m, s in bed_scores.items()}
        out.append(sc.format_scorecard(bed_view, rep_truths, off, "What the replayed Bed state sensor shows" + (f", since {sc.local(since, off)}" if since else ""), full=False, causes=False))
        out.append("")
        result["bed_scores"] = {m: sc.mat_summary(s) for m, s in bed_view.items()}
    out.append("== Replay agreement with Home Assistant (minute by minute, shown state) ==")
    unavailable = {
        mat: [datetime.fromisoformat(t).timestamp() for t, s in export["ha_history"].get(f"binary_sensor.{prefixes[mat]}_in_bed", []) if s == sc.UNAVAILABLE]
        for mat in prefixes
    }
    for mat, a in agree.items():
        c = a["counts"]
        pct = lambda k: f"{100.0 * c[k][0] / c[k][1]:.1f}% of {c[k][1]} min" if c[k][1] else "no minutes"  # noqa: E731
        lk = a["likely"]
        out.append(f"-- {mat} mat --")
        out.append(f"  Same state as Home Assistant: {pct('all')}")
        out.append(f"    inside the hub log window (events exact): {pct('log_window')}")
        out.append(f"    outside it (events rebuilt from Home Assistant): {pct('outside')}")
        if lk[1]:
            out.append(f"  Likely asleep same as Home Assistant: {100.0 * lk[0] / lk[1]:.1f}% of {lk[1]} min")
        out.append(f"  Left out: {a['ha_unavailable_min']} min where Home Assistant showed Unavailable")
        eps = [e for e in disagreement_episodes(a["diffs"]) if (e[1] - e[0]) >= 180]
        eps.sort(key=lambda e: e[0] - e[1])
        out.append(f"  Disagreements of 3 min or more: {len(eps)} (longest first, up to 12)")
        for e in eps[:12]:
            out.append(
                f"    {sc.local(e[0], off)} to {sc.local(e[1], off)} ({(e[1] - e[0]) // 60} min): Home Assistant {STATE_NAME.get(e[2], e[2])}, replay {STATE_NAME.get(e[3], e[3])}: "
                + explain_disagreement(e, shown[mat], rep_truths[mat], window, unavailable[mat])
            )
        result["agreement"][mat] = {
            "same_pct": round(100.0 * c["all"][0] / c["all"][1], 1) if c["all"][1] else None,
            "minutes": c["all"][1],
            "log_window_pct": round(100.0 * c["log_window"][0] / c["log_window"][1], 1) if c["log_window"][1] else None,
            "outside_pct": round(100.0 * c["outside"][0] / c["outside"][1], 1) if c["outside"][1] else None,
            "likely_same_pct": round(100.0 * lk[0] / lk[1], 1) if lk[1] else None,
            "ha_unavailable_minutes": a["ha_unavailable_min"],
            "disagreements_3min": len(eps),
        }
    out.append("")
    out.append("Replay inputs: " + "; ".join(
        f"{m}: {info[m]['rows']} rows ({info[m]['rows_arrival_observed']} with arrival read from pressure updates, {info[m]['rows_arrival_modelled']} modelled, {info[m]['idle_rows_rebuilt']} idle rows between nights rebuilt), "
        f"{info[m]['events_from_log']} events from the hub log, {info[m]['events_from_home_assistant']} rebuilt from Home Assistant"
        for m in prefixes
    ))
    return "\n".join(out), result
