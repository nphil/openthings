"""Instant Bluetooth wake (112+) and Bluetooth key change over the encrypted check-in (113+)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import struct
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.openthings import rekey, wifi_change
from custom_components.openthings.ble_ota import is_wpp_auth_rejected
from custom_components.openthings.calibration import (
    OP_BLE_WAKE,
    derive_live_key,
    siphash24,
)
from custom_components.openthings.const import (
    BLE_UDP_WAKE_MIN_FIRMWARE,
    DOMAIN,
    MODEL_WSM02,
    REKEY_MIN_FIRMWARE,
)
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.support_report import (
    REPORT_LOG,
    Redactor,
    build_support_report,
    install_report_log,
)

MAT = "aa:bb:cc:00:00:01"
PARTNER = "aa:bb:cc:00:00:02"
BLE = "AA:BB:CC:00:10:01"
OLD_KEY = "ab" * 16
SECRET = "s" * 32


def _hub(tmp_path: Path, *, firmware: int = REKEY_MIN_FIRMWARE, last_ip: str = "192.0.2.7") -> OpenThingsHub:
    hub = OpenThingsHub(
        None,
        lan_host="192.0.2.10",
        tls_port=8445,
        http_port=0,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {"mac": mac, "name": f"Mat {n}", "model": MODEL_WSM02, "secret": SECRET,
             "bed_id": "bed1", "bed_side": side, "ble_mac": BLE, "kl_secret": OLD_KEY}
            for n, (mac, side) in enumerate(((MAT, "left"), (PARTNER, "right")), start=1)
        ],
    )
    for dev in hub.devices.values():
        dev.firmware_version = firmware
        dev.last_ip = last_ip
    return hub


class _Udp:
    """Records what the hub sends; stands in for the UDP socket."""

    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple[str, int]]] = []

    def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
        self.sent.append((data, addr))

    def get_extra_info(self, _name: str) -> None:
        return None


# --- instant wake ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("firmware", "last_ip", "who_in_bed", "expect_udp"),
    [
        (112, "192.0.2.7", None, True),
        (200, "192.0.2.7", None, True),
        (111, "192.0.2.7", None, False),  # older firmware does not know the packet
        (112, "", None, False),  # no known address
        (112, "192.0.2.7", MAT, False),  # someone in this mat's bed
        (112, "192.0.2.7", PARTNER, False),  # someone in the partner's side of the same bed
    ],
)
def test_udp_wake_only_for_112_known_address_and_empty_bed(
    tmp_path: Path, firmware: int, last_ip: str, who_in_bed: str | None, expect_udp: bool
) -> None:
    hub = _hub(tmp_path, firmware=firmware, last_ip=last_ip)
    udp = _Udp()
    hub._udp_transport = udp
    if who_in_bed:
        hub.devices[who_in_bed].engine.in_bed = True

    sent = wifi_change.wake_for_bluetooth(hub, MAT)

    assert sent is expect_udp
    assert hub.get_pending_command(MAT) == "ble", "the check-in command stays queued as the fallback"
    assert len(udp.sent) == int(expect_udp)
    if expect_udp:
        pkt, addr = udp.sent[0]
        assert addr[0] == "192.0.2.7"
        assert len(pkt) == 36 and pkt[:4] == b"OTL1" and pkt[4] == OP_BLE_WAKE == 6
        key = derive_live_key(MAT, SECRET)
        assert struct.unpack("<Q", pkt[28:])[0] == siphash24(key, pkt[:28])


def test_wake_without_a_udp_socket_still_queues_ble(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    assert wifi_change.wake_for_bluetooth(hub, MAT) is False
    assert hub.get_pending_command(MAT) == "ble"


def test_the_fallback_command_is_dropped_once_the_mat_was_reached(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hub._udp_transport = _Udp()
    wifi_change.wake_for_bluetooth(hub, MAT)
    wifi_change.clear_wake(hub, MAT)
    assert hub.get_pending_command(MAT) is None


def test_the_waiting_text_is_honest_about_both_paths() -> None:
    assert "10 seconds" in wifi_change.WAKE_LABEL_INSTANT
    assert "4 minutes" in wifi_change.WAKE_LABEL_INSTANT, "the fallback wait is still stated"
    assert "10 seconds" not in wifi_change.WAKE_LABEL
    assert BLE_UDP_WAKE_MIN_FIRMWARE == 112


# --- the key change -------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _offer_every_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests look at one offer per response; pacing has its own test."""
    monkeypatch.setattr(rekey, "OFFER_INTERVAL_S", 0)
    monkeypatch.setattr(rekey, "MAX_UNANSWERED_OFFERS", 10_000)


def _open_headers(hub: OpenThingsHub, mac: str = MAT, *, secure: bool = True):
    nonce = "0123456789abcdef"
    hub._nonces.append(nonce)
    digest = hashlib.sha256(f"{mac}:{SECRET}:{nonce}".encode()).hexdigest()
    opened = _Req(secure=secure)
    opened.query = {"action": "new", "auth": mac, "hash": digest}
    resp = asyncio.run(hub._handle_session(opened))  # type: ignore[arg-type]
    assert "X-Yow-Live-Key" in resp.headers
    return resp


def _deliver_live_key(hub: OpenThingsHub, mac: str = MAT) -> None:
    """The mat opens its session over TLS and gets the live key; the offer starts after that."""
    assert "X-Yow-Kl" not in _open_headers(hub, mac).headers, "never in the response that brings the live key"


def _proof_parts(value: str) -> tuple[int, str, int]:
    raw = bytes.fromhex(value)
    assert len(raw) == 28 and len(value) == 56
    return struct.unpack_from("<I", raw, 0)[0], raw[4:20].hex(), struct.unpack_from("<Q", raw, 20)[0]


def _report(mac: str, outcome: int, ts: int, *, corrupt: bool = False) -> bytes:
    head = b"YRKS" + bytes([1, outcome, 0, 0]) + struct.pack("<I", ts)
    tag = siphash24(derive_live_key(mac, SECRET), head) ^ (1 if corrupt else 0)
    return head + struct.pack("<Q", tag)


class _Req:
    def __init__(self, sid: str = "", body: bytes = b"", *, secure: bool = True) -> None:
        self.secure = secure
        self.transport = None
        self.can_read_body = bool(body)
        self.query = {"type": "9"}
        self.headers = {"Session-Id": sid}
        self.content_type = "application/x-binary"
        self.remote = "192.0.2.7"
        self._body = body

    async def read(self) -> bytes:
        return self._body


def _upload(hub: OpenThingsHub, body: bytes, mac: str = MAT, *, secure: bool = True) -> bytes:
    hub._sessions["sid"] = mac
    resp = asyncio.run(hub._handle_binary_upload(_Req("sid", body, secure=secure), 0.0))  # type: ignore[arg-type]
    return resp.body if isinstance(resp.body, bytes) else bytes(resp.body)


def _close_headers(
    hub: OpenThingsHub, mac: str = MAT, *, secure: bool = True, open_secure: bool = True, valid: bool = True,
):
    sid = "unknown-session"
    if valid:
        sid = json.loads(_open_headers(hub, mac, secure=open_secure).body)["body"]["sessionid"]
    req = _Req(secure=secure)
    req.query = {"action": "delete", "sessionid": sid}
    return asyncio.run(hub._handle_session(req)).headers  # type: ignore[arg-type]


def _next_proof(hub: OpenThingsHub, mac: str = MAT) -> tuple[int, str, int]:
    headers = _close_headers(hub, mac)
    assert "X-Yow-Kl" in headers
    return _proof_parts(headers["X-Yow-Kl"])


def _pending_key(hub: OpenThingsHub, mac: str = MAT) -> str:
    return hub.rekey._pending[mac]["key"]


def test_request_is_refused_for_an_old_mat_an_unknown_mat_and_a_missing_secret(tmp_path: Path) -> None:
    hub = _hub(tmp_path, firmware=112)
    with pytest.raises(rekey.RekeyError) as err:
        hub.rekey.request(MAT, "admin_request")
    assert err.value.code == "firmware_too_old"
    with pytest.raises(rekey.RekeyError) as err:
        hub.rekey.request("aa:bb:cc:99:99:99", "admin_request")
    assert err.value.code == "not_found"
    hub.devices[MAT].firmware_version = 113
    hub.devices[MAT].secret = ""
    with pytest.raises(rekey.RekeyError) as err:
        hub.rekey.request(MAT, "admin_request")
    assert err.value.code == "no_secret"
    assert hub.rekey.status(MAT) == {"state": "none"}


def test_nothing_is_offered_without_a_request_or_before_the_live_key(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    assert "X-Yow-Kl" not in _close_headers(hub, PARTNER)
    status = hub.rekey.request(MAT, "admin_request")
    assert status["state"] == "pending" and "key" not in status
    _deliver_live_key(hub)
    assert "X-Yow-Kl" not in _close_headers(hub, secure=False), "never over plain HTTP"
    assert "X-Yow-Kl" not in _close_headers(hub, valid=False)
    assert "X-Yow-Kl" in _close_headers(hub)
    assert "X-Yow-Kl" not in _close_headers(hub, PARTNER), "the partner mat has no request"


def test_the_proof_matches_what_the_firmware_checks_and_is_new_every_time(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    _deliver_live_key(hub)
    live = derive_live_key(MAT, SECRET)
    seen: list[int] = []
    for _ in range(4):
        ts, key_hex, tag = _next_proof(hub)
        assert key_hex == _pending_key(hub) and key_hex != OLD_KEY
        assert abs(ts - time.time()) < 30, "offers within one second step the stamp forward by one"
        assert tag == siphash24(live, b"RKY1" + struct.pack("<I", ts) + bytes.fromhex(key_hex))
        seen.append(ts)
    assert seen == sorted(set(seen)), "a repeated time stamp would be ignored by the mat"


def test_pending_stays_pending_until_the_mat_reports_and_then_switches(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    _deliver_live_key(hub)
    ts, key_hex, _tag = _next_proof(hub)
    assert hub.devices[MAT].kl_secret == OLD_KEY, "the hub keeps the old key until the mat confirms"

    # A report the mat did not sign, one for a proof this hub never sent, and a failure: no switch.
    _upload(hub, _report(MAT, 1, ts, corrupt=True))
    _upload(hub, _report(MAT, 1, ts + 1000))
    _upload(hub, _report(MAT, 1, ts), secure=False)
    assert hub.devices[MAT].kl_secret == OLD_KEY
    _upload(hub, _report(MAT, 3, ts))
    assert hub.devices[MAT].kl_secret == OLD_KEY
    status = hub.rekey.status(MAT)
    assert status["state"] == "pending" and status["failures"] == 1 and status["last_outcome"] == "write_failed"
    assert "X-Yow-Kl" in _close_headers(hub), "a failed try is retried at session close"

    body = _upload(hub, _report(MAT, 1, ts))
    assert b'"status": 0' in body or b'"status":0' in body
    assert hub.devices[MAT].kl_secret == key_hex
    assert hub.rekey.status(MAT)["state"] == "confirmed"
    assert "X-Yow-Kl" not in _close_headers(hub)
    assert hub.devices[PARTNER].kl_secret == OLD_KEY
    # A late repeat of the same report changes nothing.
    _upload(hub, _report(MAT, 1, ts))
    assert hub.devices[MAT].kl_secret == key_hex


def test_confirmed_key_is_written_to_the_configuration_entry(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hub.rekey._store = None
    hub._notify_update = lambda _mac: None  # type: ignore[method-assign]
    updates: list[dict[str, Any]] = []
    entry = SimpleNamespace(
        runtime_data=hub,
        options={"devices": [{"mac": MAT, "kl_secret": OLD_KEY}, {"mac": PARTNER, "kl_secret": OLD_KEY}]},
    )
    hub.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda d: [entry] if d == DOMAIN else [],
            async_update_entry=lambda e, options: updates.append(options),
        )
    )
    hub.rekey.request(MAT, "admin_request")
    _deliver_live_key(hub)
    ts, key_hex, _ = _next_proof(hub)
    assert updates == [], "nothing is written before the mat confirms"
    _upload(hub, _report(MAT, 1, ts))
    assert len(updates) == 1
    by_mac = {d["mac"]: d["kl_secret"] for d in updates[0]["devices"]}
    assert by_mac == {MAT: key_hex, PARTNER: OLD_KEY}


def test_five_failed_reports_stop_the_retries_and_a_new_request_restarts(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    _deliver_live_key(hub)
    key_before = _pending_key(hub)
    ts, _key, _ = _next_proof(hub)
    for _ in range(rekey.MAX_FAILURE_REPORTS):
        _upload(hub, _report(MAT, 2, ts))
    assert hub.rekey.status(MAT)["state"] == "failed"
    assert hub.devices[MAT].kl_secret == OLD_KEY
    assert "X-Yow-Kl" not in _close_headers(hub)
    assert hub.rekey.request(MAT, "admin_request")["state"] == "pending"
    assert _pending_key(hub) == key_before, "a retry offers the same key, so a mat that already took it just agrees"
    assert "X-Yow-Kl" in _close_headers(hub)


def test_pending_state_survives_a_restart_and_a_finished_change_is_not_resumed(tmp_path: Path) -> None:
    class _Store:
        data: dict[str, Any] | None = None

        def async_delay_save(self, fn: Any, _delay: float) -> None:
            self.data = fn()

        async def async_save(self, data: dict[str, Any]) -> None:
            self.data = data

        async def async_load(self) -> dict[str, Any] | None:
            return self.data

    store = _Store()
    first = _hub(tmp_path)
    first.rekey._store = store
    first.rekey.request(MAT, "admin_request")
    _deliver_live_key(first)
    ts, key_hex, _ = _next_proof(first)

    second = _hub(tmp_path)
    second.rekey._store = store
    asyncio.run(second.rekey.async_load())
    assert second.rekey.status(MAT)["state"] == "pending"
    assert _pending_key(second) == key_hex
    _deliver_live_key(second)
    _upload(second, _report(MAT, 1, ts))
    assert second.devices[MAT].kl_secret == key_hex, "the proofs sent before the restart are still known"

    # The file still lists the change, but the hub already holds that key: nothing is resumed.
    third = _hub(tmp_path)
    third.devices[MAT].kl_secret = key_hex
    third.rekey._store = store
    store.data = {"pending": {MAT: {"key": key_hex, "started": 1.0, "sent": [ts]}}, "confirmed": {}}
    asyncio.run(third.rekey.async_load())
    assert third.rekey.status(MAT) == {"state": "none"}


def _hass_for(hub: OpenThingsHub) -> Any:
    entry = SimpleNamespace(runtime_data=hub)
    return SimpleNamespace(data={}, config_entries=SimpleNamespace(async_entries=lambda d: [entry]))


def test_a_rejected_login_queues_a_change_only_for_a_113_mat_and_the_stored_key(tmp_path: Path) -> None:
    error = "WPP error 0x0100: 0106 0128 fffffffa"
    assert is_wpp_auth_rejected(RuntimeError(error))
    assert not is_wpp_auth_rejected(RuntimeError("WPP error 0x0100: 0106 0155 fffffffa"))
    assert not is_wpp_auth_rejected(RuntimeError("Timed out waiting for ['0x101']"))

    hub = _hub(tmp_path)
    hass = _hass_for(hub)
    rekey.note_auth_rejected(hass, "aa:bb:cc:00:10:01", "cd" * 16)
    assert hub.rekey.status(MAT)["state"] == "none", "a key the person typed is not the hub's key"
    rekey.note_auth_rejected(hass, "aa:bb:cc:00:10:01", OLD_KEY)
    assert hub.rekey.status(MAT)["state"] == "pending"
    assert hub.rekey.status(MAT)["reason"] == "bluetooth_login_rejected"

    old = _hub(tmp_path, firmware=112)
    rekey.note_auth_rejected(_hass_for(old), "aa:bb:cc:00:10:01", OLD_KEY)
    assert old.rekey.status(MAT)["state"] == "none"


@pytest.mark.parametrize(("outcome", "code", "message"), [
    (6, "account_not_found", "no Bluetooth login account"),
    (7, "account_ambiguous", "more than one Bluetooth login account"),
    (8, "readback_mismatch", "could not verify the stored Bluetooth key"),
    (9, "no_user", "has no user yet"),
])
def test_terminal_failure_stops_after_one_report_and_requires_an_admin(
    tmp_path: Path, outcome: int, code: str, message: str
) -> None:
    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    _deliver_live_key(hub)
    ts, key, _ = _next_proof(hub)
    _upload(hub, _report(MAT, outcome, ts + 1000))
    assert hub.rekey.status(MAT)["state"] == "pending"
    _upload(hub, _report(MAT, outcome, ts))
    status = hub.rekey.status(MAT)
    assert status["state"] == "failed" and status["last_outcome"] == code
    assert message in status["message"]
    _upload(hub, _report(MAT, 1, ts))
    assert hub.devices[MAT].kl_secret == OLD_KEY
    rekey.note_auth_rejected(_hass_for(hub), BLE, OLD_KEY)
    assert "X-Yow-Kl" not in _close_headers(hub)
    assert hub.rekey.request(MAT, "admin_request")["state"] == "pending"
    assert _next_proof(hub)[1] == key


def test_old_firmware_report_cannot_confirm_a_113_change(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    old_ts = int(time.time())
    old_pending_key = "23" * 16
    payload = {"pending": {MAT: {"key": old_pending_key, "sent": [old_ts]}}}
    hub.rekey._store = SimpleNamespace(
        async_load=lambda: asyncio.sleep(0, result=payload),
        async_delay_save=lambda *_: None,
    )
    asyncio.run(hub.rekey.async_load())
    _deliver_live_key(hub)
    ts, key, _ = _next_proof(hub)
    assert ts > old_ts and key == old_pending_key
    _upload(hub, _report(MAT, 1, old_ts))
    assert hub.devices[MAT].kl_secret == OLD_KEY
    _upload(hub, _report(MAT, 1, ts))
    assert hub.devices[MAT].kl_secret == key


def test_auto_rekey_waits_an_hour_after_confirmation_even_in_a_fresh_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    _deliver_live_key(hub)
    ts, key, _ = _next_proof(hub)
    _upload(hub, _report(MAT, 1, ts))
    ready_at = hub.rekey.status(MAT)["confirmed_at"] + rekey.AUTO_COOLDOWN_S
    hass = _hass_for(hub)
    monkeypatch.setattr(rekey.time, "time", lambda: ready_at - 1)
    rekey.note_auth_rejected(hass, BLE, key)
    assert hub.rekey.status(MAT)["state"] == "confirmed"
    monkeypatch.setattr(rekey.time, "time", lambda: ready_at)
    rekey.note_auth_rejected(hass, BLE, key)
    assert hub.rekey.status(MAT)["reason"] == "bluetooth_login_rejected"


def test_auto_rekey_budget_survives_config_entry_reload_and_admin_can_override(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hass = _hass_for(hub)
    rekey.note_auth_rejected(hass, BLE, OLD_KEY)
    _deliver_live_key(hub)
    ts, key, _ = _next_proof(hub)
    _upload(hub, _report(MAT, 1, ts))

    # Config entry reload replaces the hub, but Home Assistant's process data remains.
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    fresh = entry.runtime_data = _hub(tmp_path)
    fresh.devices[MAT].kl_secret = key
    rekey.note_auth_rejected(hass, BLE, key)
    assert fresh.rekey.status(MAT)["state"] == "none"
    assert fresh.rekey.request(MAT, "admin_request")["state"] == "pending"


# --- the key stays out of logs, reports and diagnostics -------------------------------------------


def test_the_key_never_reaches_the_log_the_report_or_the_status(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    install_report_log()
    REPORT_LOG.entries.clear()
    caplog.set_level(logging.DEBUG, logger="custom_components.openthings")
    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "bluetooth_login_rejected")
    _deliver_live_key(hub)
    header = _close_headers(hub)["X-Yow-Kl"]
    new_key = _pending_key(hub)
    ts, _, _ = _proof_parts(header)
    _upload(hub, _report(MAT, 2, ts))
    _upload(hub, _report(MAT, 1, ts, corrupt=True))
    _upload(hub, _report(MAT, 1, ts))
    assert hub.devices[MAT].kl_secret == new_key

    secrets_ = (new_key, header, OLD_KEY, header[8:40])
    assert "Bluetooth key change confirmed" in caplog.text
    for text in (
        caplog.text,
        repr(hub.rekey.status(MAT)),
        repr(hub.rekey.status(PARTNER)),
        build_support_report(hub, ha_version="2026.12.2", entries=list(REPORT_LOG.entries), about_mac=MAT),
    ):
        for secret in secrets_:
            assert secret not in text.lower()
    report = build_support_report(hub, ha_version="2026.12.2", entries=list(REPORT_LOG.entries))
    assert "Bluetooth key change confirmed" in report


def test_redactor_removes_a_key_whatever_the_wording(tmp_path: Path) -> None:
    redact = Redactor()
    key, header = "0123456789abcdef" * 2, "89abcdef" * 7
    for line in (
        f"X-Yow-Kl: {header}",
        f"sent header {header} to the mat",
        f"kl_secret={key}",
        f"new kl_secret: {key}",
        f"{{'kl_secret': '{key}'}}",
        f"key {key} rejected",
    ):
        out = redact(line)
        assert key not in out and header not in out, line
        assert key[:12] not in out and header[:12] not in out, line


def test_diagnostics_lists_the_state_but_not_the_key(tmp_path: Path) -> None:
    from homeassistant.components.diagnostics import async_redact_data

    from custom_components.openthings.diagnostics import TO_REDACT

    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    state = {"bluetooth_key_change": hub.rekey.status(MAT), "kl_secret": _pending_key(hub)}
    out = async_redact_data(state, TO_REDACT)
    assert out["kl_secret"] != _pending_key(hub)
    assert _pending_key(hub) not in repr(out)


def test_websocket_command_starts_a_change_and_reports_refusals_without_a_key(tmp_path: Path) -> None:
    from custom_components.openthings.websocket_api import ws_rekey_bluetooth

    class _Conn:
        def __init__(self) -> None:
            self.out: list[tuple[Any, ...]] = []

        def send_result(self, _id: int, res: Any = None) -> None:
            self.out.append(("result", res))

        def send_error(self, _id: int, code: str, message: str) -> None:
            self.out.append(("error", code, message))

    fn = ws_rekey_bluetooth
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__

    def hass_for(hub: OpenThingsHub) -> Any:
        entry = SimpleNamespace(runtime_data=hub)
        return SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda d: [entry]), data={})

    hub = _hub(tmp_path)
    conn = _Conn()
    asyncio.run(fn(hass_for(hub), conn, {"id": 1, "type": f"{DOMAIN}/rekey_bluetooth", "mac": MAT}))
    assert conn.out[0][0] == "result" and conn.out[0][1]["state"] == "pending"
    assert _pending_key(hub) not in repr(conn.out)

    old = _hub(tmp_path, firmware=105)
    conn = _Conn()
    asyncio.run(fn(hass_for(old), conn, {"id": 2, "type": f"{DOMAIN}/rekey_bluetooth", "mac": MAT}))
    assert conn.out[0][:2] == ("error", "firmware_too_old")


def test_offer_rides_on_any_tls_response_of_a_session_that_stays_open(tmp_path: Path) -> None:
    """The real mat keeps one session across many check-ins and rarely closes it."""
    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    _deliver_live_key(hub)
    resp = asyncio.run(hub._handle_binary_upload(_Req("sid", b"x" * 8), 0.0))  # type: ignore[arg-type]
    assert "X-Yow-Kl" not in resp.headers, "an upload from an unknown session names no mat"
    hub._sessions["sid"] = MAT
    resp = asyncio.run(hub._handle_binary_upload(_Req("sid", b"x" * 8), 0.0))  # type: ignore[arg-type]
    assert "X-Yow-Kl" in resp.headers
    plain = asyncio.run(hub._handle_binary_upload(_Req("sid", b"x" * 8, secure=False), 0.0))  # type: ignore[arg-type]
    assert "X-Yow-Kl" not in plain.headers


def test_offers_are_paced_and_carry_the_same_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rekey, "OFFER_INTERVAL_S", 150)
    now = [1_800_000_000.0]
    monkeypatch.setattr(rekey.time, "time", lambda: now[0])
    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    _deliver_live_key(hub)
    first = _open_headers(hub).headers
    assert "X-Yow-Kl" in first, "the first TLS response after the live key carries the offer"
    now[0] += 30
    assert "X-Yow-Kl" not in _close_headers(hub), "not again within the same sync"
    now[0] += 150
    again = _open_headers(hub).headers
    assert "X-Yow-Kl" in again
    ts1, key1, _ = _proof_parts(first["X-Yow-Kl"])
    ts2, key2, _ = _proof_parts(again["X-Yow-Kl"])
    assert key1 == key2 and ts2 > ts1, "a repeated offer is the same key with a newer time stamp"
    _upload(hub, _report(MAT, 1, ts1))
    assert hub.devices[MAT].kl_secret == key1, "a report for the earlier offer still confirms"


def test_offers_stop_when_the_mat_never_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A mat that restarts while applying never reports; the hub must not offer forever."""
    monkeypatch.setattr(rekey, "MAX_UNANSWERED_OFFERS", 6)
    hub = _hub(tmp_path)
    dev = hub.devices[MAT]
    hub.rekey.request(MAT, "admin_request")
    offers = [hub.rekey.header_for(dev, True) for _ in range(9)]
    assert sum(1 for o in offers if o) == 6
    status = hub.rekey.status(MAT)
    assert status["state"] == "failed" and status["last_outcome"] == "no_answer"
    assert dev.kl_secret == OLD_KEY
    hub.rekey.request(MAT, "admin_request")
    assert hub.rekey.status(MAT)["state"] == "pending", "an admin can start it again"
    assert hub.rekey.header_for(dev, True), "and offers resume"


def test_any_report_resets_the_unanswered_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rekey, "MAX_UNANSWERED_OFFERS", 6)
    hub = _hub(tmp_path)
    dev = hub.devices[MAT]
    hub.rekey.request(MAT, "admin_request")
    for _ in range(5):
        value = hub.rekey.header_for(dev, True)
    ts, _key, _tag = _proof_parts(value)
    _upload(hub, _report(MAT, 3, ts))  # a retryable failure still proves the mat is alive
    assert all(hub.rekey.header_for(dev, True) for _ in range(5))
    assert hub.rekey.status(MAT)["state"] == "pending"


# --- saving a confirmed key must not reload the integration (B28) --------------------------------------


def _entry_hass(devices: list[dict[str, Any]]) -> tuple[Any, Any, list[str]]:
    from custom_components.openthings import reload_fingerprint

    reloads: list[str] = []

    async def reload(entry_id: str) -> None:
        reloads.append(entry_id)

    hub = SimpleNamespace(devices={MAT: SimpleNamespace(kl_secret=OLD_KEY)}, config_fingerprint="")
    entry = SimpleNamespace(
        entry_id="e1", runtime_data=hub, data={"lan_host": "ha.example"}, options={"devices": devices}
    )
    hub.config_fingerprint = reload_fingerprint({**entry.data, **entry.options})
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_reload=reload))
    return hass, entry, reloads


def test_a_new_bluetooth_key_in_the_entry_does_not_reload_the_integration() -> None:
    from custom_components.openthings import _async_update_listener

    cfg = {"mac": MAT, "name": "Mat", "kl_secret": OLD_KEY}
    hass, entry, reloads = _entry_hass([cfg])
    entry.options = {"devices": [{**cfg, "kl_secret": "cd" * 16}]}
    asyncio.run(_async_update_listener(hass, entry))
    assert reloads == [], "every entity would be unavailable for half a minute"
    assert entry.runtime_data.devices[MAT].kl_secret == "cd" * 16, "the running hub still gets the key"


@pytest.mark.parametrize(
    "change",
    [{"name": "Renamed"}, {"bed_id": "bed2"}, {"mac": "aa:bb:cc:00:00:09"}],
)
def test_any_other_change_to_the_entry_still_reloads(change: dict[str, Any]) -> None:
    from custom_components.openthings import _async_update_listener

    cfg = {"mac": MAT, "name": "Mat", "kl_secret": OLD_KEY}
    hass, entry, reloads = _entry_hass([cfg])
    entry.options = {"devices": [{**cfg, **change, "kl_secret": "cd" * 16}]}
    asyncio.run(_async_update_listener(hass, entry))
    assert reloads == ["e1"]

    hass, entry, reloads = _entry_hass([cfg])
    entry.options = {"devices": [cfg, {"mac": PARTNER, "kl_secret": OLD_KEY}]}
    asyncio.run(_async_update_listener(hass, entry))
    assert reloads == ["e1"], "a new mat needs the reload"


def test_the_fingerprint_ignores_only_the_bluetooth_keys() -> None:
    from custom_components.openthings import reload_fingerprint

    a = {"lan_host": "x", "devices": [{"mac": MAT, "secret": "s", "kl_secret": "k1"}]}
    assert reload_fingerprint(a) == reload_fingerprint({**a, "devices": [{"mac": MAT, "secret": "s", "kl_secret": "k2"}]})
    assert reload_fingerprint(a) != reload_fingerprint({**a, "devices": [{"mac": MAT, "secret": "t", "kl_secret": "k1"}]})
    assert reload_fingerprint(a) != reload_fingerprint({**a, "lan_host": "y"})
