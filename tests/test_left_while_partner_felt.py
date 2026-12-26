"""Shared bed: the sleeper left, the partner lies close, and the mat goes on reporting someone in bed.

Covered: the sleeper left and is reported late, lies against the partner, sits up against the headboard,
and the partner gets in first.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_partner_signal import EMPTY_A, EMPTY_B, LYING_A, LYING_B, _feed, _minute, _two_in_bed

from custom_components.openthings import hub as hub_module
from custom_components.openthings.const import EVENT_ASLEEP, EVENT_OUT_OF_BED, MODEL_WSM02
from custom_components.openthings.dual_mat_fusion import (
    fuse_night_session,
    fused_overview_row,
    live_left_since,
    live_partner_signal,
)
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.sleep_engine import SleepEngine

GONE_A = EMPTY_A + 1000  # 16 % of the lying load: the partner's arm
CLOSE_A = EMPTY_A + 1500  # 23 %
N = 40  # both lie asleep until this minute


def _judge(a: SleepEngine, b: SleepEngine) -> None:
    for own, other in ((a, b), (b, a)):
        own.set_partner_signal(live_partner_signal(own, other))
        own.set_left_since(live_left_since(own, other))


def _asleep_together() -> tuple[SleepEngine, SleepEngine]:
    a, b = _two_in_bed()
    for eng in (a, b):
        eng.mat_ends_stay = True
    _feed(a, 1, [(1, 80 + n % 4, 18, LYING_A) for n in range(N - 1)])
    _feed(b, 4, [(1, 64 + n % 3, 15, LYING_B) for n in range(N - 4)])
    _judge(a, b)
    return a, b


def _after(a: SleepEngine, b: SleepEngine, minutes: int, press: int, hr: float, rr: float, partner_press: int = LYING_B) -> None:
    _feed(a, N, [(1, hr, rr, press)] * minutes)
    _feed(b, N, [(1, 65, 15, partner_press)] * minutes)
    _judge(a, b)


def test_sleeper_who_left_is_out_of_bed_although_the_mat_feels_the_partner() -> None:
    a, b = _asleep_together()
    _feed(a, N, [(1, 65, 15, GONE_A)] * 17)
    _judge(a, b)
    assert a.occupied is True  # the partner's minutes are not here yet: nothing to compare

    _feed(b, N, [(1, 65, 15, LYING_B)] * 17)
    _judge(a, b)
    assert a.occupied is False and b.occupied is True
    assert a.in_bed is True  # what the mat says stays as it is
    snap = a.current_snapshot()
    assert snap["in_bed"] is False and snap["sleep_stage"] == "not_in_bed" and snap["heart_rate"] is None
    assert (snap["bed_state"], snap["bed_state_since_ts"]) == ("away", _minute(N))

    # An asleep push of this mat is the partner's sleep.
    a.ingest_event(EVENT_ASLEEP, _minute(N + 20))
    a.tick(_minute(N + 40))
    assert a.current_snapshot()["asleep"] is False and a.current_snapshot()["likely_asleep"] is False

    # The mat lets go in the end: the time of the exit does not move.
    a.ingest_event(EVENT_OUT_OF_BED, _minute(N + 45))
    assert a.in_bed is False and a.left_ts == 0
    assert a.current_snapshot()["bed_state_since_ts"] == _minute(N)


@pytest.mark.parametrize(
    ("minutes", "press", "hr", "rr", "partner_press"),
    [
        pytest.param(17, CLOSE_A, 79, 16, LYING_B, id="own heartbeat, lying against the partner"),
        pytest.param(17, EMPTY_A + 2600, 65, 15, LYING_B, id="sitting up, only the partner felt"),
        pytest.param(9, GONE_A, 65, 15, LYING_B, id="a trip of nine minutes"),
        pytest.param(17, GONE_A, 65, 15, LYING_B + 2000, id="moved over onto the partner's mat"),
        pytest.param(17, GONE_A, 0, 0, LYING_B, id="no heartbeat to compare"),
        pytest.param(17, GONE_A, 65, 15, EMPTY_B + 1000, id="partner hardly on their own mat"),
    ],
)
def test_someone_still_in_bed_is_never_called_away(
    minutes: int, press: int, hr: float, rr: float, partner_press: int
) -> None:
    a, b = _asleep_together()
    _after(a, b, minutes, press, hr, rr, partner_press)
    assert a.occupied is True and b.occupied is True


def test_the_verdict_ends_with_the_weight_back_or_the_partner_gone() -> None:
    a, b = _asleep_together()
    _after(a, b, 17, GONE_A, 65, 15)
    assert a.occupied is False
    _feed(a, N + 17, [(0, 82, 18, LYING_A)] * 2)
    _judge(a, b)
    assert a.occupied is True
    assert a.current_snapshot()["bed_state"] == "awake_in_bed"

    a, b = _asleep_together()
    _after(a, b, 17, GONE_A, 65, 15)
    b.ingest_event(EVENT_OUT_OF_BED, _minute(N + 18))
    _judge(a, b)
    # Alone in the bed the heartbeat can only be this sleeper's; an empty mat reports the exit itself.
    assert a.occupied is True


def test_a_silent_partner_mat_does_not_hold_the_verdict() -> None:
    a, b = _asleep_together()
    _after(a, b, 17, GONE_A, 65, 15)
    assert a.occupied is False
    _feed(a, N + 17, [(1, 65, 15, GONE_A)] * 40)  # nothing from the partner's mat for 40 minutes
    _judge(a, b)
    assert a.occupied is False
    _feed(a, N + 57, [(1, 65, 15, GONE_A)] * 10)
    _judge(a, b)
    assert a.occupied is True


MAC_A, MAC_B = "00:24:e4:00:00:0a", "00:24:e4:00:00:0b"


class _Request:
    remote, secure, transport, headers = "192.0.2.10", True, None, {}
    content_type, can_read_body = "application/x-www-form-urlencoded", False

    def __init__(self, query: dict[str, str]) -> None:
        self.query = query


@pytest.mark.parametrize("how", ["event", "minute rows"])
def test_the_bed_is_never_shown_empty_when_the_partner_leaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The verdict on one mat needs the partner in bed: it is gone before the partner's exit is announced."""
    monkeypatch.setattr(hub_module, "clamp_event_epoch", lambda epoch: epoch)  # these nights are in the future
    a, b = _asleep_together()
    b.mat_ends_stay = False  # firmware whose rows end the stay
    _after(a, b, 17, GONE_A, 65, 15)
    assert a.occupied is False
    hub = OpenThingsHub(
        None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs",
        device_configs=[
            {"mac": mac, "name": side, "model": MODEL_WSM02, "secret": side * 8, "bed_id": "bed", "bed_side": side}
            for mac, side in ((MAC_A, "left"), (MAC_B, "right"))
        ],
    )
    hub.devices[MAC_A].engine, hub.devices[MAC_B].engine = a, b
    hub._sessions["s"] = MAC_B
    shown: list[tuple[bool, bool]] = []
    hub._notify_device_and_partner = lambda _mac: shown.append((a.occupied, b.occupied))  # type: ignore[method-assign]

    async def leave() -> None:
        if how == "event":
            await hub._handle_event(_Request({"sessionid": "s", "type": "75", "epoch": str(_minute(N + 18))}))
            return
        rows = {"types": [44, 11, 57, 66], "dates": [_minute(N + 17)], "vasistas": [[15, 0, 0, EMPTY_B]]}
        await hub._handle_measure(
            _Request({"action": "storewamhf", "sessionid": "s", "measuregrps": json.dumps([{"model": 63, **rows}])})
        )

    asyncio.run(leave())
    assert shown == [(True, False)]


def test_a_mat_set_off_by_the_partner_is_corrected_in_the_report_only() -> None:
    a, b = _two_in_bed()
    a.load_ref_hist = [LYING_A - EMPTY_A] * 3
    _feed(a, 1, [(0, 65, 15, GONE_A)] * 60)
    _feed(b, 4, [(0, 65, 15, LYING_B)] * 57)
    _judge(a, b)
    # He may get in at any moment, and the mat would not say so.
    assert a.occupied is True

    _feed(a, 61, [(1, 80 + n % 4, 18, LYING_A) for n in range(60)])
    _feed(b, 61, [(1, 64 + n % 3, 15, LYING_B) for n in range(60)])
    for eng, empty in ((a, EMPTY_A), (b, EMPTY_B)):
        _feed(eng, 121, [(15, 0, 0, empty)] * 3)  # both up: every night ends with an empty mat
    night = a._latest_night()
    view = fuse_night_session(night, b, "partner")
    assert view.night.start_ts == _minute(61)
    assert {view.night.samples[_minute(n)].stage for n in range(4, 61)} == {15}
    assert view.withings_score["metrics"]["time_in_bed_s"] == 60 * 60


def test_both_on_the_partners_mat_at_first_stay_in_bed_in_the_report() -> None:
    a, b = _two_in_bed()
    _feed(a, 1, [(0, 65, 15, GONE_A)] * 60)
    _feed(b, 4, [(0, 65, 15, LYING_B + 2500)] * 57)  # heavier than the partner alone later
    _feed(a, 61, [(1, 80 + n % 4, 18, LYING_A) for n in range(60)])
    _feed(b, 61, [(1, 64 + n % 3, 15, LYING_B) for n in range(60)])
    for eng, empty in ((a, EMPTY_A), (b, EMPTY_B)):
        _feed(eng, 121, [(15, 0, 0, empty)] * 3)
    night = a._latest_night()
    view = fuse_night_session(night, b, "partner")
    assert view.night.start_ts == night.start_ts
    assert view.night.samples[_minute(30)].stage == 0


def test_the_night_ends_when_the_sleeper_left() -> None:
    a, b = _asleep_together()
    _after(a, b, 38, GONE_A, 65, 15)
    a.ingest_event(EVENT_OUT_OF_BED, _minute(N + 38))
    _feed(a, N + 38, [(15, 0, 0, EMPTY_A)] * 3)
    night = a._latest_night()
    night.night_events["durationtobedout"] = 38 * 60  # the mat's own idea of getting up
    view = fuse_night_session(night, b, "partner")
    assert view.withings_score["metrics"]["duration_to_wakeup_s"] == 0
    assert view.night.end_ts == fused_overview_row(night, view)["end_ts"] == _minute(N)
    assert view.withings_score["metrics"]["awake_s"] == 0
    assert night.samples[_minute(N + 5)].stage == 1 and night.end_ts == _minute(N + 38)  # the stored night is untouched
