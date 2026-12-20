"""Integration tests for OpenThings TLS 1.3 + HTTP Keep-Alive hub."""

from __future__ import annotations

import asyncio
import hashlib
import json
import ssl
import sys
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings.binary_sensor import (
    BINARY_DESCRIPTIONS,
    OpenThingsBinarySensor,
    OpenThingsSharedBedBinarySensor,
)
from custom_components.openthings.const import (
    CONF_PERSON_ENTITY_ID,
    MODEL_WBS05,
    MODEL_WSM02,
    normalize_person_entity_id,
)
from custom_components.openthings.entity import OpenThingsEntity
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.websocket_api import (
    _enrich_beds_with_persons,
    _list_ha_persons,
    _serialize_device_summary,
)


TEST_MAC = "aa:bb:cc:dd:ee:66"
TEST_SECRET = "synthetic_wsm02_factory_secret_1"
SCALE_MAC = "aa:bb:cc:dd:ee:92"
SCALE_SECRET = "synthetic_wbs05_factory_secret_2"


async def _raw_http_exchange(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    path: str,
    params: dict[str, object],
) -> tuple[dict[str, str], dict[str, object]]:
    body = urlencode(params).encode("ascii")
    req = (
        f"POST {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1\r\n"
        f"User-Agent: Mozilla/4.0\r\n"
        f"Content-Type: application/x-www-form-urlencoded\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: keep-alive\r\n\r\n"
    ).encode("ascii") + body
    writer.write(req)
    await writer.drain()

    status_line = await reader.readline()
    assert b"200 OK" in status_line, f"Bad status: {status_line!r}"
    headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        k, _, v = line.decode("ascii").partition(":")
        headers[k.strip().lower()] = v.strip()

    clen = int(headers["content-length"])
    payload = await reader.readexactly(clen)
    return headers, json.loads(payload.decode("utf-8"))


def test_tls13_keepalive_pipeline_and_hardware_switches(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = OpenThingsHub(
            None,
            lan_host="127.0.0.1",
            tls_port=0,
            http_port=0,
            enable_http=True,
            certs_dir=tmp_path / "certs",
            device_configs=[
                {
                    "mac": TEST_MAC,
                    "name": "Sleep 10",
                    "model": MODEL_WSM02,
                    "secret": TEST_SECRET,
                    "user_id": 42,
                    "user_name": "Alex",
                },
                {
                    "mac": SCALE_MAC,
                    "name": "Body Plus",
                    "model": MODEL_WBS05,
                    "secret": SCALE_SECRET,
                    "user_id": 42,
                    "user_name": "Alex",
                },
            ],
        )
        hub.set_hardware_setting(TEST_MAC, "microphone_snoring", False)
        hub.set_hardware_setting(TEST_MAC, "sensitive_presence", True)
        await hub.async_start()
        try:
            cert_file = tmp_path / "certs" / "server.pem"
            assert cert_file.exists()

            # Single TLS 1.3 connection executes full 7-request WSM02 Keep-Alive pipeline
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            ctx.maximum_version = ssl.TLSVersion.TLSv1_3

            reader, writer = await asyncio.open_connection(
                "127.0.0.1", hub.bound_tls_port, ssl=ctx
            )
            try:
                ssl_obj = writer.get_extra_info("ssl_object")
                assert ssl_obj.version() == "TLSv1.3"

                # 1. /once
                h1, r1 = await _raw_http_exchange(reader, writer, "/once", {"action": "get"})
                assert h1.get("connection") == "keep-alive"
                once = r1["body"]["once"]
                assert len(once) == 16

                # 2. /session?action=new (SHA-256)
                digest = hashlib.sha256(
                    f"{TEST_MAC}:{TEST_SECRET}:{once}".encode()
                ).hexdigest()
                h2, r2 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/session",
                    {
                        "action": "new",
                        "auth": TEST_MAC,
                        "hash": digest,
                        "currentfw": 100,
                        "hashmethod": "sha256",
                    },
                )
                assert h2.get("connection") == "keep-alive"
                sid = r2["body"]["sessionid"]
                assert len(sid) == 30
                assert "blc" not in r2["body"]["syp"]
                assert r2["body"]["ind"]["mm"] is True
                assert r2["body"]["ind"]["ps"] is True
                assert r2["body"]["ind"]["apnea"] is True
                assert r2["body"]["ind"]["highfreqsync"] is True
                assert r2["body"]["ind"]["livezcr"] is True

                # Toggle flags back and verify subsequent /session picks them up
                hub.set_hardware_setting(TEST_MAC, "microphone_snoring", True)
                hub.set_hardware_setting(TEST_MAC, "sensitive_presence", False)
                _, ro_t = await _raw_http_exchange(reader, writer, "/once", {"action": "get"})
                d_t = hashlib.sha256(
                    f"{TEST_MAC}:{TEST_SECRET}:{ro_t['body']['once']}".encode()
                ).hexdigest()
                _, r_t = await _raw_http_exchange(
                    reader,
                    writer,
                    "/session",
                    {
                        "action": "new",
                        "auth": TEST_MAC,
                        "hash": d_t,
                        "currentfw": 100,
                        "hashmethod": "sha256",
                    },
                )
                assert r_t["body"]["ind"]["mm"] is False
                assert r_t["body"]["ind"]["ps"] is False
                assert r_t["body"]["ind"]["livezcr"] is True
                assert "sp" in r_t["body"]
                assert r_t["body"]["sp"]["accountids"] == [42]
                assert r_t["body"]["sp"]["users"][0]["id"] == 42
                assert 1.0 <= r_t["body"]["sp"]["users"][0]["ht"] <= 2.5
                sid = r_t["body"]["sessionid"]

                # 3. /v2/event (real-time in_bed fire = type 74, telemetry 101 ignored)
                _, r3 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/event",
                    {"action": "fire", "sessionid": sid, "type": 74, "epoch": 1796605500},
                )
                assert r3["status"] == 0
                assert hub.devices[TEST_MAC].engine.in_bed is True

                _, r3_tel = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/event",
                    {"action": "fire", "sessionid": sid, "type": 101, "epoch": 1796605510},
                )
                assert r3_tel["status"] == 0
                assert hub.devices[TEST_MAC].engine.in_bed is True
                assert hub.devices[TEST_MAC].engine.last_presence_ts == 1796605500

                # 4. /maint?action=store&type=4 (CSV telemetry)
                csv_data = (
                    "userid,start_time,sleep_stage,sleep_stage_bef_rewrite,still_awake,"
                    "hr_median,rr_median,snoring,hrrr_gain,press_mean,mcu_temp,mic_rms,"
                    "breathing_event_probability,apnea_hypopnea_index,hrv_sdnn_1,hrv_rmssd,"
                    "afib_proba,mvt_score,hrv_quality_score\n"
                    "42,1796605560,2,2,0,54.5,14.0,0,255,4080,29.1,710,0,0,52,41,0,6,90"
                )
                _, r4 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/maint",
                    {"action": "store", "source": 1, "type": 4, "sessionid": sid, "data": csv_data},
                )
                assert r4["status"] == 0

                # 4b. /v2/event (real-time out_of_bed fire = type 75)
                _, r4b = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/event",
                    {"action": "fire", "sessionid": sid, "type": 75, "epoch": 1796605570},
                )
                assert r4b["status"] == 0
                assert hub.devices[TEST_MAC].engine.in_bed is False
                assert hub.devices[TEST_MAC].engine.last_presence_ts == 1796605570

                # 5. /v2/activity?action=store returns integer body.id
                _, r5 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/activity",
                    {"action": "store", "sessionid": sid, "startdate": 1796605500, "completed": 0},
                )
                aid = r5["body"]["id"]
                assert isinstance(aid, int) and aid > 0

                # 6. /v2/activity?action=update closes night session
                _, r6 = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/activity",
                    {
                        "action": "update",
                        "activityid": aid,
                        "sessionid": sid,
                        "enddate": 1796630700,
                        "completed": 1,
                        "sleep_deep": 6000,
                        "sleep_light": 14000,
                        "sleep_rem": 5400,
                    },
                )
                assert r6["status"] == 0

                # 6b. Remote one-shot X-Yow-Cmd header dispatch
                hub.queue_device_command(TEST_MAC, "reboot")
                h_cmd, r_cmd = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/event",
                    {"action": "fire", "sessionid": sid, "type": 101, "epoch": 1796605580},
                )
                assert r_cmd["status"] == 0
                assert h_cmd.get("x-yow-cmd") == "reboot"

                h_after, r_after = await _raw_http_exchange(
                    reader,
                    writer,
                    "/v2/event",
                    {"action": "fire", "sessionid": sid, "type": 101, "epoch": 1796605590},
                )
                assert r_after["status"] == 0
                assert "x-yow-cmd" not in h_after

                # 7. /session?action=delete
                _, r7 = await _raw_http_exchange(
                    reader, writer, "/session", {"action": "delete", "sessionid": sid}
                )
                assert r7["status"] == 0

                snap = hub.devices[TEST_MAC].engine.current_snapshot()
                # The mat is empty now: the night's reading is history, not a live heart rate.
                assert snap["heart_rate"] is None
                assert snap["average_heart_rate"] == 54.5
                assert snap["hrv_rmssd"] == 41
                assert snap["mat_temperature"] == 29.1
            finally:
                writer.close()
                await writer.wait_closed()

            # HTTP fallback: invalid hash rejection, MD5 compatibility, and WBS05 scale measure
            r_http, w_http = await asyncio.open_connection("127.0.0.1", hub.bound_http_port)
            try:
                _, ro = await _raw_http_exchange(r_http, w_http, "/cgi-bin/once", {"action": "get"})
                nonce2 = ro["body"]["once"]
                _, bad = await _raw_http_exchange(
                    r_http,
                    w_http,
                    "/cgi-bin/session",
                    {"action": "new", "auth": SCALE_MAC, "hash": "0" * 32},
                )
                assert bad["status"] != 0

                md5_hash = hashlib.md5(
                    f"{SCALE_MAC}:{SCALE_SECRET}:{nonce2}".encode()
                ).hexdigest()
                _, ok_scale = await _raw_http_exchange(
                    r_http,
                    w_http,
                    "/cgi-bin/session",
                    {"action": "new", "auth": SCALE_MAC, "hash": md5_hash, "currentfw": 100},
                )
                scale_sid = ok_scale["body"]["sessionid"]
                assert ok_scale["status"] == 0

                grps = json.dumps(
                    [
                        {
                            "date": 1796606000,
                            "measures": [
                                {"type": 1, "value": 74520, "unit": -3},
                                {"type": 6, "value": 182, "unit": -1},
                                {"type": 76, "value": 578, "unit": -1},
                            ],
                        }
                    ]
                )
                _, rm = await _raw_http_exchange(
                    r_http,
                    w_http,
                    "/cgi-bin/v2/measure",
                    {"action": "store", "sessionid": scale_sid, "measuregrps": grps},
                )
                assert rm["status"] == 0
                assert hub.devices[SCALE_MAC].scale_state["weight"] == 74.52
                assert hub.devices[SCALE_MAC].scale_state["fat_ratio"] == 18.2
                assert hub.devices[SCALE_MAC].scale_state["muscle_mass"] == 57.8

                # Session storage round-trip & stale sessionid resolution by unique userid
                hub._sessions["persisted_sid"] = TEST_MAC
                payload = hub._build_storage_payload()
                assert payload["sessions"].get("persisted_sid") == TEST_MAC

                class _FakeStore:
                    async def async_load(self):
                        return payload

                hub2 = OpenThingsHub(
                    None,
                    lan_host="127.0.0.1",
                    tls_port=0,
                    http_port=0,
                    enable_http=False,
                    device_configs=[
                        {
                            "mac": TEST_MAC,
                            "name": "Sleep 10",
                            "model": MODEL_WSM02,
                            "secret": TEST_SECRET,
                            "user_id": 42,
                            "user_name": "Alex",
                        }
                    ],
                    certs_dir=tmp_path / "certs",
                )
                hub2._store = _FakeStore()
                await hub2.async_load_storage()
                assert hub2._sessions.get("persisted_sid") == TEST_MAC

                hub._sessions.clear()
                _, r_stale = await _raw_http_exchange(
                    r_http,
                    w_http,
                    "/cgi-bin/v2/event",
                    {
                        "action": "fire",
                        "sessionid": "stale_sid",
                        "userid": 42,
                        "type": 74,
                        "epoch": 1796630800,
                    },
                )
                assert r_stale["status"] == 0
                assert hub.devices[TEST_MAC].engine.in_bed is True
                assert hub._sessions.get("stale_sid") == TEST_MAC
            finally:
                w_http.close()
                await w_http.wait_closed()
        finally:
            await hub.async_stop()

    asyncio.run(_run())


def test_person_linking_persistence_and_serialization(tmp_path: Path) -> None:
    from types import SimpleNamespace

    assert normalize_person_entity_id(" Person.Alex_Rivera ") == "person.alex_rivera"
    assert normalize_person_entity_id("light.kitchen") == ""
    assert normalize_person_entity_id("person.invalid space") == ""
    assert normalize_person_entity_id("") == ""

    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {
                "mac": TEST_MAC,
                "name": "Alex's Sleep Mat",
                "model": MODEL_WSM02,
                "secret": TEST_SECRET,
                "user_id": 42,
                "user_name": "Alex",
                CONF_PERSON_ENTITY_ID: "PERSON.Alex_Rivera",
                "bed_name": "Main Bed",
                "bed_side": "left",
            }
        ],
    )
    dev = hub.devices[TEST_MAC]
    assert dev.person_entity_id == "person.alex_rivera"
    assert dev.to_storage_dict()["person_entity_id"] == "person.alex_rivera"
    beds = hub.list_beds()
    assert beds[0]["members"][0]["person_entity_id"] == "person.alex_rivera"

    # Simulated hass with two person.* states
    st_alex = SimpleNamespace(
        entity_id="person.alex_rivera",
        state="home",
        attributes={"friendly_name": "Alex Rivera", "entity_picture": "/local/alex.png"},
    )
    st_sam = SimpleNamespace(
        entity_id="person.sam_lee",
        state="away",
        attributes={"friendly_name": "Sam Lee", "entity_picture": "/local/sam.png"},
    )
    state_map = {"person.alex_rivera": st_alex, "person.sam_lee": st_sam}
    fake_hass: Any = SimpleNamespace(
        states=SimpleNamespace(
            get=lambda eid: state_map.get(eid),
            async_all=lambda domain: [st_sam, st_alex] if domain == "person" else [],
        )
    )

    listed = _list_ha_persons(fake_hass)
    assert [p["entity_id"] for p in listed] == ["person.alex_rivera", "person.sam_lee"]

    summary = _serialize_device_summary(dev, fake_hass)
    assert summary["person_entity_id"] == "person.alex_rivera"
    assert summary["person_name"] == "Alex Rivera"
    assert summary["person_picture"] == "/local/alex.png"
    assert summary["person_state"] == "home"

    enriched = _enrich_beds_with_persons(fake_hass, beds)
    assert enriched[0]["members"][0]["person_picture"] == "/local/alex.png"

    bs = OpenThingsBinarySensor(hub, TEST_MAC, BINARY_DESCRIPTIONS[0])
    assert bs.extra_state_attributes == {"person_entity_id": "person.alex_rivera"}
    shared_bs = OpenThingsSharedBedBinarySensor(hub, "main_bed", "Main Bed", "anyone")
    assert shared_bs.extra_state_attributes is None

    # Storage round-trip restores person_entity_id into a fresh device without explicit cfg field
    stored_payload = hub._build_storage_payload()

    class _MemStore:
        async def async_load(self) -> dict[str, Any]:
            return stored_payload

        async def async_save(self, _d: Any) -> None:
            return None

        def async_delay_save(self, *_a: Any) -> None:
            return None

    hub2 = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        certs_dir=tmp_path / "certs2",
        device_configs=[{"mac": TEST_MAC, "name": "Alex's Sleep Mat", "model": MODEL_WSM02, "secret": TEST_SECRET}],
    )
    hub2._store = _MemStore()
    asyncio.run(hub2.async_load_storage())
    assert hub2.devices[TEST_MAC].person_entity_id == "person.alex_rivera"

    # Explicit empty string clears person link and binary sensor attribute
    hub.upsert_device({"mac": TEST_MAC, CONF_PERSON_ENTITY_ID: ""})
    assert dev.person_entity_id == ""
    assert bs.extra_state_attributes is None
    assert _serialize_device_summary(dev, fake_hass)["person_picture"] == ""

    # services.yaml send_command options strictly match supported firmware commands
    import yaml

    svc_doc = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "custom_components/openthings/services.yaml").read_text()
    )
    opts = set(svc_doc["send_command"]["fields"]["command"]["selector"]["select"]["options"])
    assert opts == {"reboot", "ble", "live"}



def test_pending_command_and_wifi_onboarding_translations(tmp_path: Path) -> None:
    from custom_components.openthings.binary_sensor import OpenThingsSharedBedBinarySensor
    from custom_components.openthings.const import MODEL_SCT01
    from custom_components.openthings.onboarding import classify_onboarding_error

    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        enable_http=False,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {
                "mac": TEST_MAC,
                "name": "Partner A Mat",
                "model": MODEL_WSM02,
                "secret": TEST_SECRET,
                "user_id": 42,
                "user_name": "Alex",
                "bed_name": "Master Bed",
                "bed_side": "left",
            },
            {
                "mac": "aa:bb:cc:dd:ee:77",
                "name": "Partner B Mat",
                "model": MODEL_WSM02,
                "secret": TEST_SECRET,
                "user_id": 43,
                "user_name": "Sam",
                "bed_name": "Master Bed",
                "bed_side": "right",
            },
            {
                "mac": "aa:bb:cc:dd:ee:88",
                "name": "Guest Bed Mat",
                "model": MODEL_WSM02,
                "secret": TEST_SECRET,
                "user_id": 44,
                "user_name": "Guest",
                "bed_name": "Guest Bed",
                "bed_side": "single",
            },
            {
                "mac": "aa:bb:cc:dd:ee:99",
                "name": "Thermo",
                "model": MODEL_SCT01,
                "secret": "thermo_secret",
            },
        ],
    )
    assert hub.get_pending_command(TEST_MAC) is None
    hub.queue_device_command(TEST_MAC, "reboot")
    assert hub.get_pending_command(TEST_MAC) == "reboot"

    code, _msg, _hint = classify_onboarding_error(TimeoutError("ble timed out"), "preflight")
    assert code == "ble_timeout"
    code2, _msg2, _hint2 = classify_onboarding_error(ValueError("bad firmware image"), "flashing")
    assert code2 == "firmware_missing"

    # list_beds groups shared beds with members & keeps single beds standalone
    beds = hub.list_beds()
    assert len(beds) == 2
    master = next(b for b in beds if b["bed_id"] == "master_bed")
    assert master["layout"] == "king"
    assert master["left_mac"] == TEST_MAC
    assert master["right_mac"] == "aa:bb:cc:dd:ee:77"
    assert len(master["members"]) == 2
    guest = next(b for b in beds if b["bed_id"] == "guest_bed")
    assert guest["layout"] == "single"

    # OpenThingsSharedBedBinarySensor calculates anyone/both occupancy accurately
    anyone = OpenThingsSharedBedBinarySensor(hub, "master_bed", "Master Bed", "anyone")
    both = OpenThingsSharedBedBinarySensor(hub, "master_bed", "Master Bed", "both")
    assert anyone.is_on is False
    assert both.is_on is False
    hub.devices[TEST_MAC].engine.ingest_event(74, 1796600000)
    assert anyone.is_on is True
    assert both.is_on is False
    hub.devices["aa:bb:cc:dd:ee:77"].engine.ingest_event(74, 1796600010)
    assert anyone.is_on is True
    assert both.is_on is True

    # Thermo SCT01 ingestion populates body_temperature & ambient_temperature
    hub._ingest_device_measures(
        hub.devices["aa:bb:cc:dd:ee:99"],
        {"measuregrps": json.dumps([{"date": 1796600000, "measures": [{"type": 71, "value": 3710, "unit": -2}, {"type": 12, "value": 224, "unit": -1}]}])},
    )
    assert hub.devices["aa:bb:cc:dd:ee:99"].thermo_state["body_temperature"] == 37.1
    assert hub.devices["aa:bb:cc:dd:ee:99"].thermo_state["ambient_temperature"] == 22.4

    comp_dir = Path(__file__).resolve().parents[1] / "custom_components" / "openthings"
    s_data = json.loads((comp_dir / "strings.json").read_text(encoding="utf-8"))
    t_data = json.loads((comp_dir / "translations" / "en.json").read_text(encoding="utf-8"))
    assert s_data == t_data
    assert "discover_ble" in s_data["options"]["step"]["init"]["menu_options"]
    assert "user" in s_data["config"]["step"]


def test_model_metadata_storage_device_info_and_summary(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = OpenThingsHub(
            None,
            lan_host="127.0.0.1",
            tls_port=0,
            http_port=0,
            enable_http=True,
            certs_dir=tmp_path / "certs",
            device_configs=[
                {
                    "mac": TEST_MAC,
                    "ble_mac": "AA:BB:CC:DD:EE:67",
                    "name": "Bedroom Sleep Mat",
                    "model": MODEL_WSM02,
                    "secret": TEST_SECRET,
                    "user_id": 42,
                    "user_name": "Alex",
                }
            ],
        )
        await hub.async_start()
        try:
            async def _post_http(path: str, params: dict[str, object]) -> dict[str, object]:
                body = urlencode(params).encode("ascii")
                reader, writer = await asyncio.open_connection("127.0.0.1", hub.bound_http_port)
                try:
                    req = (
                        f"POST {path} HTTP/1.1\r\n"
                        f"Host: 127.0.0.1\r\n"
                        f"Content-Type: application/x-www-form-urlencoded\r\n"
                        f"Content-Length: {len(body)}\r\n"
                        f"Connection: keep-alive\r\n\r\n"
                    ).encode("ascii") + body
                    writer.write(req)
                    await writer.drain()
                    await reader.readline()
                    headers: dict[str, str] = {}
                    while True:
                        line = await reader.readline()
                        if line in (b"\r\n", b"\n", b""):
                            break
                        k, _, v = line.decode("ascii").partition(":")
                        headers[k.strip().lower()] = v.strip()
                    raw = await reader.readexactly(int(headers["content-length"]))
                    return json.loads(raw.decode("utf-8"))
                finally:
                    writer.close()

            r_once = await _post_http("/once", {"action": "get"})
            once = r_once["body"]["once"]
            digest = hashlib.sha256(f"{TEST_MAC}:{TEST_SECRET}:{once}".encode()).hexdigest()
            r_sess = await _post_http(
                "/session",
                {
                    "action": "new",
                    "auth": TEST_MAC,
                    "hash": digest,
                    "currentfw": 103,
                    "hashmethod": "sha256",
                    "mfgid": "wsm02-mfg-001",
                    "model": MODEL_WSM02,
                },
            )
            sid = r_sess["body"]["sessionid"]
            await _post_http(
                "/v2/measure",
                {
                    "action": "storewamhf",
                    "sessionid": sid,
                    "measuregrps": json.dumps([{"model": MODEL_WSM02, "date": 1796605560, "measures": []}]),
                },
            )
        finally:
            await hub.async_stop()

        dev = hub.devices[TEST_MAC]
        dev.bootloader_version = 6
        assert dev.model == MODEL_WSM02
        assert dev.mfg_id == "wsm02-mfg-001"

        stored = dev.to_storage_dict()
        assert stored["model"] == MODEL_WSM02
        assert stored["bootloader_version"] == 6
        assert stored["mfg_id"] == "wsm02-mfg-001"

        summary = _serialize_device_summary(dev)
        assert summary["model"] == MODEL_WSM02
        assert summary["model_code"] == "WSM02"
        assert summary["bootloader_version"] == 6
        assert summary["mfg_id"] == "wsm02-mfg-001"

        ent = OpenThingsEntity(hub, TEST_MAC, "heart_rate")
        info = ent.device_info
        assert info["model_id"] == "WSM02"
        assert info["hw_version"] == "BL6"

    asyncio.run(_run())


def test_push_evidence_survives_restart(tmp_path: Path) -> None:
    cfg = {"mac": TEST_MAC, "name": "Mat", "model": MODEL_WSM02, "secret": TEST_SECRET, "user_id": 42}

    async def _post(hub: OpenThingsHub, path: str, params: dict[str, object]) -> dict[str, object]:
        body = urlencode(params).encode("ascii")
        reader, writer = await asyncio.open_connection("127.0.0.1", hub.bound_http_port)
        try:
            writer.write(
                (
                    f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    f"Content-Type: application/x-www-form-urlencoded\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                ).encode("ascii")
                + body
            )
            await writer.drain()
            raw = await reader.read()
            return json.loads(raw.split(b"\r\n\r\n", 1)[1].decode("utf-8"))
        finally:
            writer.close()

    async def _run() -> dict[str, Any]:
        hub = OpenThingsHub(
            None, lan_host="127.0.0.1", tls_port=0, http_port=0, enable_http=True,
            certs_dir=tmp_path / "certs", device_configs=[cfg],
        )
        await hub.async_start()
        try:
            once = (await _post(hub, "/once", {"action": "get"}))["body"]["once"]
            digest = hashlib.sha256(f"{TEST_MAC}:{TEST_SECRET}:{once}".encode()).hexdigest()
            sid = (
                await _post(
                    hub,
                    "/session",
                    {"action": "new", "auth": TEST_MAC, "hash": digest, "currentfw": 107, "hashmethod": "sha256"},
                )
            )["body"]["sessionid"]
            await _post(hub, "/v2/event", {"action": "fire", "sessionid": sid, "type": 74, "epoch": 1796605500})
            await _post(
                hub,
                "/v2/event",
                {
                    "action": "fire",
                    "sessionid": sid,
                    "type": 76,
                    "epoch": 1796605800,
                    "data": '{"a":10,"w":5,"hf":61234,"hm":40120,"mp":123456}',
                },
            )
        finally:
            await hub.async_stop()
        return hub._build_storage_payload()

    payload = asyncio.run(_run())

    class _MemStore:
        async def async_load(self) -> dict[str, Any]:
            return payload

        async def async_save(self, _d: Any) -> None:
            return None

        def async_delay_save(self, *_a: Any) -> None:
            return None

    hub2 = OpenThingsHub(None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "c2", device_configs=[cfg])
    hub2._store = _MemStore()
    asyncio.run(hub2.async_load_storage())
    evidence = _serialize_device_summary(hub2.devices[TEST_MAC])["sleep_push_evidence"]
    assert len(evidence) == 1
    assert evidence[0]["event"] == "asleep"
    assert evidence[0]["epoch"] == 1796605800
    assert evidence[0]["heap_min_free"] == 40120
    assert evidence[0]["mic_peak"] == 123456


def test_person_linking_persistence_and_serialization(tmp_path: Path) -> None:
    from types import SimpleNamespace

    assert normalize_person_entity_id(" Person.Alex_Rivera ") == "person.alex_rivera"
    assert normalize_person_entity_id("light.kitchen") == ""
    assert normalize_person_entity_id("person.invalid space") == ""
    assert normalize_person_entity_id("") == ""

    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {
                "mac": TEST_MAC,
                "name": "Alex's Sleep Mat",
                "model": MODEL_WSM02,
                "secret": TEST_SECRET,
                "user_id": 42,
                "user_name": "Alex",
                CONF_PERSON_ENTITY_ID: "PERSON.Alex_Rivera",
                "bed_name": "Main Bed",
                "bed_side": "left",
            }
        ],
    )
    dev = hub.devices[TEST_MAC]
    assert dev.person_entity_id == "person.alex_rivera"
    assert dev.to_storage_dict()["person_entity_id"] == "person.alex_rivera"
    beds = hub.list_beds()
    assert beds[0]["members"][0]["person_entity_id"] == "person.alex_rivera"

    # Simulated hass with two person.* states
    st_alex = SimpleNamespace(
        entity_id="person.alex_rivera",
        state="home",
        attributes={"friendly_name": "Alex Rivera", "entity_picture": "/local/alex.png"},
    )
    st_sam = SimpleNamespace(
        entity_id="person.sam_lee",
        state="away",
        attributes={"friendly_name": "Sam Lee", "entity_picture": "/local/sam.png"},
    )
    state_map = {"person.alex_rivera": st_alex, "person.sam_lee": st_sam}
    fake_hass: Any = SimpleNamespace(
        states=SimpleNamespace(
            get=lambda eid: state_map.get(eid),
            async_all=lambda domain: [st_sam, st_alex] if domain == "person" else [],
        )
    )

    listed = _list_ha_persons(fake_hass)
    assert [p["entity_id"] for p in listed] == ["person.alex_rivera", "person.sam_lee"]

    summary = _serialize_device_summary(dev, fake_hass)
    assert summary["person_entity_id"] == "person.alex_rivera"
    assert summary["person_name"] == "Alex Rivera"
    assert summary["person_picture"] == "/local/alex.png"
    assert summary["person_state"] == "home"

    enriched = _enrich_beds_with_persons(fake_hass, beds)
    assert enriched[0]["members"][0]["person_picture"] == "/local/alex.png"

    bs = OpenThingsBinarySensor(hub, TEST_MAC, BINARY_DESCRIPTIONS[0])
    assert bs.extra_state_attributes == {"person_entity_id": "person.alex_rivera"}
    shared_bs = OpenThingsSharedBedBinarySensor(hub, "main_bed", "Main Bed", "anyone")
    assert shared_bs.extra_state_attributes is None

    # Storage round-trip restores person_entity_id into a fresh device without explicit cfg field
    stored_payload = hub._build_storage_payload()

    class _MemStore:
        async def async_load(self) -> dict[str, Any]:
            return stored_payload

        async def async_save(self, _d: Any) -> None:
            return None

        def async_delay_save(self, *_a: Any) -> None:
            return None

    hub2 = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        certs_dir=tmp_path / "certs2",
        device_configs=[{"mac": TEST_MAC, "name": "Alex's Sleep Mat", "model": MODEL_WSM02, "secret": TEST_SECRET}],
    )
    hub2._store = _MemStore()
    asyncio.run(hub2.async_load_storage())
    assert hub2.devices[TEST_MAC].person_entity_id == "person.alex_rivera"

    # Explicit empty string clears person link and binary sensor attribute
    hub.upsert_device({"mac": TEST_MAC, CONF_PERSON_ENTITY_ID: ""})
    assert dev.person_entity_id == ""
    assert bs.extra_state_attributes is None
    assert _serialize_device_summary(dev, fake_hass)["person_picture"] == ""

    # services.yaml send_command options strictly match supported firmware commands
    import yaml

    svc_doc = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "custom_components/openthings/services.yaml").read_text()
    )
    opts = set(svc_doc["send_command"]["fields"]["command"]["selector"]["select"]["options"])
    assert opts == {"reboot", "ble", "live"}

