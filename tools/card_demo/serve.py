"""Serve the sleep card with made-up data for two sleepers on one bed.

For looking at the card in a browser without Home Assistant, and for the README
screenshots. Everything shown is generated here from a fixed seed: no real mat, no
real person, no Home Assistant is involved. The numbers go through the real hub code
(SleepEngine, dual-mat fusion, the card's own WebSocket handler), so the card shows
what it would show for such nights.

    uv run --no-project --python 3.14 \
        --with aiohttp,cryptography,voluptuous,homeassistant,pyyaml,bleak-retry-connector \
        python tools/card_demo/serve.py [--port 8099] [--nights 21] [--detail]

Then open http://127.0.0.1:8099/ (add ?theme=dark for the dark theme).

--detail also gives both mats made-up "detailed night data" (the debug-stream rows a mat
sends when that opt-in setting is on), so the card's extra mat line shows ("Stage
confidence 80% · 14 min uncertain"). Off by default: the README screenshots are taken
without it.

URL parameters, all optional and combinable:

    theme=dark            dark theme
    drawer=device         open the settings drawer on its Firmware tab (has "Report a problem")
    scenario=<name>       open the setup wizard and drive it to that state with made-up data:
        find              mat list (a new mat and an already set up one); stops there
        find_none         no mat seen over Bluetooth
        fw_missing        mat list, firmware not prepared yet
        probe_fail        mat check fails (error code ble_channel_missing, with a hint)
        auth_needed       mat is linked to a Withings account; type any 32 characters as key to go on
        ok                full run: checking, sending firmware, restart, Wi-Fi, adding, first data, done
        job_running       setup stuck mid-way at 42 percent (waiting state)
        job_paused        setup pauses and asks to unplug and replug the mat; Continue finishes
        job_fail          setup fails while preparing the firmware (Retry keeps failing)
        wifi_fail         setup fails on Wi-Fi (Wi-Fi retry fields); retrying finishes
        probe_hang        mat check never answers: "Checking the mat" shows the seconds and a Cancel button
        probe_stalled     mat check fails because the adapter stopped answering (error code ble_stalled)
        probe_refused     mat check fails because the adapter refused pairing (error code ble_adapter_refused)
        scan_warning      mat check passed, but the Wi-Fi scan never ended: type the name, or check again
        job_cancelled     setup was cancelled
        complete          setup done, with the old-Withings-history panel
    manual=1              with scenario: only open the wizard, do not click through it
    report=fail|slow      "Copy report for GitHub" answers with an error, or after 3 seconds
    mats=quiet            the first mat went quiet 3 hours ago, the second has never checked in
                          (the card shows both as not reporting: no bed state, vitals or pressure)
    wifi=success|occupied|wrong_password|remote|rollback
                          with drawer=device: "Change Wi-Fi" in the settings drawer, run by the real
                          backend (guard, job, plain errors) with the Bluetooth step faked:
                          success joins in 3 s and the mat checks in 6 s later; occupied has someone in
                          the bed (button disabled with the reason); wrong_password fails on the join;
                          remote and rollback emulate 116 reports after the encrypted offer
    live=waiting|unreachable|ok
                          open the live heart rate and breathing view: waiting (the mat has not checked
                          in yet), unreachable (told to stream, no data after 15 s, the mat on another
                          network than Home Assistant) or ok (data arrives)

The wizard's WebSocket commands (discover, probe, start, status, resume, cancel) and
openthings/support_report are answered here from fixed data; nothing touches a real mat.
Error texts come from the real classifier and the report from the real builder (fed
with made-up log lines), so both read exactly as they would in Home Assistant.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import math
import os
import random
import struct
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from aiohttp import web

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from homeassistant.const import __version__ as HA_VERSION  # noqa: E402

from custom_components.openthings import wifi_change  # noqa: E402
from custom_components.openthings.calibration import admin_key, siphash24  # noqa: E402
from custom_components.openthings.ble_ota import (  # noqa: E402
    BleAdapterRefusedError,
    BleAuthRequiredError,
    BleChannelNotFoundError,
    BleStepTimeoutError,
)
from custom_components.openthings.const import BED_SIDE_LEFT, BED_SIDE_RIGHT, MODEL_WSM02  # noqa: E402
from custom_components.openthings.firmware_images import FirmwareBuildError  # noqa: E402
from custom_components.openthings.hub import OpenThingsHub  # noqa: E402
from custom_components.openthings.onboarding import classify_onboarding_error  # noqa: E402
from custom_components.openthings.support_report import NEW_ISSUE_URL, build_support_report  # noqa: E402
from custom_components.openthings.wifi_change import WifiChangeError, WifiChangeManager  # noqa: E402
from custom_components.openthings.websocket_api import (  # noqa: E402
    _enrich_beds_with_persons,
    _serialize_device_summary,
    ws_get_sleep_data,
    ws_get_sleep_history,
)

WWW = ROOT / "custom_components" / "openthings" / "www"
HERE = Path(__file__).resolve().parent
UTC = dt.timezone.utc
CSV_HEADER = (
    "userid,ts,stage,stage_raw,still_awake,hr,rr,snoring,hrrr_gain,press_mean,mcu_temp,mic_rms,"
    "breathing_prob,ahi,hrv_sdnn,hrv_rmssd,afib_proba,mvt_score,hrv_quality"
)
AWAKE, LIGHT, DEEP, REM, EMPTY = 0, 1, 2, 3, 15

# Two invented sleepers. Pressures are the mat's raw unit (mmHg x 100).
SLEEPERS = (
    {
        "mac": "aa:bb:cc:dd:ee:01", "ble": "AA:BB:CC:00:00:10", "side": BED_SIDE_LEFT, "name": "Alex", "uid": 1,
        "hr": 55.0, "rr": 14.2, "rmssd": 52, "press": 8800, "empty": 3050, "bedtime": (22, 50), "snores": True,
    },
    {
        "mac": "aa:bb:cc:dd:ee:02", "ble": "AA:BB:CC:00:00:11", "side": BED_SIDE_RIGHT, "name": "Sam", "uid": 2,
        "hr": 62.0, "rr": 15.4, "rmssd": 40, "press": 6400, "empty": 2950, "bedtime": (23, 5), "snores": False,
    },
)
AREAS = [{"id": "bedroom", "name": "Bedroom"}, {"id": "guest_room", "name": "Guest Room"}]


def _stage_plan(rng: random.Random) -> tuple[list[int], int]:
    """One night as a list of per-minute stages, and the minutes it took to fall asleep."""
    latency = rng.randint(7, 38)
    stages = [AWAKE] * latency
    for cycle in range(rng.choice((3, 4, 4, 5, 5))):
        deep = max(4, int(rng.gauss(32 - 7 * cycle, 6)))
        rem = max(5, int(rng.gauss(10 + 7 * cycle, 4)))
        stages += [LIGHT] * rng.randint(14, 30) + [DEEP] * deep + [LIGHT] * rng.randint(8, 20) + [REM] * rem
        if rng.random() < 0.5:
            stages += [AWAKE] * rng.randint(2, 9)
    stages += [LIGHT] * rng.randint(8, 20) + [AWAKE] * rng.randint(4, 9)
    return stages, latency


def _night_csv(rng: random.Random, evening: dt.datetime, who: dict[str, Any]) -> str:
    hour, minute = who["bedtime"]
    start = evening + dt.timedelta(hours=hour, minutes=minute + rng.randint(-25, 25))
    t0 = int(start.timestamp()) // 60 * 60
    stages, latency = _stage_plan(rng)
    total = len(stages)

    snoring: set[int] = set()
    if who["snores"]:
        for _ in range(rng.randint(1, 3)):
            at = rng.randint(latency + 20, total - 40)
            snoring.update(i for i in range(at, at + rng.randint(6, 14)) if stages[i] in (LIGHT, REM))

    def empty_row(ts: int) -> list[Any]:
        return [who["uid"], ts, EMPTY, EMPTY, 0, 0, 0, 0, 0, who["empty"] + rng.randint(-8, 8), 29.0, 320, 0, 0, 0, 0, 0, 0, 0]

    rows = [empty_row(t0 - 60 * k) for k in (3, 2, 1)]
    drift = 0.0
    press = float(who["press"])
    for i, stage in enumerate(stages):
        frac = i / total
        drift = 0.9 * drift + rng.gauss(0, 0.5)
        woke = stage == AWAKE and (i == 0 or stages[i - 1] != AWAKE)
        if woke:
            press = who["press"] + rng.randint(-180, 180)  # a new position
        hr = who["hr"] + {AWAKE: 9, LIGHT: 2, DEEP: -3, REM: 4}[stage] - 4 * math.sin(math.pi * frac) + drift
        rr = who["rr"] + {AWAKE: 1.5, LIGHT: 0.0, DEEP: -0.8, REM: 0.9}[stage] + rng.gauss(0, 0.3)
        rmssd = max(12, int(who["rmssd"] + {AWAKE: -10, LIGHT: 0, DEEP: 12, REM: -4}[stage] + rng.gauss(0, 4)))
        if stage == AWAKE:
            mvt = rng.randint(28, 60) if woke else rng.randint(8, 20)
        else:
            mvt = rng.randint(2, 8)
        snore = 1 if i in snoring else 0
        mic = rng.randint(1900, 2600) if snore else rng.randint(340, 520)
        rows.append([
            who["uid"], t0 + 60 * i, stage, stage, 1 if i < latency else 0,
            # A low gain is a firm heartbeat signal on this mat.
            round(hr, 1), round(rr, 1), snore, rng.randint(90, 140), int(press + rng.randint(-30, 30)),
            round(29.5 + 1.5 * frac + rng.gauss(0, 0.1), 1), mic, rng.randint(3, 12), rng.randint(0, 3),
            rmssd + 12 + rng.randint(-3, 3), rmssd, rng.randint(0, 3), mvt, 80,
        ])
    end = t0 + 60 * total
    rows += [empty_row(end + 60 * k) for k in (0, 1, 2)]
    return "\n".join([CSV_HEADER, *(",".join(str(c) for c in row) for row in rows)])


# Night names and the card's times all follow one clock; view the page in UTC as well.
os.environ["TZ"] = "UTC"
time.tzset()


def build_hub(nights: int, seed: int = 32) -> OpenThingsHub:
    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        certs_dir=Path(tempfile.mkdtemp(prefix="card_demo_")) / "certs",
        device_configs=[
            {
                "mac": who["mac"], "name": f"{who['name']}'s Sleep Mat", "model": MODEL_WSM02,
                "secret": "demo" * 8, "user_id": who["uid"], "user_name": who["name"],
                "bed_id": "main_bed", "bed_name": "Main Bed", "bed_side": who["side"],
            }
            for who in SLEEPERS
        ],
    )
    rng = random.Random(seed)
    today = dt.datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    for back in range(nights, 0, -1):
        for who in SLEEPERS:
            hub.devices[who["mac"]].engine.ingest_maint_csv(_night_csv(rng, today - dt.timedelta(days=back), who))
    now = time.time()
    for n, who in enumerate(SLEEPERS):
        dev = hub.devices[who["mac"]]
        dev.firmware_version = 105
        dev.bootloader_version = 6
        dev.ble_mac = who["ble"]
        dev.kl_secret = "ab" * 16
        dev.last_seen = now - 95 - 40 * n
        dev.last_ip = f"192.0.2.{21 + n}"  # documentation address range, not a real network
        dev.last_sync_latency_ms = 0.3
        dev.session_count = 40 + n
        hub._tick_sleep(dev)
    return hub


def seed_detail_rows(hub: OpenThingsHub, seed: int = 7) -> None:
    """Made-up ASLEEP debug rows for every stored minute (stage confidence on the card)."""
    rng = random.Random(seed)
    for dev in hub.devices.values():
        rows: dict[int, dict[str, int]] = {}
        for night in dev.engine.nights.values():
            for ts, sample in night.samples.items():
                if sample.stage == 15:
                    continue
                unsure = rng.random() < 0.12  # the mat could not tell two stages apart
                scores = [rng.randint(20, 30) if unsure else rng.randint(0, 20) for _ in range(4)]
                scores[min(max(sample.stage, 0), 3)] = 34 if unsure else rng.randint(55, 100)
                rows[ts - ts % 60] = {
                    "presence": 1,
                    **dict(zip(("score_awake", "score_light", "score_deep", "score_rem"), scores)),
                }
        hub._apply_debug_rows(dev.mac, {"ASLEEP": rows})


def _devices(hub: OpenThingsHub) -> list[dict[str, Any]]:
    return [
        {**_serialize_device_summary(dev, None, hub), "area_id": AREAS[0]["id"], "area_name": AREAS[0]["name"]}
        for dev in hub.devices.values()
    ]


def _discover(hub: OpenThingsHub, scenario: str = "") -> dict[str, Any]:
    first = next(iter(hub.devices.values()))
    candidates = [
        {
            "name": "Sleep-20", "address": "AA:BB:CC:00:00:20", "ble_address": "AA:BB:CC:00:00:20",
            "rssi": -54, "source": "demo", "proxy_name": "Bedroom Proxy", "already_configured": False,
        },
        {
            "name": "Sleep-10", "address": first.ble_mac, "ble_address": first.ble_mac, "rssi": -62,
            "source": "demo", "proxy_name": "Bedroom Proxy", "already_configured": True,
            "configured_name": first.name, "configured_mac": first.mac, "configured_fw": first.firmware_version,
            "configured_bed_id": first.bed_id, "configured_bed_name": first.bed_name,
            "configured_bed_side": first.bed_side, "configured_person_entity_id": "",
        },
    ]
    return {
        "candidates": [] if scenario == "find_none" else candidates,
        "scanners": [{"source": "demo", "name": "Bedroom Proxy"}],
        "recommended_source": "demo",
        "beds": _enrich_beds_with_persons(None, hub.list_beds()),
        "persons": [],
        "areas": AREAS,
        "firmware_ready": scenario != "fw_missing",
        "firmware": {"filename": "wsm02_yow_105.bin", "version": 105, "size": 923576, "sha256": ""},
        "hub_ready": True,
        "lan_host": "192.0.2.10",
    }


# --- Setup wizard scenarios -------------------------------------------------------------------

DEMO_BLE = "AA:BB:CC:00:00:20"
DEMO_WIFI_MAC = "AA:BB:CC:00:00:30"
_WIZARD_COMMANDS = {
    "onboarding_probe", "onboarding_cancel_probe", "onboarding_start", "onboarding_status", "onboarding_resume", "onboarding_cancel",
    "import_sources", "import_from_ha_withings",
}
# One setup run at a time: which story is playing, when it began, and how far in it already is.
_RUN: dict[str, Any] = {"profile": "", "t0": 0.0, "offset": 0.0, "params": {}}

_CHECKS = ("ble_reachable", "auth_ready", "firmware_file", "firmware_ready", "wifi_provisioned", "hub_registered", "first_sync")
_DETAILS = {
    "ble_reachable": "Connected via Bedroom Proxy (signal -54 dBm)",
    "auth_ready": "Unlocked: the mat is new or was reset",
    "firmware_file": "Ready: version 105",
    "firmware_ready": "Runs firmware 105",
    "wifi_provisioned": "Joined 'Demo Wi-Fi'; the mat will report to 192.0.2.10:8445",
    "hub_registered": "Added 'Demo Sleep Mat' (Demo Bed)",
    "first_sync": "The mat reported over Wi-Fi",
}
# (starts at second, stage, label, overall percent, first check not yet passed)
_TIMELINE = (
    (0, "preflight", "Checking the firmware and the Bluetooth link", 8, 0),
    (2, "flashing", "Installing firmware 105 on the mat", 30, 3),
    (10, "waiting_reboot", "Waiting for the mat to restart", 55, 3),
    (13, "provisioning", "Setting up Wi-Fi on the mat", 70, 4),
    (16, "registering", "Adding the mat to Home Assistant", 85, 5),
    (18, "verifying_sync", "Waiting for the mat's first check-in", 93, 6),
    (21, "complete", "Setup complete", 100, 7),
)
_SCENARIO_PROFILE = {
    "job_running": "running", "job_paused": "paused", "job_fail": "fail", "wifi_fail": "wifi_fail",
    "job_cancelled": "cancelled", "complete": "complete",
}


def _job(stage: str, label: str, overall: int, level: int, *, fail: tuple[str, str, str] | None = None) -> dict[str, Any]:
    """A setup job as the wizard receives it. `level`: checks before it passed, it runs, the rest wait."""
    p = _RUN["params"]
    checks = {}
    for i, key in enumerate(_CHECKS):
        status = "pass" if i < level else "running" if i == level else "pending"
        if fail and i == level:
            status = "fail"
        if status == "pass":
            detail = _DETAILS[key]
        elif status == "fail":
            detail = fail[1]
        else:
            detail = "Waiting"
        checks[key] = {"status": status, "detail": detail}
    streaming = stage in ("flashing", "waiting_reboot", "action_needed", "provisioning", "registering", "verifying_sync", "complete")
    flash_pct = 100.0 if level > 3 or stage in ("waiting_reboot", "action_needed") else 42.0 if stage == "flashing" else 0.0
    total = 923576
    return {
        "ble_address": p.get("ble_address") or DEMO_BLE, "wifi_mac": DEMO_WIFI_MAC,
        "name": p.get("name") or "Demo Sleep Mat", "user_name": p.get("user_name") or "",
        "bed_mode": p.get("bed_mode") or "separate", "bed_id": p.get("bed_id") or "", "bed_name": p.get("bed_name") or "Demo Bed",
        "bed_side": p.get("bed_side") or "single", "ssid": p.get("ssid") or "Demo Wi-Fi",
        "current_fw": 105 if stage == "complete" else 6201, "target_fw": 105, "needs_flash": True,
        "flash_completed": level > 3, "stage": stage, "status_label": label, "overall_pct": overall,
        "flash_pct": flash_pct, "bytes_sent": int(total * flash_pct / 100) if streaming else 0,
        "bytes_total": total if streaming else 0,
        "checks": checks, "action_needed": None,
        "error_code": fail[0] if fail else "", "error": fail[2] if fail else "", "action_hint": "",
        "warnings": [], "running": stage not in ("complete", "failed", "cancelled"),
    }


def _job_now() -> dict[str, Any] | None:
    profile = _RUN["profile"]
    if not profile:
        return None
    secs = time.time() - _RUN["t0"] + _RUN["offset"]
    if profile == "running":
        return _job("flashing", "Installing firmware 105 on the mat", 38, 3)
    if profile == "complete":
        return _job("complete", "Setup complete", 100, 7)
    if profile == "cancelled":
        return _job("cancelled", "Cancelled", 30, 3)
    if profile == "fail":
        code, error, hint = classify_onboarding_error(
            FirmwareBuildError("Firmware download failed a moment ago; retry in a few minutes"), "preflight"
        )
        job = _job("failed", "Setup paused on error", 30, 2, fail=(code, error, error))
        job["action_hint"] = hint
        return job
    if profile == "wifi_fail":
        code, error, hint = classify_onboarding_error(RuntimeError("Wi-Fi error (AUTH_ERR)"), "provisioning")
        job = _job("failed", "Setup paused on error", 70, 4, fail=(code, error, error))
        job["action_hint"] = hint
        return job
    if profile == "paused":
        job = _job("action_needed", "Unplug and replug the mat to start the new firmware", 55, 3)
        job["action_needed"] = {
            "kind": "replug_usb", "title": "Unplug and replug the Sleep Mat USB power",
            "detail": (
                "This mat kept its Withings pairing, so it only starts the new firmware after a power cut: "
                "unplug its USB cable for 3 seconds, plug it back in, then click Continue."
            ),
        }
        return job
    current = _TIMELINE[0]
    for row in _TIMELINE:
        if secs >= row[0]:
            current = row
    return _job(current[1], current[2], current[3], current[4])


# A mat whose Bluetooth services hold nothing OpenThings can use (what probe_fail pretends to meet).
UNKNOWN_GATT = [
    {"service": "00001800-0000-1000-8000-00805f9b34fb",
     "characteristics": [{"uuid": "00002a00-0000-1000-8000-00805f9b34fb", "properties": ["read"]}]},
    {"service": "00000060-5749-5448-0041-000000000000",
     "characteristics": [{"uuid": "00000061-5749-5448-0041-000000000000", "properties": ["read", "write"]}]},
]
_LAST_PROBE: dict[str, dict[str, Any]] = {}
_PROBE_CANCELLED = asyncio.Event()


def _probe(msg: dict[str, Any], scenario: str, hub: OpenThingsHub) -> dict[str, Any]:
    result = _probe_result(msg, scenario, hub)
    _LAST_PROBE[result["ble_address"]] = result
    return result


def _probe_failure(addr: str, exc: Exception) -> dict[str, Any]:
    code, error, hint = classify_onboarding_error(exc, "preflight")
    return {
        "ok": False, "needs_auth": code in {"auth_required", "auth_rejected"}, "ble_address": addr,
        "error_code": code, "error": error, "action_hint": hint, "firmware_ready": True,
    }


def _probe_result(msg: dict[str, Any], scenario: str, hub: OpenThingsHub) -> dict[str, Any]:
    addr = str(msg.get("ble_address") or DEMO_BLE).upper()
    if scenario == "probe_fail":
        offered = [char["uuid"] for service in UNKNOWN_GATT for char in service["characteristics"]]
        return _probe_failure(addr, BleChannelNotFoundError(addr, offered))
    if scenario == "probe_stalled":
        return _probe_failure(addr, BleStepTimeoutError("Turning on notifications", 15))
    if scenario == "probe_refused":
        return _probe_failure(addr, BleAdapterRefusedError("Pairing", "BleakDBusError: org.bluez.Error.AuthenticationFailed"))
    if scenario == "auth_needed" and len(str(msg.get("kl_secret", "")).strip()) != 32:
        return _probe_failure(addr, BleAuthRequiredError(addr))
    keyed = scenario == "auth_needed"
    warned = scenario == "scan_warning"
    return {
        "scan_warning": "The mat did not finish listing Wi-Fi networks. Type the network name yourself, or check again to scan once more." if warned else "",
        "ok": True, "needs_auth": False, "ble_address": addr, "wifi_mac": DEMO_WIFI_MAC, "model": MODEL_WSM02, "model_code": "WSM02",
        "model_label": "Withings Sleep", "mfg_id": "", "source": "demo", "rssi": -54,
        "auth_mode": "kl_secret" if keyed else "noauth", "has_factory_secret": not keyed,
        "firmware_version": 6201, "bootloader_version": 6, "needs_flash": True, "firmware_ready": True,
        "target_firmware_version": 105, "saved_ssid": "",
        "aps": [] if warned else [{"ssid": "Demo Wi-Fi", "rssi": -48}, {"ssid": "Demo Guest", "rssi": -71}],
        "beds": _enrich_beds_with_persons(None, hub.list_beds()), "lan_host": "192.0.2.10",
    }


def _wizard_answer(command: str, msg: dict[str, Any], scenario: str, hub: OpenThingsHub) -> Any:
    if command == "onboarding_probe":
        return _probe(msg, scenario, hub)
    if command == "onboarding_start":
        _RUN.update(profile=_SCENARIO_PROFILE.get(scenario, "ok"), t0=time.time(), offset=0.0, params=msg)
        return _job_now()
    if command == "onboarding_status":
        return {"session": _job_now()}
    if command == "onboarding_resume":
        profile = _RUN["profile"]
        if profile in ("paused", "wifi_fail"):
            _RUN.update(profile="ok", t0=time.time(), offset=10.0 if profile == "paused" else 13.0)
        return _job_now()
    if command == "onboarding_cancel":
        _RUN["profile"] = "cancelled"
        return _job_now()
    if command == "import_sources":
        return {
            "has_withings_integration": True, "recorder_stat_count": 14,
            "withings_entries": [
                {"entry_id": "demo_entry", "title": "Withings (demo account)", "cloud_api_available": True,
                 "total_entities": 18, "sleep_entities": 9},
            ],
        }
    if command == "import_from_ha_withings":
        planned = 5200
        return {
            "dry_run": bool(msg.get("dry_run")), "nights_found": 84, "nights_merged": 80,
            "statistics_planned": planned, "statistics_written": 0 if msg.get("dry_run") else planned,
            "earliest_epoch": 1_700_000_000, "latest_epoch": 1_760_000_000,
        }
    return {}


def _demo_log(addr: str, scenario: str) -> list[tuple[float, str, str, str]]:
    """Made-up log entries in the form the integration really writes them."""
    now = time.time()
    first = SLEEPERS[0]["mac"]
    lines = [
        (300, "INFO", "hub", "OpenThings hub listening on TLS 1.3 :8445 and HTTP :8085, UDP :8446 (host=192.0.2.10)"),
        (240, "INFO", "hub", f"Session opened mac={first} fw=105 user_id=1 latency_ms=0.30"),
    ]
    if addr:
        lines += [
            (20, "INFO", "ble_ota", f"BLE connecting {addr} via source=AA:BB:CC:00:00:40 rssi=-54 (attempt 1)"),
            (18, "INFO", "ble_ota", f"BLE connected {addr} via source=AA:BB:CC:00:00:40 mtu=185"),
        ]
        probe = _LAST_PROBE.get(addr)
        if scenario == "probe_fail" and probe:
            lines += [
                (17, "WARNING", "ble_ota", f"BLE connect attempt 1 via source=AA:BB:CC:00:00:40 failed for {addr}: {probe['error']}"),
                (9, "WARNING", "onboarding", f"First check of {addr} failed: {probe['error']} ({probe['error_code']})"),
            ]
        else:
            lines.append((17, "INFO", "ble_ota", f"BLE setup channel 00000004-0000-5749-5448-494e47530000 on {addr}"))
    return [(now - ago, level, module, text) for ago, level, module, text in lines]


def _support_report(hub: OpenThingsHub, msg: dict[str, Any], scenario: str) -> dict[str, str]:
    """Answer openthings/support_report with the real builder, fed with the demo's made-up state."""
    addr = str(msg.get("ble_address") or "").upper()
    gatt = None
    if addr and scenario == "probe_fail":
        gatt = {"services": UNKNOWN_GATT, "wpp_char": None, "mtu": 185}
    return {
        "markdown": build_support_report(
            hub,
            ha_version=HA_VERSION,
            entries=_demo_log(addr, scenario),
            ble_address=addr,
            setup=(_job_now() or _LAST_PROBE.get(addr)) if addr else None,
            gatt=gatt,
            about_mac=str(msg.get("mac") or ""),
        ),
        "issue_url": NEW_ISSUE_URL,
    }


# --- Change Wi-Fi ---------------------------------------------------------------------------------

_WIFI_NETWORKS = [
    {"ssid": "Home Wi-Fi", "rssi": -48},
    {"ssid": "Home Wi-Fi Guest", "rssi": -61},
    {"ssid": "Neighbour 2.4", "rssi": -80},
]
_WIFI: dict[str, WifiChangeManager] = {}  # one per scenario, so one scenario's result never shows in another
_WIFI_JOIN_S = 3.0
_WIFI_CHECKIN_S = 6.0


def _demo_hass(hub: OpenThingsHub) -> SimpleNamespace:
    """Just enough of Home Assistant for the real handlers and managers to find the hub."""
    return SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda _domain: [SimpleNamespace(runtime_data=hub)]),
        async_create_task=asyncio.get_running_loop().create_task,
        states=None,
    )


def _wifi_manager(wifi: str, hub: OpenThingsHub) -> WifiChangeManager:
    if wifi not in _WIFI:
        _WIFI[wifi] = WifiChangeManager(_demo_hass(hub))
    return _WIFI[wifi]


def _fake_change_wifi(hub: OpenThingsHub, wifi: str):
    """Stands in for the Bluetooth step: no mat is contacted, the mat checks in after a short pause."""

    async def run(_hass, address, _kl, _ssid, _password, *, guard=None, **_kw):
        await asyncio.sleep(_WIFI_JOIN_S)
        if guard is not None:
            guard()
        if wifi == "wrong_password":
            return {"ok": True, "saved": False, "error_code": "wifi_bad_key"}
        dev = next(d for d in hub.devices.values() if d.ble_mac == address)
        saved_at = time.time()

        async def check_in() -> None:
            await asyncio.sleep(_WIFI_CHECKIN_S)
            dev.last_ip = "192.0.2.77"
            dev.last_seen = saved_at + _WIFI_CHECKIN_S

        asyncio.get_running_loop().create_task(check_in())
        return {"ok": True, "saved": True, "target_ip": "192.0.2.10"}

    return run


async def _wifi_answer(hub: OpenThingsHub, command: str, msg: dict[str, Any], wifi: str) -> Any:
    if command == "ble_scan_wifi":
        await asyncio.sleep(0.8)
        return {"ok": True, "current_ssid": "Mat Network", "networks": _WIFI_NETWORKS}
    mgr = _wifi_manager(wifi, hub)
    if command == "change_wifi_status":
        return mgr.status(msg["mac"])
    wifi_change.async_change_wifi = _fake_change_wifi(hub, wifi)
    try:
        job = await mgr.async_start(hub, msg["mac"], msg["ssid"], msg["password"], bluetooth=msg.get("bluetooth", False))
        if job["stage"] == "waiting_offer":
            async def report():
                dev = hub.devices[msg["mac"]]
                await asyncio.sleep(_WIFI_JOIN_S)
                header = hub.wifi_remote.header_for(dev)
                if not header:
                    return
                await asyncio.sleep(_WIFI_CHECKIN_S)
                code = 8 if wifi == "rollback" else 1
                if code == 1:
                    dev.last_ip = "192.0.2.77"
                body = b"YWFS" + bytes([1, code, 0, 0]) + bytes.fromhex(header)[:4]
                tag = siphash24(admin_key(dev.mac, dev.secret), body)
                hub.wifi_remote.handle_report(dev, body + struct.pack("<Q", tag))

            asyncio.get_running_loop().create_task(report())
        return job
    except WifiChangeError as err:
        raise web.HTTPBadRequest(text=" ".join(p for p in (err.message, err.hint) if p)) from err


class _Reply:
    result: Any = None
    error: tuple[str, str] | None = None

    def send_result(self, _msg_id: int, result: Any = None) -> None:
        self.result = result

    def send_error(self, _msg_id: int, code: str, message: str) -> None:
        self.error = (code, message)


async def _answer(
    hub: OpenThingsHub,
    msg: dict[str, Any],
    scenario: str = "",
    report: str = "",
    wifi: str = "",
    mats: str = "",
) -> Any:
    """The card's WebSocket commands, answered from the demo hub."""
    command = str(msg.get("type", "")).split("/", 1)[-1]
    for dev in hub.devices.values():
        dev.firmware_version = 116 if wifi in ("remote", "rollback") else 105
        if dev.engine.in_bed != (wifi == "occupied"):
            dev.engine.in_bed = wifi == "occupied"
            dev.engine._rev += 1  # the hub caches snapshots by this revision
    if mats == "quiet":
        first, second = list(hub.devices.values())[:2]
        first.last_seen = time.time() - 3 * 3600
        second.last_seen = 0.0
    if command in ("ble_scan_wifi", "change_wifi", "change_wifi_status"):
        return await _wifi_answer(hub, command, msg, wifi)
    if command == "get_sleep_data":
        # The real handler, given just enough of Home Assistant to find the hub.
        reply = _Reply()
        await ws_get_sleep_data.__wrapped__(_demo_hass(hub), reply, {"id": 1, **msg})
        if reply.error:
            raise web.HTTPBadRequest(text=reply.error[1])
        return reply.result
    if command == "get_sleep_history":
        reply = _Reply()
        await ws_get_sleep_history.__wrapped__(
            _demo_hass(hub), reply, {"id": 1, "nights": 365, "skip": 14, **msg}
        )
        if reply.error:
            raise web.HTTPBadRequest(text=reply.error[1])
        return reply.result
    if command == "list_devices":
        return {
            "devices": _devices(hub),
            "beds": _enrich_beds_with_persons(None, hub.list_beds()),
            "persons": [],
            "areas": AREAS,
            "hub": {"lan_host": "192.0.2.10", "tls_port": 8445, "http_port": 8085, "enable_http": True},
        }
    if command == "onboarding_discover":
        return _discover(hub, scenario)
    if command == "support_report":
        if report == "slow":
            await asyncio.sleep(3)
        if report == "fail":
            raise web.HTTPBadRequest(text="The OpenThings hub is not loaded.")
        return _support_report(hub, msg, scenario)
    if command == "onboarding_probe" and scenario == "probe_hang":
        _PROBE_CANCELLED.clear()
        await _PROBE_CANCELLED.wait()  # a real stuck check answers only when it is cancelled
        return {"ok": False, "needs_auth": False, "ble_address": str(msg.get("ble_address") or DEMO_BLE), "error_code": "cancelled"}
    if command == "onboarding_cancel_probe":
        _PROBE_CANCELLED.set()
        return {"ok": True, "cancelled": True}
    if command in _WIZARD_COMMANDS:
        return _wizard_answer(command, msg, scenario, hub)
    if command == "set_ui_setting":
        return hub.set_ui_setting(str(msg.get("setting", "")), msg.get("value"))
    return {}


def make_app(hub: OpenThingsHub) -> web.Application:
    async def ws(request: web.Request) -> web.Response:
        q = request.query
        return web.json_response(
            await _answer(hub, await request.json(), q.get("scenario", ""), q.get("report", ""), q.get("wifi", ""), q.get("mats", ""))
        )

    async def index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(HERE / "index.html")

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_post("/ws", ws)
    app.router.add_static("/openthings/", WWW)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--nights", type=int, default=21)
    parser.add_argument("--detail", action="store_true", help="add made-up detailed night data")
    args = parser.parse_args()
    hub = build_hub(args.nights)
    if args.detail:
        seed_detail_rows(hub)
    web.run_app(make_app(hub), host="127.0.0.1", port=args.port, print=lambda *_: None)


if __name__ == "__main__":
    main()
