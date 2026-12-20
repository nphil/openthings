"""Unit tests for compressed redundant sleep storage and standard export/import."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
import tempfile
import threading
import zipfile

from custom_components.openthings.importers.withings_sleep import _parse_export_bytes_sync
from custom_components.openthings.sleep_engine import MinuteSample, NightSession, SleepEngine
from custom_components.openthings.storage import (
    MatReportStore,
    RedundantSleepStore,
    build_sleep_export,
    decode_envelope_gz,
    encode_envelope_gz,
)


def test_mat_reports_keep_the_newest_five_and_refuse_anything_else(tmp_path: Path) -> None:
    store = MatReportStore(tmp_path)
    mac = "aa:bb:cc:dd:ee:01"
    for i in range(7):
        kept = store.store_sync(mac, 5, bytes([i]) * (i + 1), 1_800_000_000 + i)
    assert [r["epoch"] - 1_800_000_000 for r in kept] == [2, 3, 4, 5, 6]
    assert kept == store.list_sync(mac) == store.load_all_sync()["aabbccddee01"]
    folder = tmp_path / "mat_reports" / "aabbccddee01"
    assert sorted(p.name for p in folder.iterdir()) == [f"{1_800_000_000 + i}_t5.bin" for i in range(2, 7)]
    assert (folder / "1800000006_t5.bin").read_bytes() == bytes([6]) * 7
    for bad_mac, mtype, body in (
        (mac, 4, b"night data"),  # the big debug window has its own store
        (mac, 9, b"clip"),  # audio never lands here
        (mac, 5, b""),
        (mac, 5, b"x" * (MatReportStore.MAX_BYTES + 1)),
        ("../../etc", 5, b"x"),
    ):
        try:
            store.store_sync(bad_mac, mtype, body, 1_800_000_100)
        except ValueError:
            continue
        raise AssertionError((bad_mac, mtype, len(body)))
    assert store.list_sync(mac) == kept
    assert store.list_sync("aa:bb:cc:dd:ee:02") == []


def _sample_engine() -> SleepEngine:
    eng = SleepEngine()
    base = 1796620800  # 2026-12-07 00:00 UTC
    samples = {}
    for i in range(360):
        ts = base + i * 60
        stage = 0 if i < 12 or i >= 350 else (2 if i % 4 == 0 else (3 if i % 5 == 0 else 1))
        samples[ts] = MinuteSample(
            t=ts,
            stage=stage,
            hr=58.0 + (i % 7),
            hr_filtered=57.5 + (i % 5),
            rr=14.2,
            rr_filtered=14.0,
            hrv_rmssd=48 + (i % 9),
            hrv_sdnn=62,
            snoring=1 if (100 <= i < 105) else 0,
            mvt_score=2 if stage == 0 else 0,
            hrrr_gain=240,
            hrv_quality=90,
        )
    night = NightSession(
        night_id="2026-12-07_0000",
        start_ts=base,
        end_ts=base + 359 * 60,
        in_progress=False,
        completed=True,
        samples=samples,
    )
    eng.nights[night.night_id] = night
    eng._recompute_night(night)
    return eng


def test_columnar_roundtrip_and_compression():
    eng = _sample_engine()
    stored = eng.to_storage_dict()
    night_dict = stored["nights"][0]
    assert "samples_col" in night_dict
    assert "samples" not in night_dict

    # Compare compressed size vs legacy per-sample dicts
    gz_col, digest = encode_envelope_gz(stored)
    assert len(digest) == 64
    # 360-minute night compressed should be tiny (< 3 KB)
    assert len(gz_col) < 3072, f"Expected <3KB compressed night, got {len(gz_col)} bytes"

    # Round-trip decode via SleepEngine.from_storage_dict
    restored = SleepEngine.from_storage_dict(stored)
    assert "2026-12-07_0000" in restored.nights
    rn = restored.nights["2026-12-07_0000"]
    assert len(rn.samples) == 360
    orig = eng.nights["2026-12-07_0000"]
    for ts, s in orig.samples.items():
        rs = rn.samples[ts]
        assert rs.stage == s.stage
        assert rs.hr == s.hr
        assert rs.hr_filtered == s.hr_filtered
        assert rs.hrv_rmssd == s.hrv_rmssd
        assert rs.snoring == s.snoring

    # Overview exposes per-night fields needed when switching nights
    ov = restored.get_overview(nights=14)["nights"][0]
    assert ov["hr_max"] is not None
    assert ov["hr_dip_pct"] is not None
    assert ov["wakeup_count"] is not None
    assert ov["duration_to_sleep_s"] is not None


def test_redundant_store_corruption_recovery():
    with tempfile.TemporaryDirectory() as tmp:
        store = RedundantSleepStore(Path(tmp))
        p1 = {"ui_settings": {"week_start": "monday"}, "devices": {"aa:bb": {"v": 1}}}
        p2 = {"ui_settings": {"week_start": "sunday"}, "devices": {"aa:bb": {"v": 2}}}

        st1 = store.save_sync(p1)
        assert st1["primary_bytes"] > 0
        assert st1["snapshot_count"] == 1

        st2 = store.save_sync(p2)
        assert st2["has_backup"] is True

        # Normal load returns latest p2
        loaded, src = store.load_sync()
        assert src == "primary"
        assert loaded == p2

        # Corrupt primary -> recovers the NEWEST valid copy (today's snapshot holds p2),
        # not the older backup (p1); the load says it did not come from the primary.
        store.primary_path.write_bytes(b"corrupted-not-gzip-bytes")
        loaded_bak, src_bak = store.load_sync()
        assert src_bak.startswith("snapshot:")
        assert loaded_bak == p2
        assert store.last_load_ambiguous is True

        # Tamper checksum inside primary AND corrupt bak1 -> recovers from daily snapshot (p2)
        raw_p2, _ = encode_envelope_gz(p2)
        env = json.loads(gzip.decompress(raw_p2).decode("utf-8"))
        env["payload"]["devices"]["aa:bb"]["v"] = 999  # tamper payload without updating sha256
        store.primary_path.write_bytes(gzip.compress(json.dumps(env).encode("utf-8")))
        store.backup_path.write_bytes(b"also-corrupted")

        loaded_snap, src_snap = store.load_sync()
        assert src_snap.startswith("snapshot:")
        assert loaded_snap == p2


def test_recovery_takes_the_newest_valid_copy_not_the_backup(tmp_path: Path) -> None:
    """The corrupt-primary case that used to bring back the previous write (item 4)."""
    store = RedundantSleepStore(tmp_path)
    payloads = [{"devices": {"aa:bb": {"v": n}}} for n in (1, 2, 3)]
    for p in payloads:
        store.save_sync(p)
    assert store.last_revision == 3
    # Primary (v3) is lost; bak1 holds v2 and today's snapshot holds v3.
    store.primary_path.write_bytes(b"\x00broken")
    fresh = RedundantSleepStore(tmp_path)
    loaded, src = fresh.load_sync()
    assert loaded == payloads[2] and src.startswith("snapshot:")
    assert fresh.last_load_ambiguous is True and fresh.last_revision == 3
    # Loading does not publish the recovered copy as the primary: the caller saves the
    # state it settled on, and that save is the repair. Until then the next start is
    # still a recovery (a crash in between never turns an old copy into a normal primary).
    assert store.primary_path.read_bytes() == b"\x00broken"
    again = RedundantSleepStore(tmp_path)
    loaded_again, src_again = again.load_sync()
    assert loaded_again == payloads[2] and src_again.startswith("snapshot:") and again.last_load_ambiguous is True
    # Saving after a recovery continues the numbering and becomes the primary.
    assert fresh.save_sync({"devices": {}})["revision"] == 4
    healed = RedundantSleepStore(tmp_path)
    assert healed.load_sync() == ({"devices": {}}, "primary") and healed.last_load_ambiguous is False
    assert (tmp_path / "hub_state.corrupt.json.gz").read_bytes() == b"\x00broken"


def test_a_new_install_is_not_an_unreadable_archive(tmp_path: Path) -> None:
    store = RedundantSleepStore(tmp_path)
    assert store.load_sync() == (None, "")
    assert store.last_load_unreadable is False and store.last_load_ambiguous is False
    store.save_sync({"a": 1})
    store.primary_path.write_bytes(b"broken")
    for snap in store.snapshots_dir.glob("*.json.gz"):
        snap.write_bytes(b"broken")
    store.backup_path.write_bytes(b"broken")
    fresh = RedundantSleepStore(tmp_path)
    assert fresh.load_sync() == (None, "")
    assert fresh.last_load_unreadable is True


def test_a_newer_snapshot_beats_an_older_valid_primary(tmp_path: Path) -> None:
    store = RedundantSleepStore(tmp_path)
    store.save_sync({"v": 1})
    old_primary = store.primary_path.read_bytes()
    store.save_sync({"v": 2})
    store.primary_path.write_bytes(old_primary)  # a stale but perfectly valid primary
    loaded, src = RedundantSleepStore(tmp_path).load_sync()
    assert loaded == {"v": 2} and src.startswith("snapshot:")


def test_load_sweeps_temp_files_left_by_a_crash(tmp_path: Path) -> None:
    store = RedundantSleepStore(tmp_path)
    store.save_sync({"v": 1})
    (tmp_path / ".hub_state.json.gz.123.deadbeef.tmp").write_bytes(b"half")
    (tmp_path / "snapshots" / ".2026-12-20.json.gz.99.tmp").write_bytes(b"half")
    keep = tmp_path / ".debug_streams_other.tmp"
    keep.write_bytes(b"not ours")
    RedundantSleepStore(tmp_path).load_sync()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")) == [keep.name]
    assert not list((tmp_path / "snapshots").glob("*.tmp"))


def test_overlapping_saves_are_serialized_and_numbered_in_order(tmp_path: Path) -> None:
    store = RedundantSleepStore(tmp_path)
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for i in range(8):
                store.save_sync({"writer": n, "i": i})
        except BaseException as err:  # noqa: BLE001
            errors.append(err)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert store.last_revision == 32, "every one of the 32 writes got its own number"
    loaded, src = RedundantSleepStore(tmp_path).load_sync()
    assert src == "primary" and loaded["i"] == 7
    assert not list(tmp_path.rglob("*.tmp"))


def test_standard_export_and_reimport():
    eng = _sample_engine()
    ov = eng.get_overview(nights=30)["nights"]
    raw_nights = [eng.nights[nid].to_dict() for nid in reversed(eng._ordered_night_ids())]
    meta = {"mac": "00:24:e4:aa:bb:cc", "name": "Test Sleep Mat", "model": 63}

    # 1. ZIP full archive
    zip_bytes, ctype, fname = build_sleep_export(
        device_meta=meta, nights_overview=ov, nights_raw=raw_nights, fmt="zip"
    )
    assert ctype == "application/zip"
    assert fname.endswith(".zip")
    with zipfile.ZipFile(Path(tempfile.mkstemp(suffix=".zip")[1]) if False else __import__("io").BytesIO(zip_bytes)) as zf:
        names = set(zf.namelist())
        assert {"sleep.csv", "sleep_minutes.csv", "openthings_backup.json"} <= names

    imp_zip, warns_zip = _parse_export_bytes_sync(zip_bytes, fname)
    assert not warns_zip
    assert len(imp_zip) == 1
    assert len(imp_zip[0].samples) == 360

    # 2. Standalone CSV
    csv_bytes, ctype_csv, fname_csv = build_sleep_export(
        device_meta=meta, nights_overview=ov, nights_raw=raw_nights, fmt="csv"
    )
    assert "text/csv" in ctype_csv
    imp_csv, _ = _parse_export_bytes_sync(csv_bytes, fname_csv)
    assert len(imp_csv) == 1
    assert imp_csv[0].metrics["total_sleep_time"] > 300

    # 3. Standalone JSON + gzipped JSON
    json_bytes, ctype_json, fname_json = build_sleep_export(
        device_meta=meta, nights_overview=ov, nights_raw=raw_nights, fmt="json"
    )
    assert "application/json" in ctype_json
    imp_json, _ = _parse_export_bytes_sync(json_bytes, fname_json)
    assert len(imp_json) == 1
    assert len(imp_json[0].samples) == 360

    gz_json_bytes = gzip.compress(json_bytes)
    imp_gz, _ = _parse_export_bytes_sync(gz_json_bytes, fname_json + ".gz")
    assert len(imp_gz) == 1
    assert len(imp_gz[0].samples) == 360
