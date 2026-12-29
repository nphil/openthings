"""Live heart rate and breathing estimate: estimator accuracy, honesty and hub wiring."""

from __future__ import annotations

import asyncio
import gzip
import json
import math
import os
import random
import struct
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from async_helpers import until
from custom_components.openthings.live_vitals import LiveVitalsEstimator

Frame = tuple[int, int, bool]


def synth(
    seconds: float = 90,
    *,
    hr: float = 62,
    rr: float = 14,
    hr_amp: float = 0.05,
    rr_amp: float = 0.5,
    rr_harmonic: float = 0.0,
    noise: float = 0.0,
    base: float = 40.0,
    hz: float = 10,
    drop: float = 0.05,
    jitter_ms: float = 40,
    seed: int = 1,
    extra: Callable[[float], float] | None = None,
    in_bed: bool = True,
) -> list[Frame]:
    """Frames as the mat sends them: 0.01 mmHg steps, jittered timestamps, lost frames."""
    rnd = random.Random(seed)
    out: list[Frame] = []
    for i in range(int(seconds * hz)):
        t = i * 1000.0 / hz + (rnd.uniform(-jitter_ms, jitter_ms) if i else 0.0)
        if rnd.random() < drop:
            continue
        s = t / 1000.0
        v = base
        v += rr_amp * math.sin(2 * math.pi * rr / 60 * s)
        v += rr_amp * rr_harmonic * math.sin(2 * math.pi * 2 * rr / 60 * s + 1.0)
        v += hr_amp * math.sin(2 * math.pi * hr / 60 * s)
        v += hr_amp * 0.4 * math.sin(2 * math.pi * 2 * hr / 60 * s + 0.7)
        v += rnd.gauss(0.0, noise)
        if extra is not None:
            v += extra(s)
        out.append((int(round(t)) + 5000, int(round(v * 100)), in_bed))
    return out


def run(frames: list[Frame]) -> list[dict[str, Any]]:
    est = LiveVitalsEstimator()
    results = []
    for f in frames:
        r = est.add_frame(*f)
        if r is not None:
            results.append(r)
    return results


def test_recovers_62_bpm_on_14_breaths_per_minute() -> None:
    last = run(synth(90, hr=62, rr=14, hr_amp=0.05, rr_amp=0.5))[-1]
    assert last["state"] == "ok"
    assert abs(last["hr_bpm"] - 62) <= 2
    assert abs(last["rr_bpm"] - 14) <= 1
    assert last["hr_confidence"] >= 58 and last["rr_confidence"] >= 80
    assert 9 <= last["sample_rate_hz"] <= 10


@pytest.mark.parametrize("hr", [48, 75, 95])
def test_recovers_other_heart_rates(hr: int) -> None:
    last = run(synth(90, hr=hr, seed=hr))[-1]
    assert last["hr_bpm"] is not None and abs(last["hr_bpm"] - hr) <= 2


def test_breathing_harmonic_is_not_reported_as_heart_rate() -> None:
    # At 22 breaths/min the 2nd harmonic sits at 44 bpm and is bigger than the pulse.
    for hr in (62, 95):
        last = run(synth(90, hr=hr, rr=22, rr_harmonic=0.3, seed=hr))[-1]
        assert abs(last["rr_bpm"] - 22) <= 1
        assert last["hr_bpm"] is None or abs(last["hr_bpm"] - hr) <= 2


def test_warm_up_reports_measuring_without_numbers() -> None:
    res = run(synth(90))
    assert res[0]["state"] == "measuring"
    assert all(r["hr_bpm"] is None and r["rr_bpm"] is None for r in res[:9])
    first_hr = next(i for i, r in enumerate(res) if r["hr_bpm"] is not None)
    first_rr = next(i for i, r in enumerate(res) if r["rr_bpm"] is not None)
    assert 9 <= first_hr <= 20  # heart needs about 10 s of data plus a few agreeing estimates
    assert first_rr > first_hr  # breathing needs the longer window


def test_empty_bed_gives_no_value() -> None:
    rnd = random.Random(5)
    flat = [(5000 + i * 100, 3850 + rnd.choice((-1, 0, 1)), False) for i in range(1500)]
    res = run(flat)
    assert res[-1]["state"] == "empty_bed"
    assert all(r["hr_bpm"] is None and r["rr_bpm"] is None for r in res)
    # A body-shaped signal with the bed flagged empty is still not reported.
    res = run(synth(60, in_bed=False))
    assert all(r["hr_bpm"] is None and r["rr_bpm"] is None for r in res)


def test_noise_never_becomes_a_number() -> None:
    reports = 0
    total = 0
    for seed in range(6):
        rnd = random.Random(seed)
        # +-1 count quantisation noise, slow random drift, and loud white noise, all "in bed"
        walk = 4000.0
        sets = []
        sets.append([(5000 + i * 100, 4000 + rnd.choice((-1, 0, 1)), True) for i in range(1200)])
        drift = []
        for i in range(1200):
            walk += rnd.gauss(0, 3)
            drift.append((5000 + i * 100, int(round(walk)) + rnd.choice((-1, 0, 1)), True))
        sets.append(drift)
        sets.append([(5000 + i * 100, int(round(4000 + rnd.gauss(0, 30))), True) for i in range(1200)])
        for frames in sets:
            for r in run(frames):
                total += 1
                reports += r["hr_bpm"] is not None or r["rr_bpm"] is not None
    assert total > 1000
    assert reports == 0


@pytest.mark.parametrize(
    "shift",
    [
        lambda s: 3.0 if s > 40 else 0.0,  # sudden shift of weight
        lambda s: 0.0 if s < 40 else min(4.0, (s - 40) * 2.0),  # turning over in 2 s
    ],
)
def test_large_movement_reports_moving_then_recovers(shift: Callable[[float], float]) -> None:
    res = run(synth(110, extra=shift))
    assert res[30]["state"] == "ok"
    moving = [i for i, r in enumerate(res) if r["state"] == "moving"]
    assert moving and 36 <= moving[0] <= 45
    for i in moving:
        assert res[i]["hr_bpm"] is None and res[i]["rr_bpm"] is None
    assert res[-1]["state"] == "ok"
    assert abs(res[-1]["hr_bpm"] - 62) <= 2


def test_uptime_restart_and_gap_do_not_produce_wild_values() -> None:
    frames = synth(150)
    # 3 s hole from 40 s, then the mat restarts (uptime_ms starts over) at 90 s
    holed = [f for f in frames if not (45000 <= f[0] < 48000)]
    restarted = [(f[0] if f[0] < 95000 else f[0] - 95000 + 300, f[1], f[2]) for f in holed]
    res = run(restarted)
    seen = [r for r in res if r["hr_bpm"] is not None]
    assert seen
    for r in seen:
        assert 59 <= r["hr_bpm"] <= 65
    for r in res:
        if r["rr_bpm"] is not None:
            assert 13 <= r["rr_bpm"] <= 15
    assert res[-1]["state"] == "ok"
    # right after each break there is no stale number
    assert any(r["state"] == "measuring" for r in res[25:45])


def test_a_late_packet_neither_restarts_nor_disturbs_the_estimate() -> None:
    frames = synth(150, drop=0.0, jitter_ms=0)
    # Every 7th frame arrives two frames late (the network reordered it).
    swapped = list(frames)
    for i in range(7, len(swapped) - 2, 7):
        swapped[i], swapped[i + 1], swapped[i + 2] = swapped[i + 1], swapped[i + 2], swapped[i]
    res = run(swapped)
    assert [r["state"] for r in res].count("measuring") == [r["state"] for r in run(frames)].count("measuring")
    assert res[-1]["state"] == "ok"
    assert 59 <= res[-1]["hr_bpm"] <= 65


def test_low_frame_rate_is_reported_not_guessed() -> None:
    res = run(synth(60, hz=3, drop=0.0))
    assert res[-1]["state"] == "rate_too_low"
    assert res[-1]["hr_bpm"] is None and res[-1]["rr_bpm"] is None
    ok_5hz = run(synth(60, hz=5, drop=0.0))[-1]
    assert abs(ok_5hz["hr_bpm"] - 62) <= 2


def test_output_shape_for_the_card() -> None:
    last = run(synth(60))[-1]
    assert set(last) >= {
        "state", "hr_bpm", "hr_confidence", "rr_bpm", "rr_confidence",
        "window_s", "sample_rate_hz", "wave", "pulse",
    }
    assert len(last["wave"]) == 100 and len(last["pulse"]) == 100
    assert 0 <= last["hr_confidence"] <= 100 and 0 <= last["rr_confidence"] <= 100
    assert last["window_s"] <= 20


def test_update_cost_is_small() -> None:
    est = LiveVitalsEstimator()
    updates = []
    frame_costs = []
    for f in synth(120):
        t0 = time.perf_counter()
        r = est.add_frame(*f)
        dt = time.perf_counter() - t0
        (updates if r is not None else frame_costs).append(dt)
    updates.sort()
    frame_costs.sort()
    median_ms = updates[len(updates) // 2] * 1000
    print(
        f"live vitals cost: update median {median_ms:.2f} ms, max {updates[-1] * 1000:.2f} ms; "
        f"per frame median {frame_costs[len(frame_costs) // 2] * 1e6:.1f} us"
    )
    assert median_ms < 5.0
    assert updates[-1] * 1000 < 25.0


# --- hub wiring -------------------------------------------------------------------

TEST_MAC = "00:24:e4:aa:bb:55"
TEST_SECRET = "0123456789abcdef0123456789abcdef"


def _make_hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    pytest.importorskip("aiohttp")
    import custom_components.openthings.hub as hub_mod

    monkeypatch.setattr(hub_mod, "async_dispatcher_send", lambda *_a: None)
    from custom_components.openthings.const import (
        CONF_MAC,
        CONF_MODEL,
        CONF_NAME,
        CONF_SECRET,
        MODEL_WSM02,
    )
    from custom_components.openthings.hub import OpenThingsHub

    fake_hass: Any = SimpleNamespace(
        data={},
        config=SimpleNamespace(
            config_dir=str(tmp_path), path=lambda *p: str(tmp_path.joinpath(*p))
        ),
        async_add_executor_job=lambda fn, *a: asyncio.sleep(0, result=fn(*a)),
    )
    hub = OpenThingsHub(
        fake_hass,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        udp_port=0,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {
                CONF_MAC: TEST_MAC,
                CONF_NAME: "Vitals Mat",
                CONF_MODEL: MODEL_WSM02,
                CONF_SECRET: TEST_SECRET,
            }
        ],
    )
    hub.devices[TEST_MAC].firmware_version = 104
    return hub


def _packet(seq: int, uptime_ms: int, press: int, in_bed: bool) -> bytes:
    from custom_components.openthings.calibration import (
        TELEM_FMT,
        TELEM_MAGIC,
        derive_live_key,
        siphash24,
    )

    body = struct.pack(
        TELEM_FMT[:-1], TELEM_MAGIC, 1, 0x01 if in_bed else 0, 1, 15, seq, (uptime_ms - 300_000) % 2**32,
        press, press, 3400, 400, 200, 120, 200, 890, 300, 250, 580, 0,
    )
    return body + struct.pack("<Q", siphash24(derive_live_key(TEST_MAC, TEST_SECRET), body))


def _feed(hub: Any, frames: list[Frame], first_seq: int = 1) -> None:
    for i, (up, press, in_bed) in enumerate(frames):
        hub._on_udp_datagram(_packet(first_seq + i, up, press, in_bed), ("127.0.0.1", 40000))


def test_estimator_lives_only_while_a_vitals_subscriber_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _make_hub(tmp_path, monkeypatch)
    frames = synth(40, drop=0.0)

    async def scenario() -> None:
        plain: list[dict[str, Any]] = []
        watched: list[dict[str, Any]] = []
        plain_id = hub.subscribe_calibration(TEST_MAC, plain.append, rate_hz=10)
        assert TEST_MAC not in hub._calib_vitals  # a plain studio view costs nothing extra
        vit_id = hub.subscribe_calibration(TEST_MAC, watched.append, rate_hz=10, vitals=True)
        assert TEST_MAC in hub._calib_vitals
        _feed(hub, frames)
        with_vitals = [f for f in watched if "vitals" in f]
        # about one result per second of data, not one per frame
        assert 35 <= len(with_vitals) <= 40 and len(watched) >= 380
        assert not any("vitals" in f for f in plain)
        assert with_vitals[-1]["vitals"]["state"] in ("measuring", "ok")
        assert hub.get_live_vitals(TEST_MAC) is not None
        # nothing about it is kept with the stored frames
        assert "vitals" not in hub._calib_last_frame[TEST_MAC]
        assert all("vitals" not in f for f in hub._calib_history[TEST_MAC])

        hub.unsubscribe_calibration(TEST_MAC, plain_id)
        assert TEST_MAC in hub._calib_vitals
        hub.unsubscribe_calibration(TEST_MAC, vit_id)
        assert TEST_MAC not in hub._calib_vitals
        assert hub.get_live_vitals(TEST_MAC) is None
        assert TEST_MAC not in hub._calib_vitals_subs

    asyncio.run(scenario())


def test_websocket_vitals_subscription_and_time_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.openthings.const import DOMAIN
    from custom_components.openthings.websocket_api import ws_subscribe_calibration

    hub = _make_hub(tmp_path, monkeypatch)
    entry: Any = SimpleNamespace(entry_id="e1", runtime_data=hub)
    hass: Any = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_entries=lambda d: [entry] if d == DOMAIN else []),
    )
    sent: list[dict[str, Any]] = []
    subs: dict[int, Any] = {}
    conn: Any = SimpleNamespace(
        subscriptions=subs,
        send_result=lambda _i, res: sent.append({"result": res}),
        send_error=lambda _i, code, _m: sent.append({"error": code}),
        send_message=lambda m: sent.append(m["event"] if "event" in m else m),
    )
    fn: Any = ws_subscribe_calibration
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__

    async def scenario() -> None:
        base = {"type": f"{DOMAIN}/subscribe_calibration", "mac": TEST_MAC, "rate_hz": 10}
        await fn(hass, conn, {**base, "id": 7, "vitals": True, "max_s": 0.2})
        assert 7 in subs and TEST_MAC in hub._calib_vitals
        _feed(hub, synth(30, drop=0.0))
        frame_events = [m for m in sent if m.get("event") == "frame"]
        assert any("vitals" in m["frame"] for m in frame_events)
        await until(lambda: 7 not in subs)
        assert 7 not in subs and TEST_MAC not in hub._calib_vitals
        assert sent[-1] == {"event": "ended", "reason": "time_limit"}

        # closing the connection early cancels the timer and drops the estimator too
        await fn(hass, conn, {**base, "id": 8, "vitals": True, "max_s": 60})
        assert TEST_MAC in hub._calib_vitals
        subs.pop(8)()
        assert TEST_MAC not in hub._calib_vitals

        # a stream without the heart-rate view ends by itself too, and when the integration unloads
        sent.clear()
        await fn(hass, conn, {**base, "id": 9, "max_s": 0.2})
        await until(lambda: 9 not in subs)
        assert 9 not in subs and sent[-1] == {"event": "ended", "reason": "time_limit"}
        await fn(hass, conn, {**base, "id": 10, "max_s": 60})
        from custom_components.openthings.websocket_api import async_end_live_subscriptions

        async_end_live_subscriptions(hass)
        assert 10 not in subs and sent[-1] == {"event": "ended", "reason": "unloaded"}
        assert not hub._calib_subs

    asyncio.run(scenario())


def test_record_live_stream_collects_frames_and_keeps_five_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _make_hub(tmp_path, monkeypatch)
    data_dir = tmp_path / "openthings_data"
    data_dir.mkdir()
    for n in range(6):
        old = data_dir / f"live_recording_old{n}_{1000 + n}.json.gz"
        old.write_bytes(b"x")
        os.utime(old, (1000 + n, 1000 + n))
    frames = synth(3, drop=0.0)

    async def scenario() -> dict[str, Any]:
        recording = asyncio.create_task(hub.async_record_live_stream(TEST_MAC, 0.01))
        # The subscription exists as soon as the recording does; the frames arrive before the
        # (short) window can end because nothing awaits in between.
        await until(lambda: TEST_MAC in hub._recording_macs)
        for i, (up, press, in_bed) in enumerate(frames):
            hub._on_udp_datagram(_packet(1 + i, up, press, in_bed), ("127.0.0.1", 40000))
        res = await recording
        assert not hub._calib_subs and not hub._recording_macs
        return res

    res = asyncio.run(scenario())
    assert res["ok"] is True
    assert res["fields"] == ["uptime_ms", "press_mmhg100", "in_bed", "tx_seq"]
    assert res["count"] == len(res["frames"]) == len(frames)
    assert res["frames"][0] == [frames[0][0], frames[0][1], 1, 1]
    files = sorted(data_dir.glob("live_recording_*.json.gz"))
    assert len(files) == 5
    new = [p for p in files if p.name.startswith(f"live_recording_{TEST_MAC.replace(':', '')}_")]
    assert len(new) == 1 and res["file"] == f"openthings_data/{new[0].name}"
    saved = json.loads(gzip.decompress(new[0].read_bytes()))
    assert saved["frames"] == res["frames"] and saved["mac"] == TEST_MAC
    assert not list(data_dir.glob("*.tmp"))


def test_record_live_stream_refuses_old_firmware_and_second_recording(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _make_hub(tmp_path, monkeypatch)

    async def scenario() -> None:
        hub.devices[TEST_MAC].firmware_version = 103
        res = await hub.async_record_live_stream(TEST_MAC, 0.01)
        assert res["error"] == "firmware_upgrade_required"
        hub.devices[TEST_MAC].firmware_version = 104
        first = asyncio.create_task(hub.async_record_live_stream(TEST_MAC, 0.2))
        await until(lambda: TEST_MAC in hub._recording_macs)
        assert (await hub.async_record_live_stream(TEST_MAC, 0.01))["error"] == "already_recording"
        assert (await first)["ok"] is True

    asyncio.run(scenario())
