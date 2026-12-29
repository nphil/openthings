"""Firmware 130+: a mat with little weight left asks whether the other side of the bed is occupied.

The mat decides; the hub only answers, and only what the other mat itself says. A wrong "yes" could call a sleeper on the
edge of the mat away, so every doubt has to end in silence. Invented beds only.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from custom_components.openthings.const import (
    ASKS_OTHER_SIDE_MIN_FIRMWARE,
    EVENT_AWAKE,
    EVENT_IN_BED,
    EVENT_LIGHT,
    EVENT_OUT_OF_BED,
    SIDE_QUESTION_S,
    SIDE_WITNESS_S,
)
from custom_components.openthings.hub import OpenThingsHub
from tests.test_hub_auth import IP_A, IP_B, MAT_A, MAT_B, SECRET_B, call, event, login, make_hub, status


class Bed:
    """Two mats talking to a hub the way real ones do."""

    def __init__(self, hub: OpenThingsHub, shared: bool = True) -> None:
        self.hub, self.now, self.sid = hub, int(time.time()) - 40, {}
        hub._created = self.now - 3600  # it has run for a while
        for mac, side in ((MAT_A, "left"), (MAT_B, "right")):
            hub.devices[mac].calibration_profile = {
                "cal_enabled": True, "partner_ratio": 16, "partner_weight_mmhg": 14.0, "dp_enter_min": 1500,
            }
            if shared:
                hub.devices[mac].bed_id, hub.devices[mac].bed_side = "bed", side

    async def join(self, fw_a: int = ASKS_OTHER_SIDE_MIN_FIRMWARE, fw_b: int = ASKS_OTHER_SIDE_MIN_FIRMWARE) -> None:
        self.sid[MAT_A], _ = await login(self.hub, remote=IP_A, fw=fw_a)
        self.sid[MAT_B], _ = await login(self.hub, MAT_B, SECRET_B, remote=IP_B, fw=fw_b)

    async def says(self, mac: str, etype: int, secure: bool = True, at: int | None = None) -> str | None:
        """The mat sends one event, a few seconds after the last; returns the command in the reply."""
        self.now += 2
        a = mac == MAT_A
        req = event(self.sid[mac], etype, self.now if at is None else at, remote=IP_A if a else IP_B, secure=secure, uid=42 if a else 43)
        resp = await call(self.hub, "_handle_event", req)
        assert status(resp) == 0
        return resp.headers.get("X-Yow-Cmd")

    async def both_in_bed(self) -> None:
        assert await self.says(MAT_A, EVENT_IN_BED) is None
        assert await self.says(MAT_B, EVENT_IN_BED) is None


def play(tmp_path: Path, script: Any, *, shared: bool = True, **firmware: int) -> None:
    async def go() -> None:
        bed = Bed(make_hub(tmp_path), shared)
        await bed.join(**firmware)
        await script(bed)

    asyncio.run(go())


def test_the_question_is_answered_in_its_own_reply_only(tmp_path: Path) -> None:
    async def script(bed: Bed) -> None:
        await bed.both_in_bed()
        assert await bed.says(MAT_A, EVENT_LIGHT) == "beside"
        assert bed.hub.devices[MAT_A].engine.in_bed, "the hub answers, it does not end the stay"
        assert await bed.says(MAT_A, EVENT_AWAKE) is None, "a later reply could meet another question"
        assert await bed.says(MAT_A, EVENT_OUT_OF_BED) is None
        assert not bed.hub.devices[MAT_A].engine.in_bed
        assert await bed.says(MAT_A, EVENT_IN_BED) is None

    play(tmp_path, script)


def test_nobody_on_the_other_side_is_no_answer(tmp_path: Path) -> None:
    async def script(bed: Bed) -> None:
        await bed.says(MAT_A, EVENT_IN_BED)
        assert await bed.says(MAT_A, EVENT_LIGHT) is None, "that mat has never said anything"
        await bed.says(MAT_B, EVENT_IN_BED)
        await bed.says(MAT_B, EVENT_OUT_OF_BED)
        assert await bed.says(MAT_A, EVENT_LIGHT) is None

    play(tmp_path, script)


def test_two_sleepers_at_their_edges_never_both_get_an_answer(tmp_path: Path) -> None:
    async def script(bed: Bed) -> None:
        await bed.both_in_bed()
        assert await bed.says(MAT_B, EVENT_LIGHT) == "beside"
        assert await bed.says(MAT_A, EVENT_LIGHT) is None
        # B may lie properly again, but nothing says so: it vouches for nobody until its next stay
        assert await bed.says(MAT_A, EVENT_LIGHT) is None
        await bed.says(MAT_B, EVENT_OUT_OF_BED)
        await bed.says(MAT_B, EVENT_IN_BED)
        assert await bed.says(MAT_A, EVENT_LIGHT) == "beside"

    play(tmp_path, script)


def test_late_copies_and_events_out_of_order_vouch_for_nobody(tmp_path: Path) -> None:
    async def script(bed: Bed) -> None:
        await bed.both_in_bed()
        entry = bed.now
        await bed.says(MAT_B, EVENT_LIGHT)
        asked = bed.now
        for again in (entry, asked):
            await bed.says(MAT_B, EVENT_IN_BED, at=again)
            assert await bed.says(MAT_A, EVENT_LIGHT) is None

    play(tmp_path, script)


def test_an_old_question_is_not_answered(tmp_path: Path) -> None:
    async def script(bed: Bed) -> None:
        await bed.both_in_bed()
        now = int(time.time())
        assert await bed.says(MAT_A, EVENT_LIGHT, at=now - SIDE_QUESTION_S - 30) is None
        assert await bed.says(MAT_A, EVENT_LIGHT, at=now) == "beside"

    play(tmp_path, script)


def test_after_a_restart_of_home_assistant_nobody_vouches_until_the_next_entry(tmp_path: Path) -> None:
    async def script(bed: Bed) -> None:
        await bed.both_in_bed()
        entry = bed.now
        await bed.says(MAT_B, EVENT_LIGHT)
        new = make_hub(tmp_path / "again")
        later = Bed(new)
        new._created, later.now = bed.now + 1, bed.now + 1
        for mac in (MAT_A, MAT_B):
            old = bed.hub.devices[mac].engine
            new.devices[mac].engine.note_mat_report(old.mat_in_bed, old.mat_report_ts)
        await later.join()
        assert await later.says(MAT_A, EVENT_LIGHT) is None
        await later.says(MAT_B, EVENT_IN_BED, at=entry)  # a copy the mat had kept: its question came after it
        assert await later.says(MAT_A, EVENT_LIGHT) is None
        await later.says(MAT_B, EVENT_IN_BED)
        assert await later.says(MAT_A, EVENT_LIGHT) == "beside"

    play(tmp_path, script)


@pytest.mark.parametrize("why", ["older firmware", "no limits", "limits switched off by hand", "limits being switched off", "silent for long", "its live frame says empty"])
def test_who_cannot_ask_or_is_not_heard_vouches_for_nobody(tmp_path: Path, why: str) -> None:
    async def script(bed: Bed) -> None:
        other = bed.hub.devices[MAT_B]
        await bed.both_in_bed()
        if why == "no limits":
            other.calibration_profile = {}
        elif why == "limits switched off by hand":
            other.calibration_profile["cal_enabled"] = False
        elif why == "its live frame says empty":
            other.engine.note_mat_report(False, bed.now + 1)
        elif why == "limits being switched off":
            other.calibration_profile["pending_off"] = "limits"
        elif why == "silent for long":
            other.last_seen = time.time() - SIDE_WITNESS_S - 60
        assert await bed.says(MAT_A, EVENT_LIGHT) is None

    play(tmp_path, script, fw_b=129 if why == "older firmware" else ASKS_OTHER_SIDE_MIN_FIRMWARE)


def test_mats_of_different_beds_know_nothing_of_each_other(tmp_path: Path) -> None:
    async def script(bed: Bed) -> None:
        await bed.both_in_bed()
        assert await bed.says(MAT_A, EVENT_LIGHT) is None

    play(tmp_path, script, shared=False)


def test_the_answer_goes_over_tls_only_and_never_in_place_of_a_command(tmp_path: Path) -> None:
    async def script(bed: Bed) -> None:
        await bed.both_in_bed()
        assert await bed.says(MAT_A, EVENT_LIGHT, secure=False) is None
        bed.hub.queue_device_command(MAT_A, "ble")
        assert await bed.says(MAT_A, EVENT_LIGHT) == "ble"

    play(tmp_path, script)


@pytest.mark.parametrize("shared", [True, False])
def test_a_mat_that_no_longer_shares_its_bed_loses_its_partner_limits(tmp_path: Path, shared: bool) -> None:
    async def script(bed: Bed) -> None:
        dev = bed.hub.devices[MAT_A]
        bed.hub.bed_calibration.on_checkin(MAT_A)
        assert bool(dev.calibration_profile.get("pending_off")) is not shared
        assert bool(dev.calibration_profile.get("needs_recalibration")) is not shared

    play(tmp_path, script, shared=shared)
