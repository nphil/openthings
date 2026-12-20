"""Security, robustness, performance, config flow, and diagnostics tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import struct
import sys
import time
from types import SimpleNamespace
from typing import Any

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fwimage import make_container  # noqa: E402

from homeassistant.exceptions import ConfigEntryNotReady

from custom_components.openthings import (
    _safe_resolve_allowed_file,
    async_remove_config_entry_device,
    async_setup_entry,
)
import custom_components.openthings as init_mod
from custom_components.openthings.config_flow import OpenThingsConfigFlow, OpenThingsOptionsFlow
from custom_components.openthings.const import (
    BED_SIDE_LEFT,
    BED_SIDE_RIGHT,
    CONF_BED_ID,
    CONF_BED_NAME,
    CONF_BED_SIDE,
    CONF_DEVICES,
    CONF_ENABLE_HTTP,
    CONF_HTTP_PORT,
    CONF_KL_SECRET,
    CONF_LAN_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_PERSON_ENTITY_ID,
    CONF_SECRET,
    CONF_TLS_PORT,
    CONF_USER_NAME,
    DOMAIN,
    MODEL_WSM02,
)
from custom_components.openthings.diagnostics import async_get_config_entry_diagnostics
from custom_components.openthings.hub import WIFI_OTA_TTL_S, OpenThingsHub
from tests.fwimage import make_container
from custom_components.openthings.onboarding import (
    MAX_FIRMWARE_UPLOAD_BYTES,
    OpenThingsFirmwareUploadView,
    OpenThingsOnboardingManager,
)
from custom_components.openthings.websocket_api import (
    ONBOARDING_MANAGER_KEY,
    ws_remove_withings_entry,
    ws_set_hardware_setting,
)


def test_config_flow_setup_single_instance_ports_and_reconfigure(monkeypatch: Any) -> None:
    import custom_components.openthings.config_flow as cf_mod

    async def _fake_ip(_h: Any) -> str:
        return "192.0.2.10"

    monkeypatch.setattr(cf_mod, "_detect_lan_host", _fake_ip)

    flow = OpenThingsConfigFlow()
    flow.hass = SimpleNamespace()  # type: ignore[assignment]
    entries_holder: list[Any] = []
    flow._async_current_entries = lambda: entries_holder  # type: ignore[assignment]

    # Port conflict rejected
    res_bad = asyncio.run(
        flow.async_step_user(
            {
                CONF_LAN_HOST: "192.0.2.10",
                CONF_TLS_PORT: 8445,
                CONF_HTTP_PORT: 8445,
                CONF_ENABLE_HTTP: True,
            }
        )
    )
    assert res_bad["type"] == "form"
    assert res_bad["errors"]["base"] == "port_conflict"

    # Valid entry creation
    res_ok = asyncio.run(
        flow.async_step_user(
            {
                CONF_LAN_HOST: "192.0.2.10",
                CONF_TLS_PORT: 8445,
                CONF_HTTP_PORT: 8085,
                CONF_ENABLE_HTTP: True,
            }
        )
    )
    assert res_ok["type"] == "create_entry"
    assert res_ok["data"][CONF_LAN_HOST] == "192.0.2.10"

    # Second instance aborted
    entries_holder.append(SimpleNamespace(entry_id="e1"))
    res_dup = asyncio.run(flow.async_step_user())
    assert res_dup["type"] == "abort"
    assert res_dup["reason"] == "single_instance_allowed"

    # Reconfigure updates & reloads cleanly
    reconf_entry = SimpleNamespace(
        entry_id="e1",
        data={
            CONF_LAN_HOST: "192.0.2.10",
            CONF_TLS_PORT: 8445,
            CONF_HTTP_PORT: 8085,
            CONF_ENABLE_HTTP: True,
        },
    )
    reconf_updates: list[dict[str, Any]] = []
    flow._get_reconfigure_entry = lambda: reconf_entry  # type: ignore[assignment]
    flow.async_update_reload_and_abort = lambda entry, *, data_updates: (  # type: ignore[assignment]
        reconf_updates.append(dict(data_updates))
        or {"type": "abort", "reason": "reconfigure_successful"}
    )
    res_rec = asyncio.run(
        flow.async_step_reconfigure(
            {
                CONF_LAN_HOST: "openthings.local",
                CONF_TLS_PORT: 8446,
                CONF_HTTP_PORT: 8086,
                CONF_ENABLE_HTTP: False,
            }
        )
    )
    assert res_rec["reason"] == "reconfigure_successful"
    assert reconf_updates[0][CONF_TLS_PORT] == 8446
    assert reconf_updates[0][CONF_ENABLE_HTTP] is False

    # OptionsFlow add + remove device
    opt_entry = SimpleNamespace(
        entry_id="e1",
        data=reconf_entry.data,
        options={CONF_DEVICES: []},
    )

    class _FakeOptFlow(OpenThingsOptionsFlow):
        @property
        def config_entry(self) -> Any:
            return opt_entry

    opt = _FakeOptFlow()
    st_alex = SimpleNamespace(
        entity_id="person.alex",
        state="home",
        attributes={"friendly_name": "Alex"},
    )
    opt.hass = SimpleNamespace(  # type: ignore[assignment]
        states=SimpleNamespace(get=lambda eid: st_alex if eid == "person.alex" else None)
    )
    add_form = asyncio.run(opt.async_step_add_device(None))
    assert add_form["type"] == "form"
    assert any(getattr(k, "schema", None) == CONF_PERSON_ENTITY_ID for k in add_form["data_schema"].schema)

    add_res = asyncio.run(
        opt.async_step_add_device(
            {
                CONF_NAME: "Bedroom Mat",
                CONF_MAC: "aa:bb:cc:dd:ee:11",
                CONF_MODEL: str(MODEL_WSM02),
                CONF_SECRET: "sec1",
                CONF_PERSON_ENTITY_ID: "person.alex",
                CONF_BED_NAME: "Master Bed",
                CONF_BED_SIDE: BED_SIDE_LEFT,
            }
        )
    )
    assert add_res["type"] == "create_entry"
    assert len(add_res["data"][CONF_DEVICES]) == 1
    assert add_res["data"][CONF_DEVICES][0][CONF_PERSON_ENTITY_ID] == "person.alex"
    assert add_res["data"][CONF_DEVICES][0][CONF_USER_NAME] == "Alex"

    opt_entry.options = dict(add_res["data"])
    opt._selected_mac = "aa:bb:cc:dd:ee:11"
    edit_form = asyncio.run(opt.async_step_edit_device(None))
    assert edit_form["type"] == "form"
    person_key = next(
        k for k in edit_form["data_schema"].schema if getattr(k, "schema", None) == CONF_PERSON_ENTITY_ID
    )
    assert person_key.description == {"suggested_value": "person.alex"}

    cleared_res = asyncio.run(
        opt.async_step_edit_device(
            {
                CONF_NAME: "Bedroom Mat",
                CONF_USER_NAME: "User",
                CONF_BED_NAME: "Master Bed",
                CONF_BED_SIDE: BED_SIDE_LEFT,
            }
        )
    )
    assert cleared_res["data"][CONF_DEVICES][0][CONF_PERSON_ENTITY_ID] == ""

    opt_entry.options = dict(cleared_res["data"])
    rm_res = asyncio.run(opt.async_step_edit_device({"remove": True}))
    assert rm_res["type"] == "create_entry"
    assert rm_res["data"][CONF_DEVICES] == []


def test_init_port_bind_not_ready_device_removal_and_path_traversal(tmp_path: Path, monkeypatch: Any) -> None:
    fw_dir = tmp_path / "openthings_firmware"
    fw_dir.mkdir()
    good_file = fw_dir / "wsm02_yow_103.bin"
    good_file.write_bytes(b"WSM2")
    outside_file = tmp_path / "outside.bin"
    outside_file.write_bytes(b"SECRET")

    fake_hass: Any = SimpleNamespace(config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))))
    assert _safe_resolve_allowed_file(fake_hass, str(good_file), roots=[fw_dir]) == good_file.resolve()
    assert _safe_resolve_allowed_file(fake_hass, str(outside_file), roots=[fw_dir]) is None
    assert _safe_resolve_allowed_file(fake_hass, f"{fw_dir}/../outside.bin", roots=[fw_dir]) is None

    # ConfigEntryNotReady raised when OpenThingsHub.async_start raises OSError
    class _BindFailHub:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        async def async_load_storage(self) -> None:
            return None

        async def async_start(self) -> None:
            raise OSError("Address already in use")

    async def _noop_async(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(init_mod, "OpenThingsHub", _BindFailHub)
    monkeypatch.setattr(init_mod, "_async_register_domain_components", _noop_async)
    fake_entry: Any = SimpleNamespace(
        entry_id="e_fail",
        data={CONF_LAN_HOST: "127.0.0.1", CONF_TLS_PORT: 8445, CONF_HTTP_PORT: 8085, CONF_ENABLE_HTTP: True},
        options={CONF_DEVICES: []},
        runtime_data=None,
    )
    fake_hass.data = {}
    try:
        asyncio.run(async_setup_entry(fake_hass, fake_entry))
        raise AssertionError("Expected ConfigEntryNotReady")
    except ConfigEntryNotReady:
        pass
    # A hub that did not start is not published to services, the wizard or the cards.
    assert fake_entry.runtime_data is None
    assert "e_fail" not in fake_hass.data.get(DOMAIN, {})

    # Shared bed removal blocked while 2 mats active; individual device removal cleans options
    dev_a = {
        CONF_MAC: "aa:bb:cc:dd:ee:10",
        CONF_NAME: "Left Mat",
        CONF_MODEL: MODEL_WSM02,
        CONF_BED_ID: "master_bed",
        CONF_BED_NAME: "Master Bed",
        CONF_BED_SIDE: BED_SIDE_LEFT,
    }
    dev_b = {
        CONF_MAC: "aa:bb:cc:dd:ee:20",
        CONF_NAME: "Right Mat",
        CONF_MODEL: MODEL_WSM02,
        CONF_BED_ID: "master_bed",
        CONF_BED_NAME: "Master Bed",
        CONF_BED_SIDE: BED_SIDE_RIGHT,
    }
    hub = OpenThingsHub(None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs", device_configs=[dev_a, dev_b])
    upd_calls: list[dict[str, Any]] = []
    hass_rm: Any = SimpleNamespace(
        config_entries=SimpleNamespace(async_update_entry=lambda _e, *, options: upd_calls.append(options))
    )
    entry_rm: Any = SimpleNamespace(entry_id="e1", runtime_data=hub, options={CONF_DEVICES: [dev_a, dev_b]})

    bed_dev_entry: Any = SimpleNamespace(identifiers={(DOMAIN, "bed_master_bed")})
    assert asyncio.run(async_remove_config_entry_device(hass_rm, entry_rm, bed_dev_entry)) is False

    single_dev_entry: Any = SimpleNamespace(identifiers={(DOMAIN, "aa:bb:cc:dd:ee:20")})
    assert asyncio.run(async_remove_config_entry_device(hass_rm, entry_rm, single_dev_entry)) is True
    assert len(upd_calls) == 1
    assert [d[CONF_MAC] for d in upd_calls[0][CONF_DEVICES]] == ["aa:bb:cc:dd:ee:10"]


def test_diagnostics_redacts_secrets_and_lists_onboarding_jobs(tmp_path: Path) -> None:
    dev_cfg = {
        CONF_MAC: "aa:bb:cc:dd:ee:66",
        CONF_NAME: "Sleep Mat",
        CONF_MODEL: MODEL_WSM02,
        CONF_SECRET: "super_secret_device_key",
        CONF_KL_SECRET: "super_secret_kl_key",
    }
    hub = OpenThingsHub(None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs", device_configs=[dev_cfg])
    entry: Any = SimpleNamespace(
        entry_id="e1",
        title="OpenThings",
        data={CONF_LAN_HOST: "127.0.0.1"},
        options={CONF_DEVICES: [dev_cfg]},
        runtime_data=hub,
    )
    hass: Any = SimpleNamespace(
        data={},
        config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))),
        bus=SimpleNamespace(async_fire=lambda *_a: None),
        config_entries=SimpleNamespace(async_entries=lambda _d: [entry]),
    )
    mgr = OpenThingsOnboardingManager(hass)
    mgr.sessions["00:24:E4:AA:BB:21"] = SimpleNamespace(
        to_public_dict=lambda: {"ble_address": "00:24:E4:AA:BB:21", "stage": "flashing"}
    )  # type: ignore[assignment]
    hass.data[ONBOARDING_MANAGER_KEY] = mgr

    diag = asyncio.run(async_get_config_entry_diagnostics(hass, entry))
    dumped = json.dumps(diag)
    assert "super_secret_device_key" not in dumped
    assert "super_secret_kl_key" not in dumped
    assert diag["onboarding_jobs"] == [{"ble_address": "00:24:E4:AA:BB:21", "stage": "flashing"}]
    assert diag["devices"][0]["has_secret"] is True


def test_firmware_upload_view_auth_size_magic_and_atomic_save(tmp_path: Path) -> None:
    hass: Any = SimpleNamespace(
        config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))),
        async_add_executor_job=lambda fn, *a: asyncio.sleep(0, result=fn(*a)),
    )
    view = OpenThingsFirmwareUploadView()

    class _MockPart:
        def __init__(self, name: str, payload: bytes) -> None:
            self.name = name
            self._payload = payload
            self._offset = 0

        async def read_chunk(self, size: int = 65536) -> bytes:
            if self._offset >= len(self._payload):
                return b""
            chunk = self._payload[self._offset : self._offset + size]
            self._offset += size
            return chunk

        async def release(self) -> None:
            return None

    class _MockReader:
        def __init__(self, parts: list[_MockPart]) -> None:
            self._parts = iter(parts)

        async def next(self) -> _MockPart | None:
            return next(self._parts, None)

    class _Req:
        def __init__(self, is_admin: bool, parts: list[_MockPart]) -> None:
            self.app = {"hass": hass}
            self._is_admin = is_admin
            self._parts = parts

        def get(self, k: str) -> Any:
            if k == "hass_user":
                return SimpleNamespace(is_admin=self._is_admin)
            return None

        async def multipart(self) -> _MockReader:
            return _MockReader(self._parts)

    # 1. Non-admin forbidden
    r403 = asyncio.run(view.post(_Req(False, [])))  # type: ignore[arg-type]
    assert r403.status == 403

    # 2. Bad header rejected
    r400 = asyncio.run(view.post(_Req(True, [_MockPart("file", b"NOPE" + b"\x00" * 5000)])))  # type: ignore[arg-type]
    assert r400.status == 400

    # 3. Oversized rejected
    r413 = asyncio.run(
        view.post(_Req(True, [_MockPart("file", b"WSM2" + b"\x00" * (MAX_FIRMWARE_UPLOAD_BYTES + 16))]))  # type: ignore[arg-type]
    )
    assert r413.status == 413

    # 4. A real container is saved atomically, in the folder for the administrator's own images
    raw = make_container(103)
    r200 = asyncio.run(view.post(_Req(True, [_MockPart("file", raw)])))  # type: ignore[arg-type]
    assert r200.status == 200
    body = json.loads(r200.text)
    assert body["ok"] is True
    assert body["version"] == 103
    assert body["sha256"] == hashlib.sha256(raw).hexdigest()
    saved = tmp_path / "openthings_firmware" / "custom" / "wsm02_yow_103.bin"
    assert saved.read_bytes() == raw
    assert not (tmp_path / "openthings_firmware" / "wsm02_yow_103.bin").exists(), "builds OpenThings made live one level up"

    # 5. A file that only looks like an image (right first words, the rest zeros) is refused
    fake = bytearray(8192)
    struct.pack_into("<I", fake, 0, len(fake))
    struct.pack_into("<I", fake, 8, 105)
    r_fake = asyncio.run(view.post(_Req(True, [_MockPart("file", bytes(fake))])))  # type: ignore[arg-type]
    assert r_fake.status == 400 and not (tmp_path / "openthings_firmware" / "custom" / "wsm02_yow_105.bin").exists()

    # 6. A damaged copy, and the vendor's own image number, are refused
    damaged = bytearray(make_container(105))
    damaged[0x100] ^= 0xFF
    assert asyncio.run(view.post(_Req(True, [_MockPart("file", bytes(damaged))]))).status == 400  # type: ignore[arg-type]
    assert asyncio.run(view.post(_Req(True, [_MockPart("file", make_container(6201))]))).status == 400  # type: ignore[arg-type]


def test_ws_set_hardware_setting_and_ota_security(tmp_path: Path) -> None:
    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        enable_http=True,
        certs_dir=tmp_path / "certs",
        device_configs=[{"mac": "aa:bb:cc:dd:ee:66", "name": "Mat", "model": MODEL_WSM02, "secret": "s"}],
    )
    # _storage_loaded prevents redundant Store.async_load reads
    load_calls = 0

    class _CountStore:
        async def async_load(self) -> Any:
            nonlocal load_calls
            load_calls += 1
            return None

        async def async_save(self, _d: Any) -> None:
            return None

        def async_delay_save(self, *_a: Any) -> None:
            return None

    hub._store = _CountStore()
    asyncio.run(hub.async_load_storage())
    asyncio.run(hub.async_load_storage())
    assert load_calls == 1

    # WS hardware setting update
    entry: Any = SimpleNamespace(entry_id="e1", runtime_data=hub)
    hass_ws: Any = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda d: [entry] if d == DOMAIN else [])
    )
    sent: list[tuple[str, Any]] = []
    conn: Any = SimpleNamespace(
        user=SimpleNamespace(is_admin=True),
        send_result=lambda _id, res: sent.append(("result", res)),
        send_error=lambda _id, code, _m: sent.append(("error", code)),
    )
    ws_fn: Any = ws_set_hardware_setting
    while hasattr(ws_fn, "__wrapped__"):
        ws_fn = ws_fn.__wrapped__
    asyncio.run(
        ws_fn(
            hass_ws,
            conn,
            {"id": 1, "type": f"{DOMAIN}/set_hardware_setting", "mac": "aa:bb:cc:dd:ee:66", "setting": "sensitive_presence", "value": True},
        )
    )
    assert sent[-1][0] == "result"
    assert hub.devices["aa:bb:cc:dd:ee:66"].hardware_settings["sensitive_presence"] is True

    # Malformed & expired Wi-Fi OTA tokens return 404, valid returns nosniff
    async def _check_ota() -> None:
        image = make_container(104, 8192)
        await hub.async_start()
        try:
            staged = hub.stage_wifi_ota(
                "aa:bb:cc:dd:ee:66", image, expected_sha256=hashlib.sha256(image).hexdigest(), transport="http"
            )
            base = f"http://127.0.0.1:{hub.bound_http_port}"
            async with aiohttp.ClientSession() as s:
                async with s.get(f"{base}/fw/bad_token!!") as r_bad:
                    assert r_bad.status == 404
                async with s.get(f"{base}/fw/{staged['token']}") as r_ok:
                    assert r_ok.status == 200
                    assert r_ok.headers.get("X-Content-Type-Options") == "nosniff"
                # Force TTL expiry of a transfer that has gone quiet (one just served would be finished)
                hub._wifi_ota["aa:bb:cc:dd:ee:66"]["staged_at"] = time.time() - (WIFI_OTA_TTL_S + 10)
                hub._wifi_ota["aa:bb:cc:dd:ee:66"]["last_served_mono"] = time.monotonic() - 3600
                async with s.get(f"{base}/fw/{staged['token']}") as r_exp:
                    assert r_exp.status == 404
        finally:
            await hub.async_stop()

    asyncio.run(_check_ota())


def test_ws_remove_withings_entry_guards_and_clears_stats(monkeypatch: Any) -> None:
    import custom_components.openthings.websocket_api as ws_mod
    import homeassistant.components.recorder as rec_mod

    removed: list[str] = []
    cleared_calls: list[list[str]] = []

    w_entry = SimpleNamespace(entry_id="w1", domain="withings", title="Alex Withings")
    other_entry = SimpleNamespace(entry_id="e1", domain=DOMAIN, title="OpenThings")
    entry_map = {"w1": w_entry, "e1": other_entry}

    async def _async_remove(eid: str) -> None:
        removed.append(eid)

    fake_ent_reg = SimpleNamespace(
        entities={
            "s1": SimpleNamespace(
                entity_id="sensor.withings_sleep_score",
                config_entry_id="w1",
                platform="withings",
                domain="sensor",
            ),
            "b1": SimpleNamespace(
                entity_id="binary_sensor.withings_in_bed",
                config_entry_id="w1",
                platform="withings",
                domain="binary_sensor",
            ),
            "other": SimpleNamespace(
                entity_id="sensor.other_temp",
                config_entry_id="e1",
                platform=DOMAIN,
                domain="sensor",
            ),
        }
    )

    class _FakeRec:
        async def async_clear_statistics(self, stat_ids: list[str]) -> None:
            cleared_calls.append(list(stat_ids))

    monkeypatch.setattr(ws_mod.er, "async_get", lambda _h: fake_ent_reg)
    monkeypatch.setattr(rec_mod, "get_instance", lambda _h: _FakeRec())

    hass_ws: Any = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_entry=lambda eid: entry_map.get(eid),
            async_remove=_async_remove,
        )
    )
    sent: list[tuple[str, Any]] = []
    conn: Any = SimpleNamespace(
        user=SimpleNamespace(is_admin=True),
        send_result=lambda _id, res: sent.append(("result", res)),
        send_error=lambda _id, code, _m: sent.append(("error", code)),
    )
    ws_fn: Any = ws_remove_withings_entry
    while hasattr(ws_fn, "__wrapped__"):
        ws_fn = ws_fn.__wrapped__

    # Missing entry -> not_found
    asyncio.run(ws_fn(hass_ws, conn, {"id": 1, "type": f"{DOMAIN}/remove_withings_entry", "entry_id": "missing", "clear_orphaned_statistics": True}))
    assert sent[-1] == ("error", "not_found")

    # Non-withings entry -> invalid_domain
    asyncio.run(ws_fn(hass_ws, conn, {"id": 2, "type": f"{DOMAIN}/remove_withings_entry", "entry_id": "e1", "clear_orphaned_statistics": True}))
    assert sent[-1] == ("error", "invalid_domain")
    assert removed == []

    # Valid withings entry -> removed & statistics cleared
    asyncio.run(ws_fn(hass_ws, conn, {"id": 3, "type": f"{DOMAIN}/remove_withings_entry", "entry_id": "w1", "clear_orphaned_statistics": True}))
    assert sent[-1][0] == "result"
    assert sent[-1][1] == {
        "ok": True,
        "removed_entry_id": "w1",
        "removed_title": "Alex Withings",
        "cleared_statistics": 1,
    }
    assert removed == ["w1"]
    assert cleared_calls == [["sensor.withings_sleep_score"]]
