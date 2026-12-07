"""Tests for guided Sleep Mat onboarding workflows and checkpoint recovery."""

from __future__ import annotations

import asyncio
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings import onboarding as onb_mod
from custom_components.openthings.ble_ota import BleAuthRequiredError
from custom_components.openthings.const import (
    BED_SIDE_LEFT,
    BED_SIDE_RIGHT,
    BED_SIDE_SINGLE,
    CONF_BED_ID,
    CONF_BED_NAME,
    CONF_BED_SIDE,
    CONF_DEVICES,
    CONF_KL_SECRET,
    CONF_MAC,
    CONF_SECRET,
    DOMAIN,
    MODEL_WSM02,
)
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.onboarding import (
    OnboardingSession,
    OpenThingsOnboardingManager,
    classify_onboarding_error,
    is_custom_firmware_ready,
)


class _FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def async_fire(self, event_type: str, data: dict[str, Any]) -> None:
        self.events.append((event_type, data))


class _FakeConfigEntries:
    def __init__(self, entry: Any) -> None:
        self.entry = entry
        self.updated_options: list[dict[str, Any]] = []

    def async_entries(self, domain: str) -> list[Any]:
        return [self.entry] if domain == DOMAIN and self.entry is not None else []

    def async_update_entry(self, entry: Any, *, options: dict[str, Any]) -> None:
        entry.options = dict(options)
        self.updated_options.append(dict(options))
        hub = getattr(entry, "runtime_data", None)
        if hub is not None:
            for dcfg in options.get(CONF_DEVICES, []):
                dev = hub.upsert_device(dcfg)
                dev.last_seen = 9_999_999_999.0


class _FakeHass:
    def __init__(self, cfg_dir: Path, entry: Any) -> None:
        self.config = SimpleNamespace(path=lambda *parts: str(cfg_dir.joinpath(*parts)))
        self.bus = _FakeBus()
        self.data: dict[str, Any] = {}
        self.config_entries = _FakeConfigEntries(entry)
        self._tasks: list[asyncio.Task[Any]] = []

    async def async_add_executor_job(self, func: Any, *args: Any) -> Any:
        return func(*args)

    def async_create_task(self, coro: Any) -> asyncio.Task[Any]:
        t = asyncio.create_task(coro)
        self._tasks.append(t)
        return t


class _FakeDevReg:
    def __init__(self, mapping: dict[str, Any] | None = None) -> None:
        self.mapping = mapping or {}
        self.updated: list[tuple[str, str | None]] = []

    def async_get_device(self, identifiers: set[tuple[str, str]]) -> Any:
        for _dom, ident in identifiers:
            if ident in self.mapping:
                return self.mapping[ident]
        return None

    def async_update_device(self, dev_id: str, area_id: str | None = None) -> None:
        self.updated.append((dev_id, area_id))


def _write_fake_firmware(cfg_dir: Path, version: int = 103) -> Path:
    fw_dir = cfg_dir / "openthings_firmware"
    fw_dir.mkdir(parents=True, exist_ok=True)
    buf = bytearray(4096)
    buf[0:4] = b"WSM2"
    struct.pack_into("<I", buf, 8, version)
    p = fw_dir / "wsm02_yow_103.bin"
    p.write_bytes(bytes(buf))
    return p


def test_discover_candidates_unpacks_dict_and_error_classification(tmp_path: Path) -> None:
    _write_fake_firmware(tmp_path, 103)
    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=8445,
        http_port=8085,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {
                CONF_MAC: "00:24:e4:aa:bb:10",
                "ble_mac": "00:24:E4:AA:BB:11",
                "name": "Partner A Mat",
                "model": MODEL_WSM02,
                CONF_SECRET: "sec_partner",
                CONF_KL_SECRET: "kl_partner",
                CONF_BED_ID: "master_bed",
                CONF_BED_NAME: "Master Bed",
                CONF_BED_SIDE: BED_SIDE_SINGLE,
            }
        ],
    )
    entry = SimpleNamespace(entry_id="e1", options={CONF_DEVICES: []}, runtime_data=hub)
    hass = _FakeHass(tmp_path, entry)
    mgr = OpenThingsOnboardingManager(hass)  # type: ignore[arg-type]

    orig_discover = onb_mod.discover_ble_mats
    onb_mod.discover_ble_mats = lambda _h, _devs=None, *, include_all=False: {  # type: ignore[assignment]
        "devices": [
            {
                "address": "00:24:E4:AA:BB:21",
                "name": "Sleep 20",
                "rssi": -58,
                "source": "bt_adapter_0",
                "proxy_name": "Built-in Bluetooth",
            }
        ],
        "proxies": [{"source": "bt_adapter_0", "name": "Built-in Bluetooth", "healthy": True}],
        "healthy_proxy_count": 1,
        "recommended_source": "bt_adapter_0",
    }
    try:
        res = asyncio.run(mgr.async_discover_candidates())
    finally:
        onb_mod.discover_ble_mats = orig_discover

    assert res["firmware_ready"] is True
    assert len(res["candidates"]) == 1
    assert res["candidates"][0]["ble_address"] == "00:24:E4:AA:BB:21"
    assert res["candidates"][0]["derived_wifi_mac"] == "00:24:e4:aa:bb:20"
    assert res["scanners"][0]["name"] == "Built-in Bluetooth"
    assert len(res["beds"]) == 1

    # Public dict never leaks secrets or passwords
    sec_sess = OnboardingSession(
        ble_address="00:24:E4:AA:BB:21",
        secret="top_secret_hex",
        kl_secret="top_kl_secret",
        password="wifi_password_123",
    )
    pub = sec_sess.to_public_dict()
    assert "secret" not in pub
    assert "kl_secret" not in pub
    assert "password" not in pub

    assert classify_onboarding_error(BleAuthRequiredError("paired"))[0] == "auth_required"
    assert classify_onboarding_error(RuntimeError("wrong password"))[0] == "wifi_failed"
    assert classify_onboarding_error(RuntimeError("SSID not found"))[0] == "ap_not_found"
    assert classify_onboarding_error(asyncio.CancelledError())[0] == "cancelled"
    assert is_custom_firmware_ready(6201, 103) is False
    assert is_custom_firmware_ready(100, 103) is False
    assert is_custom_firmware_ready(103, 103) is True
    assert is_custom_firmware_ready(None, 103) is False


def test_noauth_zero_replug_and_shared_bed_partner_update(tmp_path: Path) -> None:
    _write_fake_firmware(tmp_path, 103)
    partner_cfg = {
        CONF_MAC: "00:24:e4:aa:bb:10",
        "name": "Partner A Mat",
        "model": MODEL_WSM02,
        CONF_SECRET: "partner_hw_secret_keep",
        CONF_KL_SECRET: "partner_kl_secret_keep",
        CONF_BED_ID: "master_bed",
        CONF_BED_NAME: "Master Bed",
        CONF_BED_SIDE: BED_SIDE_SINGLE,
    }
    hub = OpenThingsHub(
        None,
        lan_host="192.0.2.10",
        tls_port=8445,
        http_port=8085,
        certs_dir=tmp_path / "certs",
        device_configs=[partner_cfg],
    )
    entry = SimpleNamespace(
        entry_id="e1",
        options={CONF_DEVICES: [dict(partner_cfg)]},
        runtime_data=hub,
    )
    hass = _FakeHass(tmp_path, entry)
    mgr = OpenThingsOnboardingManager(hass)  # type: ignore[arg-type]

    probe_calls: list[dict[str, Any]] = []
    flash_calls: list[dict[str, Any]] = []
    prov_calls: list[dict[str, Any]] = []

    async def _fake_probe(_h: Any, _addr: str, **kw: Any) -> dict[str, Any]:
        probe_calls.append(kw)
        if len(probe_calls) == 1:
            return {
                "ok": True,
                "mac": "00:24:e4:aa:bb:20",
                "firmware_version": 6201,  # stock 4-digit build must trigger v103 flash
                "bootloader_version": 6,
                "secret": "extracted_factory_secret",
                "auth_mode": "noauth",
                "source": "bt0",
                "rssi": -55,
            }
        return {
            "ok": True,
            "mac": "00:24:e4:aa:bb:20",
            "firmware_version": 103,
            "bootloader_version": 6,
            "secret": "extracted_factory_secret",
            "auth_mode": "noauth",
            "source": "bt0",
            "rssi": -54,
        }

    async def _fake_flash(_h: Any, addr: str, kl: str, img: bytes, **kw: Any) -> dict[str, Any]:
        flash_calls.append({"addr": addr, "kl": kl, "size": len(img), **kw})
        if kw.get("progress_cb"):
            kw["progress_cb"](len(img), len(img), 10, 10)
        return {"ok": True}

    async def _fake_prov(_h: Any, addr: str, **kw: Any) -> dict[str, Any]:
        prov_calls.append({"addr": addr, **kw})
        return {"ok": True, "saved": True, "status": 0}

    fake_dr = _FakeDevReg(
        {
            "00:24:e4:aa:bb:10": SimpleNamespace(id="dev_p", area_id="master_bedroom"),
            "00:24:e4:aa:bb:20": SimpleNamespace(id="dev_new", area_id=None),
        }
    )

    orig_probe = onb_mod.async_probe_for_onboarding
    orig_flash = onb_mod.async_flash_firmware
    orig_prov = onb_mod.async_provision_v103_on_ble
    orig_dr_get = onb_mod.dr.async_get
    onb_mod.async_probe_for_onboarding = _fake_probe  # type: ignore[assignment]
    onb_mod.async_flash_firmware = _fake_flash  # type: ignore[assignment]
    onb_mod.async_provision_v103_on_ble = _fake_prov  # type: ignore[assignment]
    onb_mod.dr.async_get = lambda _h: fake_dr  # type: ignore[assignment]

    async def _run() -> OnboardingSession:
        probe_res = await mgr.async_probe_candidate("00:24:E4:AA:BB:21")
        assert probe_res["ok"] is True
        assert probe_res["needs_flash"] is True
        probe_calls.clear()
        await mgr.async_start_job(
            {
                "ble_address": "00:24:E4:AA:BB:21",
                "name": "Partner B Mat",
                "bed_mode": "shared",
                "bed_id": "master_bed",
                "bed_name": "Master Bed",
                "bed_side": BED_SIDE_RIGHT,
                "partner_mac": "00:24:e4:aa:bb:10",
                "ssid": "Home24",
                "password": "secretwifi",
            }
        )
        sess = mgr.get_session("00:24:E4:AA:BB:21")
        assert sess is not None and sess.task is not None
        await sess.task
        return sess

    try:
        sess = asyncio.run(_run())
    finally:
        onb_mod.async_probe_for_onboarding = orig_probe
        onb_mod.async_flash_firmware = orig_flash
        onb_mod.async_provision_v103_on_ble = orig_prov
        onb_mod.dr.async_get = orig_dr_get

    assert sess.stage == "complete"
    assert sess.overall_pct == 100
    assert sess.flash_completed is True
    assert len(flash_calls) == 1
    assert prov_calls[0]["send_setup_ok"] is True
    assert prov_calls[0]["set_account_secret"] is True

    # Partner upgraded from single -> left WITHOUT disturbing secrets or name
    saved_devs = entry.options[CONF_DEVICES]
    assert len(saved_devs) == 2
    partner_saved = next(d for d in saved_devs if d[CONF_MAC] == "00:24:e4:aa:bb:10")
    assert partner_saved[CONF_BED_SIDE] == BED_SIDE_LEFT
    assert partner_saved[CONF_SECRET] == "partner_hw_secret_keep"
    assert partner_saved[CONF_KL_SECRET] == "partner_kl_secret_keep"
    assert ("dev_new", "master_bedroom") in fake_dr.updated


def test_kl_secret_replug_checkpoint_and_wifi_retry_no_reflash(tmp_path: Path) -> None:
    _write_fake_firmware(tmp_path, 103)
    hub = OpenThingsHub(
        None,
        lan_host="192.0.2.10",
        tls_port=8445,
        http_port=8085,
        certs_dir=tmp_path / "certs",
    )
    entry = SimpleNamespace(entry_id="e1", options={CONF_DEVICES: []}, runtime_data=hub)
    hass = _FakeHass(tmp_path, entry)
    mgr = OpenThingsOnboardingManager(hass)  # type: ignore[arg-type]

    flash_count = 0
    prov_attempt = 0

    async def _fake_probe(_h: Any, _addr: str, **kw: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "mac": "00:24:e4:aa:bb:30",
            "firmware_version": 100 if flash_count == 0 else 103,
            "bootloader_version": 6,
            "secret": "",
            "auth_mode": "kl_secret",
            "source": "bt0",
            "rssi": -60,
        }

    async def _fake_flash(_h: Any, _addr: str, _kl: str, img: bytes, **kw: Any) -> dict[str, Any]:
        nonlocal flash_count
        flash_count += 1
        return {"ok": True}

    async def _fake_prov(_h: Any, _addr: str, **kw: Any) -> dict[str, Any]:
        nonlocal prov_attempt
        prov_attempt += 1
        if prov_attempt == 1:
            return {"ok": False, "saved": False, "status": 3, "error": "wrong_password"}
        return {"ok": True, "saved": True, "status": 0}

    orig_probe = onb_mod.async_probe_for_onboarding
    orig_flash = onb_mod.async_flash_firmware
    orig_prov = onb_mod.async_provision_v103_on_ble
    orig_dr_get = onb_mod.dr.async_get
    onb_mod.async_probe_for_onboarding = _fake_probe  # type: ignore[assignment]
    onb_mod.async_flash_firmware = _fake_flash  # type: ignore[assignment]
    onb_mod.async_provision_v103_on_ble = _fake_prov  # type: ignore[assignment]
    onb_mod.dr.async_get = lambda _h: _FakeDevReg()  # type: ignore[assignment]

    async def _run() -> OnboardingSession:
        await mgr.async_start_job(
            {
                "ble_address": "00:24:E4:AA:BB:31",
                "name": "Guest Sleep Mat",
                "kl_secret": "11" * 16,
                "secret": "existing_secret",
                "ssid": "Home24",
                "password": "typo_password",
            }
        )
        sess = mgr.get_session("00:24:E4:AA:BB:31")
        assert sess is not None
        for _ in range(40):
            if sess.stage == "action_needed":
                break
            await asyncio.sleep(0.05)
        assert sess.stage == "action_needed"
        assert sess.action_needed is not None
        assert sess.action_needed["kind"] == "replug_usb"

        # User replugs USB power and continues; first Wi-Fi attempt fails with wrong password
        await mgr.async_resume_job("00:24:E4:AA:BB:31")
        assert sess.task is not None
        await sess.task
        assert sess.stage == "failed"
        assert sess.error_code == "wifi_failed"
        assert sess.flash_completed is True

        # Retry with corrected password MUST NOT re-flash firmware!
        await mgr.async_resume_job("00:24:E4:AA:BB:31", {"password": "correct_password"})
        sess2 = mgr.get_session("00:24:E4:AA:BB:31")
        assert sess2 is not None and sess2.task is not None
        await sess2.task
        return sess2

    try:
        sess2 = asyncio.run(_run())
    finally:
        onb_mod.async_probe_for_onboarding = orig_probe
        onb_mod.async_flash_firmware = orig_flash
        onb_mod.async_provision_v103_on_ble = orig_prov
        onb_mod.dr.async_get = orig_dr_get

    assert sess2.stage == "complete"
    assert flash_count == 1
    assert prov_attempt == 2
