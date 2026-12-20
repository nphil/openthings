"""Compressed, checksummed, redundant storage and standard-format export for OpenThings."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
import uuid
import zipfile

from .const import SLEEP_STAGE_MAP
from .debug_streams import merge_payload, parse_debug_body, payload_to_night_rows, query_payload

_LOGGER = logging.getLogger(__name__)

ARCHIVE_SCHEMA_VERSION = 2
MAX_DAILY_SNAPSHOTS = 7
EXPORT_FORMAT_ID = "openthings_sleep_export_v1"


def _canonical_json_bytes(obj: Any) -> bytes:
    """Serialize deterministically with minimal whitespace for hashing & compression."""
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Write bytes atomically via same-directory temp file + fsync + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    # Unique per call: two writers of the same target never share a temp file.
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def encode_envelope_gz(payload: dict[str, Any], revision: int = 0) -> tuple[bytes, str]:
    """Wrap payload with SHA-256 checksum and gzip-compress it.

    ``revision`` is the archive's own write counter (see ``RedundantSleepStore``); loading
    uses it, not the file name or the clock, to tell which valid copy is the newest.
    """
    payload_bytes = _canonical_json_bytes(payload)
    digest = _sha256_hex(payload_bytes)
    envelope = {
        "schema_version": ARCHIVE_SCHEMA_VERSION,
        "saved_at": int(time.time()),
        "revision": int(revision),
        "sha256": digest,
        "payload": payload,
    }
    raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return gzip.compress(raw, compresslevel=6), digest


def decode_envelope_gz(raw_gz: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    """Decompress and verify SHA-256 checksum of an archive envelope."""
    raw_json = gzip.decompress(raw_gz)
    envelope = json.loads(raw_json.decode("utf-8"))
    if not isinstance(envelope, dict) or "payload" not in envelope:
        raise ValueError("Archive missing payload envelope")
    payload = envelope["payload"]
    if not isinstance(payload, dict):
        raise ValueError("Archive payload is not a JSON object")
    expected_hash = str(envelope.get("sha256") or "").strip().lower()
    actual_hash = _sha256_hex(_canonical_json_bytes(payload))
    if expected_hash and expected_hash != actual_hash:
        raise ValueError(
            f"Archive checksum mismatch (expected {expected_hash[:12]}, got {actual_hash[:12]})"
        )
    meta = {
        "schema_version": int(envelope.get("schema_version", 1)),
        "saved_at": int(envelope.get("saved_at", 0)),
        "revision": int(envelope.get("revision", 0) or 0),
        "sha256": actual_hash,
    }
    return payload, meta


class RedundantSleepStore:
    """Atomic, SHA-256 verified, gzip-compressed sleep archive with rolling backups.

    Layout inside ``root_dir`` (e.g. ``<config>/openthings_data``):
      - ``hub_state.json.gz``            Primary archive
      - ``hub_state.bak1.json.gz``       Previous verified-good backup mirror
      - ``snapshots/YYYY-MM-DD.json.gz`` Rolling daily backups (last 7 days)

    Every write carries a ``revision`` that rises by one; loading takes the valid copy with
    the highest revision (saved time breaks ties), so a stale backup never beats a newer
    snapshot. Writers are serialized by a lock, whichever thread calls ``save_sync``.
    """

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)
        self.primary_path = self.root_dir / "hub_state.json.gz"
        self.backup_path = self.root_dir / "hub_state.bak1.json.gz"
        self.snapshots_dir = self.root_dir / "snapshots"
        self.last_sha256: str = ""
        self.last_saved_at: int = 0
        self.last_loaded_source: str = ""
        self.last_revision: int = 0
        # True when the copy loaded is not the primary file: the newest state may be lost,
        # so what only the newest state could have said (a revoked consent) is unknown.
        self.last_load_ambiguous: bool = False
        # True when archive files exist but none of them could be read. That is not a new
        # install (no files at all): the owner's settings are unknown, same as above.
        self.last_load_unreadable: bool = False
        self.corrupt_path = self.root_dir / "hub_state.corrupt.json.gz"
        self._lock = threading.Lock()

    def _sweep_temp_files(self) -> None:
        """Delete archive temp files a crash left behind (called at startup, before any writer)."""
        for folder in (self.root_dir, self.snapshots_dir):
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in names:
                if (name.startswith(".hub_state") or name.startswith(".20")) and name.endswith(".tmp"):
                    try:
                        (folder / name).unlink()
                    except OSError:
                        pass

    def save_sync(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Atomically save compressed archive, rotate verified backup, and update daily snapshot."""
        with self._lock:
            return self._save_locked(payload)

    def _save_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.root_dir.mkdir(parents=True, exist_ok=True)

        old_bytes: bytes | None = None
        old_meta: dict[str, Any] | None = None
        if self.primary_path.exists():
            try:
                old_bytes = self.primary_path.read_bytes()
                _, old_meta = decode_envelope_gz(old_bytes)
            except Exception as err:  # noqa: BLE001
                old_bytes = None
                _LOGGER.warning(
                    "Skipping backup rotation because existing primary archive was unreadable: %s",
                    err,
                )
                # Keep the damaged file for a manual look instead of writing over it.
                try:
                    os.replace(self.primary_path, self.corrupt_path)
                except OSError:
                    pass
        revision = max(self.last_revision, int((old_meta or {}).get("revision", 0))) + 1
        gz_bytes, digest = encode_envelope_gz(payload, revision)

        # Rotate existing primary -> bak1 ONLY if existing primary passes integrity check
        if old_bytes is not None and old_meta is not None and old_meta.get("sha256") != digest:
            _atomic_write_bytes(self.backup_path, old_bytes)

        _atomic_write_bytes(self.primary_path, gz_bytes)
        self.last_sha256 = digest
        self.last_saved_at = int(time.time())
        self.last_revision = revision

        # Rolling daily snapshot (at most one write per UTC day, or overwrite today's snapshot)
        try:
            self.snapshots_dir.mkdir(parents=True, exist_ok=True)
            day_name = datetime.now(timezone.utc).strftime("%Y-%m-%d") + ".json.gz"
            day_path = self.snapshots_dir / day_name
            _atomic_write_bytes(day_path, gz_bytes)
            snaps = sorted(self.snapshots_dir.glob("*.json.gz"))
            while len(snaps) > MAX_DAILY_SNAPSHOTS:
                oldest = snaps.pop(0)
                try:
                    oldest.unlink()
                except OSError:
                    break
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Daily sleep snapshot update failed: %s", err)

        return self.status_sync()

    def load_sync(self) -> tuple[dict[str, Any] | None, str]:
        """Load the newest integrity-verified archive across primary, bak1, and daily snapshots.

        "Newest" is the highest saved revision (saved time breaks ties, primary wins a
        full tie). ``last_load_ambiguous`` says whether the winner is not the primary file;
        ``last_load_unreadable`` says that files exist and none could be read.

        Loading never writes. A recovered copy is NOT copied over the primary here: the
        caller applies its privacy policy to the recovered state first, and the next
        ``save_sync`` of that state becomes the new primary (one revision above every copy).
        Until then each start finds the same recovery situation again, so a crash in
        between cannot turn an old copy into a "normal" primary.
        """
        with self._lock:
            return self._load_locked()

    def _load_locked(self) -> tuple[dict[str, Any] | None, str]:
        self._sweep_temp_files()
        candidates: list[tuple[str, Path]] = [
            ("primary", self.primary_path),
            ("backup", self.backup_path),
        ]
        if self.snapshots_dir.exists():
            for snap_path in sorted(self.snapshots_dir.glob("*.json.gz"), reverse=True):
                candidates.append((f"snapshot:{snap_path.stem}", snap_path))

        best: tuple[tuple[int, int], str, Path, dict[str, Any], dict[str, Any]] | None = None
        self.last_load_ambiguous = False
        self.last_load_unreadable = False
        unreadable = 0
        for label, path in candidates:
            if not path.exists():
                continue
            try:
                raw = path.read_bytes()
                payload, meta = decode_envelope_gz(raw)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "OpenThings archive candidate %s failed integrity check (%s); trying next copy",
                    path.name,
                    err,
                )
                unreadable += 1
                continue
            key = (meta["revision"], meta["saved_at"])
            if best is None or key > best[0]:
                best = (key, label, path, payload, meta)
        if best is None:
            self.last_load_unreadable = unreadable > 0
            return None, ""

        _key, label, path, payload, meta = best
        self.last_sha256 = meta["sha256"]
        self.last_saved_at = meta["saved_at"]
        self.last_revision = meta["revision"]
        self.last_loaded_source = label
        self.last_load_ambiguous = label != "primary"
        if label != "primary":
            _LOGGER.warning(
                "Recovered OpenThings sleep archive from %s (%s); the primary is replaced "
                "when the recovered state has been saved",
                label,
                path.name,
            )
        return payload, label

    def status_sync(self) -> dict[str, Any]:
        """Return lightweight storage health metrics for UI display."""
        primary_bytes = self.primary_path.stat().st_size if self.primary_path.exists() else 0
        has_backup = self.backup_path.exists()
        snaps = sorted(self.snapshots_dir.glob("*.json.gz")) if self.snapshots_dir.exists() else []
        return {
            "primary_bytes": int(primary_bytes),
            "has_backup": bool(has_backup),
            "snapshot_count": len(snaps),
            "checksum_short": self.last_sha256[:10] if self.last_sha256 else "",
            "last_saved_at": self.last_saved_at,
            "loaded_from": self.last_loaded_source or "primary",
            "revision": self.last_revision,
        }


class DebugStreamStore:
    """Per-mat compressed store for the firmware debug streams (capture-first).

    One file per mat next to the sleep archive: ``debug_streams_<mac>.json.gz`` (same
    checksummed gzip envelope, atomic writes). Every call is blocking and meant for the
    executor. Rows are merged by timestamp and pruned to the last 14 days.
    """

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)

    def path_for(self, mac: str) -> Path:
        return self.root_dir / f"debug_streams_{mac.replace(':', '').lower()}.json.gz"

    def load_sync(self, mac: str) -> dict[str, Any] | None:
        path = self.path_for(mac)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return None
        try:
            payload, _meta = decode_envelope_gz(raw)
        except Exception as err:  # noqa: BLE001
            bad = path.with_name(path.name + ".corrupt")
            _LOGGER.warning(
                "Debug stream file %s failed its integrity check (%s); moved to %s",
                path.name,
                err,
                bad.name,
            )
            try:
                os.replace(path, bad)
            except OSError:
                pass
            return None
        return payload

    def ingest_sync(self, mac: str, body: bytes, now: int | None = None) -> dict[str, Any]:
        """Parse one upload body and merge it into the mat's file.

        Returns ``{"rows": parsed row count, "issues": [...], "stored": {NAME: count},
        "night_rows": in-memory night-detail view of the merged file}``.
        Nothing is written when the body yielded no rows.
        """
        parsed = parse_debug_body(body)
        summary: dict[str, Any] = {
            "rows": parsed.row_count,
            "issues": parsed.issues,
            "stored": {},
        }
        if not parsed.row_count:
            return summary
        payload = merge_payload(
            self.load_sync(mac), parsed.sections, int(time.time()) if now is None else now
        )
        gz_bytes, _digest = encode_envelope_gz(payload)
        _atomic_write_bytes(self.path_for(mac), gz_bytes)
        summary["stored"] = {n: len(s["rows"]) for n, s in payload["sections"].items()}
        # Fresh in-memory view of the merged file for the hub (built here, off the event loop).
        summary["night_rows"] = payload_to_night_rows(payload)
        return summary

    def load_night_rows_sync(self, mac: str) -> dict[str, dict[int, dict[str, int]]]:
        """The night-detail view of a mat's file (empty when there is none)."""
        return payload_to_night_rows(self.load_sync(mac))

    def query_sync(
        self,
        mac: str,
        start_ts: int | None = None,
        end_ts: int | None = None,
        section: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        return query_payload(self.load_sync(mac), start_ts, end_ts, section, limit)


class MatReportStore:
    """The small binary `/maint` uploads a mat sends on its own, kept as files.

    Type 5 (the raw-data module) arrives right after a reboot and is where a crash dump
    would be; types 3 and 7 are the other two debug uploads. The newest ``KEEP`` per mat
    are kept as ``mat_reports/<mac without colons>/<epoch>_t<type>.bin``; the contents are
    never parsed, logged or put into a report. Blocking; meant for the executor.
    """

    KEEP = 5
    MAX_BYTES = 64 * 1024
    TYPES = (3, 5, 7)
    _NAME_RE = re.compile(r"(\d{1,10})_t(\d{1,2})\.bin")

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir) / "mat_reports"

    def dir_for(self, mac: str) -> Path:
        key = mac.replace(":", "").lower()
        if not re.fullmatch(r"[0-9a-f]{12}", key):
            raise ValueError("not a device address")
        return self.root_dir / key

    def list_sync(self, mac: str) -> list[dict[str, int]]:
        """Kept uploads of one mat, oldest first: ``{epoch, type, size}``."""
        mdir = self.dir_for(mac)
        out: list[dict[str, int]] = []
        try:
            names = os.listdir(mdir)
        except OSError:
            return out
        for name in names:
            m = self._NAME_RE.fullmatch(name)
            path = mdir / name
            if not m or path.is_symlink() or not path.is_file():
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            out.append({"epoch": int(m.group(1)), "type": int(m.group(2)), "size": size})
        return sorted(out, key=lambda e: (e["epoch"], e["type"]))

    def store_sync(self, mac: str, mtype: int, body: bytes, now: int | None = None) -> list[dict[str, int]]:
        """Keep one upload and drop the oldest beyond ``KEEP``. Returns what is kept."""
        if mtype not in self.TYPES or not 0 < len(body) <= self.MAX_BYTES:
            raise ValueError("not a mat report")
        now = int(time.time()) if now is None else int(now)
        mdir = self.dir_for(mac)
        _atomic_write_bytes(mdir / f"{now}_t{mtype}.bin", body)
        kept = self.list_sync(mac)
        for old in kept[: max(0, len(kept) - self.KEEP)]:
            try:
                (mdir / f"{old['epoch']}_t{old['type']}.bin").unlink()
            except OSError:
                pass
        return kept[-self.KEEP :]

    def load_all_sync(self) -> dict[str, list[dict[str, int]]]:
        """Startup: ``{mac without colons: kept uploads}`` for every mat folder."""
        out: dict[str, list[dict[str, int]]] = {}
        try:
            names = sorted(os.listdir(self.root_dir))
        except OSError:
            return out
        for name in names:
            if re.fullmatch(r"[0-9a-f]{12}", name) and (self.root_dir / name).is_dir():
                out[name] = self.list_sync(name)
        return out


def _iso_utc(epoch: int | float | None) -> str:
    if not epoch:
        return ""
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_sleep_export(
    *,
    device_meta: dict[str, Any],
    nights_overview: list[dict[str, Any]],
    nights_raw: list[dict[str, Any]],
    fmt: str = "zip",
) -> tuple[bytes, str, str]:
    """Export sleep history in standard portable formats (`zip`, `csv`, or `json`).

    Returns ``(content_bytes, content_type, filename)``.
    """
    norm_fmt = str(fmt or "zip").strip().lower()
    if norm_fmt not in ("zip", "csv", "json"):
        raise ValueError(f"Unsupported export format: {fmt}")

    safe_name = "".join(
        ch if ch.isalnum() or ch in ("-", "_") else "_"
        for ch in str(device_meta.get("name") or device_meta.get("mac") or "sleep_mat")
    ).strip("_") or "sleep_mat"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")

    # 1. Standard night summary CSV (compatible with Excel, Sheets, and OpenThings/Withings importer)
    summary_buf = io.StringIO()
    summary_cols = [
        "night_id",
        "from",
        "to",
        "start_epoch",
        "end_epoch",
        "sleep_score",
        "recovery_score",
        "efficiency_pct",
        "total_sleep_min",
        "time_in_bed_min",
        "deep_min",
        "rem_min",
        "light_min",
        "awake_min",
        "time_to_sleep_min",
        "time_to_wakeup_min",
        "wakeup_count",
        "hr_avg_bpm",
        "hr_min_bpm",
        "hr_max_bpm",
        "hr_dip_pct",
        "rr_avg_bpm",
        "hrv_rmssd_ms",
        "hrv_sdnn_ms",
        "hrv_recovery_delta_ms",
        "snoring_min",
        "snoring_episodes",
        "ahi",
    ]
    sw = csv.writer(summary_buf)
    sw.writerow(summary_cols)
    for n in nights_overview:
        sw.writerow(
            [
                n.get("night_id", ""),
                _iso_utc(n.get("start_ts")),
                _iso_utc(n.get("end_ts")),
                n.get("start_ts", ""),
                n.get("end_ts", ""),
                n.get("withings_score", ""),
                n.get("recovery_score", ""),
                n.get("efficiency", ""),
                round(float(n.get("total_sleep_s") or 0) / 60.0, 1),
                round(float(n.get("time_in_bed_s") or 0) / 60.0, 1),
                round(float(n.get("deep_s") or 0) / 60.0, 1),
                round(float(n.get("rem_s") or 0) / 60.0, 1),
                round(float(n.get("light_s") or 0) / 60.0, 1),
                round(float(n.get("awake_s") or 0) / 60.0, 1),
                round(float(n["duration_to_sleep_s"]) / 60.0, 1)
                if n.get("duration_to_sleep_s") is not None
                else "",
                round(float(n["duration_to_wakeup_s"]) / 60.0, 1)
                if n.get("duration_to_wakeup_s") is not None
                else "",
                n.get("wakeup_count", ""),
                n.get("hr_avg", ""),
                n.get("hr_min", ""),
                n.get("hr_max", ""),
                n.get("hr_dip_pct", ""),
                n.get("rr_avg", ""),
                n.get("hrv_rmssd", ""),
                n.get("hrv_sdnn", ""),
                n.get("hrv_recovery_delta", ""),
                round(float(n.get("snoring_s") or 0) / 60.0, 1),
                n.get("snoring_episodes", ""),
                n.get("ahi", ""),
            ]
        )
    summary_csv = summary_buf.getvalue()

    if norm_fmt == "csv":
        return (
            summary_csv.encode("utf-8"),
            "text/csv; charset=utf-8",
            f"openthings_{safe_name}_{stamp}.csv",
        )

    # 2. Portable JSON payload: every stored field of each night (columnar samples) plus a SHA-256 checksum
    export_payload = {
        "format": EXPORT_FORMAT_ID,
        "exported_at": _iso_utc(time.time()),
        "device": {
            "mac": device_meta.get("mac", ""),
            "name": device_meta.get("name", ""),
            "model": device_meta.get("model", ""),
        },
        "summary": nights_overview,
        "nights": nights_raw,
    }
    export_payload["sha256"] = _sha256_hex(_canonical_json_bytes(export_payload["nights"]))
    json_bytes = json.dumps(export_payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    if norm_fmt == "json":
        return (
            json_bytes,
            "application/json; charset=utf-8",
            f"openthings_{safe_name}_{stamp}.json",
        )

    # 3. Minute-level CSV for spreadsheets / Python / R analysis inside the ZIP archive
    minutes_buf = io.StringIO()
    mw = csv.writer(minutes_buf)
    mw.writerow(
        [
            "night_id",
            "timestamp_utc",
            "epoch",
            "stage",
            "hr_bpm",
            "rr_bpm",
            "hrv_rmssd_ms",
            "hrv_sdnn_ms",
            "snoring",
            "movement",
        ]
    )
    for n in nights_raw:
        nid = n.get("night_id", "")
        col = n.get("samples_col")
        if isinstance(col, dict) and isinstance(col.get("dt"), list):
            t0 = int(col.get("t0", 0))
            dts = col["dt"]
            stages = col.get("s") or []
            hrs = col.get("hrf") or col.get("hr") or []
            rrs = col.get("rrf") or col.get("rr") or []
            rms = col.get("rm") or []
            sds = col.get("sd") or []
            sns = col.get("sn") or []
            mvs = col.get("mv") or []
            cur_t = t0
            for idx, dt_val in enumerate(dts):
                cur_t += int(dt_val)
                st_code = stages[idx] if idx < len(stages) and stages[idx] is not None else 15
                mw.writerow(
                    [
                        nid,
                        _iso_utc(cur_t),
                        cur_t,
                        SLEEP_STAGE_MAP.get(int(st_code), str(st_code)),
                        hrs[idx] if idx < len(hrs) and hrs[idx] is not None else "",
                        rrs[idx] if idx < len(rrs) and rrs[idx] is not None else "",
                        rms[idx] if idx < len(rms) and rms[idx] is not None else "",
                        sds[idx] if idx < len(sds) and sds[idx] is not None else "",
                        sns[idx] if idx < len(sns) and sns[idx] is not None else "",
                        mvs[idx] if idx < len(mvs) and mvs[idx] is not None else "",
                    ]
                )
        else:
            for item in n.get("samples") or []:
                ts = int(item.get("t", 0))
                st_code = int(item.get("s", 15))
                mw.writerow(
                    [
                        nid,
                        _iso_utc(ts),
                        ts,
                        SLEEP_STAGE_MAP.get(st_code, str(st_code)),
                        item.get("hrf", item.get("hr", "")),
                        item.get("rrf", item.get("rr", "")),
                        item.get("rm", ""),
                        item.get("sd", ""),
                        item.get("sn", ""),
                        item.get("mv", ""),
                    ]
                )

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("sleep.csv", summary_csv.encode("utf-8"))
        zf.writestr("sleep_minutes.csv", minutes_buf.getvalue().encode("utf-8"))
        zf.writestr("openthings_backup.json", json_bytes)

    return (
        zip_buf.getvalue(),
        "application/zip",
        f"openthings_{safe_name}_{stamp}.zip",
    )
