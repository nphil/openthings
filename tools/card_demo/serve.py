"""Serve the sleep card with made-up data for two sleepers on one bed.

For looking at the card in a browser without Home Assistant, and for the README
screenshots. Everything shown is generated here from a fixed seed: no real mat, no
real person, no Home Assistant is involved. The numbers go through the real hub code
(SleepEngine, dual-mat fusion, the card's own WebSocket handler), so the card shows
what it would show for such nights.

    uv run --no-project --python 3.14 \
        --with aiohttp,cryptography,voluptuous,homeassistant,pyyaml,bleak-retry-connector \
        python tools/card_demo/serve.py [--port 8099] [--nights 21]

Then open http://127.0.0.1:8099/ (add ?theme=dark for the dark theme).
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import os
import random
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from aiohttp import web

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from custom_components.openthings.const import BED_SIDE_LEFT, BED_SIDE_RIGHT, MODEL_WSM02  # noqa: E402
from custom_components.openthings.hub import OpenThingsHub  # noqa: E402
from custom_components.openthings.websocket_api import (  # noqa: E402
    _enrich_beds_with_persons,
    _serialize_device_summary,
    ws_get_sleep_data,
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
        dev.last_seen = now - 95 - 40 * n
        dev.last_ip = f"192.0.2.{21 + n}"  # documentation address range, not a real network
        dev.last_sync_latency_ms = 0.3
        dev.session_count = 40 + n
        hub._tick_sleep(dev)
    return hub


def _devices(hub: OpenThingsHub) -> list[dict[str, Any]]:
    return [
        {**_serialize_device_summary(dev, None, hub), "area_id": AREAS[0]["id"], "area_name": AREAS[0]["name"]}
        for dev in hub.devices.values()
    ]


def _discover(hub: OpenThingsHub) -> dict[str, Any]:
    first = next(iter(hub.devices.values()))
    return {
        "candidates": [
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
        ],
        "scanners": [{"source": "demo", "name": "Bedroom Proxy"}],
        "recommended_source": "demo",
        "beds": _enrich_beds_with_persons(None, hub.list_beds()),
        "persons": [],
        "areas": AREAS,
        "firmware_ready": True,
        "firmware": {"filename": "wsm02_yow_105.bin", "version": 105, "size": 923576, "sha256": ""},
        "hub_ready": True,
        "lan_host": "192.0.2.10",
    }


class _Reply:
    result: Any = None
    error: tuple[str, str] | None = None

    def send_result(self, _msg_id: int, result: Any = None) -> None:
        self.result = result

    def send_error(self, _msg_id: int, code: str, message: str) -> None:
        self.error = (code, message)


async def _answer(hub: OpenThingsHub, msg: dict[str, Any]) -> Any:
    """The card's WebSocket commands, answered from the demo hub."""
    command = str(msg.get("type", "")).split("/", 1)[-1]
    if command == "get_sleep_data":
        # The real handler, given just enough of Home Assistant to find the hub.
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_entries=lambda _domain: [SimpleNamespace(runtime_data=hub)]),
            states=None,
        )
        reply = _Reply()
        await ws_get_sleep_data.__wrapped__(hass, reply, {"id": 1, **msg})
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
        return _discover(hub)
    if command == "set_ui_setting":
        return hub.set_ui_setting(str(msg.get("setting", "")), msg.get("value"))
    return {}


def make_app(hub: OpenThingsHub) -> web.Application:
    async def ws(request: web.Request) -> web.Response:
        return web.json_response(await _answer(hub, await request.json()))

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
    args = parser.parse_args()
    web.run_app(make_app(build_hub(args.nights)), host="127.0.0.1", port=args.port, print=lambda *_: None)


if __name__ == "__main__":
    main()
