"""In-process TLS 1.3 and HTTP Keep-Alive ingestion hub for OpenThings."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import ssl
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from aiohttp import web

from .certs import ensure_tls_certificates
from .const import (
    BED_SIDE_LEFT,
    BED_SIDE_RIGHT,
    BED_SIDE_SINGLE,
    CONF_BED_ID,
    CONF_BED_NAME,
    CONF_BED_SIDE,
    CONF_PERSON_ENTITY_ID,
    DEFAULT_ENABLE_HTTP,
    DEFAULT_HTTP_PORT,
    DEFAULT_TLS_PORT,
    DOMAIN,
    EVENT_IN_BED,
    EVENT_OUT_OF_BED,
    LEGACY_STORAGE_KEYS,
    MODEL_SCT01,
    MODEL_WBS05,
    MODEL_WSM02,
    NONCE_HISTORY_LIMIT,
    SCALE_MEASURE_TYPES,
    SIGNAL_DEVICE_NEW,
    SIGNAL_DEVICE_UPDATE,
    STORAGE_KEY,
    THERMO_MEASURE_TYPES,
    VALID_BED_SIDES,
    normalize_mac,
    normalize_person_entity_id,
    slugify_bed_id,
)
from .sleep_engine import SleepEngine, _opt_float, _opt_int

try:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.dispatcher import async_dispatcher_send
    from homeassistant.helpers.storage import Store
except ImportError:  # pragma: no cover - allows standalone hub testing
    HomeAssistant = Any  # type: ignore[assignment,misc]
    async_dispatcher_send = None  # type: ignore[assignment]
    Store = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1
WIFI_OTA_TTL_S = 7200
MAX_HTTP_BODY_BYTES = 2 * 1024 * 1024
DEFAULT_HW_SETTINGS: dict[str, bool] = {
    "microphone_snoring": True,
    "sensitive_presence": False,
    "apnea_detection": True,
    "high_frequency_sync": True,
}


def _clean_bed_side(raw: Any) -> str:
    val = str(raw or BED_SIDE_SINGLE).strip().lower()
    return val if val in VALID_BED_SIDES else BED_SIDE_SINGLE


@dataclass
class OpenThingsDevice:
    """Registered physical Withings device and its live local state."""

    mac: str
    name: str
    model: int = MODEL_WSM02
    secret: str = ""
    kl_secret: str = ""
    ble_mac: str = ""
    user_id: int = 1
    user_name: str = "User"
    person_entity_id: str = ""
    bed_id: str = ""
    bed_name: str = ""
    bed_side: str = BED_SIDE_SINGLE
    hardware_settings: dict[str, bool] = field(
        default_factory=lambda: dict(DEFAULT_HW_SETTINGS)
    )
    engine: SleepEngine = field(default_factory=SleepEngine)
    scale_state: dict[str, Any] = field(default_factory=dict)
    thermo_state: dict[str, Any] = field(default_factory=dict)
    last_seen: float = 0.0
    last_ip: str = ""
    last_sync_latency_ms: float = 0.0
    firmware_version: int | None = None
    bootloader_version: int | None = None
    mfg_id: str = ""
    session_count: int = 0
    active_activity_id: int | None = None

    def to_storage_dict(self) -> dict[str, Any]:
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
            "engine": self.engine.to_storage_dict(),
            "scale_state": dict(self.scale_state),
            "thermo_state": dict(self.thermo_state),
            "last_seen": self.last_seen,
            "last_ip": self.last_ip,
            "last_sync_latency_ms": self.last_sync_latency_ms,
            "firmware_version": self.firmware_version,
            "bootloader_version": self.bootloader_version,
            "mfg_id": self.mfg_id,
            "session_count": self.session_count,
            "active_activity_id": self.active_activity_id,
        }


def _compute_ctp() -> dict[str, int]:
    now = datetime.now().astimezone()
    offset = now.utcoffset() or timedelta(0)
    dst_delta = now.dst() or timedelta(0)
    goff = int(offset.total_seconds())
    dst = 1 if dst_delta.total_seconds() > 0 else 0
    ngoff = goff - int(dst_delta.total_seconds()) + (0 if dst else 3600)
    return {"goff": goff, "dst": dst, "ngoff": ngoff}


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


class OpenThingsHub:
    """In-process TLS 1.3 and HTTP ingestion hub for Withings hardware."""

    def __init__(
        self,
        hass: HomeAssistant | None,
        *,
        lan_host: str = "127.0.0.1",
        tls_port: int = DEFAULT_TLS_PORT,
        http_port: int = DEFAULT_HTTP_PORT,
        enable_http: bool = DEFAULT_ENABLE_HTTP,
        certs_dir: Path | None = None,
        device_configs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.hass = hass
        self.lan_host = lan_host.strip() or "127.0.0.1"
        self.tls_port = int(tls_port)
        self.http_port = int(http_port)
        self.enable_http = bool(enable_http)
        if certs_dir is not None:
            self.certs_dir = certs_dir
        elif hass is not None:
            self.certs_dir = Path(hass.config.path(f".storage/{DOMAIN}_certs"))
        else:
            self.certs_dir = Path("/tmp/openthings_certs")

        self.devices: dict[str, OpenThingsDevice] = {}
        self._nonces: deque[str] = deque(maxlen=NONCE_HISTORY_LIMIT)
        self._sessions: dict[str, str] = {}
        self._pending_cmds: dict[str, str] = {}
        self._wifi_ota: dict[str, dict[str, Any]] = {}
        self._wifi_ota_by_token: dict[str, str] = {}
        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None
        self._tls_site: web.TCPSite | None = None
        self._http_site: web.TCPSite | None = None
        self._storage_loaded: bool = False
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

    def _notify_new(self, mac: str) -> None:
        if self.hass is not None and async_dispatcher_send is not None:
            async_dispatcher_send(self.hass, SIGNAL_DEVICE_NEW, mac)

    def _notify_update(self, mac: str) -> None:
        if self.hass is not None and async_dispatcher_send is not None:
            async_dispatcher_send(self.hass, f"{SIGNAL_DEVICE_UPDATE}_{mac}")

    def queue_device_command(self, mac: str, cmd: str) -> None:
        """Queue a one-shot remote command delivered via X-Yow-Cmd on next sync."""
        if cmd not in ("reboot", "ble"):
            raise ValueError(f"Unsupported remote device command: {cmd}")
        norm = normalize_mac(mac)
        self._pending_cmds[norm] = cmd
        _LOGGER.info("Queued remote command mac=%s cmd=%s", norm, cmd)

    def get_pending_command(self, mac: str) -> str | None:
        """Return any pending one-shot X-Yow-Cmd for mac."""
        return self._pending_cmds.get(normalize_mac(mac))

    def stage_wifi_ota(
        self,
        mac: str,
        image: bytes,
        *,
        expected_sha256: str = "",
        transport: str = "https",
    ) -> dict[str, Any]:
        """Stage a validated firmware image for next-sync Wi-Fi chunked OTA."""
        norm = normalize_mac(mac)
        if norm not in self.devices:
            raise ValueError(f"Unknown device MAC: {mac}")
        if len(image) < 0x100 or (image[:4] != b"WSM2" and len(image) <= 0x1000):
            raise ValueError("Invalid firmware image header or size")
        target_version = int.from_bytes(image[8:12], "little")
        sha256 = hashlib.sha256(image).hexdigest()
        exp = expected_sha256.strip().lower()
        if exp and not hmac.compare_digest(sha256, exp):
            raise ValueError(f"Firmware SHA-256 mismatch: expected {exp}, got {sha256}")
        sha1 = hashlib.sha1(image).hexdigest()  # noqa: S324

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
            "bytes_served": 0,
            "completed": False,
            "staged_at": time.time(),
        }
        self._wifi_ota[norm] = entry
        self._wifi_ota_by_token[token] = norm
        _LOGGER.info(
            "Staged Wi-Fi OTA mac=%s target_fw=%s size=%d token=%s url=%s",
            norm,
            target_version,
            len(image),
            token,
            url,
        )
        return {k: v for k, v in entry.items() if k != "image"}

    def clear_wifi_ota(self, mac: str) -> bool:
        """Clear any staged Wi-Fi OTA payload for mac."""
        norm = normalize_mac(mac)
        staged = self._wifi_ota.pop(norm, None)
        if staged is None:
            return False
        self._wifi_ota_by_token.pop(staged["token"], None)
        return True

    def get_wifi_ota_status(self, mac: str) -> dict[str, Any] | None:
        """Return metadata for any currently staged Wi-Fi OTA payload."""
        staged = self._wifi_ota.get(normalize_mac(mac))
        if staged is None:
            return None
        return {k: v for k, v in staged.items() if k != "image"}

    def _cmd_headers(self, dev: OpenThingsDevice | None) -> dict[str, str] | None:
        if dev is None:
            return None
        cmd = self._pending_cmds.pop(dev.mac, None)
        if not cmd:
            return None
        _LOGGER.info("Dispatched remote command mac=%s cmd=%s", dev.mac, cmd)
        return {"X-Yow-Cmd": cmd}

    def _schedule_save(self) -> None:
        if self._store is not None:
            self._store.async_delay_save(self._build_storage_payload, 30.0)

    def _build_storage_payload(self) -> dict[str, Any]:
        return {
            "devices": {
                mac: dev.to_storage_dict() for mac, dev in self.devices.items()
            },
            "sessions": dict(list(self._sessions.items())[-32:]),
        }

    async def async_load_storage(self) -> None:
        if self._store is None or self._storage_loaded:
            return
        self._storage_loaded = True
        data = await self._store.async_load()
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
            return

        saved_sessions = data.get("sessions")
        if isinstance(saved_sessions, dict):
            for sid, raw_mac in saved_sessions.items():
                mac = normalize_mac(raw_mac)
                if isinstance(sid, str) and sid and mac in self.devices:
                    self._sessions[sid] = mac

        saved_devices = data.get("devices")
        if not isinstance(saved_devices, dict):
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
            if isinstance(state.get("engine"), dict):
                dev.engine = SleepEngine.from_storage_dict(state["engine"])
            if isinstance(state.get("scale_state"), dict):
                dev.scale_state = dict(state["scale_state"])
            if isinstance(state.get("thermo_state"), dict):
                dev.thermo_state = dict(state["thermo_state"])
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
            dev.bootloader_version = _opt_int(state.get("bootloader_version"))
            if state.get("mfg_id"):
                dev.mfg_id = str(state["mfg_id"]).strip()
            saved_model = _opt_int(state.get("model"))
            if saved_model is not None and saved_model > 0:
                dev.model = saved_model
            dev.session_count = int(state.get("session_count", 0))
            dev.active_activity_id = _opt_int(state.get("active_activity_id"))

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
        dev.hardware_settings[key] = bool(value)
        self._notify_update(dev.mac)
        self._schedule_save()

    async def async_start(self) -> None:
        await self.async_load_storage()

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
        self._runner = web.AppRunner(app, access_log=None, keepalive_timeout=45.0)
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

        _LOGGER.info(
            "OpenThings hub listening on TLS 1.3 :%d%s (host=%s)",
            self.bound_tls_port,
            f" and HTTP :{self.bound_http_port}" if self.enable_http else "",
            self.lan_host,
        )

    async def async_stop(self) -> None:
        if self._store is not None:
            try:
                await self._store.async_save(self._build_storage_payload())
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Failed saving OpenThings storage on stop")
        if self._runner is not None:
            await self._runner.cleanup()
        self._runner = None
        self._tls_site = None
        self._http_site = None
        self._app = None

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

    def _verify_session_hash(
        self, dev: OpenThingsDevice, mac_raw: str, digest_hex: str
    ) -> bool:
        target = digest_hex.strip().lower()
        if not dev.secret or not target:
            return False
        mac_candidates = [dev.mac]
        if mac_raw and mac_raw not in mac_candidates:
            mac_candidates.append(mac_raw)
        if mac_raw.upper() not in mac_candidates:
            mac_candidates.append(mac_raw.upper())
        for nonce in reversed(self._nonces):
            for mac in mac_candidates:
                mat = f"{mac}:{dev.secret}:{nonce}".encode("utf-8")
                sha = hashlib.sha256(mat).hexdigest()
                md5 = hashlib.md5(mat).hexdigest()
                if hmac.compare_digest(sha, target) or hmac.compare_digest(md5, target):
                    return True
        return False

    def _resolve_device_by_session(
        self, params: dict[str, str], expected_model: int | None = None
    ) -> OpenThingsDevice | None:
        sid = params.get("sessionid", "").strip()
        mac = self._sessions.get(sid)
        if mac and mac in self.devices:
            return self.devices[mac]
        auth_mac = normalize_mac(params.get("auth") or params.get("mac") or "")
        if auth_mac in self.devices:
            return self.devices[auth_mac]
        uid = _opt_int(params.get("userid"))
        if uid is not None:
            matches = [
                d
                for d in self.devices.values()
                if d.user_id == uid and (expected_model is None or d.model == expected_model)
            ]
            if len(matches) == 1:
                if sid:
                    self._sessions[sid] = matches[0].mac
                return matches[0]
        if len(self.devices) == 1 and not sid:
            return next(iter(self.devices.values()))
        return None

    def _touch_device(self, dev: OpenThingsDevice, request: web.Request, t0: float) -> None:
        dev.last_seen = time.time()
        dev.last_ip = request.remote or ""
        dev.last_sync_latency_ms = round((time.monotonic() - t0) * 1000.0, 2)

    async def _handle_once(self, request: web.Request) -> web.Response:
        params = await self._merged_params(request)
        if params.get("action") == "probe":
            return _json_keepalive_response({"status": 0})
        nonce = secrets.token_hex(8)
        self._nonces.append(nonce)
        matches = [
            d
            for d in self.devices.values()
            if d.last_ip and d.last_ip == (request.remote or "")
        ]
        dev = matches[0] if len(matches) == 1 else None
        return _json_keepalive_response(
            {"status": 0, "body": {"once": nonce}},
            extra_headers=self._cmd_headers(dev),
        )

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

            if not self._verify_session_hash(dev, mac_raw, params.get("hash", "")):
                _LOGGER.warning("Rejected /session bad auth hash for %s", mac)
                return _json_keepalive_response({"status": 2555})

            # Keep sessionid <= 30 chars so WSM02's 31-byte buffer never truncates it.
            sid = secrets.token_hex(15)
            self._sessions[sid] = dev.mac
            if len(self._sessions) > 128:
                oldest = next(iter(self._sessions))
                self._sessions.pop(oldest, None)

            fw = _opt_int(params.get("currentfw"))
            if fw is not None:
                dev.firmware_version = fw
            if params.get("mfgid"):
                dev.mfg_id = str(params["mfgid"]).strip()
            sess_model = _opt_int(params.get("model"))
            if sess_model is not None and sess_model > 0:
                dev.model = sess_model
            dev.session_count += 1
            self._touch_device(dev, request, t0)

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
            elif staged is not None:
                if staged["offers"] < staged["max_offers"]:
                    staged["offers"] += 1
                    syp_obj["blc"] = staged["url"]
                    syp_obj["sha1"] = staged["sha1"]
                    _LOGGER.info(
                        "Offered Wi-Fi OTA mac=%s target_fw=%s offer=%d/%d url=%s",
                        dev.mac,
                        staged["target_version"],
                        staged["offers"],
                        staged["max_offers"],
                        staged["url"],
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
                        "stp": 0,
                        "tmp": 0,
                        "mm": not bool(hw.get("microphone_snoring", True)),
                        "ps": bool(hw.get("sensitive_presence", False)),
                        "apnea": bool(hw.get("apnea_detection", True)),
                        "highfreqsync": bool(hw.get("high_frequency_sync", True)),
                        "livezcr": True,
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
                "Session opened mac=%s fw=%s user_id=%s latency_ms=%.2f",
                dev.mac,
                dev.firmware_version,
                dev.user_id,
                dev.last_sync_latency_ms,
            )
            self._notify_update(dev.mac)
            self._schedule_save()
            return _json_keepalive_response(resp, extra_headers=self._cmd_headers(dev))

        if action == "delete":
            sid = params.get("sessionid", "").strip()
            mac = self._sessions.pop(sid, None)
            dev = None
            if mac and mac in self.devices:
                dev = self.devices[mac]
                self._touch_device(dev, request, t0)
                self._notify_update(dev.mac)
                self._schedule_save()
            return _json_keepalive_response(
                {"status": 0, "body": {}},
                extra_headers=self._cmd_headers(dev),
            )

        return _json_keepalive_response({"status": 0, "body": {}})

    async def _handle_event(self, request: web.Request) -> web.Response:
        t0 = time.monotonic()
        params = await self._merged_params(request)
        dev = self._resolve_device_by_session(params, expected_model=MODEL_WSM02)
        if dev is None:
            return _json_keepalive_response({"status": 2555})

        ev_model = _opt_int(params.get("model"))
        if ev_model is not None and ev_model > 0:
            dev.model = ev_model
        ev_type = _opt_int(params.get("type"))
        epoch = _opt_int(params.get("epoch")) or int(time.time())
        if ev_type is not None:
            dev.engine.ingest_event(ev_type, epoch)
        ev_label = (
            "in_bed"
            if ev_type == EVENT_IN_BED
            else ("out_of_bed" if ev_type == EVENT_OUT_OF_BED else "telemetry")
        )
        self._touch_device(dev, request, t0)
        _LOGGER.info(
            "Event ingested mac=%s type=%s (%s) epoch=%s in_bed=%s latency_ms=%.2f",
            dev.mac,
            ev_type,
            ev_label,
            epoch,
            dev.engine.in_bed,
            dev.last_sync_latency_ms,
        )
        self._notify_update(dev.mac)
        self._schedule_save()
        return _json_keepalive_response(
            {"status": 0, "body": {}},
            extra_headers=self._cmd_headers(dev),
        )

    async def _handle_maint(self, request: web.Request) -> web.Response:
        t0 = time.monotonic()
        params = await self._merged_params(request)
        dev = self._resolve_device_by_session(params)
        if dev is None:
            return _json_keepalive_response({"status": 2555})

        mtype = _opt_int(params.get("type"))
        data_str = params.get("data", "")
        rows = 0
        if mtype == 4 and data_str:
            rows = dev.engine.ingest_maint_csv(data_str)
        elif mtype == 1 and data_str:
            dev.engine.ingest_maint_summary(data_str)
        self._touch_device(dev, request, t0)
        _LOGGER.info(
            "Maint ingested mac=%s type=%s rows=%d in_bed=%s",
            dev.mac,
            mtype,
            rows,
            dev.engine.in_bed,
        )
        self._notify_update(dev.mac)
        self._schedule_save()
        return _json_keepalive_response(
            {"status": 0, "body": {}},
            extra_headers=self._cmd_headers(dev),
        )

    async def _handle_activity(self, request: web.Request) -> web.Response:
        t0 = time.monotonic()
        params = await self._merged_params(request)
        dev = self._resolve_device_by_session(params)
        if dev is None:
            return _json_keepalive_response({"status": 2555})

        act_model = _opt_int(params.get("model"))
        if act_model is not None and act_model > 0:
            dev.model = act_model
        action = params.get("action", "store")
        aid = dev.engine.ingest_activity(action, params)
        dev.active_activity_id = aid
        self._touch_device(dev, request, t0)
        _LOGGER.info(
            "Activity ingested mac=%s action=%s activity_id=%s in_bed=%s",
            dev.mac,
            action,
            aid,
            dev.engine.in_bed,
        )
        self._notify_update(dev.mac)
        self._schedule_save()
        return _json_keepalive_response(
            {"status": 0, "body": {"id": aid}},
            extra_headers=self._cmd_headers(dev),
        )

    async def _handle_measure(self, request: web.Request) -> web.Response:
        t0 = time.monotonic()
        params = await self._merged_params(request)
        dev = self._resolve_device_by_session(params)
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

        self._touch_device(dev, request, t0)
        self._notify_update(dev.mac)
        self._schedule_save()
        return _json_keepalive_response(
            {"status": 0, "body": {}},
            extra_headers=self._cmd_headers(dev),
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

        for grp in groups:
            if not isinstance(grp, dict):
                continue
            measures = grp.get("measures") or []
            if not isinstance(measures, list):
                continue
            ts = _opt_int(grp.get("date")) or int(time.time())
            state_dict[ts_field] = ts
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
                scaled = round(val * (10.0**unit) * scale, 3)
                state_dict[field_name] = scaled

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
        staged_at = float(staged.get("staged_at", 0.0))
        if staged_at > 0 and (time.time() - staged_at) > WIFI_OTA_TTL_S:
            _LOGGER.info("Expired stale Wi-Fi OTA payload for %s token=%s", mac, token)
            self.clear_wifi_ota(mac)
            return web.Response(status=404, text="Not found")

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
            if end + 1 >= total:
                staged["completed"] = True
                _LOGGER.info(
                    "Wi-Fi OTA transfer finished mac=%s token=%s total=%d",
                    mac,
                    token,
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
        staged["completed"] = True
        _LOGGER.info(
            "Wi-Fi OTA transfer finished mac=%s token=%s total=%d",
            mac,
            token,
            total,
        )
        return web.Response(
            status=200,
            body=image,
            headers={**base_headers, "Content-Length": str(total)},
        )
