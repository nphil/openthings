"""Change Wi-Fi on a set-up mat, and the live view's "mat cannot reach Home Assistant" status."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.openthings import wifi_change
from custom_components.openthings.const import DOMAIN, MODEL_WSM02
from custom_components.openthings.hub import LIVE_NO_FRAMES_S, OpenThingsHub
from custom_components.openthings.support_report import Redactor
from custom_components.openthings.websocket_api import ws_change_wifi, ws_change_wifi_status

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
        headers = hub._cmd_headers(dev, SimpleNamespace(transport=SimpleNamespace(get_extra_info=lambda _k: ("192.0.2.10", 8085))))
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
        hub._cmd_headers(dev, SimpleNamespace(transport=SimpleNamespace(get_extra_info=lambda _k: ("192.0.2.10", 8085))))
        return hub.get_live_link(MAT_A, now=hub._live_watch[MAT_A]["armed_at"] + LIVE_NO_FRAMES_S + 1)

    link = asyncio.run(go())
    assert link["state"] == "unreachable" and link["different_network"] is False


def test_live_link_turns_streaming_once_a_frame_arrives_and_stalls_when_they_stop(tmp_path: Path) -> None:
    async def go() -> list[str]:
        hub = _hub(tmp_path)
        dev = hub.devices[MAT_A]
        _watching(hub)
        hub._cmd_headers(dev, SimpleNamespace(transport=SimpleNamespace(get_extra_info=lambda _k: ("192.0.2.10", 8085))))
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

    async def teardown(_client: Any) -> None:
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


def test_change_wakes_the_mat_and_waits_long_enough(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
    assert seen["wait"] == wifi_change.BLE_WAKE_WAIT_S >= 240
    assert seen["stage_before"] == "waking"
    assert seen["pending_after"] is None and seen["stage_after"] == "joining"


def test_a_mat_that_never_wakes_gets_the_power_cycle_advice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)

    async def never(*_a, **_kw):
        raise TimeoutError("No connectable BLE advertisement seen for AA:BB:CC:00:10:01")

    monkeypatch.setattr(wifi_change, "async_change_wifi", never)
    mgr = wifi_change.WifiChangeManager(_Hass(hub))

    async def go() -> dict[str, Any]:
        await mgr.async_start(hub, MAT_A, "Home", PASSWORD)
        return await _finish(mgr, MAT_A)

    status = asyncio.run(go())
    assert status["state"] == "failed" and status["error_code"] == "ble_timeout"
    assert "Unplug the mat's power for 3 seconds" in status["hint"]
    assert "Enable BLE Mode" not in status["hint"]


def test_scan_wakes_the_mat_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.openthings import websocket_api

    hub = _hub(tmp_path)
    seen: dict[str, Any] = {}

    async def fake_scan(_hass, address, _kl, *, wait_seconds, preferred_source=""):
        seen["pending"], seen["wait"], seen["address"] = hub.get_pending_command(MAT_A), wait_seconds, address
        return {"ok": True, "current_ssid": "Old", "networks": [{"ssid": "Home", "rssi": -50}]}

    monkeypatch.setattr(websocket_api, "async_scan_wifi", fake_scan)
    conn = _Conn()
    msg = {"id": 1, "type": "openthings/ble_scan_wifi", "address": BLE_A, "mac": MAT_A, "kl_secret": "", "preferred_source": ""}
    asyncio.run(_unwrap(websocket_api.ws_ble_scan_wifi)(_Hass(hub), conn, msg))
    assert conn.out[0][0] == "result" and conn.out[0][1]["networks"][0]["ssid"] == "Home"
    assert seen == {"pending": "ble", "wait": wifi_change.BLE_WAKE_WAIT_S, "address": BLE_A}
    assert hub.get_pending_command(MAT_A) is None  # reached: the request is dropped

    async def never(*_a, **_kw):
        raise TimeoutError("No connectable BLE advertisement seen")

    monkeypatch.setattr(websocket_api, "async_scan_wifi", never)
    conn = _Conn()
    asyncio.run(_unwrap(websocket_api.ws_ble_scan_wifi)(_Hass(hub), conn, msg))
    assert conn.out[0][0] == "error" and conn.out[0][1] == "ble_timeout"
    assert "Unplug the mat's power for 3 seconds" in conn.out[0][2]
