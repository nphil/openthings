"""Wi-Fi change over the encrypted check-in (firmware 115) and the admin key it shares with the Bluetooth key change."""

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

from custom_components.openthings import wifi_remote
from custom_components.openthings.calibration import admin_key, derive_live_key, siphash24
from custom_components.openthings.const import (
    ADMIN_KEY_MIN_FIRMWARE,
    MODEL_WSM02,
    WIFI_REMOTE_MIN_FIRMWARE,
)
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.wifi_remote import WifiRemoteError, wifi_proof

MAT = "aa:bb:cc:00:00:01"
SECRET = "0123456789abcdef"  # a mat's secret is at most 16 characters (the stock getter reads 0x11 bytes)
OLD_KEY = "ab" * 16
SSID, PASSWORD = "NewNet", "newpassword1"

# Known answer shared with the firmware test (`test_v107.py`, AdminV115Image): the same key and
# header from an independent implementation.
KAT_ADMIN_KEY = "a2e321e2aab898c121227b9e0f798a87"
KAT_TS = 1_700_000_000
KAT_HEADER = "00f15365011448ea99b4dec1f81a29b4f66900b97ab128a6cdefefb94619deb44c69"


def _hub(tmp_path: Path, *, firmware: int = WIFI_REMOTE_MIN_FIRMWARE) -> OpenThingsHub:
    hub = OpenThingsHub(
        None,
        lan_host="192.0.2.10",
        tls_port=8445,
        http_port=0,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {"mac": MAT, "name": "Mat", "model": MODEL_WSM02, "secret": SECRET, "bed_id": "bed1",
             "bed_side": "left", "ble_mac": "AA:BB:CC:00:10:01", "kl_secret": OLD_KEY}
        ],
    )
    hub.devices[MAT].firmware_version = firmware
    return hub


def _decode(value: str, key: bytes) -> tuple[int, bytes, bytes]:
    """What the mat does: check the tag, undo the keystream, return (ts, ssid, password)."""
    raw = bytes.fromhex(value)
    ts, ver, n = struct.unpack_from("<IBB", raw, 0)
    assert ver == 1 and len(raw) == 6 + n + 8
    head, tag = raw[: 6 + n], struct.unpack_from("<Q", raw, 6 + n)[0]
    assert tag == siphash24(key, b"YWF1" + head)
    cipher = raw[6 : 6 + n]
    stream = b"".join(struct.pack("<Q", siphash24(key, b"YWK1" + struct.pack("<II", ts, b))) for b in range((n + 7) // 8))
    plain = bytes(a ^ b for a, b in zip(cipher, stream))
    sl = plain[0]
    ssid = plain[1 : 1 + sl]
    pl = plain[1 + sl]
    assert len(plain) == 2 + sl + pl
    return ts, ssid, plain[2 + sl :]


def _report(outcome: int, ts: int, *, wifi: int = 0, dhcp: int = 0, key: bytes | None = None, corrupt: bool = False) -> bytes:
    head = b"YWFS" + bytes([1, outcome, wifi, dhcp]) + struct.pack("<I", ts)
    tag = siphash24(key if key is not None else admin_key(MAT, SECRET), head) ^ (1 if corrupt else 0)
    return head + struct.pack("<Q", tag)


def _offer(hub: OpenThingsHub) -> int | None:
    """Next header for the mat as (ts); None when nothing is offered."""
    value = hub.wifi_remote.header_for(hub.devices[MAT])
    if value is None:
        return None
    ts, ssid, password = _decode(value, admin_key(MAT, SECRET))
    assert (ssid, password) == (SSID.encode(), PASSWORD.encode())
    return ts


def _now(monkeypatch: pytest.MonkeyPatch, t: list[float]) -> None:
    monkeypatch.setattr(wifi_remote.time, "time", lambda: t[0])


def test_the_admin_key_and_header_match_the_known_answers() -> None:
    assert admin_key(MAT, SECRET).hex() == KAT_ADMIN_KEY
    assert admin_key("AA-BB-CC-00-00-01", f" {SECRET}\n") == admin_key(MAT, SECRET)
    assert admin_key(MAT, SECRET) == hashlib.sha256(b"ot-adm1:aa:bb:cc:00:00:01:0123456789abcdef").digest()[:16]
    assert admin_key(MAT, SECRET) != derive_live_key(MAT, SECRET), "a leaked live key proves nothing"
    assert admin_key(MAT, "") == b"" and admin_key("", SECRET) == b""
    assert wifi_proof(bytes.fromhex(KAT_ADMIN_KEY), KAT_TS, b"NewNet", b"newpassword1") == KAT_HEADER


@pytest.mark.parametrize(
    ("ssid", "password"),
    [(b"A", b"12345678"), (b"s" * 32, b"p" * 64), (b"Cafe", b""), ("Caf\u00e9 5G".encode(), b"pass word 1"), (b"x" * 7, b"y" * 8)],
)
def test_the_header_round_trips_and_never_shows_the_password(ssid: bytes, password: bytes) -> None:
    key = admin_key(MAT, SECRET)
    value = wifi_proof(key, KAT_TS, ssid, password)
    assert _decode(value, key) == (KAT_TS, ssid, password)
    raw = bytes.fromhex(value)
    for part in (ssid, password):
        if len(part) >= 4:
            assert part not in raw
    assert len(value) <= 2 * (6 + 2 + 32 + 64 + 8), "fits in one header line"


def test_a_header_under_another_key_is_not_accepted_by_the_mat_check() -> None:
    value = wifi_proof(derive_live_key(MAT, SECRET), KAT_TS, b"NewNet", b"newpassword1")
    with pytest.raises(AssertionError):
        _decode(value, admin_key(MAT, SECRET))


@pytest.mark.parametrize(
    ("ssid", "password", "code"),
    [("", "password1", "bad_ssid"), ("s" * 33, "password1", "bad_ssid"), ("\u00e9" * 17, "password1", "bad_ssid"),
     ("Net", "short", "bad_password"), ("Net", "p" * 65, "bad_password"), ("Net\ud800", "password1", "bad_network")],
)
def test_bad_networks_are_refused_before_anything_is_stored(tmp_path: Path, ssid: str, password: str, code: str) -> None:
    hub = _hub(tmp_path)
    with pytest.raises(WifiRemoteError) as err:
        hub.wifi_remote.request(MAT, ssid, password)
    assert err.value.code == code
    assert hub.wifi_remote.status(MAT) == {"state": "none"}


def test_requests_are_refused_for_an_old_mat_an_unknown_mat_and_a_missing_secret(tmp_path: Path) -> None:
    hub = _hub(tmp_path, firmware=ADMIN_KEY_MIN_FIRMWARE - 1)
    with pytest.raises(WifiRemoteError) as err:
        hub.wifi_remote.request(MAT, SSID, PASSWORD)
    assert err.value.code == "firmware_too_old"
    with pytest.raises(WifiRemoteError) as err:
        hub.wifi_remote.request("aa:bb:cc:99:99:99", SSID, PASSWORD)
    assert err.value.code == "not_found"
    hub.devices[MAT].firmware_version = WIFI_REMOTE_MIN_FIRMWARE
    hub.devices[MAT].secret = ""
    with pytest.raises(WifiRemoteError) as err:
        hub.wifi_remote.request(MAT, SSID, PASSWORD)
    assert err.value.code == "no_secret"


def test_the_offer_rides_only_on_tls_replies_and_is_repeated_with_a_newer_stamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)
    secure, plain = SimpleNamespace(secure=True), SimpleNamespace(secure=False)
    assert "X-Yow-Wifi" not in (hub._cmd_headers(hub.devices[MAT], secure) or {})
    assert hub.wifi_remote.request(MAT, SSID, PASSWORD)["state"] == "pending"
    assert "X-Yow-Wifi" not in (hub._cmd_headers(hub.devices[MAT], plain) or {}), "never over plain HTTP"
    first = (hub._cmd_headers(hub.devices[MAT], secure) or {}).get("X-Yow-Wifi")
    assert first, "no live key is needed first: the mat derives its own admin key"
    assert "X-Yow-Wifi" not in (hub._cmd_headers(hub.devices[MAT], secure) or {}), "not on every reply"
    started = time.time()
    t = [started + wifi_remote.OFFER_INTERVAL_S + 1]
    _now(monkeypatch, t)
    stamps = []
    for _ in range(3):
        stamps.append(_offer(hub))
        t[0] += wifi_remote.OFFER_INTERVAL_S + 1
    assert all(stamps) and stamps == sorted(set(stamps))
    ts, ssid, password = _decode(first, admin_key(MAT, SECRET))
    assert (ssid, password) == (SSID.encode(), PASSWORD.encode()) and abs(ts - started) < 30


def test_two_offers_in_the_same_second_still_step_the_stamp_forward(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)
    t = [1_800_000_000.0]
    _now(monkeypatch, t)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    first = _offer(hub)
    hub.wifi_remote._pending[MAT]["offered_at"] = 0.0
    assert _offer(hub) == first + 1


def test_a_moved_report_ends_the_request_and_remembers_only_the_network_name(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    ts = _offer(hub)
    hub.wifi_remote.handle_report(hub.devices[MAT], _report(1, ts))
    status = hub.wifi_remote.status(MAT)
    assert status["state"] == "moved" and status["ssid"] == SSID
    assert PASSWORD not in repr(status)
    assert hub.wifi_remote.header_for(hub.devices[MAT]) is None
    assert MAT not in hub.wifi_remote._pending


@pytest.mark.parametrize(
    ("outcome", "name", "wifi", "dhcp", "words"),
    [(2, "proof_rejected", 0, 0, "did not accept"), (3, "write_failed", 0, 0, "could not save"), (5, "bad_format", 0, 0, "could not read"),
     (6, "join_failed", 2, 0, "check the password"), (6, "join_failed", 3, 0, "could not find"), (7, "no_dhcp", 0, 1, "no address"),
     (10, "interrupted", 0, 0, "bed empty"), (42, "unknown_42", 0, 0, "unknown result"),
     (11, "radio_busy", 0, 0, "radio was busy"), (8, "hub_unreachable", 0, 0, "reach this hub"), (9, "lost", 0, 0, "back on its old one")],
)
def test_every_failure_is_explained_and_the_old_network_is_never_mentioned_as_gone(
    tmp_path: Path, outcome: int, name: str, wifi: int, dhcp: int, words: str
) -> None:
    hub = _hub(tmp_path)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    ts = _offer(hub)
    hub.wifi_remote.handle_report(hub.devices[MAT], _report(outcome, ts, wifi=wifi, dhcp=dhcp))
    status = hub.wifi_remote.status(MAT)
    assert (status["state"], status["outcome"]) == ("failed", name)
    assert words in status["message"]
    assert f"mat reply {outcome}" in status["message"]
    if wifi:
        assert f"join {wifi}" in status["message"]
    if dhcp:
        assert f"DHCP {dhcp}" in status["message"]
    assert PASSWORD not in repr(status)
    assert hub.wifi_remote.header_for(hub.devices[MAT]) is None, "a failed change is not offered again"


def test_a_clock_problem_is_retried_a_few_times_then_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)
    t = [1_800_000_000.0]
    _now(monkeypatch, t)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    for _ in range(wifi_remote.MAX_CLOCK_RETRIES):
        ts = _offer(hub)
        hub.wifi_remote.handle_report(hub.devices[MAT], _report(4, ts))
        assert hub.wifi_remote.status(MAT)["state"] == "pending"
    ts = _offer(hub)
    hub.wifi_remote.handle_report(hub.devices[MAT], _report(4, ts))
    assert hub.wifi_remote.status(MAT)["outcome"] == "clock_off"


def test_reports_that_are_forged_stale_or_for_nothing_the_hub_sent_change_nothing(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    dev = hub.devices[MAT]
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    ts = _offer(hub)
    live = derive_live_key(MAT, SECRET)
    for body in (
        _report(1, ts, corrupt=True),
        _report(1, ts, key=live),  # a leaked live key cannot forge a report
        _report(1, ts + 7),  # a proof this hub never sent
        _report(1, ts)[:-1],
        b"YWFS" + _report(1, ts)[4:] + b"\0",
        b"YRKS" + _report(1, ts)[4:],
        bytes([_report(1, ts)[0]]) + b"\x02" + _report(1, ts)[2:],
    ):
        hub.wifi_remote.handle_report(dev, body)
        assert hub.wifi_remote.status(MAT)["state"] == "pending"
    version2 = bytearray(_report(1, ts))
    version2[4] = 2
    version2[12:] = struct.pack("<Q", siphash24(admin_key(MAT, SECRET), bytes(version2[:12])))
    hub.wifi_remote.handle_report(dev, bytes(version2))
    assert hub.wifi_remote.status(MAT)["state"] == "pending"
    hub.wifi_remote.cancel(MAT)
    hub.wifi_remote.handle_report(dev, _report(1, ts))
    assert hub.wifi_remote.status(MAT) == {"state": "none"}, "no request, nothing recorded"


def test_a_mat_that_never_answers_ends_the_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)
    t = [1_800_000_000.0]
    _now(monkeypatch, t)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    for _ in range(wifi_remote.MAX_UNANSWERED_OFFERS):
        assert _offer(hub)
        t[0] += wifi_remote.OFFER_INTERVAL_S + 1
    assert hub.wifi_remote.header_for(hub.devices[MAT]) is None
    assert hub.wifi_remote.status(MAT)["outcome"] == "no_answer"


def test_a_new_request_replaces_the_pending_one_and_a_cancel_stops_the_offers(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hub.wifi_remote.request(MAT, "First", "password1")
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    assert _offer(hub)
    hub.wifi_remote.cancel(MAT)
    assert hub.wifi_remote.header_for(hub.devices[MAT]) is None


def test_the_password_never_reaches_the_log(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    hub = _hub(tmp_path)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    ts = _offer(hub)
    hub.wifi_remote.handle_report(hub.devices[MAT], _report(6, ts, wifi=3))
    hub.wifi_remote.handle_report(hub.devices[MAT], _report(1, ts, corrupt=True))
    assert PASSWORD not in caplog.text


# --- observability: every step is logged and the status says how far it got (B32) -----------------------------


def _lines(caplog: pytest.LogCaptureFixture, *words: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if all(w in r.getMessage() for w in words)]


def test_every_step_is_logged_at_info_without_the_network_name_or_password(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=wifi_remote.__name__)
    hub = _hub(tmp_path)
    dev = hub.devices[MAT]
    hub.wifi_remote.request(MAT, SSID, PASSWORD, reason="card")
    assert _lines(caplog, "queued", MAT)
    value = hub.wifi_remote.header_for(dev, "/maint")
    ts = _decode(value or "", admin_key(MAT, SECRET))[0]
    assert _lines(caplog, "offered", MAT, "offer=1", f"ts={ts}", "via=/maint")
    for _ in range(3):  # the card job waits for the report; the reason is logged once, not per response
        assert hub.wifi_remote.header_for(dev, "/session") is None
    assert len(_lines(caplog, "withheld", "waiting_for_report")) == 1
    hub.wifi_remote.handle_report(dev, _report(6, ts, wifi=3, dhcp=0))
    assert _lines(caplog, "report received", MAT, "outcome=join_failed(6)", "wifi_code=3", "dhcp_code=0", f"ts={ts}", "pending=True")
    assert _lines(caplog, "finished", "outcome=join_failed", "offers=1")
    hub.wifi_remote.handle_report(dev, _report(6, ts, wifi=3))  # a second copy of the same report
    assert _lines(caplog, "ignored", "no change is pending")
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    hub.wifi_remote.handle_report(dev, _report(1, 12345))
    assert _lines(caplog, "ignored", "12345 was not offered by this hub")
    hub.wifi_remote.handle_report(dev, _report(1, ts, corrupt=True))
    assert _lines(caplog, "not signed by this mat")
    hub.wifi_remote.handle_report(dev, b"YWFS" + b"\x01" * 5)
    assert _lines(caplog, "unknown format", "9 bytes")
    for secret in (PASSWORD, SSID, SECRET, admin_key(MAT, SECRET).hex(), (value or "")):
        assert secret not in caplog.text


def test_status_says_which_step_was_last_confirmed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)
    dev = hub.devices[MAT]
    t = [1_800_000_000.0]
    _now(monkeypatch, t)
    status = hub.wifi_remote.request(MAT, SSID, PASSWORD)
    assert (status["step"], status["offers"], status["offered_at"], status["report_at"]) == ("queued", 0, None, None)
    ts = _offer(hub)
    status = hub.wifi_remote.status(MAT)
    assert (status["step"], status["offers"], status["offered_at"], status["report_at"]) == ("offered", 1, t[0], None)
    t[0] += 20
    hub.wifi_remote.handle_report(dev, _report(4, ts))  # clock_off: the job goes on
    status = hub.wifi_remote.status(MAT)
    assert (status["step"], status["report"], status["report_at"]) == ("reported", "clock_off", t[0])
    ts = _offer(hub)
    t[0] += 5
    hub.wifi_remote.handle_report(dev, _report(1, ts))
    done = hub.wifi_remote.status(MAT)
    assert done["state"] == "moved" and done["offers"] == 2 and done["report_at"] == t[0]
    assert PASSWORD not in repr(done)


def test_an_offer_is_withheld_while_someone_is_in_bed_and_the_reason_is_visible(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=wifi_remote.__name__)
    hub = _hub(tmp_path)
    dev = hub.devices[MAT]
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    dev.engine.in_bed = True  # got into bed after the button press
    assert hub.wifi_remote.header_for(dev) is None and hub.wifi_remote.header_for(dev) is None
    status = hub.wifi_remote.status(MAT)
    assert (status["step"], status["offers"], status["withheld"]) == ("queued", 0, "bed_occupied")
    assert len(_lines(caplog, "withheld", "reason=bed_occupied")) == 1
    dev.engine.in_bed = False
    assert _offer(hub), "the bed is empty again: the offer goes out"
    assert hub.wifi_remote.status(MAT)["withheld"] == ""


class _Store:
    """The part of Home Assistant's Store the manager uses; keeps what it would write."""

    data: dict[str, Any] | None = None

    def async_delay_save(self, fn: Any, _delay: float) -> None:
        self.data = json.loads(json.dumps(fn()))  # as written to the file

    async def async_save(self, data: dict[str, Any]) -> None:
        self.data = json.loads(json.dumps(data))

    async def async_load(self) -> dict[str, Any] | None:
        return self.data


def test_after_a_restart_an_offered_change_waits_for_its_report_and_the_password_is_gone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=wifi_remote.__name__)
    store = _Store()
    first = _hub(tmp_path)
    first.wifi_remote._store = store
    first.wifi_remote.request(MAT, SSID, PASSWORD)
    ts = _offer(first)
    assert PASSWORD not in json.dumps(store.data) and SSID in json.dumps(store.data), "only the bookkeeping is saved"

    second = _hub(tmp_path / "second")
    second.wifi_remote._store = store
    asyncio.run(second.wifi_remote.async_load())
    status = second.wifi_remote.status(MAT)
    assert (status["state"], status["step"], status["resumed"], status["offers"], status["ssid"]) == ("pending", "resumed", True, 1, SSID)
    assert second.wifi_remote.header_for(second.devices[MAT]) is None, "no password left to offer"
    assert second.wifi_remote.status(MAT)["withheld"] == "resumed_report_only"
    second.wifi_remote.handle_report(second.devices[MAT], _report(1, ts))
    assert second.wifi_remote.status(MAT)["state"] == "moved"
    assert PASSWORD not in caplog.text


def test_after_a_restart_a_change_that_was_never_offered_is_dropped_and_says_so(tmp_path: Path) -> None:
    store = _Store()
    first = _hub(tmp_path)
    first.wifi_remote._store = store
    first.wifi_remote.request(MAT, SSID, PASSWORD)
    second = _hub(tmp_path / "second")
    second.wifi_remote._store = store
    asyncio.run(second.wifi_remote.async_load())
    status = second.wifi_remote.status(MAT)
    assert (status["state"], status["outcome"]) == ("failed", "restarted")
    assert "restarted" in status["message"] and "Nothing was changed" in status["message"]
    assert second.wifi_remote.header_for(second.devices[MAT]) is None


def test_a_resumed_change_ends_when_its_report_never_comes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    first = _hub(tmp_path)
    first.wifi_remote._store = store
    first.wifi_remote.request(MAT, SSID, PASSWORD)
    _offer(first)
    second = _hub(tmp_path / "second")
    second.wifi_remote._store = store
    asyncio.run(second.wifi_remote.async_load())
    t = [time.time() + wifi_remote.RESUME_WAIT_S + 1]
    _now(monkeypatch, t)
    status = second.wifi_remote.status(MAT)
    assert (status["state"], status["outcome"]) == ("failed", "no_report")
    assert "unconfirmed" in status["message"]


def test_an_integration_reload_keeps_the_change_and_its_password_in_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wifi_remote, "Store", None)
    hass = SimpleNamespace(data={})
    old, new = _hub(tmp_path), _hub(tmp_path / "new")
    old.hass = new.hass = hass
    old.wifi_remote, new.wifi_remote = wifi_remote.WifiRemoteManager(old), wifi_remote.WifiRemoteManager(new)
    old.wifi_remote.request(MAT, SSID, PASSWORD)
    new.wifi_remote._store = _Store()
    new.wifi_remote._store.data = {"pending": {MAT: {"ssid": "Other", "sent": [5], "started": 1.0}}}
    asyncio.run(new.wifi_remote.async_load())
    assert new.wifi_remote.status(MAT)["ssid"] == SSID and not new.wifi_remote.status(MAT)["resumed"], "the live record wins"
    assert _offer(new), "the new hub still has the password to offer"


def test_a_report_over_plain_http_is_logged_and_does_not_count(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    hub = _hub(tmp_path)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    ts = _offer(hub)
    hub._sessions["sid"] = MAT

    class _Req:
        secure = False
        query = {"type": "9"}
        headers = {"Session-Id": "sid"}
        content_type = "application/x-binary"
        can_read_body = True
        remote = "192.0.2.7"

        async def read(self) -> bytes:
            return _report(1, ts)

    asyncio.run(hub._handle_binary_upload(_Req(), 0.0))  # type: ignore[arg-type]
    assert hub.wifi_remote.status(MAT)["state"] == "pending"
    assert _lines(caplog, "Wi-Fi report", "did not arrive over TLS")
    hub._sessions.clear()
    asyncio.run(hub._handle_binary_upload(_Req(), 0.0))  # type: ignore[arg-type]
    assert _lines(caplog, "type=9 refused: unknown session")


def test_the_offer_survives_the_real_aiohttp_response_shape(tmp_path: Path) -> None:
    """A session reply that carries every offer header, as aiohttp writes it to the wire.

    The mat reads the header block with the stock TLS read, one record at a time; the offer line
    must sit well inside the first record, in a header line of its own with CRLF endings.
    """
    from aiohttp import web

    hub = _hub(tmp_path)
    hub.wifi_remote.request(MAT, "N" * 32, "p" * 63)  # the longest offer
    hub.rekey.request(MAT, "admin_request")
    hub._pending_cmds[MAT] = "ble"
    nonce = hub._issue_nonce("192.0.2.7")  # the address _Opened sends from

    class _Opened:
        secure = True
        transport = None
        can_read_body = False
        query = {"action": "new", "auth": MAT, "hash": hashlib.sha256(f"{MAT}:{SECRET}:{nonce}".encode()).hexdigest()}
        headers: dict[str, str] = {}
        remote = "192.0.2.7"
        path = "/session"

    async def serve() -> bytes:
        async def handler(_request: web.Request) -> web.Response:
            return await hub._handle_session(_Opened())  # type: ignore[arg-type]

        app = web.Application()
        app.router.add_get("/session", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /session HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        raw = await reader.read(65536)
        writer.close()
        await runner.cleanup()
        return raw

    raw = asyncio.run(serve())
    head, _, body = raw.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200 OK\r\n")
    lines = head.split(b"\r\n")
    wifi = [ln for ln in lines if ln.lower().startswith(b"x-yow-wifi:")]
    assert len(wifi) == 1
    assert head.find(b"X-Yow-Wifi") + len(wifi[0]) < 1024, "the offer line ends inside the first record's first kilobyte"
    value = wifi[0].split(b": ", 1)[1].decode()
    assert _decode(value, admin_key(MAT, SECRET))[1:] == (b"N" * 32, b"p" * 63)
    assert len(body) == int(next(ln for ln in lines if ln.lower().startswith(b"content-length:")).split(b": ")[1])


# --- the Bluetooth key change under the admin key (B27) ---------------------------------------------------------


def test_a_115_mat_gets_its_key_offer_under_the_admin_key_without_a_live_key(tmp_path: Path) -> None:
    from custom_components.openthings import rekey

    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    value = hub.rekey.header_for(hub.devices[MAT], False)
    assert value, "firmware 115 derives its own key: no live key has to be delivered first"
    raw = bytes.fromhex(value)
    ts, key = struct.unpack_from("<I", raw, 0)[0], raw[4:20]
    assert struct.unpack_from("<Q", raw, 20)[0] == siphash24(admin_key(MAT, SECRET), b"RKY1" + struct.pack("<I", ts) + key)
    assert struct.unpack_from("<Q", raw, 20)[0] != siphash24(derive_live_key(MAT, SECRET), b"RKY1" + struct.pack("<I", ts) + key)
    assert rekey.proof_key(hub.devices[MAT]) == admin_key(MAT, SECRET)


def test_a_114_mat_still_gets_its_offer_under_the_live_key_and_only_after_it_has_the_key(tmp_path: Path) -> None:
    from custom_components.openthings import rekey

    hub = _hub(tmp_path, firmware=114)
    hub.rekey.request(MAT, "admin_request")
    assert hub.rekey.header_for(hub.devices[MAT], False) is None
    assert hub.rekey.header_for(hub.devices[MAT], True)
    assert rekey.proof_key(hub.devices[MAT]) == derive_live_key(MAT, SECRET)


def _rekey_report(key: bytes, ts: int) -> bytes:
    head = b"YRKS" + bytes([1, 1, 0, 0]) + struct.pack("<I", ts)
    return head + struct.pack("<Q", siphash24(key, head))


def test_a_rekey_report_is_signed_by_the_admin_key_and_a_live_key_report_only_counts_for_old_mats(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hub.rekey.request(MAT, "admin_request")
    hub.rekey.header_for(hub.devices[MAT], False)
    ts = hub.rekey._pending[MAT]["sent"][-1]
    hub.rekey.handle_report(hub.devices[MAT], _rekey_report(derive_live_key(MAT, SECRET), ts))
    assert hub.rekey.status(MAT)["state"] == "pending", "a leaked live key cannot confirm a key change on a 115 mat"
    hub.rekey.handle_report(hub.devices[MAT], _rekey_report(admin_key(MAT, SECRET), ts))
    assert hub.rekey.status(MAT)["state"] == "confirmed"
    old = _hub(tmp_path / "old", firmware=114)
    old.rekey.request(MAT, "admin_request")
    old.rekey.header_for(old.devices[MAT], True)
    ts = old.rekey._pending[MAT]["sent"][-1]
    old.rekey.handle_report(old.devices[MAT], _rekey_report(derive_live_key(MAT, SECRET), ts))
    assert old.rekey.status(MAT)["state"] == "confirmed"


# --- absolute expiry, and a restart's decision that is written down once (round 3: H8, M5) --------


def test_nothing_past_its_limit_is_delivered_and_the_password_goes_with_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)
    t = [1_800_000_000.0]
    _now(monkeypatch, t)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    t[0] += wifi_remote.PENDING_MAX_S
    assert hub.wifi_remote.header_for(hub.devices[MAT]) is None, "the bed is empty and the mat is eligible, but the change is past its limit"
    status = hub.wifi_remote.status(MAT)
    assert (status["state"], status["outcome"]) == ("failed", "no_checkin")
    assert MAT not in hub.wifi_remote._pending and PASSWORD not in repr(hub.wifi_remote._last)


def test_an_offered_change_that_runs_out_ends_as_no_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path)
    t = [1_800_000_000.0]
    _now(monkeypatch, t)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    assert _offer(hub)
    t[0] += wifi_remote.PENDING_MAX_S
    status = hub.wifi_remote.status(MAT)
    assert (status["state"], status["outcome"], status["offers"]) == ("failed", "no_report", 1)


def test_a_change_cancelled_while_no_hub_served_is_dropped_by_the_next_hub(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    hub.wifi_remote.request(MAT, SSID, PASSWORD)
    hub.wifi_remote._pending[MAT].update(cancelled=True, password=b"")
    assert hub.wifi_remote.header_for(hub.devices[MAT]) is None
    assert hub.wifi_remote.status(MAT)["state"] == "none" and not hub.wifi_remote._pending


def test_a_restart_past_the_limit_ends_the_change_with_the_limit_as_its_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    before, after = _hub(tmp_path), _hub(tmp_path / "after")
    for hub in (before, after):
        hub.wifi_remote._store = store
    t = [1_800_000_000.0]
    _now(monkeypatch, t)
    before.wifi_remote.request(MAT, SSID, PASSWORD)
    assert _offer(before)
    limit = before.wifi_remote._pending[MAT]["expires_at"]
    t[0] = limit + 60

    async def go() -> None:
        await after.wifi_remote.async_load()
        status = after.wifi_remote.status(MAT)
        assert (status["state"], status["outcome"], status["finished_at"]) == ("failed", "no_report", limit)
        assert MAT not in after.wifi_remote._pending

    asyncio.run(go())


def test_a_change_dropped_at_restart_keeps_its_first_time_across_another_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    writer, first, second = _hub(tmp_path), _hub(tmp_path / "first"), _hub(tmp_path / "second")
    for hub in (writer, first, second):
        hub.wifi_remote._store = store
    t = [1_800_000_000.0]
    _now(monkeypatch, t)
    writer.wifi_remote.request(MAT, SSID, PASSWORD)  # saved, never offered

    async def go() -> None:
        await first.wifi_remote.async_load()  # restart 1 decides: dropped
        assert first.wifi_remote.status(MAT)["finished_at"] == t[0]
        assert MAT not in (store.data or {}).get("pending", {}), "written at once, not only at the next save"
        t[0] += 7200
        await second.wifi_remote.async_load()  # restart 2 only reads it back
        status = second.wifi_remote.status(MAT)
        assert (status["outcome"], status["finished_at"]) == ("restarted", 1_800_000_000.0)

    asyncio.run(go())
