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

from dataclasses import dataclass, field
import re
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
