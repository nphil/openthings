"""Change Wi-Fi on a set-up mat, and the live view's "mat cannot reach Home Assistant" status."""

from __future__ import annotations

import asyncio
import json
import logging
import struct
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.openthings import wifi_change
from custom_components.openthings.const import DOMAIN, MODEL_WSM02
from custom_components.openthings.hub import LIVE_NO_FRAMES_S, OpenThingsHub
from custom_components.openthings.support_report import Redactor
from custom_components.openthings.calibration import admin_key, siphash24
from custom_components.openthings.websocket_api import WIFI_CHANGE_MANAGER_KEY, ws_change_wifi, ws_change_wifi_status

MAT_A, MAT_B = "aa:bb:cc:00:00:01", "aa:bb:cc:00:00:02"
BLE_A, BLE_B = "AA:BB:CC:00:10:01", "AA:BB:CC:00:10:02"
PASSWORD = "correct horse battery"


def _hub(tmp_path: Path, *, shared_bed: bool = True) -> OpenThingsHub:
    hub = OpenThingsHub(
        None,
        lan_host="192.0.2.10",
        tls_port=8445,
        http_port=0,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {
                "mac": mac, "name": f"Mat {n}", "model": MODEL_WSM02, "secret": "s" * 32,
                "bed_id": "bed1" if shared_bed or n == 1 else "bed2", "bed_side": side,
            }
            for n, (mac, side) in enumerate(((MAT_A, "left"), (MAT_B, "right")), start=1)
        ],
    )
    for mac, ble in ((MAT_A, BLE_A), (MAT_B, BLE_B)):
        dev = hub.devices[mac]
        dev.ble_mac, dev.kl_secret, dev.firmware_version = ble, "ab" * 16, 105
    return hub


class _Hass:
    """Just enough of Home Assistant for the manager: it only starts background tasks."""

    def __init__(self, hub: OpenThingsHub) -> None:
        self.data: dict[str, Any] = {}
        entry = SimpleNamespace(entry_id="e1", runtime_data=hub)
        self.config_entries = SimpleNamespace(async_entries=lambda d: [entry] if d == DOMAIN else [])

    def async_create_task(self, coro: Any) -> asyncio.Task[Any]:
        return asyncio.get_running_loop().create_task(coro)


class _Conn:
    def __init__(self) -> None:
        self.user = SimpleNamespace(is_admin=True)
        self.out: list[tuple[str, Any]] = []

    def send_result(self, _id: int, res: Any = None) -> None:
        self.out.append(("result", res))

    def send_error(self, _id: int, code: str, message: str) -> None:
        self.out.append(("error", code, message))


def _unwrap(fn: Any) -> Any:
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    return fn


@pytest.fixture(autouse=True)
def _fresh_advert(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The mat's Bluetooth is heard at once, through one proxy. Records every wait for one."""
    waits: list[dict[str, Any]] = []

    async def fake_wait(_hass, address, min_seen_time, timeout, known_good=""):
        waits.append({"address": address, "min_seen": min_seen_time, "timeout": timeout, "known_good": known_good})
        return {"source": "PROXY1", "rssi": -60, "seen": time.monotonic(), "candidates": 1}

    monkeypatch.setattr(wifi_change, "async_wait_fresh_advert", fake_wait)
    wifi_change._GOOD_PROXY.clear()
    return waits


@pytest.fixture
def ble_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Replace the Bluetooth step; records what it was asked to do."""
    calls: list[tuple[Any, ...]] = []

    async def fake(_hass, address, kl_secret, ssid, password, *, owner_host_for, guard=None, **_kw):
        calls.append((address, kl_secret, ssid, password, owner_host_for("https")))
        return {"ok": True, "saved": True, "ip": "192.0.2.50"}

    monkeypatch.setattr(wifi_change, "async_change_wifi", fake)
    monkeypatch.setattr(wifi_change, "CHECKIN_POLL_S", 0.01)
    return calls


async def _finish(mgr: wifi_change.WifiChangeManager, mac: str) -> dict[str, Any]:
    await mgr._tasks[mac]
    status = mgr.status(mac)
    assert status is not None
    return status


# --- the guard: nobody in the bed ---------------------------------------------------------------


@pytest.mark.parametrize("who_in_bed", [MAT_A, MAT_B])
def test_change_is_refused_while_anyone_is_in_the_mats_bed(
    tmp_path: Path, ble_calls: list[tuple[Any, ...]], who_in_bed: str
) -> None:
    """The mat itself, or its partner on the same bed, in bed: refused, and the mat is never contacted."""
    hub = _hub(tmp_path)
    hub.devices[who_in_bed].engine.in_bed = True
    mgr = wifi_change.WifiChangeManager(_Hass(hub))

    async def go() -> None:
        with pytest.raises(wifi_change.WifiChangeError) as err:
            await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        assert err.value.code == "bed_occupied"
        assert "Someone is in this bed" in err.value.message

    asyncio.run(go())
    assert ble_calls == []
    assert mgr.status(MAT_A) is None


def test_a_mat_on_another_bed_does_not_block(tmp_path: Path, ble_calls: list[tuple[Any, ...]]) -> None:
    hub = _hub(tmp_path, shared_bed=False)
    hub.devices[MAT_B].engine.in_bed = True
    assert not wifi_change.bed_occupied(hub, MAT_A)
    assert wifi_change.bed_occupied(hub, MAT_B)

    async def go() -> dict[str, Any]:
        mgr = wifi_change.WifiChangeManager(_Hass(hub))
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        return await _finish(mgr, MAT_A)

    # The mat never checks in during this test: the job waits, then times out in a plain way.
    wifi_change.CHECKIN_WAIT_S, saved = 0.05, wifi_change.CHECKIN_WAIT_S
    try:
        status = asyncio.run(go())
    finally:
        wifi_change.CHECKIN_WAIT_S = saved
    assert len(ble_calls) == 1
    assert status["error_code"] == "no_checkin"


def test_someone_getting_in_after_the_mat_was_reached_stops_the_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check runs again once connected, right before anything is written to the mat."""
    hub = _hub(tmp_path)
    wrote: list[str] = []

    async def fake(_hass, _address, _kl, ssid, _pw, *, guard=None, **_kw):
        hub.devices[MAT_B].engine.in_bed = True  # the partner lies down while the mat is being reached
        guard()
        wrote.append(ssid)
        return {"ok": True, "saved": True}

    monkeypatch.setattr(wifi_change, "async_change_wifi", fake)

    async def go() -> dict[str, Any]:
        mgr = wifi_change.WifiChangeManager(_Hass(hub))
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        return await _finish(mgr, MAT_A)

    status = asyncio.run(go())
    assert wrote == []
    assert status["state"] == "failed" and status["error_code"] == "bed_occupied"
    assert "Nothing was changed" in status["error"]


def test_websocket_command_enforces_the_guard_and_reports_status(
    tmp_path: Path, ble_calls: list[tuple[Any, ...]]
) -> None:
    hub = _hub(tmp_path)
    hub.devices[MAT_A].engine.in_bed = True
    hass: Any = _Hass(hub)
    conn = _Conn()
    start, status = _unwrap(ws_change_wifi), _unwrap(ws_change_wifi_status)
    msg = {"id": 1, "type": f"{DOMAIN}/change_wifi", "mac": MAT_A, "ssid": "Home", "password": PASSWORD, "preferred_source": ""}

    async def go() -> None:
        await start(hass, conn, msg)
        assert conn.out[-1][:2] == ("error", "bed_occupied")
        assert PASSWORD not in repr(conn.out)
        await status(hass, conn, {"id": 2, "type": f"{DOMAIN}/change_wifi_status", "mac": MAT_A})
        assert conn.out[-1] == ("result", None)

    asyncio.run(go())
    assert ble_calls == []


@pytest.mark.parametrize(
    ("patch", "code"),
    [({"ble_mac": ""}, "missing_ble_address"), ({"kl_secret": ""}, "missing_kl_secret")],
)
def test_a_mat_without_its_bluetooth_details_is_refused_with_what_to_do(
    tmp_path: Path, ble_calls: list[tuple[Any, ...]], patch: dict[str, str], code: str
) -> None:
    hub = _hub(tmp_path)
    for key, value in patch.items():
        setattr(hub.devices[MAT_A], key, value)

    async def go() -> None:
        with pytest.raises(wifi_change.WifiChangeError) as err:
            await wifi_change.WifiChangeManager(_Hass(hub)).async_start(hub, MAT_A, "Home", PASSWORD)
        assert err.value.code == code and "Setup Wizard" in err.value.hint

    asyncio.run(go())
    assert ble_calls == []


# --- the job: success needs the mat to check in again, failures are in plain words ----------------


def test_success_is_the_mat_checking_in_again_and_the_hub_is_passed_as_owner(
    tmp_path: Path, ble_calls: list[tuple[Any, ...]]
) -> None:
    hub = _hub(tmp_path)

    async def go() -> tuple[dict[str, Any], dict[str, Any]]:
        mgr = wifi_change.WifiChangeManager(_Hass(hub))
        started = await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        await asyncio.sleep(0.05)
        waiting = mgr.status(MAT_A)
        assert waiting is not None
        # Saved, but the mat has not been heard from yet: still waiting, with a deadline to show.
        assert waiting["state"] == "running" and waiting["stage"] == "waiting_checkin"
        assert waiting["deadline_at"] is not None
        dev = hub.devices[MAT_A]
        dev.last_ip, dev.last_seen = "198.51.100.9", time.time() + 1
        return started, await _finish(mgr, MAT_A)

    started, done = asyncio.run(go())
    assert started["state"] == "running"
    assert done["state"] == "done" and done["ip"] == "198.51.100.9"
    assert ble_calls == [(BLE_A, "ab" * 16, "Home", PASSWORD, "192.0.2.10:8445")]


@pytest.mark.parametrize(
    ("reply_code", "words"),
    [
        ("wifi_bad_key", "password was not accepted"),
        ("wifi_no_ssid", "cannot see that Wi-Fi network"),
        ("wifi_hub_unreachable", "cannot reach Home Assistant"),
    ],
)
def test_a_failed_join_says_why_and_that_the_mat_was_not_restarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply_code: str, words: str
) -> None:
    hub = _hub(tmp_path)

    async def fake(*_a, **_kw):
        return {"ok": True, "saved": False, "error_code": reply_code}

    monkeypatch.setattr(wifi_change, "async_change_wifi", fake)

    async def go() -> dict[str, Any]:
        mgr = wifi_change.WifiChangeManager(_Hass(hub))
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        return await _finish(mgr, MAT_A)

    status = asyncio.run(go())
    assert status["state"] == "failed" and status["error_code"] == reply_code
    assert words in status["error"] and "was not restarted" in status["error"]
    assert status["hint"]


def test_the_password_stays_out_of_the_job_the_log_and_error_texts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Even a lower layer that puts the password in its exception text cannot leak it."""
    hub = _hub(tmp_path)

    async def fake(_hass, _addr, _kl, _ssid, password, **_kw):
        raise RuntimeError(f"write failed: wifi payload password={password} ssid=Home")

    monkeypatch.setattr(wifi_change, "async_change_wifi", fake)
    caplog.set_level(logging.DEBUG)

    async def go() -> dict[str, Any]:
        mgr = wifi_change.WifiChangeManager(_Hass(hub))
        started = await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        assert PASSWORD not in repr(started)
        return await _finish(mgr, MAT_A)

    status = asyncio.run(go())
    assert status["state"] == "failed"
    assert PASSWORD not in repr(status)
    assert PASSWORD not in caplog.text and PASSWORD not in repr(status)
    # Our own log lines name neither the network nor the password.
    assert all("Home" not in r.getMessage() for r in caplog.records if r.name == wifi_change.__name__ and r.levelno < logging.WARNING)


# --- the support report -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "payload password=hunter2hunter2 sent",
        'ssid CastleNet {"ssid": "CastleNet", "password": "hunter2hunter2"} failed',
        "args: {'password': 'hunter2hunter2', 'ssid': 'x'}",
        "Wi-Fi password: hunter2hunter2",
        "psk=hunter2hunter2&x=1",
        'password : "hunter2 hunter2"',
    ],
)
def test_report_redactor_removes_a_wifi_password_in_any_written_form(line: str) -> None:
    out = Redactor()(line)
    assert "hunter2" not in out
    assert "[removed]" in out


# --- live view: why no frames arrive ----------------------------------------------------------------


def _watching(hub: OpenThingsHub) -> int:
    return hub.subscribe_calibration(MAT_A, lambda _f: None, rate_hz=5, vitals=True)


def test_live_link_waits_for_the_next_check_in_before_anything_is_sent(tmp_path: Path) -> None:
    async def go() -> dict[str, Any]:
        hub = _hub(tmp_path)
        assert hub.get_live_link(MAT_A) == {"state": "idle"}
        _watching(hub)
        return hub.get_live_link(MAT_A)

    link = asyncio.run(go())
    assert link["state"] == "waiting_checkin" and link["checkin_max_s"] > 0


def test_live_link_says_unreachable_after_15_seconds_without_a_frame(tmp_path: Path) -> None:
    async def go() -> list[dict[str, Any]]:
        hub = _hub(tmp_path)
        dev = hub.devices[MAT_A]
        dev.last_ip = "198.51.100.40"
        _watching(hub)
        # The next check-in carries the live command: the hub now knows it told the mat to stream.
        headers = hub._cmd_headers(dev, SimpleNamespace(secure=True, transport=SimpleNamespace(get_extra_info=lambda _k: ("192.0.2.10", 8085))))
        assert headers and headers["X-Yow-Cmd"] == "live"
        armed_at = hub._live_watch[MAT_A]["armed_at"]
        assert armed_at is not None
        return [
            hub.get_live_link(MAT_A, now=armed_at + 1),
            hub.get_live_link(MAT_A, now=armed_at + LIVE_NO_FRAMES_S - 0.5),
            hub.get_live_link(MAT_A, now=armed_at + LIVE_NO_FRAMES_S + 1),
        ]

    early, edge, late = asyncio.run(go())
    assert early["state"] == "armed" and edge["state"] == "armed"
    assert late == {
        "state": "unreachable",
        "udp_port": late["udp_port"],
        "mat_network": "198.51.100.x",
        "hub_network": "192.0.2.x",
        "different_network": True,
    }


def test_live_link_on_the_same_network_still_reports_unreachable_but_not_a_network_mismatch(tmp_path: Path) -> None:
    async def go() -> dict[str, Any]:
        hub = _hub(tmp_path)
        dev = hub.devices[MAT_A]
        dev.last_ip = "192.0.2.77"
        _watching(hub)
        hub._cmd_headers(dev, SimpleNamespace(secure=True, transport=SimpleNamespace(get_extra_info=lambda _k: ("192.0.2.10", 8085))))
        return hub.get_live_link(MAT_A, now=hub._live_watch[MAT_A]["armed_at"] + LIVE_NO_FRAMES_S + 1)

    link = asyncio.run(go())
    assert link["state"] == "unreachable" and link["different_network"] is False


def test_live_link_turns_streaming_once_a_frame_arrives_and_stalls_when_they_stop(tmp_path: Path) -> None:
    async def go() -> list[str]:
        hub = _hub(tmp_path)
        dev = hub.devices[MAT_A]
        _watching(hub)
        hub._cmd_headers(dev, SimpleNamespace(secure=True, transport=SimpleNamespace(get_extra_info=lambda _k: ("192.0.2.10", 8085))))
        armed_at = hub._live_watch[MAT_A]["armed_at"]
        hub._calib_rx_meta[MAT_A] = {"last_rx_monotonic": armed_at + 3.0}
        return [
            hub.get_live_link(MAT_A, now=armed_at + 4)["state"],
            hub.get_live_link(MAT_A, now=armed_at + 3 + LIVE_NO_FRAMES_S + 1)["state"],
        ]

    assert asyncio.run(go()) == ["streaming", "stalled"]


def test_live_link_ignores_frames_from_an_earlier_watch(tmp_path: Path) -> None:
    async def go() -> str:
        hub = _hub(tmp_path)
        hub._calib_rx_meta[MAT_A] = {"last_rx_monotonic": 1.0}  # a previous session's last frame
        _watching(hub)
        return hub.get_live_link(MAT_A)["state"]

    assert asyncio.run(go()) == "waiting_checkin"


# --- the Bluetooth step itself -----------------------------------------------------------------------


def _fake_ble(monkeypatch: pytest.MonkeyPatch, transport: str) -> list[dict[str, Any]]:
    from custom_components.openthings import ble_ota

    configured: list[dict[str, Any]] = []

    async def connect(*_a: Any, **_kw: Any):
        return object(), object(), {"source": "proxy"}, {"mac": MAT_A}

    async def read_owner(_stream: Any) -> dict[str, Any]:
        return {"unset": False, "transport": transport, "host": "old.example"}

    async def configure(_stream: Any, ssid: str, password: str, **kw: Any) -> dict[str, Any]:
        configured.append({"ssid": ssid, "password": password, **kw})
        return {"ok": True, "saved": True}

    async def teardown(_client: Any, _address: str = "") -> None:
        return None

    monkeypatch.setattr(ble_ota, "_connect_and_auth", connect)
    monkeypatch.setattr(ble_ota, "_read_owner_target", read_owner)
    monkeypatch.setattr(ble_ota, "configure_wifi_on_stream", configure)
    monkeypatch.setattr(ble_ota, "async_safe_teardown", teardown)
    return configured


def test_the_mat_keeps_its_transport_and_restarts_after_a_saved_join(monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.openthings.ble_ota import async_change_wifi

    configured = _fake_ble(monkeypatch, "http")
    asked: list[str] = []

    def owner_host_for(transport: str) -> str:
        asked.append(transport)
        return f"192.0.2.10:{8085 if transport == 'http' else 8445}"

    res = asyncio.run(
        async_change_wifi(object(), BLE_A, "ab" * 16, "Home", PASSWORD, owner_host_for=owner_host_for)  # type: ignore[arg-type]
    )
    assert res["saved"] is True
    assert asked == ["http"]
    assert configured[0]["owner_host"] == "192.0.2.10:8085" and configured[0]["owner_transport"] == "http"
    assert configured[0]["reboot_after"] is True


def test_nothing_is_written_to_the_mat_when_the_guard_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.openthings.ble_ota import async_change_wifi

    configured = _fake_ble(monkeypatch, "https")

    def guard() -> None:
        raise wifi_change.WifiChangeError("bed_occupied", "Someone is in this bed.")

    with pytest.raises(wifi_change.WifiChangeError):
        asyncio.run(
            async_change_wifi(  # type: ignore[arg-type]
                object(), BLE_A, "ab" * 16, "Home", PASSWORD, owner_host_for=lambda _t: "x", guard=guard
            )
        )
    assert configured == []


# --- waking the mat's Bluetooth ------------------------------------------------------------------


def test_change_wakes_the_mat_and_waits_long_enough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _fresh_advert: list[dict[str, Any]]
) -> None:
    waits = _fresh_advert
    """A set-up mat listens on Bluetooth only after the `ble` command: the job asks for it at the
    mat's next check-in, waits minutes rather than seconds, and drops the request once connected."""
    hub = _hub(tmp_path)
    seen: dict[str, Any] = {}

    async def fake(_hass, _address, _kl, _ssid, _pw, *, owner_host_for, guard=None, wait_seconds=0, **_kw):
        seen["pending_before"] = hub.get_pending_command(MAT_A)
        seen["header"] = hub._cmd_headers(hub.devices[MAT_A]).get("X-Yow-Cmd")
        hub.queue_device_command(MAT_A, "ble")  # the check-in consumed it; queue again to see it cleared
        seen["wait"] = wait_seconds
        seen["stage_before"] = mgr.status(MAT_A)["stage"]
        guard()
        seen["pending_after"] = hub.get_pending_command(MAT_A)
        seen["stage_after"] = mgr.status(MAT_A)["stage"]
        return {"ok": True, "saved": True, "ip": "192.0.2.50"}

    monkeypatch.setattr(wifi_change, "async_change_wifi", fake)
    monkeypatch.setattr(wifi_change, "CHECKIN_POLL_S", 0.01)
    monkeypatch.setattr(wifi_change, "CHECKIN_WAIT_S", 0.05)
    mgr = wifi_change.WifiChangeManager(_Hass(hub))

    async def go() -> dict[str, Any]:
        job = await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        assert job["stage"] == "waking" and "unplug the mat's power" in job["label"]
        assert job["deadline_at"] - time.time() > 250
        return await _finish(mgr, MAT_A)

    asyncio.run(go())
    assert seen["pending_before"] == "ble" and seen["header"] == "ble"
    assert wifi_change.BLE_WAKE_WAIT_S >= 240
    assert seen["wait"] == wifi_change.BLE_STEP_WAIT_S, "a fresh advertisement is already there: one short wait"
    assert waits and waits[0]["timeout"] > 240, "the wait for the mat's signal gets the whole budget"
    assert seen["stage_before"] == "waking"
    assert seen["pending_after"] is None and seen["stage_after"] == "joining"


def test_a_mat_that_never_wakes_gets_the_power_cycle_advice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)

    async def silent(*_a, **_kw):
        raise TimeoutError("No connectable BLE advertisement seen for AA:BB:CC:00:10:01")

    monkeypatch.setattr(wifi_change, "async_wait_fresh_advert", silent)
    mgr = wifi_change.WifiChangeManager(_Hass(hub))

    async def go() -> dict[str, Any]:
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        return await _finish(mgr, MAT_A)

    status = asyncio.run(go())
    assert status["state"] == "failed" and status["error_code"] == "ble_timeout"
    assert "did not answer the wake request" in status["error"] and "second" in status["error"]
    assert "Unplug the mat's power for 3 seconds" in status["hint"]
    assert status["hint"] not in status["error"] and status["error"] not in status["hint"]
    assert "Enable BLE Mode" not in status["hint"]


def test_scan_wakes_the_mat_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.openthings import websocket_api

    hub = _hub(tmp_path)
    seen: dict[str, Any] = {}

    async def fake_scan(_hass, address, _kl, *, wait_seconds, preferred_source="", min_seen_time=0.0, guard=None):
        seen["pending"], seen["wait"], seen["address"] = hub.get_pending_command(MAT_A), wait_seconds, address
        seen["source"], seen["min_seen"] = preferred_source, min_seen_time
        guard()
        return {"ok": True, "current_ssid": "Old", "networks": [{"ssid": "Home", "rssi": -50}], "source": "PROXY1"}

    monkeypatch.setattr(websocket_api, "async_scan_wifi", fake_scan)
    conn = _Conn()
    msg = {"id": 1, "type": "openthings/ble_scan_wifi", "address": BLE_A, "mac": MAT_A, "kl_secret": "", "preferred_source": ""}
    asyncio.run(_unwrap(websocket_api.ws_ble_scan_wifi)(_Hass(hub), conn, msg))
    assert conn.out[0][0] == "result" and conn.out[0][1]["networks"][0]["ssid"] == "Home"
    assert seen["pending"] == "ble" and seen["address"] == BLE_A
    assert seen["wait"] == wifi_change.BLE_STEP_WAIT_S and seen["source"] == "PROXY1"
    assert seen["min_seen"] > 0, "only an advertisement seen after the wake request counts"
    assert hub.get_pending_command(MAT_A) is None  # reached: the request is dropped
    assert wifi_change.good_proxy(BLE_A) == "PROXY1", "the join that follows prefers the proxy that worked"

    async def silent(*_a, **_kw):
        raise TimeoutError("No connectable BLE advertisement seen")

    monkeypatch.setattr(wifi_change, "async_wait_fresh_advert", silent)
    conn = _Conn()
    asyncio.run(_unwrap(websocket_api.ws_ble_scan_wifi)(_Hass(hub), conn, msg))
    assert conn.out[0][0] == "error" and conn.out[0][1] == "ble_timeout"
    assert "Unplug the mat's power for 3 seconds" in conn.out[0][2]


# --- a fresh advertisement, the best proxy, retries and honest errors (the 19 December failure) -------


def _scanner(source: str, rssi: int, seen: float, addr: str = BLE_A) -> Any:
    return SimpleNamespace(
        scanner=SimpleNamespace(source=source, discovered_device_timestamps={addr: seen}),
        advertisement=SimpleNamespace(rssi=rssi),
        ble_device=SimpleNamespace(name="mat", address=addr),
    )


def _fake_bluetooth(monkeypatch: pytest.MonkeyPatch, scanners: list[Any]) -> None:
    from custom_components.openthings import ble_ota

    monkeypatch.setattr(
        ble_ota,
        "bluetooth",
        SimpleNamespace(
            async_scanner_devices_by_address=lambda _h, _a, connectable=True: list(scanners),
            async_last_service_info=lambda _h, _a, connectable=True: None,
        ),
    )


def test_an_advertisement_older_than_the_wake_request_is_never_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scan's own advertisement (seen seconds before the join) says nothing about now."""
    from custom_components.openthings import ble_ota

    now = time.monotonic()
    scanners = [_scanner("WEAK", -81, now - 18)]
    _fake_bluetooth(monkeypatch, scanners)
    asked = now

    async def go() -> dict[str, Any]:
        with pytest.raises(TimeoutError):
            await ble_ota.async_wait_fresh_advert(object(), BLE_A, asked, 0.3)
        scanners.append(_scanner("WEAK", -80, time.monotonic()))  # the mat answers the wake
        return await ble_ota.async_wait_fresh_advert(object(), BLE_A, asked, 3.0)

    got = asyncio.run(go())
    assert got["source"] == "WEAK" and got["seen"] >= asked


def test_the_proxy_with_the_best_recent_signal_is_picked(monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.openthings import ble_ota

    now = time.monotonic()
    _fake_bluetooth(monkeypatch, [_scanner("WEAK", -81, now), _scanner("NEAR", -62, now), _scanner("OLD", -40, now - 60)])
    got = asyncio.run(ble_ota.async_wait_fresh_advert(object(), BLE_A, now - 1, 2.0))
    assert got["source"] == "NEAR" and got["rssi"] == -62
    assert got["candidates"] == 2, "the stronger but stale advertisement is not a candidate"


def test_a_proxy_that_just_worked_is_kept_unless_another_is_much_stronger() -> None:
    from custom_components.openthings.ble_ota import pick_proxy

    adverts = [{"source": "A", "rssi": -70}, {"source": "B", "rssi": -65}]
    assert pick_proxy(adverts, "A")["source"] == "A", "within the margin: reuse the scan's proxy"
    assert pick_proxy(adverts, "a")["source"] == "A"
    far = [{"source": "A", "rssi": -81}, {"source": "B", "rssi": -62}]
    assert pick_proxy(far, "A")["source"] == "B", "much stronger elsewhere: switch"
    assert pick_proxy(far, "GONE")["source"] == "B"
    assert pick_proxy([], "A") is None


def test_the_join_asks_for_an_advertisement_seen_after_it_started_and_hands_the_proxy_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _fresh_advert: list[dict[str, Any]]
) -> None:
    hub = _hub(tmp_path)
    got: dict[str, Any] = {}

    async def fake(_hass, _addr, _kl, _ssid, _pw, *, guard=None, preferred_source="", min_seen_time=0.0, **_kw):
        got["source"], got["min_seen"] = preferred_source, min_seen_time
        guard()
        return {"ok": True, "saved": True}

    monkeypatch.setattr(wifi_change, "async_change_wifi", fake)
    monkeypatch.setattr(wifi_change, "CHECKIN_WAIT_S", 0.05)
    monkeypatch.setattr(wifi_change, "CHECKIN_POLL_S", 0.01)
    wifi_change.note_good_proxy(BLE_A, "scanproxy")
    before = time.monotonic()

    async def go() -> None:
        mgr = wifi_change.WifiChangeManager(_Hass(hub))
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        await _finish(mgr, MAT_A)

    asyncio.run(go())
    assert _fresh_advert[0]["min_seen"] >= before, "nothing seen before the job asked for the wake counts"
    assert _fresh_advert[0]["known_good"] == "SCANPROXY"
    assert got["source"] == "PROXY1" and got["min_seen"] == _fresh_advert[0]["min_seen"]


def _reach(
    hub: Any, step: Any, monkeypatch: pytest.MonkeyPatch, *, wakes: list[float] | None = None, **kw: Any
) -> Any:
    wake_log = wakes if wakes is not None else []
    monkeypatch.setattr(wifi_change, "wake_for_bluetooth", lambda _h, _m: wake_log.append(time.monotonic()) or True)

    async def go() -> Any:
        return await wifi_change.async_reach_mat(
            object(), hub, MAT_A, BLE_A, step, asked_at=time.monotonic(), **kw
        )

    return asyncio.run(go())


def test_a_failed_connect_wakes_the_mat_again_and_waits_for_a_newer_advertisement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _fresh_advert: list[dict[str, Any]]
) -> None:
    hub = _hub(tmp_path)
    calls: list[float] = []
    wakes: list[float] = []

    async def step(source: str, min_seen: float, reach: Any) -> str:
        calls.append(min_seen)
        if len(calls) < 3:
            raise RuntimeError("Bluetooth connection to AA failed: connect timeout")
        reach.mark_connected()
        return "joined"

    assert _reach(hub, step, monkeypatch, wakes=wakes) == "joined"
    assert len(calls) == 3 and len(wakes) == 2, "each failed connect sends a new wake"
    assert calls[0] < calls[1] < calls[2], "each retry needs an advertisement newer than the last failure"
    assert [w["min_seen"] for w in _fresh_advert] == calls


def test_after_three_failed_connects_the_error_says_what_failed_for_how_long_and_what_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _fresh_advert: list[dict[str, Any]]
) -> None:
    hub = _hub(tmp_path)
    tries: list[str] = []

    async def step(source: str, min_seen: float, reach: Any) -> None:
        tries.append(source)
        raise RuntimeError("Bluetooth connection to AA failed: connect timeout")

    async def weak(*_a, **_kw):
        return {"source": "PROXY1", "rssi": -81, "candidates": 1}

    monkeypatch.setattr(wifi_change, "async_wait_fresh_advert", weak)
    with pytest.raises(wifi_change.WifiChangeError) as err:
        _reach(hub, step, monkeypatch)
    assert len(tries) == wifi_change.BLE_CONNECT_TRIES == 3
    assert err.value.code == "ble_connect_failed"
    assert "could not connect" in err.value.message and "3 tries" in err.value.message
    assert "-81 dBm (weak)" in err.value.message and "second" in err.value.message
    assert "closer" in err.value.hint
    assert err.value.hint not in err.value.message


def test_a_mat_that_goes_quiet_after_a_failed_connect_is_reported_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _hub(tmp_path)
    waits = iter([{"source": "P", "rssi": -60, "candidates": 1}])

    async def one_then_silence(*_a, **_kw):
        try:
            return next(waits)
        except StopIteration:
            raise TimeoutError("none") from None

    async def step(source: str, min_seen: float, reach: Any) -> None:
        raise RuntimeError("Bluetooth connection to AA failed: x")

    monkeypatch.setattr(wifi_change, "async_wait_fresh_advert", one_then_silence)
    with pytest.raises(wifi_change.WifiChangeError) as err:
        _reach(hub, step, monkeypatch)
    assert err.value.code == "ble_timeout"
    assert "1 try" in err.value.message and "could not connect" in err.value.message


def test_a_rejected_login_is_reported_at_once_and_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.openthings.ble_ota import BleAuthRejectedError

    hub = _hub(tmp_path)
    tries: list[str] = []

    async def step(source: str, min_seen: float, reach: Any) -> None:
        tries.append(source)
        raise BleAuthRejectedError(BLE_A, "rejected")

    with pytest.raises(wifi_change.WifiChangeError) as err:
        _reach(hub, step, monkeypatch)
    assert len(tries) == 1 and err.value.code == "auth_rejected"
    assert "rejected the Bluetooth login" in err.value.message and "Setup Wizard" in err.value.hint


def test_a_failure_after_the_mat_is_connected_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once connected the change may already be under way: a second write could repeat it."""
    hub = _hub(tmp_path)
    tries: list[str] = []

    async def step(source: str, min_seen: float, reach: Any) -> None:
        tries.append(source)
        reach.mark_connected()
        raise TimeoutError("no reply to the join")

    with pytest.raises(TimeoutError):
        _reach(hub, step, monkeypatch)
    assert len(tries) == 1


def test_a_link_that_drops_mid_change_says_the_mat_may_have_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _hub(tmp_path)

    async def fake(_hass, _a, _k, _s, _p, *, guard=None, **_kw):
        guard()
        raise TimeoutError("no reply to the join")

    monkeypatch.setattr(wifi_change, "async_change_wifi", fake)

    async def go() -> dict[str, Any]:
        mgr = wifi_change.WifiChangeManager(_Hass(hub))
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        return await _finish(mgr, MAT_A)

    status = asyncio.run(go())
    assert status["error_code"] == "ble_timeout"
    assert "connected to the mat, but the Bluetooth link dropped" in status["error"]
    assert "wait 3 minutes" in status["hint"]
    assert "Unplug" not in status["hint"]


def test_the_wait_text_counts_the_real_time() -> None:
    assert wifi_change._span(46) == "46 seconds"
    assert wifi_change._span(1) == "1 second"
    assert wifi_change._span(125) == "2 minutes 5 seconds"
    assert wifi_change._span(300) == "5 minutes"


def test_the_scan_proxy_is_remembered_for_a_while_only(monkeypatch: pytest.MonkeyPatch) -> None:
    wifi_change._GOOD_PROXY.clear()
    wifi_change.note_good_proxy(BLE_A.lower(), "px")
    assert wifi_change.good_proxy(BLE_A) == "PX"
    real = time.monotonic
    monkeypatch.setattr(wifi_change.time, "monotonic", lambda: real() + wifi_change.GOOD_PROXY_MEMORY_S + 1)
    assert wifi_change.good_proxy(BLE_A) == ""


def test_the_connect_step_gets_the_freshness_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.openthings import ble_ota

    seen: dict[str, Any] = {}

    async def connect(_hass, _addr, _kl, wait_seconds, preferred_source, **kw):
        seen.update(wait=wait_seconds, source=preferred_source, **kw)
        raise RuntimeError("stop here")

    async def teardown(_client: Any, _address: str = "") -> None:
        return None

    monkeypatch.setattr(ble_ota, "_connect_and_auth", connect)
    monkeypatch.setattr(ble_ota, "async_safe_teardown", teardown)
    with pytest.raises(RuntimeError):
        asyncio.run(
            ble_ota.async_change_wifi(
                object(), BLE_A, "ab" * 16, "Home", PASSWORD,  # type: ignore[arg-type]
                owner_host_for=lambda _t: "x", preferred_source="P", min_seen_time=123.0,
            )
        )
    assert seen == {"wait": 120, "source": "P", "min_seen_time": 123.0}


def test_join_report_keeps_the_mats_codes_and_never_the_network_or_password() -> None:
    res = {
        "ok": False, "saved": False, "error_code": "wifi_hub_unreachable",
        "message": "Joined Wi-Fi but the hub test did not succeed.",
        "wifi_rc": 0, "dhcp_rc": 0, "dns_rc": 0, "target_ip": "192.0.2.9", "probe_rc": 1, "ws_rc": 255,
        "ssid": "SecretNet", "password": "hunter22", "owner_updated": True,
    }
    report = wifi_change.join_report(res)
    assert report == {
        "wifi_rc": 0, "dhcp_rc": 0, "dns_rc": 0, "target_ip": "192.0.2.9", "probe_rc": 1, "ws_rc": 255,
        "owner_updated": True,
    }
    assert "SecretNet" not in repr(report) and "hunter22" not in repr(report)


def _reply(hub, stamp, code):
    dev = hub.devices[MAT_A]
    head = b"YWFS" + bytes([1, code, 0, 0]) + struct.pack("<I", stamp)
    hub.wifi_remote.handle_report(dev, head + struct.pack("<Q", siphash24(admin_key(MAT_A, dev.secret), head)))


@pytest.mark.parametrize(("version", "outcome"), [(115, 1), (116, 1), (116, 8), (119, 11), (121, 1), (122, 1)])
def test_card_waits_for_the_signed_move_not_a_recent_checkin(tmp_path, monkeypatch, ble_calls, version, outcome):
    hub = _hub(tmp_path)
    dev = hub.devices[MAT_A]
    dev.firmware_version, dev.ble_mac, dev.kl_secret = version, "", ""
    hass, conn = _Hass(hub), _Conn()
    packets = []
    monkeypatch.setattr(hub, "_send_udp_control", lambda mac, *, op: packets.append(op))
    msg = {"id": 1, "mac": MAT_A, "ssid": "Home", "password": PASSWORD, "preferred_source": ""}

    async def go():
        await _unwrap(ws_change_wifi)(hass, conn, msg)
        assert conn.out[-1][1]["stage"] == "waiting_offer"
        assert packets == ([7] if version >= 116 else [])
        header = hub.wifi_remote.header_for(dev)
        stamp = struct.unpack_from("<I", bytes.fromhex(header))[0]
        dev.last_seen, dev.last_ip = time.time() + 1, "192.0.2.58"
        _reply(hub, stamp - 1, 1)
        await asyncio.sleep(0)
        await _unwrap(ws_change_wifi_status)(hass, conn, {"id": 2, "mac": MAT_A})
        assert conn.out[-1][1]["stage"] == "waiting_report"
        hub.wifi_remote._pending[MAT_A]["offered_at"] = 0
        assert hub.wifi_remote.header_for(dev) is None
        _reply(hub, stamp, outcome)
        await _finish(hass.data[WIFI_CHANGE_MANAGER_KEY], MAT_A)
        await _unwrap(ws_change_wifi_status)(hass, conn, {"id": 3, "mac": MAT_A})
        result = conn.out[-1][1]
        if outcome == 1:
            assert result["state"] == "done" and result["ip"] == dev.last_ip
        else:
            assert result["state"] == "failed" and result["mat_report"]["reply"] == outcome
            assert f"mat reply {outcome}" in result["error"]
            if outcome == 11:  # the radio request failed: its own code, never read as a join failure
                assert result["error_code"] == "radio_busy" and "radio was busy" in result["error"]
                assert "Try again in a minute" in result["hint"]
        assert PASSWORD not in repr(conn.out)

    asyncio.run(go())
    assert not ble_calls and not hub._pending_cmds


@pytest.mark.parametrize("stop", ["occupied", "no_checkin", "no_report"])
def test_remote_job_expiry_drops_credentials_without_bluetooth(tmp_path, monkeypatch, ble_calls, stop):
    hub = _hub(tmp_path)
    dev = hub.devices[MAT_A]
    dev.firmware_version = 116
    mgr = wifi_change.WifiChangeManager(_Hass(hub))
    monkeypatch.setattr(wifi_change, "OFFER_WAIT_S", 0)
    monkeypatch.setattr(wifi_change, "REPORT_WAIT_S", 0)

    async def go():
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        if stop == "occupied":
            hub.devices[MAT_B].engine.in_bed = True
            assert hub.wifi_remote.header_for(dev) is None
        elif stop == "no_report":
            assert hub.wifi_remote.header_for(dev)
        status = await _finish(mgr, MAT_A)
        assert status["error_code"] == ("bed_occupied" if stop == "occupied" else stop)
        assert not hub.wifi_remote._pending and not ble_calls

    asyncio.run(go())


def test_bluetooth_recovery_waits_for_its_own_rollback_result(tmp_path, monkeypatch, ble_calls):
    hub = _hub(tmp_path)
    dev = hub.devices[MAT_A]
    dev.firmware_version = 116
    mgr = wifi_change.WifiChangeManager(_Hass(hub))

    async def change(*args, **kwargs):
        kwargs["guard"]()
        return {"saved": True, "trial_stamp": 0x8000007B}

    monkeypatch.setattr(wifi_change, "async_change_wifi", change)

    async def go():
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD, bluetooth=True)
        await asyncio.sleep(0)
        assert hub.wifi_remote.header_for(dev) is None
        dev.last_seen = time.time() + 1
        _reply(hub, 0x8000007B, 9)
        result = await _finish(mgr, MAT_A)
        assert result["error_code"] == "lost" and "mat reply 9" in result["error"]

    asyncio.run(go())


# --- the job outlives an integration reload and a Home Assistant restart (B32) -------------------


def _swap_hub(hass: _Hass, hub: OpenThingsHub) -> None:
    hass.config_entries = SimpleNamespace(
        async_entries=lambda d: [SimpleNamespace(entry_id="e1", runtime_data=hub)] if d == DOMAIN else []
    )


def test_a_job_keeps_following_the_change_when_the_hub_is_replaced_by_a_reload(tmp_path, monkeypatch, ble_calls):
    old, new = _hub(tmp_path), _hub(tmp_path / "new")
    for hub in (old, new):
        hub.devices[MAT_A].firmware_version = 116
    new.wifi_remote._pending = old.wifi_remote._pending  # what hass.data does across a reload
    hass = _Hass(old)
    mgr = wifi_change.WifiChangeManager(hass)
    monkeypatch.setattr(old, "_send_udp_control", lambda mac, *, op: None)

    async def go():
        await mgr.async_start(old, MAT_A, "Home", PASSWORD)
        _swap_hub(hass, None)  # between the old hub stopping and the new one starting
        await asyncio.sleep(0.05)
        assert mgr.status(MAT_A)["state"] == "running"
        _swap_hub(hass, new)
        header = new.wifi_remote.header_for(new.devices[MAT_A], "/session")
        stamp = struct.unpack_from("<I", bytes.fromhex(header))[0]
        await asyncio.sleep(0.05)
        status = mgr.status(MAT_A)
        assert (status["stage"], status["step"], status["offers"]) == ("waiting_report", "offered", 1)
        assert status["offered_at"] and status["report_at"] is None
        new.devices[MAT_A].last_ip = "192.0.2.58"
        head = b"YWFS" + bytes([1, 1, 0, 0]) + struct.pack("<I", stamp)
        key = admin_key(MAT_A, new.devices[MAT_A].secret)
        new.wifi_remote.handle_report(new.devices[MAT_A], head + struct.pack("<Q", siphash24(key, head)))
        result = await _finish(mgr, MAT_A)
        assert result["state"] == "done" and result["ip"] == "192.0.2.58" and result["report_at"]
        assert PASSWORD not in repr(result)

    asyncio.run(go())
    assert not new.wifi_remote._pending


def test_a_failed_wait_names_the_last_step_that_was_confirmed(tmp_path, monkeypatch, ble_calls):
    hub = _hub(tmp_path)
    hub.devices[MAT_A].firmware_version = 116
    mgr = wifi_change.WifiChangeManager(_Hass(hub))
    monkeypatch.setattr(hub, "_send_udp_control", lambda mac, *, op: None)
    monkeypatch.setattr(wifi_change, "REPORT_WAIT_S", 0)

    async def go():
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        assert hub.wifi_remote.header_for(hub.devices[MAT_A], "/maint")
        result = await _finish(mgr, MAT_A)
        assert result["error_code"] == "no_report"
        assert "Offered 1 time(s)" in result["error"] and "no report reached Home Assistant" in result["error"]
        assert (result["step"], result["offers"]) == ("offered", 1)

    asyncio.run(go())


def test_a_change_nobody_offered_says_why(tmp_path, monkeypatch, ble_calls):
    hub = _hub(tmp_path)
    hub.devices[MAT_A].firmware_version = 116
    mgr = wifi_change.WifiChangeManager(_Hass(hub))
    monkeypatch.setattr(hub, "_send_udp_control", lambda mac, *, op: None)
    monkeypatch.setattr(wifi_change, "OFFER_WAIT_S", 0)

    async def go():
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        result = await _finish(mgr, MAT_A)
        assert result["error_code"] == "no_checkin" and "No offer reached the mat" in result["error"]

    asyncio.run(go())


class _Store:
    data: dict[str, Any] | None = None

    def async_delay_save(self, fn: Any, _delay: float) -> None:
        self.data = json.loads(json.dumps(fn()))

    async def async_save(self, data: dict[str, Any]) -> None:
        self.data = json.loads(json.dumps(data))

    async def async_load(self) -> dict[str, Any] | None:
        return self.data


@pytest.mark.parametrize("offered", [True, False])
def test_after_a_restart_the_card_finds_the_change_again_or_is_told_it_was_dropped(tmp_path, monkeypatch, ble_calls, offered):
    store = _Store()
    before = _hub(tmp_path)
    before.devices[MAT_A].firmware_version = 116
    before.wifi_remote._store = store
    after = _hub(tmp_path / "after")
    after.devices[MAT_A].firmware_version = 116
    after.wifi_remote._store = store
    mgr = wifi_change.WifiChangeManager(_Hass(after))  # a new manager: the old one died with Home Assistant
    monkeypatch.setattr(wifi_change, "CHECKIN_POLL_S", 0.01)
    before.wifi_remote.request(MAT_A, "Home", PASSWORD)
    stamp = 0
    if offered:
        header = before.wifi_remote.header_for(before.devices[MAT_A], "/maint")
        stamp = struct.unpack_from("<I", bytes.fromhex(header))[0]

    async def go():
        await after.wifi_remote.async_load()
        status = mgr.status(MAT_A)
        if not offered:
            assert (status["state"], status["error_code"]) == ("failed", "restarted")
            assert "restarted" in status["error"] and PASSWORD not in repr(status)
            return
        assert (status["state"], status["stage"], status["step"]) == ("running", "waiting_report", "resumed")
        after.devices[MAT_A].last_ip = "192.0.2.59"
        head = b"YWFS" + bytes([1, 1, 0, 0]) + struct.pack("<I", stamp)
        key = admin_key(MAT_A, after.devices[MAT_A].secret)
        after.wifi_remote.handle_report(after.devices[MAT_A], head + struct.pack("<Q", siphash24(key, head)))
        result = await _finish(mgr, MAT_A)
        assert result["state"] == "done" and result["ip"] == "192.0.2.59"

    asyncio.run(go())


# --- a result or an expiry never depends on which hub is serving (round 3: H8, M5, M14) ----------


def _restarted(tmp_path: Path) -> tuple[OpenThingsHub, wifi_change.WifiChangeManager, int]:
    """A change offered before a Home Assistant restart, loaded by the hub that came up after it."""
    store = _Store()
    before, after = _hub(tmp_path), _hub(tmp_path / "after")
    for hub in (before, after):
        hub.devices[MAT_A].firmware_version = 116
        hub.wifi_remote._store = store
    before.wifi_remote.request(MAT_A, "Home", PASSWORD)
    header = before.wifi_remote.header_for(before.devices[MAT_A], "/maint")
    return after, wifi_change.WifiChangeManager(_Hass(after)), struct.unpack_from("<I", bytes.fromhex(header))[0]


def _report(hub: OpenThingsHub, stamp: int, code: int, wifi: int = 0, dhcp: int = 0) -> None:
    dev = hub.devices[MAT_A]
    head = b"YWFS" + bytes([1, code, wifi, dhcp]) + struct.pack("<I", stamp)
    hub.wifi_remote.handle_report(dev, head + struct.pack("<Q", siphash24(admin_key(MAT_A, dev.secret), head)))


@pytest.mark.parametrize("order", ["status_first", "report_first"])
@pytest.mark.parametrize(("code", "wifi"), [(1, 0), (6, 3), (3, 0)])
def test_a_result_is_found_whether_the_card_asked_before_or_after_the_report(tmp_path, monkeypatch, ble_calls, order, code, wifi):
    after, mgr, stamp = _restarted(tmp_path)
    monkeypatch.setattr(wifi_change, "CHECKIN_POLL_S", 0.01)
    after.devices[MAT_A].last_ip = "192.0.2.59"

    async def go():
        await after.wifi_remote.async_load()
        if order == "status_first":
            assert mgr.status(MAT_A)["step"] == "resumed"
        _report(after, stamp, code, wifi)
        if order == "status_first":
            result = await _finish(mgr, MAT_A)
        else:
            assert MAT_A not in after.wifi_remote._pending, "the report already finished the change"
            result = mgr.status(MAT_A)
        assert result["finished_at"] and result["report_at"] and result["delivered"]
        if code == 1:
            assert (result["state"], result["ip"]) == ("done", "192.0.2.59")
        else:
            name = {6: "join_failed", 3: "write_failed"}[code]
            assert (result["state"], result["error_code"]) == ("failed", name)
            assert result["mat_report"]["reply"] == code
            if wifi:
                assert result["mat_report"]["wifi_code"] == wifi
        assert mgr.status(MAT_A)["finished_at"] == result["finished_at"]
        assert PASSWORD not in repr(result)

    asyncio.run(go())


def test_an_old_result_is_not_handed_to_a_card_that_asks_much_later(tmp_path, monkeypatch, ble_calls):
    after, mgr, stamp = _restarted(tmp_path)

    async def go():
        await after.wifi_remote.async_load()
        _report(after, stamp, 1)
        monkeypatch.setattr(wifi_change.time, "time", lambda: after.wifi_remote.status(MAT_A)["finished_at"] + 3601)
        assert mgr.status(MAT_A) is None

    asyncio.run(go())


def test_a_job_that_ends_while_no_hub_serves_leaves_nothing_for_the_next_hub(tmp_path, monkeypatch, ble_calls):
    old, new = _hub(tmp_path), _hub(tmp_path / "new")
    for hub in (old, new):
        hub.devices[MAT_A].firmware_version = 116
    shared: dict[str, Any] = {}
    old.wifi_remote._pending = new.wifi_remote._pending = shared  # what hass.data does across a reload
    hass = _Hass(old)
    hass.data[wifi_change.PENDING_KEY] = shared
    mgr = wifi_change.WifiChangeManager(hass)
    monkeypatch.setattr(old, "_send_udp_control", lambda mac, *, op: None)
    monkeypatch.setattr(wifi_change, "OFFER_WAIT_S", 0.05)

    async def go():
        await mgr.async_start(old, MAT_A, "Home", PASSWORD)
        _swap_hub(hass, None)
        result = await _finish(mgr, MAT_A)
        assert result["error_code"] == "no_report"
        assert shared[MAT_A]["password"] == b"" and shared[MAT_A]["cancelled"]
        _swap_hub(hass, new)
        assert new.wifi_remote.header_for(new.devices[MAT_A], "/session") is None, "never offered after its job ended"
        assert not shared and new.wifi_remote.status(MAT_A)["state"] == "none"

    asyncio.run(go())


def test_a_bluetooth_trial_waits_for_its_report_at_once_and_is_never_called_unsent(tmp_path, monkeypatch, ble_calls):
    hub = _hub(tmp_path)
    hub.devices[MAT_A].firmware_version = 116
    mgr = wifi_change.WifiChangeManager(_Hass(hub))
    monkeypatch.setattr(wifi_change, "REPORT_WAIT_S", 0.3)

    async def change(*args, **kwargs):
        kwargs["guard"]()
        return {"saved": True, "trial_stamp": 0x8000007B}

    monkeypatch.setattr(wifi_change, "async_change_wifi", change)

    async def go():
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD, bluetooth=True)
        await asyncio.sleep(0.1)
        status = mgr.status(MAT_A)
        assert (status["stage"], status["step"], status["offers"], status["delivered"], status["trial"]) == (
            "waiting_report", "trial", 0, True, True,
        )
        hub.devices[MAT_B].engine.in_bed = True  # someone gets into bed while the mat tests the network
        result = await _finish(mgr, MAT_A)
        assert result["error_code"] == "no_report"
        assert "Nothing was sent" not in result["error"] and "Bluetooth trial reached the mat" in result["error"]
        assert "Bluetooth recovery" not in result["hint"]

    asyncio.run(go())


def test_the_check_in_wait_after_a_saved_move_follows_the_hub_that_replaces_the_first(tmp_path, monkeypatch, ble_calls):
    old, new = _hub(tmp_path), _hub(tmp_path / "new")
    hass = _Hass(old)
    mgr = wifi_change.WifiChangeManager(hass)
    monkeypatch.setattr(wifi_change, "CHECKIN_POLL_S", 0.01)

    async def change(*args, **kwargs):
        kwargs["guard"]()
        return {"saved": True}

    monkeypatch.setattr(wifi_change, "async_change_wifi", change)

    async def go():
        await mgr.async_start(old, MAT_A, "Home", PASSWORD, bluetooth=True)
        await asyncio.sleep(0.05)
        _swap_hub(hass, None)
        await asyncio.sleep(0.05)
        _swap_hub(hass, new)
        new.devices[MAT_A].last_seen, new.devices[MAT_A].last_ip = time.time() + 5, "192.0.2.60"
        result = await _finish(mgr, MAT_A)
        assert (result["state"], result["ip"]) == ("done", "192.0.2.60")

    asyncio.run(go())
