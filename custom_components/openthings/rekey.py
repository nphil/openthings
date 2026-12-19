"""Change the Bluetooth key of a mat over its encrypted check-in (firmware 112 and newer).

Why: some mats keep a Bluetooth key the hub does not hold (for example the original account
pairing), so every Bluetooth login fails with WPP error -6. A mat on firmware 112 takes a new key
from the hub, delivered in the TLS response header ``X-Yow-Kl`` with a SipHash proof under the
mat's live key, writes it with the same stock setter the Bluetooth command uses, and reports the
outcome at its next check-in as a small signed upload (``YRKS``).

Flow, per mat:

1. ``request`` makes a random key and keeps it as *pending*; the hub's own record
   (``kl_secret``) is not touched yet.
2. Every response to the mat carries ``X-Yow-Kl`` (fresh time stamp, so the mat never sees the
   same proof twice) once the hub has delivered the live key at least once in this run.
3. The mat's signed report says applied: only then the hub switches ``kl_secret`` (and the
   configuration entry) to the new key and drops the pending one. Any other outcome keeps the
   old key and retries, up to ``MAX_FAILURE_REPORTS`` reports.

The key never appears in a log line, an error text, the support report, diagnostics or any
status this module returns. It is stored only in this module's private Home Assistant file and
in the configuration entry (next to the current key), like the key it replaces.
"""

from __future__ import annotations

import hmac
import logging
import secrets
import struct
import time
from typing import Any

from .calibration import derive_live_key, rekey_proof, siphash24
from .const import (
    CONF_DEVICES,
    CONF_KL_SECRET,
    DOMAIN,
    MODEL_WSM02,
    REKEY_MIN_FIRMWARE,
    normalize_mac,
)

try:
    from homeassistant.helpers.storage import Store
except ImportError:  # pragma: no cover - allows standalone hub testing
    Store = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.rekey"
STORAGE_VERSION = 1
REPORT_MAGIC = b"YRKS"
REPORT_LEN = 20
MAX_SENT_STAMPS = 32  # proofs sent per pending key that a report may still refer to
MAX_FAILURE_REPORTS = 5  # failed outcomes the mat may report before the hub stops trying

# Outcome byte of the mat's report (firmware `admin_v112.h`).
OUTCOMES = {
    1: "applied",
    2: "proof_rejected",
    3: "write_failed",
    4: "clock_off",
    5: "bad_format",
}
APPLIED = 1

NONE, PENDING, FAILED, CONFIRMED = "none", "pending", "failed", "confirmed"


class RekeyError(Exception):
    """A refused request: a short code and a plain message (never the key)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _eligible(dev: Any) -> bool:
    return (
        dev is not None
        and dev.model == MODEL_WSM02
        and bool(dev.secret)
        and dev.firmware_version is not None
        and int(dev.firmware_version) >= REKEY_MIN_FIRMWARE
    )


class RekeyManager:
    """Pending and confirmed Bluetooth key changes of one hub."""

    def __init__(self, hub: Any) -> None:
        self._hub = hub
        self._store: Any = (
            Store(hub.hass, STORAGE_VERSION, STORAGE_KEY)
            if (getattr(hub, "hass", None) is not None and Store is not None)
            else None
        )
        # mac -> {"key", "started", "reason", "sent": [ts], "failures", "last", "state"}
        self._pending: dict[str, dict[str, Any]] = {}
        # mac -> time of the last confirmed change
        self._confirmed: dict[str, float] = {}
        self._dirty = False

    # ---- persistence -------------------------------------------------------------------

    async def async_load(self) -> None:
        if self._store is None:
            return
        data = await self._store.async_load()
        if not isinstance(data, dict):
            return
        for mac, rec in (data.get("pending") or {}).items():
            key = str(rec.get("key") or "")
            if mac in self._hub.devices and _valid_key(key):
                dev = self._hub.devices[mac]
                if dev.kl_secret == key:
                    continue  # the hub switched, but the file was not cleaned before a restart
                self._pending[mac] = {
                    "key": key,
                    "started": float(rec.get("started") or 0),
                    "reason": str(rec.get("reason") or ""),
                    "sent": [int(t) for t in rec.get("sent") or []][-MAX_SENT_STAMPS:],
                    "failures": int(rec.get("failures") or 0),
                    "last": str(rec.get("last") or ""),
                    "state": FAILED if rec.get("state") == FAILED else PENDING,
                }
        for mac, when in (data.get("confirmed") or {}).items():
            if mac in self._hub.devices:
                self._confirmed[mac] = float(when)

    def _payload(self) -> dict[str, Any]:
        return {"pending": {m: dict(r) for m, r in self._pending.items()}, "confirmed": dict(self._confirmed)}

    def _save(self) -> None:
        if self._store is not None:
            self._dirty = True
            self._store.async_delay_save(self._payload, 1.0)

    async def async_flush(self) -> None:
        """Write at stop, but only if something changed this run (the file is otherwise untouched)."""
        if self._store is not None and self._dirty:
            self._dirty = False
            await self._store.async_save(self._payload())

    # ---- requests ----------------------------------------------------------------------

    def request(self, mac: str, reason: str) -> dict[str, Any]:
        """Start (or keep) a key change for a mat; returns `status`. Raises `RekeyError`."""
        norm = normalize_mac(mac)
        dev = self._hub.devices.get(norm)
        if dev is None:
            raise RekeyError("not_found", "That mat is not set up in OpenThings.")
        if dev.model != MODEL_WSM02:
            raise RekeyError("unsupported", "Only the sleep mat has a Bluetooth key to change.")
        if dev.firmware_version is None or int(dev.firmware_version) < REKEY_MIN_FIRMWARE:
            raise RekeyError(
                "firmware_too_old",
                f"The mat needs firmware {REKEY_MIN_FIRMWARE} or newer to change its Bluetooth key "
                "over the network.",
            )
        if not dev.secret:
            raise RekeyError("no_secret", "OpenThings has no device secret for this mat.")
        rec = self._pending.get(norm)
        if rec is None:
            rec = {
                "key": secrets.token_hex(16),
                "started": time.time(),
                "reason": reason,
                "sent": [],
                "failures": 0,
                "last": "",
                "state": PENDING,
            }
            self._pending[norm] = rec
            self._confirmed.pop(norm, None)
            _LOGGER.info("Bluetooth key change queued mac=%s reason=%s", norm, reason)
        elif rec["state"] == FAILED:
            rec.update(state=PENDING, failures=0, reason=reason)
            _LOGGER.info("Bluetooth key change restarted mac=%s reason=%s", norm, reason)
        self._save()
        return self.status(norm)

    def status(self, mac: str) -> dict[str, Any]:
        """What the card and the support report may show. Never holds the key."""
        norm = normalize_mac(mac)
        rec = self._pending.get(norm)
        if rec is not None:
            return {
                "state": rec["state"],
                "reason": rec["reason"],
                "started_at": rec["started"],
                "failures": rec["failures"],
                "last_outcome": rec["last"],
            }
        if norm in self._confirmed:
            return {"state": CONFIRMED, "confirmed_at": self._confirmed[norm]}
        return {"state": NONE}

    # ---- delivery ----------------------------------------------------------------------

    def header_for(self, dev: Any, live_key_delivered: bool) -> str | None:
        """The `X-Yow-Kl` value for the next response to this mat, or None.

        Sent only on firmware 112 or newer, while a change is pending, and only after the mat has
        been given the live key (the proof is checked under it).
        """
        rec = self._pending.get(dev.mac)
        if rec is None or rec["state"] != PENDING or not live_key_delivered or not _eligible(dev):
            return None
        live = derive_live_key(dev.mac, dev.secret)
        if not live:
            return None
        # A newer time stamp every time: the mat ignores a proof that is not newer than the last.
        ts = max(int(time.time()), (rec["sent"][-1] + 1) if rec["sent"] else 0)
        rec["sent"] = (rec["sent"] + [ts])[-MAX_SENT_STAMPS:]
        self._save()
        return rekey_proof(live, ts, rec["key"])

    # ---- the mat's answer --------------------------------------------------------------

    def handle_report(self, dev: Any, body: bytes) -> None:
        """Take the mat's signed `YRKS` upload. Wrong size, version or tag is dropped quietly."""
        if len(body) != REPORT_LEN or body[:4] != REPORT_MAGIC or body[4] != 1:
            _LOGGER.warning("Bluetooth key report from mat=%s dropped (unknown format)", dev.mac)
            return
        live = derive_live_key(dev.mac, dev.secret)
        want = struct.pack("<Q", siphash24(live, body[:12])) if live else b""
        if not want or not hmac.compare_digest(want, body[12:]):
            _LOGGER.warning("Bluetooth key report from mat=%s dropped (not signed by this mat)", dev.mac)
            return
        outcome = body[5]
        ts = struct.unpack_from("<I", body, 8)[0]
        rec = self._pending.get(dev.mac)
        if rec is None:
            return
        name = OUTCOMES.get(outcome, f"unknown_{outcome}")
        if outcome == APPLIED:
            if ts not in rec["sent"]:
                _LOGGER.info("Bluetooth key report mat=%s ignored (answers a proof this hub did not send)", dev.mac)
                return
            self._confirm(dev, rec)
            return
        rec["failures"] += 1
        rec["last"] = name
        if rec["failures"] >= MAX_FAILURE_REPORTS:
            rec["state"] = FAILED
        _LOGGER.warning(
            "Bluetooth key change mat=%s not applied outcome=%s failures=%d state=%s",
            dev.mac,
            name,
            rec["failures"],
            rec["state"],
        )
        self._save()

    def _confirm(self, dev: Any, rec: dict[str, Any]) -> None:
        key = rec["key"]
        dev.kl_secret = key
        self._persist_entry(dev.mac, key)
        self._pending.pop(dev.mac, None)
        self._confirmed[dev.mac] = time.time()
        self._save()
        _LOGGER.info("Bluetooth key change confirmed by the mat mac=%s", dev.mac)
        notify = getattr(self._hub, "_notify_update", None)
        if callable(notify):
            notify(dev.mac)

    def _persist_entry(self, mac: str, key: str) -> None:
        """Write the confirmed key next to the device in the configuration entry."""
        hass = getattr(self._hub, "hass", None)
        if hass is None:
            return
        for entry in hass.config_entries.async_entries(DOMAIN):
            if getattr(entry, "runtime_data", None) is not self._hub:
                continue
            devices = [dict(d) for d in entry.options.get(CONF_DEVICES, [])]
            for cfg in devices:
                if normalize_mac(cfg.get("mac", "")) == mac:
                    cfg[CONF_KL_SECRET] = key
            hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_DEVICES: devices})
            return


def _valid_key(key: str) -> bool:
    return len(key) == 32 and all(c in "0123456789abcdef" for c in key)


def note_auth_rejected(hass: Any, address: str, used_secret: str) -> None:
    """A Bluetooth login was rejected with WPP error -6: queue a key change for that mat.

    Does nothing (quietly) when no mat matches, the mat is older than firmware 112, or the key
    that failed was one the person typed rather than the one the hub holds.
    """
    try:
        norm = normalize_mac(address)
        for entry in hass.config_entries.async_entries(DOMAIN):
            hub = getattr(entry, "runtime_data", None)
            manager = getattr(hub, "rekey", None)
            if not isinstance(manager, RekeyManager):
                continue
            for dev in hub.devices.values():
                if norm in (normalize_mac(dev.ble_mac), normalize_mac(dev.mac)) and dev.kl_secret == used_secret:
                    if _eligible(dev):
                        manager.request(dev.mac, "bluetooth_login_rejected")
                    return
    except Exception:  # noqa: BLE001 - a failed login must still report its own error
        _LOGGER.debug("Could not queue a Bluetooth key change", exc_info=False)
