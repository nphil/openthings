"""The card's refresh no longer recomputes a year of fused nights."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings import debug_streams, dual_mat_fusion
from custom_components.openthings.const import BED_SIDE_LEFT, BED_SIDE_RIGHT, MODEL_WSM02
from custom_components.openthings.hub import OpenThingsHub

T0 = 1_790_000_000 - 1_790_000_000 % 60
DAY = 86_400
LEFT = "aa:bb:cc:dd:ee:41"
RIGHT = "aa:bb:cc:dd:ee:42"
NIGHTS = 22  # more than the 14 the card shows at once


def _csv(t0: int, minutes: int = 90) -> str:
    lines = [
        "userid,ts,stage,stage_raw,still_awake,hr,rr,snoring,hrrr_gain,press_mean,mcu_temp,"
        "mic_rms,breathing_prob,ahi,hrv_sdnn,hrv_rmssd,afib_proba,mvt_score,hrv_quality"
    ]
    for i in range(minutes):
        stage = 0 if i < 6 else (1, 2, 3, 1)[(i // 15) % 4]
        lines.append(
            f"1,{t0 + 60 * i},{stage},{stage},0,{58 + i % 4},14,0,120,7500,29.0,400,5,0,55,42,0,4,80"
        )
    return "\n".join(lines)


def _hub() -> OpenThingsHub:
    cfgs: list[dict[str, Any]] = [
        {"mac": LEFT, "name": "L", "model": MODEL_WSM02, "secret": "a", "user_id": 1,
         "bed_id": "bed", "bed_side": BED_SIDE_LEFT},
        {"mac": RIGHT, "name": "R", "model": MODEL_WSM02, "secret": "b", "user_id": 2,
         "bed_id": "bed", "bed_side": BED_SIDE_RIGHT},
    ]
    hub = OpenThingsHub(None, device_configs=cfgs)
    for mac in (LEFT, RIGHT):
        for d in range(NIGHTS):
            hub.devices[mac].engine.ingest_maint_csv(_csv(T0 + d * DAY))
    return hub


def _count_fusions(monkeypatch: Any) -> list[int]:
    calls = [0]
    real = dual_mat_fusion.fuse_night_session

    def counting(*a: Any, **kw: Any) -> Any:
        calls[0] += 1
        return real(*a, **kw)

    monkeypatch.setattr(dual_mat_fusion, "fuse_night_session", counting)
    return calls


def test_pages_add_up_to_the_whole_history() -> None:
    hub = _hub()
    full = hub.get_sleep_overview(LEFT, nights=365)["nights"]
    assert len(full) >= NIGHTS - 1
    recent = hub.get_sleep_overview(LEFT, nights=14)["nights"]
    older = hub.get_sleep_overview(LEFT, nights=365, skip=14)["nights"]
    assert [r["night_id"] for r in recent + older] == [r["night_id"] for r in full]


def test_a_second_refresh_fuses_nothing_again(monkeypatch: Any) -> None:
    hub = _hub()
    calls = _count_fusions(monkeypatch)
    first = hub.get_sleep_overview(LEFT, nights=365)
    cold = calls[0]
    assert cold >= NIGHTS - 1
    second = hub.get_sleep_overview(LEFT, nights=365)
    assert calls[0] == cold
    assert second["nights"] == first["nights"]


def test_a_changed_night_refuses_only_that_night(monkeypatch: Any) -> None:
    hub = _hub()
    engine = hub.devices[LEFT].engine
    hub.get_sleep_overview(LEFT, nights=365)
    calls = _count_fusions(monkeypatch)
    newest = engine.history_ids()[-1]
    engine.ingest_maint_csv(_csv(engine.nights[newest].start_ts + 90 * 60 + 600, 20))
    engine.nights[newest].samples.pop(next(iter(engine.nights[newest].samples)))
    engine._recompute_night(engine.nights[newest])
    hub.get_sleep_overview(LEFT, nights=365)
    assert 1 <= calls[0] <= 3  # the changed night (and a neighbour whose partner window it touches), not all


def test_history_token_moves_only_for_older_nights() -> None:
    hub = _hub()
    engine = hub.devices[LEFT].engine
    before = hub.sleep_history_rev(LEFT)
    newest = engine.nights[engine.history_ids()[-1]]
    engine._recompute_night(newest)  # an upload to the newest night
    assert hub.sleep_history_rev(LEFT) == before
    oldest = engine.nights[engine.history_ids()[0]]
    engine._recompute_night(oldest)
    assert hub.sleep_history_rev(LEFT) != before


def test_async_overview_equals_the_sync_one() -> None:
    hub = _hub()
    want = hub.get_sleep_overview(LEFT, nights=365)
    got = asyncio.run(hub.async_get_sleep_overview(LEFT, nights=365))
    assert got["nights"] == want["nights"]
    page = asyncio.run(hub.async_get_sleep_overview(LEFT, nights=365, skip=14))
    assert [r["night_id"] for r in page["nights"]] == [r["night_id"] for r in want["nights"][14:]]


def test_debug_rows_are_indexed_once_not_per_overview(monkeypatch: Any) -> None:
    hub = _hub()
    mac = LEFT
    rows = {"ASLEEP": {T0 + 60 * i: {"wokeup_forest_proba": 10, "score_awake": 1, "score_light": 2,
                                     "score_deep": 3, "score_rem": 4, "presence": 1} for i in range(90)}}
    hub._apply_debug_rows(mac, rows)
    seen = [0]
    real = debug_streams.index_rows

    def counting(r: Any) -> Any:
        seen[0] += 1
        return real(r)

    monkeypatch.setattr(debug_streams, "index_rows", counting)
    for _ in range(3):
        hub.get_sleep_overview(mac, nights=365)
        hub.get_night_detail(mac)
    assert seen[0] == 0
