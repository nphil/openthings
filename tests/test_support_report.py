"""The report people paste into a GitHub issue: useful, and free of private details."""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings import websocket_api as ws_mod
from custom_components.openthings.const import MODEL_WSM02, VERSION, WPP_CHAR_UUIDS
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.support_report import (
    LOG_KEEP,
    REPORT_LOG,
    REPORT_MAX,
    build_support_report,
    install_report_log,
)

MAT_MAC, MAT_BLE = "aa:bb:cc:00:00:01", "AA:BB:CC:00:00:02"
NEW_BLE = "AA:BB:CC:00:00:20"
NOW = 1_800_000_000.0
PRIVATE = [
    MAT_MAC, MAT_BLE, NEW_BLE, "aa:bb:cc:00:00:1f", "AABBCC000001", "198.51.100.7",
    "Robin", "Loft Bed", "Robin's Sleep Mat", "Attic", "CastleNet", "castle.example",
    "5f4dcc3b5aa765d61d8327deb882cf99", "s3cret-token", "hunter2", "/home/robin",
]


def _hub(tmp_path: Path) -> OpenThingsHub:
    hub = OpenThingsHub(
        None,
        lan_host="castle.example",
        tls_port=0,
        http_port=0,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {"mac": MAT_MAC, "name": "Robin's Sleep Mat", "model": MODEL_WSM02, "secret": "s" * 32,
             "user_name": "Robin", "bed_name": "Loft Bed", "bed_side": "left", "ble_mac": MAT_BLE},
        ],
    )
    dev = hub.devices[MAT_MAC]
    dev.firmware_version = 105
    dev.ble_mac = MAT_BLE
    dev.last_seen = NOW - 300
    return hub


GATT = {
    "services": [
        {"service": "00000020-5749-5448-003f-000000000000",
         "characteristics": [{"uuid": WPP_CHAR_UUIDS[1], "properties": ["notify", "write", "write-without-response"]}]},
    ],
    "wpp_char": WPP_CHAR_UUIDS[1],
    "mtu": 185,
}
FAILED_CHECK = {
    "ok": False,
    "ble_address": NEW_BLE,
    "error_code": "ble_timeout",
    "error": f"The Bluetooth connection did not hold during preflight: no answer from {NEW_BLE}",
    "action_hint": "Keep the mat powered and close, then click Retry.",
    "saved_ssid": "CastleNet",
    "aps": [{"ssid": "CastleNet", "rssi": -40}],
}
ENTRIES = [
    (NOW - 60, "INFO", "hub", f"Session opened mac={MAT_MAC} fw=105 from 198.51.100.7"),
    (NOW - 58, "INFO", "hub", f"Session opened mac={MAT_MAC} fw=105 user_id=7654321 latency_ms=0.20"),
    (NOW - 57, "INFO", "hub", f"Event ingested mac={MAT_MAC} type=76 (asleep) epoch=1799999000 in_bed=True latency_ms=0.20"),
    (NOW - 56, "INFO", "hub", f"Maint ingested mac={MAT_MAC} type=4 rows=322 in_bed=True"),
    (NOW - 55, "WARNING", "hub", f"Partner signal check failed for {MAT_MAC}"),
    (NOW - 50, "INFO", "ble_ota", f"BLE connecting {NEW_BLE} via source=AA:BB:CC:00:00:99 rssi=-54 (attempt 1)"),
    (NOW - 49, "INFO", "ble_ota", f"BLE setup channel {WPP_CHAR_UUIDS[1]} on {NEW_BLE}"),
    (NOW - 40, "INFO", "hub", "Staged Wi-Fi OTA mac=AABBCC000001 target_fw=108 size=923576 token=s3cret-token url=https://castle.example:8445/fw"),
    (NOW - 30, "WARNING", "onboarding", "Joining Wi-Fi CastleNet with password=hunter2 failed for Robin in the Attic (wifi mac aa:bb:cc:00:00:1f)"),
    (NOW - 20, "ERROR", "websocket_api", 'Withings history import failed\n  File "/home/robin/ha/x.py", line 3\nkey 5f4dcc3b5aa765d61d8327deb882cf99'),
]


def test_report_says_when_a_mat_left_a_debug_upload(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    assert "debug uploads kept" not in build_support_report(hub, ha_version="2026.12.2", now=NOW)
    hub._mat_reports[MAT_MAC] = [
        {"epoch": int(NOW) - 7200, "type": 7, "size": 100},
        {"epoch": int(NOW) - 600, "type": 5, "size": 6440},
    ]
    text = build_support_report(hub, ha_version="2026.12.2", now=NOW)
    assert "2 debug uploads kept, newest 10 min ago (type 5, 6440 B; type 5 usually follows a restart)" in text


def test_report_gives_the_empty_pressure_and_says_when_it_is_too_high(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    assert "empty pressure" not in build_support_report(hub, ha_version="2026.12.2", now=NOW)  # never measured
    engine = hub.devices[MAT_MAC].engine
    engine._empty_press_recent = [4120, 4080, 4090]
    text = build_support_report(hub, ha_version="2026.12.2", now=NOW)
    assert "empty pressure 41 mmHg" in text and "unusually high" not in text
    engine._empty_press_recent = [8860, 8840, 8850]
    assert "empty pressure 88 mmHg (unusually high)" in build_support_report(hub, ha_version="2026.12.2", now=NOW)


def test_report_keeps_what_helps_and_removes_what_is_private(tmp_path: Path) -> None:
    text = build_support_report(
        _hub(tmp_path), ha_version="2026.12.2", entries=ENTRIES, ble_address=NEW_BLE,
        setup=FAILED_CHECK, gatt=GATT, names={"Robin Hood": "[person]", "Attic": "[room]"}, now=NOW,
    )
    low = text.lower()
    for secret in PRIVATE:
        assert secret.lower() not in low, secret

    assert f"OpenThings {VERSION}, Home Assistant 2026.12.2" in text
    assert "mat 1: WSM02, firmware 105, last seen 5 min ago, connection unknown, bed side left, 0 nights stored" in text
    assert "Error: `ble_timeout`" in text and "no answer from [new mat bluetooth]" in text
    assert f"Bluetooth setup channel: {WPP_CHAR_UUIDS[1]} (layout 2 of 2 known)" in text
    assert "00000020-5749-5448-003f-000000000000" in text, "the service table is what a new hardware layout is diagnosed from"
    # The same device keeps the same placeholder, so the log can still be followed.
    assert "Session opened mac=[mat 1] fw=105 from [ip]" in text
    assert "Staged Wi-Fi OTA mac=[mat 1] target_fw=108 size=923576 token=[removed] url=[removed]" in text
    assert "BLE connecting [new mat bluetooth] via source=[address 1] rssi=-54" in text
    assert "password=[removed] failed for [person] in the [room] (wifi mac [new mat])" in text
    assert "/home/[user]/ha/x.py" in text and "[32 hex characters]" in text
    # Account numbers and when someone was in bed or asleep stay out; problems are always kept.
    assert "fw=105 user_id=[removed] latency_ms=0.20" in text and "7654321" not in text
    assert "Maint ingested mac=[mat 1] type=4 rows=322 in_bed=[removed]" in text
    assert "Event ingested" not in text and "asleep)" not in text
    assert "WARNING hub: Partner signal check failed for [mat 1]" in text


def test_report_without_a_running_hub_or_any_data_still_says_so() -> None:
    text = build_support_report(None, ha_version="2026.12.2", ble_address=NEW_BLE, now=NOW)
    assert "OpenThings is not running" in text
    assert "no check of this mat has run" in text
    assert "no OpenThings entries" in text


def test_a_long_log_loses_its_oldest_entries_first(tmp_path: Path) -> None:
    entries = [(NOW + n, "INFO", "hub", f"entry {n} " + "x" * 900) for n in range(150)]
    text = build_support_report(_hub(tmp_path), ha_version="2026.12.2", entries=entries, now=NOW)
    assert len(text) <= REPORT_MAX
    assert "entry 149 " in text and "entry 0 " not in text


def test_log_memory_takes_openthings_lines_only_and_stays_small() -> None:
    logger = logging.getLogger("custom_components.openthings.hub")
    package = logging.getLogger("custom_components.openthings")
    before = package.level
    package.setLevel(logging.INFO)
    REPORT_LOG.entries.clear()
    try:
        install_report_log()
        install_report_log()  # installing twice must not double the entries
        logging.getLogger("homeassistant.core").warning("not ours")
        logger.info("mat checked in")
        try:
            raise ValueError("bad unit")
        except ValueError:
            logger.exception("import failed")
        assert [(level, module, text.splitlines()[0]) for _t, level, module, text in REPORT_LOG.entries] == [
            ("INFO", "hub", "mat checked in"),
            ("ERROR", "hub", "import failed"),
        ]
        assert "ValueError: bad unit" in REPORT_LOG.entries[-1][3]
        for n in range(LOG_KEEP + 50):
            logger.info("line %d", n)
        assert len(REPORT_LOG.entries) == LOG_KEEP
        assert REPORT_LOG.entries[-1][3] == f"line {LOG_KEEP + 49}"
    finally:
        package.setLevel(before)
        REPORT_LOG.entries.clear()


def test_websocket_command_reports_on_the_mat_being_set_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)
    manager = SimpleNamespace(get_session=lambda _addr: None, last_probe={NEW_BLE: FAILED_CHECK})
    async def _executor(func: Any, *args: Any) -> Any:
        return func(*args)

    hass = SimpleNamespace(
        async_add_executor_job=_executor,
        config=SimpleNamespace(location_name="Castle"),
        states=SimpleNamespace(async_all=lambda _domain: [SimpleNamespace(entity_id="person.robin", attributes={"friendly_name": "Robin Hood"}, state="home")]),
    )
    monkeypatch.setattr(ws_mod, "_get_hub_and_entry", lambda _hass: (hub, None))
    monkeypatch.setattr(ws_mod, "_get_onboarding_manager", lambda _hass: manager)
    monkeypatch.setattr(ws_mod.ar, "async_get", lambda _hass: SimpleNamespace(async_list_areas=lambda: [SimpleNamespace(name="Attic")]))
    monkeypatch.setattr(ws_mod, "gatt_seen", lambda _addr: GATT)
    calls: list[str] = []

    def _versions() -> tuple[dict[str, str], str]:
        calls.append("executor")  # one blocking read, run in the executor
        return {"bleak": "1.0"}, "5.79"

    monkeypatch.setattr(ws_mod, "read_bluetooth_versions", _versions)
    monkeypatch.setattr(ws_mod, "scanner_kinds", lambda _hass: {"local adapter": 1})
    REPORT_LOG.entries.clear()
    REPORT_LOG.entries.append((NOW, "WARNING", "onboarding", "Robin Hood of Castle could not be reached"))

    handler: Any = ws_mod.ws_support_report
    while hasattr(handler, "__wrapped__"):
        handler = handler.__wrapped__
    sent: list[Any] = []
    connection = SimpleNamespace(send_result=lambda _id, result: sent.append(result))
    try:
        asyncio.run(handler(hass, connection, {"id": 1, "ble_address": NEW_BLE.lower(), "mac": ""}))
    finally:
        REPORT_LOG.entries.clear()

    assert sent[0]["issue_url"] == "https://github.com/nphil/openthings/issues/new?template=bug_report.yml"
    text = sent[0]["markdown"]
    assert "Error: `ble_timeout`" in text and "layout 2 of 2 known" in text
    assert calls == ["executor"] and "5.79" in text and "bleak" in text
    assert "[person] of [home] could not be reached" in text


def test_report_shows_a_check_that_is_still_running_with_its_steps_and_no_secret(tmp_path: Path) -> None:
    """A probe that hangs leaves no log line; the step record says where it is stuck."""
    trail = {
        "running": True,
        "elapsed_s": 47.0,
        "idle_s": 32.0,
        "steps": [
            {"at": 0.0, "text": f"first check of {NEW_BLE}"},
            {"at": 1.2, "text": "connected through a local adapter, MTU 23"},
            {"at": 15.0, "text": "Turning on notifications (secret=0123456789abcdef0123456789abcdef)"},
        ],
    }
    environment = {
        "versions": {"bleak": "3.1.0", "bleak-retry-connector": "4.4.3", "habluetooth": "9.0.0"},
        "bluez": "5.79",
        "scanners": {"local adapter": 1},
    }
    text = build_support_report(
        _hub(tmp_path), ha_version="2099.1.0", ble_address=NEW_BLE, trail=trail, environment=environment, now=NOW
    )
    assert "still running after 47 s" in text and "32 s ago" in text
    assert "Turning on notifications" in text and "MTU 23" in text
    assert "bleak 3.1.0" in text and "BlueZ 5.79" in text and "1 local adapter" in text
    assert "Nothing recorded yet" not in text
    for private in (NEW_BLE, "0123456789abcdef0123456789abcdef"):
        assert private not in text


def test_report_shows_recording_and_bed_occupancy_lines_without_any_time(tmp_path: Path) -> None:
    import time as _time

    entries = [
        (NOW - 30, "INFO", "hub", "Snoring clip stored mac=aa:bb:cc:00:00:01 seconds=12"),
        (NOW - 20, "DEBUG", "hub", "snoring clip retention pass"),
        (NOW - 15, "INFO", "hub", "Holding Wi-Fi OTA offer mac=aa:bb:cc:00:00:01 while the bed is occupied"),
        (NOW - 12, "WARNING", "hub", "Snoring clip rejected mac=aa:bb:cc:00:00:01 bytes=900: too quiet"),
        (NOW - 11, "WARNING", "hub", "Snoring clip rejected mac=aa:bb:cc:00:00:01 bytes=700: too quiet"),
        (NOW - 10, "WARNING", "hub", "Snoring clip retention pass failed"),
        (NOW - 5, "WARNING", "hub", "Something else went wrong"),
    ]
    text = build_support_report(
        _hub(tmp_path), ha_version="2099.1.0", entries=entries, ble_address=NEW_BLE,
        gatt={**GATT, "seen_at": NOW - 600}, now=NOW,
    )
    stamp = lambda offset: _time.strftime("%m-%d %H:%M:%S", _time.gmtime(NOW - offset))  # noqa: E731
    for offset in (30, 20, 15, 12, 11, 10):
        assert stamp(offset) not in text, "a time next to such a line would show when someone slept"
    assert "Snoring clip stored" not in text and "retention pass\n" not in text and "Holding Wi-Fi" not in text
    assert "3 routine lines, 2 warning or error kinds" in text
    assert "2 x WARNING hub: Snoring clip rejected" in text and "1 x WARNING hub: Snoring clip retention pass failed" in text
    assert f"{stamp(5)} WARNING hub: Something else went wrong" in text, "ordinary warnings keep their time"
    assert "service table was read 10 min ago" in text
