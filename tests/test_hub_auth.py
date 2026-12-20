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


def test_the_session_survives_a_home_assistant_restart(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        sid, _ = await login(hub, remote=IP_A, secure=True)
        payload = hub._build_storage_payload()

        class Store:
            async def async_load(self) -> dict[str, Any]:
                return payload

            async def async_save(self, _data: Any) -> None:
                return None

            def async_delay_save(self, *_a: Any) -> None:
                return None

        again = make_hub(tmp_path)
        again._store = Store()
        await again.async_load_storage()
        now = int(time.time())
        assert status(await call(again, "_handle_event", event(sid, 74, now, remote=IP_A, secure=True))) == 0
        assert again.devices[MAT_A].engine.in_bed is True

    asyncio.run(go())


def test_a_session_lost_in_a_crash_continues_only_from_the_mats_own_address(tmp_path: Path) -> None:
    async def go() -> None:
        hub = make_hub(tmp_path)
        sid, _ = await login(hub, remote=IP_A, secure=True)
        hub._sessions.clear()  # a crash before the 30 s save: the mat still uses `sid`
        now = int(time.time())

        # From another address, or naming no mat, the old session proves nothing.
        assert status(await call(hub, "_handle_event", event(sid, 74, now, remote=STRANGER, secure=True))) == 2555
        assert status(await call(hub, "_handle_event", Req(
            {"action": "fire", "sessionid": sid, "type": 74, "epoch": now}, remote=IP_A, secure=True))) == 2555
        # Naming another mat's user id from this address does not make it that mat.
        assert status(await call(hub, "_handle_event", event(sid, 74, now, remote=IP_A, secure=True, uid=43))) == 2555
        assert hub.devices[MAT_A].engine.in_bed is False and hub.devices[MAT_B].engine.in_bed is False

        # The mat itself, from its address, continues and the session is known again.
        assert status(await call(hub, "_handle_event", event(sid, 74, now, remote=IP_A, secure=True))) == 0
        assert hub._sessions[sid] == MAT_A
        # The firmware's CSV upload names the mat by `mac` instead of `userid`.
        hub._sessions.clear()
        assert status(await call(hub, "_handle_maint", Req(
            {"action": "store", "source": 1, "type": 4, "sessionid": sid, "mac": MAT_A, "data": "userid,start_time\n"},
            remote=IP_A, secure=False))) == 0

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
