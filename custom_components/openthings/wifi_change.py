"""Move a mat that is already set up to another Wi-Fi network, over Bluetooth.

The card's Firmware tab ("Change Wi-Fi") starts a job here and polls it. A job connects to
the mat over Bluetooth, points it at this hub again, joins the new network, restarts it and
then waits for the mat to check in again; the hub records the address it checks in from
(`last_ip`). The restart cuts sleep tracking, so nothing starts, and nothing is written to
the mat, while anyone is in that mat's bed.

The Wi-Fi password only travels from the websocket message into the Bluetooth write. It is
never kept in the job record, in an error text or in the log.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import time
from typing import Any

from .ble_ota import async_change_wifi
from .calibration import OP_BLE_WAKE
from .const import BLE_UDP_WAKE_MIN_FIRMWARE, MODEL_WSM02, normalize_mac
from .onboarding import _format_owner_host, classify_onboarding_error

_LOGGER = logging.getLogger(__name__)

CHECKIN_WAIT_S = 180.0  # how long the mat gets to check in again from its new network
# A set-up mat listens on Bluetooth only for about a minute after it powers on or after it
# gets the `ble` command, which reaches it at its next check-in (every few minutes while the
# bed is empty). So a Bluetooth step first queues `ble` and then waits this long for the mat.
# A mat on firmware 112 or newer also gets one signed UDP packet that starts the window within
# seconds; `ble` stays queued as the fallback.
BLE_WAKE_WAIT_S = 300
WAKE_LABEL = (
    "Waking the mat's Bluetooth. It answers at its next check-in, usually within 4 minutes. "
    "To skip the wait, unplug the mat's power for 3 seconds and plug it back in"
)
WAKE_LABEL_INSTANT = (
    "Waking the mat's Bluetooth. It usually answers within about 10 seconds. If it does not, it "
    "answers at its next check-in, within 4 minutes. To skip the wait, unplug the mat's power for "
    "3 seconds and plug it back in"
)
WAKE_HINT = (
    "The mat did not turn on Bluetooth within 5 minutes. Unplug the mat's power for 3 seconds, "
    "plug it back in and try again within a minute. Keep it within a few metres of a Home "
    "Assistant Bluetooth adapter or proxy."
)


def can_wake_instantly(hub: Any, mac: str) -> bool:
    """Whether a UDP wake would be sent: firmware 112+, a known address, and an empty bed."""
    norm = normalize_mac(mac)
    dev = hub.devices.get(norm)
    return bool(
        dev is not None
        and dev.model == MODEL_WSM02
        and dev.secret
        and dev.last_ip
        and (dev.firmware_version or 0) >= BLE_UDP_WAKE_MIN_FIRMWARE
        and not bed_occupied(hub, norm)
    )


def wake_for_bluetooth(hub: Any, mac: str) -> bool:
    """Turn the mat's Bluetooth on: now by UDP if it can, and at its next check-in as the fallback.

    The `ble` command is always queued. Returns whether the UDP wake packet was sent (the
    mat then answers within seconds; the card's waiting text depends on it).
    """
    hub.queue_device_command(mac, "ble")
    if not can_wake_instantly(hub, mac):
        return False
    _seq, sent = hub._send_udp_control(normalize_mac(mac), op=OP_BLE_WAKE)
    return bool(sent)


def clear_wake(hub: Any, mac: str) -> None:
    """Drop a `ble` request the mat no longer needs (it was reached another way)."""
    norm = normalize_mac(mac)
    if hub._pending_cmds.get(norm) == "ble":
        hub._pending_cmds.pop(norm, None)


CHECKIN_POLL_S = 1.0

RUNNING, DONE, FAILED = "running", "done", "failed"

# What the mat's own reply to the join attempt means, in words for the person at the card.
_JOIN_FAILURES: dict[str, tuple[str, str]] = {
    "wifi_no_ssid": (
        "The mat cannot see that Wi-Fi network.",
        "The mat only uses 2.4 GHz Wi-Fi. Pick a network from the list, or move the mat closer to the access point.",
    ),
    "wifi_bad_key": (
        "The mat could not join: the Wi-Fi password was not accepted.",
        "Check the password and try again.",
    ),
    "wifi_dhcp_failed": (
        "The mat joined the network but did not get an address from it.",
        "Check that the network hands out addresses (DHCP) and try again.",
    ),
    "wifi_hub_unreachable": (
        "The mat joined the network but cannot reach Home Assistant from there.",
        "That network may keep devices apart (a guest or isolated network). Pick the network Home Assistant is on.",
    ),
    "wifi_connect_failed": (
        "The mat could not join that network.",
        "Check the network name and password, and that it is a 2.4 GHz network, then try again.",
    ),
}
_NOT_CHANGED = " The mat was not restarted and keeps its current network."


class WifiChangeError(Exception):
    """A refused or failed change: a short code for the card and a plain message."""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


def bed_occupied(hub: Any, mac: str) -> bool:
    """Whether the mat, or any other mat on its bed, shows someone in bed."""
    dev = hub.devices.get(normalize_mac(mac))
    if dev is None:
        return False
    bed = dev.bed_id.strip()
    return any(
        other.model == MODEL_WSM02 and other.engine.in_bed
        for other in hub.devices.values()
        if other is dev or (bed and other.bed_id.strip() == bed)
    )


def _scrub(text: str, password: str) -> str:
    """Take the password out of a text, should a lower layer ever have put it in."""
    return text.replace(password, "[removed]") if len(password) >= 4 else text


@dataclass
class WifiChangeJob:
    """What the card shows about one Wi-Fi change. Holds no network name and no password."""

    mac: str
    state: str = RUNNING
    stage: str = "joining"
    label: str = ""
    started_at: float = field(default_factory=time.time)
    deadline_at: float | None = None
    joined_ip: str = ""
    ip: str = ""
    error_code: str = ""
    error: str = ""
    hint: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "mac": self.mac,
            "state": self.state,
            "stage": self.stage,
            "label": self.label,
            "started_at": self.started_at,
            "deadline_at": self.deadline_at,
            "ip": self.ip,
            "error_code": self.error_code,
            "error": self.error,
            "hint": self.hint,
        }


class WifiChangeManager:
    """Runs one Wi-Fi change per mat and remembers the newest outcome."""

    def __init__(self, hass: Any) -> None:
        self.hass = hass
        self._jobs: dict[str, WifiChangeJob] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    def status(self, mac: str) -> dict[str, Any] | None:
        job = self._jobs.get(normalize_mac(mac))
        return job.to_public_dict() if job is not None else None

    async def async_start(
        self, hub: Any, mac: str, ssid: str, password: str, *, preferred_source: str = ""
    ) -> dict[str, Any]:
        """Check everything that can be checked now, then run the change in the background."""
        norm = normalize_mac(mac)
        dev = hub.devices.get(norm)
        if dev is None or dev.model != MODEL_WSM02:
            raise WifiChangeError("not_found", "This Sleep Mat is not set up in OpenThings.")
        if norm in self._tasks and not self._tasks[norm].done():
            raise WifiChangeError("busy", "A Wi-Fi change for this mat is already running.")
        if bed_occupied(hub, norm):
            raise WifiChangeError(
                "bed_occupied",
                "Someone is in this bed. The mat restarts when it changes network, which would cut the sleep tracking.",
                "Try again when the bed is empty.",
            )
        ssid = ssid.strip()
        if not 1 <= len(ssid.encode("utf-8")) <= 32:
            raise WifiChangeError("bad_ssid", "Choose or type the Wi-Fi name (up to 32 characters).")
        if len(password.encode("utf-8")) > 64:
            raise WifiChangeError("bad_password", "A Wi-Fi password is at most 64 characters.")
        if not dev.ble_mac:
            raise WifiChangeError(
                "missing_ble_address",
                "OpenThings does not know this mat's Bluetooth address.",
                "Run the Setup Wizard for this mat once; it stores the address.",
            )
        if not dev.kl_secret:
            raise WifiChangeError(
                "missing_kl_secret",
                "OpenThings does not have this mat's Bluetooth key.",
                "Run the Setup Wizard for this mat once; it stores the key.",
            )
        try:
            _format_owner_host(hub, "https")
        except RuntimeError as err:
            raise WifiChangeError("no_hub_address", str(err)) from err

        job = WifiChangeJob(mac=norm, stage="waking", label=WAKE_LABEL)
        job.deadline_at = time.time() + BLE_WAKE_WAIT_S
        self._jobs[norm] = job
        if wake_for_bluetooth(hub, norm):
            job.label = WAKE_LABEL_INSTANT
        _LOGGER.info("Wi-Fi change for mat %s started", norm)
        self._tasks[norm] = self.hass.async_create_task(
            self._run(job, hub, dev, ssid, password, preferred_source)
        )
        return job.to_public_dict()

    async def _run(
        self, job: WifiChangeJob, hub: Any, dev: Any, ssid: str, password: str, preferred_source: str
    ) -> None:
        def guard() -> None:
            clear_wake(hub, job.mac)
            if bed_occupied(hub, job.mac):
                raise WifiChangeError(
                    "bed_occupied",
                    "Someone got into the bed while the mat was being reached. Nothing was changed.",
                    "Try again when the bed is empty.",
                )
            job.stage = "joining"
            job.label = "Connected to the mat; joining the new network (up to a minute)"
            job.deadline_at = None

        try:
            res = await async_change_wifi(
                self.hass,
                dev.ble_mac,
                dev.kl_secret,
                ssid,
                password,
                owner_host_for=lambda transport: _format_owner_host(hub, transport),
                guard=guard,
                wait_seconds=BLE_WAKE_WAIT_S,
                preferred_source=preferred_source,
            )
            if not res.get("saved"):
                reason, hint = _JOIN_FAILURES.get(
                    str(res.get("error_code") or ""), _JOIN_FAILURES["wifi_connect_failed"]
                )
                raise WifiChangeError(str(res.get("error_code") or "wifi_connect_failed"), reason + _NOT_CHANGED, hint)
            saved_at = time.time()
            job.joined_ip = str(res.get("ip") or "")
            job.stage = "waiting_checkin"
            job.label = "The mat is restarting; waiting for it to check in from the new network"
            job.deadline_at = saved_at + CHECKIN_WAIT_S
            _LOGGER.info("Wi-Fi change for mat %s saved; waiting for its check-in", job.mac)
            deadline = time.monotonic() + CHECKIN_WAIT_S
            while time.monotonic() < deadline:
                cur = hub.devices.get(job.mac)
                if cur is not None and cur.last_seen >= saved_at:
                    job.ip = cur.last_ip
                    job.state, job.stage = DONE, "done"
                    job.label = "The mat checked in from its new network"
                    job.deadline_at = None
                    _LOGGER.info("Wi-Fi change for mat %s finished: the mat checked in again", job.mac)
                    return
                await asyncio.sleep(CHECKIN_POLL_S)
            raise WifiChangeError(
                "no_checkin",
                "The mat joined the new network but has not checked in with Home Assistant for 3 minutes.",
                "It may still be starting up and checks in by itself. If it does not appear within a few "
                "minutes, copy the report and open an issue.",
            )
        except WifiChangeError as err:
            self._fail(job, err.code, err.message, err.hint)
        except asyncio.CancelledError:
            self._fail(job, "cancelled", "The Wi-Fi change was stopped.", "")
            raise
        except Exception as exc:  # noqa: BLE001
            code, message, _advice = classify_onboarding_error(exc, "changing the Wi-Fi")
            hint = {
                "ble_timeout": WAKE_HINT,
                "auth_required": "Run the Setup Wizard for this mat again.",
                "auth_rejected": "OpenThings does not hold this mat's current key. Run the Setup Wizard for this mat again.",
            }.get(code, "Try again. If it keeps failing, copy the report and open an issue.")
            self._fail(job, code, _scrub(message, password), hint)

    @staticmethod
    def _fail(job: WifiChangeJob, code: str, message: str, hint: str) -> None:
        job.state, job.stage = FAILED, "failed"
        job.error_code, job.error, job.hint = code, message, hint
        job.label = "Wi-Fi change stopped"
        job.deadline_at = None
        _LOGGER.warning("Wi-Fi change for mat %s stopped: %s (%s)", job.mac, message, code)
