"""Withings Sleep historical statistics & SleepEngine importer."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import gzip
import io
import json
import logging
import math
import time
from typing import Any
import zipfile

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from ..const import (
    DOMAIN,
    MAX_STORED_NIGHTS,
    MODEL_WSM02,
    SIGNAL_DEVICE_UPDATE,
    find_registry_device,
    normalize_mac,
)
from ..sleep_engine import (
    IMPORTED_SCORE_KEY,
    IMPORTED_TOTAL_KEY,
    MinuteSample,
    NightSession,
    _derive_night_metrics,
)
from ..storage import EXPORT_FORMAT_ID, _canonical_json_bytes, _sha256_hex, build_sleep_export

_LOGGER = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 64 * 1024 * 1024  # 64 MB upload ceiling
MAX_ZIP_UNCOMPRESSED_BYTES = 256 * 1024 * 1024  # 256 MB uncompressed zip guard
MAX_NIGHTS_PER_IMPORT = 15000
RAW_SLEEP_STATE_MAX_ROWS = 2_000_000

_SECONDS_UNIT_KEYS = {"s", "sec", "second", "seconds"}
_HOURS_UNIT_KEYS = {"h", "hr", "hrs", "hour", "hours"}
_MINUTES_UNIT_KEYS = {"min", "m", "mins", "minute", "minutes"}


@dataclass(frozen=True)
class MetricSpec:
    """Recorder metadata specification for a WSM02 sensor entity key."""

    key: str
    unit: str | None
    unit_class: str | None


WSM02_METRIC_SPECS: dict[str, MetricSpec] = {
    "sleep_score": MetricSpec("sleep_score", "pts", None),
    "recovery_score": MetricSpec("recovery_score", "pts", None),
    "total_sleep_time": MetricSpec("total_sleep_time", "min", "duration"),
    "time_in_bed": MetricSpec("time_in_bed", "min", "duration"),
    "sleep_efficiency": MetricSpec("sleep_efficiency", "%", "unitless"),
    "light_sleep": MetricSpec("light_sleep", "min", "duration"),
    "deep_sleep": MetricSpec("deep_sleep", "min", "duration"),
    "rem_sleep": MetricSpec("rem_sleep", "min", "duration"),
    "awake_duration": MetricSpec("awake_duration", "min", "duration"),
    "wakeup_count": MetricSpec("wakeup_count", None, "unitless"),
    "time_to_sleep": MetricSpec("time_to_sleep", "min", "duration"),
    "time_to_wakeup": MetricSpec("time_to_wakeup", "min", "duration"),
    "heart_rate": MetricSpec("heart_rate", "bpm", None),
    "average_heart_rate": MetricSpec("average_heart_rate", "bpm", None),
    "minimum_heart_rate": MetricSpec("minimum_heart_rate", "bpm", None),
    "maximum_heart_rate": MetricSpec("maximum_heart_rate", "bpm", None),
    "heart_rate_dip": MetricSpec("heart_rate_dip", "%", "unitless"),
    "respiratory_rate": MetricSpec("respiratory_rate", "breaths/min", None),
    "average_respiratory_rate": MetricSpec("average_respiratory_rate", "breaths/min", None),
    "hrv_rmssd": MetricSpec("hrv_rmssd", "ms", "duration"),
    "hrv_sdnn": MetricSpec("hrv_sdnn", "ms", "duration"),
    "hrv_recovery_delta": MetricSpec("hrv_recovery_delta", "ms", "duration"),
    "snoring_duration": MetricSpec("snoring_duration", "min", "duration"),
    "snoring_episodes": MetricSpec("snoring_episodes", None, "unitless"),
    "breathing_disturbances": MetricSpec("breathing_disturbances", "%", "unitless"),
    "apnea_hypopnea_index": MetricSpec("apnea_hypopnea_index", "events/h", None),
    "movement_score": MetricSpec("movement_score", None, "unitless"),
    "mat_temperature": MetricSpec("mat_temperature", "°C", "temperature"),
}

# Maps native HA core `withings` entity key suffixes (matching HA 2025/2026 SLEEP_SENSORS)
# to OpenThings WSM02 sensor keys + scale conversion mode.
# Note: HA core has an upstream typo (`sleep_snoring_eposode_count`).
HA_WITHINGS_SUFFIX_MAP: dict[str, tuple[str, str]] = {
    "sleep_score": ("sleep_score", "identity"),
    "sleep_total_sleep_time_seconds": ("total_sleep_time", "sec_to_min"),
    "sleep_total_time_in_bed_seconds": ("time_in_bed", "sec_to_min"),
    "sleep_light_duration_seconds": ("light_sleep", "sec_to_min"),
    "sleep_deep_duration_seconds": ("deep_sleep", "sec_to_min"),
    "sleep_rem_duration_seconds": ("rem_sleep", "sec_to_min"),
    "sleep_wakeup_duration_seconds": ("awake_duration", "sec_to_min"),
    "sleep_awake_during_sleep_seconds": ("awake_duration", "sec_to_min"),
    "sleep_tosleep_duration_seconds": ("time_to_sleep", "sec_to_min"),
    "sleep_towakeup_duration_seconds": ("time_to_wakeup", "sec_to_min"),
    "sleep_snoring": ("snoring_duration", "sec_to_min"),
    "sleep_snoring_eposode_count": ("snoring_episodes", "identity"),
    "sleep_snoring_episode_count": ("snoring_episodes", "identity"),
    "sleep_wakeup_count": ("wakeup_count", "identity"),
    "sleep_heart_rate_average_bpm": ("average_heart_rate", "identity"),
    "sleep_heart_rate_min_bpm": ("minimum_heart_rate", "identity"),
    "sleep_heart_rate_max_bpm": ("maximum_heart_rate", "identity"),
    "sleep_respiratory_average_bpm": ("average_respiratory_rate", "identity"),
    "sleep_efficiency": ("sleep_efficiency", "pct_or_ratio"),
    "sleep_breathing_disturbances_intensity": ("breathing_disturbances", "identity"),
    "sleep_apnea_hypopnea_index": ("apnea_hypopnea_index", "non_negative"),
    "sleep_hrv_end_ms": ("hrv_rmssd", "identity"),
    # Older HA entity naming aliases
    "deep_sleep": ("deep_sleep", "sec_to_min"),
    "light_sleep": ("light_sleep", "sec_to_min"),
    "rem_sleep": ("rem_sleep", "sec_to_min"),
    "sleep_snoring_duration": ("snoring_duration", "sec_to_min"),
    "wakeup_duration": ("awake_duration", "sec_to_min"),
    "total_sleep_time": ("total_sleep_time", "sec_to_min"),
    "total_time_in_bed": ("time_in_bed", "sec_to_min"),
}


@dataclass
class ImportedSleepPoint:
    """Single hourly/night point destined for HA Recorder Long-Term Statistics."""

    metric_key: str
    start_dt: datetime
    value: float
    min_val: float | None = None
    max_val: float | None = None


@dataclass
class ImportedSleepNight:
    """Normalized sleep night parsed from Cloud API, Recorder, or Withings Export."""

    start_ts: int
    end_ts: int
    metrics: dict[str, float] = field(default_factory=dict)
    samples: dict[int, MinuteSample] = field(default_factory=dict)
    source: str = "import"
    # A night restored from an OpenThings backup: it is put back as it was exported,
    # not rebuilt from the flattened metrics above (those only feed Recorder statistics).
    native: NightSession | None = None

    def to_night_session(self) -> NightSession:
        """Convert normalized night into a SleepEngine NightSession.

        The summary uses the engine's own keys (see ``sleep_engine.IMPORTED_SCORE_KEY``):
        stage and awake totals in seconds as ``sleep_light``, ``sleep_deep``, ``sleep_rem``
        and ``awake``, ``rmssd``/``sdnn`` for HRV, the cloud's score as
        ``imported_sleep_score`` and a night without a stage split keeps its total as
        ``imported_total_sleep``.
        """
        if self.native is not None:
            return NightSession.from_dict(self.native.to_dict())
        m = self.metrics
        act: dict[str, Any] = {
            "startdate": self.start_ts,
            "enddate": self.end_ts,
        }
        if "sleep_score" in m:
            act[IMPORTED_SCORE_KEY] = round(m["sleep_score"])
        if "sleep_efficiency" in m:
            act["sleep_efficiency"] = round(m["sleep_efficiency"], 1)
        if "total_sleep_time" in m:
            act[IMPORTED_TOTAL_KEY] = round(m["total_sleep_time"] * 60.0)
        if "time_in_bed" in m:
            act["total_timeinbed"] = round(m["time_in_bed"] * 60.0)
        elif self.end_ts > self.start_ts:
            act["total_timeinbed"] = int(self.end_ts - self.start_ts)
        if "light_sleep" in m:
            act["sleep_light"] = round(m["light_sleep"] * 60.0)
        if "deep_sleep" in m:
            act["sleep_deep"] = round(m["deep_sleep"] * 60.0)
        if "rem_sleep" in m:
            act["sleep_rem"] = round(m["rem_sleep"] * 60.0)
        if "awake_duration" in m:
            act["awake"] = round(m["awake_duration"] * 60.0)
        if "wakeup_count" in m:
            act["wakeupcount"] = round(m["wakeup_count"])
        if "time_to_sleep" in m:
            act["durationtosleep"] = round(m["time_to_sleep"] * 60.0)
        if "time_to_wakeup" in m:
            act["durationtowakeup"] = round(m["time_to_wakeup"] * 60.0)
        if "snoring_duration" in m:
            act["snoring"] = round(m["snoring_duration"] * 60.0)
        if "snoring_episodes" in m:
            act["snoringepisodecount"] = round(m["snoring_episodes"])
        if "average_heart_rate" in m:
            act["hr_average"] = round(m["average_heart_rate"], 1)
        if "minimum_heart_rate" in m:
            act["hr_min"] = round(m["minimum_heart_rate"], 1)
        if "maximum_heart_rate" in m:
            act["hr_max"] = round(m["maximum_heart_rate"], 1)
        if "average_respiratory_rate" in m:
            act["rr_average"] = round(m["average_respiratory_rate"], 1)
        if "breathing_disturbances" in m:
            act["breathing_disturbances_intensity"] = round(m["breathing_disturbances"], 1)
        if "apnea_hypopnea_index" in m:
            act["apnea_hypopnea_index"] = round(m["apnea_hypopnea_index"], 1)
        if "hrv_rmssd" in m:
            act["rmssd"] = round(m["hrv_rmssd"], 1)
        if "hrv_sdnn" in m:
            act["sdnn"] = round(m["hrv_sdnn"], 1)
        if "movement_score" in m:
            act["mvt_score_avg"] = round(m["movement_score"], 1)

        lt = time.localtime(self.start_ts)
        nid = time.strftime("%Y-%m-%d_%H%M", lt)
        return NightSession(
            night_id=nid,
            start_ts=self.start_ts,
            end_ts=self.end_ts,
            in_progress=False,
            completed=True,
            samples=dict(self.samples),
            activity_summary=act,
        )


def _safe_float(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(str(raw).strip().replace(",", "."))
    except (ValueError, TypeError):
        return None
    if not math.isfinite(val):
        return None
    return val


def _parse_epoch_or_iso(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        num = int(text)
        if num > 10_000_000_000:
            num //= 1000
        return num if num > 946684800 else None
    try:
        num_f = float(text)
        if math.isfinite(num_f) and num_f > 946684800:
            if num_f > 10_000_000_000:
                num_f /= 1000.0
            return int(num_f)
    except ValueError:
        pass
    iso = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            continue
    return None


def _top_of_hour_utc(ts: int) -> datetime:
    dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    return dt.replace(minute=0, second=0, microsecond=0)


def _convert_value(val: float, mode: str, source_unit: str | None = None) -> float | None:
    if not math.isfinite(val):
        return None
    unit_low = (source_unit or "").strip().lower()
    if mode == "sec_to_min":
        if unit_low in _MINUTES_UNIT_KEYS:
            return round(val, 2)
        if unit_low in _HOURS_UNIT_KEYS:
            return round(val * 60.0, 2)
        return round(val / 60.0, 2)
    if mode == "pct_or_ratio":
        pct = val * 100.0 if 0.0 <= val <= 1.0 and unit_low != "%" else val
        return round(max(0.0, min(100.0, pct)), 1)
    if mode == "non_negative":
        return round(val, 2) if val >= 0.0 else None
    return round(val, 2)


def _convert_to_entity_unit(metric_key: str, val_default_unit: float, target_unit: str | None) -> float:
    """Adapt an OpenThings normalized metric value if Recorder uses a customized unit."""
    spec = WSM02_METRIC_SPECS.get(metric_key)
    if spec is None or not target_unit or target_unit == spec.unit:
        return val_default_unit
    t_low = target_unit.strip().lower()
    if spec.unit == "min":
        if t_low in _SECONDS_UNIT_KEYS:
            return round(val_default_unit * 60.0, 2)
        if t_low in _HOURS_UNIT_KEYS:
            return round(val_default_unit / 60.0, 4)
    elif spec.unit == "°C" and t_low in {"°f", "f", "fahrenheit"}:
        return round((val_default_unit * 9.0 / 5.0) + 32.0, 2)
    elif spec.unit == "ms" and t_low in _SECONDS_UNIT_KEYS:
        return round(val_default_unit / 1000.0, 4)
    return val_default_unit


def _match_ha_withings_suffix(entity_id: str, unique_id: str | None = None) -> tuple[str, str] | None:
    """Match a native HA `withings` sleep entity or statistic_id to (metric_key, conversion)."""
    candidates = []
    if unique_id:
        candidates.append(unique_id.lower())
    object_id = entity_id.split(".", 1)[-1].lower()
    candidates.append(object_id)

    for suffix in sorted(HA_WITHINGS_SUFFIX_MAP, key=len, reverse=True):
        for cand in candidates:
            if cand == suffix or cand.endswith(f"_{suffix}") or cand.endswith(f":{suffix}"):
                return HA_WITHINGS_SUFFIX_MAP[suffix]
    return None


def _get_hub(hass: HomeAssistant):
    for entry in hass.config_entries.async_entries(DOMAIN):
        hub = getattr(entry, "runtime_data", None)
        if hub is not None:
            return hub
    domain_data = hass.data.get(DOMAIN)
    if isinstance(domain_data, dict):
        for entry_id, item in domain_data.items():
            if hasattr(item, "devices"):
                return item
    return None


def _resolve_target_entities(hass: HomeAssistant, mac: str) -> dict[str, er.RegistryEntry]:
    """Return enabled sensor RegistryEntries owned by OpenThings for target MAC."""
    norm_mac = normalize_mac(mac)
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    device_entry = find_registry_device(dev_reg, norm_mac)

    by_key: dict[str, er.RegistryEntry] = {}
    prefix = f"{norm_mac}_"

    if device_entry is not None:
        entries = er.async_entries_for_device(ent_reg, device_entry.id, include_disabled_entities=True)
    else:
        entries = [e for e in ent_reg.entities.values() if e.platform == DOMAIN]

    for entry in entries:
        if entry.platform != DOMAIN or entry.domain != "sensor":
            continue
        # Never create statistics for disabled entities (prevents orphaned Recorder stats).
        if entry.disabled_by is not None:
            continue
        uid = entry.unique_id or ""
        if not uid.startswith(prefix):
            continue
        key = uid[len(prefix) :]
        if key in WSM02_METRIC_SPECS:
            by_key[key] = entry
    return by_key


def _dedupe_and_build_nights(raw_nights: list[ImportedSleepNight]) -> list[ImportedSleepNight]:
    """Sort chronologically and collapse duplicate intervals within 45 min."""
    sorted_nights = sorted(
        (n for n in raw_nights if n.start_ts > 0 and n.end_ts >= n.start_ts),
        key=lambda n: (n.start_ts, n.end_ts),
    )
    out: list[ImportedSleepNight] = []
    for night in sorted_nights:
        if (
            out
            and abs(out[-1].start_ts - night.start_ts) <= 45 * 60
            and abs(out[-1].end_ts - night.end_ts) <= 45 * 60
            # Two nights of a native backup are two nights, never one night twice.
            and (out[-1].native is None or night.native is None or out[-1].native.night_id == night.native.night_id)
        ):
            # Merge richer fields onto existing record
            prev = out[-1]
            for k, v in night.metrics.items():
                prev.metrics.setdefault(k, v)
            prev.samples.update(night.samples)
            if len(out) >= MAX_NIGHTS_PER_IMPORT:
                break
            continue
        out.append(night)
        if len(out) >= MAX_NIGHTS_PER_IMPORT:
            break
    return out


# ---------------------------------------------------------------------------
# Off-loop Withings export parsers (.zip / sleep.csv / .json)
# ---------------------------------------------------------------------------


def _parse_sleep_csv_text(text: str) -> list[ImportedSleepNight]:
    """Parse Withings GDPR export `sleep.csv` text."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return []
    col_map = {c.strip().lower(): c for c in reader.fieldnames if c}

    def get_col(row: dict[str, Any], *aliases: str) -> Any:
        for alias in aliases:
            orig = col_map.get(alias.lower())
            if orig is not None and row.get(orig) not in (None, ""):
                return row[orig]
        return None

    nights: list[ImportedSleepNight] = []
    for row in reader:
        start_ts = _parse_epoch_or_iso(get_col(row, "from", "start", "startdate", "start_date"))
        end_ts = _parse_epoch_or_iso(get_col(row, "to", "end", "enddate", "end_date"))
        if not start_ts or not end_ts or end_ts <= start_ts:
            continue

        metrics: dict[str, float] = {}
        light_s = _safe_float(get_col(row, "light (s)", "light_sleep_duration", "lightsleepduration"))
        if light_s is None:
            _v = _safe_float(get_col(row, "light_min"))
            light_s = _v * 60.0 if _v is not None else None
        deep_s = _safe_float(get_col(row, "deep (s)", "deep_sleep_duration", "deepsleepduration"))
        if deep_s is None:
            _v = _safe_float(get_col(row, "deep_min"))
            deep_s = _v * 60.0 if _v is not None else None
        rem_s = _safe_float(get_col(row, "rem (s)", "rem_sleep_duration", "remsleepduration"))
        if rem_s is None:
            _v = _safe_float(get_col(row, "rem_min"))
            rem_s = _v * 60.0 if _v is not None else None
        awake_s = _safe_float(get_col(row, "awake (s)", "wakeupduration", "total_time_awake"))
        if awake_s is None:
            _v = _safe_float(get_col(row, "awake_min"))
            awake_s = _v * 60.0 if _v is not None else None
        to_sleep_s = _safe_float(get_col(row, "duration to sleep (s)", "durationtosleep", "sleep_latency"))
        if to_sleep_s is None:
            _v = _safe_float(get_col(row, "time_to_sleep_min"))
            to_sleep_s = _v * 60.0 if _v is not None else None
        to_wake_s = _safe_float(get_col(row, "duration to wake up (s)", "durationtowakeup", "wake_up_latency"))
        if to_wake_s is None:
            _v = _safe_float(get_col(row, "time_to_wakeup_min"))
            to_wake_s = _v * 60.0 if _v is not None else None
        snoring_s = _safe_float(get_col(row, "snoring (s)", "snoring"))
        if snoring_s is None:
            _v = _safe_float(get_col(row, "snoring_min"))
            snoring_s = _v * 60.0 if _v is not None else None
        total_sleep_s = _safe_float(get_col(row, "total_sleep_time (s)", "total_sleep_time"))
        if total_sleep_s is None:
            _v = _safe_float(get_col(row, "total_sleep_min"))
            total_sleep_s = _v * 60.0 if _v is not None else None
        in_bed_s = _safe_float(get_col(row, "total_time_in_bed (s)", "total_timeinbed", "time in bed (s)"))
        if in_bed_s is None:
            _v = _safe_float(get_col(row, "time_in_bed_min"))
            in_bed_s = _v * 60.0 if _v is not None else None

        if light_s is not None:
            metrics["light_sleep"] = round(light_s / 60.0, 2)
        if deep_s is not None:
            metrics["deep_sleep"] = round(deep_s / 60.0, 2)
        if rem_s is not None:
            metrics["rem_sleep"] = round(rem_s / 60.0, 2)
        if awake_s is not None:
            metrics["awake_duration"] = round(awake_s / 60.0, 2)
        if to_sleep_s is not None:
            metrics["time_to_sleep"] = round(to_sleep_s / 60.0, 2)
        if to_wake_s is not None:
            metrics["time_to_wakeup"] = round(to_wake_s / 60.0, 2)
        if snoring_s is not None:
            metrics["snoring_duration"] = round(snoring_s / 60.0, 2)

        if total_sleep_s is None and (light_s is not None or deep_s is not None or rem_s is not None):
            total_sleep_s = (light_s or 0.0) + (deep_s or 0.0) + (rem_s or 0.0)
        if total_sleep_s is not None:
            metrics["total_sleep_time"] = round(total_sleep_s / 60.0, 2)

        if in_bed_s is None:
            in_bed_s = float(end_ts - start_ts)
        metrics["time_in_bed"] = round(in_bed_s / 60.0, 2)

        eff = _safe_float(get_col(row, "sleep efficiency", "sleep_efficiency", "efficiency_pct"))
        if eff is not None:
            metrics["sleep_efficiency"] = round(eff * 100.0 if 0.0 <= eff <= 1.0 else eff, 1)
        elif total_sleep_s is not None and in_bed_s > 0:
            metrics["sleep_efficiency"] = round(min(100.0, max(0.0, (total_sleep_s / in_bed_s) * 100.0)), 1)

        score = _safe_float(get_col(row, "sleep score", "sleep_score"))
        if score is not None:
            metrics["sleep_score"] = round(score, 1)

        wake_cnt = _safe_float(get_col(row, "wake up", "wakeups", "wakeupcount", "wake_up_count", "wakeup_count"))
        if wake_cnt is not None:
            metrics["wakeup_count"] = round(wake_cnt)

        snore_cnt = _safe_float(get_col(row, "snoring episodes", "snoringepisodecount", "snoring_count", "snoring_episodes"))
        if snore_cnt is not None:
            metrics["snoring_episodes"] = round(snore_cnt)

        hr_avg = _safe_float(get_col(row, "average heart rate", "hr_average", "average_heart_rate", "hr_avg_bpm"))
        if hr_avg is not None:
            metrics["average_heart_rate"] = round(hr_avg, 1)
        hr_min = _safe_float(get_col(row, "heart rate (min)", "hr_min", "min_heart_rate", "hr_min_bpm"))
        if hr_min is not None:
            metrics["minimum_heart_rate"] = round(hr_min, 1)
        hr_max = _safe_float(get_col(row, "heart rate (max)", "hr_max", "max_heart_rate", "hr_max_bpm"))
        if hr_max is not None:
            metrics["maximum_heart_rate"] = round(hr_max, 1)

        rr_avg = _safe_float(get_col(row, "respiratory rate (avg)", "rr_average", "average_respiration_rate", "rr_avg_bpm"))
        if rr_avg is not None:
            metrics["average_respiratory_rate"] = round(rr_avg, 1)

        hrv_rmssd = _safe_float(get_col(row, "hrv_rmssd_ms", "hrv_rmssd"))
        if hrv_rmssd is not None and hrv_rmssd > 0:
            metrics["hrv_rmssd"] = round(hrv_rmssd, 1)

        ahi = _safe_float(get_col(row, "apnea hypopnea index", "apnea_hypopnea_index", "ahi"))
        if ahi is not None and ahi >= 0:
            metrics["apnea_hypopnea_index"] = round(ahi, 2)

        bd = _safe_float(get_col(row, "breathing disturbances", "breathing_disturbances_intensity"))
        if bd is not None and bd >= 0:
            metrics["breathing_disturbances"] = round(bd, 1)

        nights.append(
            ImportedSleepNight(
                start_ts=start_ts,
                end_ts=end_ts,
                metrics=metrics,
                source="withings_csv",
            )
        )
    return nights


def _parse_json_or_scalar_series(raw: Any) -> list[float] | None:
    if raw is None or raw == "":
        return None
    text = str(raw).strip()
    if text.startswith("[") and text.endswith("]"):
        try:
            arr = json.loads(text)
            if isinstance(arr, list):
                out: list[float] = []
                for item in arr:
                    val = _safe_float(item)
                    if val is None:
                        out = []
                        break
                    out.append(val)
                if out:
                    return out
        except ValueError:
            pass
    val = _safe_float(text)
    return [val] if val is not None else None


def _parse_raw_bed_series(text: str) -> list[tuple[int, int, float]]:
    """Parse Withings GDPR raw_bed_*.csv `(start, duration, value)` scalar or JSON-array rows."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return []
    col_map = {c.strip().lower(): c for c in reader.fieldnames if c}
    start_col = col_map.get("start")
    dur_col = col_map.get("duration")
    val_col = col_map.get("value")
    if not start_col or not val_col:
        return []

    rows: list[tuple[int, int, float]] = []
    for row in reader:
        if len(rows) >= RAW_SLEEP_STATE_MAX_ROWS:
            break
        ts = _parse_epoch_or_iso(row.get(start_col))
        vals = _parse_json_or_scalar_series(row.get(val_col))
        if ts is None or not vals:
            continue
        durs = _parse_json_or_scalar_series(row.get(dur_col)) if dur_col else None
        cur_ts = ts
        for idx, val in enumerate(vals):
            if len(rows) >= RAW_SLEEP_STATE_MAX_ROWS:
                break
            dur_raw = durs[idx] if (durs and idx < len(durs)) else (durs[0] if durs else 60.0)
            dur = int(dur_raw) if dur_raw and dur_raw > 0 else 60
            dur = min(dur, 6 * 3600)
            rows.append((cur_ts, dur, val))
            cur_ts += dur
    return rows


def _attach_raw_series_to_nights(
    nights: list[ImportedSleepNight],
    raw_series: dict[str, list[tuple[int, int, float]]],
) -> None:
    """Attach parsed minute-level sleep-state / HR / RR / snoring onto matching nights."""
    if not nights or not raw_series:
        return
    # Index nights cleanly in chronological order using pointer scan (O(N + M))
    nights_sorted = sorted(nights, key=lambda n: n.start_ts)
    for kind, points in raw_series.items():
        if not points:
            continue
        points_sorted = sorted(points, key=lambda p: p[0])
        ni = 0
        n_len = len(nights_sorted)
        for ts, dur, val in points_sorted:
            while ni < n_len and nights_sorted[ni].end_ts < ts:
                ni += 1
            if ni >= n_len:
                break
            night = nights_sorted[ni]
            if ts < night.start_ts - 600:
                continue
            steps = max(1, min(60, round(dur / 60.0)))
            for step in range(steps):
                mts = (ts + step * 60) // 60 * 60
                if mts > night.end_ts + 60:
                    break
                sample = night.samples.get(mts)
                if sample is None:
                    sample = MinuteSample(t=mts)
                    night.samples[mts] = sample
                if kind == "sleep_state":
                    # Withings export raw sleep-state values: 0=awake, 1=light, 2=deep, 3=rem
                    sample.stage = max(0, min(15, int(round(val))))
                elif kind == "hr":
                    sample.hr = val
                elif kind == "rr":
                    sample.rr = val
                elif kind == "snoring":
                    sample.snoring = 1 if val > 0 else 0
                elif kind == "sdnn":
                    sample.hrv_sdnn = int(round(val))


def _parse_openthings_backup_json(raw_obj: dict[str, Any]) -> list[ImportedSleepNight]:
    """Losslessly parse an OpenThings native sleep export JSON (`openthings_sleep_export_v1`).

    The export's checksum must match its nights, or the whole file is refused (a damaged
    or edited backup must not replace history). Every night keeps its own ``NightSession``
    so the restore puts back exactly what was exported.
    """
    raw_nights = raw_obj.get("nights")
    if not isinstance(raw_nights, list):
        return []
    expected = str(raw_obj.get("sha256") or "").strip().lower()
    if not expected:
        raise ValueError("The OpenThings backup has no checksum, so it cannot be verified")
    if expected != _sha256_hex(_canonical_json_bytes(raw_nights)):
        raise ValueError("The OpenThings backup does not match its checksum (damaged or edited); nothing was imported")
    out: list[ImportedSleepNight] = []
    for item in raw_nights:
        if not isinstance(item, dict) or not item.get("start_ts"):
            continue
        ns = NightSession.from_dict(item)
        if ns.end_ts <= ns.start_ts:
            continue
        m = _derive_night_metrics(ns)
        metrics: dict[str, float] = {
            "total_sleep_time": round(m["total_sleep_s"] / 60.0, 2),
            "time_in_bed": round(m["time_in_bed_s"] / 60.0, 2),
            "light_sleep": round(m["light_s"] / 60.0, 2),
            "deep_sleep": round(m["deep_s"] / 60.0, 2),
            "rem_sleep": round(m["rem_s"] / 60.0, 2),
            "awake_duration": round(m["awake_s"] / 60.0, 2),
            "wakeup_count": float(m["wakeup_count"]),
            "snoring_duration": round(m["snoring_s"] / 60.0, 2),
            "snoring_episodes": float(m["snoring_episodes"]),
        }
        if m["efficiency"] is not None:
            metrics["sleep_efficiency"] = float(m["efficiency"])
        if m["duration_to_sleep_s"] is not None:
            metrics["time_to_sleep"] = round(m["duration_to_sleep_s"] / 60.0, 2)
        if m["duration_to_wakeup_s"] is not None:
            metrics["time_to_wakeup"] = round(m["duration_to_wakeup_s"] / 60.0, 2)
        if m["hr_avg"] is not None:
            metrics["average_heart_rate"] = float(m["hr_avg"])
        if m["hr_min"] is not None:
            metrics["minimum_heart_rate"] = float(m["hr_min"])
        if m["hr_max"] is not None:
            metrics["maximum_heart_rate"] = float(m["hr_max"])
        if m["rr_avg"] is not None:
            metrics["average_respiratory_rate"] = float(m["rr_avg"])
        if m["hrv_rmssd"] is not None:
            metrics["hrv_rmssd"] = float(m["hrv_rmssd"])
        if m["hrv_sdnn"] is not None:
            metrics["hrv_sdnn"] = float(m["hrv_sdnn"])
        if m["hrv_recovery_delta"] is not None:
            metrics["hrv_recovery_delta"] = float(m["hrv_recovery_delta"])
        if m["ahi"] is not None:
            metrics["apnea_hypopnea_index"] = float(m["ahi"])
        if m["breathing_prob"] is not None:
            metrics["breathing_disturbances"] = float(m["breathing_prob"])
        ws_score = _safe_float((ns.withings_score or {}).get("score"))
        if ws_score is not None:
            metrics["sleep_score"] = ws_score
        out.append(
            ImportedSleepNight(
                start_ts=ns.start_ts,
                end_ts=ns.end_ts,
                metrics=metrics,
                samples=ns.samples,
                source="openthings_json",
                native=ns,
            )
        )
    return out


def _parse_json_export(raw_obj: Any) -> list[ImportedSleepNight]:
    """Parse OpenThings native backup JSON or Withings API/JSON sleep summary dump."""
    if isinstance(raw_obj, dict) and raw_obj.get("format") == EXPORT_FORMAT_ID:
        return _parse_openthings_backup_json(raw_obj)
    if isinstance(raw_obj, dict):
        body = raw_obj.get("body")
        if isinstance(body, dict) and isinstance(body.get("series"), list):
            items = body["series"]
        elif isinstance(raw_obj.get("series"), list):
            items = raw_obj["series"]
        else:
            items = [raw_obj]
    elif isinstance(raw_obj, list):
        items = raw_obj
    else:
        return []

    nights: list[ImportedSleepNight] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        start_ts = _parse_epoch_or_iso(item.get("startdate") or item.get("start_date"))
        end_ts = _parse_epoch_or_iso(item.get("enddate") or item.get("end_date"))
        if not start_ts or not end_ts or end_ts <= start_ts:
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        metrics: dict[str, float] = {}
        mapping: tuple[tuple[str, tuple[str, ...], str], ...] = (
            ("sleep_score", ("sleep_score",), "identity"),
            ("sleep_efficiency", ("sleep_efficiency",), "pct_or_ratio"),
            ("total_sleep_time", ("total_sleep_time",), "sec_to_min"),
            ("time_in_bed", ("total_timeinbed", "total_time_in_bed"), "sec_to_min"),
            ("light_sleep", ("lightsleepduration", "light_sleep_duration"), "sec_to_min"),
            ("deep_sleep", ("deepsleepduration", "deep_sleep_duration"), "sec_to_min"),
            ("rem_sleep", ("remsleepduration", "rem_sleep_duration"), "sec_to_min"),
            ("awake_duration", ("total_time_awake", "wakeupduration", "time_awake_during_sleep"), "sec_to_min"),
            ("wakeup_count", ("wakeupcount", "wake_up_count"), "identity"),
            ("time_to_sleep", ("durationtosleep", "sleep_latency"), "sec_to_min"),
            ("time_to_wakeup", ("durationtowakeup", "wake_up_latency"), "sec_to_min"),
            ("snoring_duration", ("snoring",), "sec_to_min"),
            ("snoring_episodes", ("snoringepisodecount", "snoring_count"), "identity"),
            ("average_heart_rate", ("hr_average", "average_heart_rate"), "identity"),
            ("minimum_heart_rate", ("hr_min", "min_heart_rate"), "identity"),
            ("maximum_heart_rate", ("hr_max", "max_heart_rate"), "identity"),
            ("average_respiratory_rate", ("rr_average", "average_respiration_rate"), "identity"),
            ("breathing_disturbances", ("breathing_disturbances_intensity",), "identity"),
            ("apnea_hypopnea_index", ("apnea_hypopnea_index",), "non_negative"),
            ("movement_score", ("mvt_score_avg", "average_movement_score"), "identity"),
            ("hrv_rmssd", ("average_heart_rate_variability_end", "hrv_rmssd"), "identity"),
        )
        for out_key, in_keys, mode in mapping:
            for k in in_keys:
                val = _safe_float(data.get(k))
                if val is not None:
                    conv = _convert_value(val, mode)
                    if conv is not None:
                        metrics[out_key] = conv
                    break
        hrv_start = _safe_float(data.get("average_heart_rate_variability_start"))
        hrv_end = _safe_float(data.get("average_heart_rate_variability_end"))
        if hrv_start is not None and hrv_end is not None:
            metrics["hrv_recovery_delta"] = round(hrv_end - hrv_start, 2)
        nights.append(
            ImportedSleepNight(
                start_ts=start_ts,
                end_ts=end_ts,
                metrics=metrics,
                source="withings_json",
            )
        )
    return nights


def _parse_export_bytes_sync(
    data: bytes,
    filename: str,
    *,
    lookback_days: int = 0,
) -> tuple[list[ImportedSleepNight], list[str]]:
    """Synchronously parse uploaded Withings .zip / sleep.csv / .json bytes off-loop."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(f"Upload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")

    warnings: list[str] = []
    nights: list[ImportedSleepNight] = []
    raw_series: dict[str, list[tuple[int, int, float]]] = {}
    low_name = (filename or "").strip().lower()

    if low_name.endswith(".gz") or data[:2] == b"\x1f\x8b":
        raw_decomp = gzip.decompress(data)
        if len(raw_decomp) > MAX_ZIP_UNCOMPRESSED_BYTES:
            raise ValueError("Gzipped export uncompressed size exceeds safety limit (256 MB)")
        data = raw_decomp
        if low_name.endswith(".gz"):
            low_name = low_name[:-3]

    if low_name.endswith(".zip") or data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            total_uncompressed = sum(info.file_size for info in zf.infolist())
            if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                raise ValueError("ZIP archive uncompressed size exceeds safety limit (256 MB)")
            ot_backup_info = next(
                (
                    info
                    for info in zf.infolist()
                    if not info.is_dir()
                    and info.filename.rsplit("/", 1)[-1].lower() == "openthings_backup.json"
                ),
                None,
            )
            if ot_backup_info is not None:
                obj = json.loads(zf.read(ot_backup_info).decode("utf-8", errors="replace"))
                nights.extend(_parse_json_export(obj))
            else:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    base = info.filename.rsplit("/", 1)[-1].lower()
                    if base == "sleep.csv" or base.endswith("_sleep.csv"):
                        txt = zf.read(info).decode("utf-8", errors="replace")
                        nights.extend(_parse_sleep_csv_text(txt))
                    elif base.startswith("raw_bed_sleep-state") and base.endswith(".csv"):
                        txt = zf.read(info).decode("utf-8", errors="replace")
                        raw_series.setdefault("sleep_state", []).extend(_parse_raw_bed_series(txt))
                    elif base.startswith("raw_bed_hr") and "hrv" not in base and base.endswith(".csv"):
                        txt = zf.read(info).decode("utf-8", errors="replace")
                        raw_series.setdefault("hr", []).extend(_parse_raw_bed_series(txt))
                    elif base.startswith("raw_bed_respiratory") and base.endswith(".csv"):
                        txt = zf.read(info).decode("utf-8", errors="replace")
                        raw_series.setdefault("rr", []).extend(_parse_raw_bed_series(txt))
                    elif base.startswith("raw_bed_snoring") and base.endswith(".csv"):
                        txt = zf.read(info).decode("utf-8", errors="replace")
                        raw_series.setdefault("snoring", []).extend(_parse_raw_bed_series(txt))
                    elif base.startswith("raw_bed_sdnn") and base.endswith(".csv"):
                        txt = zf.read(info).decode("utf-8", errors="replace")
                        raw_series.setdefault("sdnn", []).extend(_parse_raw_bed_series(txt))
                    elif base == "sleep.json":
                        obj = json.loads(zf.read(info).decode("utf-8", errors="replace"))
                        nights.extend(_parse_json_export(obj))
    elif low_name.endswith(".json") or data.lstrip()[:1] in (b"{", b"["):
        obj = json.loads(data.decode("utf-8", errors="replace"))
        nights.extend(_parse_json_export(obj))
    else:
        txt = data.decode("utf-8", errors="replace")
        nights.extend(_parse_sleep_csv_text(txt))

    if lookback_days > 0:
        cutoff = int(time.time()) - lookback_days * 86400
        nights = [n for n in nights if n.end_ts >= cutoff]

    nights = _dedupe_and_build_nights(nights)
    if raw_series:
        if not nights:
            warnings.append("Raw bed series found without summary sleep.csv; attach a sleep.csv export too.")
        else:
            _attach_raw_series_to_nights(nights, raw_series)
    return nights, warnings


# ---------------------------------------------------------------------------
# Recorder metadata + write pipeline
# ---------------------------------------------------------------------------


async def async_apply_imported_sleep(
    hass: HomeAssistant,
    *,
    mac: str,
    nights: list[ImportedSleepNight],
    extra_points: list[ImportedSleepPoint] | None = None,
    dry_run: bool = False,
    overwrite_existing: bool = False,
    import_to_recorder: bool = True,
    import_to_card: bool = True,
) -> dict[str, Any]:
    """Preview or apply normalized sleep nights/points into OpenThings SleepEngine and HA Recorder."""
    hub = _get_hub(hass)
    if hub is None:
        raise RuntimeError("OpenThings hub is not running")

    norm_mac = normalize_mac(mac)
    dev = hub.devices.get(norm_mac)
    if dev is None:
        raise ValueError(f"Unknown OpenThings device: {norm_mac}")
    if dev.model != MODEL_WSM02:
        raise ValueError("Sleep statistics import applies only to WSM02 Sleep devices")

    deduped_nights = _dedupe_and_build_nights(nights)
    target_entities = _resolve_target_entities(hass, norm_mac)
    matched_entities = {k: e.entity_id for k, e in target_entities.items()}

    # Build Recorder point series per metric_key
    points_by_metric: dict[str, dict[datetime, ImportedSleepPoint]] = {}
    for night in deduped_nights:
        bucket = _top_of_hour_utc(night.end_ts)
        for key, val in night.metrics.items():
            if key not in matched_entities:
                continue
            points_by_metric.setdefault(key, {})[bucket] = ImportedSleepPoint(
                metric_key=key,
                start_dt=bucket,
                value=val,
                min_val=val,
                max_val=val,
            )

    for pt in extra_points or []:
        if pt.metric_key not in matched_entities:
            continue
        bucket = pt.start_dt.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        # Summary night points keep precedence over coarse hourly Recorder points
        points_by_metric.setdefault(pt.metric_key, {}).setdefault(
            bucket,
            ImportedSleepPoint(
                metric_key=pt.metric_key,
                start_dt=bucket,
                value=pt.value,
                min_val=pt.min_val if pt.min_val is not None else pt.value,
                max_val=pt.max_val if pt.max_val is not None else pt.value,
            ),
        )

    total_stat_points = sum(len(pts) for pts in points_by_metric.values())
    warnings: list[str] = []
    if not matched_entities:
        warnings.append("No enabled OpenThings Sleep sensor entities found for target device.")

    earliest_ts = deduped_nights[0].start_ts if deduped_nights else None
    latest_ts = deduped_nights[-1].end_ts if deduped_nights else None
    if not deduped_nights and extra_points:
        all_dts = [pt.start_dt for pts in points_by_metric.values() for pt in pts]
        if all_dts:
            earliest_ts = int(min(all_dts).timestamp())
            latest_ts = int(max(all_dts).timestamp())

    preview_nights = [
        {
            "start_ts": n.start_ts,
            "end_ts": n.end_ts,
            "date": datetime.fromtimestamp(n.end_ts, tz=timezone.utc).strftime("%Y-%m-%d"),
            "total_sleep_minutes": n.metrics.get("total_sleep_time"),
            "sleep_score": n.metrics.get("sleep_score"),
            "average_heart_rate": n.metrics.get("average_heart_rate"),
            "hrv_rmssd": n.metrics.get("hrv_rmssd"),
        }
        for n in (deduped_nights[-5:] if deduped_nights else [])
    ]

    result: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "mac": norm_mac,
        "device_name": dev.name,
        "nights_found": len(deduped_nights),
        "nights_merged": 0,
        "nights_skipped_existing": 0,
        "nights_beyond_retention": max(0, len(deduped_nights) - MAX_STORED_NIGHTS),
        "statistics_planned": total_stat_points,
        "statistics_written": 0,
        "entities_matched": sorted(matched_entities.values()),
        "metrics_covered": sorted(points_by_metric.keys()),
        "earliest_epoch": earliest_ts,
        "latest_epoch": latest_ts,
        "sample_nights": preview_nights,
        "warnings": warnings,
    }

    if dry_run:
        return result

    if import_to_card and deduped_nights:
        engine = dev.engine
        # The card keeps MAX_STORED_NIGHTS nights per mat: take the newest that fit.
        kept = deduped_nights[-MAX_STORED_NIGHTS:]
        sessions = [n.to_night_session() for n in kept]
        existing = list(engine.nights.values())
        existing_ids = {id(n) for n in existing}
        # A backup's sessions keep their identity (restore_native_nights); summaries from
        # the cloud or a Withings export are matched to nights by time (merge_imported_nights).
        native = [s for s, n in zip(sessions, kept) if n.native is not None]
        loose = [s for s, n in zip(sessions, kept) if n.native is None]
        merged = 0
        if native:
            restored, _skipped = engine.restore_native_nights(native, overwrite_existing=overwrite_existing)
            merged += restored
        if loose:
            merged += engine.merge_imported_nights(loose, overwrite_existing=overwrite_existing)
        added = [n for n in engine.nights.values() if id(n) not in existing_ids]
        activity_ids = [n.activity_id for n in added if n.activity_id is not None]
        if activity_ids:
            engine._next_activity_id = max(engine._next_activity_id, max(activity_ids) + 1)
        result["nights_merged"] = len(added)
        result["nights_skipped_existing"] = len(sessions) - merged
        result["nights_beyond_retention"] = len(deduped_nights) - len(kept) + (merged - len(added))
        if result["nights_skipped_existing"]:
            warnings.append(
                f"{result['nights_skipped_existing']} night(s) were not added because they overlap nights "
                "already on the card (turn on overwrite to replace them)."
            )
        if result["nights_beyond_retention"]:
            warnings.append(
                f"{result['nights_beyond_retention']} night(s) were left out because the card keeps "
                f"only the newest {MAX_STORED_NIGHTS} nights."
            )
        if added:
            hub._schedule_save()
            hub._notify_update(norm_mac)

    if import_to_recorder and total_stat_points > 0:
        written = await _async_write_recorder_stats(hass, target_entities, points_by_metric, warnings)
        result["statistics_written"] = written

    return result


async def _async_write_recorder_stats(
    hass: HomeAssistant,
    target_entities: dict[str, er.RegistryEntry],
    points_by_metric: dict[str, dict[datetime, ImportedSleepPoint]],
    warnings: list[str],
) -> int:
    """Write validated StatisticMetaData & StatisticData rows into HA Recorder."""
    try:
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.models import (
            StatisticData,
            StatisticMeanType,
            StatisticMetaData,
        )
        from homeassistant.components.recorder.statistics import (
            async_import_statistics,
            list_statistic_ids,
        )
    except ImportError as exc:
        warnings.append(f"Recorder component not available: {exc}")
        return 0

    recorder = get_instance(hass)
    stat_ids = {target_entities[k].entity_id for k in points_by_metric if k in target_entities}
    existing_meta_list = await recorder.async_add_executor_job(list_statistic_ids, hass, stat_ids, None)
    existing_meta_by_id = {
        row["statistic_id"]: row
        for row in existing_meta_list
        if row.get("statistic_id") in stat_ids
    }

    written = 0
    for key, pts_dict in points_by_metric.items():
        if not pts_dict or key not in target_entities:
            continue
        ent_entry = target_entities[key]
        stat_id = ent_entry.entity_id
        spec = WSM02_METRIC_SPECS[key]
        existing = existing_meta_by_id.get(stat_id)
        if existing is not None:
            unit = existing.get("statistics_unit_of_measurement")
            unit_class = existing.get("unit_class")
            has_mean = bool(existing.get("has_mean", True))
            raw_mt = existing.get("mean_type")
            if raw_mt is not None:
                mean_type = raw_mt if isinstance(raw_mt, StatisticMeanType) else StatisticMeanType(int(raw_mt))
            else:
                mean_type = StatisticMeanType.ARITHMETIC if has_mean else StatisticMeanType.NONE
        else:
            unit = spec.unit
            unit_class = spec.unit_class
            has_mean = True
            mean_type = StatisticMeanType.ARITHMETIC

        metadata = StatisticMetaData(
            has_mean=has_mean,
            mean_type=mean_type,
            has_sum=False,
            name=None,
            source="recorder",
            statistic_id=stat_id,
            unit_class=unit_class,
            unit_of_measurement=unit,
        )

        rows: list[StatisticData] = []
        for start_dt in sorted(pts_dict):
            pt = pts_dict[start_dt]
            val = _convert_to_entity_unit(key, pt.value, unit)
            lo = _convert_to_entity_unit(key, pt.min_val, unit) if pt.min_val is not None else val
            hi = _convert_to_entity_unit(key, pt.max_val, unit) if pt.max_val is not None else val
            rows.append(
                StatisticData(
                    start=start_dt,
                    state=val,
                    mean=val,
                    min=lo,
                    max=hi,
                )
            )
        if rows:
            async_import_statistics(hass, metadata, rows)
            written += len(rows)
    return written


# ---------------------------------------------------------------------------
# HA Native Withings Integration Discovery & Import
# ---------------------------------------------------------------------------


def _scan_withings_recorder_entities(hass: HomeAssistant) -> dict[str, tuple[str, str]]:
    """Find live `withings` sleep entities in entity registry: {entity_id: (metric_key, conv)}."""
    ent_reg = er.async_get(hass)
    found: dict[str, tuple[str, str]] = {}
    for entry in ent_reg.entities.values():
        if entry.platform != "withings" or entry.domain != "sensor":
            continue
        matched = _match_ha_withings_suffix(entry.entity_id, entry.unique_id)
        if matched is not None:
            found[entry.entity_id] = matched
    return found


async def async_discover_sleep_sources(hass: HomeAssistant) -> dict[str, Any]:
    """Discover native HA `withings` config entries and Recorder sleep statistics."""
    withings_entries: list[dict[str, Any]] = []
    ent_reg = er.async_get(hass)

    for entry in hass.config_entries.async_entries("withings"):
        rt = getattr(entry, "runtime_data", None)
        has_client = bool(rt is not None and getattr(rt, "client", None) is not None)
        entry_entities = [
            e
            for e in ent_reg.entities.values()
            if e.config_entry_id == entry.entry_id and e.platform == "withings"
        ]
        sleep_matched = [
            e.entity_id
            for e in entry_entities
            if _match_ha_withings_suffix(e.entity_id, e.unique_id) is not None
        ]
        withings_entries.append(
            {
                "entry_id": entry.entry_id,
                "title": entry.title or "Withings",
                "state": str(entry.state.value if hasattr(entry.state, "value") else entry.state),
                "cloud_api_available": has_client,
                "total_entities": len(entry_entities),
                "sleep_entities": len(sleep_matched),
            }
        )

    recorder_candidates: list[dict[str, Any]] = []
    try:
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import list_statistic_ids

        recorder = get_instance(hass)
        all_stats = await recorder.async_add_executor_job(list_statistic_ids, hass, None, "mean")
        known_withings = _scan_withings_recorder_entities(hass)
        for row in all_stats:
            sid = str(row.get("statistic_id") or "")
            if not sid.startswith("sensor."):
                continue
            matched = known_withings.get(sid)
            if matched is None and ("withings" in sid.lower() or sid.startswith("sensor.withings_")):
                matched = _match_ha_withings_suffix(sid)
            if matched is not None:
                recorder_candidates.append(
                    {
                        "statistic_id": sid,
                        "metric_key": matched[0],
                        "unit": row.get("statistics_unit_of_measurement"),
                    }
                )
    except ImportError:
        pass

    return {
        "has_withings_integration": len(withings_entries) > 0,
        "withings_entries": withings_entries,
        "recorder_stat_count": len(recorder_candidates),
        "recorder_candidates": recorder_candidates,
    }


def _convert_cloud_sleep_summary(summary: Any) -> ImportedSleepNight | None:
    start_dt = getattr(summary, "start_date", None)
    end_dt = getattr(summary, "end_date", None)
    if start_dt is None or end_dt is None:
        return None
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=timezone.utc)
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=timezone.utc)
    start_ts = int(start_dt.timestamp())
    end_ts = int(end_dt.timestamp())
    if end_ts <= start_ts:
        return None

    metrics: dict[str, float] = {}
    attr_map: tuple[tuple[str, str, str], ...] = (
        ("sleep_score", "sleep_score", "identity"),
        ("total_sleep_time", "total_sleep_time", "sec_to_min"),
        ("time_in_bed", "total_time_in_bed", "sec_to_min"),
        ("light_sleep", "light_sleep_duration", "sec_to_min"),
        ("deep_sleep", "deep_sleep_duration", "sec_to_min"),
        ("rem_sleep", "rem_sleep_duration", "sec_to_min"),
        ("awake_duration", "total_time_awake", "sec_to_min"),
        ("time_to_sleep", "sleep_latency", "sec_to_min"),
        ("time_to_wakeup", "wake_up_latency", "sec_to_min"),
        ("wakeup_count", "wake_up_count", "identity"),
        ("snoring_duration", "snoring", "sec_to_min"),
        ("snoring_episodes", "snoring_count", "identity"),
        ("average_heart_rate", "average_heart_rate", "identity"),
        ("minimum_heart_rate", "min_heart_rate", "identity"),
        ("maximum_heart_rate", "max_heart_rate", "identity"),
        ("average_respiratory_rate", "average_respiration_rate", "identity"),
        ("sleep_efficiency", "sleep_efficiency", "pct_or_ratio"),
        ("breathing_disturbances", "breathing_disturbances_intensity", "identity"),
        ("apnea_hypopnea_index", "apnea_hypopnea_index", "non_negative"),
        ("movement_score", "average_movement_score", "identity"),
        ("hrv_rmssd", "average_heart_rate_variability_end", "identity"),
    )
    for out_key, attr_name, mode in attr_map:
        raw = getattr(summary, attr_name, None)
        val = _safe_float(raw)
        if val is None:
            continue
        conv = _convert_value(val, mode)
        if conv is not None:
            metrics[out_key] = conv

    hrv_start = _safe_float(getattr(summary, "average_heart_rate_variability_start", None))
    hrv_end = _safe_float(getattr(summary, "average_heart_rate_variability_end", None))
    if hrv_start is not None and hrv_end is not None:
        metrics["hrv_recovery_delta"] = round(hrv_end - hrv_start, 2)

    return ImportedSleepNight(
        start_ts=start_ts,
        end_ts=end_ts,
        metrics=metrics,
        source="ha_withings_cloud",
    )


async def _fetch_cloud_nights(
    entry: Any,
    lookback_days: int,
) -> tuple[list[ImportedSleepNight], list[str]]:
    """Fetch historical sleep summaries directly via HA Withings Cloud client."""
    warnings: list[str] = []
    rt = getattr(entry, "runtime_data", None)
    client = getattr(rt, "client", None) if rt is not None else None
    if client is None:
        raise RuntimeError("Withings Cloud client is not ready (check integration authentication)")

    try:
        from aiowithings import SleepSummaryDataFields, WithingsInvalidParamsError  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(f"aiowithings library is not installed: {exc}") from exc

    since_dt = datetime.now(tz=timezone.utc) - timedelta(days=max(1, min(lookback_days, 3650)))

    primary_fields = [
        SleepSummaryDataFields.SLEEP_SCORE,
        SleepSummaryDataFields.TOTAL_SLEEP_TIME,
        SleepSummaryDataFields.TOTAL_TIME_IN_BED,
        SleepSummaryDataFields.DEEP_SLEEP_DURATION,
        SleepSummaryDataFields.LIGHT_SLEEP_DURATION,
        SleepSummaryDataFields.REM_SLEEP_DURATION,
        SleepSummaryDataFields.TOTAL_TIME_AWAKE,
        SleepSummaryDataFields.TIME_AWAKE_DURING_SLEEP,
        SleepSummaryDataFields.SLEEP_LATENCY,
        SleepSummaryDataFields.WAKE_UP_LATENCY,
        SleepSummaryDataFields.WAKE_UP_COUNT,
        SleepSummaryDataFields.AVERAGE_HEART_RATE,
        SleepSummaryDataFields.MIN_HEART_RATE,
        SleepSummaryDataFields.MAX_HEART_RATE,
        SleepSummaryDataFields.AVERAGE_RESPIRATION_RATE,
        SleepSummaryDataFields.SNORING,
        SleepSummaryDataFields.SNORING_COUNT,
        SleepSummaryDataFields.SLEEP_EFFICIENCY,
        SleepSummaryDataFields.BREATHING_DISTURBANCES_INTENSITY,
        SleepSummaryDataFields.APNEA_HYPOPNEA_INDEX,
        SleepSummaryDataFields.AVERAGE_MOVEMENT_SCORE,
        SleepSummaryDataFields.AVERAGE_HEART_RATE_VARIABILITY_START,
        SleepSummaryDataFields.AVERAGE_HEART_RATE_VARIABILITY_END,
    ]
    try:
        summaries = await client.get_sleep_summary_since(
            sleep_summary_since=since_dt,
            sleep_summary_data_fields=primary_fields,
        )
    except WithingsInvalidParamsError:
        warnings.append("Retrying Withings Cloud query with baseline sleep fields.")
        fallback_fields = [
            SleepSummaryDataFields.SLEEP_SCORE,
            SleepSummaryDataFields.TOTAL_SLEEP_TIME,
            SleepSummaryDataFields.TOTAL_TIME_IN_BED,
            SleepSummaryDataFields.DEEP_SLEEP_DURATION,
            SleepSummaryDataFields.LIGHT_SLEEP_DURATION,
            SleepSummaryDataFields.REM_SLEEP_DURATION,
            SleepSummaryDataFields.TOTAL_TIME_AWAKE,
            SleepSummaryDataFields.SLEEP_LATENCY,
            SleepSummaryDataFields.WAKE_UP_LATENCY,
            SleepSummaryDataFields.WAKE_UP_COUNT,
            SleepSummaryDataFields.AVERAGE_HEART_RATE,
            SleepSummaryDataFields.MIN_HEART_RATE,
            SleepSummaryDataFields.MAX_HEART_RATE,
            SleepSummaryDataFields.AVERAGE_RESPIRATION_RATE,
            SleepSummaryDataFields.SNORING,
            SleepSummaryDataFields.SNORING_COUNT,
            SleepSummaryDataFields.SLEEP_EFFICIENCY,
        ]
        summaries = await client.get_sleep_summary_since(
            sleep_summary_since=since_dt,
            sleep_summary_data_fields=fallback_fields,
        )

    nights: list[ImportedSleepNight] = []
    for item in summaries or []:
        night = _convert_cloud_sleep_summary(item)
        if night is not None:
            nights.append(night)
    return nights, warnings


async def _fetch_recorder_sleep_history(
    hass: HomeAssistant,
    *,
    entry_id: str | None = None,
    lookback_days: int = 3650,
    statistic_ids: list[str] | None = None,
) -> tuple[list[ImportedSleepNight], list[ImportedSleepPoint], list[str]]:
    """Read native HA `withings` statistics from Recorder and cluster into nights + points."""
    warnings: list[str] = []
    try:
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import (
            list_statistic_ids,
            statistics_during_period,
        )
    except ImportError as exc:
        raise RuntimeError(f"HA Recorder component not available: {exc}") from exc

    ent_reg = er.async_get(hass)
    stat_mapping: dict[str, tuple[str, str]] = {}

    if statistic_ids:
        for sid in statistic_ids:
            e = ent_reg.async_get(sid)
            matched = _match_ha_withings_suffix(sid, e.unique_id if e else None)
            if matched:
                stat_mapping[sid] = matched
    else:
        for entry in ent_reg.entities.values():
            if entry.platform != "withings" or entry.domain != "sensor":
                continue
            if entry_id and entry.config_entry_id != entry_id:
                continue
            matched = _match_ha_withings_suffix(entry.entity_id, entry.unique_id)
            if matched:
                stat_mapping[entry.entity_id] = matched

    recorder = get_instance(hass)
    meta_rows = await recorder.async_add_executor_job(list_statistic_ids, hass, None, "mean")
    meta_by_id = {
        str(r.get("statistic_id")): r
        for r in meta_rows
        if str(r.get("statistic_id") or "").startswith("sensor.")
    }

    # Fall back to matching orphaned/historical sensor.withings_* IDs if registry was cleaned
    if not stat_mapping and not entry_id:
        for sid in meta_by_id:
            if "withings" in sid.lower():
                matched = _match_ha_withings_suffix(sid)
                if matched:
                    stat_mapping[sid] = matched

    active_ids = {sid for sid in stat_mapping if sid in meta_by_id}
    if not active_ids:
        return [], [], warnings

    start_dt = datetime.now(tz=timezone.utc) - timedelta(days=max(1, min(lookback_days, 3650)))
    stats = await recorder.async_add_executor_job(
        statistics_during_period,
        hass,
        start_dt,
        None,
        active_ids,
        "hour",
        None,
        {"mean", "min", "max", "state"},
    )

    points: list[ImportedSleepPoint] = []
    # Cluster points occurring within the same local morning/night bucket into synthetic nights
    # for SleepEngine 30-night card backfill.
    day_buckets: dict[int, dict[str, float]] = {}

    for sid, rows in (stats or {}).items():
        if sid not in stat_mapping:
            continue
        metric_key, conv_mode = stat_mapping[sid]
        src_unit = (meta_by_id.get(sid) or {}).get("statistics_unit_of_measurement")
        for row in rows:
            raw_mean = row.get("mean")
            if raw_mean is None:
                raw_mean = row.get("state")
            val_num = _safe_float(raw_mean)
            if val_num is None:
                continue
            val = _convert_value(val_num, conv_mode, src_unit)
            if val is None:
                continue

            raw_min = _safe_float(row.get("min"))
            raw_max = _safe_float(row.get("max"))
            lo = _convert_value(raw_min, conv_mode, src_unit) if raw_min is not None else val
            hi = _convert_value(raw_max, conv_mode, src_unit) if raw_max is not None else val

            start_epoch = row.get("start")
            if isinstance(start_epoch, (int, float)):
                pt_dt = datetime.fromtimestamp(float(start_epoch), tz=timezone.utc)
            elif isinstance(start_epoch, datetime):
                pt_dt = start_epoch.astimezone(timezone.utc)
            else:
                continue

            points.append(
                ImportedSleepPoint(
                    metric_key=metric_key,
                    start_dt=pt_dt,
                    value=val,
                    min_val=lo,
                    max_val=hi,
                )
            )
            bucket_ts = int(pt_dt.timestamp()) // 3600 * 3600
            day_buckets.setdefault(bucket_ts, {})[metric_key] = val

    nights: list[ImportedSleepNight] = []
    for bucket_ts in sorted(day_buckets):
        metrics = day_buckets[bucket_ts]
        in_bed_min = metrics.get("time_in_bed") or metrics.get("total_sleep_time")
        dur_s = int(in_bed_min * 60.0) if in_bed_min and in_bed_min > 60 else 7 * 3600
        start_ts = max(946684800, bucket_ts - dur_s)
        nights.append(
            ImportedSleepNight(
                start_ts=start_ts,
                end_ts=bucket_ts,
                metrics=metrics,
                source="ha_withings_recorder",
            )
        )

    return nights, points, warnings


async def async_import_from_ha_withings(
    hass: HomeAssistant,
    *,
    mac: str,
    withings_entry_id: str | None = None,
    mode: str = "cloud_and_recorder",
    lookback_days: int = 365,
    dry_run: bool = False,
    overwrite_existing: bool = False,
    statistic_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Import historical sleep data from native HA `withings` Cloud API and/or Recorder."""
    all_nights: list[ImportedSleepNight] = []
    all_points: list[ImportedSleepPoint] = []
    warnings: list[str] = []

    selected_entry = None
    entries = hass.config_entries.async_entries("withings")
    if withings_entry_id:
        selected_entry = hass.config_entries.async_get_entry(withings_entry_id)
        if selected_entry is None or selected_entry.domain != "withings":
            raise ValueError(f"Unknown native withings config entry: {withings_entry_id}")
    elif entries:
        selected_entry = entries[0]

    norm_mode = (mode or "cloud_and_recorder").strip().lower()
    if norm_mode in {"cloud", "cloud_and_recorder"} and selected_entry is not None:
        rt = getattr(selected_entry, "runtime_data", None)
        if rt is not None and getattr(rt, "client", None) is not None:
            try:
                cloud_nights, cloud_warn = await _fetch_cloud_nights(selected_entry, lookback_days)
                all_nights.extend(cloud_nights)
                warnings.extend(cloud_warn)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"Withings Cloud fetch skipped: {exc}")
                if norm_mode == "cloud":
                    raise RuntimeError(f"Withings Cloud fetch failed: {exc}") from exc
        elif norm_mode == "cloud":
            raise RuntimeError("Native Withings Cloud integration client is not loaded")

    if norm_mode in {"recorder", "cloud_and_recorder"}:
        rec_nights, rec_points, rec_warn = await _fetch_recorder_sleep_history(
            hass,
            entry_id=selected_entry.entry_id if selected_entry is not None else None,
            lookback_days=lookback_days,
            statistic_ids=statistic_ids,
        )
        all_nights.extend(rec_nights)
        all_points.extend(rec_points)
        warnings.extend(rec_warn)

    res = await async_apply_imported_sleep(
        hass,
        mac=mac,
        nights=all_nights,
        extra_points=all_points,
        dry_run=dry_run,
        overwrite_existing=overwrite_existing,
    )
    res["source_mode"] = norm_mode
    res["warnings"] = list(dict.fromkeys([*warnings, *res.get("warnings", [])]))
    return res


async def async_import_from_export_bytes(
    hass: HomeAssistant,
    *,
    mac: str,
    data: bytes,
    filename: str = "export.zip",
    lookback_days: int = 0,
    dry_run: bool = False,
    overwrite_existing: bool = False,
) -> dict[str, Any]:
    """Parse Withings official GDPR export (.zip / sleep.csv / .json) off-loop and apply."""
    nights, parse_warnings = await hass.async_add_executor_job(
        lambda: _parse_export_bytes_sync(data, filename, lookback_days=lookback_days)
    )
    res = await async_apply_imported_sleep(
        hass,
        mac=mac,
        nights=nights,
        dry_run=dry_run,
        overwrite_existing=overwrite_existing,
    )
    res["source_mode"] = "export_file"
    res["filename"] = filename
    res["warnings"] = list(dict.fromkeys([*parse_warnings, *res.get("warnings", [])]))
    return res


class OpenThingsImportUploadView(HomeAssistantView):
    """Authenticated admin-only HTTP upload endpoint for Withings ZIP/CSV/JSON exports."""

    url = f"/api/{DOMAIN}/import_withings"
    name = f"api:{DOMAIN}:import_withings"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        user = request.get("hass_user")
        if user is None or not user.is_admin:
            return web.json_response({"ok": False, "error": "Admin privileges required"}, status=403)

        reader = await request.multipart()
        file_bytes: bytes | None = None
        filename = "export.zip"
        mac = ""
        dry_run = False
        overwrite_existing = False
        lookback_days = 0

        while True:
            part = await reader.next()
            if part is None:
                break
            field_name = part.name or ""
            if field_name == "file":
                filename = part.filename or filename
                chunks = bytearray()
                while True:
                    chunk = await part.read_chunk(size=65536)
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if len(chunks) > MAX_UPLOAD_BYTES:
                        return web.json_response(
                            {"ok": False, "error": f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit"},
                            status=413,
                        )
                file_bytes = bytes(chunks)
            elif field_name == "mac":
                mac = (await part.text()).strip()
            elif field_name == "dry_run":
                dry_run = (await part.text()).strip().lower() in {"1", "true", "yes", "on"}
            elif field_name == "overwrite_existing":
                overwrite_existing = (await part.text()).strip().lower() in {"1", "true", "yes", "on"}
            elif field_name == "lookback_days":
                try:
                    lookback_days = max(0, int((await part.text()).strip() or 0))
                except ValueError:
                    lookback_days = 0

        if not mac:
            return web.json_response({"ok": False, "error": "Missing target mac parameter"}, status=400)
        if not file_bytes:
            return web.json_response({"ok": False, "error": "Missing export file"}, status=400)

        try:
            res = await async_import_from_export_bytes(
                hass,
                mac=mac,
                data=file_bytes,
                filename=filename,
                lookback_days=lookback_days,
                dry_run=dry_run,
                overwrite_existing=overwrite_existing,
            )
            return web.json_response(res)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except zipfile.BadZipFile:
            return web.json_response({"ok": False, "error": "Invalid or corrupted ZIP archive"}, status=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("Withings export import failed")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)


class OpenThingsExportDownloadView(HomeAssistantView):
    """Authenticated HTTP download endpoint for portable ZIP/CSV/JSON sleep exports."""

    url = f"/api/{DOMAIN}/export"
    name = f"api:{DOMAIN}:export"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        user = request.get("hass_user")
        if user is None or not user.is_admin:
            return web.json_response({"ok": False, "error": "Administrator access is required"}, status=403)
        hub = None
        for entry in hass.config_entries.async_entries(DOMAIN):
            h = getattr(entry, "runtime_data", None)
            if h is not None:
                hub = h
                break
        if hub is None:
            return web.json_response({"ok": False, "error": "OpenThings hub is not running"}, status=503)

        req_mac = normalize_mac(request.query.get("mac") or "")
        if not req_mac:
            wsm = next((d for d in hub.devices.values() if d.model == MODEL_WSM02), None)
            req_mac = wsm.mac if wsm is not None else ""
        if not req_mac:
            return web.json_response({"ok": False, "error": "No sleep mat configured"}, status=404)

        fmt = str(request.query.get("format") or "zip").strip().lower()
        try:
            # The hub copies the nights in small slices on the event loop (the engine changes
            # there) and computes the overview in the executor; only copies reach the packing.
            dev = hub.devices.get(req_mac)
            if dev is None or dev.model != MODEL_WSM02:
                raise ValueError(f"Unknown sleep mat: {req_mac}")
            nights_overview, nights_raw = await hub.async_export_snapshot(req_mac)
            meta = {"mac": dev.mac, "name": dev.name, "model": dev.model}
            content, content_type, filename = await hass.async_add_executor_job(
                lambda: build_sleep_export(
                    device_meta=meta, nights_overview=nights_overview, nights_raw=nights_raw, fmt=fmt
                )
            )
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("Sleep data export failed")
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

        return web.Response(
            body=content,
            headers={
                "Content-Type": content_type,
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )
