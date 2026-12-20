"""A mat's requests replayed as bytes through the real HTTP server (TLS and plain HTTP).

The byte layout follows the stock firmware's request builders (docs/FIRMWARE_DEBUG_STREAMS.md and
docs/FIRMWARE_RESEARCH.md): HTTP/1.1 keep-alive POSTs, form bodies for `/once`, `/session`,
`/v2/event`, `/v2/measure`, `/v2/activity` and the CSV `/maint`, and the binary `/maint` upload
(`format=bin`, chunked, session id only in the `Session-Id` header). No capture from a mat is
involved; what these tests add over calling the handlers is the real server in between: routing,
body and header parsing, chunked decoding, keep-alive and the transport the hub sees.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import ssl
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

from custom_components.openthings.const import MODEL_WSM02
from custom_components.openthings.hub import OpenThingsHub
from tests.test_hub_auth import MemStore

MAC = "00:24:e4:aa:00:01"
SECRET = "a" * 32
CSV = (
    "userid,start_time,sleep_stage,sleep_stage_bef_rewrite,still_awake,hr_median,rr_median,snoring,hrrr_gain,"
    "press_mean,mcu_temp,mic_rms,breathing_event_probability,apnea_hypopnea_index,hrv_sdnn_1,hrv_rmssd,"
    "afib_proba,mvt_score,hrv_quality_score\n42,{ts},2,2,0,54.5,14.0,0,255,4080,29.1,710,0,0,52,41,0,6,90"
)


def make_hub(tmp_path: Path) -> OpenThingsHub:
    return OpenThingsHub(
        None, lan_host="127.0.0.1", tls_port=0, http_port=0, enable_http=True, certs_dir=tmp_path / "certs",
        device_configs=[{"mac": MAC, "name": "Mat", "model": MODEL_WSM02, "secret": SECRET, "user_id": 42}],
    )


class Wire:
    """One keep-alive connection that speaks the mat's request bytes."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, hub: OpenThingsHub) -> None:
        self.reader, self.writer, self.hub = reader, writer, hub

    @classmethod
    async def open(cls, hub: OpenThingsHub, secure: bool) -> "Wire":
        if secure:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return cls(*await asyncio.open_connection("127.0.0.1", hub.bound_tls_port, ssl=ctx), hub)
        return cls(*await asyncio.open_connection("127.0.0.1", hub.bound_http_port), hub)

    async def send(self, raw: bytes) -> tuple[dict[str, str], dict[str, Any]]:
        self.writer.write(raw)
        await self.writer.drain()
        status_line = await self.reader.readline()
        assert b" 200 " in status_line, status_line
        headers: dict[str, str] = {}
        while (line := await self.reader.readline()) not in (b"\r\n", b""):
            key, _, value = line.decode().partition(":")
            headers[key.strip().lower()] = value.strip()
        body = await self.reader.readexactly(int(headers["content-length"]))
        return headers, json.loads(body)

    async def form(self, path: str, **fields: object) -> dict[str, Any]:
        body = urlencode(fields).encode()
        return (await self.send(
            b"POST " + path.encode() + b" HTTP/1.1\r\nHost: hub\r\nUser-Agent: Mozilla/4.0\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\nConnection: keep-alive\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        ))[1]

    async def binary_maint(self, sid: str, payload: bytes, mtype: int = 4) -> dict[str, Any]:
        """The debug upload: chunked body, the session only in the `Session-Id` header."""
        head = (
            f"POST /maint?action=store&source=1&type={mtype}&format=bin&appliver=116 HTTP/1.1\r\nHost: hub\r\n"
            f"Content-Type: application/x-binary\r\nBinary-Param: data\r\nSession-Id: {sid}\r\n"
            "Transfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n"
        ).encode()
        half = len(payload) // 2
        chunks = b"".join(f"{len(c):x}\r\n".encode() + c + b"\r\n" for c in (payload[:half], payload[half:]) if c)
        return (await self.send(head + chunks + b"0\r\n\r\n"))[1]

    async def login(self, fw: int = 116) -> str:
        once = (await self.form("/once", action="get"))["body"]["once"]
        digest = hashlib.sha256(f"{MAC}:{SECRET}:{once}".encode()).hexdigest()
        resp = await self.form(
            "/session", action="new", auth=MAC, hash=digest, mfgid=1441909, currentfw=fw, batterylvl=100,
            duration=5, wstarget=1, enrich="t", trademark=1, network=1, httpslink=2, hashmethod="sha256",
            withaccids=1, redir=1,
        )
        assert resp["status"] == 0
        return str(resp["body"]["sessionid"])

    async def close(self) -> None:
        self.writer.close()
        await self.writer.wait_closed()


async def everything_a_mat_sends(wire: Wire, sid: str, now: int) -> None:
    """Every request kind the stock firmware makes in a session; each must be accepted (status 0)."""
    assert (await wire.form("/v2/event", action="fire", sessionid=sid, type=74, epoch=now, userid=42))["status"] == 0
    # The real shape: parallel `types`, `dates` and `vasistas` (one row of values per minute).
    row = [{"model": 32, "types": [44, 11, 57], "dates": [now - 60], "vasistas": [[2, 54, 14]]}]
    assert (await wire.form("/v2/measure", action="storewamhf", sessionid=sid, userid=42, measuregrps=json.dumps(row)))["status"] == 0
    stored = [
        night.samples[now - 60]
        for night in wire.hub.devices[MAC].engine.nights.values()
        if (now - 60) in night.samples
    ]
    assert stored, "the minute was not stored"
    assert (stored[0].stage, stored[0].hr, stored[0].rr) == (2, 54, 14)
    csv = CSV.format(ts=now - 120)
    assert (await wire.form("/maint", action="store", source=1, type=4, sessionid=sid, mac=MAC, data=csv))["status"] == 0
    assert (await wire.binary_maint(sid, b"section\n1,2,3\n4,5,6\n"))["status"] == 0
    assert (await wire.form("/v2/activity", action="store", sessionid=sid, userid=42, model=32, subcategory=1, startdate=now - 3600))["status"] == 0
    assert (await wire.form("/v2/device", action="get", sessionid=sid, userid=42))["status"] == 0
    assert (await wire.form("/v2/association", action="get", sessionid=sid, userid=42))["status"] == 0
    assert (await wire.form("/session", action="delete", sessionid=sid))["status"] == 0


async def serve(hub: OpenThingsHub, payload: dict[str, Any] | None = None) -> OpenThingsHub:
    if payload is not None:
        hub._store = MemStore(payload)
    await hub.async_start()
    return hub


@pytest.mark.parametrize("secure", [True, False], ids=["tls", "http"])
def test_a_whole_session_through_the_real_server(tmp_path: Path, secure: bool) -> None:
    async def go() -> None:
        hub = await serve(make_hub(tmp_path))
        try:
            wire = await Wire.open(hub, secure)
            sid = await wire.login()
            await everything_a_mat_sends(wire, sid, int(time.time()))
            assert hub.devices[MAC].engine.in_bed is True
            assert hub.devices[MAC].last_secure is secure
            # The deleted session is over; the next login is a fresh one on the same socket.
            assert (await wire.form("/v2/event", action="fire", sessionid=sid, type=75, epoch=int(time.time()), userid=42))["status"] == 2555
            await everything_a_mat_sends(wire, await wire.login(), int(time.time()))
            await wire.close()
        finally:
            await hub.async_stop()

    asyncio.run(go())


@pytest.mark.parametrize("secure", [True, False], ids=["tls", "http"])
@pytest.mark.parametrize("lost_save", [False, True], ids=["clean_restart", "crash_before_save"])
def test_after_a_restart_the_binary_upload_comes_first_and_is_accepted(tmp_path: Path, secure: bool, lost_save: bool) -> None:
    """The mat reuses its session id; the first request after the restart is the header-only upload."""

    async def go() -> None:
        first = await serve(make_hub(tmp_path))
        try:
            before = first._build_storage_payload()
            wire = await Wire.open(first, secure)
            sid = await wire.login()
            after = first._build_storage_payload()
            await wire.close()
        finally:
            await first.async_stop()

        second = await serve(make_hub(tmp_path), before if lost_save else after)
        try:
            wire = await Wire.open(second, secure)
            assert (await wire.binary_maint(sid, b"section\n1,2,3\n"))["status"] == 0
            await everything_a_mat_sends(wire, sid, int(time.time()))
            await wire.close()
        finally:
            await second.async_stop()

    asyncio.run(go())


@pytest.mark.parametrize("secure", [True, False], ids=["tls", "http"])
@pytest.mark.parametrize("how", ["deleted", "from_0_10_18"])
def test_a_mat_with_a_session_the_hub_ended_logs_in_again_and_carries_on(tmp_path: Path, secure: bool, how: str) -> None:
    async def go() -> None:
        first = await serve(make_hub(tmp_path))
        try:
            wire = await Wire.open(first, secure)
            sid = await wire.login()
            if how == "deleted":
                assert (await wire.form("/session", action="delete", sessionid=sid))["status"] == 0
            payload = first._build_storage_payload()
            await wire.close()
        finally:
            await first.async_stop()
        if how == "from_0_10_18":
            payload.pop("session_state")
            payload["sessions"] = {sid: MAC}

        second = await serve(make_hub(tmp_path), payload)
        try:
            wire = await Wire.open(second, secure)
            assert (await wire.binary_maint(sid, b"section\n1,2,3\n"))["status"] == 2555  # "open a new session"
            assert (await wire.form("/v2/event", action="fire", sessionid=sid, type=74, epoch=int(time.time()), userid=42))["status"] == 2555
            assert second.devices[MAC].engine.in_bed is False
            await everything_a_mat_sends(wire, await wire.login(), int(time.time()))
            await wire.close()
        finally:
            await second.async_stop()

    asyncio.run(go())
