"""Parser, merger and query helpers for the WSM02 per-minute debug streams.

Pure module (no Home Assistant imports). Protocol: ``docs/FIRMWARE_DEBUG_STREAMS.md``.

The mat uploads one ASCII body per window (``/maint?...&format=bin``) made of seven
sections::

    --- Begin of CSV for debug : <NAME> ---
    <header line>
    <one row per minute>
    --- End of CSV for debug : <NAME> ---

Units and scales are unknown, so every value is kept as the plain integer the mat sent.
Nothing in here may raise on bad input: a garbled byte only costs the cell, row or
section it sits in.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import re
from statistics import median
from typing import Any

# Upload order of the sections, with the exact header lines from the firmware.
SECTION_HEADERS: dict[str, str] = {
    "PRESENCE": (
        "userid,start_time,pft_hr_buffer_max,pft_hr_n_candidates,pft_hr_score_sum,"
        "pft_hr_y_sum,pft_rr_buffer_max,pft_rr_score_sum,pft_rr_n_candidates,"
        "pft_rr_y_sum,pft_mvt_dsp,pft_mvt_zcr,pft_resp_dsp,pft_resp_zcr,pft_pos1,"
        "pft_dist1,pft_pos2,pft_dist2,pft_pressure_var,presence_forest_proba,"
        "presence_previous_proba,cluster1,cluster2,step_weight,mem_index"
    ),
    "PSG": (
        "userid,start_time,hr_1,hr_2,hr_3,hr_4,hr_5,hr_6,hr_7,hr_8,rr_1,rr_2,"
        "actig_1,actig_2,actig_3,actig_4,actig_5"
    ),
    "SNORING": "userid,start_time,snor_forest_output,snor_intensity",
    "ASLEEP": (
        "userid,start_time,asleep_forest_proba,wokeup_forest_proba,score_awake,"
        "score_light,score_deep,score_rem,presence"
    ),
    "LM": "userid,start_time,count_1min",
    "HRV": (
        "userid,start_time,sdann,sdnn,sdnn_1_instant,sdnn_5_instant,rmssd_1_instant,"
        "rmssd_5_instant,pnn50_1_instant,pnn50_5_instant,hr_score_avg,quality_score,"
        "is_censored,"
    ),
    "MOV": "userid,start_time,movement_score",
}
SECTION_NAMES: tuple[str, ...] = tuple(SECTION_HEADERS)
TS_COLUMN = "start_time"

KEEP_SECONDS = 14 * 86400
# Rows stamped more than this far ahead of "now" are clock garbage, not data.
MAX_FUTURE_S = 86400

_BEGIN_RE = re.compile(r"^--- Begin of CSV for debug : (\S+) ---$")
_END_RE = re.compile(r"^--- End of CSV for debug : (\S+) ---$")
_INT_RE = re.compile(r"^-?\d+$")

Row = dict[str, int]
Sections = dict[str, dict[int, Row]]


@dataclass
class DebugParseResult:
    """Parsed rows per section (``{NAME: {start_time: {column: int}}}``) plus problems."""

    sections: Sections = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)

    @property
    def row_count(self) -> int:
        return sum(len(rows) for rows in self.sections.values())


def _columns(header_line: str) -> list[str]:
    """Header names; the HRV header ends in a comma, so empty names are dropped."""
    return [c.strip() for c in header_line.split(",") if c.strip()]


def parse_debug_body(body: bytes | str) -> DebugParseResult:
    """Split an upload body into sections and parse each one. Never raises."""
    result = DebugParseResult()
    try:
        text = body.decode("ascii", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
        _parse_text(text, result)
    except Exception as err:  # noqa: BLE001 - the upload must always be acknowledged
        result.issues.append(f"unexpected parser error: {err!r}")
    return result


def _parse_text(text: str, result: DebugParseResult) -> None:
    lines = text.replace("\r", "").split("\n")
    # A body that does not end in a newline was cut mid-line: drop the cut line
    # (its last number may have lost digits) unless it is a section end marker.
    if text and not text.endswith("\n"):
        tail = lines.pop()
        if _END_RE.match(tail.strip()):
            lines.append(tail)
        else:
            result.issues.append("body ends mid-line (truncated upload); last line dropped")

    name: str | None = None
    cols: list[str] = []
    ts_idx = 1
    expect_header = False
    rows: dict[int, Row] = {}
    skipped = 0

    def close(terminated: bool) -> None:
        nonlocal name, rows, skipped
        if name is None:
            return
        if not terminated:
            result.issues.append(f"{name}: missing end marker (truncated section)")
        if skipped:
            result.issues.append(f"{name}: skipped {skipped} unreadable row(s)")
        if rows:
            result.sections.setdefault(name, {}).update(rows)
        elif name in SECTION_HEADERS:
            result.issues.append(f"{name}: no readable rows")
        name, rows, skipped = None, {}, 0

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        m = _BEGIN_RE.match(line)
        if m:
            close(terminated=False)
            name = m.group(1)
            cols = []
            if name not in SECTION_HEADERS:
                # Unknown section: ignore its lines until the next marker.
                result.issues.append(f"{name}: unknown section ignored")
                name = None
            expect_header = name is not None
            continue
        m = _END_RE.match(line)
        if m:
            if name is not None and m.group(1) == name:
                close(terminated=True)
            else:
                name = None
            continue
        if name is None:
            continue

        if expect_header:
            expect_header = False
            parsed_cols = _columns(line)
            if TS_COLUMN in parsed_cols:
                cols = parsed_cols
                ts_idx = cols.index(TS_COLUMN)
                continue
            # Garbled or missing header line: use the documented header and
            # treat this line as a data row.
            cols = _columns(SECTION_HEADERS[name])
            ts_idx = cols.index(TS_COLUMN)
            result.issues.append(f"{name}: header line unreadable, documented header used")

        cells = line.split(",")
        if len(cells) < len(cols) or not _INT_RE.match(cells[ts_idx].strip()):
            skipped += 1
            continue
        ts = int(cells[ts_idx])
        if ts <= 0:
            skipped += 1
            continue
        row: Row = {}
        for i, col in enumerate(cols):
            if i == ts_idx:
                continue
            cell = cells[i].strip()
            if _INT_RE.match(cell):
                row[col] = int(cell)
        if row:
            rows[ts] = row
        else:
            skipped += 1
    close(terminated=False)


# ---------------------------------------------------------------------------
# Stored form: {"sections": {NAME: {"cols": [...], "rows": [[ts, v0, v1, ...], ...]}}}
# Columnar so the 14-day file stays small; None marks a column a row did not carry.
# ---------------------------------------------------------------------------


def merge_payload(
    existing: dict[str, Any] | None,
    parsed: Sections,
    now: int,
    keep_seconds: int = KEEP_SECONDS,
) -> dict[str, Any]:
    """Merge parsed rows into the stored payload by timestamp, then prune old rows."""
    old_sections = (existing or {}).get("sections")
    old_sections = old_sections if isinstance(old_sections, dict) else {}
    cutoff = now - keep_seconds
    latest = now + MAX_FUTURE_S
    out: dict[str, Any] = {}
    for name in SECTION_NAMES:
        merged: dict[int, Row] = {}
        old = old_sections.get(name)
        cols: list[str] = []
        if isinstance(old, dict):
            cols = [str(c) for c in old.get("cols", [])]
            for rec in old.get("rows", []):
                ts = rec[0]
                merged[ts] = {c: v for c, v in zip(cols, rec[1:]) if v is not None}
        for ts, row in parsed.get(name, {}).items():
            merged[ts] = row  # a re-upload of the same minute replaces it
            for c in row:
                if c not in cols:
                    cols.append(c)
        keep = sorted(ts for ts in merged if cutoff <= ts <= latest)
        if not keep:
            continue
        out[name] = {
            "cols": cols,
            "rows": [[ts, *(merged[ts].get(c) for c in cols)] for ts in keep],
        }
    return {"sections": out}


def query_payload(
    payload: dict[str, Any] | None,
    start_ts: int | None = None,
    end_ts: int | None = None,
    section: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Rows in ``[start_ts, end_ts]`` (newest ``limit`` kept) plus whole-store stats."""
    stored = (payload or {}).get("sections")
    stored = stored if isinstance(stored, dict) else {}
    out: dict[str, Any] = {}
    for name in SECTION_NAMES:
        if section is not None and name != section:
            continue
        sec = stored.get(name)
        if not isinstance(sec, dict) or not sec.get("rows"):
            out[name] = {"count": 0, "first_ts": None, "last_ts": None, "columns": [], "rows": []}
            continue
        cols = list(sec["cols"])
        all_rows = sec["rows"]
        picked = [
            r
            for r in all_rows
            if (start_ts is None or r[0] >= start_ts) and (end_ts is None or r[0] <= end_ts)
        ]
        truncated = limit is not None and len(picked) > limit
        if truncated:
            picked = picked[-limit:]
        out[name] = {
            "count": len(all_rows),
            "first_ts": all_rows[0][0],
            "last_ts": all_rows[-1][0],
            "columns": cols,
            "returned": len(picked),
            "truncated": truncated,
            "rows": [
                {TS_COLUMN: r[0], **{c: v for c, v in zip(cols, r[1:]) if v is not None}}
                for r in picked
            ],
        }
    return out


# ---------------------------------------------------------------------------
# Night detail: per-minute series and per-night statistics from the debug rows.
# Scales (measured on a real mat): the four ASLEEP class scores sum to about 255 per
# in-bed minute; the *_forest_* values run 0..1024; HRV values are plain ms / % numbers.
# ---------------------------------------------------------------------------

# Columns the night detail reads; the hub keeps only these in memory.
NIGHT_DETAIL_COLUMNS: dict[str, tuple[str, ...]] = {
    "ASLEEP": (
        "wokeup_forest_proba",
        "score_awake",
        "score_light",
        "score_deep",
        "score_rem",
        "presence",
    ),
    "HRV": ("sdann", "sdnn", "rmssd_5_instant", "pnn50_5_instant", "quality_score", "is_censored"),
    "SNORING": ("snor_forest_output", "snor_intensity"),
    "LM": ("count_1min",),
}
MIN_DETAIL_MINUTES = 30
LOW_CONFIDENCE_BELOW = 45.0
# `snor_intensity` is the sound level of a minute, not a snoring verdict; the mat's own snore
# classifier (`snor_forest_output`) decides. A minute counts as snoring, and keeps its loudness,
# only at this probability or above (week review on a real mat: below it the minutes were room
# noise, at or above it they matched the normal report's snoring minutes).
SNORE_PROBABLE_PCT = 50.0
HRV_MIN_QUALITY = 50
# `LM.count_1min` reacts to far less than a limb: checked against the pulse on a watch (5 nights), 457 of 669
# counted minutes were like minutes without a count, and with one sleeper in a two-mat bed the empty mat
# counted as many as the other. A count stands only where the sleeper's own movement score is this far over
# the level they lie still with (median of the minutes around it), and is the sleeper's own when the partner's
# mat does not show at least twice that at the same time.
LIMB_MIN_EXTRA = 5
LIMB_OWN_SHARE = 0.5
STILL_WINDOW_S = 900  # on either side
_FOREST_MAX = 1024.0
_SERIES_KEYS = (
    "confidence",
    "p_awake",
    "p_light",
    "p_deep",
    "p_rem",
    "wake_probability",
    "snore_intensity",
    "snore_probability",
    "limb_movements",
)

Rows = dict[str, dict[int, Row]]


def payload_to_night_rows(payload: dict[str, Any] | None) -> Rows:
    """Stored payload -> ``{NAME: {start_time: {column: int}}}`` limited to the night-detail
    sections and columns (what the hub keeps in memory)."""
    stored = (payload or {}).get("sections")
    stored = stored if isinstance(stored, dict) else {}
    out: Rows = {}
    for name, wanted in NIGHT_DETAIL_COLUMNS.items():
        sec = stored.get(name)
        if not isinstance(sec, dict) or not sec.get("rows"):
            continue
        cols = [str(c) for c in sec.get("cols", [])]
        idx = [(c, cols.index(c) + 1) for c in wanted if c in cols]
        rows: dict[int, Row] = {}
        for rec in sec["rows"]:
            row = {c: rec[i] for c, i in idx if rec[i] is not None}
            if row:
                rows[rec[0]] = row
        if rows:
            out[name] = rows
    return out


def _minute(ts: int) -> int:
    return ts - ts % 60


def _by_minute(rows: dict[int, Row] | None) -> dict[int, Row]:
    return {_minute(ts): row for ts, row in rows.items()} if rows else {}


def index_rows(rows_by_section: Rows) -> Rows:
    """Re-key every section by the minute each row starts in, once per revision of the rows.

    `derive_night_detail` pays for this on every call unless it is handed rows that went
    through here (``indexed=True``).
    """
    return {name: _by_minute(rows) for name, rows in rows_by_section.items()}


def _pct(value: float, total: float) -> float:
    return round(max(0.0, min(100.0, value / total * 100.0)), 1)


def _med(values: list[float]) -> float | None:
    return round(median(values), 1) if values else None


def _empty_detail(matched: int) -> dict[str, Any]:
    return {
        "available": False,
        "matched_minutes": matched,
        "confidence_avg": None,
        "low_confidence_minutes": None,
        "snore_intensity_max": None,
        "snore_minutes": None,
        "limb_movements": None,
        "limb_movements_per_hour": None,
        "hrv": {"sdnn": None, "sdann": None, "rmssd": None, "pnn50": None, "quality": None},
    }


def movement_minutes(nights: Iterable[Any]) -> dict[int, int]:
    """Minute -> movement score of someone in bed, over these stored nights."""
    return {
        _minute(t): s.mvt_score
        for night in nights
        for t, s in night.samples.items()
        if s.stage != 15 and s.mvt_score is not None
    }


def _extra_movement(movement: Mapping[int, int], minute: int) -> float | None:
    """How much more a minute moved than the sleeper does lying still; None without a score."""
    score = movement.get(minute)
    if score is None:
        return None
    around = range(minute - STILL_WINDOW_S, minute + STILL_WINDOW_S + 1, 60)
    return score - median(v for t in around if (v := movement.get(t)) is not None)


def _own_limb_count(
    count: int | None, minute: int, movement: Mapping[int, int], partner: Mapping[int, int]
) -> int | None:
    """The limb movements of a minute that were real and this sleeper's own; None when unknown."""
    if not count:
        return count
    extra = _extra_movement(movement, minute)
    if extra is None:
        return None
    if extra < LIMB_MIN_EXTRA or extra < LIMB_OWN_SHARE * (_extra_movement(partner, minute) or 0):
        return 0
    return count


def derive_night_detail(
    rows_by_section: Rows,
    minute_ts: list[int],
    sleep_start_ts: int | None,
    sleep_end_ts: int | None,
    movement: Mapping[int, int],
    partner_movement: Mapping[int, int] | None = None,
    indexed: bool = False,
) -> dict[str, Any]:
    """Per-minute series (aligned 1:1 with ``minute_ts``) and night statistics.

    ``rows_by_section`` is ``{NAME: {start_time: {column: int}}}``. A minute without a debug
    row gets ``None`` in the series of that section. Statistics only look at in-bed minutes
    inside ``[sleep_start_ts, sleep_end_ts]``; ``detail["available"]`` needs at least
    ``MIN_DETAIL_MINUTES`` in-bed minutes that have an ASLEEP row. ``movement`` and
    ``partner_movement`` come from `movement_minutes`. ``indexed=True`` says the rows already
    went through `index_rows`.
    """
    if not indexed:
        rows_by_section = index_rows(rows_by_section)
    asleep = rows_by_section.get("ASLEEP") or {}
    hrv = rows_by_section.get("HRV") or {}
    snoring = rows_by_section.get("SNORING") or {}
    limbs = rows_by_section.get("LM") or {}

    series: dict[str, list[Any]] = {k: [] for k in _SERIES_KEYS}
    in_window = sleep_start_ts is not None and sleep_end_ts is not None
    matched = 0
    in_bed_matched = 0
    conf_win: list[float] = []
    snore_win: list[int] = []
    limb_win: list[int] = []
    hrv_win: dict[str, list[float]] = {k: [] for k in ("sdnn", "sdann", "rmssd", "pnn50", "quality")}

    for ts in minute_ts:
        m = _minute(ts)
        a = asleep.get(m)
        sn = snoring.get(m)
        lm = limbs.get(m)
        conf = None
        probs: tuple[float | None, ...] = (None, None, None, None)
        wake = None
        present = False
        if a is not None:
            scores = [a.get(k) for k in ("score_awake", "score_light", "score_deep", "score_rem")]
            if all(v is not None for v in scores):
                total = float(sum(scores))
                if total > 0:
                    conf = _pct(max(scores), total)
                    probs = tuple(_pct(v, total) for v in scores)
            w = a.get("wokeup_forest_proba")
            if w is not None:
                wake = _pct(w, _FOREST_MAX)
            present = conf is not None and a.get("presence", 1) != 0
        series["confidence"].append(conf)
        for key, val in zip(("p_awake", "p_light", "p_deep", "p_rem"), probs):
            series[key].append(val)
        series["wake_probability"].append(wake)
        raw_intensity = sn.get("snor_intensity") if sn else None
        prob = sn.get("snor_forest_output") if sn else None
        prob_pct = None if prob is None else _pct(prob, _FOREST_MAX)
        if raw_intensity is None or prob_pct is None:
            intensity = None
        elif prob_pct >= SNORE_PROBABLE_PCT:
            intensity = raw_intensity
        else:
            intensity = 0  # sound, but not snoring
        series["snore_intensity"].append(intensity)
        series["snore_probability"].append(prob_pct)
        count = _own_limb_count(lm.get("count_1min") if lm else None, m, movement, partner_movement or {})
        series["limb_movements"].append(count)

        if a is not None or sn is not None or lm is not None or m in hrv:
            matched += 1
        if present:
            in_bed_matched += 1
        if not (in_window and present and sleep_start_ts <= ts <= sleep_end_ts):
            continue
        conf_win.append(conf)
        if intensity is not None:
            snore_win.append(intensity)  # 0 for minutes that are not snoring
        if count is not None:
            limb_win.append(count)
        h = hrv.get(m)
        if (
            h is not None
            and h.get("is_censored", 0) == 0
            and (h.get("quality_score") or 0) >= HRV_MIN_QUALITY
        ):
            for key, col in (
                ("sdnn", "sdnn"),
                ("sdann", "sdann"),
                ("rmssd", "rmssd_5_instant"),
                ("pnn50", "pnn50_5_instant"),
                ("quality", "quality_score"),
            ):
                if h.get(col) is not None:
                    hrv_win[key].append(h[col])

    if in_bed_matched < MIN_DETAIL_MINUTES:
        return {"series": series, "detail": _empty_detail(matched)}

    detail = _empty_detail(matched)
    detail["available"] = True
    if conf_win:
        detail["confidence_avg"] = round(sum(conf_win) / len(conf_win), 1)
    detail["low_confidence_minutes"] = sum(1 for c in conf_win if c < LOW_CONFIDENCE_BELOW)
    if snore_win:
        snoring = [v for v in snore_win if v > 0]
        detail["snore_intensity_max"] = max(snoring) if snoring else None
        detail["snore_minutes"] = len(snoring)
    if limb_win:
        detail["limb_movements"] = sum(limb_win)
        detail["limb_movements_per_hour"] = round(sum(limb_win) / (len(limb_win) / 60.0), 1)
    detail["hrv"] = {k: _med(v) for k, v in hrv_win.items()}
    return {"series": series, "detail": detail}
