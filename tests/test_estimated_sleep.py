"""Estimated (guessed) sleep minutes are flagged in fused night detail/overview."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from custom_components.openthings.dual_mat_fusion import (
    build_fused_night_detail,
    build_fused_overview,
    fuse_night_session,
)
from custom_components.openthings.sleep_engine import SleepEngine

MAC = "aa:bb:cc:dd:ee:11"


def _load_builder():
    src = (Path(__file__).parent / "test_dual_mat_fusion.py").read_text()
    fn = next(
        x for x in ast.parse(src).body
        if isinstance(x, ast.FunctionDef) and x.name == "_build_cuddle_lockout_pair"
    )
    ns: dict[str, Any] = {"SleepEngine": SleepEngine, "Any": Any}
    exec(compile(ast.Module([fn], []), "builder", "exec"), ns)
    return ns["_build_cuddle_lockout_pair"]


build = _load_builder()


def _engines(sn, pe):
    se = SleepEngine()
    se.nights[sn.night_id] = sn
    return se, pe


def test_lockout_minutes_flagged() -> None:
    sn, pe, _ = build()
    view = fuse_night_session(sn, pe, MAC)
    expected = sorted(view.cuddle_lockout_ts | view.cuddle_gap_bridged_ts)
    assert len(expected) == 33
    se, pe = _engines(sn, pe)
    d = build_fused_night_detail(se, pe, MAC, sn.night_id)
    ser = d["series"]
    flagged = [t for t, e in zip(ser["t"], ser["estimated"]) if e]
    assert flagged == expected
    assert len(ser["estimated"]) == len(ser["t"])
    assert d["estimated_sleep_s"] == 33 * 60
    ov = build_fused_overview(se, pe, MAC)
    assert ov["nights"][0]["estimated_sleep_s"] == 33 * 60


def test_no_corrections_all_zero() -> None:
    sn, pe, _ = build()
    for s in sn.samples.values():  # keep HR valid so nothing is recovered
        s.stage = 1
        s.hr = s.hr_filtered = 60.0
        s.rr = s.rr_filtered = 15.0
    se, pe = _engines(sn, pe)
    d = build_fused_night_detail(se, pe, MAC, sn.night_id)
    assert set(d["series"]["estimated"]) <= {0}
    assert d["estimated_sleep_s"] == 0
