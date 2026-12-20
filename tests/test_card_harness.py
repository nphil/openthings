"""Runs the dashboard card's own tests (tests/card_harness/*.test.mjs) with Node.

The card is plain browser JavaScript, so its display logic (what a switch shows, which
reply wins, how a chart is laid out) is exercised by Node's built-in test runner against a
tiny stand-in for the browser. Skipped where Node is not installed.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "card_harness"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_card_scenarios_pass() -> None:
    files = sorted(str(p) for p in HARNESS.glob("*.test.mjs"))
    assert files, "no card test files found"
    run = subprocess.run(
        ["node", "--test", "--test-reporter=spec", *files],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
