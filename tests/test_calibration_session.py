"""The bed calibration session: a real hub, fake mats on its UDP channel and a fake clock."""

from __future__ import annotations

import asyncio
import json
import struct
import time
from types import SimpleNamespace
from typing import Any

import pytest

from async_helpers import until
from custom_components.openthings import calibration_session as session_module
from custom_components.openthings.calibration import (
    CTRL_FMT,
    OP_RESET_CALIB,
    OP_SET_CALIB,
    TELEM_FMT,
    TELEM_MAGIC,
    decode_telemetry_packet,
    derive_live_key,
    encode_control_packet,
    siphash24,
)
from custom_components.openthings.calibration_session import CalibrationError
from custom_components.openthings.const import (
    EVENT_IN_BED,
    EVENT_OUT_OF_BED,
    CONF_BED_ID,
    CONF_BED_SIDE,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_SECRET,
    MODEL_WSM02,
)
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.presence import mat_is_stale
from custom_components.openthings.calibration_session import (
    STAGE_EMPTY,
    PresenceSettings,
    check_nights,
    model_ticks,
    usable,
    window_weight,
)
from custom_components.openthings.sleep_engine import MinuteSample, NightSession, SleepEngine

A, B = "00:24:e4:aa:00:01", "00:24:e4:aa:00:02"
SECRET = "0123456789abcdef0123456789abcdef"
EMPTY = 3400  # the fake mats' empty level, 0.01 mmHg
NAMES = {A: "Ann", B: "Ben"}
LIGHT = 300  # a sleeper the mat does not notice on its own


def telemetry(
    mac: str,
    *,
    tx_seq: int,
    uptime_ms: int,
    load: int,
    lying: bool,
    cal: bool = False,
    dirty: bool = False,
    dp_enter: int = 0,
    pf_enter: int = 0,
    exit_ticks: int = 0,
    ratio: int = 0,
    weight: int = 0,
    faint: bool = False,
) -> bytes:
    """A version 2 live frame: an own sleeper, only the partner's weight, or an empty mat."""
    p_dc = EMPTY + load
    if lying:
        score, hr2, bcg, hr_peak, movement, dp_norm = 900, 3000, 5000, 3000, 200, 300
        score = 660 if faint else score  # in bed by the forest score, but only with the weight too
    elif load:
        score, hr2, bcg, hr_peak, movement, dp_norm = 400, 0, 500, 500, 50, 100
    else:
        score, hr2, bcg, hr_peak, movement, dp_norm = 0, 0, 40, 0, 0, 0
    bcg += uptime_ms // 2000 % 2  # like the firmware, new readings every 2 s
    flags = ((0x01 if faint else 0x03) if lying else 0) | 0x04 | (0x08 if cal else 0) | (0x10 if dirty else 0) | 0x40
    base = EMPTY | ratio << 16 | weight << 24
    body = struct.pack(
        TELEM_FMT[:-1],
        TELEM_MAGIC,
        2,
        flags,
        1,
        exit_ticks,
        tx_seq,
        uptime_ms,
        p_dc,
        p_dc,
        base - (1 << 32) if base >= 1 << 31 else base,
        movement,
        bcg,
        hr2,
        dp_norm,
        score,
        hr_peak,
        dp_enter,
        pf_enter,
        0,
    )
    return body + struct.pack("<Q", siphash24(derive_live_key(mac, SECRET), body))


class FakeMat:
    def __init__(self, mac: str, port: int) -> None:
        self.mac, self.port = mac, port
        self.key = derive_live_key(mac, SECRET)
        self.load = 0
        self.lying = False
        self.silent = False
        self.deaf = False  # ignores SET and RESET
        self.faint = False  # a sleeper the stock detector does not see
        self.uptime = 3_600_000
        self.seq = 0
        self.dirty = 0
        self.cal = False
        self.dp_enter = self.pf_enter = self.exit_ticks = self.ratio = self.weight = 0
        self.writes: list[tuple[int, int, int, int]] = []  # (op, entry, ratio, weight)

    def receive(self, data: bytes) -> None:
        assert struct.unpack_from("<Q", data, 28)[0] == siphash24(self.key, data[:28])
        _, op, _, _, _, _, dp, pf, ex, cal, _, pad = struct.unpack_from(CTRL_FMT, data)
        if op not in (OP_SET_CALIB, OP_RESET_CALIB):
            return
        self.writes.append((op, dp, pad[0], pad[1]))
        if self.deaf:
            return
        if op == OP_SET_CALIB:
            self.dp_enter, self.pf_enter, self.exit_ticks, self.cal = dp, pf, ex, bool(cal & 1)
            self.ratio, self.weight = pad[0], pad[1]
        else:
            self.dp_enter = self.pf_enter = self.exit_ticks = self.ratio = self.weight = 0
            self.cal = False
        self.dirty = 3

    def frame(self) -> bytes:
        self.seq += 1
        dirty = self.dirty > 0
        self.dirty -= dirty
        return telemetry(
            self.mac,
            tx_seq=self.seq,
            uptime_ms=(self.uptime - 300_000) % 2**32,  # as the mat sends it: its clock starts 5 minutes before zero
            load=self.load,
            lying=self.lying,
            cal=self.cal,
            dirty=dirty,
            dp_enter=self.dp_enter,
            pf_enter=self.pf_enter,
            exit_ticks=self.exit_ticks,
            ratio=self.ratio,
            weight=self.weight,
            faint=self.faint,
        )


class Rig:
    """A hub with a one or two mat bed; `tick` moves the fake clock half a second."""

    def __init__(self, macs: tuple[str, ...] = (A, B), firmware: int = 125) -> None:
        sides = ("left", "right") if len(macs) > 1 else ("single",)
        self.hub = OpenThingsHub(
            None,
            lan_host="127.0.0.1",
            tls_port=0,
            http_port=0,
            udp_port=0,
            device_configs=[
                {
                    CONF_MAC: mac,
                    CONF_NAME: NAMES[mac],
                    CONF_MODEL: MODEL_WSM02,
                    CONF_SECRET: SECRET,
                    CONF_BED_ID: "bed",
                    CONF_BED_SIDE: side,
                }
                for mac, side in zip(macs, sides)
            ],
        )
        self.mats = {mac: FakeMat(mac, 40001 + i) for i, mac in enumerate(macs)}
        ports = {m.port: m for m in self.mats.values()}
        self.hub._udp_transport = SimpleNamespace(
            sendto=lambda data, addr: ports[addr[1]].receive(data),
            get_extra_info=lambda name, default=None: ("127.0.0.1", 9),
        )
        self.hub._calib_device_udp_ports = {m.mac: m.port for m in self.mats.values()}
        for mac in macs:
            dev = self.hub.devices[mac]
            dev.firmware_version = firmware
            dev.last_ip = "127.0.0.1"
            dev.last_seen = time.time()
        self.manager = self.hub.bed_calibration
        self.manager.auto_tick = False
        self.t = 0.0
        self.wall0 = float(int(time.time()) - 7200)
        self.manager.clock = lambda: self.t
        self.manager.wall = lambda: self.wall0 + self.t

    def phase(self) -> str:
        return self.manager.state(next(iter(self.mats)))["phase"]

    def state(self) -> dict[str, Any]:
        return self.manager.state(next(iter(self.mats)))

    def lie(self, loads: dict[str, int], lying: tuple[str, ...] = ()) -> None:
        for mac, mat in self.mats.items():
            mat.load = loads.get(mac, 0)
            mat.lying = mac in lying

    async def tick(self, seconds: float = 0.5) -> None:
        for _ in range(round(seconds * 2)):
            self.t += 0.5
            for mat in self.mats.values():
                mat.uptime += 500
                if not mat.silent:
                    self.hub._on_udp_datagram(mat.frame(), ("127.0.0.1", mat.port))
            self.manager.tick()
            await asyncio.sleep(0)

    async def delivered(self) -> None:
        """Keep the mats streaming until no switch-off or reset is being sent."""
        while self.manager._offs:
            await self.tick()

    async def action(self, action: str, value: str | None = None) -> dict[str, Any]:
        """Press a button on the screen the card shows now."""
        state = self.state()
        return await self.manager.action(
            action, next(iter(self.mats)), session_id=state["session_id"], rev=state["rev"], value=value
        )

    async def analysed(self) -> dict[str, Any]:
        await until(lambda: self.phase() != "analysing", 60)
        return self.state()

    async def begin(self, part: str, mac: str) -> None:
        self.lie({})
        self.manager.start(part, mac, "mattress")
        await self.tick(5)
        assert self.phase() == "ready"
        await self.action("begin")

    async def follow(self, poses: dict[str, tuple[dict[str, int], tuple[str, ...]]]) -> dict[str, Any]:
        """Take each position as the card asks for it, until the recording is over."""
        for _ in range(2000):
            state = self.state()
            if state["phase"] not in ("move", "hold"):
                break
            self.lie(*poses[state["step"]["id"]])
            await self.tick()
        return await self.analysed()

    async def record(self, part: str, mac: str, poses: dict) -> dict[str, Any]:
        await self.begin(part, mac)
        return await self.follow(poses)


def solo_poses(mac: str, other: str | None, lying: int = 1800, felt: int = 200) -> dict:
    def pose(load: int, seen: int) -> tuple[dict[str, int], tuple[str, ...]]:
        loads = {mac: load}
        if other:
            loads[other] = seen
        return loads, (mac,)

    return {
        "empty": ({}, ()),
        "normal": pose(lying, felt),
        "edge": pose(lying - 100, felt // 2),
        "middle": pose(lying - 150, felt),
        "sitting": pose(lying + 300, felt),
        "out": ({}, ()),
    }


def together_poses(lying: int = 1800, felt: int = 200) -> dict:
    both = ({A: lying, B: lying}, (A, B))
    return {
        "both_normal": both,
        "both_close": ({A: lying + 100, B: lying + 100}, (A, B)),
        "first_out": ({A: felt, B: lying}, (B,)),
        "first_back": both,
        "second_out": ({A: lying, B: felt}, (A,)),
        "both_out": ({}, ()),
    }


async def calibrate(rig: Rig, lying: int = 1800, felt: int = 200, solo_felt: int | None = None) -> dict[str, Any]:
    """Every part of the bed; returns the state with the result."""
    if len(rig.mats) == 1:
        return await rig.record("solo", A, solo_poses(A, None, lying))
    for mac, other in ((A, B), (B, A)):
        state = await rig.record("solo", mac, solo_poses(mac, other, lying, solo_felt or felt))
        assert (state["phase"], state["result"]) == ("done", None)
    return await rig.record("together", A, together_poses(lying, felt))


async def run_check(rig: Rig) -> dict[str, Any]:
    """Get in and out as the last step asks."""
    for _ in range(3000):
        state = rig.state()
        if state["phase"] != "checking":
            break
        step = state["step"]
        if step["id"] == "check_end" and step["chosen"] is None:
            await rig.action("finish", "out")
        if step["id"] in ("check_wait", "check_end"):
            rig.lie({})
        elif step["id"] == "check_in":
            rig.lie({mac: 1800 for mac in rig.mats}, tuple(rig.mats))
        else:
            leaver = step["who"][0]
            stayers = tuple(mac for mac in rig.mats if mac != leaver)
            rig.lie({leaver: 200 if stayers else 0, **{mac: 1800 for mac in stayers}}, stayers)
        await rig.tick()
    return rig.state()


def missed_by_the_mat(rig: Rig) -> None:
    """A silent stock detector and an entry limit above the LIGHT sleeper: the mat does not see them now."""
    mat = rig.mats[A]
    mat.faint, mat.cal, mat.dp_enter = True, True, 800


def released(rig: Rig) -> bool:
    return not rig.hub._presence_holds and not any(rig.hub._calib_subs.get(mac) for mac in rig.mats)


def scenario(fn) -> None:
    async def run() -> None:
        rigs: list[Rig] = []

        def make(*args: Any, **kwargs: Any) -> Rig:
            rigs.append(Rig(*args, **kwargs))
            return rigs[-1]

        try:
            await fn(make)
        finally:
            for rig in rigs:
                await rig.manager.async_stop()

    asyncio.run(run())


def minutes(start: float, count: int, stage: int, press: int) -> dict[int, MinuteSample]:
    first = int(start) - int(start) % 60
    return {
        first + 60 * i: MinuteSample(t=first + 60 * i, stage=stage, press_mean=press, hr=60.0)
        for i in range(count)
    }


def night(samples: dict[int, MinuteSample]) -> NightSession:
    return NightSession(str(min(samples)), min(samples), max(samples), in_progress=False, samples=samples)


def test_frames_and_control_packets_carry_the_partner_limits() -> None:
    frame = decode_telemetry_packet(
        telemetry(A, tx_seq=1, uptime_ms=10, load=1200, lying=True, cal=True, ratio=16, weight=200, dp_enter=2000),
        derive_live_key(A, SECRET),
    )
    assert frame is not None
    assert (frame["partner_ratio"], frame["partner_weight"], frame["dp_enter_min"]) == (16, 200, 2000)
    assert (frame["base_p"], frame["delta_p"], frame["hr_peak"], frame["movement"]) == (EMPTY, 1200, 3000, 200)
    packet = encode_control_packet(b"k" * 16, op=OP_SET_CALIB, seq=1, ratio=16, weight=200)
    assert (packet[20], packet[21]) == (16, 200)


def test_two_mat_bed_from_first_solo_part_to_checked_limits() -> None:
    async def run(make) -> None:
        rig = make()
        await rig.begin("solo", A)
        with pytest.raises(CalibrationError, match="already running"):
            rig.manager.start("solo", B, "mattress")
        state = await rig.follow(solo_poses(A, B))
        assert (state["phase"], state["result"]) == ("done", None)
        assert state["parts_done"] == {"solo": [A], "together": False}
        with pytest.raises(CalibrationError) as err:
            rig.manager.start("together", A, "mattress")
        assert err.value.code == "needs_solo_first"

        await rig.record("solo", B, solo_poses(B, A))
        state = await rig.record("together", A, together_poses())
        result = state["result"]
        assert state["phase"] == "result" and result["accepted"], result
        limits = {m["mac"]: m["limits"] for m in result["mats"]}
        for mac in (A, B):
            assert limits[mac]["ratio"] in session_module.RATIOS
            assert 2.0 < limits[mac]["weight_mmhg"] < 18.0  # above the partner, below the sleeper
            assert 8.0 < limits[mac]["entry_mmhg"] < 16.5
        assert rig.hub._presence_holds  # still held while the result is on screen

        await rig.action("apply")
        await rig.tick(5)
        assert rig.phase() == "checking"
        for mac, mat in rig.mats.items():
            profile = rig.hub.devices[mac].calibration_profile
            assert (mat.ratio, mat.weight * 0.25) == (limits[mac]["ratio"], limits[mac]["weight_mmhg"])
            assert mat.dp_enter == round(limits[mac]["entry_mmhg"] * 100)
            assert profile["partner_ratio"] == mat.ratio
            assert profile["partner_weight_mmhg"] == limits[mac]["weight_mmhg"]
            assert profile["calibrated_lying_mmhg"] == 18.0 and profile["placement"] == "mattress"

        state = await run_check(rig)
        assert state["phase"] == "done", state
        assert [c["state"] for c in state["check"]] == ["passed", "passed"]
        assert state["calibrated_at"] and released(rig)

    scenario(run)


def test_one_mat_bed() -> None:
    async def run(make) -> None:
        rig = make((A,))
        missed_by_the_mat(rig)
        state = await calibrate(rig, lying=LIGHT)
        assert state["phase"] == "result" and state["result"]["accepted"], state["result"]
        assert [s["id"] for s in state["steps"]] == ["empty", "normal", "edge", "sitting", "out"]
        await rig.action("apply")
        await rig.tick(5)
        state = await run_check(rig)
        assert state["phase"] == "done" and released(rig)
        with pytest.raises(CalibrationError):
            rig.manager.start("together", A, "mattress")

    scenario(run)


def test_apply_that_one_mat_never_takes_restores_the_other_and_can_be_retried() -> None:
    async def run(make) -> None:
        rig = make()
        await calibrate(rig)
        rig.mats[A].deaf = True
        await rig.action("apply")
        await rig.tick(16)
        state = rig.state()
        assert state["phase"] == "result" and state["error"]["code"] == "apply_failed", state
        assert [m["settings"] for m in state["apply"]["mats"]] == ["old", "old"]
        for mac, mat in rig.mats.items():
            assert (mat.ratio, mat.weight, mat.dp_enter, mat.cal) == (0, 0, 0, False)
            assert not rig.hub.devices[mac].calibration_profile.get("partner_ratio")
        rig.mats[A].deaf = False
        await rig.action("apply")
        await rig.tick(5)
        assert rig.phase() == "checking" and rig.mats[A].ratio
        # Cancel in the last check keeps what was applied.
        writes = len(rig.mats[A].writes)
        await rig.action("cancel")
        await rig.tick(5)
        assert rig.phase() == "cancelled" and released(rig)
        assert rig.mats[A].ratio and len(rig.mats[A].writes) == writes
        assert rig.hub.devices[A].calibration_profile["partner_ratio"]

    scenario(run)


def test_an_apply_that_cannot_be_undone_says_which_mat_holds_what() -> None:
    async def run(make) -> None:
        rig = make()
        await calibrate(rig)
        rig.mats[A].deaf = True
        await rig.action("apply")
        await rig.tick(5)
        rig.mats[B].deaf = True  # took the new settings, then stopped listening
        await rig.tick(20)
        state = rig.state()
        assert state["error"]["code"] == "apply_partial", state
        held = {m["mac"]: m["settings"] for m in state["apply"]["mats"]}
        assert held == {A: "old", B: "new"} and "Ben's mat has the new settings" in state["error"]["message"]
        assert rig.hub.devices[B].calibration_profile["partner_ratio"]

    scenario(run)


def test_cancel_while_applying_puts_the_old_settings_back() -> None:
    async def run(make) -> None:
        rig = make()
        await calibrate(rig)
        rig.mats[A].deaf = True
        await rig.action("apply")
        await rig.tick(3)
        assert rig.mats[B].ratio
        await rig.action("cancel")
        await rig.tick(5)
        assert rig.phase() == "cancelled" and released(rig)
        assert not rig.mats[B].ratio and not rig.hub.devices[B].calibration_profile.get("partner_ratio")

    scenario(run)


def test_a_button_from_an_older_screen_and_a_needed_position_are_refused() -> None:
    async def run(make) -> None:
        rig = make()
        rig.lie({})
        rig.manager.start("solo", A, "mattress")
        await rig.tick(5)
        old = rig.state()
        await rig.action("begin")
        for session_id, rev in ((old["session_id"], old["rev"]), (None, None), ("other", rig.state()["rev"])):
            with pytest.raises(CalibrationError) as err:
                await rig.manager.action("cancel", A, session_id=session_id, rev=rev)
            assert err.value.code == "stale"
        assert rig.state()["rev"] > old["rev"] and rig.state()["step"]["can_skip"] is False
        with pytest.raises(CalibrationError) as err:
            await rig.action("skip")
        assert err.value.code == "not_skippable"

    scenario(run)


@pytest.mark.parametrize("choice", ["out", "stay"])
def test_the_bed_stays_held_until_the_sleepers_say_how_it_ends(choice: str) -> None:
    async def run(make) -> None:
        rig = make()
        await calibrate(rig)
        await rig.action("apply")
        await rig.tick(5)
        for _ in range(3000):
            state = rig.state()
            step = state["step"]
            if step["id"] == "check_end":
                break
            if step["id"] == "check_in":
                rig.lie({A: 1800, B: 1800}, (A, B))
            else:
                leaver = step["who"][0]
                stayer = B if leaver == A else A
                rig.lie({leaver: 200, stayer: 1800}, (stayer,))
            await rig.tick()
        rig.lie({A: 1800}, (A,))
        await rig.tick(20)
        assert rig.state()["step"]["id"] == "check_end" and rig.hub._presence_holds
        await rig.action("finish", choice)
        await rig.tick(2)
        if choice == "out":
            assert rig.phase() == "checking" and rig.hub._presence_holds
            rig.lie({})
            await rig.tick(5)
        assert rig.phase() == "done" and released(rig)
        assert rig.hub.devices[A].engine.in_bed is (choice == "stay")

    scenario(run)


def test_one_mat_that_already_notices_its_sleeper_changes_nothing() -> None:
    async def run(make) -> None:
        state = await calibrate(make((A,)))
        assert state["phase"] == "result" and not state["result"]["accepted"]
        assert state["result"]["reason"].startswith("Nothing changed.")
        assert state["result"]["mats"][0]["limits"] is None

    scenario(run)


def test_a_session_cut_short_by_a_restart_closes_its_window(tmp_path) -> None:
    async def run(make) -> None:
        rig = make()
        rig.manager.data_dir = tmp_path
        await rig.begin("solo", A)
        started = int(rig.wall0)
        await rig.tick(30)
        await until(lambda: not rig.manager._tasks, 5)
        alive = int(rig.manager.wall())

        again = make()
        again.manager.data_dir = tmp_path
        await again.manager.async_load()
        [[first, last]] = again.hub.devices[A].engine.ignored
        assert first == started and alive - session_module.ALIVE_S - 1 <= last <= alive
        assert not (tmp_path / "active.json").exists()

    scenario(run)


def test_the_newest_report_of_the_session_decides_presence_and_held_mats_stay_available() -> None:
    async def run(make) -> None:
        rig = make()
        dev = rig.hub.devices[A]
        await rig.begin("solo", A)
        rig.mats[A].silent = True  # the last live frame said empty; then an event says otherwise
        await rig.tick(2)
        dev.engine.ingest_event(EVENT_IN_BED, int(rig.manager.wall()))
        dev.last_seen = time.time() - 86400
        assert not rig.hub.is_mat_stale(A)
        await rig.action("cancel")
        assert dev.engine.in_bed and rig.hub.is_mat_stale(A) is mat_is_stale(dev.last_seen, True, time.time())

    scenario(run)


def test_a_mat_started_shortly_before_the_session_waits_for_an_empty_bed() -> None:
    async def run(make) -> None:
        rig = make()
        rig.mats[A].uptime = 60_000
        await calibrate(rig)
        await rig.action("apply")
        await rig.tick(5)
        assert rig.state()["step"]["id"] == "check_wait"

    scenario(run)


def test_a_summary_covering_a_calibration_keeps_no_totals() -> None:
    engine = SleepEngine()
    start = int(time.time()) - 8 * 3600
    engine.ignore_between(start + 3600, start + 4500)
    engine.ingest_activity(
        "store", {"startdate": start, "enddate": start + 7200, "sleep_light": 5000, "completed": 1}
    )
    [night_] = engine.nights.values() or [None]
    assert night_ is None or "sleep_light" not in night_.activity_summary


def test_a_restarted_mat_waits_for_an_empty_bed_before_the_check() -> None:
    async def run(make) -> None:
        rig = make()
        await calibrate(rig)
        rig.mats[A].uptime = 1000
        await rig.tick()
        await rig.action("apply")
        await rig.tick(5)
        state = rig.state()
        assert state["phase"] == "checking" and state["step"]["id"] == "check_wait"
        rig.lie({A: 1800}, (A,))
        await rig.tick(30)
        assert rig.state()["step"]["seconds_left"] == 600
        rig.lie({})
        await rig.tick(590)
        assert rig.state()["step"]["id"] == "check_wait"
        await rig.tick(20)
        assert rig.state()["step"]["id"] == "check_in"

    scenario(run)


def test_a_position_never_taken_fails_the_step_and_can_be_redone() -> None:
    async def run(make) -> None:
        rig = make()
        await rig.begin("solo", A)
        rig.lie({A: 1800}, (A,))  # still in bed while the card asks for an empty one
        await rig.tick(50)
        state = rig.state()
        assert state["phase"] == "failed_step" and state["step"]["hint"]
        assert state["steps"][0]["state"] == "failed"
        await rig.action("redo")
        rig.lie({})
        await rig.tick(60)
        state = rig.state()
        assert state["steps"][0]["state"] == "done" and state["step"]["id"] == "normal"

    scenario(run)


def test_lost_stream_pauses_the_hold_then_fails_the_step() -> None:
    async def run(make) -> None:
        rig = make()
        await rig.begin("solo", A)
        await rig.tick(15)
        assert rig.phase() == "hold"
        rig.mats[B].silent = True
        await rig.tick(15)
        left = rig.state()["step"]["seconds_left"]
        await rig.tick(10)
        state = rig.state()
        assert state["phase"] == "hold" and state["step"]["seconds_left"] == left
        assert state["step"]["quality"] == "poor" and "Ben" in state["step"]["hint"]
        assert {m["mac"]: m["link"] for m in state["mats"]} == {A: "streaming", B: "lost"}
        await rig.tick(40)
        assert rig.phase() == "failed_step"
        rig.mats[B].silent = False
        await rig.action("redo")
        await rig.tick(60)
        assert rig.state()["steps"][0]["state"] == "done"

    scenario(run)


def test_a_mat_that_never_answers_ends_the_session() -> None:
    async def run(make) -> None:
        rig = make()
        rig.mats[B].silent = True
        rig.manager.start("solo", A, "mattress")
        await rig.tick(155)
        state = rig.state()
        assert state["phase"] == "error" and state["error"]["code"] == "mat_offline"
        assert "Ben" in state["error"]["message"] and released(rig)

    scenario(run)


@pytest.mark.parametrize(
    "phase", ["connecting", "ready", "move", "hold", "failed_step", "analysing", "result", "checking"]
)
def test_cancel_releases_the_bed_from_every_phase(phase: str) -> None:
    async def run(make) -> None:
        rig = make((A,))
        if phase in ("result", "checking"):
            missed_by_the_mat(rig)
            await calibrate(rig, lying=LIGHT)
            if phase == "checking":
                await rig.action("apply")
                await rig.tick(5)
        else:
            rig.manager.start("solo", A, "mattress")
        if phase not in ("connecting", "result", "checking"):
            await rig.tick(5)
        if phase in ("move", "hold", "failed_step", "analysing"):
            await rig.action("begin")
        if phase == "hold":
            await rig.tick(15)
        if phase == "failed_step":
            rig.lie({A: 1800}, (A,))
            await rig.tick(50)
        if phase == "analysing":
            poses = solo_poses(A, None)
            while rig.phase() in ("move", "hold"):
                rig.lie(*poses[rig.state()["step"]["id"]])
                await rig.tick()
        assert rig.phase() == phase
        assert rig.hub._presence_holds
        await rig.action("cancel")
        assert rig.phase() == "cancelled" and released(rig)
        await rig.tick(5)
        assert rig.phase() == "cancelled"
        await rig.action("discard")
        assert rig.phase() == "idle"

    scenario(run)


@pytest.mark.parametrize("ending", ["cancel", "error"])
def test_presence_is_held_for_the_session_and_its_rows_stay_out_of_nights(ending: str, monkeypatch) -> None:
    async def run(make) -> None:
        rig = make()
        engine = rig.hub.devices[A].engine
        await rig.begin("solo", A)
        during = int(rig.manager.wall())
        engine.in_bed = True  # what a check-in in the middle of the session would report
        assert not rig.hub.presence_occupied(A)
        assert not rig.hub.get_sleep_snapshot(A)["in_bed"]
        if ending == "error":

            def broken(*_: Any) -> None:
                raise RuntimeError("boom")

            monkeypatch.setattr(rig.manager, "_move", broken)
            await rig.tick()
            assert rig.state()["error"]["code"] == "internal"
        else:
            await rig.action("cancel")
        assert released(rig)
        assert not engine.in_bed  # taken over from the live frames

        def row(ts: int) -> str:
            return f"1,{ts},2,0,0,57,14,0,0,3500,0,0,0,0,0,0,0,0,0"

        assert engine.ingest_maint_csv(row(during)) == 0
        assert engine.ingest_maint_csv(row(int(rig.wall0) - 3600)) == 1

    scenario(run)


def test_start_is_refused_below_the_partner_rule_firmware_and_on_an_occupied_bed() -> None:
    async def run(make) -> None:
        old = make(firmware=124)
        with pytest.raises(CalibrationError) as err:
            old.manager.start("solo", A, "mattress")
        assert err.value.code == "firmware_upgrade_required"
        rig = make()
        rig.hub.devices[B].engine.in_bed = True
        with pytest.raises(CalibrationError) as err:
            rig.manager.start("solo", A, "mattress")
        assert err.value.code == "bed_occupied"
        rig.hub.devices[B].engine.in_bed = False
        rig.lie({B: 1800}, (B,))  # the live stream shows someone the stored state does not
        rig.manager.start("solo", A, "mattress")
        await rig.tick(5)
        assert rig.state()["error"]["code"] == "bed_occupied" and released(rig)

    scenario(run)


def test_a_partner_who_weighs_like_the_sleeper_is_rejected() -> None:
    async def run(make) -> None:
        rig = make()
        state = await calibrate(rig, solo_felt=1400)  # alone, the partner presses almost as hard
        assert state["phase"] == "result" and not state["result"]["accepted"]
        assert "tell" in state["result"]["reason"]
        assert all(m["limits"] is None for m in state["result"]["mats"])
        with pytest.raises(CalibrationError):
            await rig.action("apply")

    scenario(run)


def test_a_sleeper_too_light_for_the_partner_rule_is_rejected() -> None:
    async def run(make) -> None:
        state = await calibrate(make(), lying=900)
        assert state["phase"] == "result" and not state["result"]["accepted"]
        assert "too lightly" in state["result"]["reason"]

    scenario(run)


@pytest.mark.parametrize("asleep_load, accepted", [(1265, False), (1700, True)])
def test_past_nights_the_limits_would_miss_reject_them(asleep_load: int, accepted: bool) -> None:
    async def run(make) -> None:
        rig = make()
        yesterday = rig.wall0 - 86400
        empty = minutes(yesterday, 30, 15, EMPTY)
        asleep = minutes(yesterday + 1800, 240, 2, EMPTY + asleep_load)
        rig.hub.devices[A].engine.nights = {"n": night(empty | asleep)}

        async def stored(mac: str, **_: Any) -> dict[str, Any]:
            if mac != A:
                return {}
            rows = [(t, 0, 0, 0) for t in empty] + [(t, 900, 100, 3000) for t in asleep]
            keys = ("start_time", "presence_forest_proba", "pft_mvt_dsp", "pft_hr_buffer_max")
            return {"PRESENCE": {"rows": [dict(zip(keys, r)) for r in rows]}}

        rig.hub.async_query_debug_streams = stored
        # Ben alone presses 9 mmHg on Ann's mat, so her entry limit lies well above that.
        state = await calibrate(rig, felt=900)
        result = state["result"]
        ann = next(m for m in result["mats"] if m["mac"] == A)
        assert ann["nights_checked"] == 1
        assert result["accepted"] is accepted, result
        assert ann["nights_worse"] == (0 if accepted else 1)
        assert accepted or "past nights" in result["reason"]

    scenario(run)


@pytest.mark.parametrize("dirty_first", [True, False])
def test_an_older_build_is_offered_only_after_the_limits_are_gone(dirty_first: bool, monkeypatch) -> None:
    monkeypatch.setattr(session_module, "OFF_RETRY_S", 0)

    async def run(make) -> None:
        rig = make()
        mat = rig.mats[A]
        mat.cal, mat.dp_enter, mat.ratio, mat.weight = True, 1200, 16, 24
        rig.hub.devices[A].calibration_profile = {"cal_enabled": True, "partner_ratio": 16}
        assert rig.manager.ready_for_build(A, 125)  # a build with the rule keeps them
        assert not rig.manager.ready_for_build(A, 124)
        for _ in range(20):
            await rig.tick()
            if mat.writes:
                break
        assert mat.writes[0][0] == OP_RESET_CALIB and not mat.ratio
        if dirty_first:
            await rig.tick()  # echoed, not yet written to flash
            assert not rig.manager.ready_for_build(A, 124)
        await rig.tick(5)
        assert rig.manager.ready_for_build(A, 124)
        assert not rig.hub.devices[A].calibration_profile["partner_ratio"]
        assert not rig.hub._calib_subs.get(A)

    scenario(run)


def held_by_an_older_build(rig: Rig) -> Any:
    """A mat flashed over Bluetooth with a build below 125: it reads the entry limit as 8 mmHg."""
    mat = rig.mats[A]
    mat.cal, mat.dp_enter = True, 800
    return mat


@pytest.mark.parametrize("answers", [True, False])
def test_a_mat_back_on_an_older_build_is_reset_and_must_be_calibrated_again(
    answers: bool, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(session_module, "OFF_RETRY_S", 0)

    async def run(make) -> None:
        rig = make()
        dev, mat = rig.hub.devices[A], held_by_an_older_build(rig)
        mat.deaf = not answers
        dev.firmware_version = 124
        dev.calibration_profile = {"cal_enabled": True, "partner_ratio": 16, "dp_enter_min": 1200}

        rig.hub.devices[B].engine.in_bed = True
        for _ in range(3):  # someone is in the bed: nothing is sent and no try is used up
            rig.manager.on_checkin(A)
            await rig.tick()
        assert not mat.writes and not dev.calibration_profile.get("partner_ratio")

        rig.hub.devices[B].engine.in_bed = False
        for _ in range(6):
            rig.manager.on_checkin(A)
            await rig.delivered()
            await rig.tick()
        sent = len(mat.writes)
        assert mat.writes[0][0] == OP_RESET_CALIB and not rig.hub._calib_subs.get(A)
        # A mat that answers is reset once; one that does not is tried at three check-ins, then left alone.
        assert sent <= 2 if answers else sent == 3 * session_module.OFF_TRIES
        assert mat.cal is not answers
        assert "needs_recalibration" not in dev.calibration_profile

        dev.firmware_version = 125
        rig.manager.on_checkin(A)
        await rig.tick(5)
        assert dev.calibration_profile["needs_recalibration"]
        assert len(mat.writes) == sent
        assert sum("needs calibrating again" in line for line in caplog.messages) == 1

    scenario(run)


def test_an_8_mmhg_limit_alone_never_resets_a_mat() -> None:
    async def run(make) -> None:
        rig = make()
        dev, mat = rig.hub.devices[A], held_by_an_older_build(rig)
        await rig.tick(3)
        rig.manager.on_checkin(A)
        await rig.tick(3)
        assert not mat.writes and (mat.dp_enter, mat.cal) == (800, True)
        assert not dev.calibration_profile.get("needs_recalibration")

    scenario(run)


def moved_mat(rig: Rig) -> None:
    """Three finished nights that weigh half of what the mat was calibrated with."""
    rig.hub.devices[A].engine.nights = {
        f"n{k}": night(
            minutes(rig.wall0 - k * 86400, 30, 15, EMPTY)
            | minutes(rig.wall0 - k * 86400 + 3600, 240, 2, EMPTY + 700)
        )
        for k in (1, 2, 3)
    }


def rows_csv(start: float, count: int, stage: int, press: int, hr: float | None) -> str:
    first = int(start) - int(start) % 60
    return "\n".join(
        f"1,{first + 60 * i},{stage},0,0,{'' if hr is None else hr},14,0,0,{press},0,0,0,0,0,0,0,0,0"
        for i in range(count)
    )


def heartbeat_on_an_empty_bed(rig: Rig, ann_hr: float | None = 60.0, ben_stage: int = 15) -> None:
    """The mat said its sleeper left; its rows of the half hour since then follow."""
    now = rig.manager.wall()
    engine = rig.hub.devices[A].engine
    engine.ingest_event(EVENT_IN_BED, int(now) - 3000)
    engine.ingest_event(EVENT_OUT_OF_BED, int(now) - 1900)
    engine.ingest_maint_csv(rows_csv(now - 1800, 25, 2, EMPTY + 900, ann_hr))
    rig.hub.devices[B].engine.ingest_maint_csv(rows_csv(now - 1800, 25, ben_stage, EMPTY + 900, 60.0))


@pytest.mark.parametrize(
    "setup, flagged",
    [
        (moved_mat, True),
        (heartbeat_on_an_empty_bed, True),
        (lambda rig: heartbeat_on_an_empty_bed(rig, ann_hr=None), False),  # nobody there
        (lambda rig: heartbeat_on_an_empty_bed(rig, ben_stage=2), False),  # the partner's heart, felt through
    ],
)
def test_checkin_switches_limits_off_when_they_stopped_fitting(setup, flagged: bool, monkeypatch) -> None:
    monkeypatch.setattr(session_module, "OFF_RETRY_S", 0)
    monkeypatch.setattr(session_module, "URGENT_TRIES", session_module.OFF_TRIES)  # no real seconds here

    async def run(make) -> None:
        rig = make()
        mat, dev = rig.mats[A], rig.hub.devices[A]
        mat.cal, mat.dp_enter, mat.ratio, mat.weight = True, 1200, 16, 24
        dev.calibration_profile = {
            "cal_enabled": True,
            "partner_ratio": 16,
            "calibrated_lying_mmhg": 15.0,
            "calibrated_at": rig.wall0 - 5 * 86400,
        }
        setup(rig)
        rig.manager.on_checkin(A)
        await rig.tick(5)
        assert bool(dev.calibration_profile.get("needs_recalibration")) is flagged
        assert (mat.ratio, mat.dp_enter) == ((0, 0) if flagged else (16, 1200))
        assert bool(dev.calibration_profile["partner_ratio"]) is not flagged

    scenario(run)


# -- ending, crashes and interrupted applications ---------------------------


def test_the_bed_is_released_when_taking_over_presence_fails() -> None:
    async def run(make) -> None:
        rig = make()
        await rig.begin("solo", A)
        engine = rig.hub.devices[A].engine

        def boom(*_: Any) -> None:
            raise RuntimeError("no")

        engine.ingest_event = boom
        rig.lie({A: 1800}, (A,))
        await rig.tick()
        await rig.action("cancel")
        assert rig.phase() == "cancelled" and released(rig)

    scenario(run)


def test_the_recovery_note_stays_until_the_closed_window_is_saved(tmp_path) -> None:
    async def run(make) -> None:
        rig = make()
        rig.manager.data_dir = tmp_path

        async def failed() -> bool:
            return False

        rig.hub.async_save_storage = failed
        await rig.begin("solo", A)
        await rig.tick(30)
        ended = int(rig.manager.wall())
        await rig.action("cancel")
        await until(lambda: not rig.manager._tasks, 5)
        assert json.loads((tmp_path / "active.json").read_bytes())["alive"] == ended

        again = make()
        again.manager.data_dir = tmp_path
        await again.manager.async_load()
        assert again.hub.devices[A].engine.ignored == [[int(rig.wall0), ended]]
        assert not (tmp_path / "active.json").exists()

    scenario(run)


def test_rows_from_before_the_last_report_of_a_session_do_not_fill_the_bed() -> None:
    async def run(make) -> None:
        rig = make()
        engine = rig.hub.devices[A].engine
        await rig.begin("solo", A)
        await rig.tick(5)
        before = int(rig.wall0) - 600
        await rig.action("cancel")
        engine.ingest_maint_csv(rows_csv(before, 3, 2, EMPTY + 900, 60.0))
        engine.ingest_event(EVENT_IN_BED, before + 200)
        assert not engine.in_bed
        assert any(night.samples for night in engine.nights.values())  # still part of the night

    scenario(run)


async def applying(make, tmp_path=None) -> Rig:
    """A calibrated bed where Ann's mat does not take the settings just sent."""
    rig = make()
    if tmp_path is not None:
        rig.manager.data_dir = tmp_path
    await calibrate(rig)
    rig.mats[A].deaf = True
    await rig.action("apply")
    await rig.tick(2)
    assert rig.mats[B].ratio
    return rig


def test_the_old_settings_are_on_disk_before_the_first_packet_and_a_crash_puts_them_back(tmp_path) -> None:
    async def run(make) -> None:
        rig = await applying(make, tmp_path)
        note = json.loads((tmp_path / "active.json").read_bytes())
        assert note["restore"][B]["held"] == {"dp": 0, "pf": 0, "exit": 0, "ratio": 0, "weight": 0, "cal": False}

        again = make()  # the hub died here: B's mat holds the new limits
        again.manager.data_dir = tmp_path
        for field_ in ("cal", "dp_enter", "ratio", "weight"):
            setattr(again.mats[B], field_, getattr(rig.mats[B], field_))
        await again.manager.async_load()
        assert "old settings back" in again.state()["needs_recalibration"][B]
        again.lie({})
        await again.tick(2)
        for mac in (A, B):
            again.manager.on_checkin(mac)
        await again.delivered()
        assert (again.mats[B].ratio, again.mats[B].dp_enter, again.mats[B].cal) == (0, 0, False)
        assert again.state()["needs_recalibration"] == {}
        assert not again.hub.devices[B].calibration_profile.get("partner_ratio")

    scenario(run)


@pytest.mark.parametrize("ending", ["limit", "exception"])
def test_an_interrupted_application_is_rolled_back(ending: str) -> None:
    async def run(make) -> None:
        rig = await applying(make)
        if ending == "limit":
            rig.manager._session.started -= session_module.SESSION_MAX_S
        else:
            real, calls = rig.manager._advance, []

            def once(*args: Any) -> None:
                if not calls:
                    calls.append(1)
                    raise RuntimeError("no")
                real(*args)

            rig.manager._advance = once
        await rig.tick(15)
        assert rig.phase() == "error"
        assert (rig.mats[B].ratio, rig.mats[B].dp_enter, rig.mats[B].cal) == (0, 0, False)
        assert not rig.hub.devices[B].calibration_profile.get("partner_ratio")
        assert not rig.hub._presence_holds

    scenario(run)


def test_an_unload_repeats_the_rollback_until_the_mat_takes_it() -> None:
    async def run(make) -> None:
        rig = make()
        rig.manager.auto_tick = True  # the unload must not lose the session to its own loop
        await calibrate(rig)
        rig.mats[A].deaf = True
        await rig.action("apply")
        await rig.tick(2)
        assert rig.mats[B].ratio
        rig.mats[B].deaf = True  # the first packet with the old settings is lost
        stop = asyncio.get_running_loop().create_task(rig.manager.async_stop())
        for i in range(400):
            if stop.done():
                break
            rig.mats[B].deaf = i < 10
            await rig.tick()
            await asyncio.sleep(0.05)
        await stop
        assert (rig.mats[B].ratio, rig.mats[B].dp_enter, rig.mats[B].cal) == (0, 0, False)
        assert not rig.hub.devices[B].calibration_profile.get("partner_ratio")

    scenario(run)


def test_a_queued_note_write_keeps_the_settings_to_restore(tmp_path) -> None:
    async def run(make) -> None:
        rig = make()
        rig.manager.data_dir = tmp_path
        await rig.begin("solo", A)
        await until(lambda: not rig.manager._tasks, 5)
        session = rig.manager._session
        async with rig.manager._files:
            rig.manager._mark_alive(session, rig.t)
            await asyncio.sleep(0)
            session.unrestored = {A: {"held": {}, "profile": {}}}  # as `apply` does meanwhile
        await until(lambda: not rig.manager._tasks, 5)
        assert json.loads((tmp_path / "active.json").read_bytes())["restore"] == session.unrestored
        session.unrestored = {}

    scenario(run)


def test_old_rows_arriving_during_a_session_do_not_fill_the_held_bed() -> None:
    async def run(make) -> None:
        rig = make()
        engine = rig.hub.devices[A].engine
        await rig.begin("solo", A)
        engine.ingest_maint_csv(rows_csv(rig.wall0 - 1200, 15, 2, EMPTY + 900, 60.0))
        assert not engine.in_bed
        assert any(night.samples for night in engine.nights.values())
        await rig.action("cancel")
        assert not engine.in_bed

    scenario(run)


def test_settings_are_not_sent_with_too_little_time_left() -> None:
    async def run(make) -> None:
        rig = make()
        await calibrate(rig)
        rig.manager._session.started -= session_module.SESSION_MAX_S - session_module.APPLY_LEAD_S + 1
        with pytest.raises(CalibrationError) as err:
            await rig.action("apply")
        assert err.value.code == "too_late" and not rig.mats[A].writes

    scenario(run)


def test_a_mat_that_gets_no_new_limits_keeps_its_safety_flags() -> None:
    async def run(make) -> None:
        rig = make()
        await calibrate(rig)
        rig.manager._session.limits[A]["limits"] = None
        dev = rig.hub.devices[A]
        dev.calibration_profile = {"needs_recalibration": "moved", "pending_off": "limits", "resets_left": 2}
        await rig.action("apply")
        await rig.tick(5)
        assert rig.phase() == "checking" and not rig.mats[A].writes
        assert dev.calibration_profile == {"needs_recalibration": "moved", "pending_off": "limits", "resets_left": 2}

    scenario(run)


# -- judging limits -----------------------------------------------------------


def test_a_position_only_the_partner_is_in_must_read_empty_too(monkeypatch) -> None:
    real = session_module.run_checks

    def partner_seen(recordings, mac, settings):
        return [(k, ok and not (k == "away" and mac == A), step) for k, ok, step in real(recordings, mac, settings)]

    monkeypatch.setattr(session_module, "run_checks", partner_seen)

    async def run(make) -> None:
        result = (await calibrate(make()))["result"]
        assert not result["accepted"] and result["reason"].startswith("Nothing changed.")
        assert "could not read right" in result["reason"] and "with only Ben on the bed" in result["reason"]

    scenario(run)


def replayed(score: int, movement: dict[int, int] | None = None, press: int = 1200):
    """An 80 minute sleep that starts mid-sleep: (minutes, rows) for `check_nights`."""
    start = 60 * 1000
    asleep = [(start + 60 * i, 2, EMPTY + press) for i in range(80)]
    minutes_ = [(start - 3600, STAGE_EMPTY, EMPTY), *asleep]
    rows = {t: (score, (movement or {}).get(i, 10000), 3000) for i, (t, _, _) in enumerate(asleep)}
    return minutes_, rows


def test_past_nights_count_a_false_exit_of_part_of_a_minute() -> None:
    current = PresenceSettings()
    new = PresenceSettings(cal_enabled=True, ratio=16, weight=100)
    night_, rows = replayed(900)
    assert check_nights([night_], rows, 1500, current, new) == (1, 0, 0)
    night_, rows = replayed(900, {40: 200})  # for one minute the sleeper reads as the partner
    assert check_nights([night_], rows, 1500, current, new) == (1, 1, 0)


def test_past_nights_without_a_working_replay_are_not_usable() -> None:
    current = PresenceSettings()
    night_, rows = replayed(500)  # too low to get in, high enough to stay
    assert check_nights([night_], rows, 1500, current, current) == (1, 0, 0)
    night_, rows = replayed(500)
    rows[night_[1][0] - 60] = (0, 0, 0)  # now the replay sees the empty minute before: no way in
    night_[0] = (night_[1][0] - 60, STAGE_EMPTY, EMPTY)
    assert check_nights([night_], rows, 1500, current, current) == (0, 0, 1)


def test_only_the_still_part_of_a_hold_is_judged() -> None:
    async def run(make) -> None:
        rig = make((A,))
        await rig.begin("solo", A)
        poses = solo_poses(A, None)
        moving = 0
        for _ in range(2000):
            state = rig.state()
            step = state["step"]
            if step["id"] == "normal" and state["phase"] == "hold" and moving < 60:
                moving += 1
                rig.lie({A: 900 if moving % 4 < 2 else 3000}, (A,))
            elif step["id"] == "edge":
                break
            else:
                rig.lie(*poses[step["id"]])
            await rig.tick()
        session = rig.manager._session
        window = next(w for w in session.windows if w["id"] == "normal")
        record = rig.manager._recording(session)
        assert window_weight(record, A, window) == 1800
        assert window["end"] - window["start"] > 70
        moved = [t for t, p in record["mats"][A]["pressure"] if usable(window, t) and p - EMPTY != 1800]
        assert len(moved) <= 2  # at most the samples at the edge of a still stretch

    scenario(run)


def test_repeated_empty_reports_do_not_restart_the_empty_time() -> None:
    engine = SleepEngine()
    engine.note_mat_report(False, 100)
    engine.note_mat_report(False, 500)
    assert (engine.mat_report_ts, engine.mat_empty_since) == (500, 100)
    engine.note_mat_report(True, 600)
    engine.note_mat_report(False, 700)
    assert engine.mat_empty_since == 700


def test_the_urgent_switch_off_stops_when_the_mat_sees_its_sleeper(monkeypatch) -> None:
    monkeypatch.setattr(session_module, "OFF_RETRY_S", 0)

    async def run(make) -> None:
        rig = make()
        dev, mat = rig.hub.devices[A], rig.mats[A]
        rig.lie({A: 1800}, (A,))
        dev.engine.note_mat_report(False, 1)
        dev.calibration_profile = {"partner_ratio": 16, "pending_off": "limits", "urgent": True}
        mat.cal, mat.ratio, mat.dp_enter = True, 16, 2000
        rig.manager.on_checkin(A)
        await rig.delivered()
        assert not mat.writes and dev.calibration_profile["pending_off"] == "limits"

    scenario(run)


def test_a_recording_is_replayed_once_per_step_of_the_mat() -> None:
    """The mat steps once a second, in batches: 0.8 and 1.2 s apart in turn, and every other step can look different."""
    steps = [round(2.0 * (k // 2) + 0.8 * (k % 2) + 0.03, 2) for k in range(120)]
    for late in (0.0, 0.1):  # frames come ten times a second, so a step is seen up to 0.1 s late
        signals = [[t + (late if k % 3 else 0.0), k % 2 * 900 + k % 7] for k, t in enumerate(steps)]
        pressure = [[k / 10, 5000] for k in range(1201)]
        ticks = [values[0] for _, _, values in model_ticks({"pressure": pressure, "signals": signals})]
        assert abs(len(ticks) - 119) <= 2
        assert abs(sum(score >= 900 for score in ticks) - len(ticks) / 2) <= 2  # both kinds of step are seen
    quiet = {"pressure": pressure, "signals": [[0.0, 0]]}
    assert len(list(model_ticks(quiet))) == 120  # nothing changes on an empty mat: one step a second


def test_the_hour_and_the_three_minutes_of_firmware_128() -> None:
    """Little weight and no heartbeat holds a stay for 3 minutes on 128 and for half an hour on 127; one beat starts it over."""

    def held(load: int, *, air: bool, beat_every: int = 0) -> int | None:
        model = session_module.PresenceModel(PresenceSettings(sensitive=True, hour_ends=True, air_is_nobody=air), ref_seen=True)
        for _ in range(60):
            model.step(3400, 0, dc_min=3380, dc_max=9000)
        for _ in range(40):
            model.step(7400, 900, True, dc_min=3380, dc_max=9000)
        for _ in range(16):
            model.step(3400 + load, 320, dc_min=3380, dc_max=9000)
        assert model.in_bed
        for tick in range(1, 4000):
            score = 60 if beat_every and tick % beat_every == 0 else 0
            if not model.step(3400 + load, score, dc_min=3380, dc_max=9000):
                return tick
        return None

    assert 170 <= held(560, air=True) <= 225
    assert held(560, air=True, beat_every=160) > 3500
    assert 1750 <= held(560, air=False) <= 1850
    assert 3500 <= held(2000, air=True) <= 3650
