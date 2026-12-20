"""Who the hub believes: every mat request rides on a session the hub issued.

The request sequences below are the ones the stock-based firmware (105 to 116) sends, taken from
its request builders (see docs/ARCHITECTURE.md, "How a mat authenticates"): `/once`, `/session`
`action=new`, then `sessionid=` (or the `Session-Id` header of a binary upload) on every
`/v2/event`, `/v2/measure`, `/maint`, `/v2/activity`, `/v2/device` and `/v2/association`
request, and `/session` `action=delete`. All of it must be accepted over TLS and over plain HTTP.
Anything without such a session must be refused and must change nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

from custom_components.openthings.const import (
    MODEL_WSM02,
    NONCE_PER_SOURCE,
    NONCE_SOURCES,
    SESSION_LIMIT,
    SESSION_MAX_AGE_S,
    SESSIONS_PER_MAT,
)
from custom_components.openthings.hub import OpenThingsHub

MAT_A = "00:24:e4:aa:00:01"
MAT_B = "00:24:e4:aa:00:02"
SECRET_A = "a" * 32
SECRET_B = "b" * 32
IP_A = "192.0.2.10"
IP_B = "192.0.2.11"
STRANGER = "203.0.113.9"


class Req:
    """What the handlers read of an aiohttp request."""

    def __init__(
        self,
        params: dict[str, Any] | None = None,
        *,
        remote: str,
        secure: bool,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        content_type: str = "application/x-www-form-urlencoded",
    ) -> None:
        self.query = dict(query or {})
        self._body = body if body is not None else (urlencode(params).encode() if params else b"")
        self.can_read_body = bool(self._body)
        self.headers = dict(headers or {})
        self.content_type = content_type
        self.remote = remote
        self.secure = secure
        self.transport = None

    async def read(self) -> bytes:
        return self._body


def make_hub(tmp_path: Path) -> OpenThingsHub:
    def cfg(mac: str, secret: str, uid: int) -> dict[str, Any]:
        return {"mac": mac, "name": mac, "model": MODEL_WSM02, "secret": secret, "user_id": uid, "user_name": "x"}

    return OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        certs_dir=tmp_path / "certs",
        device_configs=[cfg(MAT_A, SECRET_A, 42), cfg(MAT_B, SECRET_B, 43)],
    )


def body_of(resp: Any) -> dict[str, Any]:
    return json.loads(resp.body)


async def call(hub: OpenThingsHub, name: str, req: Req) -> Any:
    return await getattr(hub, name)(req)


async def login(
    hub: OpenThingsHub, mac: str = MAT_A, secret: str = SECRET_A, *, remote: str = IP_A,
    secure: bool = True, fw: int = 116,
) -> tuple[str, Any]:
    once = body_of(await call(hub, "_handle_once", Req({"action": "get"}, remote=remote, secure=secure)))
    nonce = once["body"]["once"]
    digest = hashlib.sha256(f"{mac}:{secret}:{nonce}".encode()).hexdigest()
    resp = await call(
        hub,
        "_handle_session",
        Req(
            {
                "action": "new", "auth": mac, "hash": digest, "mfgid": 1441909, "currentfw": fw,
                "batterylvl": 100, "duration": 5, "wstarget": 1, "enrich": "t", "trademark": 1,
                "network": 1, "httpslink": 2, "hashmethod": "sha256", "withaccids": 1, "redir": 1,
            },
            remote=remote,
            secure=secure,
        ),
    )
    data = body_of(resp)
    return (data["body"]["sessionid"] if data["status"] == 0 else ""), resp


def event(sid: str, etype: int, epoch: int, *, remote: str, secure: bool, uid: int = 42) -> Req:
    return Req(
        {"action": "fire", "sessionid": sid, "type": etype, "epoch": epoch, "userid": uid},
        remote=remote, secure=secure,
    )


def status(resp: Any) -> int:
    return int(body_of(resp)["status"])


@pytest.mark.parametrize("fw", [105, 109, 116])
@pytest.mark.parametrize("secure", [True, False], ids=["tls", "http"])
def test_every_request_a_real_mat_sends_is_accepted(tmp_path: Path, fw: int, secure: bool) -> None:
    """Replays one whole check-in of firmware `fw` with the request shapes of its builders."""

    async def go() -> None:
        hub = make_hub(tmp_path)
        dev = hub.devices[MAT_A]
        now = int(time.time())

        # The join test of firmware 116 probes /once first (no login, no state).
        assert status(await call(hub, "_handle_once", Req({"action": "probe"}, remote=IP_A, secure=secure))) == 0

        sid, resp = await login(hub, remote=IP_A, secure=secure, fw=fw)
        assert sid and len(sid) <= 30
        assert dev.firmware_version == fw and dev.session_count == 1 and dev.last_secure is secure

        def r(**kw: Any) -> dict[str, Any]:
            return {"remote": IP_A, "secure": secure, **kw}

        # /v2/event: action=fire&sessionid=..&type=..&epoch=..&userid=..
        assert status(await call(hub, "_handle_event", event(sid, 74, now - 600, **r()))) == 0
        assert dev.engine.in_bed is True
        # /v2/measure: action=storewamhf&sessionid=..&userid=..&measuregrps=[..]
        grps = json.dumps([{"model": 63, "format": "byvasistas", "types": [44, 11], "dates": [now - 1000], "vasistas": [[1, 2]]}])
        assert status(await call(hub, "_handle_measure", Req(
            {"action": "storewamhf", "sessionid": sid, "userid": 42, "measuregrps": grps}, **r()))) == 0
        # /maint: action=store&source=1&type=4&sessionid=..&mac=..&data=<csv>, and type=1
        for mtype in (4, 1):
            assert status(await call(hub, "_handle_maint", Req(
                {"action": "store", "source": 1, "type": mtype, "sessionid": sid, "mac": MAT_A, "data": "userid,start_time\n"},
                **r()))) == 0
        # /maint?format=bin with the Session-Id header only (debug streams, clips, wlog uploads)
        for mtype in (4, 5, 9):
            resp = await call(hub, "_handle_maint", Req(
                query={"action": "store", "source": "1", "type": str(mtype), "format": "bin"},
                headers={"Session-Id": sid}, body=b"x" * 64, content_type="application/x-binary", **r()))
            assert status(resp) == 0
        # /v2/activity: action=store&model=63&subcategory=..&sessionid=..&userid=..&completed=..
        resp = await call(hub, "_handle_activity", Req(
            {"action": "store", "model": 63, "subcategory": 1, "sessionid": sid, "userid": 42, "completed": 0,
             "startdate": now - 3600}, **r()))
        assert status(resp) == 0 and body_of(resp)["body"]["id"] > 0
        # /v2/device and /v2/association carry the session and have no state to protect
        assert status(await call(hub, "_handle_device", Req(
            {"action": "getgatewayinfo", "sessionid": sid, "mac_addresses": "[]"}, **r()))) == 0
        assert status(await call(hub, "_handle_association", Req(
            {"action": "create", "sessionid": sid, "sessionidaccount": "x"}, **r()))) == 0
        assert status(await call(hub, "_handle_event", event(sid, 75, now - 300, **r()))) == 0
        assert dev.engine.in_bed is False
        # /session: action=delete&sessionid=..
        assert status(await call(hub, "_handle_session", Req({"action": "delete", "sessionid": sid}, **r()))) == 0
        assert sid not in hub._sessions

    asyncio.run(go())


class MemStore:
    """What Home Assistant's storage gives the hub back after a restart."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    async def async_load(self) -> dict[str, Any]:
        return self.payload

    async def async_save(self, _data: Any) -> None:
        return None

    def async_delay_save(self, *_a: Any) -> None:
        return None


async def restarted(tmp_path: Path, payload: dict[str, Any]) -> OpenThingsHub:
    again = make_hub(tmp_path)
    again._store = MemStore(payload)
    await again.async_load_storage()
    return again


def header_only_upload(sid: str, *, remote: str, secure: bool) -> Req:
    """The firmware's binary debug upload: the session id only in the `Session-Id` header."""
    return Req(
        query={"action": "store", "source": "1", "type": "4", "format": "bin"},
        headers={"Session-Id": sid, "Content-Type": "application/x-binary", "Binary-Param": "data"},
        body=b"hdr\n1,2,3\n", remote=remote, secure=secure, content_type="application/x-binary",
    )


def test_the_session_survives_a_home_assistant_restart(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        sid, _ = await login(hub, remote=IP_A, secure=True)
        again = await restarted(tmp_path, hub._build_storage_payload())

        # Restored from storage, before any request is made: the identity is the hub's own record.
        assert again._sessions[sid] == MAT_A
        assert again._session_owner(sid) is again.devices[MAT_A]

        now = int(time.time())
        assert status(await call(again, "_handle_event", event(sid, 74, now, remote=IP_A, secure=True))) == 0
        assert again.devices[MAT_A].engine.in_bed is True
        # The binary debug upload, which names its session only in a header, is the first request.
        assert status(await call(again, "_handle_maint", header_only_upload(sid, remote=IP_A, secure=True))) == 0

    asyncio.run(go())


def test_a_session_issued_but_not_yet_saved_survives_a_crash(tmp_path: Path) -> None:
    """The 30 s save had not run: the hub proves it issued the id by its tag, from any address."""

    async def go() -> None:
        hub = make_hub(tmp_path)
        before_login = hub._build_storage_payload()  # the last save that reached the disk
        sid, _ = await login(hub, remote=IP_A, secure=True)
        again = await restarted(tmp_path, before_login)
        assert sid not in again._sessions
        now = int(time.time())

        # Header-only first, from the mat's address, then a form request from a changed address.
        assert status(await call(again, "_handle_maint", header_only_upload(sid, remote=IP_A, secure=False))) == 0
        assert again._sessions[sid] == MAT_A
        again._sessions.clear()
        assert status(await call(again, "_handle_event", event(sid, 74, now, remote=IP_B, secure=True))) == 0
        assert again.devices[MAT_A].engine.in_bed is True and again.devices[MAT_B].engine.in_bed is False

    asyncio.run(go())


def test_an_id_the_hub_did_not_issue_proves_nothing(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        sid, _ = await login(hub, remote=IP_A, secure=True)
        hub._sessions.clear()
        now = int(time.time())
        forged = sid[:-1] + ("0" if sid[-1] != "0" else "1")
        invented = "ab" * 15
        for bad in (forged, invented, "stale_sid", sid[:29]):
            assert status(await call(hub, "_handle_event", event(bad, 74, now, remote=IP_A, secure=True))) == 2555, bad
            assert status(await call(hub, "_handle_maint", header_only_upload(bad, remote=IP_A, secure=True))) == 2555
        # A named mat and its own address add nothing to an id that is not the hub's.
        assert status(await call(hub, "_handle_maint", Req(
            {"action": "store", "source": 1, "type": 4, "sessionid": invented, "mac": MAT_A, "data": "x"},
            remote=IP_A, secure=False))) == 2555
        assert hub.devices[MAT_A].engine.in_bed is False
        assert not hub._revoked_sessions, "refused guesses are not recorded"
        # A session of another hub (another key) is no better.
        other = make_hub(tmp_path)
        foreign, _ = await login(other, remote=IP_A, secure=True)
        assert status(await call(hub, "_handle_event", event(foreign, 74, now, remote=IP_A, secure=True))) == 2555

    asyncio.run(go())


def test_a_deleted_session_is_never_brought_back_by_recovery(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        sid, _ = await login(hub, remote=IP_A, secure=True)
        now = int(time.time())
        assert status(await call(hub, "_handle_session", Req(
            {"action": "delete", "sessionid": sid}, remote=IP_A, secure=True))) == 0
        assert sid not in hub._sessions

        # Neither with the table emptied (same process) nor after a restart from the saved state.
        hub._sessions.clear()
        assert status(await call(hub, "_handle_event", event(sid, 74, now, remote=IP_A, secure=True))) == 2555
        saved = await restarted(tmp_path, hub._build_storage_payload())
        assert status(await call(saved, "_handle_event", event(sid, 74, now, remote=IP_A, secure=True))) == 2555
        assert status(await call(saved, "_handle_maint", header_only_upload(sid, remote=IP_A, secure=True))) == 2555
        assert saved.devices[MAT_A].engine.in_bed is False

        # The mat logs in again the normal way and carries on.
        sid2, _ = await login(saved, remote=IP_A, secure=True)
        assert sid2 != sid
        assert status(await call(saved, "_handle_event", event(sid2, 74, now, remote=IP_A, secure=True))) == 0

    asyncio.run(go())


def test_a_session_dropped_for_newer_ones_or_grown_old_is_not_recovered(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        sids = [(await login(hub, remote=IP_A, secure=True))[0] for _ in range(SESSIONS_PER_MAT + 2)]
        now = int(time.time())
        hub._sessions.clear()
        assert status(await call(hub, "_handle_event", event(sids[0], 74, now, remote=IP_A, secure=True))) == 2555
        assert status(await call(hub, "_handle_event", event(sids[-1], 74, now, remote=IP_A, secure=True))) == 0

        # Past its age, an id the table no longer holds is refused (a real, tagged id with an old stamp).
        head = f"{now - SESSION_MAX_AGE_S - 60:08x}{'cd' * 4}"
        old = head + hub._session_tag(MAT_A, head)
        assert status(await call(hub, "_handle_event", event(old, 74, now, remote=IP_A, secure=True))) == 2555
        head = f"{now - SESSION_MAX_AGE_S + 600:08x}{'cd' * 4}"
        fresh_enough = head + hub._session_tag(MAT_A, head)
        assert status(await call(hub, "_handle_event", event(fresh_enough, 74, now, remote=IP_A, secure=True))) == 0
        # A stamp from the future is no better.
        head = f"{now + 3600:08x}{'cd' * 4}"
        future = head + hub._session_tag(MAT_A, head)
        assert status(await call(hub, "_handle_event", event(future, 75, now, remote=IP_A, secure=True))) == 2555

    asyncio.run(go())


def test_a_store_from_0_10_18_is_migrated_not_trusted(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        payload = hub._build_storage_payload()
        del payload["session_state"]
        payload["sessions"] = {"a" * 30: MAT_A, "b" * 30: MAT_B}  # what that release wrote

        caplog.set_level(logging.INFO, logger="custom_components.openthings")
        again = await restarted(tmp_path, payload)
        assert not again._sessions, "legacy ids are not imported as live sessions"
        assert "not carried over (2)" in caplog.text
        now = int(time.time())
        assert status(await call(again, "_handle_event", event("a" * 30, 74, now, remote=IP_A, secure=True))) == 2555

        # Normal reconnection: /once, /session, then everything is accepted; and the next save is v2.
        sid, _ = await login(again, remote=IP_A, secure=True)
        assert status(await call(again, "_handle_event", event(sid, 74, now, remote=IP_A, secure=True))) == 0
        saved = again._build_storage_payload()
        assert "sessions" not in saved and saved["session_state"]["v"] == 2
        assert saved["session_state"]["live"] == {sid: MAT_A}

    asyncio.run(go())


def test_the_session_key_and_revocations_are_saved_and_not_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        caplog.set_level(logging.DEBUG, logger="custom_components.openthings")
        hub = make_hub(tmp_path)
        sid, _ = await login(hub, remote=IP_A, secure=True)
        await call(hub, "_handle_session", Req({"action": "delete", "sessionid": sid}, remote=IP_A, secure=True))
        state = hub._build_storage_payload()["session_state"]
        assert state["revoked"] == [sid] and state["key"] == hub._session_key.hex()
        assert hub._session_key.hex() not in caplog.text
        assert hub._session_key.hex() not in repr(hub.devices[MAT_A]) and SECRET_A not in repr(hub.devices[MAT_A])

    asyncio.run(go())


ENDPOINTS = ("_handle_event", "_handle_maint", "_handle_activity", "_handle_measure")


@pytest.mark.parametrize("secure", [True, False], ids=["tls", "http"])
def test_requests_without_a_hub_session_are_refused_and_change_nothing(tmp_path: Path, secure: bool) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        sid, _ = await login(hub, remote=IP_A, secure=secure)
        dev = hub.devices[MAT_A]
        seen = dev.last_seen
        now = int(time.time())
        hub.queue_device_command(MAT_A, "reboot")
        hub._pending_clips[MAT_A] = "clips_on"
        before = dict(hub._sessions)

        def forged(session: str, *, name_the_mat: bool) -> list[tuple[str, Req]]:
            # Everything a forger can know (MAC, user id, the mat's address) except a hub session.
            common: dict[str, Any] = {"sessionid": session}
            if name_the_mat:
                common |= {"auth": MAT_A, "mac": MAT_A, "userid": 42}
            grid = [
                ("_handle_event", {"action": "fire", "type": 74, "epoch": now, **common}),
                ("_handle_maint", {"action": "store", "source": 1, "type": 4, "data": "userid,start_time\n1,2", **common}),
                ("_handle_activity", {"action": "store", "startdate": now, **common}),
                ("_handle_measure", {"action": "storewamhf", "measuregrps": "[]", **common}),
            ]
            out = [(n, Req(p, remote=IP_A, secure=secure)) for n, p in grid]
            out.append(("_handle_maint", Req(
                query={"action": "store", "type": "4", "format": "bin"}, headers={"Session-Id": session},
                body=b"x" * 32, content_type="application/x-binary", remote=IP_A, secure=secure)))
            return out

        for session in ("", "not-a-session", "0" * 30):
            # From the mat's own address but naming no mat (and with no session): nothing.
            for name, req in forged(session, name_the_mat=False):
                resp = await call(hub, name, req)
                assert status(resp) == 2555, (name, session)
                assert not [h for h in resp.headers if h.lower().startswith("x-yow")], (name, session)
            # From anywhere else, naming the mat does not help either.
            for name, req in forged(session, name_the_mat=True):
                req.remote = STRANGER
                assert status(await call(hub, name, req)) == 2555, (name, session)

        assert hub.devices[MAT_A].engine.in_bed is False
        assert dev.last_seen == seen
        assert hub._sessions == before, "a refused request never creates a session"
        assert hub.get_pending_command(MAT_A) == "reboot" and hub._pending_clips[MAT_A] == "clips_on"

    asyncio.run(go())


@pytest.mark.parametrize("secure", [True, False], ids=["tls", "http"])
def test_nobody_without_a_login_can_spend_a_queued_command(tmp_path: Path, secure: bool) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        dev = hub.devices[MAT_A]
        await login(hub, remote=IP_A, secure=secure)  # the hub now knows the mat's address
        hub.queue_device_command(MAT_A, "reboot")
        hub._pending_clips[MAT_A] = "clips_on"

        for remote in (IP_A, STRANGER):  # even the mat's own address, before it has logged in
            resp = await call(hub, "_handle_once", Req({"action": "get"}, remote=remote, secure=secure))
            assert not [h for h in resp.headers if h.lower().startswith("x-yow")]
            resp = await call(hub, "_handle_session", Req({"action": "delete", "sessionid": "nope"}, remote=remote, secure=secure))
            assert not [h for h in resp.headers if h.lower().startswith("x-yow")]
        assert hub.get_pending_command(MAT_A) == "reboot" and hub._pending_clips[MAT_A] == "clips_on"

        _sid, resp = await login(hub, remote=IP_A, secure=secure)
        assert resp.headers["X-Yow-Cmd"] == "reboot", "the mat that logs in gets it"
        assert hub.get_pending_command(MAT_A) is None
        assert dev.session_count == 2

    asyncio.run(go())


def test_the_live_key_and_live_command_go_only_over_tls(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        hub.queue_device_command(MAT_A, "live")
        _sid, plain = await login(hub, remote=IP_A, secure=False)
        assert status(plain) == 0
        assert "X-Yow-Live-Key" not in plain.headers and "X-Yow-Live-Target" not in plain.headers
        assert plain.headers.get("X-Yow-Cmd") != "live"
        assert hub.get_pending_command(MAT_A) == "live", "stays queued for the next TLS check-in"
        assert hub.devices[MAT_A].last_secure is False

        _sid, tls = await login(hub, remote=IP_A, secure=True)
        assert tls.headers["X-Yow-Cmd"] == "live"
        assert len(tls.headers["X-Yow-Live-Key"]) == 32 and "X-Yow-Live-Target" in tls.headers
        assert hub.get_pending_command(MAT_A) is None

    asyncio.run(go())


def test_a_nonce_works_once_and_only_for_the_address_that_asked(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        nonce = body_of(await call(hub, "_handle_once", Req({"action": "get"}, remote=IP_A, secure=True)))["body"]["once"]
        digest = hashlib.sha256(f"{MAT_A}:{SECRET_A}:{nonce}".encode()).hexdigest()

        def new(remote: str) -> Req:
            return Req({"action": "new", "auth": MAT_A, "hash": digest, "currentfw": 116}, remote=remote, secure=True)

        assert status(await call(hub, "_handle_session", new(STRANGER))) == 2555, "someone else's nonce"
        first = await call(hub, "_handle_session", new(IP_A))
        assert status(first) == 0
        assert status(await call(hub, "_handle_session", new(IP_A))) == 2555, "the same answer again is a replay"
        assert len(hub._sessions) == 1

    asyncio.run(go())


def test_a_flood_from_one_address_cannot_flush_a_mats_nonce_or_grow_the_tables(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        nonce = body_of(await call(hub, "_handle_once", Req({"action": "get"}, remote=IP_A, secure=False)))["body"]["once"]
        for i in range(400):
            await call(hub, "_handle_once", Req({"action": "get"}, remote=STRANGER, secure=False))
            await call(hub, "_handle_event", event(f"sid{i}", 74, int(time.time()), remote=STRANGER, secure=False))
        assert len(hub._sessions) == 0
        assert len(hub._nonces[STRANGER]) <= NONCE_PER_SOURCE

        digest = hashlib.sha256(f"{MAT_A}:{SECRET_A}:{nonce}".encode()).hexdigest()
        resp = await call(hub, "_handle_session", Req({"action": "new", "auth": MAT_A, "hash": digest}, remote=IP_A, secure=False))
        assert status(resp) == 0, "the mat's own nonce survived the flood"

        for i in range(NONCE_SOURCES * 3):  # a spray from many addresses stays bounded
            await call(hub, "_handle_once", Req({"action": "get"}, remote=f"198.51.100.{i}", secure=False))
        assert len(hub._nonces) <= NONCE_SOURCES

    asyncio.run(go())


def test_the_session_table_is_capped_per_mat_and_in_total(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        sids = [(await login(hub, remote=IP_A, secure=True))[0] for _ in range(SESSIONS_PER_MAT + 5)]
        assert sum(1 for m in hub._sessions.values() if m == MAT_A) == SESSIONS_PER_MAT
        assert sids[-1] in hub._sessions and sids[0] not in hub._sessions
        for i in range(SESSION_LIMIT * 2):
            hub._remember_session(f"x{i}", MAT_B if i % 2 else MAT_A)
        assert len(hub._sessions) <= SESSION_LIMIT

    asyncio.run(go())
