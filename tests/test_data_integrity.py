"""Stored-data guarantees at hub level: serialized archive writer, stable snapshots,
recovery from the newest copy, and privacy settings that never come back on by accident."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings import hub as hub_mod
from custom_components.openthings.const import MODEL_WSM02
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.sleep_engine import MinuteSample, NightSession
from custom_components.openthings.storage import RedundantSleepStore

MAC = "aa:bb:cc:dd:ee:66"
T0 = 1_800_000_000


class _FakeHass:
    """Just enough of Home Assistant for the archive writer: a real thread executor."""

    async def async_add_executor_job(self, fn: Any, *args: Any) -> Any:
        return await asyncio.to_thread(fn, *args)


class _MemStore:
    """Stand-in for the HA .storage mirror."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.data = data
        self.saved: list[dict[str, Any]] = []

    async def async_load(self) -> dict[str, Any] | None:
        return self.data

    async def async_save(self, data: dict[str, Any]) -> None:
        self.saved.append(data)
        self.data = data

    def async_delay_save(self, *_a: Any) -> None:
        return None


def _hub(tmp_path: Path, name: str = "certs") -> OpenThingsHub:
    return OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        enable_http=False,
        certs_dir=tmp_path / name,
        device_configs=[{"mac": MAC, "name": "Mat", "model": MODEL_WSM02, "secret": "s", "user_id": 42}],
    )


def _night(nid: str = "n1", *, completed: bool = True, minutes: int = 40, start: int = T0) -> NightSession:
    samples = {start + m * 60: MinuteSample(t=start + m * 60, stage=1 + m % 3, hr=55.0, snoring=0) for m in range(minutes)}
    return NightSession(
        night_id=nid, start_ts=start, end_ts=start + (minutes - 1) * 60,
        in_progress=not completed, completed=completed, samples=samples,
    )


def _with_archive(hub: OpenThingsHub, root: Path) -> RedundantSleepStore:
    store = RedundantSleepStore(root)
    hub._archive_store = store
    hub.hass = _FakeHass()
    return store


@pytest.fixture(autouse=True)
def _no_legacy_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_mod, "Store", None)


def test_overlapping_archive_saves_never_run_together_and_the_last_state_wins(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = _hub(tmp_path)
        store = _with_archive(hub, tmp_path / "arch")
        dev = hub.devices[MAC]
        running = 0
        peak = 0
        saves: list[bool] = []
        guard = threading.Lock()
        real_save = store.save_sync

        def slow_save(payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal running, peak
            with guard:
                running += 1
                peak = max(peak, running)
            time.sleep(0.05)
            saves.append(payload["devices"][MAC]["hardware_settings"]["sensitive_presence"])
            try:
                return real_save(payload)
            finally:
                with guard:
                    running -= 1

        store.save_sync = slow_save  # type: ignore[method-assign]

        async def change_while_saving() -> None:
            await asyncio.sleep(0.02)  # the first save is now writing
            dev.hardware_settings["sensitive_presence"] = True
            await hub._async_save_archive_only()

        await asyncio.gather(*(hub._async_save_archive_only() for _ in range(4)), change_while_saving())

        assert peak == 1, "two saves ran at the same time"
        assert saves == [False, True], "the change made mid-save is written by the next save, once"
        assert store.last_revision == 2
        loaded, src = RedundantSleepStore(tmp_path / "arch").load_sync()
        assert src == "primary"
        assert loaded["devices"][MAC]["hardware_settings"]["sensitive_presence"] is True

    asyncio.run(_run())


def test_the_payload_handed_to_the_writer_is_a_stable_snapshot(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    dev = hub.devices[MAC]
    night = _night()
    night.activity_summary = {"sleep_light": 100, "nested": {"a": 1}}
    night.night_events = {"wakeupcount": 1}
    dev.engine.nights[night.night_id] = night
    dev.scale_state = {"weight": {"kg": 70.0}}
    dev.thermo_state = {"zones": {"left": 21}}
    dev.calibration_profile = {"curve": {"gain": 1.0}}

    payload = hub._build_storage_payload()
    frozen = json.dumps(payload, sort_keys=True)

    # The event loop keeps working on live objects while the executor serializes.
    night.activity_summary["nested"]["a"] = 2
    night.activity_summary["sleep_deep"] = 5
    night.night_events["wakeupcount"] = 9
    dev.scale_state["weight"]["kg"] = 99.0
    dev.thermo_state["zones"]["left"] = 30
    dev.calibration_profile["curve"]["gain"] = 7.0
    dev.hardware_settings["snore_clips"] = True

    assert json.dumps(payload, sort_keys=True) == frozen


def _two_copies(tmp_path: Path, archive_edit: Any, mirror_edit: Any) -> tuple[RedundantSleepStore, _MemStore]:
    """An archive and a mirror that disagree: each is one hub's payload after an edit."""
    hub = _hub(tmp_path, "c1")
    dev = hub.devices[MAC]
    dev.engine.nights["n1"] = _night(completed=False)
    archive_edit(dev)
    store = RedundantSleepStore(tmp_path / "arch")
    store.save_sync(hub._build_storage_payload())
    mirror_edit(dev)
    return store, _MemStore(hub._build_storage_payload(max_nights=30))


def _load(tmp_path: Path, store: RedundantSleepStore, mirror: _MemStore) -> OpenThingsHub:
    hub = _hub(tmp_path, "c2")
    hub._archive_store = RedundantSleepStore(store.root_dir)
    hub._store = mirror
    hub.hass = _FakeHass()
    asyncio.run(hub.async_load_storage())
    return hub


def test_the_newest_setting_wins_between_archive_and_mirror(tmp_path: Path) -> None:
    def archive(dev: Any) -> None:
        dev.hardware_settings["snore_clips"] = True
        dev.hardware_settings_at = 100.0

    def mirror(dev: Any) -> None:  # the owner switched it off afterwards; only the mirror got it
        dev.hardware_settings["snore_clips"] = False
        dev.hardware_settings_at = 200.0

    store, mem = _two_copies(tmp_path, archive, mirror)
    hub = _load(tmp_path, store, mem)
    assert hub.devices[MAC].hardware_settings["snore_clips"] is False
    assert hub.devices[MAC].hardware_settings_at == 200.0
    # The merged result is saved back, so the archive is no longer behind.
    assert RedundantSleepStore(store.root_dir).load_sync()[0]["devices"][MAC]["hardware_settings"]["snore_clips"] is False

    # And the other way round: an older mirror never undoes a newer archive choice.
    store2, mem2 = _two_copies(tmp_path / "b", mirror, archive)
    hub2 = _load(tmp_path / "b", store2, mem2)
    assert hub2.devices[MAC].hardware_settings["snore_clips"] is False
    assert hub2.devices[MAC].hardware_settings_at == 200.0


def test_set_hardware_setting_stamps_the_time_of_the_change() -> None:
    hub = OpenThingsHub(
        None, lan_host="127.0.0.1", tls_port=0, http_port=0, enable_http=False,
        device_configs=[{"mac": MAC, "name": "Mat", "model": MODEL_WSM02, "secret": "s"}],
    )
    dev = hub.devices[MAC]
    assert dev.hardware_settings_at == 0.0
    before = time.time()
    hub.set_hardware_setting(MAC, "sensitive_presence", True)
    stamped = dev.hardware_settings_at
    assert before <= stamped <= time.time()
    hub.set_hardware_setting(MAC, "sensitive_presence", True)  # no change, no new stamp
    assert dev.hardware_settings_at == stamped


def test_a_night_the_mirror_saw_finish_replaces_the_unfinished_archive_copy(tmp_path: Path) -> None:
    def archive(dev: Any) -> None:
        dev.engine.nights["n1"] = _night(completed=False)

    def mirror(dev: Any) -> None:
        dev.engine.nights["n1"] = _night(completed=True)

    store, mem = _two_copies(tmp_path, archive, mirror)
    alone = _load(tmp_path / "alone", store, _MemStore(None))
    assert alone.devices[MAC].engine.nights["n1"].completed is False, "the archive alone has it unfinished"
    hub = _load(tmp_path, store, mem)
    assert hub.devices[MAC].engine.nights["n1"].completed is True


def _consent_on(dev: Any) -> None:
    dev.hardware_settings.update(snore_clips=True, microphone_snoring=True, debug_streams=True)


def test_recovery_from_an_older_copy_switches_audio_settings_off(tmp_path: Path) -> None:
    hub = _hub(tmp_path, "c1")
    dev = hub.devices[MAC]
    dev.engine.nights["n1"] = _night()
    store = RedundantSleepStore(tmp_path / "arch")
    store.save_sync(hub._build_storage_payload())  # revision 1: audio on
    _consent_on(dev)
    store.save_sync(hub._build_storage_payload())
    dev.hardware_settings.update(snore_clips=False, microphone_snoring=False, debug_streams=False)
    store.save_sync(hub._build_storage_payload())  # revision 3: the owner turned everything off
    # Primary and today's snapshot are both lost (the snapshot is overwritten each save, so
    # only the older bak1 is left) and the only valid copy is revision 2: audio still on.
    store.primary_path.write_bytes(b"broken")
    for snap in store.snapshots_dir.glob("*.json.gz"):
        snap.unlink()
    assert RedundantSleepStore(store.root_dir).load_sync()[0]["devices"][MAC]["hardware_settings"]["snore_clips"] is True

    store.primary_path.write_bytes(b"broken")
    hub2 = _load(tmp_path, store, _MemStore(None))
    hw = hub2.devices[MAC].hardware_settings
    assert (hw["snore_clips"], hw["microphone_snoring"], hw["debug_streams"]) == (False, False, False)
    assert hub2.devices[MAC].hardware_settings_at > 0
    # The off state is what is saved now, so the next start does not bring audio back.
    saved = RedundantSleepStore(store.root_dir).load_sync()[0]["devices"][MAC]["hardware_settings"]
    assert saved["snore_clips"] is False and saved["microphone_snoring"] is False


def test_a_normal_start_keeps_the_audio_settings_as_saved(tmp_path: Path) -> None:
    hub = _hub(tmp_path, "c1")
    dev = hub.devices[MAC]
    dev.engine.nights["n1"] = _night()
    _consent_on(dev)
    store = RedundantSleepStore(tmp_path / "arch")
    store.save_sync(hub._build_storage_payload())
    hub2 = _load(tmp_path, store, _MemStore(None))
    hw = hub2.devices[MAC].hardware_settings
    assert (hw["snore_clips"], hw["microphone_snoring"], hw["debug_streams"]) == (True, True, True)
