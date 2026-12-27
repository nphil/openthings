"""Change a mat's network via encrypted check-in or Bluetooth recovery, only with an empty bed.

The job tracks progress, not credentials. A trial is successful only after the matching signed
report, never just because the mat checked in (it may already have rolled back).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .ble_ota import (
    BleAuthRejectedError,
    BleAuthRequiredError,
    BleChannelNotFoundError,
    async_change_wifi,
    async_wait_fresh_advert,
)
from .calibration import OP_BLE_WAKE, OP_CHECKIN
from .const import BLE_UDP_WAKE_MIN_FIRMWARE, DOMAIN, MODEL_WSM02, firmware_at_least, normalize_mac
from .onboarding import _format_owner_host, classify_onboarding_error
from .wifi_remote import MOVED_STATE, PENDING, PENDING_KEY, RECENT_RESULT_S, WifiRemoteError, supports_wifi_remote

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
    "Unplug the mat's power for 3 seconds, plug it back in and try again within a minute. "
    "Keep it within a few metres of a Home Assistant Bluetooth adapter or proxy."
)
CONNECT_HINT = (
    "Move the mat closer to a Home Assistant Bluetooth adapter or proxy, or unplug the mat's power "
    "for 3 seconds and plug it back in, then try again within a minute."
)
BLE_CONNECT_TRIES = 3  # connects per job (each wakes the mat again) within BLE_WAKE_WAIT_S
BLE_STEP_WAIT_S = 15  # once a fresh advertisement is seen, how long one connect may wait for it
WEAK_RSSI_DBM = -75
GOOD_PROXY_MEMORY_S = 600.0  # a scan's proxy is preferred for the join that follows within this time


def can_wake_instantly(hub: Any, mac: str) -> bool:
    """Whether a UDP wake would be sent: firmware 112+, a known address, and an empty bed."""
    norm = normalize_mac(mac)
    dev = hub.devices.get(norm)
    return bool(
        dev is not None
        and dev.model == MODEL_WSM02
        and dev.secret
        and dev.last_ip
        and firmware_at_least(dev.firmware_version, BLE_UDP_WAKE_MIN_FIRMWARE)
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
OFFER_WAIT_S = 300
REPORT_WAIT_S = 900  # three trial syncs plus the next report

RUNNING, DONE, FAILED = "running", "done", "failed"

# What the mat's own reply to the join attempt means, in words for the person at the card.
_JOIN_FAILURES: dict[str, tuple[str, str]] = {
    "wifi_no_ssid": (
        "The mat cannot see that Wi-Fi network or could not authenticate.",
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
    "wifi_target_lookup": (
        "The mat joined Wi-Fi but could not resolve its test address. It did not test Home Assistant.",
        "Older firmware looks up a factory address first. Use firmware 116 or newer and check the hub address.",
    ),
    "wifi_save_failed": (
        "The hub answered, but the mat could not verify the saved settings.",
        "Check the mat's current network before trying again.",
    ),
    "wifi_association_failed": (
        "The hub answered, but setup did not finish.",
        "Try the Setup Wizard.",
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
# Advice for the outcomes the mat itself reports (wifi_remote.OUTCOMES) that have a simple next step.
_OUTCOME_HINTS = {"radio_busy": "Try again in a minute. If it keeps happening, restart the mat."}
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
        other.model == MODEL_WSM02 and (other.engine.in_bed or hub.bed_calibration.running(other.mac))
        for other in hub.devices.values()
        if other is dev or (bed and other.bed_id.strip() == bed)
    )


def _scrub(text: str, password: str) -> str:
    """Take the password out of a text, should a lower layer ever have put it in."""
    return text.replace(password, "[removed]") if password else text


# Proxy that carried the last good Bluetooth session per mat: {BLE address: (source, monotonic time)}.
_GOOD_PROXY: dict[str, tuple[str, float]] = {}


def note_good_proxy(address: str, source: Any) -> None:
    """Remember the proxy a Bluetooth session worked through; the next step prefers it."""
    if source:
        _GOOD_PROXY[address.strip().upper()] = (str(source).upper(), time.monotonic())


def good_proxy(address: str) -> str:
    source, at = _GOOD_PROXY.get(address.strip().upper(), ("", 0.0))
    return source if time.monotonic() - at <= GOOD_PROXY_MEMORY_S else ""


def _span(seconds: float) -> str:
    """Whole seconds in words: "46 seconds", "2 minutes 5 seconds"."""
    total = max(1, round(seconds))
    minutes, secs = divmod(total, 60)
    if not minutes:
        return f"{secs} second{'s' if secs != 1 else ''}"
    text = f"{minutes} minute{'s' if minutes != 1 else ''}"
    return f"{text} {secs} second{'s' if secs != 1 else ''}" if secs else text


class BleReach:
    """What a Bluetooth step tells the reach loop: `connected` once the mat is connected and logged in."""

    def __init__(self) -> None:
        self.connected = False

    def mark_connected(self) -> None:
        self.connected = True


async def async_reach_mat(
    hass: Any,
    hub: Any,
    mac: str,
    ble_address: str,
    step: Callable[[str, float, BleReach], Awaitable[Any]],
    *,
    asked_at: float,
    budget_s: float = BLE_WAKE_WAIT_S,
    known_good: str = "",
    tries: int = BLE_CONNECT_TRIES,
    progress: Callable[[str], None] | None = None,
    secret: str = "",
) -> Any:
    """Run a Bluetooth `step` once the mat is really listening, retrying after a failed connect.

    The caller has already asked the mat to wake at monotonic time `asked_at`. An
    advertisement older than that proves nothing (the mat may have stopped listening since),
    so each try waits for one seen after the wake request, connects through the proxy with
    the best recent signal (a proxy that just worked is kept unless another is clearly
    stronger) and, when the connect fails, asks the mat to wake again and waits for the next
    fresh advertisement. `step(source, min_seen_time, reach)` does the work over Bluetooth and
    calls `reach.mark_connected()` as soon as the mat is connected and logged in: from then
    on a failure is the step's own and is never retried.

    Raises WifiChangeError with the step that failed, how long it waited and the next step.
    `secret` (the Wi-Fi password) is taken out of anything logged.
    """
    deadline = asked_at + budget_s
    min_seen = asked_at
    best_rssi: int | None = None
    connects = 0
    for attempt in range(1, tries + 1):
        remaining = deadline - time.monotonic()
        try:
            adv = await async_wait_fresh_advert(
                hass, ble_address, min_seen, max(0.0, remaining), known_good
            )
        except TimeoutError:
            waited = time.monotonic() - asked_at
            if connects:
                message = (
                    f"The mat stopped answering. Home Assistant saw it but could not connect "
                    f"({connects} {'try' if connects == 1 else 'tries'}), and it sent no Bluetooth "
                    f"signal again for the rest of {_span(waited)}."
                )
            else:
                message = (
                    f"The mat did not answer the wake request: no Bluetooth signal from it in "
                    f"{_span(waited)}."
                )
            raise WifiChangeError("ble_timeout", message, WAKE_HINT) from None
        rssi = adv.get("rssi")
        if rssi is not None:
            best_rssi = rssi if best_rssi is None else max(best_rssi, rssi)
        _LOGGER.info(
            "Wi-Fi change for mat %s: connecting through source=%s rssi=%s (%d fresh candidates, try %d of %d)",
            mac,
            adv.get("source"),
            rssi,
            adv.get("candidates", 1),
            attempt,
            tries,
        )
        if progress is not None:
            progress(
                "Connecting to the mat over Bluetooth"
                + (f" (try {attempt} of {tries})" if attempt > 1 else "")
            )
        reach = BleReach()
        try:
            return await step(str(adv.get("source") or ""), min_seen, reach)
        except (WifiChangeError, asyncio.CancelledError):
            raise
        except BleChannelNotFoundError:
            raise  # a hardware difference: another try cannot help
        except (BleAuthRejectedError, BleAuthRequiredError, RuntimeError) as err:
            if isinstance(err, (BleAuthRejectedError, BleAuthRequiredError)) or "mutual auth" in str(err).lower():
                waited = time.monotonic() - asked_at
                if isinstance(err, BleAuthRequiredError):
                    raise WifiChangeError(
                        "auth_required",
                        f"The mat answered after {_span(waited)} but still asks for a Withings account key that OpenThings does not have.",
                        "Run the Setup Wizard for this mat again.",
                    ) from err
                raise WifiChangeError(
                    "auth_rejected",
                    f"The mat answered after {_span(waited)} but rejected the Bluetooth login: OpenThings holds a different key.",
                    "Run the Setup Wizard for this mat again.",
                ) from err
            failure: Exception = err
        except Exception as err:  # noqa: BLE001
            failure = err
        if reach.connected:
            raise failure
        connects += 1
        _LOGGER.warning(
            "Wi-Fi change for mat %s: connect try %d of %d failed via source=%s: %s",
            mac,
            attempt,
            tries,
            adv.get("source"),
            _scrub(str(failure), secret),
        )
        if attempt == tries or time.monotonic() >= deadline:
            waited = time.monotonic() - asked_at
            signal = ""
            if best_rssi is not None:
                weak = " (weak)" if best_rssi <= WEAK_RSSI_DBM else ""
                signal = f" The best signal was {best_rssi} dBm{weak}."
            raise WifiChangeError(
                "ble_connect_failed",
                f"Home Assistant saw the mat's Bluetooth signal but could not connect through any "
                f"adapter or proxy ({connects} {'try' if connects == 1 else 'tries'} in {_span(waited)}).{signal}",
                CONNECT_HINT,
            ) from failure
        # Ask again: the mat's listening window may have closed while the connect was failing.
        min_seen = time.monotonic()
        wake_for_bluetooth(hub, mac)
        if progress is not None:
            progress(
                f"The connection failed; waking the mat again (try {attempt + 1} of {tries}). "
                "It usually answers within about 10 seconds"
            )
    raise AssertionError("unreachable")  # pragma: no cover


# Fields of the mat's join reply (TLV 0x0106) and of the owner target write that are safe to
# log and show: result codes and the target IP, not the mat's lease.
_JOIN_REPORT_FIELDS = (
    "wifi_rc",
    "dhcp_rc",
    "dns_rc",
    "target_ip",
    "probe_rc",
    "ws_rc",
    "owner_updated",
)


def join_report(res: dict[str, Any]) -> dict[str, Any]:
    """The mat's own account of a test join, without the network name or password."""
    return {k: res[k] for k in _JOIN_REPORT_FIELDS if k in res and res[k] not in (None, "")}


def current_hub(hass: Any) -> Any | None:
    """The hub that is serving now. A job outlives an integration reload, so it asks again each time."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        hub = getattr(entry, "runtime_data", None)
        if hub is not None:
            return hub
    return None


def _ago(then: float | None) -> str:
    return f"{_span(max(time.time() - then, 0.0))} ago" if then else "never"


def _where_it_stopped(job: WifiChangeJob) -> str:
    """The last step that was confirmed, in plain words (no network name, no password)."""
    if not job.delivered:
        why = {"bed_occupied": "the bed was occupied", "no_admin_key": "no admin key is known for the mat"}.get(job.withheld)
        return "No offer reached the mat" + (f" ({why})." if why else ".")
    seen = "the mat's report arrived" if job.report_at else "no report reached Home Assistant"
    if job.trial:
        return f"The Bluetooth trial reached the mat; {seen}."
    return f"Offered {job.offers} time(s), last {_ago(job.offered_at)}; {seen}."


@dataclass
class WifiChangeJob:
    """What the card shows about one Wi-Fi change. Holds no network name and no password."""

    mac: str
    state: str = RUNNING
    stage: str = "joining"
    label: str = ""
    started_at: float = field(default_factory=time.time)
    deadline_at: float | None = None
    ip: str = ""
    error_code: str = ""
    error: str = ""
    hint: str = ""
    # What the mat itself reported for its test join (codes and the address it got; never
    # the network name or password), so a failure can be explained instead of guessed.
    mat_report: dict[str, Any] = field(default_factory=dict)
    # How far the encrypted route got, from the hub's own bookkeeping: `step` is queued, offered,
    # reported or resumed (see `WifiRemoteManager.status`). Not a claim about the mat's flash.
    step: str = ""
    offers: int = 0
    offered_at: float | None = None
    report_at: float | None = None
    withheld: str = ""
    # Whether anything reached the mat: an encrypted offer (`offers` counts those) or a Bluetooth
    # trial (`trial`, no offer header involved). Never infer "nothing was sent" from `offers` alone.
    delivered: bool = False
    trial: bool = False
    finished_at: float | None = None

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
            "mat_report": dict(self.mat_report),
            "step": self.step,
            "offers": self.offers,
            "offered_at": self.offered_at,
            "report_at": self.report_at,
            "withheld": self.withheld,
            "delivered": self.delivered,
            "trial": self.trial,
            "finished_at": self.finished_at,
        }


class WifiChangeManager:
    """Runs one Wi-Fi change per mat and remembers the newest outcome."""

    def __init__(self, hass: Any) -> None:
        self.hass = hass
        self._jobs: dict[str, WifiChangeJob] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    def _hub_now(self, fallback: Any = None) -> Any | None:
        return current_hub(self.hass) or fallback

    def status(self, mac: str) -> dict[str, Any] | None:
        norm = normalize_mac(mac)
        job = self._jobs.get(norm)
        if job is None:
            job = self._adopt(norm)
        return job.to_public_dict() if job is not None else None

    def _adopt(self, norm: str) -> WifiChangeJob | None:
        """A card that was not watching (Home Assistant restarted, or the mat reported first) gets the
        change it missed: still waiting for its report, or finished recently with the report's codes."""
        hub = self._hub_now()
        if hub is None:
            return None
        reply = hub.wifi_remote.status(norm)
        if reply["state"] == PENDING and reply.get("resumed"):
            job = WifiChangeJob(mac=norm, stage="waiting_report", started_at=reply["started_at"])
            job.label = "Home Assistant restarted; waiting for the mat's report of the network change"
            job.deadline_at = time.time() + REPORT_WAIT_S
            self._note_steps(job, reply)
            self._jobs[norm] = job
            self._tasks[norm] = self.hass.async_create_task(self._watch_trial(job))
            return job
        if reply["state"] in (MOVED_STATE, FAILED) and reply.get("finished_at"):
            if time.time() - reply["finished_at"] < RECENT_RESULT_S:
                job = WifiChangeJob(mac=norm, started_at=reply["finished_at"])
                self._note_steps(job, reply)
                if reply["state"] == MOVED_STATE:
                    job.state, job.stage = DONE, "done"
                    job.label = "The mat confirmed the new network"
                    job.ip = str(reply.get("ip") or hub.devices[norm].last_ip)
                    job.finished_at = reply["finished_at"]
                else:
                    outcome = str(reply.get("outcome") or "")
                    job.mat_report.update({k: reply[k] for k in ("reply", "wifi_code", "dhcp_code") if k in reply})
                    self._fail(job, outcome, reply.get("message", ""), _OUTCOME_HINTS.get(outcome, ""))
                    job.finished_at = reply["finished_at"]
                self._jobs[norm] = job
                return job
        return None

    def _release_pending(self, mac: str) -> None:
        """Drop the pending change of a job that ended. With no hub serving (between a reload's stop and
        start) the shared record is marked instead, so the next hub drops it and never delivers it."""
        hub = self._hub_now()
        if hub is not None:
            hub.wifi_remote.cancel(mac)
            return
        shared = self.hass.data.get(PENDING_KEY) if isinstance(getattr(self.hass, "data", None), dict) else None
        rec = shared.get(mac) if isinstance(shared, dict) else None
        if rec is not None:
            rec["cancelled"] = True
            rec["password"] = b""

    @staticmethod
    def _note_steps(job: WifiChangeJob, reply: dict[str, Any]) -> None:
        """Copy how far the encrypted route got from the hub's bookkeeping."""
        job.step = str(reply.get("step") or job.step)
        job.offers = int(reply.get("offers") or 0)
        job.offered_at = reply.get("offered_at")
        job.report_at = reply.get("report_at")
        job.withheld = str(reply.get("withheld") or "")
        job.trial = bool(reply.get("trial"))
        job.delivered = bool(reply.get("delivered", job.offers))

    async def async_start(
        self, hub: Any, mac: str, ssid: str, password: str, *, preferred_source: str = "", bluetooth: bool = False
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
                "Someone is in this bed. Changing networks could interrupt sleep tracking.",
                "Try again when the bed is empty.",
            )
        ssid = ssid.strip()
        if not 1 <= len(ssid.encode("utf-8")) <= 32:
            raise WifiChangeError("bad_ssid", "Choose or type the Wi-Fi name (up to 32 characters).")
        if len(password.encode("utf-8")) > 64:
            raise WifiChangeError("bad_password", "A Wi-Fi password is at most 64 characters.")
        if not bluetooth and supports_wifi_remote(dev):
            try:
                hub.wifi_remote.request(norm, ssid, password, reason="card")
            except WifiRemoteError as err:
                raise WifiChangeError(err.code, err.message) from err
            job = WifiChangeJob(mac=norm, stage="waiting_offer", label="Waiting for the mat's encrypted check-in")
            job.deadline_at = time.time() + OFFER_WAIT_S
            self._jobs[norm] = job
            self._tasks[norm] = self.hass.async_create_task(self._watch_trial(job))
            if int(dev.firmware_version) >= 116:
                hub._send_udp_control(norm, op=OP_CHECKIN)
            return job.to_public_dict()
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
        asked_at = time.monotonic()
        if wake_for_bluetooth(hub, norm):
            job.label = WAKE_LABEL_INSTANT
        _LOGGER.info("Wi-Fi change for mat %s started", norm)
        self._tasks[norm] = self.hass.async_create_task(
            self._run(job, hub, dev, ssid, password, preferred_source, asked_at)
        )
        return job.to_public_dict()

    async def _watch_trial(self, job: WifiChangeJob) -> None:
        """Follow one change to its end. The hub is looked up again on every tick: a reload replaces it."""
        try:
            while True:
                hub = self._hub_now()
                if hub is None:  # between the old hub stopping and the new one starting
                    if time.time() >= job.deadline_at:
                        self._fail(job, "no_report", "Home Assistant did not come back in time. The network change is unconfirmed.",
                                   "Check the mat's current network before trying again.")
                        return
                    await asyncio.sleep(CHECKIN_POLL_S)
                    continue
                reply = hub.wifi_remote.status(job.mac)
                self._note_steps(job, reply)
                if "reply" in reply:
                    job.mat_report.update({k: reply[k] for k in ("reply", "wifi_code", "dhcp_code") if k in reply})
                if reply["state"] == MOVED_STATE:
                    job.state, job.stage = DONE, "done"
                    job.label = "The mat confirmed the new network"
                    job.ip = reply.get("ip") or hub.devices[job.mac].last_ip
                    job.deadline_at = None
                    job.finished_at = time.time()
                    return
                if reply["state"] != PENDING:
                    outcome = reply.get("outcome", "cancelled")
                    self._fail(job, outcome, reply.get("message", "The change stopped."), _OUTCOME_HINTS.get(outcome, ""))
                    return
                if reply["delivered"] and job.stage != "waiting_report":
                    job.stage = "waiting_report"
                    job.label = "Waiting for the mat to test the network and confirm it can reach Home Assistant"
                    job.deadline_at = time.time() + REPORT_WAIT_S
                if not reply["delivered"] and bed_occupied(hub, job.mac):
                    self._fail(job, "bed_occupied", "Someone got into bed. Nothing was sent.", "Try again later.")
                    return
                if time.time() >= job.deadline_at:
                    where = _where_it_stopped(job)
                    if reply["delivered"]:
                        self._fail(job, "no_report", f"No result arrived. The network change is unconfirmed. {where}",
                                   "Check the mat's current network before trying again.")
                    else:
                        self._fail(job, "no_checkin", f"No encrypted check-in arrived. Nothing was sent. {where}",
                                   "Try Bluetooth recovery with the mat nearby.")
                    return
                await asyncio.sleep(CHECKIN_POLL_S)
        except asyncio.CancelledError:
            self._fail(job, "cancelled", "Stopped waiting for the mat.", "")
            raise
        finally:
            self._release_pending(job.mac)

    async def _run(
        self,
        job: WifiChangeJob,
        hub: Any,
        dev: Any,
        ssid: str,
        password: str,
        preferred_source: str,
        asked_at: float,
    ) -> None:
        def guard() -> None:
            now_hub = self._hub_now(hub)
            clear_wake(now_hub, job.mac)
            if bed_occupied(now_hub, job.mac):
                raise WifiChangeError(
                    "bed_occupied",
                    "Someone got into the bed while the mat was being reached. Nothing was changed.",
                    "Try again when the bed is empty.",
                )
            job.stage = "joining"
            job.label = "Connected to the mat; testing the new network (up to 90 seconds)"
            job.deadline_at = None

        try:
            def progress(label: str) -> None:
                job.stage, job.label = "waking", label

            async def step(source: str, min_seen: float, reach: BleReach) -> dict[str, Any]:
                def on_connected() -> None:
                    reach.mark_connected()
                    guard()

                return await async_change_wifi(
                    self.hass,
                    dev.ble_mac,
                    dev.kl_secret,
                    ssid,
                    password,
                    owner_host_for=lambda transport: _format_owner_host(hub, transport),
                    guard=on_connected,
                    wait_seconds=BLE_STEP_WAIT_S,
                    preferred_source=source,
                    min_seen_time=min_seen,
                )

            res = await async_reach_mat(
                self.hass,
                hub,
                job.mac,
                dev.ble_mac,
                step,
                asked_at=asked_at,
                known_good=preferred_source or good_proxy(dev.ble_mac),
                progress=progress,
                secret=password,
            )
            job.mat_report = join_report(res)
            _LOGGER.log(
                logging.INFO if res.get("saved") else logging.WARNING,
                "Wi-Fi change for mat %s: mat reported %s",
                job.mac,
                " ".join(f"{k}={v}" for k, v in job.mat_report.items()),
            )
            if not res.get("saved"):
                reason, hint = _JOIN_FAILURES.get(
                    str(res.get("error_code") or ""), _JOIN_FAILURES["wifi_connect_failed"]
                )
                code = str(res.get("error_code") or "wifi_connect_failed")
                for key, label in (("wifi_rc", "join"), ("dhcp_rc", "DHCP"), ("dns_rc", "lookup"),
                                   ("probe_rc", "probe"), ("ws_rc", "setup")):
                    if res.get(key):
                        reason += f" (mat {label} {res[key]})"
                        break
                if code != "wifi_save_failed":
                    reason += _NOT_CHANGED
                raise WifiChangeError(code, reason, hint)
            if res.get("trial_stamp"):
                self._hub_now(hub).wifi_remote.watch_bluetooth(job.mac, res["trial_stamp"])
                job.deadline_at = time.time() + REPORT_WAIT_S
                await self._watch_trial(job)
                return
            saved_at = time.time()
            job.stage = "waiting_checkin"
            job.label = "The mat is restarting; waiting for it to check in from the new network"
            job.deadline_at = saved_at + CHECKIN_WAIT_S
            _LOGGER.info("Wi-Fi change for mat %s saved; waiting for its check-in", job.mac)
            deadline = time.monotonic() + CHECKIN_WAIT_S
            while time.monotonic() < deadline:
                now_hub = self._hub_now(hub)  # a reload replaces the hub; the new one holds the check-ins
                cur = now_hub.devices.get(job.mac) if now_hub is not None else None
                if cur is not None and cur.last_seen >= saved_at:
                    job.ip = cur.last_ip
                    job.state, job.stage = DONE, "done"
                    job.label = "The mat checked in from its new network"
                    job.deadline_at = None
                    job.finished_at = time.time()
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
            code, message, _advice = classify_onboarding_error(exc, "the Wi-Fi change")
            hint = {
                "auth_required": "Run the Setup Wizard for this mat again.",
                "auth_rejected": "OpenThings does not hold this mat's current key. Run the Setup Wizard for this mat again.",
            }.get(code, "Try again. If it keeps failing, copy the report and open an issue.")
            if code == "ble_timeout":
                # Only reached once the mat was connected: the link dropped mid-change.
                message = (
                    f"Home Assistant connected to the mat, but the Bluetooth link dropped "
                    f"{_span(time.monotonic() - asked_at)} after the request, before the mat confirmed the change."
                )
                hint = (
                    "The mat may still have switched network: wait 3 minutes and check whether it appears "
                    "again. If not, try again."
                )
            self._fail(job, code, _scrub(message, password), hint)

    @staticmethod
    def _fail(job: WifiChangeJob, code: str, message: str, hint: str) -> None:
        job.state, job.stage = FAILED, "failed"
        job.error_code, job.error, job.hint = code, message, hint
        job.label = "Wi-Fi change stopped"
        job.deadline_at = None
        job.finished_at = job.finished_at or time.time()
        _LOGGER.warning("Wi-Fi change for mat %s stopped: %s (%s)", job.mac, message, code)
