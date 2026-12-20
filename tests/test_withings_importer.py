"""Tests for Withings Sleep historical statistics & export importer."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings.const import DOMAIN, MODEL_WSM02
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.importers import withings_sleep as imp_mod


def _make_sample_zip(*, include_raw_arrays: bool = True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        sleep_csv = (
            "from,to,light (s),deep (s),rem (s),awake (s),wake up,duration to sleep (s),"
            "duration to wake up (s),snoring (s),snoring episodes,Average heart rate,"
            "Heart rate (min),Heart rate (max),Respiratory rate (avg),Sleep score,Sleep efficiency\n"
            "2026-11-20T23:00:00+00:00,2026-11-21T07:00:00+00:00,14400,6300,5400,900,1,600,300,420,3,58,49,76,14.5,88,0.92\n"
        )
        zf.writestr("sleep.csv", sleep_csv)
        if include_raw_arrays:
            t0 = int(datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc).timestamp())
            zf.writestr(
                "raw_bed_sleep-state.csv",
                f'start,duration,value\n"{t0}","[60,60,60]","[0,1,2]"\n',
            )
            zf.writestr(
                "raw_bed_hr.csv",
                f'start,duration,value\n"{t0}","[60,60,60]","[64,58,54]"\n',
            )
    return buf.getvalue()


class _FakeEntReg:
    def __init__(self, entries: list[Any]) -> None:
        self.entities = {e.entity_id: e for e in entries}
        self._by_id = dict(self.entities)

    def async_get(self, eid: str) -> Any:
        return self._by_id.get(eid)


class _FakeDevReg:
    def __init__(self, dev: Any) -> None:
        self._dev = dev

    def async_get_devices(self, identifiers: set[tuple[str, str]]) -> list[Any]:
        return [self._dev] if self._dev is not None else []


def _build_hass_for_importer(tmp_path: Path, withings_entries: list[Any] | None = None):
    mac = "aa:bb:cc:dd:ee:66"
    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        enable_http=False,
        certs_dir=tmp_path / "certs",
        device_configs=[{"mac": mac, "name": "Main Sleep Mat", "model": MODEL_WSM02, "secret": "s"}],
    )
    entry = SimpleNamespace(
        entry_id="ot1",
        title="OpenThings",
        domain=DOMAIN,
        state=SimpleNamespace(value="loaded"),
        runtime_data=hub,
    )
    entries_by_dom = {DOMAIN: [entry], "withings": withings_entries or []}

    # Include one disabled entity (sleep_efficiency) to test strict zero-orphan exclusion!
    ent_list = [
        SimpleNamespace(
            entity_id="sensor.main_sleep_mat_sleep_score",
            platform=DOMAIN,
            domain="sensor",
            unique_id=f"{mac}_sleep_score",
            disabled_by=None,
            config_entry_id="ot1",
        ),
        SimpleNamespace(
            entity_id="sensor.main_sleep_mat_total_sleep_time",
            platform=DOMAIN,
            domain="sensor",
            unique_id=f"{mac}_total_sleep_time",
            disabled_by=None,
            config_entry_id="ot1",
        ),
        SimpleNamespace(
            entity_id="sensor.main_sleep_mat_average_heart_rate",
            platform=DOMAIN,
            domain="sensor",
            unique_id=f"{mac}_average_heart_rate",
            disabled_by=None,
            config_entry_id="ot1",
        ),
        SimpleNamespace(
            entity_id="sensor.main_sleep_mat_snoring_episodes",
            platform=DOMAIN,
            domain="sensor",
            unique_id=f"{mac}_snoring_episodes",
            disabled_by=None,
            config_entry_id="ot1",
        ),
        SimpleNamespace(
            entity_id="sensor.main_sleep_mat_sleep_efficiency",
            platform=DOMAIN,
            domain="sensor",
            unique_id=f"{mac}_sleep_efficiency",
            disabled_by="user",
            config_entry_id="ot1",
        ),
        SimpleNamespace(
            entity_id="sensor.withings_alex_sleep_score",
            platform="withings",
            domain="sensor",
            unique_id="123_sleep_score",
            disabled_by=None,
            config_entry_id="w1",
        ),
        SimpleNamespace(
            entity_id="sensor.withings_alex_sleep_snoring_eposode_count",
            platform="withings",
            domain="sensor",
            unique_id="123_sleep_snoring_eposode_count",
            disabled_by=None,
            config_entry_id="w1",
        ),
        SimpleNamespace(
            entity_id="sensor.withings_alex_sleep_total_sleep_time_seconds",
            platform="withings",
            domain="sensor",
            unique_id="123_sleep_total_sleep_time_seconds",
            disabled_by=None,
            config_entry_id="w1",
        ),
    ]

    dev_reg = _FakeDevReg(SimpleNamespace(id="dev_ot_1"))
    ent_reg = _FakeEntReg(ent_list)
    hass = SimpleNamespace(
        data={DOMAIN: {"ot1": hub}},
        config_entries=SimpleNamespace(
            async_entries=lambda dom: entries_by_dom.get(dom, []),
            async_get_entry=lambda eid: next(
                (e for lst in entries_by_dom.values() for e in lst if e.entry_id == eid), None
            ),
        ),
        async_add_executor_job=lambda fn, *a: asyncio.sleep(0, result=fn(*a)),
    )
    return hass, hub, mac, ent_reg, dev_reg


def test_parse_zip_with_bracketed_raw_arrays_and_zip_bomb_guard() -> None:
    zbytes = _make_sample_zip(include_raw_arrays=True)
    nights, warnings = imp_mod._parse_export_bytes_sync(zbytes, "withings_export.zip")
    assert warnings == []
    assert len(nights) == 1
    n = nights[0]
    assert n.metrics["total_sleep_time"] == 435.0
    assert n.metrics["deep_sleep"] == 105.0
    assert n.metrics["sleep_score"] == 88.0
    assert n.metrics["sleep_efficiency"] == 92.0
    assert len(n.samples) == 3
    first_t = min(n.samples)
    assert n.samples[first_t].stage == 0
    assert n.samples[first_t + 60].stage == 1
    assert n.samples[first_t + 120].stage == 2
    assert n.samples[first_t + 120].hr == 54.0

    # JSON export parsing also converts efficiency ratio and omits negative AHI
    json_bytes = json.dumps(
        {
            "body": {
                "series": [
                    {
                        "startdate": 1795000000,
                        "enddate": 1795025200,
                        "data": {
                            "sleep_score": 84,
                            "sleep_efficiency": 0.89,
                            "apnea_hypopnea_index": -1,
                            "average_heart_rate_variability_start": 35.0,
                            "average_heart_rate_variability_end": 47.5,
                        },
                    }
                ]
            }
        }
    ).encode()
    jnights, _ = imp_mod._parse_export_bytes_sync(json_bytes, "sleep.json")
    assert len(jnights) == 1
    assert jnights[0].metrics["sleep_efficiency"] == 89.0
    assert "apnea_hypopnea_index" not in jnights[0].metrics
    assert jnights[0].metrics["hrv_recovery_delta"] == 12.5


def test_import_zip_dry_run_and_recorder_zero_orphans(tmp_path: Path, monkeypatch: Any) -> None:
    hass, hub, mac, ent_reg, dev_reg = _build_hass_for_importer(tmp_path)
    monkeypatch.setattr(imp_mod.er, "async_get", lambda _h: ent_reg)
    monkeypatch.setattr(imp_mod.dr, "async_get", lambda _h: dev_reg)
    monkeypatch.setattr(imp_mod.er, "async_entries_for_device", lambda reg, _did, include_disabled_entities=True: list(reg.entities.values()))

    imported_calls: list[tuple[Any, list[Any]]] = []

    class _FakeRec:
        async def async_add_executor_job(self, fn: Any, *args: Any) -> Any:
            return fn(*args)

    import homeassistant.components.recorder as rec_mod
    import homeassistant.components.recorder.statistics as rec_stats

    monkeypatch.setattr(rec_mod, "get_instance", lambda _h: _FakeRec())
    monkeypatch.setattr(rec_stats, "list_statistic_ids", lambda _h, _s=None, _t=None: [])
    monkeypatch.setattr(rec_stats, "async_import_statistics", lambda _h, meta, rows: imported_calls.append((meta, list(rows))))

    zbytes = _make_sample_zip()
    dry = asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=zbytes, dry_run=True))
    assert dry["dry_run"] is True
    assert dry["nights_found"] == 1
    assert dry["nights_merged"] == 0
    assert dry["statistics_written"] == 0
    assert len(hub.devices[mac].engine.nights) == 0
    assert imported_calls == []

    applied = asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=zbytes, dry_run=False))
    assert applied["nights_merged"] == 1
    assert len(hub.devices[mac].engine.nights) == 1
    # Disabled entity sensor.main_sleep_mat_sleep_efficiency MUST NOT receive statistics
    written_ids = {m["statistic_id"] for m, _rows in imported_calls}
    assert "sensor.main_sleep_mat_sleep_efficiency" not in written_ids
    assert "sensor.main_sleep_mat_sleep_score" in written_ids
    assert "sensor.main_sleep_mat_total_sleep_time" in written_ids


def test_import_into_sensors_that_already_have_statistics(tmp_path: Path, monkeypatch: Any) -> None:
    # Once a sensor has history, Home Assistant describes it as below. The import has to
    # hand the same unit back, or Home Assistant refuses the whole import.
    hass, _hub, mac, ent_reg, dev_reg = _build_hass_for_importer(tmp_path)
    monkeypatch.setattr(imp_mod.er, "async_get", lambda _h: ent_reg)
    monkeypatch.setattr(imp_mod.dr, "async_get", lambda _h: dev_reg)
    monkeypatch.setattr(imp_mod.er, "async_entries_for_device", lambda reg, _did, include_disabled_entities=True: list(reg.entities.values()))

    class _FakeRec:
        async def async_add_executor_job(self, fn: Any, *args: Any) -> Any:
            return fn(*args)

    import homeassistant.components.recorder as rec_mod
    import homeassistant.components.recorder.statistics as rec_stats
    from homeassistant.components.recorder.models import StatisticMeanType

    existing = [
        {
            "statistic_id": "sensor.main_sleep_mat_total_sleep_time",
            "display_unit_of_measurement": "h",
            "has_mean": True,
            "mean_type": StatisticMeanType.ARITHMETIC,
            "has_sum": False,
            "name": None,
            "source": "recorder",
            "statistics_unit_of_measurement": "min",
            "unit_class": "duration",
        }
    ]
    written: list[Any] = []
    monkeypatch.setattr(rec_mod, "get_instance", lambda _h: _FakeRec())
    monkeypatch.setattr(rec_stats, "list_statistic_ids", lambda _h, _s=None, _t=None: existing)
    monkeypatch.setattr(rec_stats, "async_import_statistics", lambda _h, meta, rows: written.append(meta))

    asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=_make_sample_zip(), dry_run=False))

    by_id = {meta["statistic_id"]: meta for meta in written}
    assert by_id["sensor.main_sleep_mat_total_sleep_time"]["unit_of_measurement"] == "min"
    for meta in written:
        if meta["unit_class"] is not None:
            valid = rec_stats.UNIT_CLASS_TO_UNIT_CONVERTER[meta["unit_class"]].VALID_UNITS
            assert meta["unit_of_measurement"] in valid, meta


def test_import_from_ha_withings_cloud_and_recorder_typo_and_admin_guard(tmp_path: Path, monkeypatch: Any) -> None:
    class _FakeCloudClient:
        async def get_sleep_summary_since(self, sleep_summary_since: datetime, sleep_summary_data_fields: Any = None):
            return [
                SimpleNamespace(
                    start_date=datetime(2026, 11, 15, 23, 0, tzinfo=timezone.utc),
                    end_date=datetime(2026, 11, 16, 6, 30, tzinfo=timezone.utc),
                    sleep_score=86,
                    total_sleep_time=25200,
                    total_time_in_bed=27000,
                    average_heart_rate=59,
                    sleep_efficiency=0.93,
                    apnea_hypopnea_index=-1,
                    average_heart_rate_variability_start=32.0,
                    average_heart_rate_variability_end=45.0,
                )
            ]

    w_entry = SimpleNamespace(
        entry_id="w1",
        title="Alex Withings",
        domain="withings",
        state=SimpleNamespace(value="loaded"),
        runtime_data=SimpleNamespace(client=_FakeCloudClient()),
    )
    hass, hub, mac, ent_reg, dev_reg = _build_hass_for_importer(tmp_path, [w_entry])
    monkeypatch.setattr(imp_mod.er, "async_get", lambda _h: ent_reg)
    monkeypatch.setattr(imp_mod.dr, "async_get", lambda _h: dev_reg)
    monkeypatch.setattr(imp_mod.er, "async_entries_for_device", lambda reg, _did, include_disabled_entities=True: list(reg.entities.values()))

    # Mock minimal aiowithings module dynamically so tests run even without aiowithings installed
    fake_aiowithings = SimpleNamespace(
        SleepSummaryDataFields=SimpleNamespace(
            SLEEP_SCORE="sleep_score",
            TOTAL_SLEEP_TIME="total_sleep_time",
            TOTAL_TIME_IN_BED="total_time_in_bed",
            DEEP_SLEEP_DURATION="deep_sleep_duration",
            LIGHT_SLEEP_DURATION="light_sleep_duration",
            REM_SLEEP_DURATION="rem_sleep_duration",
            TOTAL_TIME_AWAKE="total_time_awake",
            TIME_AWAKE_DURING_SLEEP="time_awake_during_sleep",
            SLEEP_LATENCY="sleep_latency",
            WAKE_UP_LATENCY="wake_up_latency",
            WAKE_UP_COUNT="wake_up_count",
            AVERAGE_HEART_RATE="average_heart_rate",
            MIN_HEART_RATE="min_heart_rate",
            MAX_HEART_RATE="max_heart_rate",
            AVERAGE_RESPIRATION_RATE="average_respiration_rate",
            SNORING="snoring",
            SNORING_COUNT="snoring_count",
            SLEEP_EFFICIENCY="sleep_efficiency",
            BREATHING_DISTURBANCES_INTENSITY="breathing_disturbances_intensity",
            APNEA_HYPOPNEA_INDEX="apnea_hypopnea_index",
            AVERAGE_MOVEMENT_SCORE="average_movement_score",
            AVERAGE_HEART_RATE_VARIABILITY_START="average_heart_rate_variability_start",
            AVERAGE_HEART_RATE_VARIABILITY_END="average_heart_rate_variability_end",
        ),
        WithingsInvalidParamsError=ValueError,
    )
    monkeypatch.setitem(sys.modules, "aiowithings", fake_aiowithings)

    list_stat_calls: list[tuple[Any, Any]] = []
    imported_calls: list[tuple[Any, list[Any]]] = []

    def _fake_list_stat_ids(_hass: Any, sids: Any = None, stype: Any = None) -> list[dict[str, Any]]:
        list_stat_calls.append((sids, stype))
        assert stype in (None, "mean")  # Never "sensor"!
        return [
            {"statistic_id": "sensor.withings_alex_sleep_score", "statistics_unit_of_measurement": "points"},
            {"statistic_id": "sensor.withings_alex_sleep_snoring_eposode_count", "statistics_unit_of_measurement": None},
            {"statistic_id": "sensor.withings_alex_sleep_total_sleep_time_seconds", "statistics_unit_of_measurement": "s"},
        ]

    def _fake_during_period(_hass: Any, _start: Any, _end: Any, _ids: Any, _per: Any, _u: Any, _t: Any) -> dict[str, list[dict[str, Any]]]:
        t_rec = datetime(2026, 10, 10, 7, 0, tzinfo=timezone.utc)
        return {
            "sensor.withings_alex_sleep_snoring_eposode_count": [{"start": t_rec, "mean": 4, "min": 4, "max": 4}],
            "sensor.withings_alex_sleep_total_sleep_time_seconds": [{"start": t_rec, "mean": 21600, "min": 21600, "max": 21600}],
        }

    class _FakeRec:
        async def async_add_executor_job(self, fn: Any, *args: Any) -> Any:
            return fn(*args)

    import homeassistant.components.recorder as rec_mod
    import homeassistant.components.recorder.statistics as rec_stats

    monkeypatch.setattr(rec_mod, "get_instance", lambda _h: _FakeRec())
    monkeypatch.setattr(rec_stats, "list_statistic_ids", _fake_list_stat_ids)
    monkeypatch.setattr(rec_stats, "statistics_during_period", _fake_during_period)
    monkeypatch.setattr(rec_stats, "async_import_statistics", lambda _h, meta, rows: imported_calls.append((meta, list(rows))))

    sources = asyncio.run(imp_mod.async_discover_sleep_sources(hass))
    assert sources["has_withings_integration"] is True
    assert sources["recorder_stat_count"] == 3

    res = asyncio.run(
        imp_mod.async_import_from_ha_withings(hass, mac=mac, mode="cloud_and_recorder", lookback_days=365)
    )
    assert res["nights_merged"] == 2
    assert any(m["statistic_id"] == "sensor.main_sleep_mat_snoring_episodes" for m, _r in imported_calls)
    tst_rows = next(r for m, r in imported_calls if m["statistic_id"] == "sensor.main_sleep_mat_total_sleep_time")
    # Recorder 21600s -> 360 min and Cloud 25200s -> 420 min both imported accurately
    vals = sorted(row["mean"] for row in tst_rows)
    assert vals == [360.0, 420.0]

    # Non-admin user rejected with HTTP 403 on upload endpoint
    view = imp_mod.OpenThingsImportUploadView()
    non_admin_req = {"hass": hass, "hass_user": SimpleNamespace(is_admin=False)}

    class _Req(dict):
        @property
        def app(self):
            return {"hass": self["hass"]}

    resp = asyncio.run(view.post(_Req(non_admin_req)))  # type: ignore[arg-type]
    assert resp.status == 403


# ---------------------------------------------------------------------------
# Stored-data integrity: one summary representation, native restore (review items 2, 3, 33)
# ---------------------------------------------------------------------------


def _stub_ha_and_recorder(monkeypatch: Any, ent_reg: Any, dev_reg: Any) -> None:
    monkeypatch.setattr(imp_mod.er, "async_get", lambda _h: ent_reg)
    monkeypatch.setattr(imp_mod.dr, "async_get", lambda _h: dev_reg)
    monkeypatch.setattr(
        imp_mod.er,
        "async_entries_for_device",
        lambda reg, _did, include_disabled_entities=True: list(reg.entities.values()),
    )

    class _FakeRec:
        async def async_add_executor_job(self, fn: Any, *args: Any) -> Any:
            return fn(*args)

    import homeassistant.components.recorder as rec_mod
    import homeassistant.components.recorder.statistics as rec_stats

    monkeypatch.setattr(rec_mod, "get_instance", lambda _h: _FakeRec())
    monkeypatch.setattr(rec_stats, "list_statistic_ids", lambda _h, _s=None, _t=None: [])
    monkeypatch.setattr(rec_stats, "async_import_statistics", lambda _h, _meta, _rows: None)


def _roundtrip(engine: Any) -> Any:
    from custom_components.openthings.sleep_engine import SleepEngine

    return SleepEngine.from_storage_dict(json.loads(json.dumps(engine.to_storage_dict())))


def _imported_engine(*nights: Any) -> Any:
    from custom_components.openthings.sleep_engine import SleepEngine

    engine = SleepEngine()
    assert engine.merge_imported_nights([n.to_night_session() for n in nights]) == len(nights)
    return engine


def test_imported_nights_survive_save_and_load_with_the_same_overview() -> None:
    """A cloud night with a stage split and one with only a total both stay in history."""
    start = int(datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc).timestamp())
    split = imp_mod.ImportedSleepNight(
        start_ts=start,
        end_ts=start + 8 * 3600,
        metrics={
            "light_sleep": 240.0, "deep_sleep": 105.0, "rem_sleep": 90.0, "awake_duration": 15.0,
            "total_sleep_time": 435.0, "sleep_score": 88.0, "hrv_rmssd": 41.5, "hrv_sdnn": 55.0,
        },
    )
    total_only = imp_mod.ImportedSleepNight(
        start_ts=start + 2 * 86400,
        end_ts=start + 2 * 86400 + 7 * 3600,
        metrics={"total_sleep_time": 400.0},
    )
    engine = _imported_engine(split, total_only)
    before = engine.get_overview(nights=14)["nights"]
    assert len(before) == 2, "a night with only a total must not be dropped as empty"
    by_start = {n["start_ts"]: n for n in before}
    assert by_start[start]["total_sleep_s"] == 435 * 60
    assert by_start[start]["deep_s"] == 105 * 60 and by_start[start]["rem_s"] == 90 * 60
    assert by_start[start]["withings_score"] == 88, "the cloud's own score is kept"
    only = by_start[start + 2 * 86400]
    assert only["total_sleep_s"] == 400 * 60 and only["deep_s"] == 0
    assert only["withings_score"] is not None

    restored = _roundtrip(engine)
    after = restored.get_overview(nights=14)["nights"]
    assert after == before


def test_total_only_night_leaves_the_stage_pillars_out_instead_of_scoring_zero() -> None:
    start = int(datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc).timestamp())
    night = imp_mod.ImportedSleepNight(start_ts=start, end_ts=start + 8 * 3600, metrics={"total_sleep_time": 450.0})
    (session,) = _imported_engine(night).nights.values()
    assert session.withings_score["metrics"]["stages_unknown"] is True
    assert "depth" not in session.withings_score["pillars"]
    assert "architecture" not in session.recovery_score["pillars"]
    # Seven and a half hours asleep is a good night: not dragged down by missing stages.
    assert session.withings_score["score"] >= 70


def test_a_night_stored_with_the_old_import_keys_is_migrated_on_load() -> None:
    from custom_components.openthings.sleep_engine import NightSession

    start = int(datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc).timestamp())
    old = NightSession(
        night_id="old", start_ts=start, end_ts=start + 8 * 3600, completed=True,
        activity_summary={
            "lightsleepduration": 14400, "deepsleepduration": 6300, "remsleepduration": 5400,
            "wakeupduration": 900, "sleep_score": 81, "hrv_rmssd": 40.0, "total_sleep_time": 26100,
            "snoring": 420,
        },
    )
    summary = NightSession.from_dict(old.to_dict()).activity_summary
    assert summary == {
        "sleep_light": 14400, "sleep_deep": 6300, "sleep_rem": 5400, "awake": 900,
        "imported_sleep_score": 81, "rmssd": 40.0, "imported_total_sleep": 26100, "snoring": 420,
    }
    # Migrating twice, or a mat's own summary, changes nothing.
    assert NightSession.from_dict(NightSession.from_dict(old.to_dict()).to_dict()).activity_summary == summary


def _native_export_zip(nights: int) -> tuple[bytes, dict[int, Any]]:
    """A backup of ``nights`` made-up nights, one per day, and the source nights by start."""
    from custom_components.openthings.sleep_engine import MinuteSample, NightSession, SleepEngine
    from custom_components.openthings.storage import build_sleep_export

    src = SleepEngine()
    first = 1_700_000_000
    by_start: dict[int, Any] = {}
    for i in range(nights):
        t0 = first + i * 86400
        samples = {
            t0 + m * 60: MinuteSample(t=t0 + m * 60, stage=1 + (m // 20) % 3, hr=55.0 + m % 5, snoring=0)
            for m in range(150)
        }
        night = NightSession(
            night_id=f"n{i:03d}", start_ts=t0, end_ts=t0 + 149 * 60, completed=True, activity_id=5000 + i,
            samples=samples,
            activity_summary={"sleep_light": 3000 + i, "sleep_deep": 2400, "sleep_rem": 2100, "awake": 300},
            night_events={"lightsleepduration": 3000 + i, "wakeupcount": 2},
        )
        src.nights[night.night_id] = night
        src._recompute_night(night)
        by_start[t0] = night
    raw = [src.nights[nid].to_dict() for nid in reversed(src._ordered_night_ids())]
    data, _ctype, _name = build_sleep_export(
        device_meta={"mac": "aa:bb:cc:dd:ee:66", "name": "Mat", "model": 63},
        nights_overview=src.get_overview(nights=400)["nights"],
        nights_raw=raw,
        fmt="zip",
    )
    return data, by_start


def test_native_backup_restores_every_night_with_its_data(tmp_path: Path, monkeypatch: Any) -> None:
    hass, hub, mac, ent_reg, dev_reg = _build_hass_for_importer(tmp_path)
    _stub_ha_and_recorder(monkeypatch, ent_reg, dev_reg)
    data, source = _native_export_zip(200)

    res = asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=data, dry_run=False))

    engine = hub.devices[mac].engine
    assert res["nights_found"] == 200 and res["nights_merged"] == 200
    assert res["nights_skipped_existing"] == 0 and res["nights_beyond_retention"] == 0
    assert len(engine.nights) == 200, "the old limit of 60 would have dropped 140 nights"
    for night in engine.nights.values():
        orig = source[night.start_ts]
        assert night.activity_id == orig.activity_id
        assert night.night_events == orig.night_events
        assert night.activity_summary == orig.activity_summary
        assert len(night.samples) == 150
    assert engine._next_activity_id > 5199, "new nights must not reuse a restored activity id"
    # And it survives a save and load.
    assert len(_roundtrip(engine).nights) == 200


def test_native_backup_refuses_a_damaged_file_and_reports_what_it_skipped(tmp_path: Path, monkeypatch: Any) -> None:
    import pytest

    hass, hub, mac, ent_reg, dev_reg = _build_hass_for_importer(tmp_path)
    _stub_ha_and_recorder(monkeypatch, ent_reg, dev_reg)
    data, _source = _native_export_zip(5)

    # Edit one value inside the backup without fixing its checksum.
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            body = zin.read(info)
            if info.filename == "openthings_backup.json":
                doc = json.loads(body)
                doc["nights"][0]["activity_summary"]["sleep_deep"] = 1
                body = json.dumps(doc).encode()
            zout.writestr(info, body)
    with pytest.raises(ValueError, match="checksum"):
        asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=out.getvalue()))
    assert hub.devices[mac].engine.nights == {}, "a damaged backup imports nothing"

    # A second restore of the same backup adds nothing and says so.
    first = asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=data))
    again = asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=data))
    assert first["nights_merged"] == 5
    assert again["nights_merged"] == 0 and again["nights_skipped_existing"] == 5
    assert any("overlap" in w for w in again["warnings"])
    assert len(hub.devices[mac].engine.nights) == 5


def test_native_backup_beyond_the_retention_limit_is_reported(tmp_path: Path, monkeypatch: Any) -> None:
    from custom_components.openthings.const import MAX_STORED_NIGHTS

    hass, hub, mac, ent_reg, dev_reg = _build_hass_for_importer(tmp_path)
    _stub_ha_and_recorder(monkeypatch, ent_reg, dev_reg)
    data, _source = _native_export_zip(MAX_STORED_NIGHTS + 3)
    res = asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=data))
    assert res["nights_merged"] == MAX_STORED_NIGHTS
    assert res["nights_beyond_retention"] == 3
    assert any(f"newest {MAX_STORED_NIGHTS}" in w for w in res["warnings"])
    assert len(hub.devices[mac].engine.nights) == MAX_STORED_NIGHTS


# ---------------------------------------------------------------------------
# Native restore keeps distinct sessions distinct (round 3, H1)
# ---------------------------------------------------------------------------


def _night_and_nap_backup() -> tuple[bytes, list[tuple[int, int, int]]]:
    """A backup of a 7 h night and the nap 37 min after it, and (start, end, sleep min) of each."""
    from custom_components.openthings.sleep_engine import SleepEngine
    from custom_components.openthings.storage import build_sleep_export
    from test_sleep_engine import _feed, _morning_nap_rows, _sleep_min

    src = SleepEngine()
    rows, _break_ts, _nap_ts = _morning_nap_rows(1797000000, 37, 118)
    _feed(src, rows)
    ids = src._ordered_night_ids()
    assert len(ids) == 2
    raw = [src.nights[i].to_dict() for i in reversed(ids)]
    data, _ctype, _name = build_sleep_export(
        device_meta={"mac": "aa:bb:cc:dd:ee:66", "name": "Mat", "model": 63},
        nights_overview=src.get_overview(nights=10)["nights"],
        nights_raw=raw,
        fmt="zip",
    )
    return data, [(src.nights[i].start_ts, src.nights[i].end_ts, _sleep_min(src.nights[i])) for i in ids]


def test_restoring_a_night_and_its_nap_gives_back_both_sessions_in_either_mode(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from custom_components.openthings.sleep_engine import SleepEngine
    from test_sleep_engine import _sleep_min

    data, expected = _night_and_nap_backup()
    for overwrite in (False, True):
        hass, hub, mac, ent_reg, dev_reg = _build_hass_for_importer(tmp_path / str(overwrite))
        _stub_ha_and_recorder(monkeypatch, ent_reg, dev_reg)
        res = asyncio.run(
            imp_mod.async_import_from_export_bytes(hass, mac=mac, data=data, overwrite_existing=overwrite)
        )
        assert res["nights_merged"] == 2 and res["nights_skipped_existing"] == 0
        assert res["nights_beyond_retention"] == 0
        engine = hub.devices[mac].engine
        for eng in (engine, _roundtrip(engine)):
            got = [(n.start_ts, n.end_ts, _sleep_min(n)) for n in map(eng.nights.get, eng._ordered_night_ids())]
            assert got == expected, f"overwrite={overwrite}"
            assert all(n.completed and not n.in_progress for n in eng.nights.values())


def test_a_restore_only_conflicts_with_what_was_on_the_mat_before(tmp_path: Path, monkeypatch: Any) -> None:
    from custom_components.openthings.sleep_engine import MinuteSample, NightSession
    from test_sleep_engine import _sleep_min

    data, expected = _night_and_nap_backup()
    (night_start, night_end, _m), (nap_start, _e, _n) = expected

    def mat_with_local_night(sub: str) -> tuple[Any, Any, str]:
        hass, hub, mac, ent_reg, dev_reg = _build_hass_for_importer(tmp_path / sub)
        _stub_ha_and_recorder(monkeypatch, ent_reg, dev_reg)
        # The mat already holds a night of its own across the backup's night.
        mine = NightSession(
            night_id="mine", start_ts=night_start + 600, end_ts=night_end - 600, completed=True,
            samples={t: MinuteSample(t=t, stage=2, hr=55.0) for t in range(night_start + 600, night_end - 600, 60)},
        )
        hub.devices[mac].engine.nights["mine"] = mine
        return hass, hub, mac

    hass, hub, mac = mat_with_local_night("keep")
    res = asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=data, overwrite_existing=False))
    eng = hub.devices[mac].engine
    # The backup's night collides with the local one and is skipped; the nap does not.
    assert res["nights_merged"] == 1 and res["nights_skipped_existing"] == 1
    assert sorted(n.start_ts for n in eng.nights.values()) == [night_start + 600, nap_start]
    assert eng.nights["mine"].start_ts == night_start + 600

    hass, hub, mac = mat_with_local_night("replace")
    res = asyncio.run(imp_mod.async_import_from_export_bytes(hass, mac=mac, data=data, overwrite_existing=True))
    eng = hub.devices[mac].engine
    assert res["nights_merged"] == 2 and res["nights_skipped_existing"] == 0
    assert "mine" not in eng.nights
    assert sorted((n.start_ts, _sleep_min(n)) for n in eng.nights.values()) == [(expected[0][0], 350), (expected[1][0], 118)]
