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

1. ``request`` keeps the new credentials as *pending*. The password lives in memory only: it is
   never written to a file, a log line, a status or the support report. The bookkeeping (network
   name, offer stamps and counts) is saved, so after a Home Assistant restart a change the mat
   may already have taken still finishes when its report arrives (state ``pending`` with
   ``resumed``; no further offer, because the password is gone). A change that had not been
   offered yet is dropped at the restart and says so (outcome ``restarted``).
2. Any TLS reply can carry ``X-Yow-Wifi``. A card job offers once, then waits for the
   signed result unless the mat explicitly asks for a clock retry. Direct requests
   without a watching job retry at most once per ``OFFER_INTERVAL_S``. A Bluetooth
   trial is only watched: the mat supplied the stamp, so it needs no header.
3. The mat's signed report decides: *moved* clears the request, anything else ends it with the
   reason (a clock problem is retried up to ``MAX_CLOCK_RETRIES`` times). The old network stays
   saved on the mat in every case.

Every step is logged at INFO without the network name or password: a change queued, an offer put
on a response (mat, offer number, time stamp, request path), an offer withheld (why, once per
reason), every report that arrives (outcome, codes, whether it matched an offer) and the end.
``status`` carries the last confirmed step (``step``, ``offers``, ``offered_at``, ``report_at``).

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
from .const import DOMAIN, MODEL_WSM02, WIFI_REMOTE_MIN_FIRMWARE, normalize_mac

try:
    from homeassistant.helpers.storage import Store
except ImportError:  # pragma: no cover - allows standalone hub testing
    Store = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.wifi_remote"
STORAGE_VERSION = 1
# Pending changes (with their password) live here, so an integration reload hands them to the new hub.
# Home Assistant memory only: a restart forgets the password and keeps just the saved bookkeeping.
PENDING_KEY = f"{DOMAIN}_wifi_pending"
# After a restart a change the mat may have taken waits this long for its report, then ends.
RESUME_WAIT_S = 900
# No pending change outlives this, whoever serves it: 5 minutes for the first offer plus 15 for the
# report (the card job's own limits) and some slack. Checked before any offer and on every status read.
PENDING_MAX_S = 1500
# A finished change stays adoptable this long by a card that was not watching when the mat reported.
RECENT_RESULT_S = 3600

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
    11: "radio_busy",  # firmware 119: the stock radio request failed, no join was tried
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
    "radio_busy": "The mat's Wi-Fi radio was busy and could not start the test, so nothing was changed and it stayed on its old network.",
    "interrupted": "The bed was occupied or the check-in was interrupted. Try again with the bed empty.",
    "no_answer": "The mat did not answer after several check-ins. Nothing was changed on the Home Assistant side; try again.",
    "restarted": "Home Assistant restarted before the mat took the change. Nothing was changed; start it again.",
    "no_report": "No result arrived from the mat in time. The network change is unconfirmed; check the mat's current network before trying again.",
    "no_checkin": "The mat did not check in over the encrypted connection in time, so nothing was sent. Try again.",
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
    """Pending Wi-Fi changes of one hub. The password stays in memory; see the module docstring."""

    def __init__(self, hub: Any) -> None:
        self._hub = hub
        self._store: Any = (
            Store(hub.hass, STORAGE_VERSION, STORAGE_KEY)
            if (getattr(hub, "hass", None) is not None and Store is not None)
            else None
        )
        hass = getattr(hub, "hass", None)
        self._pending: dict[str, dict[str, Any]] = (
            hass.data.setdefault(PENDING_KEY, {}) if isinstance(getattr(hass, "data", None), dict) else {}
        )
        # mac -> last finished change: state, outcome, ssid (never the password), time
        self._last: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self._changed = False  # a restart decided something the file does not say yet

    # ---- persistence: bookkeeping only, never the password ---------------------------------

    async def async_load(self) -> None:
        """Take back what a restart interrupted. A change the mat may have taken waits for its report."""
        if self._store is None:
            return
        data = await self._store.async_load()
        if not isinstance(data, dict):
            return
        self._restore(data)
        if self._changed:
            # Write what the restart decided at once, with its own time, so another restart reads it back
            # instead of deciding again.
            self._changed = False
            await self._store.async_save(self._payload())

    def _restore(self, data: dict[str, Any]) -> None:
        for mac, rec in (data.get("last") or {}).items():
            if mac in self._hub.devices and isinstance(rec, dict):
                self._last[mac] = dict(rec)
        for mac, rec in (data.get("pending") or {}).items():
            if mac in self._pending or mac not in self._hub.devices or not isinstance(rec, dict):
                continue  # a reload keeps the live record, password included
            ssid = str(rec.get("ssid") or "")
            sent = [int(t) for t in rec.get("sent") or []][-MAX_SENT_STAMPS:]
            if not sent:
                self._last[mac] = {
                    "state": FAILED,
                    "outcome": "restarted",
                    "ssid": ssid,
                    "finished_at": time.time(),
                    "message": _MESSAGES["restarted"],
                    "offers": 0,
                }
                self._changed = True
                _LOGGER.info("Wi-Fi change mat=%s dropped at restart: it had not been offered yet", mac)
                continue
            expires_at = float(rec.get("expires_at") or 0)
            if expires_at and time.time() >= expires_at:
                # Already past its limit when Home Assistant came back: it ends now, not RESUME_WAIT_S later.
                self._last[mac] = {
                    "state": FAILED,
                    "outcome": "no_report",
                    "ssid": ssid,
                    "finished_at": expires_at,
                    "message": _MESSAGES["no_report"],
                    "offers": int(rec.get("offers") or 0),
                }
                self._changed = True
                _LOGGER.info("Wi-Fi change mat=%s expired while Home Assistant was down", mac)
                continue
            self._pending[mac] = {
                "ssid": ssid.encode("utf-8"),
                "password": b"",
                "resumed": True,
                "resume_until": time.time() + RESUME_WAIT_S,
                "expires_at": expires_at or time.time() + RESUME_WAIT_S,
                "trial": bool(rec.get("trial")),
                "started": float(rec.get("started") or 0),
                "reason": str(rec.get("reason") or ""),
                "sent": sent,
                "last_ts": max(int(rec.get("last_ts") or 0), sent[-1]),
                "offered_at": float(rec.get("offered_at") or 0),
                "unanswered": int(rec.get("unanswered") or 0),
                "clock_retries": int(rec.get("clock_retries") or 0),
                "offers": int(rec["offers"]) if "offers" in rec else len(sent),
                "report_at": float(rec.get("report_at") or 0),
                "report": str(rec.get("report") or ""),
                "withheld": "",
            }
            _LOGGER.info(
                "Wi-Fi change mat=%s resumed after restart: waiting for the mat's report (offers=%d)",
                mac,
                self._pending[mac]["offers"],
            )
        self._dirty = False

    def _payload(self) -> dict[str, Any]:
        keep = (
            "started", "reason", "sent", "last_ts", "offered_at", "unanswered", "clock_retries", "offers",
            "report_at", "report", "expires_at", "trial",
        )
        return {
            "pending": {
                mac: {"ssid": rec["ssid"].decode("utf-8", "replace"), **{k: rec[k] for k in keep if k in rec}}
                for mac, rec in self._pending.items()
            },
            "last": {mac: dict(rec) for mac, rec in self._last.items()},
        }

    def _save(self) -> None:
        if self._store is not None:
            self._dirty = True
            self._store.async_delay_save(self._payload, 1.0)

    async def async_flush(self) -> None:
        """Write at stop, but only if something changed this run."""
        if self._store is not None and self._dirty:
            self._dirty = False
            await self._store.async_save(self._payload())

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
            "resumed": False,
            "started": time.time(),
            "expires_at": time.time() + PENDING_MAX_S,
            "trial": False,
            "reason": reason,
            "sent": [],
            "last_ts": 0,
            "offered_at": 0.0,
            "unanswered": 0,
            "clock_retries": 0,
            "offers": 0,
            "report_at": 0.0,
            "report": "",
            "withheld": "",
        }
        self._save()
        _LOGGER.info("Wi-Fi change queued mat=%s reason=%s firmware=%s", norm, reason, dev.firmware_version)
        return self.status(norm)

    def watch_bluetooth(self, mac: str, stamp: int) -> None:
        """A 116 Bluetooth trial also ends with a signed report. Never offer a header for it.

        The trial itself is what reached the mat (`trial`), so the change waits for the report at once;
        the offer count stays 0 because no `X-Yow-Wifi` header was involved.
        """
        self._pending[mac] = {
            "ssid": b"",
            "password": b"",
            "resumed": False,
            "started": time.time(),
            "expires_at": time.time() + PENDING_MAX_S,
            "trial": True,
            "sent": [stamp],
            "last_ts": stamp,
            "offered_at": 0.0,
            "unanswered": 0,
            "clock_retries": 0,
            "offers": 0,
            "report_at": 0.0,
            "report": "",
            "withheld": "",
            "reason": "bluetooth",
        }
        self._save()
        _LOGGER.info("Wi-Fi change mat=%s watching the mat's Bluetooth trial (stamp=%d)", mac, stamp)

    def cancel(self, mac: str) -> None:
        if self._pending.pop(normalize_mac(mac), None) is not None:
            self._save()

    def status(self, mac: str) -> dict[str, Any]:
        """What a card may show. Holds the network name of a pending change, never the password.

        ``step`` is the last step confirmed: ``queued`` (nothing offered yet), ``offered`` (an
        offer went out, no report yet), ``reported`` (the mat answered, the job goes on) or
        ``resumed`` (Home Assistant restarted after an offer; only the report is awaited) or
        ``trial`` (a Bluetooth trial reached the mat; only the report is awaited). ``delivered``
        says whether anything reached the mat: an encrypted offer or a Bluetooth trial.
        """
        norm = normalize_mac(mac)
        rec = self._pending.get(norm)
        if rec is not None and self._expired(norm, rec):
            rec = None
        if rec is not None:
            trial = bool(rec.get("trial"))
            step = (
                "resumed" if rec["resumed"] else "reported" if rec["report_at"] else "trial" if trial
                else "offered" if rec["offers"] else "queued"
            )
            return {
                "state": PENDING,
                "ssid": rec["ssid"].decode("utf-8", "replace"),
                "started_at": rec["started"],
                "offers": rec["offers"],
                "offered_at": rec["offered_at"] or None,
                "report_at": rec["report_at"] or None,
                "report": rec["report"],
                "step": step,
                "trial": trial,
                "delivered": bool(rec["offers"] or trial),
                "withheld": rec["withheld"],
                "resumed": rec["resumed"],
            }
        return dict(self._last.get(norm) or {"state": NONE})

    def _expired(self, mac: str, rec: dict[str, Any]) -> bool:
        """End a change that was cancelled while no hub served, ran past its absolute limit, or whose
        resumed wait ran out. Independent of any job: whichever hub looks first settles it."""
        if rec.get("cancelled"):
            self._pending.pop(mac, None)
            self._save()
            return True
        now = time.time()
        if now >= rec.get("expires_at", float("inf")) or (rec["resumed"] and now >= rec.get("resume_until", 0)):
            self._finish(mac, FAILED, "no_report" if rec["offers"] or rec.get("trial") else "no_checkin", rec)
            return True
        return False

    def _withhold(self, dev: Any, rec: dict[str, Any], why: str) -> None:
        """Say once per reason why no offer goes out (header_for runs on every response)."""
        if rec["withheld"] != why:
            rec["withheld"] = why
            _LOGGER.info("Wi-Fi change offer withheld mat=%s reason=%s offers=%d", dev.mac, why, rec["offers"])

    def header_for(self, dev: Any, via: str = "") -> str | None:
        """The `X-Yow-Wifi` value for the next TLS response to this mat, or None.

        `via` is the request path the response answers (for the log only).
        """
        rec = self._pending.get(dev.mac)
        if rec is None or self._expired(dev.mac, rec):
            return None  # nothing past its limit is ever delivered
        if rec["reason"] == "bluetooth" or not supports_wifi_remote(dev):
            return None
        if rec["resumed"]:
            # The password did not survive the restart: nothing left to offer, only the report to take.
            self._withhold(dev, rec, "resumed_report_only")
            return None
        # The empty-bed check at button press can be several minutes old.
        from .wifi_change import bed_occupied

        if bed_occupied(self._hub, dev.mac):
            self._withhold(dev, rec, "bed_occupied")
            return None
        # Do not send a second change while waiting for this trial's outcome.
        if rec["reason"] == "card" and rec["unanswered"]:
            self._withhold(dev, rec, "waiting_for_report")
            return None
        now = time.time()
        if now - rec["offered_at"] < OFFER_INTERVAL_S:
            self._withhold(dev, rec, "interval")
            return None
        if rec["unanswered"] >= MAX_UNANSWERED_OFFERS:
            self._finish(dev.mac, FAILED, "no_answer", rec)
            return None
        key = admin_key(dev.mac, dev.secret)
        if not key:
            self._withhold(dev, rec, "no_admin_key")
            return None
        rec["offered_at"] = now
        rec["unanswered"] += 1
        rec["offers"] += 1
        rec["withheld"] = ""
        # A newer time stamp every time: the mat ignores a proof that is not newer than the last.
        ts = max(int(now), rec["last_ts"] + 1)
        rec["last_ts"] = ts
        rec["sent"] = (rec["sent"] + [ts])[-MAX_SENT_STAMPS:]
        self._save()
        _LOGGER.info("Wi-Fi change offered mat=%s offer=%d ts=%d via=%s", dev.mac, rec["offers"], ts, via or "?")
        return wifi_proof(key, ts, rec["ssid"], rec["password"])

    def handle_report(self, dev: Any, body: bytes) -> None:
        """Take the mat's signed `YWFS` upload. A wrong size, version or tag is dropped with a warning."""
        if len(body) != REPORT_LEN or body[:4] != REPORT_MAGIC or body[4] != 1:
            _LOGGER.warning("Wi-Fi report from mat=%s dropped (unknown format, %d bytes)", dev.mac, len(body))
            return
        key = admin_key(dev.mac, dev.secret)
        want = struct.pack("<Q", siphash24(key, body[:12])) if key else b""
        if not want or not hmac.compare_digest(want, body[12:]):
            _LOGGER.warning("Wi-Fi report from mat=%s dropped (not signed by this mat)", dev.mac)
            return
        rec = self._pending.get(dev.mac)
        outcome, wifi_code, dhcp_code = body[5], body[6], body[7]
        ts = struct.unpack_from("<I", body, 8)[0]
        name = OUTCOMES.get(outcome, f"unknown_{outcome}")
        _LOGGER.info(
            "Wi-Fi report received mat=%s outcome=%s(%d) wifi_code=%d dhcp_code=%d ts=%d pending=%s",
            dev.mac, name, outcome, wifi_code, dhcp_code, ts, rec is not None,
        )
        if rec is None or ts not in rec["sent"]:
            # An old report, or one for a proof this hub did not send.
            _LOGGER.info(
                "Wi-Fi report mat=%s ignored: %s",
                dev.mac,
                "no change is pending" if rec is None else f"ts {ts} was not offered by this hub (offered {rec['sent'][-3:]})",
            )
            return
        rec["unanswered"] = 0
        rec["report_at"] = time.time()
        rec["report"] = name
        self._save()
        if outcome == MOVED:
            self._finish(dev.mac, MOVED_STATE, name, rec)
            return
        if name == "clock_off" and rec["reason"] != "bluetooth" and rec["clock_retries"] < MAX_CLOCK_RETRIES:
            rec["clock_retries"] += 1
            rec["offered_at"] = 0.0  # offer again at once with a fresh time stamp
            _LOGGER.info("Wi-Fi change mat=%s: the mat's clock was off, offering again (%d of %d)", dev.mac, rec["clock_retries"], MAX_CLOCK_RETRIES)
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
            "offers": rec["offers"],
            "offered_at": rec["offered_at"] or None,
            "report_at": rec["report_at"] or None,
            "step": "reported" if rec["report_at"] else ("trial" if rec.get("trial") else "offered" if rec["offers"] else "queued"),
            "trial": bool(rec.get("trial")),
            "delivered": bool(rec["offers"] or rec.get("trial")),
        }
        if state == MOVED_STATE:
            dev = self._hub.devices.get(mac)
            result["ip"] = str(getattr(dev, "last_ip", "") or "")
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
        self._save()
        _LOGGER.info("Wi-Fi change mat=%s finished state=%s outcome=%s offers=%d", mac, state, outcome, rec["offers"])
        notify = getattr(self._hub, "_notify_update", None)
        if callable(notify):
            notify(mac)
