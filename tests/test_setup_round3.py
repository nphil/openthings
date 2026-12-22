"""Release gate for the Bluetooth setup: one cleanup per link, one absolute deadline, the recommended build by default."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fwimage import make_container  # noqa: E402
from test_ble_channel import ADDRESS, LAYOUT_2, _connect, _FakeMat  # noqa: E402

from custom_components.openthings import ble_ota as ble_mod  # noqa: E402
from custom_components.openthings import onboarding as onb_mod  # noqa: E402
from custom_components.openthings.firmware_images import SETUP_FIRMWARE  # noqa: E402
from custom_components.openthings.onboarding import OpenThingsOnboardingManager  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_locks() -> None:
    """Locks and cleanup tasks belong to one event loop; every test runs its own."""
    ble_mod._BLE_LOCKS.clear()
    ble_mod._TEARDOWNS.clear()


class _StuckStopMat(_FakeMat):
    """Never answers the probe, and switching notifications off waits until it is let go."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pairing = asyncio.Event()  # set once the probe was written and the mat is being waited on
        self.gate = asyncio.Event()

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
        self.pairing.set()

    async def stop_notify(self, uuid: str) -> None:
        await self.gate.wait()
        await super().stop_notify(uuid)


def test_cancel_then_an_immediate_retry_waits_for_the_link_to_come_down(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _StuckStopMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    seen_by_retry: list[bool] = []
    cancels_seen: list[int] = []

    async def _run() -> None:
        first = asyncio.create_task(ble_mod.async_probe_for_onboarding(None, ADDRESS, wait_seconds=0, scan_wifi=False))
        await mat.pairing.wait()
        first.cancel()
        for _ in range(10):
            await asyncio.sleep(0)
        first.cancel()  # the manager cancelling again must not interrupt the cleanup under way
        for _ in range(10):
            await asyncio.sleep(0)
        cancels_seen.append(int(not first.done() and mat.is_connected))

        async def _retry() -> None:
            async with ble_mod._ble_session(ADDRESS):
                seen_by_retry.append(mat.is_connected)

        retry = asyncio.create_task(_retry())
        for _ in range(10):
            await asyncio.sleep(0)
        assert not retry.done(), "the next task does not start while the old link is still up"
        mat.gate.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await retry

    asyncio.run(_run())
    assert cancels_seen == [1], "a second cancel left the link up and the task still cleaning"
    assert seen_by_retry == [False], "the retry got the mat only after the disconnect finished"
    assert mat.stopped and mat.is_connected is False


def test_a_cleanup_that_hangs_is_bounded_and_does_not_hold_the_lock_for_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    mat = _StuckStopMat(*LAYOUT_2)  # its stop_notify never returns
    _connect(monkeypatch, mat)
    monkeypatch.setattr(ble_mod, "TEARDOWN_STOP_NOTIFY_S", 0.05)

    async def _run() -> None:
        first = asyncio.create_task(ble_mod.async_probe_for_onboarding(None, ADDRESS, wait_seconds=0, scan_wifi=False))
        await mat.pairing.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(first, timeout=3)
        async with ble_mod._ble_session(ADDRESS):
            pass

    asyncio.run(_run())
    assert mat.is_connected is False


def test_the_stalled_step_is_named_not_the_cleanup_that_followed() -> None:
    address = "AA:BB:CC:00:00:77"
    ble_mod.trail_note(address, "probe started", reset=True)
    ble_mod.trail_note(address, "turning notifications on")
    ble_mod.trail_note(address, "cancelled, releasing the Bluetooth link", active=False)
    ble_mod.trail_note(address, "gave up after 85 s; last step: turning notifications on", active=False)
    assert ble_mod._last_trail_step(address) == "turning notifications on"
    steps = [s["text"] for s in ble_mod.setup_trail(address)["steps"]]
    assert steps[-1].startswith("gave up"), "the cleanup entries are still shown in the trail"


def test_the_first_attempts_adapter_error_is_not_displaced_by_a_later_missing_advertisement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BleakDBusError(Exception):
        __module__ = "bleak.exc"

    mat = _FakeMat(*LAYOUT_2)
    _connect(monkeypatch, mat)
    calls: list[int] = []

    async def _seen(*_a: Any, **_k: Any) -> tuple[Any, dict[str, Any]]:
        calls.append(1)
        if len(calls) > 1:
            raise TimeoutError("not seen again")
        return SimpleNamespace(name="Sleep 20", address=ADDRESS), {"source": "AA:BB:CC:00:00:99", "rssi": -54}

    async def _refused(*_a: Any, **_k: Any) -> Any:
        raise BleakDBusError("[org.bluez.Error.Failed] br-connection-canceled")

    monkeypatch.setattr(ble_mod, "_wait_for_ble_device", _seen)
    monkeypatch.setattr(ble_mod, "establish_connection", _refused)
    with pytest.raises(BleakDBusError):
        asyncio.run(ble_mod._connect_and_auth(None, ADDRESS, allow_noauth=True))
    assert len(calls) >= 2, "a second attempt really waited for another advertisement"


def test_the_package_and_bluez_versions_are_read_in_one_blocking_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ble_mod, "bluetooth_stack_versions", lambda: {"bleak": "1"})
    monkeypatch.setattr(ble_mod, "read_bluez_version", lambda: "5.79")
    assert ble_mod.read_bluetooth_versions() == ({"bleak": "1"}, "5.79")


# --- the manager: one deadline, never a second cancel, no firmware download -------------------------


def _manager(tmp_path: Path) -> OpenThingsOnboardingManager:
    async def _executor(fn: Any, *a: Any) -> Any:
        return fn(*a)

    hass: Any = SimpleNamespace(
        data={},
        config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))),
        config_entries=SimpleNamespace(async_entries=lambda _d: []),
        async_add_executor_job=_executor,
        async_create_task=lambda coro: asyncio.ensure_future(coro),
    )
    return OpenThingsOnboardingManager(hass)


def test_the_server_always_answers_a_check_that_will_not_finish(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    mgr = _manager(tmp_path)
    monkeypatch.setattr(onb_mod, "FIRST_CHECK_DEADLINE_S", 0.1)
    monkeypatch.setattr(onb_mod, "PROBE_ANSWER_GRACE_S", 0.1)

    async def _hangs(*_a: Any, **_k: Any) -> dict[str, Any]:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0)  # its own cleanup carries on after the answer
            raise
        return {}

    monkeypatch.setattr(mgr, "_probe_candidate", _hangs)
    started = time.monotonic()
    result = asyncio.run(mgr.async_probe_candidate(ADDRESS))
    assert time.monotonic() - started < 2
    assert result["ok"] is False and result["error_code"] == "ble_stalled"


def test_the_wait_for_an_abandoned_check_comes_out_of_the_same_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mgr = _manager(tmp_path)
    monkeypatch.setattr(onb_mod, "PROBE_ABANDONED_WAIT_S", 0.2)
    got: dict[str, float] = {}
    interrupted: list[int] = []
    stop: list[int] = []

    async def _stubborn() -> None:
        # a check still tearing down: it keeps going when cancelled
        while not stop:
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                interrupted.append(1)

    async def _probe(_addr: str, **kw: Any) -> dict[str, Any]:
        got["deadline_at"] = kw["deadline_at"]
        return {"ok": True}

    monkeypatch.setattr(mgr, "_probe_candidate", _probe)

    async def _run() -> float:
        old = asyncio.ensure_future(_stubborn())
        mgr._probe_tasks[ADDRESS] = old
        await asyncio.sleep(0)
        assert mgr.async_cancel_probe(ADDRESS) is True
        assert mgr.async_cancel_probe(ADDRESS) is True  # again: not delivered a second time
        await asyncio.sleep(0.1)
        click = time.monotonic()
        await mgr.async_probe_candidate(ADDRESS)
        stop.append(1)
        interrupted.append(0)  # marker: everything before it was delivered by the manager
        old.cancel()
        return click

    click = asyncio.run(_run())
    assert interrupted[: interrupted.index(0)] == [1], "the old check was cancelled once, never again while it cleaned up"
    # the deadline counts from the click, not from after the 0.2 s wait for the old check
    assert got["deadline_at"] <= click + onb_mod.FIRST_CHECK_DEADLINE_S + 0.05


def test_the_first_check_and_discovery_never_prepare_firmware(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    mgr = _manager(tmp_path)

    async def _forbidden(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("firmware preparation can download for a minute: not during discovery or the first check")

    monkeypatch.setattr(onb_mod, "async_ensure_firmware", _forbidden)
    monkeypatch.setattr(onb_mod, "discover_ble_mats", lambda *_a, **_k: {"devices": [], "proxies": []})

    async def _probe(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"firmware_version": 6201, "pid": 0, "mac": "", "auth_mode": "noauth"}

    monkeypatch.setattr(onb_mod, "async_probe_for_onboarding", _probe)

    async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
        return await mgr.async_discover_candidates(), await mgr.async_probe_candidate(ADDRESS)

    found, probed = asyncio.run(_run())
    assert found["firmware_ready"] is False and found["firmware"] is None
    assert found["setup_version"] == SETUP_FIRMWARE
    assert probed["ok"] is True and probed["needs_flash"] is True
    assert probed["target_firmware_version"] == SETUP_FIRMWARE and probed["firmware_ready"] is False


# --- which image setup uses -----------------------------------------------------------------------


def _hass(tmp_path: Path) -> Any:
    async def _executor(fn: Any, *a: Any) -> Any:
        return fn(*a)

    return SimpleNamespace(config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))), async_add_executor_job=_executor)


def test_a_mat_set_up_today_is_offered_the_recommended_build_and_a_newer_mat_is_never_reflashed() -> None:
    from custom_components.openthings.firmware_images import RECOMMENDED_FIRMWARE, recipe_versions

    assert {SETUP_FIRMWARE, RECOMMENDED_FIRMWARE} <= set(recipe_versions())
    assert SETUP_FIRMWARE <= RECOMMENDED_FIRMWARE
    assert onb_mod.is_custom_firmware_ready(RECOMMENDED_FIRMWARE, SETUP_FIRMWARE)


def test_a_build_cached_by_another_mats_update_is_never_picked_for_setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / "openthings_firmware"
    folder.mkdir()
    (folder / "wsm02_yow_116.bin").write_bytes(make_container(116))  # what an update of another mat leaves behind
    prepared = make_container(SETUP_FIRMWARE)
    asked: list[int] = []

    async def _ensure(_hass_: Any, version: int) -> tuple[Path, bytes]:
        asked.append(version)
        return folder / f"wsm02_yow_{SETUP_FIRMWARE}.bin", prepared

    monkeypatch.setattr(onb_mod, "async_ensure_firmware", _ensure)
    art, raw = asyncio.run(onb_mod.async_find_local_firmware(_hass(tmp_path), load_bytes=True))
    assert asked == [SETUP_FIRMWARE] and art is not None and art.version == SETUP_FIRMWARE and raw == prepared
    cached, _ = asyncio.run(onb_mod.async_cached_setup_firmware(_hass(tmp_path)))
    assert cached is None, "a different version in the folder is not the setup build"
    custom, _ = asyncio.run(onb_mod.async_find_custom_firmware(_hass(tmp_path)))
    assert custom is None, "and it is not an uploaded image either"


def test_an_uploaded_image_is_offered_only_from_its_own_folder_and_never_replaces_the_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    custom_dir = tmp_path / "openthings_firmware" / "custom"
    onb_mod._save_validated_firmware_sync(custom_dir, make_container(212))
    prepared = make_container(SETUP_FIRMWARE)

    async def _ensure(_hass_: Any, *_a: Any, **_k: Any) -> tuple[Path, bytes]:
        return tmp_path / "x.bin", prepared

    monkeypatch.setattr(onb_mod, "async_ensure_firmware", _ensure)
    custom, raw = asyncio.run(onb_mod.async_find_custom_firmware(_hass(tmp_path), load_bytes=True))
    assert custom is not None and custom.version == 212 and raw == make_container(212)
    default, _ = asyncio.run(onb_mod.async_find_local_firmware(_hass(tmp_path)))
    assert default is not None and default.version == SETUP_FIRMWARE


def test_a_lower_version_uploaded_after_a_higher_one_is_the_file_that_gets_flashed(tmp_path: Path) -> None:
    custom_dir = tmp_path / "openthings_firmware" / "custom"
    onb_mod._save_validated_firmware_sync(custom_dir, make_container(120))
    onb_mod._save_validated_firmware_sync(custom_dir, make_container(110))
    assert sorted(p.name for p in custom_dir.iterdir()) == ["wsm02_yow_110.bin"], "only the last upload stays"
    custom, raw = asyncio.run(onb_mod.async_find_custom_firmware(_hass(tmp_path), load_bytes=True))
    assert custom is not None and custom.version == 110 and raw == make_container(110)
