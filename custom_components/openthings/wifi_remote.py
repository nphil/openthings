"""Move a mat to another Wi-Fi network over its encrypted check-in, with no Bluetooth (firmware 115 and newer).

The mat is online and checking in, so the new network name and password ride on a TLS reply in
``X-Yow-Wifi``. The mat checks the proof, keeps the change in memory until the sync is over, then
tries the new network, saves it next to the old one and only counts it as done when it has
checked in to this hub from there. If anything fails it goes back to the old network by itself
and reports why in a signed upload (``YWFS``) at the next check-in.

Entry point (what a card, a service or a wizard calls on ``hub.wifi_remote``):

* ``request(mac, ssid, password)``: start a change; returns ``status``. Raises ``WifiRemoteError``.
* ``status(mac)``: ``state`` is ``none``, ``pending``, ``moved`` or ``failed`` with a plain
  ``message``; never holds the password.
* ``cancel(mac)``: stop offering the change (a mat that already took it is not affected).

Flow, per mat:

1. ``request`` keeps the new credentials as *pending*, in memory only: a Home Assistant restart
   forgets a change that has not been taken, and the password is never written to a file, a log
   line, a status or the support report.
2. Any TLS reply can carry ``X-Yow-Wifi``. A card job offers once, then waits for the
   signed result unless the mat explicitly asks for a clock retry. Direct requests
   without a watching job retry at most once per ``OFFER_INTERVAL_S``. A Bluetooth
   trial is only watched: the mat supplied the stamp, so it needs no header.
3. The mat's signed report decides: *moved* clears the request, anything else ends it with the
   reason (a clock problem is retried up to ``MAX_CLOCK_RETRIES`` times). The old network stays
   saved on the mat in every case.

Header (``X-Yow-Wifi``, hex of): ``u32 ts LE | u8 version=1 | u8 n | cipher[n] | u64 tag LE``.
The plain text is ``[len ssid][ssid][len password][password]`` (ssid 1..32 bytes, password empty
or 8..64 bytes). The cipher is the plain text XOR a SipHash-2-4 keystream: block ``b`` is
``SipHash(admin_key, "YWK1" + u32 ts LE + u32 b LE)`` as u64 LE. The tag is
``SipHash(admin_key, "YWF1" + ts + version + n + cipher)``. ``admin_key`` is
``calibration.admin_key(mac, secret)``, derived by the mat itself from its own hardware secret.

Report (20 bytes): ``"YWFS" | 1 | outcome | wifi_code | dhcp_code | u32 ts of the proof | u64 tag``
with the tag over the first 12 bytes under the admin key.
"""

from __future__ import annotations

import hmac
import logging
import struct
import time
from typing import Any

from .calibration import admin_key, siphash24
from .const import MODEL_WSM02, WIFI_REMOTE_MIN_FIRMWARE, normalize_mac

_LOGGER = logging.getLogger(__name__)

REPORT_MAGIC = b"YWFS"
REPORT_LEN = 20
OFFER_INTERVAL_S = 150
# Offers the mat never answered before the hub gives up (about 15 minutes of check-ins). A mat
# that lost power mid-change reports after it settles, so this also ends a mat that went away.
MAX_UNANSWERED_OFFERS = 6
MAX_CLOCK_RETRIES = 3
MAX_SENT_STAMPS = 32

# Outcome byte of the mat's report (firmware `admin_v112.h`).
MOVED = 1
OUTCOMES = {
    1: "moved",
    2: "proof_rejected",
    3: "write_failed",
    4: "clock_off",
    5: "bad_format",
    6: "join_failed",
    7: "no_dhcp",
    8: "hub_unreachable",
    9: "lost",
    10: "interrupted",
}
# Detail of `join_failed`: the stock Wi-Fi result code the mat saw on the new network.
JOIN_DETAILS = {
    2: "the key was rejected; check the password",
    3: "the mat could not find the network or authenticate",
}
_MESSAGES = {
    "proof_rejected": "The mat did not accept the request. Nothing was changed.",
    "write_failed": "The mat could not save the network. It stayed on its old network.",
    "clock_off": "The mat's clock was not right for the request. Nothing was changed.",
    "bad_format": "The mat could not read the network name or password. Nothing was changed.",
    "join_failed": "The mat could not join the new network, so it stayed on its old one.",
    "no_dhcp": "The mat joined the new network but got no address from the router, so it stayed on its old network.",
    "hub_unreachable": "The mat joined the new network but could not reach this hub from there, so it went back to its old network. The new network needs to reach Home Assistant.",
    "lost": "The mat could not stay on the new network and is back on its old one.",
    "interrupted": "The bed was occupied or the check-in was interrupted. Try again with the bed empty.",
    "no_answer": "The mat did not answer after several check-ins. Nothing was changed on the Home Assistant side; try again.",
}

NONE, PENDING, MOVED_STATE, FAILED = "none", "pending", "moved", "failed"


class WifiRemoteError(Exception):
    """A refused request: a short code and a plain message (never the password)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def wifi_proof(key: bytes, ts: int, ssid: bytes, password: bytes) -> str:
    """The `X-Yow-Wifi` header value for one change (format in the module docstring)."""
    plain = bytes([len(ssid)]) + ssid + bytes([len(password)]) + password
    ts &= 0xFFFFFFFF
    stream = b"".join(
        struct.pack("<Q", siphash24(key, b"YWK1" + struct.pack("<II", ts, block)))
        for block in range((len(plain) + 7) // 8)
    )
    cipher = bytes(a ^ b for a, b in zip(plain, stream))
    head = struct.pack("<I", ts) + bytes([1, len(cipher)]) + cipher
    return (head + struct.pack("<Q", siphash24(key, b"YWF1" + head))).hex()


def supports_wifi_remote(dev: Any) -> bool:
    return (
        dev is not None
        and dev.model == MODEL_WSM02
        and bool(getattr(dev, "secret", ""))
        and WIFI_REMOTE_MIN_FIRMWARE <= int(dev.firmware_version or 0) < 1000
    )


def _clean(ssid: str, password: str) -> tuple[bytes, bytes]:
    try:
        raw_ssid, raw_pass = str(ssid).encode("utf-8"), str(password).encode("utf-8")
    except UnicodeError as err:  # lone surrogates
        raise WifiRemoteError("bad_network", "The network name or password has a character that cannot be sent.") from err
    if not 1 <= len(raw_ssid) <= 32:
        raise WifiRemoteError("bad_ssid", "A Wi-Fi network name is 1 to 32 bytes long.")
    if raw_pass and not 8 <= len(raw_pass) <= 64:
        raise WifiRemoteError("bad_password", "A Wi-Fi password is 8 to 64 characters, or empty for an open network.")
    return raw_ssid, raw_pass


class WifiRemoteManager:
    """Pending Wi-Fi changes of one hub. Memory only; see the module docstring."""

    def __init__(self, hub: Any) -> None:
        self._hub = hub
        self._pending: dict[str, dict[str, Any]] = {}
        # mac -> last finished change: state, outcome, ssid (never the password), time
        self._last: dict[str, dict[str, Any]] = {}

    def request(self, mac: str, ssid: str, password: str, reason: str = "user") -> dict[str, Any]:
        """Start (or replace) a change for a mat. Returns `status`. Raises `WifiRemoteError`."""
        norm = normalize_mac(mac)
        dev = self._hub.devices.get(norm)
        if dev is None:
            raise WifiRemoteError("not_found", "That mat is not set up in OpenThings.")
        if dev.model != MODEL_WSM02:
            raise WifiRemoteError("unsupported", "Only the sleep mat changes its Wi-Fi this way.")
        if not WIFI_REMOTE_MIN_FIRMWARE <= int(dev.firmware_version or 0) < 1000:
            raise WifiRemoteError(
                "firmware_too_old",
                f"The mat needs firmware {WIFI_REMOTE_MIN_FIRMWARE} or newer to change its Wi-Fi over the network.",
            )
        if not dev.secret:
            raise WifiRemoteError("no_secret", "OpenThings has no device secret for this mat.")
        raw_ssid, raw_pass = _clean(ssid, password)
        self._pending[norm] = {
            "ssid": raw_ssid,
            "password": raw_pass,
            "started": time.time(),
            "reason": reason,
            "sent": [],
            "last_ts": 0,
            "offered_at": 0.0,
            "unanswered": 0,
            "clock_retries": 0,
        }
        _LOGGER.info("Wi-Fi change queued mac=%s", norm)
        return self.status(norm)

    def watch_bluetooth(self, mac: str, stamp: int) -> None:
        """A 116 Bluetooth trial also ends with a signed report. Never offer a header for it."""
        self._pending[mac] = {"ssid": b"", "started": time.time(), "sent": [stamp], "reason": "bluetooth"}

    def cancel(self, mac: str) -> None:
        self._pending.pop(normalize_mac(mac), None)

    def status(self, mac: str) -> dict[str, Any]:
        """What a card may show. Holds the network name of a pending change, never the password."""
        norm = normalize_mac(mac)
        rec = self._pending.get(norm)
        if rec is not None:
            return {
                "state": PENDING,
                "ssid": rec["ssid"].decode("utf-8", "replace"),
                "started_at": rec["started"],
                "offers": len(rec["sent"]),
            }
        return dict(self._last.get(norm) or {"state": NONE})

    def header_for(self, dev: Any) -> str | None:
        """The `X-Yow-Wifi` value for the next TLS response to this mat, or None."""
        rec = self._pending.get(dev.mac)
        if rec is None or rec["reason"] == "bluetooth" or not supports_wifi_remote(dev):
            return None
        # The empty-bed check at button press can be several minutes old.
        from .wifi_change import bed_occupied

        if bed_occupied(self._hub, dev.mac):
            return None
        # Do not send a second change while waiting for this trial's outcome.
        if rec["reason"] == "card" and rec["unanswered"]:
            return None
        now = time.time()
        if now - rec["offered_at"] < OFFER_INTERVAL_S:
            return None
        if rec["unanswered"] >= MAX_UNANSWERED_OFFERS:
            self._finish(dev.mac, FAILED, "no_answer", rec)
            return None
        key = admin_key(dev.mac, dev.secret)
        if not key:
            return None
        rec["offered_at"] = now
        rec["unanswered"] += 1
        # A newer time stamp every time: the mat ignores a proof that is not newer than the last.
        ts = max(int(now), rec["last_ts"] + 1)
        rec["last_ts"] = ts
        rec["sent"] = (rec["sent"] + [ts])[-MAX_SENT_STAMPS:]
        return wifi_proof(key, ts, rec["ssid"], rec["password"])

    def handle_report(self, dev: Any, body: bytes) -> None:
        """Take the mat's signed `YWFS` upload. A wrong size, version or tag is dropped quietly."""
        if len(body) != REPORT_LEN or body[:4] != REPORT_MAGIC or body[4] != 1:
            _LOGGER.warning("Wi-Fi report from mat=%s dropped (unknown format)", dev.mac)
            return
        key = admin_key(dev.mac, dev.secret)
        want = struct.pack("<Q", siphash24(key, body[:12])) if key else b""
        if not want or not hmac.compare_digest(want, body[12:]):
            _LOGGER.warning("Wi-Fi report from mat=%s dropped (not signed by this mat)", dev.mac)
            return
        rec = self._pending.get(dev.mac)
        outcome, wifi_code, dhcp_code = body[5], body[6], body[7]
        ts = struct.unpack_from("<I", body, 8)[0]
        if rec is None or ts not in rec["sent"]:
            return  # an old report, or one for a proof this hub did not send
        rec["unanswered"] = 0
        name = OUTCOMES.get(outcome, f"unknown_{outcome}")
        if outcome == MOVED:
            self._finish(dev.mac, MOVED_STATE, name, rec)
            return
        if name == "clock_off" and rec["reason"] != "bluetooth" and rec["clock_retries"] < MAX_CLOCK_RETRIES:
            rec["clock_retries"] += 1
            rec["offered_at"] = 0.0  # offer again at once with a fresh time stamp
            return
        detail = ""
        if name == "join_failed":
            detail = JOIN_DETAILS.get(wifi_code, "")
        self._finish(dev.mac, FAILED, name, rec, detail=detail, reply=outcome, wifi_code=wifi_code, dhcp_code=dhcp_code)

    def _finish(self, mac: str, state: str, outcome: str, rec: dict[str, Any], **extra: Any) -> None:
        self._pending.pop(mac, None)
        result: dict[str, Any] = {
            "state": state,
            "outcome": outcome,
            "ssid": rec["ssid"].decode("utf-8", "replace"),
            "finished_at": time.time(),
        }
        if state == FAILED:
            message = _MESSAGES.get(outcome, "The mat reported an unknown result. Check its current network.")
            notes = [extra.pop("detail", "")]
            if "reply" in extra:
                notes.append(f"mat reply {extra['reply']}")
                if outcome == "join_failed":
                    notes.append(f"join {extra['wifi_code']}")
                elif outcome == "no_dhcp":
                    notes.append(f"DHCP {extra['dhcp_code']}")
            detail = "; ".join(filter(None, notes))
            result["message"] = f"{message} ({detail})" if detail else message
            result.update({k: v for k, v in extra.items() if v})
        else:
            result["message"] = "The mat is on the new network."
        self._last[mac] = result
        _LOGGER.info("Wi-Fi change mat=%s finished state=%s outcome=%s", mac, state, outcome)
        notify = getattr(self._hub, "_notify_update", None)
        if callable(notify):
            notify(mac)
