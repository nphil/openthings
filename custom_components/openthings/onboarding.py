"""Guided Sleep Mat onboarding workflow manager for OpenThings."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import logging
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .ble_ota import (
    FIRST_CHECK_DEADLINE_S,
    FIRST_CHECK_WAIT_S,
    BleAdapterRefusedError,
    BleAuthRequiredError,
    BleBusyError,
    BleChannelNotFoundError,
    BleSetupTimeoutError,
    BleStepTimeoutError,
    async_flash_firmware,
    async_probe_for_onboarding,
    async_provision_v103_on_ble,
    bluez_error_name,
    derive_wifi_mac_from_ble,
    discover_ble_mats,
    is_bt_layer_error,
    is_bt_security_error,
    trail_note,
)
from .const import (
    BED_SIDE_LEFT,
    BED_SIDE_RIGHT,
    BED_SIDE_SINGLE,
    CONF_BED_ID,
    CONF_BED_NAME,
    CONF_BED_SIDE,
    CONF_BLE_MAC,
    CONF_DEVICES,
    CONF_KL_SECRET,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_PERSON_ENTITY_ID,
    CONF_SECRET,
    CONF_USER_ID,
    CONF_USER_NAME,
    DOMAIN,
    EVENT_ONBOARDING_UPDATE,
    FIRMWARE_DIR_NAME,
    MODEL_CODES,
    MODEL_LABELS,
    MODEL_WSM02,
    CUSTOM_FIRMWARE_LIMIT,
    TARGET_YOW_FIRMWARE_VERSION,
    find_registry_device,
    firmware_at_least,
    normalize_mac,
    normalize_person_entity_id,
    slugify_bed_id,
)
from .firmware_images import (
    RECOMMENDED_FIRMWARE,
    FirmwareBuildError,
    _read_if_matches,
    async_ensure_firmware,
    image_filename,
    load_recipe,
)
from .hub import validate_wsm02_container

_LOGGER = logging.getLogger(__name__)

FIRMWARE_FILE_PATTERN = re.compile(r"^wsm02_yow_(\d+)\.bin$")
CUSTOM_FIRMWARE_SUBDIR = "custom"  # an image the administrator uploaded; the folder above holds only builds OpenThings made
CUSTOM_FIRMWARE_MIN = 100
RELOAD_WAIT_S = 20.0  # longest wait for the integration to reload after the mat is saved
RELOAD_POLL_S = 0.2
PROBE_ABANDONED_WAIT_S = 10.0  # most an abandoned earlier first check is waited for before a new one
PROBE_ANSWER_GRACE_S = 8.0  # after the deadline, the check may take this long to hand back its own answer


def validate_custom_image(raw: bytes) -> int:
    """Check an administrator's own image and return its version.

    The same container check as staging an update (`validate_wsm02_container`: length, identity,
    header and section checksums), and the version must be an OpenThings number (100 to 999): the
    vendor's own image (6201) is never a custom build. Raises ValueError with a plain reason.
    """
    version = validate_wsm02_container(raw)
    if not firmware_at_least(version, CUSTOM_FIRMWARE_MIN):
        raise ValueError(
            f"Unsupported custom firmware version ({version}); OpenThings builds are numbered "
            f"{CUSTOM_FIRMWARE_MIN} to {CUSTOM_FIRMWARE_LIMIT - 1}"
        )
    return version


def is_custom_firmware_ready(current_fw: int | None, target_fw: int) -> bool:
    """Return True only when running custom YOW firmware (100..999) >= target_fw.

    Stock Withings firmware uses 4-digit build numbers (e.g. 6201), which are
    numerically >= 103 and must never skip flashing.
    """
    if current_fw is None:
        return False
    fw = int(current_fw)
    return int(target_fw) <= fw < CUSTOM_FIRMWARE_LIMIT


@dataclass(frozen=True)
class FirmwareArtifact:
    """Validated local firmware binary ready for BLE OTA."""

    path: str
    filename: str
    size: int
    version: int
    sha256: str


def _artifact_info(art: "FirmwareArtifact | None") -> dict[str, Any] | None:
    if art is None:
        return None
    return {"filename": art.filename, "version": art.version, "size": art.size, "sha256": art.sha256}


def _artifact(path: Path, raw: bytes, version: int) -> FirmwareArtifact:
    return FirmwareArtifact(
        path=str(path), filename=path.name, size=len(raw), version=version, sha256=hashlib.sha256(raw).hexdigest()
    )


def _scan_custom_firmware_sync(folder: Path) -> tuple[FirmwareArtifact | None, bytes | None]:
    """The administrator's uploaded image: the highest valid `wsm02_yow_<n>.bin` in the custom folder."""
    if not folder.is_dir():
        return None, None
    best: tuple[FirmwareArtifact, bytes] | None = None
    for path in folder.iterdir():
        if FIRMWARE_FILE_PATTERN.match(path.name) is None:
            continue
        try:
            raw = path.read_bytes()
            version = validate_custom_image(raw)
        except (OSError, ValueError):
            continue
        if best is None or version > best[0].version:
            best = (_artifact(path, raw, version), raw)
    return best if best is not None else (None, None)


def _recommended_cached_sync(folder: Path) -> tuple[FirmwareArtifact | None, bytes | None]:
    """The recommended build if it is already prepared (no download, no build)."""
    try:
        recipe = load_recipe(RECOMMENDED_FIRMWARE)
    except FirmwareBuildError:
        return None, None
    path = folder / image_filename(RECOMMENDED_FIRMWARE)
    raw = _read_if_matches(path, recipe["outputSha256"])
    if raw is None:
        return None, None
    return _artifact(path, raw, RECOMMENDED_FIRMWARE), raw


async def async_find_custom_firmware(
    hass: HomeAssistant, *, load_bytes: bool = False
) -> tuple[FirmwareArtifact | None, bytes | None]:
    """The image the administrator uploaded, if any (it is used only when chosen)."""
    folder = Path(hass.config.path(FIRMWARE_DIR_NAME)) / CUSTOM_FIRMWARE_SUBDIR
    art, data = await hass.async_add_executor_job(_scan_custom_firmware_sync, folder)
    return art, (data if load_bytes else None)


async def async_cached_recommended_firmware(
    hass: HomeAssistant, *, load_bytes: bool = False
) -> tuple[FirmwareArtifact | None, bytes | None]:
    """The recommended build when it is already on disk; never downloads."""
    art, data = await hass.async_add_executor_job(_recommended_cached_sync, Path(hass.config.path(FIRMWARE_DIR_NAME)))
    return art, (data if load_bytes else None)


async def async_find_local_firmware(
    hass: HomeAssistant,
    *,
    load_bytes: bool = False,
) -> tuple[FirmwareArtifact | None, bytes | None]:
    """The recommended build, prepared from the vendor's stock download when it is not on disk yet.

    Other images in the firmware folder (a build another update cached) are never picked here, and
    neither is an uploaded image: that one is used only when chosen (`async_find_custom_firmware`).
    May download (up to a minute): only call it when the image is needed. Returns (None, None)
    when the build cannot be prepared.
    """
    try:
        path, image = await async_ensure_firmware(hass)
    except FirmwareBuildError as exc:
        _LOGGER.warning("Recommended firmware could not be prepared: %s", exc)
        return None, None
    return _artifact(path, image, int.from_bytes(image[8:12], "little")), (image if load_bytes else None)


def _get_current_hub(hass: HomeAssistant):
    entries = list(hass.config_entries.async_entries(DOMAIN))
    for entry in entries:
        hub = getattr(entry, "runtime_data", None)
        if hub is not None:
            return hub, entry
    domain_data = hass.data.get(DOMAIN)
    if isinstance(domain_data, dict):
        for entry in entries:
            hub = domain_data.get(entry.entry_id)
            if hub is not None:
                return hub, entry
        for item in domain_data.values():
            if hasattr(item, "devices"):
                return item, entries[0] if entries else None
    return None, None


def _format_owner_host(hub: Any, transport: str) -> str:
    host = str(getattr(hub, "lan_host", "") or "").strip().lower()
    if not host:
        raise RuntimeError("Hub LAN host is not configured")
    if transport == "http" and not getattr(hub, "enable_http", True):
        raise RuntimeError("Plain HTTP is switched off in the OpenThings options; use the secure (HTTPS) setting")
    if ":" in host:
        return host
    if transport == "http":
        port = int(hub.bound_http_port)
        return host if port == 80 else f"{host}:{port}"
    port = int(hub.bound_tls_port)
    return host if port == 443 else f"{host}:{port}"


_ADAPTER_ADVICE = (
    "The tested way to reach the mat is an ESPHome Bluetooth proxy placed within a few metres of it: "
    "it does not depend on the Bluetooth adapter of this computer. If you want to keep using this "
    "adapter, put it on a USB 2 port with an extension cable, away from USB 3 devices, restart Bluetooth "
    "on the host and click Retry."
)


def _bluetooth_cause(exc: BaseException) -> BaseException | None:
    """The Bluetooth-layer error behind `exc` (itself or an explicit `raise ... from` cause), if any."""
    seen = 0
    current: BaseException | None = exc
    while current is not None and seen < 6:
        # "Device was not found" is the mat being out of range, answered with the not-seen advice.
        if is_bt_layer_error(current) and "NotFound" not in type(current).__name__:
            return current
        current = current.__cause__
        seen += 1
    return None


def _classify_bluetooth_error(err: BaseException, stage: str) -> tuple[str, str, str]:
    """Answer for an error from the Bluetooth stack: judged by its type before any words in its text."""
    where = stage or "setup"
    if isinstance(err, BleSetupTimeoutError):
        return (
            "ble_stalled",
            f"The Bluetooth check ran for {err.seconds:.0f} s without finishing. It stopped at: {err.last_step}.",
            "The mat was seen, but the Bluetooth adapter stopped answering partway. " + _ADAPTER_ADVICE
            + " If it repeats, use Copy report for GitHub: it lists every step with its time.",
        )
    if isinstance(err, BleStepTimeoutError):
        if err.pairing_blocked:
            return (
                "ble_pairing_off",
                f"{err.step} got no answer: Home Assistant could not switch on Bluetooth pairing, which the mat needs.",
                "The mat only answers over a paired link, and pairing through this computer's adapter needs a "
                "pairing agent, which OpenThings could not register with BlueZ "
                f"({err.pairing_blocked[:120]}). Check that Home Assistant can reach the host's D-Bus system "
                "bus and may register a Bluetooth agent there (the official container can), restart Home "
                "Assistant and click Retry. An ESPHome Bluetooth proxy near the mat works without any of this.",
            )
        return (
            "ble_stalled",
            f"{err.step} got no answer from the Bluetooth adapter.",
            "The mat is in range, but the adapter did not finish this step. " + _ADAPTER_ADVICE
            + " If it repeats, use Copy report for GitHub: it lists every step with its time.",
        )
    if isinstance(err, BleAdapterRefusedError) or is_bt_security_error(err):
        name = bluez_error_name(err)
        return (
            "ble_adapter_refused",
            f"The Bluetooth adapter refused the secure connection to the mat during {where}"
            + (f" ({name})." if name else "."),
            "This is not a problem with the mat or with its key, and resetting the mat will not help. "
            "A plain USB adapter may not support the pairing this mat asks for. " + _ADAPTER_ADVICE,
        )
    detail = str(err).strip() or type(err).__name__
    return (
        "ble_adapter_error",
        f"The Bluetooth adapter reported an error during {where}: {detail[:240]}",
        "The mat could not be reached through the adapter. " + _ADAPTER_ADVICE
        + " If it repeats, use Copy report for GitHub.",
    )


def classify_onboarding_error(exc: BaseException, stage: str = "") -> tuple[str, str, str]:
    """Classify a setup failure into (code, message, what to do next).

    The cause decides, checked from the most specific to the most general: an error
    type where there is one, otherwise words that only that cause produces.
    """
    if isinstance(exc, asyncio.CancelledError):
        return (
            "cancelled",
            "Setup was cancelled.",
            "Click Start Setup when you are ready to try again.",
        )
    if isinstance(exc, BleAuthRequiredError):
        return (
            "auth_required",
            "This mat is still paired with a Withings account.",
            "Easiest: hold the reset pinhole on the side of the mat for 5 seconds until its light blinks, then try again. "
            "To keep the Withings pairing instead, paste the mat's account key (kl_secret).",
        )
    if isinstance(exc, BleChannelNotFoundError):
        return (
            "ble_channel_missing",
            "This mat does not offer a Bluetooth setup channel that OpenThings knows.",
            "This looks like a hardware version OpenThings does not know yet. Resetting the mat will not help. "
            "Use Copy report for GitHub and open an issue, so support for it can be added.",
        )

    if isinstance(exc, BleBusyError):
        return (
            "ble_busy",
            "An earlier Bluetooth task on this mat is still running.",
            "Wait a minute and click Retry. If it keeps happening, close this wizard, wait for the earlier check to stop "
            "(it gives up by itself within two minutes) and open it again.",
        )
    bt_err = _bluetooth_cause(exc)
    if bt_err is not None:
        return _classify_bluetooth_error(bt_err, stage)

    msg = str(exc)
    low = msg.lower()
    if "does not accept writes" in low:
        return (
            "ble_channel_unwritable",
            "The mat offered a Bluetooth setup channel that cannot be written to.",
            "Resetting the mat will not help. Use Copy report for GitHub: it lists the Bluetooth services the mat offered.",
        )
    if "password" in low or "auth_err" in low or "assoc_fail" in low or "wifi" in low or "wi-fi error" in low:
        return (
            "wifi_failed",
            f"The mat could not join the Wi-Fi network: {msg}",
            "Check the network name and password; the mat only uses 2.4 GHz Wi-Fi. "
            "What is already installed on the mat is kept, so correct the Wi-Fi details and click Retry.",
        )
    if "ssid" in low or "no_ap" in low:
        return (
            "ap_not_found",
            f"The mat cannot see that Wi-Fi network: {msg}",
            "Sleep mats only use 2.4 GHz Wi-Fi. Pick a network from the scanned list, or move the mat closer to the access point.",
        )
    if any(word in low for word in ("mutual auth", "challenge", "unauthorized", "authentication", "noauth")):
        return (
            "auth_rejected",
            f"The mat did not accept the account key: {msg}",
            "Check that the key (kl_secret) belongs to this mat, or hold the reset pinhole for 5 seconds and set the mat up as new.",
        )
    if isinstance(exc, FirmwareBuildError) or "firmware" in low or "wsm02_yow" in low or "sha-256" in low:
        return (
            "firmware_missing",
            msg,
            "Home Assistant prepares the firmware itself and needs internet access once to download the original image. "
            "Check the connection and click Retry. The Troubleshooting guide explains how to do it without internet.",
        )
    if "bootloader" in low:
        return (
            "bootloader_unsupported",
            msg,
            "Only Withings Sleep mats (WSM02 with bootloader 6) can be flashed over Bluetooth here.",
        )
    if isinstance(exc, TimeoutError) or any(
        word in low for word in ("timeout", "timed out", "disconnect", "not seen", "not found", "ble", "bluetooth")
    ):
        return (
            "ble_timeout",
            f"The Bluetooth connection did not hold during {stage or 'setup'}: {msg or 'no answer from the mat'}",
            "Keep the mat powered and within a few metres of a Home Assistant Bluetooth adapter or proxy, then click Retry.",
        )
    return (
        "unexpected_error",
        msg or "Setup stopped on an unexpected error.",
        "Click Retry. If it happens again, use Copy report for GitHub and open an issue.",
    )


def _initial_checks() -> dict[str, dict[str, str]]:
    return {
        "firmware_file": {"status": "pending", "detail": "Waiting"},
        "ble_reachable": {"status": "pending", "detail": "Waiting"},
        "auth_ready": {"status": "pending", "detail": "Waiting"},
        "firmware_ready": {"status": "pending", "detail": "Waiting"},
        "wifi_provisioned": {"status": "pending", "detail": "Waiting"},
        "hub_registered": {"status": "pending", "detail": "Waiting"},
        "first_sync": {"status": "pending", "detail": "Waiting"},
    }


@dataclass
class OnboardingSession:
    """Mutable per-mat onboarding workflow state (secrets excluded from UI serialization)."""

    ble_address: str
    wifi_mac: str = ""
    name: str = ""
    secret: str = field(default="", repr=False)
    kl_secret: str = field(default="", repr=False)
    user_id: int = 1
    user_name: str = "User"
    person_entity_id: str = ""
    bed_mode: str = "separate"  # "shared" | "separate"
    bed_id: str = ""
    bed_name: str = ""
    bed_side: str = BED_SIDE_SINGLE
    partner_mac: str = ""
    area_id: str = ""
    ssid: str = ""
    password: str = field(default="", repr=False)
    preferred_source: str = ""
    owner_transport: str = "https"
    use_custom_firmware: bool = False  # the administrator's uploaded image, chosen in the wizard

    auth_mode: str = ""
    current_fw: int | None = None
    target_fw: int = TARGET_YOW_FIRMWARE_VERSION
    detected_model: int = MODEL_WSM02
    mfg_id: str = ""
    bootloader_version: int | None = None
    needs_flash: bool = True
    flash_completed: bool = False

    stage: str = "idle"
    status_label: str = "Ready"
    overall_pct: int = 0
    flash_pct: float = 0.0
    bytes_sent: int = 0
    bytes_total: int = 0
    packets: int = 0
    total_packets: int = 0

    checks: dict[str, dict[str, str]] = field(default_factory=_initial_checks)
    action_needed: dict[str, str] | None = None
    error_code: str = ""
    error: str = ""
    action_hint: str = ""
    warnings: list[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)

    # Runtime coordination primitives
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    resume_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    task: asyncio.Task[None] | None = field(default=None, repr=False)

    @property
    def running(self) -> bool:
        """Return True while the onboarding background task is still running."""
        return bool(self.task is not None and not self.task.done())

    def set_check(self, key: str, status: str, detail: str) -> None:
        self.checks[key] = {"status": status, "detail": detail}
        self.updated_at = time.time()

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize UI-safe progress and checks (strictly omitting all secrets/passwords)."""
        return {
            "ble_address": self.ble_address,
            "wifi_mac": self.wifi_mac,
            "name": self.name,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "person_entity_id": self.person_entity_id,
            "bed_mode": self.bed_mode,
            "bed_id": self.bed_id,
            "bed_name": self.bed_name,
            "bed_side": self.bed_side,
            "partner_mac": self.partner_mac,
            "area_id": self.area_id,
            "ssid": self.ssid,
            "preferred_source": self.preferred_source,
            "owner_transport": self.owner_transport,
            "auth_mode": self.auth_mode,
            "current_fw": self.current_fw,
            "target_fw": self.target_fw,
            "model": self.detected_model,
            "model_code": MODEL_CODES.get(self.detected_model, f"ID-{self.detected_model}"),
            "model_label": MODEL_LABELS.get(self.detected_model, f"Model {self.detected_model}"),
            "mfg_id": self.mfg_id,
            "bootloader_version": self.bootloader_version,
            "needs_flash": self.needs_flash,
            "flash_completed": self.flash_completed,
            "stage": self.stage,
            "status_label": self.status_label,
            "overall_pct": self.overall_pct,
            "flash_pct": self.flash_pct,
            "bytes_sent": self.bytes_sent,
            "bytes_total": self.bytes_total,
            "packets": self.packets,
            "total_packets": self.total_packets,
            "checks": {k: dict(v) for k, v in self.checks.items()},
            "action_needed": dict(self.action_needed) if self.action_needed else None,
            "error_code": self.error_code,
            "error": self.error,
            "action_hint": self.action_hint,
            "warnings": list(self.warnings),
            "running": self.running,
            "updated_at": round(self.updated_at, 2),
        }


class OpenThingsOnboardingManager:
    """Coordinates BLE discovery, preflight probes, OTA flashing, and HA registration."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.sessions: dict[str, OnboardingSession] = {}
        # Result of the newest pre-flight check per Bluetooth address, for the support report.
        self.last_probe: dict[str, dict[str, Any]] = {}
        # The first check that is running now, per Bluetooth address, so it can be cancelled.
        self._probe_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}

    def _emit_update(self, session: OnboardingSession) -> None:
        session.updated_at = time.time()
        self.hass.bus.async_fire(EVENT_ONBOARDING_UPDATE, session.to_public_dict())

    def get_session(self, ble_address: str) -> OnboardingSession | None:
        return self.sessions.get(ble_address.strip().upper())

    def list_sessions(self) -> list[dict[str, Any]]:
        return [s.to_public_dict() for s in self.sessions.values()]

    async def async_discover_candidates(
        self,
        *,
        include_all: bool = False,
    ) -> dict[str, Any]:
        """Discover nearby BLE sleep mats, firmware readiness, and existing beds."""
        hub, _entry = _get_current_hub(self.hass)
        scan = discover_ble_mats(
            self.hass,
            hub.devices if hub is not None else None,
            include_all=include_all,
        )
        discovered = scan.get("devices") or []
        # Nothing is downloaded here: the recommended build is only reported when it is already prepared.
        firmware, _ = await async_cached_recommended_firmware(self.hass)
        custom, _ = await async_find_custom_firmware(self.hass)

        configured_by_mac: dict[str, Any] = {}
        configured_by_ble: dict[str, Any] = {}
        beds: list[dict[str, Any]] = []
        if hub is not None:
            for dev in hub.devices.values():
                configured_by_mac[normalize_mac(dev.mac)] = dev
                if dev.ble_mac:
                    configured_by_ble[normalize_mac(dev.ble_mac)] = dev
            beds = hub.list_beds()

        candidates: list[dict[str, Any]] = []
        for item in discovered:
            ble_addr = str(item.get("address") or "").upper()
            derived_wifi = derive_wifi_mac_from_ble(ble_addr)
            existing = configured_by_ble.get(normalize_mac(ble_addr)) or configured_by_mac.get(
                normalize_mac(derived_wifi)
            )
            row = dict(item)
            row["ble_address"] = ble_addr
            row["derived_wifi_mac"] = derived_wifi
            row["already_configured"] = existing is not None
            if existing is not None:
                row["configured_name"] = existing.name
                row["configured_mac"] = existing.mac
                row["configured_fw"] = existing.firmware_version
                row["configured_bed_id"] = existing.bed_id
                row["configured_bed_name"] = existing.bed_name
                row["configured_bed_side"] = existing.bed_side
                row["configured_person_entity_id"] = existing.person_entity_id
            active = self.sessions.get(ble_addr)
            if active is not None:
                row["onboarding_stage"] = active.stage
            candidates.append(row)

        return {
            "candidates": candidates,
            "scanners": scan.get("proxies", []),
            "recommended_source": scan.get("recommended_source", ""),
            "beds": beds,
            "firmware_ready": firmware is not None,
            "recommended_version": RECOMMENDED_FIRMWARE,
            "http_enabled": bool(getattr(hub, "enable_http", True)),
            "firmware": _artifact_info(firmware),
            "custom_firmware": _artifact_info(custom),
            "hub_ready": hub is not None,
            "lan_host": hub.lan_host if hub is not None else "",
            "tls_port": hub.bound_tls_port if hub is not None else 8445,
            "http_port": hub.bound_http_port if hub is not None else 8085,
            "enable_http": hub.enable_http if hub is not None else True,
        }

    async def async_probe_candidate(
        self,
        ble_address: str,
        *,
        kl_secret: str = "",
        preferred_source: str = "",
        scan_wifi: bool = True,
    ) -> dict[str, Any]:
        """Connect over BLE for pre-flight verification (supports NOAUTH & kl_secret).

        The check runs as its own task, so `async_cancel_probe` (the wizard's Cancel button, or
        closing the wizard) can stop it and release the Bluetooth link at once.
        """
        addr = ble_address.strip().upper()
        # One absolute deadline from here: the wait for an abandoned check, the mat's lock, the
        # advertisement wait, connecting, the scan and the cleanup all come out of it.
        started = time.monotonic()
        deadline_at = started + FIRST_CHECK_DEADLINE_S
        running = self._probe_tasks.get(addr)
        if running is not None and not running.done():
            if not running.cancelling():  # one already tearing down is never cancelled again
                running.cancel()  # an abandoned earlier check must not make the new one wait
            await asyncio.wait({running}, timeout=PROBE_ABANDONED_WAIT_S)
        task = self.hass.async_create_task(
            self._probe_candidate(
                addr,
                kl_secret=kl_secret,
                preferred_source=preferred_source,
                scan_wifi=scan_wifi,
                deadline_at=deadline_at,
            )
        )
        self._probe_tasks[addr] = task
        try:
            # The check keeps to the deadline itself; this is the backstop that always answers the browser.
            done, _pending = await asyncio.wait({task}, timeout=max(0.0, deadline_at - time.monotonic()) + PROBE_ANSWER_GRACE_S)
            if not done:
                task.cancel()  # its link cleanup carries on in the background, shielded
                code, msg, hint = classify_onboarding_error(
                    BleSetupTimeoutError(FIRST_CHECK_DEADLINE_S, "waiting for the Bluetooth adapter"), "preflight"
                )
                result = self._probe_failure(addr, code, msg, hint)
            else:
                result = task.result()
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                task.cancel()  # this caller is being cancelled (shutdown): stop the check too
                raise
            code, msg, hint = classify_onboarding_error(asyncio.CancelledError(), "preflight")
            result = self._probe_failure(addr, code, msg, hint)
        finally:
            if self._probe_tasks.get(addr) is task and task.done():
                del self._probe_tasks[addr]
        self.last_probe[addr] = result
        return result

    @staticmethod
    def _probe_failure(addr: str, code: str, msg: str, hint: str, *, firmware_ready: bool = False) -> dict[str, Any]:
        return {
            "ok": False,
            "needs_auth": code in {"auth_required", "auth_rejected"},
            "ble_address": addr,
            "error_code": code,
            "error": msg,
            "action_hint": hint,
            "firmware_ready": firmware_ready,
        }

    async def async_shutdown(self) -> None:
        """Stop every running first check and setup and wait until their Bluetooth links are released."""
        tasks = [t for t in self._probe_tasks.values() if not t.done()]
        tasks += [s.task for s in self.sessions.values() if s.task is not None and not s.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=10)

    def async_cancel_probe(self, ble_address: str) -> bool:
        """Stop the first check of a mat if one is running; returns whether one was."""
        task = self._probe_tasks.get(ble_address.strip().upper())
        if task is None or task.done():
            return False
        if not task.cancelling():  # a cancel in progress is finished, never interrupted again
            task.cancel()
        return True

    async def _probe_candidate(
        self, addr: str, *, kl_secret: str, preferred_source: str, scan_wifi: bool, deadline_at: float
    ) -> dict[str, Any]:
        hub, _entry = _get_current_hub(self.hass)
        # The firmware is not prepared here (that can download for a minute): setup does it when needed.
        firmware, _ = await async_cached_recommended_firmware(self.hass)

        try:
            probe = await async_probe_for_onboarding(
                self.hass,
                addr,
                kl_secret=kl_secret.strip(),
                allow_noauth=True,
                preferred_source=preferred_source.strip(),
                wait_seconds=FIRST_CHECK_WAIT_S,
                scan_wifi=scan_wifi,
                deadline_at=deadline_at,
                forget_old_bond=True,
            )
        except Exception as exc:  # noqa: BLE001
            code, msg, hint = classify_onboarding_error(exc, "preflight")
            _LOGGER.warning("First check of %s failed: %s (%s)", addr, msg, code)
            return self._probe_failure(addr, code, msg, hint, firmware_ready=firmware is not None)

        fw_ver = probe.get("firmware_version")
        target_ver = RECOMMENDED_FIRMWARE
        needs_flash = not is_custom_firmware_ready(fw_ver, target_ver)
        pid_raw = probe.get("pid")
        pid = int(pid_raw) if isinstance(pid_raw, int) and pid_raw > 0 else MODEL_WSM02
        mfg_id = str(probe.get("mfg_id") or "").strip()

        wifi_mac = normalize_mac(probe.get("mac") or derive_wifi_mac_from_ble(addr))
        return {
            "ok": True,
            "needs_auth": False,
            "ble_address": addr,
            "wifi_mac": wifi_mac,
            "model": pid,
            "model_code": MODEL_CODES.get(pid, f"ID-{pid}"),
            "model_label": MODEL_LABELS.get(pid, f"Model {pid}"),
            "mfg_id": mfg_id,
            "source": probe.get("source"),
            "rssi": probe.get("rssi"),
            "auth_mode": probe.get("auth_mode"),
            "has_factory_secret": bool(probe.get("secret")),
            "firmware_version": fw_ver,
            "bootloader_version": probe.get("bootloader_version"),
            "needs_flash": needs_flash,
            "firmware_ready": firmware is not None,
            "target_firmware_version": target_ver,
            "saved_ssid": probe.get("saved_ssid") or "",
            "aps": probe.get("aps") or [],
            "scan_warning": probe.get("scan_warning") or "",
            "beds": hub.list_beds() if hub is not None else [],
            "lan_host": hub.lan_host if hub is not None else "",
        }

    async def async_start_job(self, params: dict[str, Any]) -> dict[str, Any]:
        """Start or restart the multi-stage sleep mat onboarding background task."""
        addr = str(params["ble_address"]).strip().upper()
        existing = self.sessions.get(addr)
        if existing is not None and existing.task is not None and not existing.task.done():
            raise RuntimeError(f"Onboarding is already running for {addr}")

        name = str(params.get("name") or "").strip() or f"Sleep Mat {addr[-5:]}"
        user_id = int(params.get("user_id") or (existing.user_id if existing else 1))
        person_entity_id = normalize_person_entity_id(params.get("person_entity_id"))
        raw_user_name = str(params.get("user_name") or "").strip()
        if person_entity_id and (not raw_user_name or raw_user_name == "User"):
            states = getattr(self.hass, "states", None)
            st = states.get(person_entity_id) if (states is not None and hasattr(states, "get")) else None
            attrs = getattr(st, "attributes", None) or {}
            resolved_name = str(attrs.get("friendly_name") or "").strip() if st is not None else ""
            user_name = resolved_name or name
        else:
            user_name = raw_user_name or name
        bed_mode = str(params.get("bed_mode") or "separate").strip().lower()
        if bed_mode not in {"shared", "separate"}:
            bed_mode = "separate"
        bed_name = str(params.get("bed_name") or ("Shared Bed" if bed_mode == "shared" else name)).strip()
        bed_id = slugify_bed_id(str(params.get("bed_id") or bed_name))
        bed_side = str(
            params.get("bed_side")
            or (BED_SIDE_RIGHT if bed_mode == "shared" else BED_SIDE_SINGLE)
        ).strip().lower()
        if bed_side not in {BED_SIDE_SINGLE, BED_SIDE_LEFT, BED_SIDE_RIGHT}:
            bed_side = BED_SIDE_SINGLE

        # Preserve flash_completed checkpoint if same mat session is retried after a Wi-Fi error.
        preserve_flash_ckpt = bool(existing and existing.flash_completed and not params.get("force_reflash"))

        session = OnboardingSession(
            ble_address=addr,
            wifi_mac=normalize_mac(params.get("wifi_mac") or derive_wifi_mac_from_ble(addr)),
            name=name,
            secret=str(params.get("secret") or (existing.secret if existing else "")).strip(),
            kl_secret=str(params.get("kl_secret") or (existing.kl_secret if existing else "")).strip(),
            user_id=user_id,
            user_name=user_name,
            person_entity_id=person_entity_id,
            bed_mode=bed_mode,
            bed_id=bed_id,
            bed_name=bed_name,
            bed_side=bed_side,
            partner_mac=normalize_mac(params.get("partner_mac") or "") if params.get("partner_mac") else "",
            area_id=str(params.get("area_id") or "").strip(),
            ssid=str(params.get("ssid") or "").strip(),
            password=str(params.get("password") or ""),
            preferred_source=str(params.get("preferred_source") or "").strip(),
            owner_transport=str(params.get("owner_transport") or "https").strip().lower() or "https",
            use_custom_firmware=bool(params.get("use_custom_firmware")),
            flash_completed=preserve_flash_ckpt,
        )
        self.sessions[addr] = session
        session.task = self.hass.async_create_task(self._run_job(session))
        self._emit_update(session)
        return session.to_public_dict()

    async def async_resume_job(self, ble_address: str, updates: dict[str, Any] | None = None) -> dict[str, Any]:
        """Resume a paused `action_needed` onboarding job (e.g. after USB replug)."""
        addr = ble_address.strip().upper()
        session = self.sessions.get(addr)
        if session is None:
            raise ValueError(f"No onboarding session for {addr}")
        if updates:
            if "ssid" in updates and updates["ssid"]:
                session.ssid = str(updates["ssid"]).strip()
            if "password" in updates:
                session.password = str(updates["password"])
        if session.stage == "action_needed" and session.task is not None and not session.task.done():
            session.action_needed = None
            session.resume_event.set()
            self._emit_update(session)
            return session.to_public_dict()
        # If previous task exited on an error, re-launch cleanly while preserving checkpoints.
        return await self.async_start_job(
            {
                "ble_address": session.ble_address,
                "wifi_mac": session.wifi_mac,
                "name": session.name,
                "secret": session.secret,
                "kl_secret": session.kl_secret,
                "user_id": session.user_id,
                "user_name": session.user_name,
                "person_entity_id": session.person_entity_id,
                "bed_mode": session.bed_mode,
                "bed_id": session.bed_id,
                "bed_name": session.bed_name,
                "bed_side": session.bed_side,
                "partner_mac": session.partner_mac,
                "area_id": session.area_id,
                "ssid": session.ssid,
                "password": session.password,
                "preferred_source": session.preferred_source,
                "owner_transport": session.owner_transport,
                "use_custom_firmware": session.use_custom_firmware,
            }
        )

    async def async_cancel_job(self, ble_address: str) -> dict[str, Any]:
        """Request clean cancellation of an active onboarding session."""
        addr = ble_address.strip().upper()
        session = self.sessions.get(addr)
        if session is None:
            raise ValueError(f"No onboarding session for {addr}")
        session.cancel_event.set()
        session.resume_event.set()
        if session.task is not None and not session.task.done():
            session.task.cancel()
            await asyncio.wait({session.task}, timeout=10)  # answer once the Bluetooth link is released
        session.stage = "cancelled"
        session.status_label = "Cancelled"
        self._emit_update(session)
        return session.to_public_dict()

    async def _wait_for_reload(self, old_hub: Any, mac: str, known_before: bool) -> None:
        """Wait until the reloaded integration holds the mat; give up after RELOAD_WAIT_S and carry on."""
        deadline = time.monotonic() + RELOAD_WAIT_S
        while time.monotonic() < deadline:
            cur_hub, _ = _get_current_hub(self.hass)
            if cur_hub is not None and mac in cur_hub.devices and (cur_hub is not old_hub or not known_before):
                return
            await asyncio.sleep(RELOAD_POLL_S)
        _LOGGER.warning("The OpenThings integration had not reloaded %.0f s after the mat was saved", RELOAD_WAIT_S)

    async def _run_job(self, session: OnboardingSession) -> None:
        hub, config_entry = _get_current_hub(self.hass)
        if hub is None or config_entry is None:
            session.stage = "failed"
            session.error_code = "hub_not_ready"
            session.error = "OpenThings hub is not loaded yet."
            session.action_hint = "Finish setting up the OpenThings integration first."
            self._emit_update(session)
            return

        stage = "preflight"
        try:
            # ------------------------------------------------------------------
            # Stage 1: Probe mat & firmware verification
            # ------------------------------------------------------------------
            session.stage = "preflight"
            session.status_label = "Checking the firmware and the Bluetooth link"
            session.overall_pct = 8
            session.set_check("ble_reachable", "running", "Connecting over Bluetooth...")
            self._emit_update(session)

            probe = await async_probe_for_onboarding(
                self.hass,
                session.ble_address,
                kl_secret=session.kl_secret,
                allow_noauth=True,
                preferred_source=session.preferred_source,
                wait_seconds=60,
                scan_wifi=False,
            )
            session.auth_mode = str(probe.get("auth_mode") or "noauth")
            session.preferred_source = str(probe.get("source") or session.preferred_source)
            session.wifi_mac = normalize_mac(probe.get("mac") or session.wifi_mac)
            session.current_fw = probe.get("firmware_version")
            session.bootloader_version = probe.get("bootloader_version")
            pid_raw = probe.get("pid")
            if isinstance(pid_raw, int) and pid_raw > 0:
                session.detected_model = pid_raw
            if probe.get("mfg_id"):
                session.mfg_id = str(probe["mfg_id"]).strip()
            if probe.get("secret"):
                session.secret = str(probe["secret"])

            session.set_check(
                "ble_reachable",
                "pass",
                f"Connected via {session.preferred_source or 'Bluetooth'} (signal {probe.get('rssi')} dBm)",
            )
            session.set_check(
                "auth_ready",
                "pass",
                "Unlocked: the mat is new or was reset" if session.auth_mode == "noauth" else "Unlocked with the mat's key",
            )

            if session.cancel_event.is_set():
                raise asyncio.CancelledError

            if session.use_custom_firmware:
                fw_art, fw_bytes = await async_find_custom_firmware(self.hass, load_bytes=True)
                if fw_art is None:
                    raise FirmwareBuildError(
                        "The firmware file you chose is no longer there; upload it again or untick it"
                    )
            else:
                session.set_check("firmware_file", "running", "Preparing the recommended firmware (it may download once)")
                fw_art, fw_bytes = await async_find_local_firmware(self.hass, load_bytes=True)
            if fw_art is not None:
                session.target_fw = fw_art.version
                what = "your own file, " if session.use_custom_firmware else ""
                session.set_check("firmware_file", "pass", f"Ready: {what}version {fw_art.version}")
            else:
                session.set_check("firmware_file", "warn", "Not prepared yet")

            already_custom = is_custom_firmware_ready(session.current_fw, session.target_fw)
            if not already_custom:
                session.flash_completed = False
            needs_flash = not already_custom
            session.needs_flash = needs_flash

            if already_custom:
                session.flash_completed = True
                session.set_check("firmware_ready", "pass", f"Already runs OpenThings firmware {session.current_fw}")

            # ------------------------------------------------------------------
            # Stage 2: BLE OTA Flash (skipped if the mat already runs OpenThings firmware or it was flashed before)
            # ------------------------------------------------------------------
            if needs_flash:
                if fw_art is None or fw_bytes is None:
                    raise FirmwareBuildError(
                        "The mat needs the OpenThings firmware, but no firmware image is available: "
                        f"none in the openthings_firmware folder and the recommended version ({RECOMMENDED_FIRMWARE}) could not be built."
                    )
                stage = "flashing"
                session.stage = "flashing"
                session.status_label = f"Installing firmware {fw_art.version} on the mat"
                session.overall_pct = 15
                session.bytes_total = len(fw_bytes)
                session.set_check("firmware_ready", "running", f"Sending {len(fw_bytes):,} bytes over Bluetooth...")
                self._emit_update(session)

                last_emit_ts = 0.0

                def _on_flash_progress(sent: int, total: int, pkts: int, total_pkts: int) -> None:
                    nonlocal last_emit_ts
                    pct = round((sent / total) * 100.0, 1) if total > 0 else 0.0
                    session.bytes_sent = sent
                    session.bytes_total = total
                    session.packets = pkts
                    session.total_packets = total_pkts
                    session.flash_pct = pct
                    session.overall_pct = min(65, 15 + int(pct * 0.5))
                    now = time.monotonic()
                    if now - last_emit_ts >= 0.35 or sent >= total:
                        last_emit_ts = now
                        self._emit_update(session)

                reboot_sent_at = time.monotonic()
                await async_flash_firmware(
                    self.hass,
                    session.ble_address,
                    session.kl_secret,
                    fw_bytes,
                    expected_sha256=fw_art.sha256,
                    allow_noauth=(session.auth_mode == "noauth"),
                    preferred_source=session.preferred_source,
                    progress_cb=_on_flash_progress,
                    cancel_event=session.cancel_event,
                )
                session.flash_completed = True
                session.flash_pct = 100.0
                session.overall_pct = 68
                reboot_sent_at = time.monotonic() - 1.0

                # ------------------------------------------------------------------
                # Stage 3: Post-flash reboot (NOAUTH = automatic, kl_secret = replug)
                # ------------------------------------------------------------------
                if session.auth_mode == "kl_secret":
                    stage = "waiting_replug"
                    session.stage = "action_needed"
                    session.status_label = "Unplug and replug the mat to start the new firmware"
                    session.action_needed = {
                        "kind": "replug_usb",
                        "title": "Unplug and replug the Sleep Mat USB power",
                        "detail": (
                            "This mat kept its Withings pairing, so it only starts the new firmware after a power cut: "
                            "unplug its USB cable for 3 seconds, plug it back in, then click Continue."
                        ),
                    }
                    session.set_check("firmware_ready", "running", "Firmware sent; waiting for you to replug the mat")
                    session.resume_event.clear()
                    self._emit_update(session)
                    await session.resume_event.wait()
                    if session.cancel_event.is_set():
                        raise asyncio.CancelledError
                    reboot_sent_at = time.monotonic() - 5.0

                stage = "waiting_reboot"
                session.stage = "waiting_reboot"
                session.status_label = "Waiting for the mat to restart"
                session.overall_pct = 72
                session.set_check(
                    "firmware_ready",
                    "running",
                    f"Firmware sent; the mat is restarting into version {session.target_fw}...",
                )
                self._emit_update(session)

                post_probe = await async_probe_for_onboarding(
                    self.hass,
                    session.ble_address,
                    kl_secret=session.kl_secret,
                    allow_noauth=(session.auth_mode == "noauth"),
                    min_seen_time=reboot_sent_at,
                    preferred_source=session.preferred_source,
                    wait_seconds=90,
                    scan_wifi=False,
                )
                session.current_fw = post_probe.get("firmware_version")
                if post_probe.get("bootloader_version") is not None:
                    session.bootloader_version = post_probe.get("bootloader_version")
                if isinstance(post_probe.get("pid"), int) and post_probe["pid"] > 0:
                    session.detected_model = int(post_probe["pid"])
                if post_probe.get("mfg_id"):
                    session.mfg_id = str(post_probe["mfg_id"]).strip()
                if post_probe.get("secret"):
                    session.secret = str(post_probe["secret"])
                if not is_custom_firmware_ready(session.current_fw, session.target_fw):
                    session.flash_completed = False
                    raise RuntimeError(
                        f"Mat rebooted on fw={session.current_fw} instead of custom fw v{session.target_fw}; retry flashing."
                    )
                session.set_check("firmware_ready", "pass", f"Runs firmware {session.current_fw}")

            # ------------------------------------------------------------------
            # Stage 4: Provision Owner Target + Wi-Fi + Credentials + Exit Factory
            # ------------------------------------------------------------------
            stage = "provisioning"
            session.stage = "provisioning"
            session.status_label = "Setting up Wi-Fi on the mat"
            session.overall_pct = 80
            session.set_check("wifi_provisioned", "running", f"Connecting the mat to '{session.ssid}'...")
            self._emit_update(session)

            # Re-fetch hub in case user reloaded options while flashing
            hub, config_entry = _get_current_hub(self.hass)
            if hub is None or config_entry is None:
                raise RuntimeError("OpenThings hub disappeared during setup")

            owner_host = _format_owner_host(hub, session.owner_transport)
            use_new_kl = session.auth_mode == "noauth" or not session.kl_secret
            new_kl_secret = secrets.token_hex(16) if use_new_kl else session.kl_secret

            prov_res = await async_provision_v103_on_ble(
                self.hass,
                session.ble_address,
                kl_secret=session.kl_secret,
                allow_noauth=(session.auth_mode == "noauth"),
                owner_host=owner_host,
                owner_transport=session.owner_transport,
                ssid=session.ssid,
                password=session.password,
                set_account_secret=use_new_kl,
                user_id=session.user_id,
                new_kl_secret=new_kl_secret,
                send_setup_ok=(session.auth_mode == "noauth"),
                reboot_after=True,
                preferred_source=session.preferred_source,
                wait_seconds=60,
            )
            if not prov_res.get("saved"):
                err_name = prov_res.get("message") or prov_res.get("error") or "Wi-Fi association failed"
                raise RuntimeError(f"Wi-Fi error ({err_name})")

            if use_new_kl:
                session.kl_secret = new_kl_secret
            session.set_check(
                "wifi_provisioned",
                "pass",
                f"Joined '{session.ssid}'; the mat will report to {owner_host}",
            )

            # ------------------------------------------------------------------
            # Stage 5: Register device + shared bed in OpenThings config entry
            # ------------------------------------------------------------------
            stage = "registering"
            session.stage = "registering"
            session.status_label = "Adding the mat to Home Assistant"
            session.overall_pct = 90
            session.set_check("hub_registered", "running", "Saving the mat...")
            self._emit_update(session)

            registered_at = time.time()
            dev_cfg: dict[str, Any] = {
                CONF_MAC: session.wifi_mac,
                CONF_BLE_MAC: normalize_mac(session.ble_address),
                CONF_NAME: session.name,
                CONF_MODEL: session.detected_model,
                CONF_SECRET: session.secret,
                CONF_KL_SECRET: session.kl_secret,
                CONF_USER_ID: session.user_id,
                CONF_USER_NAME: session.user_name,
                CONF_PERSON_ENTITY_ID: session.person_entity_id,
                CONF_BED_ID: session.bed_id,
                CONF_BED_NAME: session.bed_name,
                CONF_BED_SIDE: session.bed_side,
            }
            if not session.secret:
                session.warnings.append(
                    "Device secret was unavailable over BLE; enter your device secret in Options if /once sync rejects."
                )

            devices = [dict(d) for d in config_entry.options.get(CONF_DEVICES, [])]
            target_area = session.area_id

            # If joining a partner's existing bed and partner was "single", upgrade partner side
            # cleanly WITHOUT altering partner's MAC, name, secrets, or entity IDs.
            partner_side = BED_SIDE_LEFT if session.bed_side == BED_SIDE_RIGHT else BED_SIDE_RIGHT
            replaced = False
            for idx, existing_cfg in enumerate(devices):
                ex_mac = normalize_mac(existing_cfg.get(CONF_MAC, ""))
                if ex_mac == session.wifi_mac:
                    devices[idx] = {**existing_cfg, **dev_cfg}
                    replaced = True
                elif session.bed_mode == "shared" and session.partner_mac and ex_mac == session.partner_mac:
                    existing_cfg[CONF_BED_ID] = session.bed_id
                    existing_cfg[CONF_BED_NAME] = session.bed_name
                    if str(existing_cfg.get(CONF_BED_SIDE) or BED_SIDE_SINGLE) == BED_SIDE_SINGLE:
                        existing_cfg[CONF_BED_SIDE] = partner_side
                    if not target_area:
                        partner_dev = find_registry_device(dr.async_get(self.hass), ex_mac)
                        if partner_dev and partner_dev.area_id:
                            target_area = partner_dev.area_id

            if not replaced:
                devices.append(dev_cfg)

            known_before = session.wifi_mac in hub.devices
            self.hass.config_entries.async_update_entry(
                config_entry,
                options={**config_entry.options, CONF_DEVICES: devices},
            )
            # Wait for the integration to reload with the mat in it (a new hub object, or the mat
            # showing up in the hub), not for a fixed time.
            await self._wait_for_reload(hub, session.wifi_mac, known_before)
            dev_reg = dr.async_get(self.hass)
            if target_area:
                reg_dev = find_registry_device(dev_reg, session.wifi_mac)
                if reg_dev is not None and reg_dev.area_id != target_area:
                    dev_reg.async_update_device(reg_dev.id, area_id=target_area)
                    session.area_id = target_area

            new_hub, _ = _get_current_hub(self.hass)
            if new_hub is not None and session.wifi_mac in new_hub.devices:
                new_dev = new_hub.devices[session.wifi_mac]
                new_dev.model = session.detected_model
                if session.current_fw is not None:
                    new_dev.firmware_version = int(session.current_fw)
                if session.bootloader_version is not None:
                    new_dev.bootloader_version = int(session.bootloader_version)
                if session.mfg_id:
                    new_dev.mfg_id = session.mfg_id
                new_hub._schedule_save()

            session.set_check("hub_registered", "pass", f"Added '{session.name}' ({session.bed_name})")

            # ------------------------------------------------------------------
            # Stage 6: Wait for first Wi-Fi check-in from rebooting mat
            # ------------------------------------------------------------------
            stage = "verifying_sync"
            session.stage = "verifying_sync"
            session.status_label = "Waiting for the mat's first check-in"
            session.overall_pct = 95
            session.set_check("first_sync", "running", "Waiting for the mat to report over Wi-Fi...")
            self._emit_update(session)

            synced = False
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline and not session.cancel_event.is_set():
                cur_hub, _ = _get_current_hub(self.hass)
                cur_dev = cur_hub.devices.get(session.wifi_mac) if cur_hub else None
                if cur_dev is not None and cur_dev.last_seen >= registered_at:
                    synced = True
                    break
                await asyncio.sleep(1.0)

            if synced:
                session.set_check("first_sync", "pass", "The mat reported over Wi-Fi")
            else:
                session.set_check(
                    "first_sync",
                    "warn",
                    "Added; the mat will report at its next check-in (a few minutes)",
                )

            session.password = ""
            session.secret = ""
            session.kl_secret = ""  # the hub's saved mat holds the keys; the session does not keep a copy
            session.stage = "complete"
            session.status_label = "Setup complete"
            session.overall_pct = 100
            session.action_needed = None
            session.error = ""
            session.error_code = ""
            session.action_hint = ""
            self._emit_update(session)

        except asyncio.CancelledError as exc:
            # Cancel (or Home Assistant stopping): record it, so no check stays "running", then let it propagate.
            self._stop_session(session, exc, stage)
            raise
        except Exception as exc:  # noqa: BLE001
            self._stop_session(session, exc, stage)

    def _stop_session(self, session: OnboardingSession, exc: BaseException, stage: str) -> None:
        """Record how a setup run ended early: cancelled, or failed with a classified, plain error."""
        code, msg, hint = classify_onboarding_error(exc, stage)
        if code != "cancelled":
            _LOGGER.warning(
                "Setup of %s stopped at step %s: %s (%s)",
                session.ble_address,
                stage,
                msg,
                code,
                exc_info=exc if code == "unexpected_error" else None,
            )
        trail_note(session.ble_address, f"setup stopped at {stage}: {code}")
        if code == "cancelled":
            session.stage = "cancelled"
            session.status_label = "Cancelled"
        else:
            session.stage = "failed"
            session.status_label = "Setup paused on error"
        session.error_code = code
        session.error = msg
        session.action_hint = hint
        if code in {"wifi_failed", "ap_not_found"}:
            session.set_check("wifi_provisioned", "fail", msg)
        elif code in {"auth_required", "auth_rejected"}:
            session.set_check("auth_ready", "fail", msg)
        elif stage in {"flashing", "waiting_reboot", "waiting_replug"}:
            session.set_check("firmware_ready", "fail", msg)
        elif code != "cancelled":
            session.set_check("ble_reachable", "warn", msg)
        for chk_key, chk_val in session.checks.items():
            if chk_val.get("status") == "running":
                session.checks[chk_key] = {
                    "status": "warn",
                    "detail": "Cancelled" if code == "cancelled" else "Stopped before it finished",
                }
        self._emit_update(session)


MAX_FIRMWARE_UPLOAD_BYTES = 0xFA000  # 1,024,000 byte ceiling matching WSM02 slot


def _save_validated_firmware_sync(dest_dir: Path, raw: bytes) -> dict[str, Any]:
    """Atomically write a validated WSM2 image to <config>/openthings_firmware/custom/, replacing earlier uploads."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    ver = int.from_bytes(raw[8:12], "little")
    sha256 = hashlib.sha256(raw).hexdigest()
    filename = f"wsm02_yow_{ver}.bin"
    target = dest_dir / filename
    tmp_path = dest_dir / f".{filename}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    # Only the last upload stays, so "use my file" always means the file that was just uploaded.
    for other in dest_dir.iterdir():
        if other != target and FIRMWARE_FILE_PATTERN.match(other.name) is not None:
            other.unlink(missing_ok=True)
    return {
        "ok": True,
        "filename": target.name,
        "version": ver,
        "size": len(raw),
        "sha256": sha256,
    }


class OpenThingsFirmwareUploadView(HomeAssistantView):
    """Admin-only HTTP endpoint for uploading validated WSM02 custom firmware binaries."""

    url = f"/api/{DOMAIN}/upload_firmware"
    name = f"api:{DOMAIN}:upload_firmware"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        user = request.get("hass_user")
        if user is None or not user.is_admin:
            return web.json_response({"ok": False, "error": "Admin privileges required"}, status=403)

        try:
            reader = await request.multipart()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": f"Invalid multipart upload: {exc}"}, status=400)

        raw_bytes: bytes | None = None
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name != "file":
                await part.release()
                continue
            buf = bytearray()
            while True:
                chunk = await part.read_chunk(size=65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > MAX_FIRMWARE_UPLOAD_BYTES:
                    return web.json_response(
                        {
                            "ok": False,
                            "error": f"Firmware binary exceeds {MAX_FIRMWARE_UPLOAD_BYTES} byte WSM02 slot limit",
                        },
                        status=413,
                    )
            raw_bytes = bytes(buf)
            break

        if raw_bytes is None:
            return web.json_response({"ok": False, "error": "Missing multipart firmware file"}, status=400)
        try:
            validate_custom_image(raw_bytes)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": f"Not a usable WSM02 firmware image: {exc}"}, status=400)

        dest_dir = Path(hass.config.path(FIRMWARE_DIR_NAME)) / CUSTOM_FIRMWARE_SUBDIR
        res = await hass.async_add_executor_job(_save_validated_firmware_sync, dest_dir, raw_bytes)
        _LOGGER.info("Uploaded custom firmware %s v%d sha256=%s", res["filename"], res["version"], res["sha256"][:12])
        return web.json_response(res)
