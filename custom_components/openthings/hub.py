"""In-process TLS 1.3 and HTTP Keep-Alive ingestion hub for OpenThings."""

from __future__ import annotations

import asyncio
import copy
import gzip
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import socket
import ssl
import time
import zlib
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs

from aiohttp import web

from .calibration import (
    OP_CAPTURE_BASELINE,
    OP_RESET_CALIB,
    OP_SET_CALIB,
    OP_START,
    OP_STOP,
    clamp_dp_enter,
    decode_telemetry_packet,
    derive_live_key,
    encode_control_packet,
)
from .calibration_session import WEIGHT_UNIT, CalibrationManager
from .certs import ensure_tls_certificates
from .const import (
    BED_SIDE_LEFT,
    BED_SIDE_RIGHT,
    BED_SIDE_SINGLE,
    CONF_BED_ID,
    CONF_BED_NAME,
    CONF_BED_SIDE,
    CONF_AWAKE_ENTITY_ID,
    CONF_HEART_ENTITY_ID,
    CONF_PERSON_ENTITY_ID,
    CUSTOM_FIRMWARE_LIMIT,
    DEBUG_STREAMS_STP,
    DEFAULT_ENABLE_HTTP,
    DEFAULT_HTTP_PORT,
    DEFAULT_TLS_PORT,
    DEFAULT_UDP_PORT,
    DEFAULT_UI_SETTINGS,
    DETAIL_AFTER_EXIT_S,
    DETAIL_ON_REQUEST_MIN_FIRMWARE,
    DETAIL_TRIES,
    DOMAIN,
    EVENT_ASLEEP,
    ASKS_OTHER_SIDE_MIN_FIRMWARE,
    EVENT_AWAKE,
    EVENT_IN_BED,
    EVENT_LIGHT,
    EVENT_OUT_OF_BED,
    HA_STORAGE_MIRROR_NIGHTS,
    LEGACY_STORAGE_KEYS,
    MAX_STORED_NIGHTS,
    MODEL_SCT01,
    MODEL_WBS05,
    MODEL_WSM02,
    NONCE_PER_SOURCE,
    NONCE_SOURCES,
    NONCE_TTL_S,
    SCALE_MEASURE_TYPES,
    SESSION_CLOCK_SKEW_S,
    SESSION_LIMIT,
    SESSION_MAX_AGE_S,
    SESSION_REVOKED_LIMIT,
    SESSIONS_PER_MAT,
    SIGNAL_DEVICE_NEW,
    SIDE_QUESTION_S,
    SIDE_WITNESS_S,
    SLEEP_PUSH_MIN_FIRMWARE,
    SIGNAL_DEVICE_UPDATE,
    EDGE_HOLD_MIN_FIRMWARE,
    STAY_END_EVENT_MIN_FIRMWARE,
    STORAGE_KEY,
    THERMO_MEASURE_TYPES,
    VALID_BED_SIDES,
    firmware_at_least,
    normalize_mac,
    normalize_person_entity_id,
    slugify_bed_id,
)
from .dual_mat_fusion import (
    FrozenFusionInput,
    FusionCache,
    build_fused_night_detail,
    build_fused_snapshot,
    freeze_fusion_input,
    fuse_frozen,
    fused_night_detail,
    fused_overview_row,
    fusion_key,
    live_partner_signal,
    overlapping_partner_nights,
)
from .debug_streams import derive_night_detail, index_rows, movement_minutes
from .live_vitals import LiveVitalsEstimator
from .presence import mat_freshness, mat_is_stale, newer_presence
from .sleep_engine import (
    SleepEngine,
    _derive_night_metrics,
    _opt_float,
    _opt_int,
    clamp_event_epoch,
    compute_withings_score,
    history_page,
    overview_row,
)
from .watch import WatchLinks
from .rekey import REPORT_MAGIC as REKEY_REPORT_MAGIC, RekeyManager
from .wifi_remote import REPORT_MAGIC as WIFI_REPORT_MAGIC, WifiRemoteManager
from .storage import DebugStreamStore, MatReportStore, RedundantSleepStore
from .snore_clips import (
    KEEP_SECONDS as CLIP_KEEP_SECONDS,
    MAGIC as CLIP_MAGIC,
    SNORE_CLIPS_MIN_FIRMWARE,
    SnoreClipStore,
)

try:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.dispatcher import async_dispatcher_send
    from homeassistant.helpers.event import async_track_time_interval
    from homeassistant.helpers.storage import Store
except ImportError:  # pragma: no cover - allows standalone hub testing
    HomeAssistant = Any  # type: ignore[assignment,misc]
    async_dispatcher_send = None  # type: ignore[assignment]
    async_track_time_interval = None  # type: ignore[assignment]
    Store = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1
WIFI_OTA_TTL_S = 7200
WIFI_OTA_ACTIVE_GRACE_S = 600  # a staged update with a chunk served this recently is never expired

# A WSM02 firmware container (the layout the build tools in firmware/ produce and check).
_FW_IDENTITY = 0x500001
_FW_SECTION_KIND = 0x100001


def validate_wsm02_container(image: bytes) -> int:
    """Check the WSM02 container framing and every CRC; return the version in its header.

    This is the part of the vendor's own check that does not need the image's contents to be
    understood: right length, the WSM02 identity, the header and section CRCs. A truncated or
    foreign file, or one a byte was changed in, fails here instead of being written to a mat.
    """

    def u32(offset: int) -> int:
        return int.from_bytes(image[offset : offset + 4], "little")

    size = len(image)
    if size < 0x100 or u32(0) != size:
        raise ValueError("Not a WSM02 firmware image (length does not match its header)")
    if u32(4) != 1 or u32(0x2C) != _FW_IDENTITY:
        raise ValueError("Not a WSM02 firmware image (wrong identity)")
    for offset, first, last in ((0x28, 0, 0x28), (0x80, 0x2C, 0x80), (size - 4, 0, size - 4)):
        if u32(offset) != zlib.crc32(image[first:last]):
            raise ValueError("Firmware image is damaged (checksum mismatch)")
    sections = [tuple(u32(0x30 + 20 * i + 4 * j) for j in range(5)) for i in range(4)]
    for i, (kind, start, length, crc, _version) in enumerate(sections):
        end = sections[i + 1][1] if i < 3 else size - 4
        if kind != _FW_SECTION_KIND + i or not (0x84 <= start < start + length <= end <= size - 4):
            raise ValueError("Firmware image is damaged (section layout)")
        if zlib.crc32(image[start:end]) != crc:
            raise ValueError("Firmware image is damaged (section checksum)")
    version = u32(8)
    if not 0 < version <= 0xFFFFFF:
        raise ValueError("Firmware image has no valid version")
    return version


STALE_CHECK_INTERVAL = timedelta(seconds=60)
# Live view: a mat told to stream (header dispatched) that sends nothing for this long
# cannot reach the hub's UDP port from where it is.
# A live frame at most this far behind the newest one (in sequence and in mat uptime) is a
# late packet; a mat restart drops both counters by far more.
UDP_REORDER_SEQ = 64
UDP_REORDER_MS = 5000
LIVE_NO_FRAMES_S = 15.0
# How long a mat normally takes to pick up the live command at its next check-in.
LIVE_CHECKIN_MAX_S = 120

MAX_HTTP_BODY_BYTES = 2 * 1024 * 1024
DEFAULT_HW_SETTINGS: dict[str, bool] = {
    "microphone_snoring": True,
    "sensitive_presence": False,
    "apnea_detection": True,
    "high_frequency_sync": True,
    "debug_streams": False,
    "snore_clips": False,
}
# Settings that switch a microphone or audio upload on. When the archive could only be
# recovered from an older copy, the owner may have turned one of these off after that
# copy was written; it is not known, so each comes back off and the owner turns it on again.
PRIVACY_SETTINGS_OFF_ON_STALE_RECOVERY = ("microphone_snoring", "snore_clips", "debug_streams")

# What the presence entities read from a snapshot; held as it was while a calibration runs.
_HELD_SNAPSHOT_KEYS = (
    "in_bed", "bed_state", "bed_state_since_ts", "bed_state_reason", "asleep", "likely_asleep", "sleep_stage",
)

def _opt_stamp(value: Any) -> float:
    """A saved epoch-seconds stamp, 0.0 when absent or unusable."""
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return 0.0
    return stamp if stamp > 0 and stamp == stamp else 0.0


def _restore_measurement_state(
    saved: dict[str, Any], measure_map: dict[int, tuple[str, float]], ts_field: str
) -> dict[str, Any]:
    """Scale or thermometer values from storage, each with the time it was measured.

    State saved before per-field times existed holds the values and one overall time
    (``ts_field``). Each value that has no time of its own gets that overall time, so a
    delayed upload of an older reading is compared with a real time instead of zero and
    cannot replace a newer value.
    """
    state = copy.deepcopy(saved)
    raw_at = state.get("measured_at")
    measured_at: dict[str, int] = {}
    if isinstance(raw_at, dict):
        for name, stamp in raw_at.items():
            stamp = _opt_stamp(stamp)
            if stamp:
                measured_at[str(name)] = int(stamp)
    overall = int(_opt_stamp(state.get(ts_field)))
    if overall:
        for name, _scale in measure_map.values():
            if state.get(name) is not None and name not in measured_at:
                measured_at[name] = overall
    state["measured_at"] = measured_at
    return state


def _subnet24(ip: str) -> str:
    """`192.0.2.x` for an IPv4 address (first three numbers), else an empty string."""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return ""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if not isinstance(addr, ipaddress.IPv4Address):
        return ""
    return ".".join(str(addr).split(".")[:3]) + ".x"


def _clean_bed_side(raw: Any) -> str:
    val = str(raw or BED_SIDE_SINGLE).strip().lower()
    return val if val in VALID_BED_SIDES else BED_SIDE_SINGLE


@dataclass
class OpenThingsDevice:
    """Registered physical Withings device and its live local state."""

    mac: str
    name: str
    model: int = MODEL_WSM02
    secret: str = field(default="", repr=False)
    kl_secret: str = field(default="", repr=False)
    ble_mac: str = ""
    user_id: int = 1
    user_name: str = "User"
    person_entity_id: str = ""
    # Optional witnesses of this sleeper's nights, from the options (watch.py).
    heart_entity_id: str = ""
    awake_entity_id: str = ""
    bed_id: str = ""
    bed_name: str = ""
    bed_side: str = BED_SIDE_SINGLE
    hardware_settings: dict[str, bool] = field(
        default_factory=lambda: dict(DEFAULT_HW_SETTINGS)
    )
    # When the owner last changed a hardware setting (epoch seconds; 0 = never, or saved
    # before this was kept). Storage copies are merged by it: the newest choice wins.
    hardware_settings_at: float = 0.0
    engine: SleepEngine = field(default_factory=SleepEngine)
    scale_state: dict[str, Any] = field(default_factory=dict)
    thermo_state: dict[str, Any] = field(default_factory=dict)
    last_seen: float = 0.0
    last_ip: str = ""
    # Whether the mat's last authenticated request came over TLS (None: not since this run).
    last_secure: bool | None = None
    last_sync_latency_ms: float = 0.0
    firmware_version: int | None = None
    bootloader_version: int | None = None
    mfg_id: str = ""
    session_count: int = 0
    active_activity_id: int | None = None

    calibration_profile: dict[str, Any] = field(default_factory=dict)
    # Mat's own numbers on recent asleep/awake pushes (firmware 106+), oldest first;
    # stored so a Home Assistant restart does not lose them.
    sleep_push_evidence: list[dict[str, Any]] = field(default_factory=list)
    # Firmware 130+: may this mat vouch for a sleeper on its side? True from its own "in bed" on, False for the rest of
    # the stay once it has asked about little weight itself, None for unknown. Not stored: after a restart of Home
    # Assistant nobody vouches until the next time someone gets in. (word, time of the event it rests on)
    side_word: tuple[bool | None, int] = (None, 0)

    def to_storage_dict(self, max_nights: int | None = None) -> dict[str, Any]:
        return {
            "mac": self.mac,
            "name": self.name,
            "model": self.model,
            "ble_mac": self.ble_mac,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "person_entity_id": self.person_entity_id,
            "bed_id": self.bed_id,
            "bed_name": self.bed_name,
            "bed_side": self.bed_side,
            "hardware_settings": dict(self.hardware_settings),
            "hardware_settings_at": self.hardware_settings_at,
            "calibration_profile": copy.deepcopy(self.calibration_profile),
            "engine": self.engine.to_storage_dict(max_nights=max_nights),
            "scale_state": copy.deepcopy(self.scale_state),
            "thermo_state": copy.deepcopy(self.thermo_state),
            "last_seen": self.last_seen,
            "last_ip": self.last_ip,
            "last_sync_latency_ms": self.last_sync_latency_ms,
            "firmware_version": self.firmware_version,
            "bootloader_version": self.bootloader_version,
            "mfg_id": self.mfg_id,
            "session_count": self.session_count,
            "active_activity_id": self.active_activity_id,
            "sleep_push_evidence": [dict(e) for e in self.sleep_push_evidence],
        }


_PUSH_EVIDENCE_FIELDS: tuple[tuple[str, str, float | None], ...] = (
    ("a", "still_awake_pct", 100 / 1024),
    ("w", "woke_up_pct", 100 / 1024),
    ("hf", "heap_free", None),
    ("hm", "heap_min_free", None),
    ("mp", "mic_peak", None),
    ("fi", "heap_idle_free", None),
    ("mi", "heap_idle_min", None),
    ("sc", "heap_sync_cost", None),
)
# Firmware 108 and 109 send these as 0 until they have taken a first sample with Wi-Fi down
# (109 sends sc instead of mi: sc is the largest sync cost measured so far, 0 until one was seen).
_PUSH_EVIDENCE_ZERO_MEANS_UNSET = frozenset({"heap_idle_free", "heap_idle_min", "heap_sync_cost"})

# Pushes kept per mat: a few nights of asleep/awake events.
SLEEP_PUSH_EVIDENCE_KEEP = 48


def parse_sleep_push_evidence(raw: Any) -> dict[str, Any]:
    """Decode the JSON body firmware 106+ attaches to asleep/awake pushes."""
    try:
        body = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {}
    if not isinstance(body, dict):
        return {}
    out: dict[str, Any] = {}
    for key, name, scale in _PUSH_EVIDENCE_FIELDS:
        value = _opt_int(body.get(key))
        if value is None or value < 0:
            continue
        if value == 0 and name in _PUSH_EVIDENCE_ZERO_MEANS_UNSET:
            continue
        out[name] = round(value * scale, 1) if scale else value
    return out


def _compute_ctp() -> dict[str, int]:
    now = datetime.now().astimezone()
    offset = now.utcoffset() or timedelta(0)
    dst_delta = now.dst() or timedelta(0)
    goff = int(offset.total_seconds())
    dst = 1 if dst_delta.total_seconds() > 0 else 0
    ngoff = goff - int(dst_delta.total_seconds()) + (0 if dst else 3600)
    return {"goff": goff, "dst": dst, "ngoff": ngoff}


def _shipped_firmware_digests() -> set[str]:
    """SHA-256 of the image each shipped recipe produces (blocking: reads the recipe folder)."""
    from .firmware_images import FirmwareBuildError, load_recipe, recipe_versions

    digests: set[str] = set()
    for version in recipe_versions():
        try:
            digests.add(str(load_recipe(version)["outputSha256"]).lower())
        except (FirmwareBuildError, KeyError):
            continue
    return digests


def _json_keepalive_response(
    obj: dict[str, Any],
    extra_headers: dict[str, str] | None = None,
) -> web.Response:
    """Build JSON response with explicit Connection: keep-alive for WSM02."""
    text = json.dumps(obj, separators=(",", ":"))
    headers = {
        "Content-Type": "application/json",
        "Connection": "keep-alive",
    }
    if extra_headers:
        headers.update(extra_headers)
    return web.Response(
        text=text,
        status=200,
        headers=headers,
    )


def _build_tls_context(certs_dir: Path, lan_host: str) -> ssl.SSLContext:
    """Create or load ECDSA P-256 certificates and configure TLS 1.3 off-loop."""
    cert_path, key_path = ensure_tls_certificates(certs_dir, lan_host)
    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ssl_ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ssl_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    return ssl_ctx


class _OpenThingsUdpProtocol(asyncio.DatagramProtocol):
    """Receive-only UDP telemetry and ACK dispatcher."""

    def __init__(self, hub: OpenThingsHub) -> None:
        self._hub = hub

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            self._hub._on_udp_datagram(data, addr)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Unhandled calibration UDP datagram error", exc_info=True)

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("Calibration UDP socket error: %s", exc)


LIVE_RECORDING_KEEP = 5


def _write_live_recording(out_dir: Path, mac: str, started: int, data: dict[str, Any]) -> str:
    """Write one gzip JSON recording and keep only the newest few. Runs in the executor."""
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"live_recording_{mac.replace(':', '')}_{started}.json.gz"
    tmp = out_dir / (name + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump({k: v for k, v in data.items() if k != "file"}, fh, separators=(",", ":"))
    os.replace(tmp, out_dir / name)
    old = sorted(
        out_dir.glob("live_recording_*.json.gz"),
        key=lambda p: (p.stat().st_mtime, p.name),
        reverse=True,
    )
    for path in old[LIVE_RECORDING_KEEP:]:
        path.unlink(missing_ok=True)
    return name


# The card's refresh carries this many nights; the rest of the year is fetched separately and
# only when `sleep_history_rev` says it changed.
OVERVIEW_RECENT_NIGHTS = 14
_OVERVIEW_ATTEMPTS = 3  # a history page rebuilt this often if the history keeps changing under it
_OVERVIEW_SLICE = 8  # nights planned per event-loop turn when a long history page is built
_EXPORT_SLICE = 8  # nights copied per event-loop turn when a mat's history is exported


@dataclass
class _OverviewEntry:
    nid: str
    row: dict[str, Any] | None
    stats: dict[str, Any] | None
    night_sig: tuple[Any, ...]  # `sig_of` as frozen when planned
    rev: int
    fusion_key: tuple[Any, ...] | None
    scope: str
    stats_key: tuple[Any, ...] | None


class _HistoryChanged(Exception):
    """A night of a history page disappeared while the page was being built."""


@dataclass
class _OverviewJob:
    entry: _OverviewEntry
    frozen: FrozenFusionInput | None
    minute_ts: list[int] | None
    partner_mac: str | None
    movement: tuple[dict[int, int], dict[int, int]] | None  # own and partner's; None: from the frozen copy


@dataclass
class _OverviewPlan:
    base: dict[str, Any]
    mac: str
    entries: list[_OverviewEntry]
    jobs: list[_OverviewJob]
    partner_mac: str | None
    debug_rows: dict[str, dict[int, dict[str, int]]]


def sig_of(n: Any, partner: OpenThingsDevice | None) -> tuple[Any, ...]:
    """What a night's cached detail depends on: revision, sample count and span, and the partner's movements."""
    beside = [] if partner is None else overlapping_partner_nights(n, partner.engine)
    return (n.rev, len(n.samples), n.start_ts, n.end_ts, tuple(sorted((p.night_id, p.rev) for p in beside)))


def _compute_overview_jobs(
    jobs: list[_OverviewJob], debug_rows: dict[str, dict[int, dict[str, int]]]
) -> dict[str, tuple[dict[str, Any] | None, dict[str, Any] | None]]:
    """Fuse and derive detail for the uncached nights. Pure: runs in an executor thread."""
    out: dict[str, tuple[dict[str, Any] | None, dict[str, Any] | None]] = {}
    for job in jobs:
        row = None
        if job.frozen is not None:
            row = fused_overview_row(job.frozen.night, fuse_frozen(job.frozen, job.partner_mac or ""))
        known = row or job.entry.row
        detail = None
        if debug_rows and known is not None:
            minute_ts = job.minute_ts
            own, partner = job.movement or ({}, {})
            if job.frozen is not None:
                minute_ts = sorted(job.frozen.night.samples)
                own = movement_minutes([job.frozen.night])
                partner = movement_minutes(job.frozen.partner_engine.nights.values())
            detail = derive_night_detail(
                debug_rows,
                minute_ts or [],
                known.get("sleep_start_ts"),
                known.get("sleep_end_ts"),
                own,
                partner,
                indexed=True,
            )["detail"]
        out[job.entry.nid] = (row, detail)
    return out


def _fuse_detail(frozen: FrozenFusionInput, partner_mac: str) -> dict[str, Any]:
    """Fused detail of one copied night. Pure: runs in an executor thread."""
    return fused_night_detail(fuse_frozen(frozen, partner_mac))


class OpenThingsHub:
    """In-process TLS 1.3 and HTTP ingestion hub for Withings hardware."""

    def __init__(
        self,
        hass: HomeAssistant | None,
        *,
        lan_host: str = "127.0.0.1",
        tls_port: int = DEFAULT_TLS_PORT,
        http_port: int = DEFAULT_HTTP_PORT,
        udp_port: int = DEFAULT_UDP_PORT,
        enable_http: bool = DEFAULT_ENABLE_HTTP,
        certs_dir: Path | None = None,
        device_configs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.hass = hass
        # What the config entry looked like when this hub was built, minus stored Bluetooth keys;
        # the entry's update listener reloads only when the new entry differs from it.
        self.config_fingerprint = ""
        self.lan_host = lan_host.strip() or "127.0.0.1"
        self.tls_port = int(tls_port)
        self.http_port = int(http_port)
        self.udp_port = int(udp_port)
        self.enable_http = bool(enable_http)
        if certs_dir is not None:
            self.certs_dir = certs_dir
        elif hass is not None:
            self.certs_dir = Path(hass.config.path(f".storage/{DOMAIN}_certs"))
        else:
            self.certs_dir = Path("/tmp/openthings_certs")

        self.devices: dict[str, OpenThingsDevice] = {}
        # Login nonces per source address (a mat answers on the connection that asked), each with
        # its issue time; a nonce works once. Sessions are sid -> mat MAC, oldest first.
        self._nonces: OrderedDict[str, deque[tuple[str, float]]] = OrderedDict()
        self._sessions: dict[str, str] = {}
        # Provenance of session ids (see `_session_owner`): a key only this hub holds, kept in
        # storage, and the ids deliberately ended (mat's delete, dropped for a newer one).
        self._session_key: bytes = secrets.token_bytes(32)
        self._revoked_sessions: dict[str, None] = {}
        self._pending_cmds: dict[str, str] = {}
        # One-shot `clips_on` / `clips_off` per mat; kept apart from `_pending_cmds` so it
        # never replaces (or is replaced by) reboot/ble/live. Delivered on the next response.
        self._pending_clips: dict[str, str] = {}
        # Mats asked for all their stored minutes: (from when, tries left, asked because a stay ended).
        self._detail_wanted: dict[str, tuple[float, int, bool]] = {}
        # Mats this run has already given the live key to; a Bluetooth key change is offered
        # only after that, because the mat checks its proof under the live key.
        self._live_key_sent: set[str] = set()
        # Mats whose live view was held back because they check in over plain HTTP (logged once).
        self._live_key_withheld: set[str] = set()
        self.rekey = RekeyManager(self)
        self.wifi_remote = WifiRemoteManager(self)
        self.watch_links = WatchLinks(self)
        self.bed_calibration = CalibrationManager(
            self, None if hass is None else Path(hass.config.path("openthings_data")) / "calibration"
        )
        # mac -> (monotonic deadline, occupied, snapshot presence keys) kept while a calibration runs
        self._presence_holds: dict[str, tuple[float, bool, dict[str, Any]]] = {}
        self._wifi_ota: dict[str, dict[str, Any]] = {}
        # mac -> target version of a staged update that ran out of time (shown by the update entity)
        self._wifi_ota_expired: dict[str, int] = {}
        # SHA-256 of every build the integration ships a recipe for (filled by `async_start`).
        self._shipped_firmware_digests: set[str] = set()
        # MACs whose hardware settings changed since their last session (in-memory only).
        self._settings_refresh: set[str] = set()
        self._wifi_ota_by_token: dict[str, str] = {}
        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None
        self._tls_site: web.TCPSite | None = None
        self._http_site: web.TCPSite | None = None
        self._udp_transport: Any = None
        self._udp_protocol: Any = None
        self._resolved_lan_ipv4: str = ""
        self._calib_subs: dict[str, dict[int, tuple[Any, int]]] = {}
        self._calib_keepalive_tasks: dict[str, Any] = {}
        self._calib_last_frame: dict[str, dict[str, Any]] = {}
        self._calib_history: dict[str, deque[dict[str, Any]]] = {}
        self._calib_tx_seq: dict[str, int] = {}
        self._calib_sent_ts: dict[tuple[str, int], float] = {}
        self._calib_rx_meta: dict[str, dict[str, Any]] = {}
        # Per mat while a live subscription exists: when it began, when the live command
        # went out with the mat's reply to /session (None until then) and where the mat
        # was told to send to. Feeds `get_live_link`.
        self._live_watch: dict[str, dict[str, Any]] = {}
        self._calib_ack_waiters: dict[tuple[str, int], Any] = {}
        self._calib_next_sub_id: int = 1
        # Live heart/breathing estimators: exist only while a card asks for them.
        self._calib_vitals: dict[str, LiveVitalsEstimator] = {}
        self._calib_vitals_subs: dict[str, set[int]] = {}
        self._recording_macs: set[str] = set()
        self._fusion_snap_cache: dict[str, tuple[tuple[int, str, int], dict[str, Any]]] = {}
        self._stale_state: dict[str, bool] = {}
        self._stale_unsub: Callable[[], None] | None = None
        self.ui_settings: dict[str, Any] = dict(DEFAULT_UI_SETTINGS)
        self._storage_loaded: bool = False
        self._archive_save_handle: Any = None
        # One archive writer at a time; a save asked for while another runs is folded into
        # the next one (see _async_save_archive_only).
        self._archive_lock = asyncio.Lock()
        self._archive_dirty = False
        self._archive_task: asyncio.Task[None] | None = None
        # Set when the hub shuts down: from then on nothing schedules a later save, the one
        # final save in async_stop covers everything that reached the hub before it.
        self._created = time.time()
        self._stopping = False
        self._archive_status: dict[str, Any] = {}
        self._archive_store: RedundantSleepStore | None = (
            RedundantSleepStore(Path(hass.config.path("openthings_data")))
            if hass is not None
            else None
        )
        # Per-mat firmware debug streams (capture-first); one file per mat, off by default.
        self._debug_store: DebugStreamStore | None = (
            DebugStreamStore(Path(hass.config.path("openthings_data")))
            if hass is not None
            else None
        )
        self._debug_locks: dict[str, asyncio.Lock] = {}
        # The mat's own small debug uploads (type 5 after a reboot): the last few per mat,
        # kept as files; the index is what the event loop reads ({mac: [{epoch, type, size}]}).
        self._report_store: MatReportStore | None = (
            MatReportStore(Path(hass.config.path("openthings_data")))
            if hass is not None
            else None
        )
        self._mat_reports: dict[str, list[dict[str, int]]] = {}
        # Opt-in snoring audio clips (WSM02 firmware SNORE_CLIPS_MIN_FIRMWARE and newer): the
        # store does disk I/O in the executor, the index is the in-memory list the event loop reads ({mac: [{epoch, duration_s, ...}]}).
        self._clip_store: SnoreClipStore | None = (
            SnoreClipStore(Path(hass.config.path("openthings_data")) / "snore_clips")
            if hass is not None
            else None
        )
        self._clip_index: dict[str, list[dict[str, Any]]] = {}
        self._clip_locks: dict[str, asyncio.Lock] = {}
        self._clip_purge_at: float = time.monotonic()
        # In-memory night-detail view of each mat's debug file ({mac: {NAME: {ts: row}}}),
        # replaced wholesale (never edited in place) so reads on the event loop never touch disk.
        self._debug_rows: dict[str, dict[str, dict[int, dict[str, int]]]] = {}
        self._debug_rev: dict[str, int] = {}
        self._detail_cache: OrderedDict[
            tuple[str, str], tuple[tuple[Any, ...], dict[str, Any]]
        ] = OrderedDict()
        self._fusion_cache = FusionCache()
        self._snap_detail_cache: dict[str, tuple[dict[str, Any], int, dict[str, Any]]] = {}
        self._store: Any = (
            Store(hass, STORAGE_VERSION, STORAGE_KEY)
            if (hass is not None and Store is not None)
            else None
        )

        for cfg in device_configs or []:
            self.upsert_device(cfg)

    @property
    def bound_tls_port(self) -> int:
        if self._tls_site and self._tls_site._server and self._tls_site._server.sockets:
            return int(self._tls_site._server.sockets[0].getsockname()[1])
        return self.tls_port

    @property
    def bound_http_port(self) -> int:
        if self._http_site and self._http_site._server and self._http_site._server.sockets:
            return int(self._http_site._server.sockets[0].getsockname()[1])
        return self.http_port

    @property
    def bound_udp_port(self) -> int:
        if self._udp_transport is not None:
            try:
                sockname = self._udp_transport.get_extra_info("sockname")
                if sockname and len(sockname) >= 2:
                    return int(sockname[1])
            except Exception:  # noqa: BLE001
                pass
        return self.udp_port

    def upsert_device(self, cfg: dict[str, Any]) -> OpenThingsDevice:
        """Register or update a configured device while preserving live state."""
        mac = normalize_mac(cfg["mac"])
        bed_name = str(cfg.get(CONF_BED_NAME) or "").strip()
        bed_id = str(cfg.get(CONF_BED_ID) or "").strip()
        if not bed_id and bed_name:
            bed_id = slugify_bed_id(bed_name)
        bed_side = (
            _clean_bed_side(cfg.get(CONF_BED_SIDE))
            if CONF_BED_SIDE in cfg
            else None
        )

        existing = self.devices.get(mac)
        if existing is not None:
            existing.name = str(cfg.get("name") or existing.name)
            existing.model = int(cfg.get("model", existing.model))
            if cfg.get("secret"):
                existing.secret = str(cfg["secret"]).strip()
            if cfg.get("kl_secret"):
                existing.kl_secret = str(cfg["kl_secret"]).strip()
            if cfg.get("ble_mac"):
                existing.ble_mac = str(cfg["ble_mac"]).strip().upper()
            if cfg.get("user_id") is not None:
                existing.user_id = int(cfg["user_id"])
            if cfg.get("user_name"):
                existing.user_name = str(cfg["user_name"]).strip()
            if CONF_PERSON_ENTITY_ID in cfg:
                existing.person_entity_id = normalize_person_entity_id(
                    cfg.get(CONF_PERSON_ENTITY_ID)
                )
            existing.heart_entity_id = str(cfg.get(CONF_HEART_ENTITY_ID, existing.heart_entity_id))
            existing.awake_entity_id = str(cfg.get(CONF_AWAKE_ENTITY_ID, existing.awake_entity_id))
            if CONF_BED_ID in cfg or CONF_BED_NAME in cfg:
                existing.bed_id = bed_id
                existing.bed_name = bed_name
            if bed_side is not None:
                existing.bed_side = bed_side
            return existing

        dev = OpenThingsDevice(
            mac=mac,
            name=str(cfg.get("name") or f"Withings {mac[-5:].replace(':', '')}"),
            model=int(cfg.get("model", MODEL_WSM02)),
            secret=str(cfg.get("secret") or "").strip(),
            kl_secret=str(cfg.get("kl_secret") or "").strip(),
            ble_mac=str(cfg.get("ble_mac") or "").strip().upper(),
            user_id=int(cfg.get("user_id") or 1),
            user_name=str(cfg.get("user_name") or "User").strip(),
            person_entity_id=normalize_person_entity_id(cfg.get(CONF_PERSON_ENTITY_ID)),
            heart_entity_id=str(cfg.get(CONF_HEART_ENTITY_ID) or ""),
            awake_entity_id=str(cfg.get(CONF_AWAKE_ENTITY_ID) or ""),
            bed_id=bed_id,
            bed_name=bed_name,
            bed_side=bed_side or BED_SIDE_SINGLE,
        )
        self.devices[mac] = dev
        self._notify_new(mac)
        return dev

    def list_beds(self) -> list[dict[str, Any]]:
        """Group WSM02 sleep mats into physical beds with Left/Right layout metadata."""
        groups: dict[str, list[OpenThingsDevice]] = {}
        for dev in self.devices.values():
            if dev.model != MODEL_WSM02:
                continue
            key = dev.bed_id.strip() or f"mat_{dev.mac.replace(':', '')}"
            groups.setdefault(key, []).append(dev)

        beds: list[dict[str, Any]] = []
        for bed_id, devs in groups.items():
            has_king_side = any(
                d.bed_side in (BED_SIDE_LEFT, BED_SIDE_RIGHT) for d in devs
            )
            layout = "king" if (len(devs) >= 2 or has_king_side) else "single"
            bed_name = next((d.bed_name for d in devs if d.bed_name), "")
            if not bed_name:
                bed_name = devs[0].name if len(devs) == 1 else "Shared Bed"

            left_mac = ""
            right_mac = ""
            if layout == "king":
                remaining: list[OpenThingsDevice] = []
                for d in devs:
                    if d.bed_side == BED_SIDE_LEFT and not left_mac:
                        left_mac = d.mac
                    elif d.bed_side == BED_SIDE_RIGHT and not right_mac:
                        right_mac = d.mac
                    else:
                        remaining.append(d)
                for d in remaining:
                    if not left_mac:
                        left_mac = d.mac
                    elif not right_mac:
                        right_mac = d.mac
                has_open_side = left_mac == "" or right_mac == ""
            else:
                has_open_side = False

            beds.append(
                {
                    "bed_id": bed_id,
                    "bed_name": bed_name,
                    "layout": layout,
                    "left_mac": left_mac,
                    "right_mac": right_mac,
                    "has_open_side": has_open_side,
                    "device_macs": [d.mac for d in devs],
                    "members": [
                        {
                            "mac": d.mac,
                            "name": d.name,
                            "bed_side": d.bed_side,
                            "user_name": d.user_name,
                            "person_entity_id": d.person_entity_id,
                            "in_bed": bool(d.engine.in_bed),
                        }
                        for d in devs
                    ],
                }
            )

        beds.sort(key=lambda b: (0 if b["layout"] == "king" else 1, b["bed_name"].lower(), b["bed_id"]))
        return beds

    def get_partner_device(self, mac: str) -> OpenThingsDevice | None:
        """Return the partner WSM02 mat when exactly two mats share a bed_id."""
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None or dev.model != MODEL_WSM02:
            return None
        bed_id = dev.bed_id.strip()
        if not bed_id:
            return None
        partners = [
            other
            for other in self.devices.values()
            if other.mac != dev.mac
            and other.model == MODEL_WSM02
            and other.bed_id.strip() == bed_id
        ]
        if len(partners) != 1:
            return None
        return partners[0]

    def _note_side(self, dev: OpenThingsDevice, ev_type: int, epoch: int) -> None:
        """What this event says about vouching for a sleeper (`side_word`); an older event than the last says nothing."""
        word, since = dev.side_word
        if epoch < max(since, int(self._created)) or (epoch == since and word is False):
            return  # nor does a copy from before this start: what the mat said after it may be forgotten
        dev.side_word = ({EVENT_IN_BED: True, EVENT_LIGHT: False}.get(ev_type), epoch)

    def _other_side_occupied(self, dev: OpenThingsDevice, asked: int) -> bool:
        """The answer to a mat that asks (firmware 130+): is someone firmly in bed on the other side?

        Only what the other mat itself has said in this stay counts, and only while it has not asked the same: two
        sleepers at their edges must never call each other away. In every doubt the answer is no, and the mat decides
        by its own signals as before.
        """
        other, now = self.get_partner_device(dev.mac), time.time()
        if other is None or abs(now - asked) > SIDE_QUESTION_S:
            return False
        limits = other.calibration_profile
        return (
            firmware_at_least(other.firmware_version, ASKS_OTHER_SIDE_MIN_FIRMWARE)
            # a mat without limits in force could not ask itself, so its silence would mean nothing
            and all(limits.get(k) for k in ("cal_enabled", "partner_ratio", "partner_weight_mmhg"))
            and not limits.get("pending_off")
            and other.side_word[0] is True
            and other.engine.mat_in_bed is True
            and now - other.last_seen <= SIDE_WITNESS_S
        )

    def get_sleep_snapshot(self, mac: str) -> dict[str, Any]:
        """Current sleep snapshot; during a calibration the presence keys keep their old values."""
        norm = normalize_mac(mac)
        snap = self._live_sleep_snapshot(norm)
        hold = self._presence_hold(norm)
        return {**snap, **hold[2]} if hold is not None and snap else snap

    # -- presence held for a calibration --------------------------------

    def hold_presence(self, macs: list[str], ttl_s: float) -> None:
        """Freeze what the presence entities of ``macs`` report, for at most ``ttl_s``."""
        until = time.monotonic() + ttl_s
        for mac in macs:
            norm = normalize_mac(mac)
            dev = self.devices.get(norm)
            if dev is None:
                continue
            snap = self.get_sleep_snapshot(norm)
            held = {key: snap[key] for key in _HELD_SNAPSHOT_KEYS if key in snap}
            self._presence_holds[norm] = (until, self.presence_occupied(norm), held)

    def _presence_hold(self, mac: str) -> tuple[float, bool, dict[str, Any]] | None:
        hold = self._presence_holds.get(mac)
        if hold is not None and time.monotonic() >= hold[0]:
            del self._presence_holds[mac]
            return None
        return hold

    def presence_held(self, mac: str) -> bool:
        return self._presence_hold(normalize_mac(mac)) is not None

    def presence_occupied(self, mac: str) -> bool:
        """Whether this mat's sleeper counts as in bed (the held value during a calibration)."""
        norm = normalize_mac(mac)
        hold = self._presence_hold(norm)
        if hold is not None:
            return hold[1]
        dev = self.devices.get(norm)
        return bool(dev and dev.engine.in_bed)

    def end_presence_hold(self, macs: list[str], since: int, ts: int) -> None:
        """After a calibration: take over what each mat last said, then lift the holds and tell once.

        ``since`` is when the session began: only the mat's own reports from then on count, from
        events (left out of the night) or live frames, whichever is newest. From that report back,
        rows and events no longer decide who is in bed now. The holds are lifted whatever fails.
        """
        try:
            for mac in macs:
                dev = self.devices.get(normalize_mac(mac))
                if dev is None:
                    continue
                try:
                    engine = dev.engine
                    if engine.mat_report_ts < since or engine.mat_in_bed is None:
                        continue
                    if engine.mat_in_bed != engine.in_bed:
                        self._tick_sleep(dev)
                        engine.ingest_event(EVENT_IN_BED if engine.mat_in_bed else EVENT_OUT_OF_BED, ts)
                        self._tick_sleep(dev)
                    engine.live_cutoff = max(engine.live_cutoff, engine.mat_report_ts)
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Could not update presence after the calibration")
        finally:
            for mac in macs:
                self._presence_holds.pop(normalize_mac(mac), None)
            for mac in macs:
                self._notify_update(normalize_mac(mac))

    def _live_sleep_snapshot(self, norm: str) -> dict[str, Any]:
        """Return current sleep snapshot, applying dual-mat fusion on shared beds."""
        dev = self.devices.get(norm)
        if dev is None or dev.model != MODEL_WSM02:
            return {}
        partner = self.get_partner_device(norm)
        if partner is None:
            return self._with_snapshot_detail(dev, dev.engine.current_snapshot())
        cache_key = (dev.engine._rev, partner.mac, partner.engine._rev)
        cached = self._fusion_snap_cache.get(norm)
        if cached is not None and cached[0] == cache_key:
            return self._with_snapshot_detail(dev, cached[1])
        snap = build_fused_snapshot(
            dev.engine, partner.engine, partner.mac, self._fusion_cache, f"{norm}|{partner.mac}"
        )
        if dev.engine.partner_signal and dev.engine.in_bed:
            # The mat's newest minutes describe the partner: no stage or vitals for this sleeper.
            snap = {**snap, "sleep_stage": "awake", "heart_rate": None, "respiratory_rate": None}
        self._fusion_snap_cache[norm] = (cache_key, snap)
        return self._with_snapshot_detail(dev, snap)

    def get_night_detail(
        self, mac: str, night_id: str | None = None
    ) -> dict[str, Any] | None:
        """Night detail, plus the snoring clips recorded inside the night (key only when any)."""
        result = self._night_detail_with_streams(mac, night_id)
        if result is None:
            return None
        clips = self._clips_in_night(normalize_mac(mac), result)
        return {**result, "snore_clips": clips} if clips else result

    def _night_detail_with_streams(
        self, mac: str, night_id: str | None = None
    ) -> dict[str, Any] | None:
        """Return night time-series detail, applying dual-mat fusion on shared beds."""
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None or dev.model != MODEL_WSM02:
            return None
        partner = self.get_partner_device(norm)
        if partner is None:
            result = dev.engine.get_night_detail(night_id)
        else:
            result = build_fused_night_detail(
                dev.engine,
                partner.engine,
                partner.mac,
                night_id=night_id,
                cache=self._fusion_cache,
                scope=f"{norm}|{partner.mac}",
            )
        rows = self._debug_rows.get(norm)
        if result is None or not rows:
            return result
        derived = derive_night_detail(
            rows,
            result["series"]["t"],
            result.get("sleep_start_ts"),
            result.get("sleep_end_ts"),
            *self._movement(dev.engine.nights[result["night_id"]], partner),
            indexed=True,
        )
        if not derived["detail"]["matched_minutes"]:
            return result
        return {
            **result,
            "series": {**result["series"], **derived["series"]},
            "detail": derived["detail"],
        }

    @staticmethod
    def _movement(night: Any, partner: OpenThingsDevice | None) -> tuple[dict[int, int], dict[int, int]]:
        """Movement score per minute of this night's sleeper and of the partner beside them."""
        beside = [] if partner is None else overlapping_partner_nights(night, partner.engine)
        return movement_minutes([night]), movement_minutes(beside)

    async def async_night_details(self, mac: str, since: int, limit: int) -> list[dict[str, Any]]:
        """Detail of the newest ``limit`` nights that end at or after ``since``, newest first.

        The same corrected nights the card shows, without the debug-stream series. Each night is
        copied in one event-loop turn and fused in an executor thread. When nights were merged or
        split meanwhile the list is built again, so no minute is reported twice.
        """
        dev = self.devices[normalize_mac(mac)]
        engine = dev.engine

        def wanted() -> list[str]:
            return [nid for nid in reversed(engine.history_ids()) if engine.nights[nid].end_ts >= since][:limit]

        out: list[dict[str, Any]] = []
        for _attempt in range(_OVERVIEW_ATTEMPTS):
            ids = wanted()
            out = []
            for nid in ids:
                night = engine.nights.get(nid)
                if night is None:
                    continue
                muted = bool(night.activity_summary.get("mic_muted"))
                partner = self.get_partner_device(dev.mac)
                if partner is None:
                    detail = engine.get_night_detail(nid) or {}
                    await asyncio.sleep(0)
                else:
                    peers = [engine.nights[n] for n in engine.history_ids()]
                    frozen = freeze_fusion_input(night, partner.engine, peers)
                    detail = await self._run_blocking(_fuse_detail, frozen, partner.mac)
                out.append({**detail, "mic_muted": muted})
            if wanted() == ids:
                break
        return out

    def get_sleep_overview(self, mac: str, nights: int = 14, skip: int = 0) -> dict[str, Any]:
        """Multi-night overview (newest first, ``skip`` newest nights left out), fused on shared beds.

        Per-night results come from caches keyed by the revisions they depend on, so a repeat
        call is cheap; a cold call computes inline. The WebSocket API uses the awaitable
        `async_get_sleep_overview`, which does the same work in an executor.
        """
        plan = self._plan_overview(mac, None, nights, skip)
        return self._finish_overview(plan, _compute_overview_jobs(plan.jobs, plan.debug_rows))

    async def async_get_sleep_overview(
        self, mac: str, nights: int = 14, skip: int = 0
    ) -> dict[str, Any]:
        """`get_sleep_overview` with the uncached nights computed off the event loop.

        The page is a fixed list of night ids, captured together with its revision
        (``history_rev``), and built in slices of ``_OVERVIEW_SLICE`` nights so the copying of
        each slice's inputs never holds the event loop for long. If the history changed while
        the slices ran, the page is rebuilt; the delivered ``history_rev`` is always the
        revision the delivered rows were built from.
        """
        for attempt in range(_OVERVIEW_ATTEMPTS):
            last = attempt == _OVERVIEW_ATTEMPTS - 1
            try:
                page = await self._overview_pass(mac, nights, skip, strict=not last)
            except _HistoryChanged:
                continue
            if last or page["history_rev"] == self.sleep_history_rev(mac, skip):
                return page
        raise RuntimeError("unreachable")  # the last attempt always returns

    async def _overview_pass(self, mac: str, nights: int, skip: int, *, strict: bool) -> dict[str, Any]:
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None or dev.model != MODEL_WSM02:
            return {"in_bed": False, "snapshot": {}, "nights": [], "history_rev": ""}
        # Ids and revision are read in the same event-loop turn, so they describe one history.
        ids = history_page(dev.engine.history_ids(), nights, skip)
        rev = self.sleep_history_rev(norm, skip)
        newest_first = ids[::-1]
        chunks = [
            newest_first[i : i + _OVERVIEW_SLICE]
            for i in range(0, len(newest_first), _OVERVIEW_SLICE)
        ] or [[]]
        base: dict[str, Any] | None = None
        rows: list[dict[str, Any]] = []
        for chunk in chunks:
            plan = self._plan_overview(norm, chunk, strict=strict)
            computed = (
                await self._run_blocking(_compute_overview_jobs, plan.jobs, plan.debug_rows)
                if plan.jobs
                else {}
            )
            part = self._finish_overview(plan, computed)
            base = base or {k: v for k, v in part.items() if k != "nights"}
            rows.extend(part["nights"])
        return {**(base or {}), "nights": rows, "history_rev": rev}

    async def async_export_snapshot(
        self, mac: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """A copy of a mat's stored nights for an export, built without blocking the event loop.

        Returns ``(overview rows, raw nights)``, both newest first. The raw nights are deep
        copies taken ``_EXPORT_SLICE`` at a time, and the overview comes from the sliced
        async overview, so nothing here holds the loop for long and nothing returned is
        shared with the live engine. Every night is copied at a known revision; one that
        changed while the copy ran is copied again (three rounds at most), so each night
        is whole and the overview rows describe the raw nights beside them.
        """
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None or dev.model != MODEL_WSM02:
            raise ValueError(f"Unknown sleep mat: {mac}")
        engine = dev.engine

        def revisions() -> tuple[tuple[str, int], ...]:
            return tuple((nid, engine.nights[nid].rev) for nid in reversed(engine._ordered_night_ids()))

        copies: dict[str, tuple[int, dict[str, Any]]] = {}
        taken: tuple[tuple[str, int], ...] = ()
        overview: list[dict[str, Any]] = []
        for _round in range(3):
            taken = revisions()
            todo = [nid for nid, rev in taken if copies.get(nid, (None,))[0] != rev]
            for i in range(0, len(todo), _EXPORT_SLICE):
                for nid in todo[i : i + _EXPORT_SLICE]:
                    night = engine.nights.get(nid)
                    if night is not None:
                        copies[nid] = (night.rev, night.to_dict())
                await asyncio.sleep(0)
            overview = list(
                (await self.async_get_sleep_overview(norm, nights=MAX_STORED_NIGHTS)).get("nights") or []
            )
            if revisions() == taken:
                break
        return overview, [copies[nid][1] for nid, _rev in taken if nid in copies]

    def sleep_history_rev(self, mac: str, recent: int = OVERVIEW_RECENT_NIGHTS) -> str:
        """Opaque token that changes only when a night older than the newest ``recent`` changes.

        The card refetches its long history when this changes, not on every refresh.
        """
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None or dev.model != MODEL_WSM02:
            return ""
        engine = dev.engine
        ids = history_page(engine.history_ids(), MAX_STORED_NIGHTS, recent)
        older = [engine.nights[nid] for nid in ids]
        sig: list[Any] = [tuple((n.night_id, n.rev, len(n.samples)) for n in older)]
        partner = self.get_partner_device(norm)
        if partner is not None and older:
            newest_old_end = max(n.end_ts for n in older)
            sig.append(
                tuple(
                    sorted(
                        (p.night_id, p.rev, len(p.samples))
                        for p in partner.engine.nights.values()
                        if p.start_ts <= newest_old_end + 3600
                    )
                )
            )
            sig.append(partner.mac)
        sig.append(self._debug_rev.get(norm, 0))
        return hashlib.sha1(repr(sig).encode()).hexdigest()[:16]

    def _plan_overview(
        self,
        mac: str,
        page_ids: list[str] | None,
        nights: int = 14,
        skip: int = 0,
        *,
        strict: bool = True,
    ) -> "_OverviewPlan":
        """Event loop: pick the nights, reuse cached rows, freeze the inputs of the rest.

        ``page_ids`` (newest first) is a page fixed by the caller; a night that is gone since
        raises `_HistoryChanged` when ``strict``, and is left out otherwise.
        """
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None or dev.model != MODEL_WSM02:
            return _OverviewPlan(
                {"in_bed": False, "snapshot": {}, "nights": []}, norm, [], [], None, {}
            )
        engine = dev.engine
        partner = self.get_partner_device(norm)
        ordered = engine.history_ids()
        if page_ids is None:
            page = list(reversed(history_page(ordered, nights, skip)))
        elif strict and any(nid not in engine.nights for nid in page_ids):
            raise _HistoryChanged
        else:
            page = [nid for nid in page_ids if nid in engine.nights]
        debug_rows = self._debug_rows.get(norm) or {}
        rev = self._debug_rev.get(norm, 0)
        peers = [engine.nights[nid] for nid in ordered] if partner is not None else []
        scope = f"{norm}|{partner.mac}" if partner is not None else norm
        entries: list[_OverviewEntry] = []
        jobs: list[_OverviewJob] = []
        for nid in page:
            n = engine.nights[nid]
            row = None
            frozen = None
            fkey = None
            if partner is None:
                row = overview_row(n)
            else:
                fkey = fusion_key(n, partner.engine, peers)
                row = self._fusion_cache.get("rows", (scope, nid), fkey)
                if row is None:
                    frozen = freeze_fusion_input(n, partner.engine, peers)
            stats_key = None
            stats = None
            minute_ts = None
            movement = None
            sig = sig_of(n, partner)
            if debug_rows:
                if row is not None:
                    stats_key = (rev, *sig, row.get("sleep_start_ts"), row.get("sleep_end_ts"))
                    stats = self._detail_cache_get((norm, nid), stats_key)
                    if stats is None:
                        minute_ts = sorted(n.samples)
                        movement = self._movement(n, partner)
                else:
                    minute_ts = []  # filled from the frozen copy inside the job
            entry = _OverviewEntry(nid, row, stats, sig, rev, fkey, scope, stats_key)
            entries.append(entry)
            if frozen is not None or (debug_rows and stats is None and row is not None):
                jobs.append(
                    _OverviewJob(entry, frozen, minute_ts, partner.mac if partner is not None else None, movement)
                )
        snapshot = (
            engine.current_snapshot()
            if partner is None
            else build_fused_snapshot(
                engine, partner.engine, partner.mac, self._fusion_cache, scope
            )
        )
        base = {"in_bed": engine.in_bed, "snapshot": self._with_snapshot_detail(dev, snapshot)}
        return _OverviewPlan(
            base, norm, entries, jobs, partner.mac if partner is not None else None, debug_rows
        )

    def _finish_overview(
        self, plan: "_OverviewPlan", computed: dict[str, tuple[dict[str, Any] | None, dict[str, Any] | None]]
    ) -> dict[str, Any]:
        """Event loop: store what the executor computed and assemble the payload."""
        rows: list[dict[str, Any]] = []
        for entry in plan.entries:
            row, detail = entry.row, entry.stats
            if entry.nid in computed:
                new_row, new_detail = computed[entry.nid]
                if row is None and new_row is not None:
                    row = new_row
                    self._fusion_cache.put("rows", (entry.scope, entry.nid), entry.fusion_key, row)
                if new_detail is not None:
                    detail = new_detail
                    key = entry.stats_key or (
                        entry.rev, *entry.night_sig,
                        row.get("sleep_start_ts"), row.get("sleep_end_ts"),
                    )
                    self._detail_cache_put((plan.mac, entry.nid), key, detail)
            if detail is not None and detail["available"]:
                row = {
                    **row,
                    "confidence_avg": detail["confidence_avg"],
                    "snore_intensity_max": detail["snore_intensity_max"],
                    "limb_movements": detail["limb_movements"],
                    "limb_movements_per_hour": detail["limb_movements_per_hour"],
                    "hrv_pnn50": detail["hrv"]["pnn50"],
                }
            rows.append(row)
        return {**plan.base, "nights": rows}

    # -- debug-stream night detail (in-memory rows; see debug_streams.derive_night_detail) --

    def _apply_debug_rows(
        self, mac: str, rows: dict[str, dict[int, dict[str, int]]]
    ) -> None:
        """Swap in a mat's fresh in-memory debug rows (event loop only)."""
        self._debug_rows[mac] = index_rows(rows)
        self._debug_rev[mac] = self._debug_rev.get(mac, 0) + 1
        self._snap_detail_cache.pop(mac, None)
        self._notify_update(mac)

    def mat_reports(self, mac: str) -> list[dict[str, int]]:
        """Kept debug uploads of one mat, oldest first: `{epoch, type, size}`."""
        return [dict(r) for r in self._mat_reports.get(normalize_mac(mac), ())]

    async def _load_mat_reports(self) -> None:
        """Startup: index the debug uploads kept on disk."""
        store = self._report_store
        if store is None:
            return
        try:
            by_key = await self._run_blocking(store.load_all_sync)
        except Exception:  # noqa: BLE001 - optional; never block startup
            _LOGGER.warning("Could not load the mats' debug uploads", exc_info=True)
            return
        for mac in self.devices:
            kept = by_key.get(mac.replace(":", ""))
            if kept:
                self._mat_reports[mac] = kept

    async def _keep_mat_report(self, dev: OpenThingsDevice, mtype: int | None, body: bytes) -> bool:
        """Keep one small debug upload as a file. True when it was stored; never raises."""
        store = self._report_store
        if store is None or mtype not in store.TYPES or not 0 < len(body) <= store.MAX_BYTES:
            return False
        try:
            self._mat_reports[dev.mac] = await self._run_blocking(
                store.store_sync, dev.mac, mtype, body, int(time.time())
            )
        except Exception:  # noqa: BLE001 - the mat must still get status 0
            _LOGGER.warning(
                "Debug upload mac=%s type=%s bytes=%d could not be kept",
                dev.mac,
                mtype,
                len(body),
                exc_info=True,
            )
            return False
        return True

    async def _load_debug_rows(self) -> None:
        """Load every mat's existing debug file into memory (executor, once at startup)."""
        store = self._debug_store
        if store is None:
            return
        for mac, dev in self.devices.items():
            if dev.model != MODEL_WSM02 or not store.path_for(mac).exists():
                continue
            try:
                rows = await self._run_blocking(store.load_night_rows_sync, mac)
            except Exception:  # noqa: BLE001 - detail is optional; never block startup
                _LOGGER.warning("Could not load debug streams for mac=%s", mac, exc_info=True)
                continue
            if rows:
                self._debug_rows[mac] = index_rows(rows)
                self._debug_rev[mac] = self._debug_rev.get(mac, 0) + 1

    def detail_through(self, mac: str) -> int:
        """The newest minute this mat has delivered detail rows for, 0 without any."""
        return max((max(rows) for rows in self._debug_rows.get(mac, {}).values() if rows), default=0)

    def _detail_cache_get(self, ident: tuple[str, str], key: tuple[Any, ...]) -> dict[str, Any] | None:
        hit = self._detail_cache.get(ident)
        if hit is None or hit[0] != key:
            return None
        self._detail_cache.move_to_end(ident)
        return hit[1]

    def _detail_cache_put(self, ident: tuple[str, str], key: tuple[Any, ...], detail: dict[str, Any]) -> None:
        self._detail_cache[ident] = (key, detail)
        self._detail_cache.move_to_end(ident)
        while len(self._detail_cache) > 2 * MAX_STORED_NIGHTS + 32:
            self._detail_cache.popitem(last=False)

    def _night_detail_stats(
        self, mac: str, night: Any, sleep_start_ts: int | None, sleep_end_ts: int | None
    ) -> dict[str, Any] | None:
        """Cached `detail` block for one stored night, None when the mat has no rows."""
        rows = self._debug_rows.get(mac)
        if not rows:
            return None
        partner = self.get_partner_device(mac)
        key = (self._debug_rev.get(mac, 0), *sig_of(night, partner), sleep_start_ts, sleep_end_ts)
        cached = self._detail_cache_get((mac, night.night_id), key)
        if cached is not None:
            return cached
        detail = derive_night_detail(
            rows,
            sorted(night.samples),
            sleep_start_ts,
            sleep_end_ts,
            *self._movement(night, partner),
            indexed=True,
        )["detail"]
        self._detail_cache_put((mac, night.night_id), key, detail)
        return detail

    def _with_snapshot_detail(self, dev: OpenThingsDevice, base: dict[str, Any]) -> dict[str, Any]:
        """Copy of an engine/fusion snapshot plus the debug-stream keys (cached per base)."""
        rev = self._debug_rev.get(dev.mac, 0)
        cached = self._snap_detail_cache.get(dev.mac)
        if cached is not None and cached[0] is base and cached[1] == rev:
            return cached[2]
        extra: dict[str, Any] = {"detail_available": False}
        night = dev.engine.nights.get(base.get("night_id") or "")
        if night is not None and self._debug_rows.get(dev.mac):
            ws = night.withings_score or compute_withings_score(night)
            m = ws.get("metrics") or _derive_night_metrics(night)
            detail = self._night_detail_stats(
                dev.mac, night, m.get("sleep_start_ts"), m.get("sleep_end_ts")
            )
            if detail is not None and detail["available"]:
                extra = {
                    "detail_available": True,
                    "sleep_confidence": detail["confidence_avg"],
                    "snoring_intensity": detail["snore_intensity_max"],
                    "limb_movements": detail["limb_movements"],
                    "limb_movements_per_hour": detail["limb_movements_per_hour"],
                    "hrv_pnn50": detail["hrv"]["pnn50"],
                    "hrv_sdann": detail["hrv"]["sdann"],
                    "hrv_quality": detail["hrv"]["quality"],
                }
        merged = {**base, **extra}
        self._snap_detail_cache[dev.mac] = (base, rev, merged)
        return merged

    def is_mat_stale(self, mac: str) -> bool:
        """True when a sleep mat seen before has stopped reporting (see presence.py)."""
        dev = self.devices.get(normalize_mac(mac))
        if dev is None or dev.model != MODEL_WSM02 or self.presence_held(dev.mac):
            return False  # held for a calibration: the entities keep their values
        return mat_is_stale(dev.last_seen, bool(dev.engine.in_bed), time.time())

    def mat_freshness(self, mac: str) -> str:
        """`never_seen`, `stale` or `fresh` for a sleep mat (see presence.mat_freshness)."""
        dev = self.devices.get(normalize_mac(mac))
        if dev is None:
            return "never_seen"
        return mat_freshness(dev.last_seen, bool(dev.engine.in_bed), time.time())

    def _tick_sleep(self, dev: OpenThingsDevice) -> bool:
        """Sync push capability from the firmware version; advance the asleep latch and Bed state."""
        if dev.model != MODEL_WSM02:
            return False
        dev.engine.set_sleep_push_supported(
            firmware_at_least(dev.firmware_version, SLEEP_PUSH_MIN_FIRMWARE)
        )
        dev.engine.mat_ends_stay = firmware_at_least(dev.firmware_version, STAY_END_EVENT_MIN_FIRMWARE)
        dev.engine.mat_holds_edge = firmware_at_least(dev.firmware_version, EDGE_HOLD_MIN_FIRMWARE)
        changed = self._refresh_partner_signal(dev)
        return dev.engine.tick(int(time.time())) or changed

    def _refresh_partner_signal(self, dev: OpenThingsDevice) -> bool:
        """On a shared bed, tell both engines whether their mat is reading the partner."""
        partner = self.get_partner_device(dev.mac)
        dev.engine.partner_in_bed = bool(partner and partner.engine.in_bed and not self.is_mat_stale(partner.mac))
        if partner is None:
            return dev.engine.set_partner_signal(False)
        partner.engine.partner_in_bed = dev.engine.in_bed and not self.is_mat_stale(dev.mac)
        changed = False
        for mat, other in ((dev, partner), (partner, dev)):
            if mat.engine.set_partner_signal(live_partner_signal(mat.engine, other.engine)):
                changed = True
                _LOGGER.info(
                    "Partner signal %s mac=%s (asleep is withheld while the mat reads the partner)",
                    "started" if mat.engine.partner_signal else "ended",
                    mat.mac,
                )
        return changed

    async def _check_mat_staleness(self, _now: datetime) -> None:
        """Rewrite entity states when a mat's stale status flips or its asleep latch
        confirms (no packet arrives then)."""
        self._expire_staged_updates()
        for mac, dev in self.devices.items():
            if dev.model != MODEL_WSM02:
                continue
            latch_changed = self._tick_sleep(dev)
            stale = self.is_mat_stale(mac)
            if stale != self._stale_state.get(mac, False):
                self._stale_state[mac] = stale
                self._notify_update(mac)
                if latch_changed:
                    self._notify_device_and_partner(mac)
            elif latch_changed:
                self._notify_device_and_partner(mac)
        self.watch_links.tick()
        await self._purge_snore_clips_if_due()

    def night_corrected(self, mac: str) -> None:
        """A linked watch changed a stored night."""
        self._schedule_save()
        self._notify_device_and_partner(mac)

    def _notify_new(self, mac: str) -> None:
        if self.hass is not None and async_dispatcher_send is not None:
            async_dispatcher_send(self.hass, SIGNAL_DEVICE_NEW, mac)

    def _notify_update(self, mac: str) -> None:
        if self.hass is not None and async_dispatcher_send is not None:
            async_dispatcher_send(self.hass, f"{SIGNAL_DEVICE_UPDATE}_{mac}")
        self.bed_calibration.hub_changed()

    def _notify_device_and_partner(self, mac: str) -> None:
        self._notify_update(mac)
        partner = self.get_partner_device(mac)
        if partner is not None:
            self._notify_update(partner.mac)

    def queue_device_command(self, mac: str, cmd: str) -> None:
        """Queue a one-shot remote command delivered via X-Yow-Cmd on next sync."""
        if cmd not in ("reboot", "ble", "live"):
            raise ValueError(f"Unsupported remote device command: {cmd}")
        norm = normalize_mac(mac)
        self._pending_cmds[norm] = cmd
        _LOGGER.info("Queued remote command mac=%s cmd=%s", norm, cmd)

    def request_detail(self, mac: str, delay_s: float = 0, *, after_stay: bool = False) -> bool:
        """Ask a mat for every minute it has stored; False when its firmware only sends them about every 6 hours."""
        norm = normalize_mac(mac)
        if not firmware_at_least(self.devices[norm].firmware_version, DETAIL_ON_REQUEST_MIN_FIRMWARE):
            return False
        if after_stay and not self._detail_wanted.get(norm, (0, 0, True))[2]:
            return True  # someone already asked for them
        self._detail_wanted[norm] = (time.time() + delay_s, DETAIL_TRIES, after_stay)
        return True

    def _detail_arrived(self, dev: OpenThingsDevice, rows: int) -> None:
        """An upload with minutes in it ends a request the mat has been given; a routine one before that does not."""
        if rows and self._detail_wanted.get(dev.mac, (0, DETAIL_TRIES, False))[1] < DETAIL_TRIES:
            del self._detail_wanted[dev.mac]

    def _ask_for_detail(self, dev: OpenThingsDevice, headers: dict[str, str]) -> None:
        """Put a due request in this (TLS) reply, unless another command has the header.

        Only the reply to the minute rows will do: the mat decides right after it what else to send, and forgets the
        request at the end of the sync.
        """
        wanted = self._detail_wanted.get(dev.mac)
        if wanted is None or time.time() < wanted[0] or "X-Yow-Cmd" in headers:
            return
        due, tries, after_stay = wanted
        if not tries:
            _LOGGER.info("Asked mac=%s for its stored minutes %d times without getting them", dev.mac, DETAIL_TRIES)
        if (
            not tries
            or not firmware_at_least(dev.firmware_version, DETAIL_ON_REQUEST_MIN_FIRMWARE)
            or (after_stay and dev.engine.mat_in_bed)  # Wi-Fi would disturb the microphone, and the next exit asks again
        ):
            del self._detail_wanted[dev.mac]
            return
        headers["X-Yow-Cmd"] = "detail"
        self._detail_wanted[dev.mac] = (due, tries - 1, after_stay)

    def get_pending_command(self, mac: str) -> str | None:
        """Return any pending one-shot X-Yow-Cmd for mac."""
        return self._pending_cmds.get(normalize_mac(mac))

    def _next_calib_seq(self, mac: str) -> int:
        norm = normalize_mac(mac)
        prev = self._calib_tx_seq.get(norm, 0)
        if prev <= 0:
            base = max(1, (int(time.time()) - 1700000000) * 8) & 0x7FFFFFFF
            seq = base or 1
        else:
            seq = (prev + 1) & 0x7FFFFFFF
            if seq == 0:
                seq = 1
        self._calib_tx_seq[norm] = seq
        return seq

    def _calib_target_port(self, mac: str) -> int:
        overrides = getattr(self, "_calib_device_udp_ports", None)
        if isinstance(overrides, dict):
            custom = overrides.get(normalize_mac(mac))
            if custom:
                return int(custom)
        return DEFAULT_UDP_PORT

    def _send_udp_control(
        self,
        mac: str,
        *,
        op: int,
        rate_hz: int = 5,
        ttl_s: int = 12,
        flags: int = 0,
        dp_enter_min: int = 0,
        p_forest_enter: int = 0,
        exit_empty_ticks: int = 0,
        calib_flags: int = 0,
        ratio: int = 0,
        weight: int = 0,
    ) -> tuple[int, bool]:
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None or not dev.secret or self._udp_transport is None:
            return 0, False
        meta = self._calib_rx_meta.get(norm) or {}
        dst_ip = (dev.last_ip or str(meta.get("source_ip") or "")).strip()
        if not dst_ip:
            return 0, False
        key = derive_live_key(dev.mac, dev.secret)
        seq = self._next_calib_seq(norm)
        pkt = encode_control_packet(
            key,
            op=op,
            seq=seq,
            rate_hz=rate_hz,
            ttl_s=ttl_s,
            flags=flags,
            dp_enter_min=dp_enter_min,
            p_forest_enter=p_forest_enter,
            exit_empty_ticks=exit_empty_ticks,
            calib_flags=calib_flags,
            ratio=ratio,
            weight=weight,
            reply_port=self.bound_udp_port,
        )
        self._calib_sent_ts[(norm, seq)] = time.monotonic()
        while len(self._calib_sent_ts) > 256:
            oldest = next(iter(self._calib_sent_ts))
            self._calib_sent_ts.pop(oldest, None)
        try:
            self._udp_transport.sendto(pkt, (dst_ip, self._calib_target_port(norm)))
            return seq, True
        except OSError as err:
            _LOGGER.debug("Failed calibration UDP send mac=%s dst=%s: %s", norm, dst_ip, err)
            return seq, False

    def _on_udp_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) < 64:
            return
        src_ip = addr[0] if addr else ""
        candidates = [
            d
            for d in self.devices.values()
            if d.model == MODEL_WSM02 and d.secret
        ]
        if src_ip:
            candidates.sort(key=lambda d: 0 if d.last_ip == src_ip else 1)

        matched_dev: OpenThingsDevice | None = None
        frame: dict[str, Any] | None = None
        for cand in candidates:
            parsed = decode_telemetry_packet(data, derive_live_key(cand.mac, cand.secret))
            if parsed is not None:
                matched_dev = cand
                frame = parsed
                break
        if matched_dev is None or frame is None:
            return

        mac = matched_dev.mac
        meta = self._calib_rx_meta.setdefault(
            mac,
            {
                "rx_frames": 0,
                "dropped_frames": 0,
                "last_tx_seq": 0,
                "last_uptime_ms": 0,
                "source_ip": "",
                "last_rx_monotonic": 0.0,
                "last_rtt_ms": None,
            },
        )
        tx_seq = int(frame["tx_seq"])
        uptime_ms = int(frame["uptime_ms"])
        prev_seq = int(meta["last_tx_seq"])
        prev_up = int(meta["last_uptime_ms"])
        if prev_seq > 0 and tx_seq <= prev_seq:
            if uptime_ms >= prev_up:
                return  # a repeat of a frame already handled
            if prev_seq - tx_seq <= UDP_REORDER_SEQ and prev_up - uptime_ms <= UDP_REORDER_MS:
                # Slightly older in both counters: a packet that arrived out of order. The
                # mat did not restart, and the newer frame already carries the state.
                meta["reordered_frames"] = int(meta.get("reordered_frames", 0)) + 1
                return
            meta["last_tx_seq"] = 0  # counters fell far back together: the mat restarted
        elif prev_seq > 0 and tx_seq > prev_seq + 1:
            meta["dropped_frames"] = int(meta["dropped_frames"]) + (tx_seq - prev_seq - 1)

        now = time.monotonic()
        if src_ip and matched_dev.last_ip != src_ip:
            matched_dev.last_ip = src_ip
        echo_seq = int(frame["echo_seq"])
        if echo_seq > 0:
            sent_ts = self._calib_sent_ts.pop((mac, echo_seq), None)
            if sent_ts is not None:
                meta["last_rtt_ms"] = round(max(0.0, (now - sent_ts) * 1000.0), 2)

        meta["last_tx_seq"] = tx_seq
        meta["last_uptime_ms"] = uptime_ms
        meta["rx_frames"] = int(meta["rx_frames"]) + 1
        meta["last_rx_monotonic"] = now
        if src_ip:
            meta["source_ip"] = src_ip

        # Keep live telemetry isolated in memory (no SleepEngine/Recorder/HA state writes).
        payload: dict[str, Any] = {
            **frame,
            "mac": mac,
            "received_at": time.time(),
            "rtt_ms": meta["last_rtt_ms"],
            "rx_frames": meta["rx_frames"],
            "dropped_frames": meta["dropped_frames"],
        }
        self._calib_last_frame[mac] = payload
        hist = self._calib_history.setdefault(mac, deque(maxlen=300))
        hist.append(payload)
        matched_dev.engine.note_mat_report(bool(frame["in_bed"]), int(self.bed_calibration.wall()))

        if echo_seq > 0:
            waiter = self._calib_ack_waiters.pop((mac, echo_seq), None)
            if waiter is not None and not waiter.done():
                waiter.set_result(payload)

        vitals: dict[str, Any] | None = None
        estimator = self._calib_vitals.get(mac)
        if estimator is not None:
            try:
                vitals = estimator.add_frame(
                    uptime_ms, int(frame["press_mmhg100"]), bool(frame["in_bed"])
                )
            except Exception:  # noqa: BLE001 - never let the live view break the stream
                _LOGGER.debug("Live vitals update failed mac=%s", mac, exc_info=True)
        vitals_subs = self._calib_vitals_subs.get(mac) or ()
        for sub_id, (sub_cb, _) in list((self._calib_subs.get(mac) or {}).items()):
            try:
                if vitals is not None and sub_id in vitals_subs:
                    sub_cb({**payload, "vitals": vitals})
                else:
                    sub_cb(payload)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Calibration subscriber callback failed mac=%s", mac, exc_info=True)

    async def _calib_keepalive_loop(self, mac: str) -> None:
        norm = normalize_mac(mac)
        try:
            while self._calib_subs.get(norm):
                await asyncio.sleep(4.0)
                subs = self._calib_subs.get(norm)
                if not subs:
                    break
                rate = max(1, min(10, max(r for _, r in subs.values())))
                self._send_udp_control(norm, op=OP_START, rate_hz=rate, ttl_s=12, flags=0)
        except asyncio.CancelledError:
            return
        finally:
            cur = self._calib_keepalive_tasks.get(norm)
            if cur is asyncio.current_task():
                self._calib_keepalive_tasks.pop(norm, None)

    def _effective_calib_rate(self, mac: str) -> int:
        subs = self._calib_subs.get(normalize_mac(mac)) or {}
        if not subs:
            return 5
        return max(1, min(10, max(r for _, r in subs.values())))

    def get_calibration_status(self, mac: str) -> dict[str, Any]:
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        meta = dict(self._calib_rx_meta.get(norm) or {})
        last_rx = float(meta.get("last_rx_monotonic") or 0.0)
        active = bool(last_rx and (time.monotonic() - last_rx) < 3.0)
        return {
            "mac": norm,
            "supports_live_calibration": bool(
                dev and dev.model == MODEL_WSM02 and firmware_at_least(dev.firmware_version, 104)
            ),
            "firmware_version": dev.firmware_version if dev else None,
            "udp_port": self.bound_udp_port,
            "has_key": bool(dev and dev.secret),
            "has_ip": bool(dev and (dev.last_ip or meta.get("source_ip"))),
            "stream_active": active,
            "rate_hz": self._effective_calib_rate(norm),
            "rx_frames": int(meta.get("rx_frames") or 0),
            "dropped_frames": int(meta.get("dropped_frames") or 0),
            "rtt_ms": meta.get("last_rtt_ms"),
            "last_frame": dict(self._calib_last_frame.get(norm) or {}),
            "history": list(self._calib_history.get(norm) or []),
            "calibration_profile": dict(dev.calibration_profile) if dev else {},
            "pending_cmd": self._pending_cmds.get(norm),
        }

    def subscribe_calibration(
        self,
        mac: str,
        cb: Callable[[dict[str, Any]], None],
        *,
        rate_hz: int = 5,
        vitals: bool = False,
    ) -> int:
        """Subscribe to live frames; ``vitals`` also delivers the ~1 Hz heart/breathing result."""
        norm = normalize_mac(mac)
        rate = max(1, min(10, int(rate_hz)))
        sub_id = self._calib_next_sub_id
        self._calib_next_sub_id += 1
        if not self._calib_subs.get(norm):
            self._live_watch[norm] = {"since": time.monotonic(), "armed_at": None, "target": ""}
        subs = self._calib_subs.setdefault(norm, {})
        subs[sub_id] = (cb, rate)
        if vitals:
            self._calib_vitals_subs.setdefault(norm, set()).add(sub_id)
            if norm not in self._calib_vitals:
                self._calib_vitals[norm] = LiveVitalsEstimator()
        eff_rate = self._effective_calib_rate(norm)
        self._send_udp_control(norm, op=OP_START, rate_hz=eff_rate, ttl_s=12, flags=1)
        existing = self._calib_keepalive_tasks.get(norm)
        if existing is None or existing.done():
            try:
                loop = asyncio.get_running_loop()
                self._calib_keepalive_tasks[norm] = loop.create_task(
                    self._calib_keepalive_loop(norm)
                )
            except RuntimeError:
                pass
        return sub_id

    def get_live_link(self, mac: str, now: float | None = None) -> dict[str, Any]:
        """Why a live subscription shows (or does not show) frames, in terms a card can word.

        ``state``: ``idle`` (nobody watching), ``waiting_checkin`` (the live command goes
        to the mat only in the reply to its next check-in), ``armed`` (sent, first frame
        not due yet), ``streaming``, ``stalled`` (frames came, then stopped) or
        ``unreachable`` (sent, and not one frame in ``LIVE_NO_FRAMES_S``: the mat cannot
        reach the hub's UDP port from its network).
        """
        norm = normalize_mac(mac)
        watch = self._live_watch.get(norm)
        if not self._calib_subs.get(norm) or watch is None:
            return {"state": "idle"}
        now = time.monotonic() if now is None else now
        dev = self.devices.get(norm)
        last_rx = float((self._calib_rx_meta.get(norm) or {}).get("last_rx_monotonic") or 0.0)
        got_frames = last_rx > 0 and last_rx >= watch["since"]
        armed_at = watch["armed_at"]
        if got_frames and now - last_rx <= LIVE_NO_FRAMES_S:
            return {"state": "streaming"}
        if got_frames:
            return {"state": "stalled"}
        if armed_at is None and dev is not None and dev.last_secure is False:
            # The command and the live key only go to a mat that checks in over TLS.
            return {"state": "needs_tls"}
        if armed_at is None:
            return {"state": "waiting_checkin", "checkin_max_s": LIVE_CHECKIN_MAX_S}
        if now - armed_at <= LIVE_NO_FRAMES_S:
            return {"state": "armed"}
        mat_ip = dev.last_ip if dev else ""
        hub_ip = str(watch["target"] or "")
        mat_net, hub_net = _subnet24(mat_ip), _subnet24(hub_ip)
        return {
            "state": "unreachable",
            "udp_port": self.bound_udp_port,
            "mat_network": mat_net,
            "hub_network": hub_net,
            "different_network": bool(mat_net and hub_net and mat_net != hub_net),
        }

    def get_live_vitals(self, mac: str) -> dict[str, Any] | None:
        """Newest heart/breathing result while a card is watching, else None."""
        est = self._calib_vitals.get(normalize_mac(mac))
        return est.latest if est is not None else None

    async def async_record_live_stream(self, mac: str, seconds: float) -> dict[str, Any]:
        """Collect raw live frames for ``seconds`` and save them for offline analysis."""
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None or dev.model != MODEL_WSM02:
            return {"ok": False, "error": "not_found", "mac": norm}
        if not firmware_at_least(dev.firmware_version, 104):
            return {
                "ok": False,
                "error": "firmware_upgrade_required",
                "mac": norm,
                "required_firmware_version": 104,
            }
        if norm in self._recording_macs:
            return {"ok": False, "error": "already_recording", "mac": norm}

        frames: list[list[int]] = []

        def _collect(frame: dict[str, Any]) -> None:
            frames.append(
                [
                    int(frame["uptime_ms"]),
                    int(frame["press_mmhg100"]),
                    1 if frame["in_bed"] else 0,
                    int(frame["tx_seq"]),
                ]
            )

        self._recording_macs.add(norm)
        started_at = time.time()
        sub_id = self.subscribe_calibration(norm, _collect, rate_hz=10)
        try:
            await asyncio.sleep(max(0.0, float(seconds)))
        finally:
            self.unsubscribe_calibration(norm, sub_id)
            self._recording_macs.discard(norm)

        result: dict[str, Any] = {
            "ok": True,
            "mac": norm,
            "started_at": started_at,
            "seconds": float(seconds),
            "firmware_version": dev.firmware_version,
            "fields": ["uptime_ms", "press_mmhg100", "in_bed", "tx_seq"],
            "count": len(frames),
            "frames": frames,
            "file": None,
        }
        if self.hass is not None:
            out_dir = Path(self.hass.config.path("openthings_data"))
            name = await self.hass.async_add_executor_job(
                _write_live_recording, out_dir, norm, int(started_at), result
            )
            result["file"] = f"openthings_data/{name}"
        return result

    def set_calibration_rate(self, mac: str, sub_id: int, rate_hz: int) -> int:
        norm = normalize_mac(mac)
        rate = max(1, min(10, int(rate_hz)))
        subs = self._calib_subs.get(norm)
        if subs:
            if sub_id in subs:
                cb, _ = subs[sub_id]
                subs[sub_id] = (cb, rate)
            elif sub_id <= 0:
                for sid, (cb, _old) in list(subs.items()):
                    subs[sid] = (cb, rate)
        eff_rate = self._effective_calib_rate(norm)
        self._send_udp_control(norm, op=OP_START, rate_hz=eff_rate, ttl_s=12, flags=1)
        return eff_rate

    def unsubscribe_calibration(self, mac: str, sub_id: int) -> None:
        norm = normalize_mac(mac)
        subs = self._calib_subs.get(norm)
        if not subs:
            return
        subs.pop(sub_id, None)
        vit_subs = self._calib_vitals_subs.get(norm)
        if vit_subs is not None:
            vit_subs.discard(sub_id)
            if not vit_subs:
                self._calib_vitals_subs.pop(norm, None)
                self._calib_vitals.pop(norm, None)
        if not subs:
            self._calib_subs.pop(norm, None)
            self._live_watch.pop(norm, None)
            task = self._calib_keepalive_tasks.pop(norm, None)
            if task is not None and not task.done():
                task.cancel()
            if self._pending_cmds.get(norm) == "live":
                self._pending_cmds.pop(norm, None)
            self._send_udp_control(norm, op=OP_STOP, rate_hz=0, ttl_s=0)
        else:
            eff_rate = self._effective_calib_rate(norm)
            self._send_udp_control(norm, op=OP_START, rate_hz=eff_rate, ttl_s=12, flags=0)

    async def async_calibration_command(
        self,
        mac: str,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 2.5,
    ) -> dict[str, Any]:
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None:
            return {"ok": False, "error": "not_found", "mac": norm}
        opts = dict(params or {})

        if action in ("capture_baseline", "save_profile", "reset_defaults") and self.bed_calibration.running(norm):
            return {"ok": False, "error": "calibration_running", "mac": norm}

        if action == "rearm_http":
            self.queue_device_command(norm, "live")
            return {"ok": True, "mac": norm, "queued": "live"}

        if action in ("ping", "capture_baseline", "save_profile", "reset_defaults"):
            if dev.firmware_version is not None and not firmware_at_least(dev.firmware_version, 104):
                return {
                    "ok": False,
                    "error": "firmware_upgrade_required",
                    "mac": norm,
                    "firmware_version": dev.firmware_version,
                    "required_firmware_version": 104,
                }

        if action == "ping":
            op = OP_START
            kwargs: dict[str, Any] = {
                "op": OP_START,
                "rate_hz": self._effective_calib_rate(norm),
                "ttl_s": 12,
                "flags": 1,
            }
        elif action == "capture_baseline":
            op = OP_CAPTURE_BASELINE
            kwargs = {"op": op}
        elif action == "save_profile":
            op = OP_SET_CALIB
            raw_dp = int(opts.get("dp_enter_min") or 0)
            raw_pf = int(opts.get("p_forest_enter") or 0)
            raw_exit = int(opts.get("exit_empty_ticks") or 0)
            cal_enabled = bool(opts.get("cal_enabled", True))
            dp_enter = clamp_dp_enter(raw_dp, dev.firmware_version)
            pf_enter = max(450, min(800, raw_pf)) if raw_pf > 0 else 0
            exit_ticks = max(8, min(30, raw_exit)) if raw_exit > 0 else 0
            kwargs = {
                "op": op,
                "dp_enter_min": dp_enter,
                "p_forest_enter": pf_enter,
                "exit_empty_ticks": exit_ticks,
                "calib_flags": 1 if cal_enabled else 0,
                # The partner rule comes from a calibration; a manual save keeps it.
                "ratio": int(dev.calibration_profile.get("partner_ratio") or 0),
                "weight": round(float(dev.calibration_profile.get("partner_weight_mmhg") or 0) * 100 / WEIGHT_UNIT),
            }
        elif action == "reset_defaults":
            op = OP_RESET_CALIB
            kwargs = {"op": op}
        else:
            return {"ok": False, "error": f"unknown_action:{action}", "mac": norm}

        loop = asyncio.get_running_loop()
        seq, sent = self._send_udp_control(norm, **kwargs)
        if not sent or seq <= 0:
            return {
                "ok": False,
                "error": "device_unreachable",
                "mac": norm,
                "has_ip": bool(dev.last_ip),
                "has_key": bool(dev.secret),
            }

        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._calib_ack_waiters[(norm, seq)] = fut
        try:
            ack = await asyncio.wait_for(fut, timeout=max(0.2, float(timeout)))
        except TimeoutError:
            return {"ok": False, "error": "ack_timeout", "mac": norm, "seq": seq}
        finally:
            self._calib_ack_waiters.pop((norm, seq), None)

        if action == "capture_baseline":
            dev.calibration_profile = {
                **dev.calibration_profile,
                "cal_anchor_active": bool(ack.get("cal_anchor_active", True)),
                "base_p_dc": int(ack.get("base_p") or 0),
                "base_mmhg": round(float(ack.get("base_mmhg") or 0.0), 2),
                "calib_rev": int(ack.get("calib_rev") or 0),
                "baseline_captured_at": time.time(),
            }
            self._schedule_save()
        elif action == "save_profile":
            echoed_dp = (
                int(ack["dp_enter_min"])
                if "dp_enter_min" in ack and ack["dp_enter_min"] is not None
                else kwargs["dp_enter_min"]
            )
            echoed_pf = (
                int(ack["p_forest_enter"])
                if "p_forest_enter" in ack and ack["p_forest_enter"] is not None
                else kwargs["p_forest_enter"]
            )
            echoed_exit = (
                int(ack["exit_empty_ticks"])
                if "exit_empty_ticks" in ack and ack["exit_empty_ticks"] is not None
                else kwargs["exit_empty_ticks"]
            )
            profile = {
                **dev.calibration_profile,
                "cal_enabled": bool(ack.get("cal_enabled", kwargs["calib_flags"] & 1)),
                "cal_anchor_active": bool(
                    ack.get("cal_anchor_active", dev.calibration_profile.get("cal_anchor_active", False))
                ),
                "dp_enter_min": echoed_dp,
                "dp_enter_min_mmhg": round(echoed_dp / 100.0, 2),
                "p_forest_enter": echoed_pf,
                "exit_empty_ticks": echoed_exit,
                "calib_rev": int(ack.get("calib_rev") or 0),
                "saved_at": time.time(),
            }
            # A manual save replaces whatever a moved mat was still waiting to have switched off.
            profile.pop("needs_recalibration", None)
            profile.pop("pending_off", None)
            profile.pop("limits_cleared", None)
            profile.pop("limits_lost", None)
            profile.pop("resets_left", None)
            profile.pop("calibrated_by", None)  # by hand now: the nights renew nothing here
            dev.calibration_profile = profile
            self._schedule_save()
        elif action == "reset_defaults":
            dev.calibration_profile = {
                "cal_enabled": False,
                "cal_anchor_active": False,
                "dp_enter_min": 0,
                "p_forest_enter": 0,
                "exit_empty_ticks": 0,
                "calib_rev": int(ack.get("calib_rev") or 0),
                "reset_at": time.time(),
            }
            self._schedule_save()

        return {
            "ok": True,
            "mac": norm,
            "action": action,
            "seq": seq,
            "ack": ack,
            "calibration_profile": dict(dev.calibration_profile),
        }

    def stage_wifi_ota(
        self,
        mac: str,
        image: bytes,
        *,
        expected_sha256: str = "",
        transport: str = "https",
        revert_to_stock: bool = False,
    ) -> dict[str, Any]:
        """Stage a firmware image for the mat's next check-in (Wi-Fi chunked OTA).

        Accepted only when it is a whole WSM02 image of an OpenThings build (version below 1000;
        the vendor image needs `revert_to_stock`) and its SHA-256 is known: either the caller
        names it (`expected_sha256`, which must match) or it is a build this integration ships
        a recipe for. Nobody may be in the mat's bed.
        """
        norm = normalize_mac(mac)
        dev = self.devices.get(norm)
        if dev is None:
            raise ValueError(f"Unknown device MAC: {mac}")
        if dev.model != MODEL_WSM02:
            raise ValueError("Firmware updates are for sleep mats only")
        self.check_bed_empty(norm)
        target_version = validate_wsm02_container(image)
        if target_version >= CUSTOM_FIRMWARE_LIMIT and not revert_to_stock:
            raise ValueError(
                f"Firmware version {target_version} is the vendor's own image, not an OpenThings "
                "build; going back to it is a separate action"
            )
        sha256 = hashlib.sha256(image).hexdigest()
        exp = expected_sha256.strip().lower()
        if exp:
            if not hmac.compare_digest(sha256, exp):
                raise ValueError(f"Firmware SHA-256 mismatch: expected {exp}, got {sha256}")
        elif sha256 not in self._shipped_firmware_digests:
            raise ValueError(
                "This image is not a build OpenThings ships, so its SHA-256 is required "
                f"(this file's is {sha256})"
            )
        sha1 = hashlib.sha1(image).hexdigest()  # noqa: S324

        self.bed_calibration.rearm(norm)
        old = self._wifi_ota.pop(norm, None)
        if old is not None:
            self._wifi_ota_by_token.pop(old["token"], None)

        token = secrets.token_hex(8)
        use_http = transport.strip().lower() == "http" and self.enable_http
        if use_http:
            url = f"http://{self.lan_host}:{self.bound_http_port}/fw/{token}?v=1"
        else:
            url = f"https://{self.lan_host}:{self.bound_tls_port}/fw/{token}?v=1"

        entry: dict[str, Any] = {
            "mac": norm,
            "token": token,
            "url": url,
            "sha1": sha1,
            "sha256": sha256,
            "size": len(image),
            "target_version": target_version,
            "image": image,
            "offers": 0,
            "max_offers": 3,
            "reopen_nudges": 0,
            "close_nudges": 0,
            "bytes_served": 0,
            "completed": False,
            "staged_at": time.time(),
        }
        self._wifi_ota[norm] = entry
        self._wifi_ota_by_token[token] = norm
        self._wifi_ota_expired.pop(norm, None)
        _LOGGER.info(
            "Staged Wi-Fi OTA mac=%s target_fw=%s size=%d id=%s",
            norm,
            target_version,
            len(image),
            token[:4],
        )
        return {k: v for k, v in entry.items() if k != "image"}

    def bed_occupied_blocker(self, mac: str) -> str | None:
        """Name of a mat on the same bed with someone on it (the mat itself included), else None.

        A mat reboots at the end of a firmware update, so no one may be on either side of it.
        """
        dev = self.devices.get(normalize_mac(mac))
        if dev is None:
            return None
        for other in self.devices.values():
            same_bed = other.mac == dev.mac or (dev.bed_id and other.bed_id == dev.bed_id)
            # A calibration leaves events out, and it has people moving on the bed.
            if same_bed and other.model == MODEL_WSM02 and (
                other.engine.in_bed or self.bed_calibration.running(other.mac)
            ):
                return other.name
        return None

    def check_bed_empty(self, mac: str) -> None:
        """The one check every firmware step shares (staging, the offer, the download)."""
        blocker = self.bed_occupied_blocker(mac)
        if blocker is not None:
            raise ValueError(
                f"Someone is in the bed ({blocker}). The mat reboots during a firmware "
                "update, so try again when the bed is empty."
            )

    def _expire_wifi_ota(self, mac: str, staged: dict[str, Any]) -> None:
        _LOGGER.info("Expired staged Wi-Fi OTA payload mac=%s target_fw=%s", mac, staged["target_version"])
        self.clear_wifi_ota(mac)
        self._wifi_ota_expired[mac] = int(staged["target_version"])

    @staticmethod
    def _wifi_ota_is_expired(staged: dict[str, Any]) -> bool:
        """The one decision both the 60 s tick and the download handler use: staged longer than
        `WIFI_OTA_TTL_S` ago, and no chunk served in the last `WIFI_OTA_ACTIVE_GRACE_S` (a transfer
        under way is finished, however late it started)."""
        staged_at = float(staged.get("staged_at", 0.0))
        if staged_at <= 0 or time.time() - staged_at <= WIFI_OTA_TTL_S:
            return False
        return time.monotonic() - float(staged.get("last_served_mono", -1e9)) >= WIFI_OTA_ACTIVE_GRACE_S

    def _expire_staged_updates(self) -> None:
        """Drop a staged update nobody fetched within `WIFI_OTA_TTL_S` (called by the 60 s tick).

        A staged image only waits in memory; one that never reached the mat must not linger and
        be offered days later. A transfer in progress is left alone.
        """
        for mac, staged in list(self._wifi_ota.items()):
            if self._wifi_ota_is_expired(staged):
                self._expire_wifi_ota(mac, staged)
                self._notify_update(mac)

    def wifi_ota_install_status(self, mac: str) -> str:
        """`idle`, `staged`, `waiting_for_empty_bed`, `downloading` or `expired` (update entity)."""
        norm = normalize_mac(mac)
        staged = self._wifi_ota.get(norm)
        if staged is None:
            expired_for = self._wifi_ota_expired.get(norm)
            dev = self.devices.get(norm)
            if expired_for is not None and dev is not None and dev.firmware_version == expired_for:
                self._wifi_ota_expired.pop(norm, None)  # it got there by another way
                return "idle"
            return "expired" if expired_for is not None else "idle"
        if int(staged.get("bytes_served") or 0) > 0:
            return "downloading"
        if self.bed_occupied_blocker(norm) is not None:
            return "waiting_for_empty_bed"
        return "staged"

    def clear_wifi_ota(self, mac: str) -> bool:
        """Clear any staged Wi-Fi OTA payload for mac."""
        norm = normalize_mac(mac)
        staged = self._wifi_ota.pop(norm, None)
        if staged is None:
            return False
        self._wifi_ota_by_token.pop(staged["token"], None)
        return True

    def _wifi_ota_held(self, mac: str, staged: dict[str, Any]) -> bool:
        """Whether a staged image must wait: someone in the bed, or limits an older build misreads."""
        return self.bed_occupied_blocker(mac) is not None or not self.bed_calibration.ready_for_build(
            mac, staged["target_version"]
        )

    def _wifi_ota_session_nudge_status(self, dev: OpenThingsDevice) -> int:
        """Return status=2555 once per stage/offer so WSM02 closes session and runs OTA."""
        staged = self._wifi_ota.get(dev.mac)
        if staged is None:
            return 0
        if int(staged.get("bytes_served") or 0) == 0 and self._wifi_ota_held(dev.mac, staged):
            staged["held"] = True  # remembered, so the nudge is armed again once it may be offered
            return 0  # held: the offer is not made, so no nudge is spent either
        if staged.pop("held", None) and int(staged.get("offers") or 0) == 0:
            # The offer was held (or handed back) while the bed was occupied; the one reopen nudge
            # may have been used before that. The mat keeps its session open, so ask again now.
            staged["reopen_nudges"] = 0
        if (
            staged.get("completed")
            or int(staged.get("bytes_served") or 0) > 0
            or (
                dev.firmware_version is not None
                and dev.firmware_version == staged["target_version"]
            )
        ):
            return 0
        offers = int(staged.get("offers") or 0)
        if offers == 0:
            if int(staged.get("reopen_nudges") or 0) < 1:
                staged["reopen_nudges"] = 1
                _LOGGER.info("Nudging WSM02 session reopen for staged Wi-Fi OTA mac=%s", dev.mac)
                return 2555
            return 0
        if int(staged.get("close_nudges") or 0) < offers:
            staged["close_nudges"] = offers
            _LOGGER.info(
                "Nudging WSM02 session close to trigger chunked OTA download mac=%s offer=%d",
                dev.mac,
                offers,
            )
            return 2555
        return 0

    def _session_nudge_status(self, dev: OpenThingsDevice) -> int:
        """Return 2555 once when the mat must reopen its session (OTA or new settings)."""
        ota = self._wifi_ota_session_nudge_status(dev)
        pending = dev.mac in self._settings_refresh
        if ota:
            # Reopening the session delivers the settings too; never stack two nudges.
            self._settings_refresh.discard(dev.mac)
            return ota
        if pending:
            self._settings_refresh.discard(dev.mac)
            _LOGGER.info("Nudging WSM02 session reopen for hardware settings mac=%s", dev.mac)
            return 2555
        return 0

    def get_wifi_ota_status(self, mac: str) -> dict[str, Any] | None:
        """Return metadata for any currently staged Wi-Fi OTA payload."""
        staged = self._wifi_ota.get(normalize_mac(mac))
        if staged is None:
            return None
        return {k: v for k, v in staged.items() if k != "image"}

    def _resolve_target_ipv4(self, request: web.Request | None = None) -> str:
        """Resolve HA LAN IPv4 address reachable by LAN devices."""
        if request is not None and request.transport is not None:
            try:
                sockname = request.transport.get_extra_info("sockname")
                if sockname and sockname[0]:
                    raw_ip = str(sockname[0]).split("%", 1)[0]
                    ip_obj = ipaddress.ip_address(raw_ip)
                    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
                        ip_obj = ip_obj.ipv4_mapped
                    if isinstance(ip_obj, ipaddress.IPv4Address) and str(ip_obj) != "0.0.0.0":
                        return str(ip_obj)
            except (ValueError, IndexError, OSError):
                pass
        try:
            ip_obj = ipaddress.ip_address(self.lan_host)
            if isinstance(ip_obj, ipaddress.IPv4Address):
                return str(ip_obj)
        except ValueError:
            pass
        return self._resolved_lan_ipv4

    def _cmd_headers(
        self,
        dev: OpenThingsDevice | None,
        request: web.Request | None = None,
        *,
        include_live_config: bool = False,
    ) -> dict[str, str] | None:
        if dev is None:
            return None
        headers: dict[str, str] = {}
        # The live view needs the live key, and that key only ever goes over TLS: on plain HTTP
        # a queued `live` stays queued and none is started.
        tls = bool(getattr(request, "secure", False))
        queued = self._pending_cmds.get(dev.mac)
        if queued and (queued != "live" or tls):
            cmd = self._pending_cmds.pop(dev.mac)
        else:
            cmd = self._pending_clips.pop(dev.mac, None)
        if not cmd and tls and self._calib_subs.get(dev.mac):
            meta = self._calib_rx_meta.get(dev.mac) or {}
            last_rx = float(meta.get("last_rx_monotonic", 0.0))
            if (time.monotonic() - last_rx) > 2.5:
                cmd = "live"
        if cmd:
            headers["X-Yow-Cmd"] = cmd
            _LOGGER.info("Dispatched remote command mac=%s cmd=%s", dev.mac, cmd)
        secure = bool(getattr(request, "secure", False))
        if secure and dev.model == MODEL_WSM02 and dev.secret:
            # Bluetooth key offer (firmware 113+): any TLS response, never on plain HTTP. Before
            # this response's own live key is noted, so a first response never carries both.
            kl = self.rekey.header_for(dev, dev.mac in self._live_key_sent)
            if kl:
                headers["X-Yow-Kl"] = kl
            # Wi-Fi change (firmware 115+), same rules: TLS only.
            wifi = self.wifi_remote.header_for(dev, getattr(request, "path", ""))
            if wifi:
                headers["X-Yow-Wifi"] = wifi
        if not tls and include_live_config and dev.model == MODEL_WSM02 and dev.secret:
            if dev.mac not in self._live_key_withheld:
                self._live_key_withheld.add(dev.mac)
                _LOGGER.warning(
                    "Mat %s checks in over plain HTTP, so the live key is not sent: its live view "
                    "and the Bluetooth key change stay off until it uses the encrypted port",
                    dev.mac,
                )
        if tls and (include_live_config or cmd == "live") and dev.model == MODEL_WSM02 and dev.secret:
            target_ip = self._resolve_target_ipv4(request)
            if target_ip:
                headers["X-Yow-Live-Key"] = derive_live_key(dev.mac, dev.secret).hex()
                self._live_key_withheld.discard(dev.mac)
                self._live_key_sent.add(dev.mac)
                headers["X-Yow-Live-Target"] = f"{target_ip}:{self.bound_udp_port}"
                watch = self._live_watch.get(dev.mac)
                if cmd == "live" and watch is not None:
                    if watch["armed_at"] is None:
                        watch["armed_at"] = time.monotonic()
                    watch["target"] = target_ip
        return headers or None

    def _schedule_save(self) -> None:
        if self._stopping:
            return
        if self._store is not None:
            self._store.async_delay_save(
                lambda: self._build_storage_payload(max_nights=HA_STORAGE_MIRROR_NIGHTS),
                30.0,
            )
        if self._archive_store is not None and self.hass is not None:
            if self._archive_save_handle is None:
                loop = getattr(self.hass, "loop", None)
                if loop is not None:
                    self._archive_save_handle = loop.call_later(
                        30.0, self._trigger_archive_save_task
                    )

    def _trigger_archive_save_task(self) -> None:
        self._archive_save_handle = None
        if self._stopping:
            return
        if self.hass is not None and self._archive_store is not None:
            self._archive_task = self.hass.async_create_task(self._async_save_archive_only())

    async def _async_save_archive_only(self) -> None:
        """Write the archive; returns once everything changed before the call is on disk.

        Writers queue on one lock, and the snapshot is taken only when a writer holds it,
        so a request that arrives while another save runs is covered by the next write
        (a second request that finds it already covered returns at once). Revisions
        reach the disk in order and the executor never runs two saves at the same time.
        """
        if self._archive_store is None or self.hass is None:
            return
        self._archive_dirty = True
        async with self._archive_lock:
            if not self._archive_dirty:
                return  # the writer ahead of us took its snapshot after our request
            self._archive_dirty = False
            # Built here on the event loop, then handed over; it shares nothing live.
            payload = self._build_storage_payload()
            try:
                self._archive_status = await self.hass.async_add_executor_job(
                    self._archive_store.save_sync, payload
                )
            except Exception:  # noqa: BLE001
                self._archive_dirty = True
                _LOGGER.exception("Failed saving compressed OpenThings sleep archive")

    async def async_save_storage(self) -> bool:
        """Persist both the compressed redundant archive and the lean HA .storage mirror now.

        False when one of them could not be written.
        """
        saved = True
        if self._archive_save_handle is not None:
            try:
                self._archive_save_handle.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._archive_save_handle = None
        if self._archive_store is not None and self.hass is not None:
            await self._async_save_archive_only()
            saved = not self._archive_dirty
        if self._store is not None:
            try:
                await self._store.async_save(
                    self._build_storage_payload(max_nights=HA_STORAGE_MIRROR_NIGHTS)
                )
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Failed saving OpenThings HA storage mirror")
                saved = False
        return saved

    def _build_storage_payload(self, max_nights: int | None = None) -> dict[str, Any]:
        return {
            "ui_settings": dict(self.ui_settings),
            "devices": {
                mac: dev.to_storage_dict(max_nights=max_nights)
                for mac, dev in self.devices.items()
            },
            "session_state": {
                "v": 2,
                "key": self._session_key.hex(),
                "live": dict(list(self._sessions.items())[-32:]),
                "revoked": list(self._revoked_sessions),
            },
        }

    def _load_session_state(self, data: dict[str, Any]) -> None:
        """Restore the sessions the hub issued, or migrate a store written before they had provenance.

        Version 2 carries the hub's session key (so ids issued but not yet saved at a crash can
        still be told from invented ones), the live ids and the revoked ones. A store from
        0.10.19 or earlier has a bare `sessions` map without any of that; it is not carried over:
        those mats are asked to log in again once, which they do by themselves.
        """
        state = data.get("session_state")
        if isinstance(state, dict) and state.get("v") == 2:
            try:
                key = bytes.fromhex(str(state.get("key") or ""))
            except ValueError:
                key = b""
            if len(key) == 32:
                self._session_key = key
            live = state.get("live")
            if isinstance(live, dict):
                for sid, raw_mac in live.items():
                    mac = normalize_mac(raw_mac)
                    if isinstance(sid, str) and sid and mac in self.devices and sid not in self._revoked_sessions:
                        self._sessions[sid] = mac
            revoked = state.get("revoked")
            if isinstance(revoked, list):
                for sid in revoked:
                    if isinstance(sid, str) and sid:
                        self._revoked_sessions[sid] = None
                        self._sessions.pop(sid, None)
                self._prune_revoked()
        elif isinstance(data.get("sessions"), dict) and data["sessions"]:
            _LOGGER.info(
                "Stored session ids from an older version are not carried over (%d); "
                "mats log in again at their next check-in",
                len(data["sessions"]),
            )
        if not (isinstance(state, dict) and state.get("v") == 2):
            self._schedule_save()  # the new session key must reach the disk before ids rely on it

    def set_ui_setting(self, key: str, value: Any) -> dict[str, Any]:
        if key == "week_start":
            norm = str(value or "").strip().lower()
            if norm not in ("monday", "sunday"):
                raise ValueError("week_start must be 'monday' or 'sunday'")
            self.ui_settings["week_start"] = norm
        else:
            raise ValueError(f"Unsupported UI setting: {key}")
        self._schedule_save()
        return dict(self.ui_settings)

    def get_storage_status(self) -> dict[str, Any]:
        total_nights = sum(len(d.engine.nights) for d in self.devices.values())
        return {
            **self._archive_status,
            "nights_total": total_nights,
            "max_nights_per_mat": MAX_STORED_NIGHTS,
            "format": "columnar_gzip_sha256",
        }

    async def async_load_storage(self) -> None:
        await self._load_storage()
        for dev in self.devices.values():
            if dev.engine.repair_future_presence():
                _LOGGER.warning(
                    "Mat %s had a presence time in the future in its stored state; set to now",
                    dev.mac,
                )

    def _revoke_privacy_settings(self, source: str) -> bool:
        """Switch off recording settings on every mat; True when any was on."""
        changed = False
        for dev in self.devices.values():
            revoked = [k for k in PRIVACY_SETTINGS_OFF_ON_STALE_RECOVERY if dev.hardware_settings.get(k)]
            if not revoked:
                continue
            for key in revoked:
                dev.hardware_settings[key] = False
            dev.hardware_settings_at = time.time()
            changed = True
            _LOGGER.warning(
                "OpenThings archive could not be trusted (%s); %s switched off for %s until you turn them on again",
                source,
                ", ".join(revoked),
                dev.mac,
            )
        return changed

    async def _finish_privacy_recovery(self, source: str) -> None:
        """Recovery with nothing usable to restore: still make the privacy policy durable."""
        self._revoke_privacy_settings(source)
        if self._archive_store is not None:
            await self.async_save_storage()

    async def _load_storage(self) -> None:
        if self._storage_loaded:
            return
        if self._store is None and self._archive_store is None:
            return
        self._storage_loaded = True
        archive_data: dict[str, Any] | None = None
        archive_source = ""
        archive_ambiguous = False
        if self._archive_store is not None and self.hass is not None:
            archive_data, archive_source = await self.hass.async_add_executor_job(
                self._archive_store.load_sync
            )
            # Ambiguous: the newest state may be lost, so a consent revoked in it is unknown.
            # That includes archive files that exist but cannot be read at all; only a
            # missing archive (a new install) starts from the ordinary defaults.
            archive_ambiguous = bool(
                self._archive_store.last_load_ambiguous
                if archive_data is not None
                else self._archive_store.last_load_unreadable
            )
            self._archive_status = await self.hass.async_add_executor_job(
                self._archive_store.status_sync
            )

        ha_data = await self._store.async_load() if self._store is not None else None
        data: dict[str, Any] | None = archive_data if isinstance(archive_data, dict) else ha_data
        migrated_from = ""
        has_saved_devices = isinstance(data, dict) and bool(data.get("devices"))
        if not has_saved_devices and self.devices and self.hass is not None and Store is not None:
            for legacy_key in LEGACY_STORAGE_KEYS:
                legacy_store = Store(self.hass, STORAGE_VERSION, legacy_key)
                legacy_data = await legacy_store.async_load()
                if isinstance(legacy_data, dict) and legacy_data.get("devices"):
                    data = legacy_data
                    migrated_from = legacy_key
                    break
        if not isinstance(data, dict):
            if archive_ambiguous:
                await self._finish_privacy_recovery(archive_source or "unreadable")
            return

        saved_ui = data.get("ui_settings")
        if isinstance(saved_ui, dict):
            ws_pref = str(saved_ui.get("week_start") or "").strip().lower()
            if ws_pref in ("monday", "sunday"):
                self.ui_settings["week_start"] = ws_pref

        self._load_session_state(data)

        saved_devices = data.get("devices")
        if not isinstance(saved_devices, dict):
            if archive_ambiguous:
                await self._finish_privacy_recovery(archive_source or "unreadable")
            return
        for raw_mac, state in saved_devices.items():
            mac = normalize_mac(raw_mac)
            dev = self.devices.get(mac)
            if dev is None or not isinstance(state, dict):
                continue
            hw = state.get("hardware_settings")
            if isinstance(hw, dict):
                for key in DEFAULT_HW_SETTINGS:
                    if key in hw:
                        dev.hardware_settings[key] = bool(hw[key])
            dev.hardware_settings_at = _opt_stamp(state.get("hardware_settings_at"))
            if isinstance(state.get("engine"), dict):
                dev.engine = SleepEngine.from_storage_dict(state["engine"])
            if isinstance(state.get("scale_state"), dict):
                dev.scale_state = _restore_measurement_state(
                    state["scale_state"], SCALE_MEASURE_TYPES, "last_weigh_in"
                )
            if isinstance(state.get("thermo_state"), dict):
                dev.thermo_state = _restore_measurement_state(
                    state["thermo_state"], THERMO_MEASURE_TYPES, "last_measurement"
                )
            if not dev.bed_id and state.get("bed_id"):
                dev.bed_id = str(state["bed_id"])
            if not dev.bed_name and state.get("bed_name"):
                dev.bed_name = str(state["bed_name"])
            if dev.bed_side == BED_SIDE_SINGLE and state.get("bed_side"):
                dev.bed_side = _clean_bed_side(state["bed_side"])
            if not dev.person_entity_id and state.get("person_entity_id"):
                dev.person_entity_id = normalize_person_entity_id(
                    state["person_entity_id"]
                )
            dev.last_seen = float(state.get("last_seen", 0.0))
            dev.last_ip = str(state.get("last_ip", ""))
            dev.last_sync_latency_ms = float(state.get("last_sync_latency_ms", 0.0))
            dev.firmware_version = _opt_int(state.get("firmware_version"))
            self._tick_sleep(dev)
            dev.bootloader_version = _opt_int(state.get("bootloader_version"))
            if state.get("mfg_id"):
                dev.mfg_id = str(state["mfg_id"]).strip()
            saved_model = _opt_int(state.get("model"))
            if saved_model is not None and saved_model > 0:
                dev.model = saved_model
            dev.session_count = int(state.get("session_count", 0))
            dev.active_activity_id = _opt_int(state.get("active_activity_id"))
            if isinstance(state.get("calibration_profile"), dict):
                dev.calibration_profile = dict(state["calibration_profile"])
            saved_evidence = state.get("sleep_push_evidence")
            if isinstance(saved_evidence, list):
                dev.sleep_push_evidence = [
                    dict(e) for e in saved_evidence if isinstance(e, dict)
                ][-SLEEP_PUSH_EVIDENCE_KEEP:]

        # If archive was loaded alongside an HA .storage mirror, merge any missing
        # nights from .storage (e.g. if a crash happened between mirror and archive).
        merged_from_mirror = False
        if isinstance(archive_data, dict) and isinstance(ha_data, dict):
            ha_devs = ha_data.get("devices")
            if isinstance(ha_devs, dict):
                for raw_mac, state in ha_devs.items():
                    mac = normalize_mac(raw_mac)
                    dev = self.devices.get(mac)
                    if dev is None or not isinstance(state, dict) or not isinstance(state.get("engine"), dict):
                        continue
                    mirror_eng = SleepEngine.from_storage_dict(state["engine"])
                    added = False
                    # The newest choice of a setting wins, whichever copy holds it.
                    mirror_hw = state.get("hardware_settings")
                    mirror_hw_at = _opt_stamp(state.get("hardware_settings_at"))
                    if isinstance(mirror_hw, dict) and mirror_hw_at > dev.hardware_settings_at:
                        for key in DEFAULT_HW_SETTINGS:
                            if key in mirror_hw:
                                dev.hardware_settings[key] = bool(mirror_hw[key])
                        dev.hardware_settings_at = mirror_hw_at
                        merged_from_mirror = True
                    presence = newer_presence(
                        dev.engine.last_presence_ts,
                        mirror_eng.last_presence_ts,
                        mirror_eng.in_bed,
                    )
                    if presence is not None:
                        dev.engine.adopt_live_state(mirror_eng)
                        added = True
                    for nid, mnight in mirror_eng.nights.items():
                        cur_n = dev.engine.nights.get(nid)
                        if (
                            cur_n is None
                            or len(mnight.samples) > len(cur_n.samples)
                            # The mirror saw the night finish, the archive copy did not.
                            or (
                                mnight.completed
                                and not cur_n.completed
                                and len(mnight.samples) >= len(cur_n.samples)
                            )
                        ):
                            dev.engine.nights[nid] = mnight
                            added = True
                    if added:
                        merged_from_mirror = True
                        dev.engine._prune_nights()
                        dev.engine._bump_rev()

        # The mats were first judged one by one while loading; judge them again on what was adopted.
        for dev in self.devices.values():
            if dev.model == MODEL_WSM02:
                self._tick_sleep(dev)

        if archive_ambiguous:
            merged_from_mirror = self._revoke_privacy_settings(archive_source or "unreadable") or merged_from_mirror

        # Bootstrap compressed redundant archive on first upgrade or migration. A recovered
        # archive is only replaced by this save, after the privacy policy above was applied.
        if self._archive_store is not None and (
            archive_data is None or archive_source != "primary" or migrated_from or merged_from_mirror
        ):
            await self.async_save_storage()

        if migrated_from:
            _LOGGER.info("Migrated device history from %s into %s", migrated_from, STORAGE_KEY)
            self._schedule_save()

        # Also recover missing real sleep nights from legacy storage when primary
        # storage only had empty/phantom records after domain migration.
        missing_history = [
            dev for dev in self.devices.values() if not dev.engine.nights
        ]
        if missing_history and not migrated_from and self.hass is not None and Store is not None:
            for legacy_key in LEGACY_STORAGE_KEYS:
                legacy_store = Store(self.hass, STORAGE_VERSION, legacy_key)
                legacy_data = await legacy_store.async_load()
                if not isinstance(legacy_data, dict):
                    continue
                legacy_devs = legacy_data.get("devices")
                if not isinstance(legacy_devs, dict):
                    continue
                merged_any = False
                for raw_mac, state in legacy_devs.items():
                    mac = normalize_mac(raw_mac)
                    dev = self.devices.get(mac)
                    if dev is None or dev.engine.nights or not isinstance(state, dict):
                        continue
                    if isinstance(state.get("engine"), dict):
                        legacy_eng = SleepEngine.from_storage_dict(state["engine"])
                        if legacy_eng.nights:
                            for nid, lnight in legacy_eng.nights.items():
                                dev.engine.nights[nid] = lnight
                            if dev.engine.user_id is None:
                                dev.engine.user_id = legacy_eng.user_id
                            dev.engine.last_presence_ts = max(
                                dev.engine.last_presence_ts, legacy_eng.last_presence_ts
                            )
                            dev.engine._prune_nights()
                            dev.engine._bump_rev()
                            merged_any = True
                if merged_any:
                    _LOGGER.info(
                        "Merged legacy sleep history from %s into %s",
                        legacy_key,
                        STORAGE_KEY,
                    )
                    await self._store.async_save(self._build_storage_payload())
                    break

    def set_hardware_setting(self, mac: str, key: str, value: bool) -> None:
        dev = self.devices.get(normalize_mac(mac))
        if dev is None:
            return
        changed = dev.hardware_settings.get(key) != bool(value)
        if changed:
            dev.hardware_settings_at = time.time()
            self._settings_refresh.add(dev.mac)
        dev.hardware_settings[key] = bool(value)
        if changed and key in ("snore_clips", "microphone_snoring"):
            self._queue_clips_command(dev)
        self._notify_update(dev.mac)
        self._schedule_save()

    # -- opt-in snoring audio clips (see snore_clips.py and docs/ARCHITECTURE.md) --

    @staticmethod
    def supports_snore_clips(dev: OpenThingsDevice) -> bool:
        return (
            dev.model == MODEL_WSM02
            and firmware_at_least(dev.firmware_version, SNORE_CLIPS_MIN_FIRMWARE)
        )

    @staticmethod
    def _clips_allowed(dev: OpenThingsDevice) -> bool:
        """Clips need both their own setting and the snoring microphone (the master kill)."""
        hw = dev.hardware_settings
        return bool(hw.get("snore_clips", False)) and bool(hw.get("microphone_snoring", True))

    def _queue_clips_command(self, dev: OpenThingsDevice) -> None:
        """Queue the mat's current clips state for its next response (firmware SNORE_CLIPS_MIN_FIRMWARE and newer only)."""
        if not self.supports_snore_clips(dev):
            return
        cmd = "clips_on" if self._clips_allowed(dev) else "clips_off"
        self._pending_clips[dev.mac] = cmd
        _LOGGER.debug("Queued remote command mac=%s cmd=%s", dev.mac, cmd)

    def snore_clip_count(self, mac: str) -> int:
        return len(self._live_clips(normalize_mac(mac)))

    def _live_clips(self, mac: str) -> list[dict[str, Any]]:
        """Indexed clips of a mat that are still inside the retention time."""
        keep = self._clip_store.keep_seconds if self._clip_store else CLIP_KEEP_SECONDS
        cutoff = int(time.time()) - keep
        return [c for c in self._clip_index.get(mac, ()) if c["epoch"] >= cutoff]

    def list_snore_clips(
        self, mac: str, start_ts: int | None = None, end_ts: int | None = None
    ) -> list[dict[str, Any]]:
        """Clips of one mat (oldest first), optionally limited to a time range (inclusive)."""
        return [
            dict(c)
            for c in self._live_clips(normalize_mac(mac))
            if (start_ts is None or c["epoch"] >= start_ts)
            and (end_ts is None or c["epoch"] <= end_ts)
        ]

    def _clips_in_night(self, mac: str, detail: dict[str, Any]) -> list[dict[str, Any]]:
        """Clips that start inside one night's window, as `{epoch, duration_s}`."""
        if not self._clip_index.get(mac):
            return []
        t = detail.get("series", {}).get("t") or []
        start = detail.get("start_ts")
        if start is None and t:
            start = t[0]
        end = detail.get("end_ts")
        if end is None and t:
            end = t[-1] + 60
        if start is None or end is None:
            return []
        return [
            {"epoch": c["epoch"], "duration_s": c["duration_s"]}
            for c in self._live_clips(mac)
            if start <= c["epoch"] <= end
        ]

    async def _load_snore_clips(self) -> None:
        """Startup: apply retention to every stored clip folder and build the index."""
        store = self._clip_store
        if store is None:
            return
        try:
            by_key = await self._run_blocking(store.load_all_sync, int(time.time()))
        except Exception:  # noqa: BLE001 - clips are optional; never block startup
            _LOGGER.warning("Could not load snoring clips", exc_info=True)
            return
        for mac in self.devices:
            clips = by_key.get(mac.replace(":", ""))
            if clips:
                self._clip_index[mac] = clips

    async def _purge_snore_clips_if_due(self) -> None:
        """Hourly retention pass, so clips expire even when no new clip ever arrives."""
        store = self._clip_store
        if store is None or time.monotonic() - self._clip_purge_at < 3600:
            return
        self._clip_purge_at = time.monotonic()
        # Every folder on disk, not only configured mats: a removed mat's clips expire too.
        try:
            folders = await self._run_blocking(store.folders_sync)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Snoring clip retention pass failed", exc_info=True)
            return
        configured = {mac.replace(":", ""): mac for mac in self.devices}
        for key in folders:
            mac = configured.get(key) or ":".join(key[i : i + 2] for i in range(0, 12, 2))
            try:
                async with self._clip_locks.setdefault(mac, asyncio.Lock()):
                    left = await self._run_blocking(store.purge_sync, mac, int(time.time()))
                if key in configured:
                    self._clip_index[mac] = left
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Snoring clip retention pass failed mac=%s", mac, exc_info=True)
        for mac in list(self._clip_index):
            if mac.replace(":", "") not in configured:
                self._clip_index.pop(mac, None)

    async def _handle_clip_upload(self, dev: OpenThingsDevice, body: bytes) -> None:
        """Store one uploaded clip, or drop it. Never raises and never logs the contents."""
        store = self._clip_store
        if store is None or not self._clips_allowed(dev):
            _LOGGER.info(
                "Snoring clip acknowledged and dropped mac=%s bytes=%d (clips=%s, microphone=%s)",
                dev.mac,
                len(body),
                dev.hardware_settings.get("snore_clips", False),
                dev.hardware_settings.get("microphone_snoring", True),
            )
            return
        try:
            async with self._clip_locks.setdefault(dev.mac, asyncio.Lock()):
                result = await self._run_blocking(
                    store.ingest_sync, dev.mac, body, int(time.time())
                )
        except Exception:  # noqa: BLE001 - the mat must still get status 0
            _LOGGER.warning(
                "Snoring clip mac=%s bytes=%d could not be stored",
                dev.mac,
                len(body),
                exc_info=True,
            )
            return
        self._clip_index[dev.mac] = result["index"]
        if result["stored"]:
            entry = result.get("entry") or {}
            # Duration, loudness and clipping describe a person's night: debug level only.
            _LOGGER.debug(
                "Snoring clip stored mac=%s bytes=%d seconds=%s peak=%s rms=%s clipped_pct=%s shift=%s",
                dev.mac,
                len(body),
                entry.get("duration_s"),
                entry.get("peak"),
                entry.get("rms"),
                entry.get("clipped_pct"),
                entry.get("shift"),
            )
            self._notify_update(dev.mac)
        else:
            _LOGGER.warning(
                "Snoring clip rejected mac=%s bytes=%d: %s",
                dev.mac,
                len(body),
                result["reason"],
            )

    async def async_delete_snore_clips(self, mac: str, epoch: int | None = None) -> int:
        """Delete one clip or all clips of a mat; returns how many files were removed."""
        store = self._clip_store
        norm = normalize_mac(mac)
        if store is None:
            return 0
        async with self._clip_locks.setdefault(norm, asyncio.Lock()):
            result = await self._run_blocking(store.delete_sync, norm, epoch)
        self._clip_index[norm] = result["index"]
        self._notify_update(norm)
        return int(result["deleted"])

    async def async_read_snore_clip(self, mac: str, epoch: int, sound: str = "clean") -> bytes | None:
        """WAV bytes of one stored clip in one of `snore_clips.SOUNDS` (None when it is gone or past retention)."""
        store = self._clip_store
        if store is None:
            return None
        norm = normalize_mac(mac)
        if not any(c["epoch"] == epoch for c in self._live_clips(norm)):
            return None
        return await self._run_blocking(store.read_wav_sync, norm, epoch, sound)

    async def async_start(self) -> None:
        self._shipped_firmware_digests = await self._run_blocking(_shipped_firmware_digests)
        await self.async_load_storage()
        await self.rekey.async_load()
        await self.wifi_remote.async_load()
        await self.bed_calibration.async_load()
        await self._load_debug_rows()
        await self._load_mat_reports()
        await self._load_snore_clips()

        if self.hass is not None:
            ssl_ctx = await self.hass.async_add_executor_job(
                _build_tls_context, self.certs_dir, self.lan_host
            )
        else:
            ssl_ctx = _build_tls_context(self.certs_dir, self.lan_host)

        app = web.Application(client_max_size=MAX_HTTP_BODY_BYTES)
        for prefix in ("", "/cgi-bin"):
            app.router.add_route("*", f"{prefix}/once", self._handle_once)
            app.router.add_route("*", f"{prefix}/session", self._handle_session)
            app.router.add_route("*", f"{prefix}/v2/event", self._handle_event)
            app.router.add_route("*", f"{prefix}/maint", self._handle_maint)
            app.router.add_route("*", f"{prefix}/v2/activity", self._handle_activity)
            app.router.add_route("*", f"{prefix}/v2/measure", self._handle_measure)
            app.router.add_route("*", f"{prefix}/v2/device", self._handle_device)
            app.router.add_route("*", f"{prefix}/v2/association", self._handle_association)
        app.router.add_route("HEAD", "/fw/{token}", self._handle_firmware_download)
        app.router.add_route("GET", "/fw/{token}", self._handle_firmware_download)

        self._app = app
        self._stopping = False
        self._runner = web.AppRunner(app, access_log=None, keepalive_timeout=45.0, shutdown_timeout=10.0)
        await self._runner.setup()
        try:
            self._tls_site = web.TCPSite(
                self._runner, "0.0.0.0", self.tls_port, ssl_context=ssl_ctx
            )
            await self._tls_site.start()

            if self.enable_http:
                self._http_site = web.TCPSite(self._runner, "0.0.0.0", self.http_port)
                await self._http_site.start()
        except OSError:
            await self.async_stop()
            raise

        loop = asyncio.get_running_loop()
        try:
            ip_obj = ipaddress.ip_address(self.lan_host)
            self._resolved_lan_ipv4 = str(ip_obj) if isinstance(ip_obj, ipaddress.IPv4Address) else ""
        except ValueError:
            try:
                infos = await loop.getaddrinfo(self.lan_host, None, family=socket.AF_INET)
                if infos:
                    self._resolved_lan_ipv4 = str(infos[0][4][0])
            except OSError:
                self._resolved_lan_ipv4 = ""

        try:
            transport, protocol = await loop.create_datagram_endpoint(
                lambda: _OpenThingsUdpProtocol(self),
                local_addr=("0.0.0.0", self.udp_port),
            )
            self._udp_transport = transport
            self._udp_protocol = protocol
        except OSError as err:
            _LOGGER.warning(
                "Could not bind live calibration UDP port %d (%s); live UDP telemetry disabled",
                self.udp_port,
                err,
            )

        _LOGGER.info(
            "OpenThings hub listening on TLS 1.3 :%d%s, UDP :%d (host=%s)",
            self.bound_tls_port,
            f" and HTTP :{self.bound_http_port}" if self.enable_http else "",
            self.bound_udp_port,
            self.lan_host,
        )

        if self.hass is not None and async_track_time_interval is not None:
            self._stale_unsub = async_track_time_interval(
                self.hass, self._check_mat_staleness, STALE_CHECK_INTERVAL
            )

    async def async_stop(self) -> None:
        # First: a running calibration releases the bed and stops its streams.
        await self.watch_links.async_stop()
        await self.bed_calibration.async_stop()
        self._stopping = True
        if self._stale_unsub is not None:
            self._stale_unsub()
            self._stale_unsub = None
        for mac in list(self._calib_keepalive_tasks):
            task = self._calib_keepalive_tasks.pop(mac, None)
            if task is not None and not task.done():
                task.cancel()
        for mac in list(self._calib_subs):
            self._send_udp_control(mac, op=OP_STOP, rate_hz=0, ttl_s=0)
        self._calib_subs.clear()
        self._live_watch.clear()
        self._calib_vitals.clear()
        self._calib_vitals_subs.clear()
        for key in list(self._calib_ack_waiters):
            fut = self._calib_ack_waiters.pop(key, None)
            if fut is not None and not fut.done():
                fut.cancel()
        if self._udp_transport is not None:
            try:
                self._udp_transport.close()
            except Exception:  # noqa: BLE001
                pass
            self._udp_transport = None
            self._udp_protocol = None
        # Stop taking requests and let the ones in flight finish (they may still change
        # state), then drop every timer and writer, and only then save for the last time.
        if self._runner is not None:
            await self._runner.cleanup()
        self._runner = None
        self._tls_site = None
        self._http_site = None
        self._app = None
        if self._archive_save_handle is not None:
            self._archive_save_handle.cancel()
            self._archive_save_handle = None
        pending = self._archive_task
        self._archive_task = None
        if pending is not None and not pending.done():
            await asyncio.gather(pending, return_exceptions=True)
        await self.rekey.async_flush()
        await self.wifi_remote.async_flush()
        await self.async_save_storage()

    async def _merged_params(self, request: web.Request) -> dict[str, str]:
        merged: dict[str, str] = {k: v for k, v in request.query.items()}
        if request.can_read_body:
            raw_body = await request.read()
            if raw_body:
                for key, vals in parse_qs(
                    raw_body.decode("latin-1"), keep_blank_values=True
                ).items():
                    if vals:
                        merged[key] = vals[-1]
        return merged

    @staticmethod
    def _source(request: Any) -> str:
        """The address a request came from ("" when the transport does not say)."""
        return str(getattr(request, "remote", "") or "")

    def _issue_nonce(self, source: str, now: float | None = None) -> str:
        """A fresh login nonce for ``source``. One address cannot flush another's nonces."""
        now = time.monotonic() if now is None else now
        nonce = secrets.token_hex(8)
        held = self._nonces.pop(source, None)
        if held is None:
            held = deque(maxlen=NONCE_PER_SOURCE)
        held.append((nonce, now))
        self._nonces[source] = held  # most recently active last
        while len(self._nonces) > NONCE_SOURCES:
            self._nonces.popitem(last=False)
        return nonce

    def _verify_session_hash(
        self, dev: OpenThingsDevice, mac_raw: str, digest_hex: str, source: str = ""
    ) -> bool:
        """True when ``digest_hex`` answers a nonce this ``source`` was given; that nonce is spent."""
        target = digest_hex.strip().lower()
        held = self._nonces.get(source)
        if not dev.secret or not target or not held:
            return False
        mac_candidates = [dev.mac]
        if mac_raw and mac_raw not in mac_candidates:
            mac_candidates.append(mac_raw)
        if mac_raw.upper() not in mac_candidates:
            mac_candidates.append(mac_raw.upper())
        now = time.monotonic()
        for entry in reversed(held):
            nonce, issued = entry
            if now - issued > NONCE_TTL_S:
                continue
            for mac in mac_candidates:
                mat = f"{mac}:{dev.secret}:{nonce}".encode("utf-8")
                sha = hashlib.sha256(mat).hexdigest()
                md5 = hashlib.md5(mat).hexdigest()
                if hmac.compare_digest(sha, target) or hmac.compare_digest(md5, target):
                    held.remove(entry)
                    if not held:
                        self._nonces.pop(source, None)
                    return True
        return False

    # -- session ids: who issued them, and which were ended on purpose --

    def _session_tag(self, mac: str, head: str) -> str:
        return hmac.new(self._session_key, f"{mac}:{head}".encode(), hashlib.sha256).digest()[:7].hex()

    def _new_session_id(self, mac: str) -> str:
        """30 hex characters (the mat's buffer is 31 bytes): issue time, random part, and a tag
        only this hub can compute for this mat. The tag is the proof that the hub issued the id."""
        head = f"{int(time.time()):08x}{secrets.token_hex(4)}"
        return head + self._session_tag(mac, head)

    def _session_owner(self, sid: str) -> OpenThingsDevice | None:
        """The mat this hub issued ``sid`` to, if it is still honoured, else None.

        Honoured means the tag verifies, the id is younger than `SESSION_MAX_AGE_S` and it was not
        ended on purpose. This is what lets a session whose save the 30 s delay had not yet written
        survive a crash, without letting a deleted or dropped id, an invented one or one from an
        older version come back.
        """
        if len(sid) != 30 or any(c not in "0123456789abcdef" for c in sid) or sid in self._revoked_sessions:
            return None
        age = time.time() - int(sid[:8], 16)
        if age > SESSION_MAX_AGE_S or age < -SESSION_CLOCK_SKEW_S:
            return None
        head, tag = sid[:16], sid[16:]
        for dev in self.devices.values():
            if hmac.compare_digest(self._session_tag(dev.mac, head), tag):
                return dev
        return None

    def _prune_revoked(self) -> None:
        """Forget revoked ids once they are too old to be honoured anyway, and bound the rest."""
        cutoff = time.time() - SESSION_MAX_AGE_S - SESSION_CLOCK_SKEW_S
        for sid in list(self._revoked_sessions):
            try:
                issued = int(sid[:8], 16) if len(sid) == 30 else None
            except ValueError:
                issued = None
            if issued is not None and issued < cutoff:
                del self._revoked_sessions[sid]
        while len(self._revoked_sessions) > SESSION_REVOKED_LIMIT:
            del self._revoked_sessions[next(iter(self._revoked_sessions))]

    def _revoke_session(self, sid: str) -> None:
        self._sessions.pop(sid, None)
        self._revoked_sessions.pop(sid, None)
        self._revoked_sessions[sid] = None
        self._prune_revoked()

    def _remember_session(self, sid: str, mac: str) -> None:
        """Record ``sid`` for ``mac``; each mat and the table as a whole keep a bounded number.
        An id dropped to stay within the bounds is revoked, not left for recovery to restore."""
        self._sessions.pop(sid, None)
        self._sessions[sid] = mac
        mine = [s for s, m in self._sessions.items() if m == mac]
        for old in mine[:-SESSIONS_PER_MAT]:
            self._revoke_session(old)
        while len(self._sessions) > SESSION_LIMIT:
            self._revoke_session(next(iter(self._sessions)))

    def _resolve_device_by_session(
        self,
        params: dict[str, str],
        request: Any,
        expected_model: int | None = None,
    ) -> OpenThingsDevice | None:
        """The mat that owns this request, or None (the caller then answers 2555 and the mat logs in again).

        Every request of a mat carries the ``sessionid`` the hub issued at its login (a form field,
        or the ``Session-Id`` header of a binary upload). A session in the hub's table identifies
        its mat. One that is not (a crash before the 30 s save, or a restart) is honoured only if
        the hub can show it issued it (`_session_owner`: its tag verifies, it is recent, it was not
        ended on purpose); it is then remembered again. The address and the MAC or user id the
        request names prove nothing and are not consulted.
        """
        sid = params.get("sessionid", "").strip()
        if not sid:
            return None
        mac = self._sessions.get(sid)
        if mac and mac in self.devices:
            return self.devices[mac]
        dev = self._session_owner(sid)
        if dev is None:
            return None
        _LOGGER.info("Session of mat=%s was not saved before the restart; honoured (issued by this hub)", dev.mac)
        self._remember_session(sid, dev.mac)
        return dev

    def _touch_device(self, dev: OpenThingsDevice, request: web.Request, t0: float) -> None:
        dev.last_seen = time.time()
        dev.last_ip = request.remote or ""
        dev.last_secure = bool(getattr(request, "secure", False))
        dev.last_sync_latency_ms = round((time.monotonic() - t0) * 1000.0, 2)

    async def _handle_once(self, request: web.Request) -> web.Response:
        """Hand out a login nonce. Nothing else: no one has proven who they are yet, so no command
        or offer is attached (a one-shot would be spent on whoever asked)."""
        params = await self._merged_params(request)
        if params.get("action") == "probe":
            return _json_keepalive_response({"status": 0})
        nonce = self._issue_nonce(self._source(request))
        return _json_keepalive_response({"status": 0, "body": {"once": nonce}})

    async def _handle_session(self, request: web.Request) -> web.Response:
        t0 = time.monotonic()
        params = await self._merged_params(request)
        action = params.get("action", "")

        if action == "new":
            mac_raw = params.get("auth", "")
            mac = normalize_mac(mac_raw)
            dev = self.devices.get(mac)
            if dev is None:
                _LOGGER.warning("Rejected /session from unregistered MAC %s", mac_raw)
                return _json_keepalive_response({"status": 2555})

            if not self._verify_session_hash(dev, mac_raw, params.get("hash", ""), self._source(request)):
                _LOGGER.warning("Rejected /session bad auth hash for %s", mac)
                return _json_keepalive_response({"status": 2555})

            # Keep sessionid <= 30 chars so WSM02's 31-byte buffer never truncates it.
            sid = self._new_session_id(dev.mac)
            self._remember_session(sid, dev.mac)

            fw = _opt_int(params.get("currentfw"))
            if fw is not None:
                dev.firmware_version = fw
                self._tick_sleep(dev)
            if params.get("mfgid"):
                dev.mfg_id = str(params["mfgid"]).strip()
            sess_model = _opt_int(params.get("model"))
            if sess_model is not None and sess_model > 0:
                dev.model = sess_model
            dev.session_count += 1
            self._touch_device(dev, request, t0)

            self._settings_refresh.discard(dev.mac)
            self._queue_clips_command(dev)
            hw = dev.hardware_settings
            syp_obj: dict[str, Any] = {"utc": int(time.time())}
            staged = self._wifi_ota.get(dev.mac)
            if (
                staged is not None
                and dev.firmware_version is not None
                and dev.firmware_version == staged["target_version"]
            ):
                _LOGGER.info(
                    "Wi-Fi OTA verified complete mac=%s fw=%s",
                    dev.mac,
                    dev.firmware_version,
                )
                self.clear_wifi_ota(dev.mac)
                staged = None
            elif staged is not None and self.bed_occupied_blocker(dev.mac) is not None:
                # Someone is in that bed: the offer is held, not spent, until it is empty.
                staged["held"] = True
                if not staged.get("held_logged"):
                    staged["held_logged"] = True
                    _LOGGER.info("Holding Wi-Fi OTA offer mac=%s while the bed is occupied", dev.mac)
            elif staged is not None and not self.bed_calibration.ready_for_build(
                dev.mac, staged["target_version"]
            ):
                # An older build: the mat's partner limits are reset first; offered once it has.
                staged["held"] = True
                if not staged.get("held_logged"):
                    staged["held_logged"] = True
                    _LOGGER.info("Holding Wi-Fi OTA offer mac=%s until its calibration limits are cleared", dev.mac)
            elif staged is not None:
                staged.pop("held_logged", None)
                if staged["offers"] < staged["max_offers"]:
                    staged["offers"] += 1
                    syp_obj["blc"] = staged["url"]
                    syp_obj["sha1"] = staged["sha1"]
                    _LOGGER.info(
                        "Offered Wi-Fi OTA mac=%s target_fw=%s offer=%d/%d id=%s",
                        dev.mac,
                        staged["target_version"],
                        staged["offers"],
                        staged["max_offers"],
                        staged["token"][:4],
                    )
                else:
                    _LOGGER.warning("Clearing Wi-Fi OTA after max offers mac=%s", dev.mac)
                    self.clear_wifi_ota(dev.mac)

            resp = {
                "status": 0,
                "body": {
                    "sessionid": sid,
                    "syp": syp_obj,
                    "ctp": _compute_ctp(),
                    "ind": {
                        "lg": "en_US",
                        "stp": DEBUG_STREAMS_STP if hw.get("debug_streams", False) else 0,
                        "tmp": 0,
                        "mm": not bool(hw.get("microphone_snoring", True)),
                        "ps": bool(hw.get("sensitive_presence", False)),
                        "apnea": bool(hw.get("apnea_detection", True)),
                        "highfreqsync": bool(hw.get("high_frequency_sync", True)),
                    },
                    "sp": {
                        "accountids": [dev.user_id],
                        "users": [
                            {
                                "id": dev.user_id,
                                "fn": dev.user_name[:16],
                                "ht": 1.75,
                                "sx": 0,
                                "wt": 75.0,
                            }
                        ],
                    },
                },
            }
            _LOGGER.info(
                "Session opened mac=%s fw=%s user_id=%s latency_ms=%.2f tls=%s",
                dev.mac,
                dev.firmware_version,
                dev.user_id,
                dev.last_sync_latency_ms,
                "yes" if dev.last_secure else "no",
            )
            self._notify_update(dev.mac)
            self._schedule_save()
            return _json_keepalive_response(
                resp,
                extra_headers=self._cmd_headers(dev, request, include_live_config=True),
            )

        if action == "delete":
            sid = params.get("sessionid", "").strip()
            mac = self._sessions.get(sid)
            dev = self.devices.get(mac) if mac else self._session_owner(sid)
            if dev is not None:
                # Only an id the hub issued is recorded as ended; nobody can fill the list with guesses.
                self._revoke_session(sid)
                self._touch_device(dev, request, t0)
                self._notify_update(dev.mac)
                self._schedule_save()
            return _json_keepalive_response(
                {"status": 0, "body": {}},
                extra_headers=self._cmd_headers(dev, request),
            )

        return _json_keepalive_response({"status": 0, "body": {}})

    async def _handle_event(self, request: web.Request) -> web.Response:
        t0 = time.monotonic()
        params = await self._merged_params(request)
        dev = self._resolve_device_by_session(params, request, expected_model=MODEL_WSM02)
        if dev is None:
            return _json_keepalive_response({"status": 2555})

        ev_model = _opt_int(params.get("model"))
        if ev_model is not None and ev_model > 0:
            dev.model = ev_model
        ev_type = _opt_int(params.get("type"))
        epoch = clamp_event_epoch(_opt_int(params.get("epoch")) or int(time.time()))
        evidence: dict[str, Any] = {}
        if ev_type is not None:
            if ev_type in (EVENT_ASLEEP, EVENT_AWAKE):
                evidence = parse_sleep_push_evidence(params.get("data"))
            if ev_type in (EVENT_IN_BED, EVENT_OUT_OF_BED, EVENT_LIGHT):
                self._note_side(dev, ev_type, epoch)
            if ev_type == EVENT_OUT_OF_BED:
                self.request_detail(dev.mac, DETAIL_AFTER_EXIT_S, after_stay=True)
            self._tick_sleep(dev)
            dev.engine.ingest_event(ev_type, epoch, evidence.get("still_awake_pct"))
            self._tick_sleep(dev)
            self.bed_calibration.after_upload(dev.mac)
            if ev_type in (EVENT_ASLEEP, EVENT_AWAKE):
                if evidence:
                    dev.sleep_push_evidence.append(
                        {
                            "event": "asleep" if ev_type == EVENT_ASLEEP else "awake",
                            "epoch": epoch,
                            **evidence,
                        }
                    )
                    del dev.sleep_push_evidence[:-SLEEP_PUSH_EVIDENCE_KEEP]
        ev_label = {
            EVENT_IN_BED: "in_bed",
            EVENT_OUT_OF_BED: "out_of_bed",
            EVENT_ASLEEP: "asleep",
            EVENT_AWAKE: "awake",
            EVENT_LIGHT: "little_weight",
        }.get(ev_type, "telemetry")
        self._touch_device(dev, request, t0)
        _LOGGER.info(
            "Event ingested mac=%s type=%s (%s) epoch=%s in_bed=%s latency_ms=%.2f%s",
            dev.mac,
            ev_type,
            ev_label,
            epoch,
            dev.engine.in_bed,
            dev.last_sync_latency_ms,
            f" evidence={evidence}" if evidence else "",
        )
        self._notify_device_and_partner(dev.mac)
        self._schedule_save()
        nudge = self._session_nudge_status(dev)
        headers = self._cmd_headers(dev, request) or {}
        if ev_type == EVENT_LIGHT and getattr(request, "secure", False) and self._other_side_occupied(dev, epoch):
            headers.setdefault("X-Yow-Cmd", "beside")  # in this reply or never
        return _json_keepalive_response(
            {"status": nudge} if nudge else {"status": 0, "body": {}},
            extra_headers=headers or None,
        )

    async def _run_blocking(self, fn: Callable[..., Any], *args: Any) -> Any:
        if self.hass is not None:
            return await self.hass.async_add_executor_job(fn, *args)
        return await asyncio.to_thread(fn, *args)

    async def async_query_debug_streams(
        self,
        mac: str,
        start_ts: int | None = None,
        end_ts: int | None = None,
        section: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Stored debug-stream rows plus per-section stats for one mat."""
        if self._debug_store is None:
            return {}
        return await self._run_blocking(
            self._debug_store.query_sync, mac, start_ts, end_ts, section, limit
        )

    @staticmethod
    def _is_binary_upload(request: web.Request) -> bool:
        return (
            request.query.get("format", "").lower() == "bin"
            or request.content_type == "application/x-binary"
        )

    async def _handle_binary_upload(self, request: web.Request, t0: float) -> web.Response:
        """`/maint` with `format=bin`: firmware debug upload. Always acknowledged with status 0.

        A non-zero status makes the mat resend the same ~150 KB window at every sync, so a
        failed parse, a disabled setting or a non-debug type (3/5/7) never changes the answer.
        Only an unknown session is refused, like every other endpoint. The body is never
        passed to the sleep-CSV parser. The small types 3, 5 and 7 (5 usually follows a restart) are
        kept as files, unparsed, so a crash leaves something to look at.
        """
        params = dict(request.query)
        sid = request.headers.get("Session-Id", "").strip()
        if sid:
            params["sessionid"] = sid
        dev = self._resolve_device_by_session(params, request)
        if dev is None:
            if request.query.get("type") == "9":
                # A clip or an outcome report (YWFS, YRKS) the mat will have to send again.
                _LOGGER.info("Binary upload type=9 refused: unknown session")
            return _json_keepalive_response({"status": 2555})

        mtype = _opt_int(request.query.get("type"))
        body = await request.read()
        if mtype == 9 and body[:4] == CLIP_MAGIC:
            await self._handle_clip_upload(dev, body)
        elif mtype == 9 and body[:4] == REKEY_REPORT_MAGIC:
            if getattr(request, "secure", False):
                self.rekey.handle_report(dev, body)
            else:
                _LOGGER.warning("Re-key report from mat=%s ignored: it did not arrive over TLS", dev.mac)
        elif mtype == 9 and body[:4] == WIFI_REPORT_MAGIC:
            if getattr(request, "secure", False):
                self.wifi_remote.handle_report(dev, body)
            else:
                _LOGGER.warning("Wi-Fi report from mat=%s ignored: it did not arrive over TLS", dev.mac)
        elif (
            mtype == 4
            and dev.hardware_settings.get("debug_streams", False)
            and self._debug_store is not None
        ):
            lock = self._debug_locks.setdefault(dev.mac, asyncio.Lock())
            try:
                async with lock:
                    summary = await self._run_blocking(
                        self._debug_store.ingest_sync, dev.mac, body, int(time.time())
                    )
            except Exception:  # noqa: BLE001 - the mat must still get status 0
                _LOGGER.warning(
                    "Debug streams upload mac=%s bytes=%d could not be stored",
                    dev.mac,
                    len(body),
                    exc_info=True,
                )
            else:
                self._detail_arrived(dev, summary["rows"])
                if "night_rows" in summary:
                    self._apply_debug_rows(dev.mac, summary["night_rows"])
                issues = summary["issues"] or ([] if summary["rows"] else ["no rows found"])
                if issues:
                    _LOGGER.warning(
                        "Debug streams upload mac=%s bytes=%d rows=%d problems: %s",
                        dev.mac,
                        len(body),
                        summary["rows"],
                        "; ".join(issues[:8]),
                    )
                else:
                    _LOGGER.info(
                        "Debug streams stored mac=%s bytes=%d rows=%d",
                        dev.mac,
                        len(body),
                        summary["rows"],
                    )
        elif await self._keep_mat_report(dev, mtype, body):
            _LOGGER.warning(
                "Debug upload kept mac=%s type=%s bytes=%d (type 5 follows a restart of the mat, but can also come without one)",
                dev.mac,
                mtype,
                len(body),
            )
        else:
            _LOGGER.info(
                "Debug upload acknowledged and dropped mac=%s type=%s bytes=%d (debug_streams=%s)",
                dev.mac,
                mtype,
                len(body),
                dev.hardware_settings.get("debug_streams", False),
            )
        self._touch_device(dev, request, t0)
        return _json_keepalive_response(
            {"status": 0, "body": {}},
            extra_headers=self._cmd_headers(dev, request),
        )

    async def _handle_maint(self, request: web.Request) -> web.Response:
        t0 = time.monotonic()
        if self._is_binary_upload(request):
            return await self._handle_binary_upload(request, t0)
        params = await self._merged_params(request)
        dev = self._resolve_device_by_session(params, request)
        if dev is None:
            return _json_keepalive_response({"status": 2555})

        mtype = _opt_int(params.get("type"))
        data_str = params.get("data", "")
        rows = 0
        if mtype == 4 and data_str:
            rows = dev.engine.ingest_maint_csv(data_str)
            if not dev.hardware_settings.get("debug_streams", False):
                self._detail_arrived(dev, rows)  # with detailed night data on, those come right after and end it
        elif mtype == 1 and data_str:
            dev.engine.ingest_maint_summary(data_str)
        self._tick_sleep(dev)
        if rows:
            self.bed_calibration.after_upload(dev.mac)
        self._touch_device(dev, request, t0)
        _LOGGER.info(
            "Maint ingested mac=%s type=%s rows=%d in_bed=%s",
            dev.mac,
            mtype,
            rows,
            dev.engine.in_bed,
        )
        self._notify_device_and_partner(dev.mac)
        self._schedule_save()
        nudge = self._session_nudge_status(dev)
        return _json_keepalive_response(
            {"status": nudge} if nudge else {"status": 0, "body": {}},
            extra_headers=self._cmd_headers(dev, request),
        )

    async def _handle_activity(self, request: web.Request) -> web.Response:
        t0 = time.monotonic()
        params = await self._merged_params(request)
        dev = self._resolve_device_by_session(params, request)
        if dev is None:
            return _json_keepalive_response({"status": 2555})

        act_model = _opt_int(params.get("model"))
        if act_model is not None and act_model > 0:
            dev.model = act_model
        action = params.get("action", "store")
        aid = dev.engine.ingest_activity(action, params)
        self._refresh_partner_signal(dev)
        self.bed_calibration.after_upload(dev.mac)
        dev.active_activity_id = aid
        self._touch_device(dev, request, t0)
        _LOGGER.info(
            "Activity ingested mac=%s action=%s activity_id=%s in_bed=%s",
            dev.mac,
            action,
            aid,
            dev.engine.in_bed,
        )
        self._notify_device_and_partner(dev.mac)
        self._schedule_save()
        nudge = self._session_nudge_status(dev)
        return _json_keepalive_response(
            {"status": nudge} if nudge else {"status": 0, "body": {"id": aid}},
            extra_headers=self._cmd_headers(dev, request),
        )

    async def _handle_measure(self, request: web.Request) -> web.Response:
        t0 = time.monotonic()
        params = await self._merged_params(request)
        dev = self._resolve_device_by_session(params, request)
        if dev is None:
            return _json_keepalive_response({"status": 2555})

        action = params.get("action", "")
        if action == "storewamhf":
            raw_grps = params.get("measuregrps", "[]")
            if isinstance(raw_grps, str):
                try:
                    parsed_grps = json.loads(raw_grps)
                except ValueError:
                    parsed_grps = []
            else:
                parsed_grps = raw_grps
            if isinstance(parsed_grps, list):
                for grp in parsed_grps:
                    if isinstance(grp, dict):
                        grp_model = _opt_int(grp.get("model"))
                        if grp_model is not None and grp_model > 0:
                            dev.model = grp_model
                            break
            dev.engine.ingest_storewamhf(parsed_grps)
        elif action == "store":
            self._ingest_device_measures(dev, params)
        # Before anyone is told: rows can end one stay, and that decides how the other mat is read.
        self._refresh_partner_signal(dev)
        self.bed_calibration.after_upload(dev.mac)

        self._touch_device(dev, request, t0)
        self._notify_device_and_partner(dev.mac)
        self._schedule_save()
        nudge = self._session_nudge_status(dev)
        headers = self._cmd_headers(dev, request) or {}
        if action == "storewamhf" and not nudge and getattr(request, "secure", False):
            self._ask_for_detail(dev, headers)
        return _json_keepalive_response(
            {"status": nudge} if nudge else {"status": 0, "body": {}},
            extra_headers=headers or None,
        )

    def _ingest_device_measures(
        self, dev: OpenThingsDevice, params: dict[str, Any]
    ) -> None:
        raw = params.get("measuregrps") or params.get("measures")
        if isinstance(raw, str):
            try:
                groups = json.loads(raw)
            except ValueError:
                return
        elif isinstance(raw, list):
            groups = raw
        else:
            return

        if not isinstance(groups, list):
            return

        is_thermo = dev.model == MODEL_SCT01
        measure_map = THERMO_MEASURE_TYPES if is_thermo else SCALE_MEASURE_TYPES
        state_dict = dev.thermo_state if is_thermo else dev.scale_state
        ts_field = "last_measurement" if is_thermo else "last_weigh_in"

        # A device that was offline uploads its backlog in any order, and a bare check-in
        # carries no measurements: apply groups oldest first, and let every value (and the
        # "last measurement" time) only move forward in time.
        now = int(time.time())
        parsed: list[tuple[int, dict[str, float]]] = []
        for grp in groups:
            if not isinstance(grp, dict):
                continue
            measures = grp.get("measures") or []
            if not isinstance(measures, list):
                continue
            values: dict[str, float] = {}
            for item in measures:
                if not isinstance(item, dict):
                    continue
                mtype = _opt_int(item.get("type"))
                val = _opt_float(item.get("value"))
                unit = _opt_int(item.get("unit")) or 0
                if mtype is None or val is None:
                    continue
                mapping = measure_map.get(mtype)
                if mapping is None:
                    continue
                field_name, scale = mapping
                values[field_name] = round(val * (10.0**unit) * scale, 3)
            if values:
                parsed.append((_opt_int(grp.get("date")) or now, values))

        measured_at = state_dict.setdefault("measured_at", {})
        for ts, values in sorted(parsed, key=lambda g: g[0]):
            for field_name, scaled in values.items():
                if ts >= int(measured_at.get(field_name, 0)):
                    state_dict[field_name] = scaled
                    measured_at[field_name] = ts
            if ts >= int(state_dict.get(ts_field) or 0):
                state_dict[ts_field] = ts

    async def _handle_device(self, request: web.Request) -> web.Response:
        params = await self._merged_params(request)
        if params.get("action") == "getgatewayinfo":
            return _json_keepalive_response({"status": 0, "body": {"devices": []}})
        return _json_keepalive_response({"status": 0, "body": {}})

    async def _handle_association(self, _request: web.Request) -> web.Response:
        return _json_keepalive_response({"status": 0, "body": {"associations": []}})

    async def _handle_firmware_download(self, request: web.Request) -> web.Response:
        token = request.match_info.get("token", "").strip().lower()
        if len(token) != 16 or any(c not in "0123456789abcdef" for c in token):
            return web.Response(status=404, text="Not found")
        mac = self._wifi_ota_by_token.get(token)
        staged = self._wifi_ota.get(mac) if mac else None
        if staged is None or not mac:
            return web.Response(status=404, text="Not found")
        if self._wifi_ota_is_expired(staged):
            self._expire_wifi_ota(mac, staged)
            self._notify_update(mac)
            return web.Response(status=404, text="Not found")
        if int(staged.get("bytes_served") or 0) == 0 and self._wifi_ota_held(mac, staged):
            # Offered, but someone got into the bed (or was calibrated) since: nothing is written. A
            # transfer that has begun is always finished. The offer is handed back for the next check-in.
            staged["offers"] = max(0, int(staged.get("offers") or 0) - 1)
            staged["close_nudges"] = min(int(staged.get("close_nudges") or 0), staged["offers"])
            staged["held"] = True
            _LOGGER.info("Refused Wi-Fi OTA download mac=%s: bed occupied or calibration limits set", mac)
            return web.Response(status=503, headers={"Retry-After": "120"}, text="Bed occupied")

        image: bytes = staged["image"]
        total = len(image)
        base_headers = {
            "Accept-Ranges": "bytes",
            "Content-Type": "application/octet-stream",
            "Connection": "keep-alive",
            "X-Content-Type-Options": "nosniff",
        }
        if request.method == "HEAD":
            return web.Response(
                status=200,
                headers={**base_headers, "Content-Length": str(total)},
            )

        range_hdr = request.headers.get("Range", "").strip()
        if range_hdr:
            if not range_hdr.lower().startswith("bytes="):
                return web.Response(
                    status=416,
                    headers={"Content-Range": f"bytes */{total}"},
                )
            spec = range_hdr[6:].split(",", 1)[0].strip()
            if "-" not in spec:
                return web.Response(
                    status=416,
                    headers={"Content-Range": f"bytes */{total}"},
                )
            start_s, end_s = spec.split("-", 1)
            try:
                if not start_s:
                    raise ValueError("suffix range unsupported")
                start = int(start_s)
                end = (total - 1) if not end_s else min(int(end_s), total - 1)
            except ValueError:
                return web.Response(
                    status=416,
                    headers={"Content-Range": f"bytes */{total}"},
                )
            if start < 0 or start >= total or end < start:
                return web.Response(
                    status=416,
                    headers={"Content-Range": f"bytes */{total}"},
                )
            chunk = image[start : end + 1]
            staged["bytes_served"] = int(staged.get("bytes_served", 0)) + len(chunk)
            staged["last_served_mono"] = time.monotonic()
            if end + 1 >= total:
                staged["completed"] = True
                _LOGGER.info(
                    "Wi-Fi OTA transfer finished mac=%s id=%s total=%d",
                    mac,
                    token[:4],
                    total,
                )
            return web.Response(
                status=206,
                body=chunk,
                headers={
                    **base_headers,
                    "Content-Range": f"bytes {start}-{end}/{total}",
                    "Content-Length": str(len(chunk)),
                },
            )

        staged["bytes_served"] = int(staged.get("bytes_served", 0)) + total
        staged["last_served_mono"] = time.monotonic()
        staged["completed"] = True
        _LOGGER.info(
            "Wi-Fi OTA transfer finished mac=%s id=%s total=%d",
            mac,
            token[:4],
            total,
        )
        return web.Response(
            status=200,
            body=image,
            headers={**base_headers, "Content-Length": str(total)},
        )
