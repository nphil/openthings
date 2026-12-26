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

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        return asyncio.get_running_loop()

    def async_create_task(self, coro: Any) -> asyncio.Task[Any]:
        return asyncio.get_running_loop().create_task(coro)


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


def test_presence_from_the_mirror_brings_its_own_stay(tmp_path: Path) -> None:
    def archive(dev: Any) -> None:  # last night's stay
        dev.engine.in_bed, dev.engine.last_presence_ts = True, 1_800_000_000
        dev.engine.bed_entry_ts, dev.engine.stay_empty_press = 1_800_000_000, 2900

    def mirror(dev: Any) -> None:  # a newer one, which the archive missed
        dev.engine.in_bed, dev.engine.last_presence_ts = True, 1_800_080_000
        dev.engine.bed_entry_ts, dev.engine.stay_empty_press = 1_800_080_000, 4100

    store, mem = _two_copies(tmp_path, archive, mirror)
    engine = _load(tmp_path, store, mem).devices[MAC].engine
    assert (engine.bed_entry_ts, engine.stay_empty_press) == (1_800_080_000, 4100)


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


def _stale_archive_with_audio_on(tmp_path: Path) -> tuple[RedundantSleepStore, OpenThingsHub]:
    """Revision 1 (audio on) is the only readable copy left; revision 2 (audio off) is lost."""
    hub = _hub(tmp_path, "c1")
    dev = hub.devices[MAC]
    dev.engine.nights["n1"] = _night()
    _consent_on(dev)
    store = RedundantSleepStore(tmp_path / "arch")
    store.save_sync(hub._build_storage_payload())
    old_primary = store.primary_path.read_bytes()
    dev.hardware_settings.update(snore_clips=False, microphone_snoring=False, debug_streams=False)
    store.save_sync(hub._build_storage_payload())
    for snap in store.snapshots_dir.glob("*.json.gz"):
        snap.unlink()
    store.backup_path.write_bytes(old_primary)
    store.primary_path.write_bytes(b"broken")
    return store, hub


def _audio(hub: OpenThingsHub) -> tuple[bool, bool, bool]:
    hw = hub.devices[MAC].hardware_settings
    return hw["snore_clips"], hw["microphone_snoring"], hw["debug_streams"]


def test_an_interrupted_recovery_still_has_audio_off_on_the_next_start(tmp_path: Path) -> None:
    store, _ = _stale_archive_with_audio_on(tmp_path)

    # First start: the repair is interrupted, the sanitized state never reaches the disk.
    first = _hub(tmp_path, "c2")
    first._archive_store = RedundantSleepStore(store.root_dir)
    first._store = _MemStore(None)
    first.hass = _FakeHass()

    def crash(_payload: dict[str, Any]) -> dict[str, Any]:
        raise OSError("power cut")

    first._archive_store.save_sync = crash  # type: ignore[method-assign]
    asyncio.run(first.async_load_storage())
    assert _audio(first) == (False, False, False)
    assert store.primary_path.read_bytes() == b"broken", "the old copy was not published as the primary"

    # Second start: the same stale copy is the winner, and it is still a recovery.
    second = _load(tmp_path, store, _MemStore(None))
    assert _audio(second) == (False, False, False)
    saved = RedundantSleepStore(store.root_dir)
    payload, source = saved.load_sync()
    assert source == "primary" and saved.last_load_ambiguous is False
    assert payload["devices"][MAC]["hardware_settings"]["snore_clips"] is False

    # Third start is a normal one, and nothing switches audio back on by itself.
    third = _load(tmp_path, store, _MemStore(None))
    assert _audio(third) == (False, False, False)


def test_an_unreadable_archive_never_brings_back_audio_from_an_old_mirror(tmp_path: Path) -> None:
    hub = _hub(tmp_path, "c1")
    dev = hub.devices[MAC]
    dev.engine.nights["n1"] = _night()
    _consent_on(dev)
    store = RedundantSleepStore(tmp_path / "arch")
    store.save_sync(hub._build_storage_payload())
    mirror = _MemStore(hub._build_storage_payload(max_nights=30))  # an old mirror: audio on
    for path in (store.primary_path, store.backup_path, *store.snapshots_dir.glob("*.json.gz")):
        if path.exists():
            path.write_bytes(b"broken")

    hub2 = _load(tmp_path, store, mirror)
    assert _audio(hub2) == (False, False, False)
    assert "n1" in hub2.devices[MAC].engine.nights, "the sleep history is still recovered from the mirror"
    # Both copies now say audio is off, and the archive is readable again.
    assert mirror.saved and mirror.data["devices"][MAC]["hardware_settings"]["snore_clips"] is False
    fixed = RedundantSleepStore(store.root_dir)
    payload, source = fixed.load_sync()
    assert source == "primary" and payload["devices"][MAC]["hardware_settings"]["microphone_snoring"] is False


def test_an_unreadable_archive_and_no_mirror_starts_with_audio_off_not_the_default(tmp_path: Path) -> None:
    hub = _hub(tmp_path, "c1")
    store = RedundantSleepStore(tmp_path / "arch")
    store.save_sync(hub._build_storage_payload())
    for path in (store.primary_path, *store.snapshots_dir.glob("*.json.gz")):
        path.write_bytes(b"broken")
    assert hub.devices[MAC].hardware_settings["microphone_snoring"] is True, "the ordinary default is on"

    hub2 = _load(tmp_path, store, _MemStore(None))
    assert _audio(hub2) == (False, False, False)
    assert RedundantSleepStore(store.root_dir).load_sync()[0]["devices"][MAC]["hardware_settings"]["microphone_snoring"] is False


def test_a_new_install_keeps_the_ordinary_defaults(tmp_path: Path) -> None:
    hub = _hub(tmp_path, "c2")
    hub._archive_store = RedundantSleepStore(tmp_path / "arch")
    hub._store = _MemStore(None)
    hub.hass = _FakeHass()
    asyncio.run(hub.async_load_storage())
    assert hub.devices[MAC].hardware_settings["microphone_snoring"] is True


def test_values_stored_before_per_field_times_are_not_overwritten_by_an_older_upload(tmp_path: Path) -> None:
    """Upgrade state: a scale value and one overall time, no ``measured_at`` yet."""
    hub = _hub(tmp_path, "c1")
    payload = hub._build_storage_payload()
    state = payload["devices"][MAC]
    state["scale_state"] = {"weight": 70.0, "fat_ratio": 20.0, "last_weigh_in": T0}
    state["thermo_state"] = {"body_temperature": 36.6, "last_measurement": T0}
    assert "measured_at" not in state["scale_state"]
    mem = _MemStore(payload)

    hub2 = _hub(tmp_path, "c2")
    hub2._store = mem
    hub2.hass = _FakeHass()
    asyncio.run(hub2.async_load_storage())
    dev = hub2.devices[MAC]
    assert dev.scale_state["measured_at"] == {"weight": T0, "fat_ratio": T0}
    assert dev.thermo_state["measured_at"] == {"body_temperature": T0}

    def upload(when: int, kg: float) -> None:
        hub2._ingest_device_measures(
            dev, {"measuregrps": [{"date": when, "measures": [{"type": 1, "value": int(kg * 1000), "unit": -3}]}]}
        )

    upload(T0 - 3600, 80.0)  # the first delayed upload after the upgrade: an older reading
    assert dev.scale_state["weight"] == 70.0 and dev.scale_state["last_weigh_in"] == T0
    upload(T0 + 60, 71.5)
    assert dev.scale_state["weight"] == 71.5 and dev.scale_state["fat_ratio"] == 20.0


def test_a_saved_per_field_time_is_kept_as_it_is() -> None:
    saved = {"weight": 70.0, "fat_ratio": 20.0, "last_weigh_in": T0, "measured_at": {"weight": T0 - 500}}
    restored = hub_mod._restore_measurement_state(saved, hub_mod.SCALE_MEASURE_TYPES, "last_weigh_in")
    assert restored["measured_at"] == {"weight": T0 - 500, "fat_ratio": T0}
    assert saved["measured_at"] == {"weight": T0 - 500}, "the stored copy is not edited"


def test_shutdown_drains_requests_and_writers_before_the_final_save(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = _hub(tmp_path)
        store = _with_archive(hub, tmp_path / "arch")
        hub._store = _MemStore(None)
        dev = hub.devices[MAC]
        events: list[str] = []

        class _Runner:
            async def cleanup(self) -> None:
                events.append("requests-drain-start")
                # A request still being served changes state and asks for a later save.
                dev.hardware_settings["sensitive_presence"] = True
                hub._schedule_save()
                await asyncio.sleep(0.05)
                events.append("requests-drained")

        class _Flush:
            def __init__(self, name: str) -> None:
                self.name = name

            async def async_flush(self) -> None:
                events.append(self.name)

        hub._runner = _Runner()  # type: ignore[assignment]
        hub.rekey = _Flush("rekey")  # type: ignore[assignment]
        hub.wifi_remote = _Flush("wifi")  # type: ignore[assignment]

        running = 0
        peak = 0
        real_save = store.save_sync

        def slow_save(payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            time.sleep(0.05)
            try:
                events.append("write:" + str(payload["devices"][MAC]["hardware_settings"]["sensitive_presence"]))
                return real_save(payload)
            finally:
                running -= 1

        store.save_sync = slow_save  # type: ignore[method-assign]

        # A timer is pending and a writer is already running when the shutdown begins.
        hub._schedule_save()
        timer = hub._archive_save_handle
        assert timer is not None
        hub._archive_task = asyncio.get_running_loop().create_task(hub._async_save_archive_only())
        await asyncio.sleep(0.01)

        await hub.async_stop()

        assert timer.cancelled() and hub._archive_save_handle is None and hub._archive_task is None
        assert peak == 1, "two writers overlapped"
        # The running writer finishes, requests are drained before the final write, and the
        # final write is the last thing that happens.
        assert events.index("write:False") < events.index("write:True")
        assert events.index("requests-drained") < events.index("rekey") < events.index("wifi")
        assert events[-1] == "write:True" and events.count("write:True") == 1
        # Nothing is scheduled any more, so no timer fires after the final save.
        hub._schedule_save()
        assert hub._archive_save_handle is None
        hub._trigger_archive_save_task()
        assert hub._archive_task is None
        await asyncio.sleep(0.1)
        assert store.last_revision == 2
        assert RedundantSleepStore(tmp_path / "arch").load_sync()[0]["devices"][MAC]["hardware_settings"]["sensitive_presence"] is True

    asyncio.run(_run())


def _hub_with_nights(tmp_path: Path, count: int) -> OpenThingsHub:
    hub = _hub(tmp_path)
    hub.hass = _FakeHass()
    eng = hub.devices[MAC].engine
    for i in range(count):
        night = _night(f"n{i:03d}", minutes=60, start=T0 + i * 86400)
        eng.nights[night.night_id] = night
        eng._recompute_night(night)
    eng._bump_rev()
    return hub


def test_export_snapshot_is_built_off_the_loop_and_shares_nothing_with_the_engine(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = _hub_with_nights(tmp_path, 30)
        sync_calls = 0
        real_sync = hub.get_sleep_overview

        def sync_overview(*a: Any, **k: Any) -> Any:
            nonlocal sync_calls
            sync_calls += 1
            return real_sync(*a, **k)

        hub.get_sleep_overview = sync_overview  # type: ignore[method-assign]
        # Other work on the loop must keep running between the copied slices.
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0)
                ticks += 1

        task = asyncio.get_running_loop().create_task(ticker())
        overview, raw = await hub.async_export_snapshot(MAC)
        task.cancel()
        assert len(overview) == 30 and len(raw) == 30
        assert sync_calls == 0, "the synchronous full-history overview ran on the event loop"
        assert ticks >= 30 // 8, "the copy never yielded to the event loop"
        assert raw[0]["start_ts"] > raw[-1]["start_ts"], "newest first"

        eng = hub.devices[MAC].engine
        raw[0]["night_events"]["x"] = 1
        raw[0]["samples_col"].clear()
        assert "x" not in eng.nights[raw[0]["night_id"]].night_events
        assert len(eng.nights[raw[0]["night_id"]].samples) == 60
        eng.nights[raw[1]["night_id"]].samples.clear()
        assert NightSession.from_dict(raw[1]).samples, "later engine changes do not reach the copy"

    asyncio.run(_run())


def test_a_night_that_changes_during_the_export_copy_is_copied_again(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = _hub_with_nights(tmp_path, 12)
        eng = hub.devices[MAC].engine
        newest = eng._ordered_night_ids()[-1]
        real_overview = hub.async_get_sleep_overview
        calls = 0

        async def overview_that_races(mac: str, nights: int = 14, skip: int = 0) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            if calls == 1:  # a late upload adds a minute while the first copy is being finished
                night = eng.nights[newest]
                t = night.end_ts + 60
                night.samples[t] = MinuteSample(t=t, stage=2, hr=56.0)
                night.end_ts = t
                eng._recompute_night(night)
            return await real_overview(mac, nights, skip)

        hub.async_get_sleep_overview = overview_that_races  # type: ignore[method-assign]
        overview, raw = await hub.async_export_snapshot(MAC)
        assert calls == 2
        copied = next(n for n in raw if n["night_id"] == newest)
        assert len(NightSession.from_dict(copied).samples) == 61
        assert any(r["night_id"] == newest for r in overview)

    asyncio.run(_run())
