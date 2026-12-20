"""Access control and cleanup of the setup path: admin-only services, export, websocket, diagnostics, jobs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, Unauthorized

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import custom_components.openthings as init_mod
from custom_components.openthings import onboarding as onb_mod
from custom_components.openthings.const import (
    CONF_DEVICES,
    CONF_KL_SECRET,
    CONF_LAN_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_SECRET,
    DOMAIN,
    MODEL_WSM02,
)
from custom_components.openthings.diagnostics import async_get_config_entry_diagnostics
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.importers.withings_sleep import OpenThingsExportDownloadView
from custom_components.openthings.onboarding import OnboardingSession, OpenThingsOnboardingManager
from custom_components.openthings.websocket_api import ONBOARDING_MANAGER_KEY, ws_onboarding_cancel_probe

ADMIN_SERVICES = (
    "send_command",
    "stage_wifi_ota",
    "flash_ble_firmware",
    "scan_wifi",
    "configure_wifi",
    "configure_owner_target",
    "import_withings_sleep",
)
MAT = "aa:bb:cc:dd:ee:66"


class _Services:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}

    def async_register(self, _domain: str, service: str, handler: Any, *_a: Any, **_k: Any) -> None:
        self.handlers[service] = handler


def _service_hass(tmp_path: Path, hub: Any = None) -> Any:
    users = {
        "admin": SimpleNamespace(is_admin=True),
        "member": SimpleNamespace(is_admin=False),
    }

    async def _get_user(uid: str) -> Any:
        return users.get(uid)

    entry = SimpleNamespace(entry_id="e1", runtime_data=hub)
    hass: Any = SimpleNamespace(
        data={DOMAIN: {"e1": hub}} if hub is not None else {},
        services=_Services(),
        auth=SimpleNamespace(async_get_user=_get_user),
        config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))),
        config_entries=SimpleNamespace(async_entries=lambda _d: [entry] if hub is not None else []),
        async_add_executor_job=lambda fn, *a: asyncio.sleep(0, result=fn(*a)),
    )

    def _run_hass_job(job: Any, call: Any) -> Any:
        return asyncio.ensure_future(job.target(call))

    hass.async_run_hass_job = _run_hass_job
    init_mod._async_register_services(hass)
    return hass


def _call(hass: Any, service: str, user_id: str | None, data: dict[str, Any]) -> None:
    call = SimpleNamespace(context=Context(user_id=user_id), data=data)
    asyncio.run(hass.services.handlers[service](call))


def _hub(tmp_path: Path) -> OpenThingsHub:
    cfg = {CONF_MAC: MAT, CONF_NAME: "Mat", CONF_MODEL: MODEL_WSM02, CONF_SECRET: "s" * 8, CONF_KL_SECRET: "k" * 8}
    return OpenThingsHub(
        None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs", device_configs=[cfg]
    )


@pytest.mark.parametrize("service", ADMIN_SERVICES)
def test_every_mat_and_import_service_refuses_a_non_admin_user(tmp_path: Path, service: str) -> None:
    hass = _service_hass(tmp_path, _hub(tmp_path))
    assert service in hass.services.handlers
    with pytest.raises(Unauthorized):
        _call(hass, service, "member", {"mac": MAT, "address": "AA:BB:CC:00:00:01"})


def test_an_admin_passes_the_gate_and_stage_wifi_ota_needs_a_digest_for_a_named_file(tmp_path: Path) -> None:
    hass = _service_hass(tmp_path, _hub(tmp_path))
    with pytest.raises(HomeAssistantError, match="sha256 is required"):
        _call(hass, "stage_wifi_ota", "admin", {"mac": MAT, "firmware_path": "wsm02_yow_105.bin"})
    # without a file the digest stays optional: the find-local path then fails only for lack of an image
    with pytest.raises(HomeAssistantError, match="[Ff]irmware"):
        _call(hass, "stage_wifi_ota", "admin", {"mac": MAT})


class _Request(dict):
    def __init__(self, hass: Any, user: Any) -> None:
        super().__init__(hass_user=user)
        self.app = {"hass": hass}
        self.query: dict[str, str] = {}


def test_export_download_refuses_a_non_admin_and_an_unknown_user(tmp_path: Path) -> None:
    hass = _service_hass(tmp_path, _hub(tmp_path))
    view = OpenThingsExportDownloadView()
    for user in (SimpleNamespace(is_admin=False), None):
        resp = asyncio.run(view.get(_Request(hass, user)))  # type: ignore[arg-type]
        assert resp.status == 403
        assert b"Administrator" in resp.body


def test_export_download_gives_an_admin_the_file(tmp_path: Path) -> None:
    hass = _service_hass(tmp_path, _hub(tmp_path))
    req = _Request(hass, SimpleNamespace(is_admin=True))
    req.query = {"format": "json"}
    resp = asyncio.run(OpenThingsExportDownloadView().get(req))  # type: ignore[arg-type]
    assert resp.status == 200


def test_export_download_takes_the_async_snapshot_and_packs_it_off_the_loop(tmp_path: Path, monkeypatch: Any) -> None:
    import custom_components.openthings.importers.withings_sleep as imp_mod

    hub = _hub(tmp_path)
    hass = _service_hass(tmp_path, hub)
    seen: dict[str, Any] = {}

    async def snapshot(mac: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        seen["mac"] = mac
        return [{"night_id": "a"}], [{"night_id": "a"}]

    def explode(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the synchronous overview or night copy ran on the event loop")

    hub.async_export_snapshot = snapshot  # type: ignore[method-assign]
    hub.get_sleep_overview = explode  # type: ignore[method-assign]

    def fake_build(*, device_meta: Any, nights_overview: Any, nights_raw: Any, fmt: str) -> tuple[bytes, str, str]:
        seen["packed"] = (nights_overview, nights_raw, fmt)
        return b"x", "application/json", "x.json"

    monkeypatch.setattr(imp_mod, "build_sleep_export", fake_build)
    req = _Request(hass, SimpleNamespace(is_admin=True))
    req.query = {"format": "json"}
    resp = asyncio.run(OpenThingsExportDownloadView().get(req))  # type: ignore[arg-type]
    assert resp.status == 200 and resp.body == b"x"
    assert seen["mac"] == MAT.lower() or seen["mac"] == MAT
    assert seen["packed"] == ([{"night_id": "a"}], [{"night_id": "a"}], "json")


def test_cancel_probe_command_cancels_a_running_check_and_reports_none_otherwise(tmp_path: Path) -> None:
    hass: Any = SimpleNamespace(data={}, config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))))
    mgr = OpenThingsOnboardingManager(hass)
    hass.data[ONBOARDING_MANAGER_KEY] = mgr
    sent: list[Any] = []
    conn: Any = SimpleNamespace(
        user=SimpleNamespace(is_admin=True), send_result=lambda _i, res: sent.append(res), send_error=lambda *a: sent.append(a)
    )
    fn: Any = ws_onboarding_cancel_probe
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__

    async def scenario() -> None:
        task = asyncio.ensure_future(asyncio.Event().wait())
        mgr._probe_tasks["AA:BB:CC:00:00:20"] = task
        await fn(hass, conn, {"id": 1, "ble_address": "aa:bb:cc:00:00:20"})
        await asyncio.sleep(0)
        assert task.cancelled()
        await fn(hass, conn, {"id": 2, "ble_address": "AA:BB:CC:00:00:99"})

    asyncio.run(scenario())
    assert sent == [{"ok": True, "cancelled": True}, {"ok": True, "cancelled": False}]


def test_cancel_probe_command_is_admin_only() -> None:
    conn: Any = SimpleNamespace(user=SimpleNamespace(is_admin=False))
    hass: Any = SimpleNamespace(data={})
    with pytest.raises(Unauthorized):
        asyncio.run(ws_onboarding_cancel_probe(hass, conn, {"id": 1, "ble_address": "x"}))


def test_websocket_debug_log_hides_mat_keys() -> None:
    from homeassistant.components.websocket_api import connection as ws_connection

    from custom_components.openthings.websocket_api import _redact_keys_in_ws_debug_log

    _redact_keys_in_ws_debug_log()
    assert {"secret", "kl_secret"} <= set(ws_connection.REDACT_KEYS)
    from homeassistant.helpers.redact import async_redact_data

    shown = async_redact_data({"kl_secret": "k" * 32, "secret": "s" * 16, "ssid": "x"}, ws_connection.REDACT_KEYS)
    assert "k" * 32 not in json.dumps(shown) and "s" * 16 not in json.dumps(shown)


def test_diagnostics_never_holds_the_firmware_download_address_or_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)
    monkeypatch.setattr(
        hub,
        "get_wifi_ota_status",
        lambda _mac: {"state": "staged", "url": "https://192.0.2.10/ota/abc", "token": "tok-123456", "version": 105},
    )
    entry: Any = SimpleNamespace(
        entry_id="e1", title="OpenThings", data={CONF_LAN_HOST: "127.0.0.1"}, options={CONF_DEVICES: []}, runtime_data=hub
    )
    hass: Any = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_entries=lambda _d: [entry]))
    diag = asyncio.run(async_get_config_entry_diagnostics(hass, entry))
    ota = diag["devices"][0]["wifi_ota"]
    assert ota == {"state": "staged", "version": 105}
    dumped = json.dumps(diag)
    assert "tok-123456" not in dumped and "/ota/abc" not in dumped


def test_two_builds_of_the_same_image_at_once_never_leave_a_torn_file(tmp_path: Path) -> None:
    from custom_components.openthings.firmware_images import _write

    target = tmp_path / "fw" / "wsm02_yow_105.bin"
    a, b = b"A" * 200_000, b"B" * 200_000
    start = threading.Barrier(6)
    errors: list[BaseException] = []

    def worker(data: bytes) -> None:
        try:
            start.wait()
            for _ in range(20):
                _write(target, data)
                assert target.read_bytes() in (a, b)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(a if i % 2 else b,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert target.read_bytes() in (a, b)
    assert [p.name for p in target.parent.iterdir()] == [target.name], "no temp file is left behind"


# --- a real cancel of a running setup -------------------------------------------------------------


class _FakeBus:
    def async_fire(self, *_a: Any) -> None:
        return None


def _manager(tmp_path: Path, hub: Any) -> OpenThingsOnboardingManager:
    entry = SimpleNamespace(entry_id="e1", options={CONF_DEVICES: []}, runtime_data=hub)
    hass: Any = SimpleNamespace(
        data={},
        bus=_FakeBus(),
        config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))),
        config_entries=SimpleNamespace(async_entries=lambda _d: [entry]),
    )
    hass.async_add_executor_job = lambda fn, *a: asyncio.sleep(0, result=fn(*a))
    hass.async_create_task = lambda coro: asyncio.ensure_future(coro)
    return OpenThingsOnboardingManager(hass)


def test_cancelling_a_running_setup_stops_the_real_job_and_frees_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _hub(tmp_path)
    mgr = _manager(tmp_path, hub)
    entered = asyncio.Event
    state: dict[str, Any] = {"released": False}

    async def hanging_probe(_h: Any, _addr: str, **_k: Any) -> dict[str, Any]:
        state["entered"].set()
        try:
            await asyncio.Event().wait()
        finally:
            state["released"] = True  # the Bluetooth link is dropped in the probe's own finally
        return {}

    monkeypatch.setattr(onb_mod, "async_probe_for_onboarding", hanging_probe)

    async def scenario() -> OnboardingSession:
        state["entered"] = entered()
        await mgr.async_start_job({"ble_address": "AA:BB:CC:00:00:31", "name": "Guest", "ssid": "Home", "password": "pw-secret"})
        sess = mgr.get_session("AA:BB:CC:00:00:31")
        assert sess is not None and sess.task is not None
        await asyncio.wait_for(state["entered"].wait(), 5)
        await mgr.async_cancel_job("AA:BB:CC:00:00:31")
        assert sess.task.done()
        return sess

    sess = asyncio.run(scenario())
    assert state["released"] is True
    assert sess.stage == "cancelled"
    assert sess.error_code != "unexpected_error"


def test_home_assistant_stopping_cancels_the_setup_and_the_first_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = _manager(tmp_path, _hub(tmp_path))
    state = {"cancelled": 0}

    async def hang(_h: Any, _addr: str, **_k: Any) -> dict[str, Any]:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            state["cancelled"] += 1
            raise
        return {}

    monkeypatch.setattr(onb_mod, "async_probe_for_onboarding", hang)

    async def scenario() -> None:
        await mgr.async_start_job({"ble_address": "AA:BB:CC:00:00:31", "name": "Guest", "ssid": "Home", "password": "x"})
        probe = asyncio.ensure_future(mgr.async_probe_candidate("AA:BB:CC:00:00:32"))
        await asyncio.sleep(0.1)
        await mgr.async_shutdown()
        res = await probe
        assert res["error_code"] == "cancelled"

    asyncio.run(scenario())
    assert state["cancelled"] == 2


def test_the_reload_wait_ends_when_the_new_hub_holds_the_mat_and_stops_on_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_hub = _hub(tmp_path)
    mgr = _manager(tmp_path, old_hub)
    monkeypatch.setattr(onb_mod, "RELOAD_POLL_S", 0.01)
    new_hub = SimpleNamespace(devices={"00:11:22:33:44:55": object()})
    entry = mgr.hass.config_entries.async_entries(DOMAIN)[0]

    async def scenario() -> None:
        waiter = asyncio.ensure_future(mgr._wait_for_reload(old_hub, "00:11:22:33:44:55", True))
        await asyncio.sleep(0.05)
        assert not waiter.done(), "the old hub is still the one in place"
        entry.runtime_data = new_hub
        await asyncio.wait_for(waiter, 2)

        entry.runtime_data = old_hub
        waiter = asyncio.ensure_future(mgr._wait_for_reload(old_hub, "00:11:22:33:44:55", True))
        await asyncio.sleep(0.05)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

    asyncio.run(scenario())
