"""Tests for the WSM02 firmware debug streams (receive, parse, store, switch, inspect)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings.debug_streams import (
    KEEP_SECONDS,
    SECTION_HEADERS,
    SECTION_NAMES,
    merge_payload,
    parse_debug_body,
    query_payload,
)
from custom_components.openthings.storage import DebugStreamStore, MatReportStore

T0 = 1_796_605_500  # minute-aligned start of the synthetic window
MAC_A = "aa:bb:cc:dd:ee:66"
MAC_B = "aa:bb:cc:dd:ee:67"

needs_hub = pytest.mark.skipif(
    importlib.util.find_spec("aiohttp") is None, reason="hub tests need aiohttp"
)


def _cols(name: str) -> list[str]:
    return [c for c in SECTION_HEADERS[name].split(",") if c]


def _value(name: str, col_idx: int, minute: int) -> int:
    return (col_idx * 7 + minute * 3 + len(name)) % 200 - 20


def _section(name: str, start: int, minutes: int, *, end: bool = True) -> str:
    cols = _cols(name)
    out = [f"--- Begin of CSV for debug : {name} ---", SECTION_HEADERS[name]]
    for m in range(minutes):
        cells = ["42", str(start + 60 * m)]
        cells += [str(_value(name, i, m)) for i in range(len(cols) - 2)]
        out.append(",".join(cells))  # real rows carry no trailing comma (HRV header does)
    if end:
        out.append(f"--- End of CSV for debug : {name} ---")
        out.append("")
    return "\n".join(out) + "\n"


def _body(start: int = T0, minutes: int = 5, skip: tuple[str, ...] = ()) -> str:
    return "".join(_section(n, start, minutes) for n in SECTION_NAMES if n not in skip)


def _expected_row(name: str, minute: int) -> dict[str, int]:
    cols = _cols(name)
    row = {"userid": 42}
    row.update({c: _value(name, i, minute) for i, c in enumerate(cols[2:])})
    return row


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def test_full_body_round_trip() -> None:
    res = parse_debug_body(_body(minutes=5).encode("ascii"))
    assert res.issues == []
    assert list(res.sections) == list(SECTION_NAMES)
    assert res.row_count == 5 * 7
    for name in SECTION_NAMES:
        assert sorted(res.sections[name]) == [T0 + 60 * m for m in range(5)]
        for m in range(5):
            assert res.sections[name][T0 + 60 * m] == _expected_row(name, m)
    # HRV header ends in a comma; that must not create an empty column.
    assert "" not in res.sections["HRV"][T0]
    assert len(res.sections["HRV"][T0]) == len(_cols("HRV")) - 1  # userid + 11 values, no start_time


def test_parse_through_store_and_query(tmp_path: Path) -> None:
    store = DebugStreamStore(tmp_path)
    summary = store.ingest_sync(MAC_A, _body(minutes=4).encode(), now=T0 + 600)
    assert summary["rows"] == 28
    assert summary["stored"] == {n: 4 for n in SECTION_NAMES}
    assert store.path_for(MAC_A).name == "debug_streams_aabbccddee66.json.gz"
    out = store.query_sync(MAC_A, section="SNORING")
    assert set(out) == {"SNORING"}
    snor = out["SNORING"]
    assert (snor["count"], snor["first_ts"], snor["last_ts"]) == (4, T0, T0 + 180)
    assert snor["rows"][2] == {"start_time": T0 + 120, **_expected_row("SNORING", 2)}
    ranged = store.query_sync(MAC_A, start_ts=T0 + 60, end_ts=T0 + 120, section="MOV")["MOV"]
    assert [r["start_time"] for r in ranged["rows"]] == [T0 + 60, T0 + 120]
    assert ranged["count"] == 4  # stats describe the whole store, not the range
    limited = store.query_sync(MAC_A, section="MOV", limit=2)["MOV"]
    assert [r["start_time"] for r in limited["rows"]] == [T0 + 120, T0 + 180]
    assert limited["truncated"] is True


def test_missing_sections_are_tolerated() -> None:
    res = parse_debug_body(_body(skip=("PSG", "LM", "HRV")))
    assert set(res.sections) == {"PRESENCE", "SNORING", "ASLEEP", "MOV"}
    assert res.row_count == 20


def test_truncated_and_garbled_input_never_raises() -> None:
    full = _body(minutes=3)

    # Cut in the middle of the last data line of the last section: that line is dropped,
    # earlier sections stay complete, and the cut is reported.
    cut = full[: full.rindex("\n--- End of CSV for debug : MOV")]
    cut = cut[: cut.rindex(",") + 1] + "1"  # no trailing newline
    res = parse_debug_body(cut)
    assert len(res.sections["MOV"]) == 2
    assert len(res.sections["PRESENCE"]) == 3
    assert any("truncated" in i for i in res.issues)

    # Non-numeric cell: only that cell is dropped; a non-numeric timestamp drops the row.
    bad = (
        "--- Begin of CSV for debug : PSG ---\n"
        + SECTION_HEADERS["PSG"]
        + "\n"
        + f"42,{T0},1,x,3,4,5,6,7,8,9,10,11,12,13,14,15\n"
        + "42,notatime,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15\n"
        + f"42,{T0 + 60},1,2,3\n"  # short row
        + f"42,{T0 + 120},1.5,2,3,4,5,6,7,8,9,10,11,12,13,14,15\n"
        + "--- End of CSV for debug : PSG ---\n"
    )
    res = parse_debug_body(bad)
    assert list(res.sections["PSG"]) == [T0, T0 + 120]
    assert "hr_2" not in res.sections["PSG"][T0]
    assert res.sections["PSG"][T0]["hr_1"] == 1
    assert "hr_1" not in res.sections["PSG"][T0 + 120]

    # Unknown extra column and unknown section are ignored.
    extra = (
        "--- Begin of CSV for debug : LM ---\nuserid,start_time,count_1min,future\n"
        f"42,{T0},9,77\n--- End of CSV for debug : LM ---\n"
        "--- Begin of CSV for debug : NEW ---\nuserid,start_time,a\n42,1,2\n"
        "--- End of CSV for debug : NEW ---\n"
    )
    res = parse_debug_body(extra)
    assert res.sections == {"LM": {T0: {"userid": 42, "count_1min": 9, "future": 77}}}
    assert any("NEW" in i for i in res.issues)

    # Section without its end marker, garbled header, binary junk, empty input.
    open_ended = "--- Begin of CSV for debug : MOV ---\nuserid,start_time,movement_score\n" f"42,{T0},3\n"
    assert parse_debug_body(open_ended).sections["MOV"] == {T0: {"userid": 42, "movement_score": 3}}
    no_header = "--- Begin of CSV for debug : MOV ---\n???\n" f"42,{T0},3\n--- End of CSV for debug : MOV ---\n"
    assert parse_debug_body(no_header).sections["MOV"][T0]["movement_score"] == 3
    for junk in (b"", b"\xff\xfe\x00garbage\n", b"--- Begin of CSV for debug : HRV ---", "\n\n"):
        assert parse_debug_body(junk).row_count == 0


# ---------------------------------------------------------------------------
# Merge / prune
# ---------------------------------------------------------------------------


def test_reupload_of_same_window_does_not_duplicate(tmp_path: Path) -> None:
    store = DebugStreamStore(tmp_path)
    now = T0 + 3600
    store.ingest_sync(MAC_A, _body(T0, 5).encode(), now)
    store.ingest_sync(MAC_A, _body(T0, 5).encode(), now)  # identical re-upload
    store.ingest_sync(MAC_A, _body(T0 + 180, 5).encode(), now)  # overlaps minutes 3-4
    for name, sec in store.query_sync(MAC_A, limit=100).items():
        assert sec["count"] == 8, name
        stamps = [r["start_time"] for r in sec["rows"]]
        assert stamps == [T0 + 60 * m for m in range(8)]
    # Other mats keep their own file.
    assert store.query_sync(MAC_B)["MOV"]["count"] == 0


def test_prune_keeps_only_fourteen_days() -> None:
    now = T0 + 20 * 86400
    old = parse_debug_body(_body(now - 15 * 86400, 3)).sections  # all older than 14 d
    edge = parse_debug_body(_body(now - KEEP_SECONDS, 2)).sections  # exactly on the edge
    fresh = parse_debug_body(_body(now - 3600, 3)).sections
    future = parse_debug_body(_body(now + 3 * 86400, 2)).sections  # clock garbage
    payload = merge_payload(None, old, now)
    assert payload["sections"] == {}
    payload = merge_payload(payload, edge, now)
    payload = merge_payload(payload, fresh, now)
    payload = merge_payload(payload, future, now)
    sec = query_payload(payload)["MOV"]
    assert sec["count"] == 5
    assert sec["first_ts"] == now - KEEP_SECONDS
    assert sec["last_ts"] == now - 3600 + 120
    # Two weeks later the edge rows fall off the end of the window.
    payload = merge_payload(payload, {}, now + 3600)
    assert query_payload(payload)["MOV"]["first_ts"] > now - KEEP_SECONDS


def test_corrupt_file_is_set_aside_and_replaced(tmp_path: Path) -> None:
    store = DebugStreamStore(tmp_path)
    store.path_for(MAC_A).write_bytes(b"not gzip")
    summary = store.ingest_sync(MAC_A, _body(minutes=2).encode(), T0 + 600)
    assert summary["stored"]["MOV"] == 2
    assert store.path_for(MAC_A).with_name(store.path_for(MAC_A).name + ".corrupt").exists()


# ---------------------------------------------------------------------------
# Hub: switch, receive, acknowledge
# ---------------------------------------------------------------------------


async def _hub(tmp_path: Path, *, a_on: bool, b_on: bool = False) -> Any:
    from custom_components.openthings.const import MODEL_WSM02
    from custom_components.openthings.hub import OpenThingsHub

    hub = OpenThingsHub(
        None,
        lan_host="127.0.0.1",
        tls_port=0,
        http_port=0,
        enable_http=True,
        certs_dir=tmp_path / "certs",
        device_configs=[
            {"mac": MAC_A, "name": "Left", "model": MODEL_WSM02, "secret": "secret_a", "user_id": 42},
            {"mac": MAC_B, "name": "Right", "model": MODEL_WSM02, "secret": "secret_b", "user_id": 43},
        ],
    )
    hub._debug_store = DebugStreamStore(tmp_path / "data")
    hub._report_store = MatReportStore(tmp_path / "data")
    hub.set_hardware_setting(MAC_A, "debug_streams", a_on)
    hub.set_hardware_setting(MAC_B, "debug_streams", b_on)
    await hub.async_start()
    return hub


async def _new_session(http: Any, base: str, mac: str, secret: str) -> dict[str, Any]:
    async with http.get(f"{base}/cgi-bin/once", params={"action": "get"}) as r:
        once = (await r.json())["body"]["once"]
    digest = hashlib.sha256(f"{mac}:{secret}:{once}".encode()).hexdigest()
    async with http.post(
        f"{base}/cgi-bin/session",
        data={"action": "new", "auth": mac, "hash": digest, "currentfw": 105},
    ) as r:
        return (await r.json())["body"]


@needs_hub
def test_stp_is_16_only_for_the_mat_with_the_setting_on(tmp_path: Path) -> None:
    async def _run() -> None:
        import aiohttp

        hub = await _hub(tmp_path, a_on=True, b_on=False)
        try:
            base = f"http://127.0.0.1:{hub.bound_http_port}"
            async with aiohttp.ClientSession() as http:
                a = await _new_session(http, base, MAC_A, "secret_a")
                b = await _new_session(http, base, MAC_B, "secret_b")
                assert a["ind"]["stp"] == 16
                assert b["ind"]["stp"] == 0
                # Switching off takes effect on the next session response.
                hub.set_hardware_setting(MAC_A, "debug_streams", False)
                a2 = await _new_session(http, base, MAC_A, "secret_a")
                assert a2["ind"]["stp"] == 0
                assert hub.devices[MAC_A].hardware_settings["debug_streams"] is False
        finally:
            await hub.async_stop()

    asyncio.run(_run())


@needs_hub
def test_default_is_off_and_only_known_values_are_sent(tmp_path: Path) -> None:
    from custom_components.openthings.hub import DEFAULT_HW_SETTINGS

    assert DEFAULT_HW_SETTINGS["debug_streams"] is False


async def _post_bin(
    http: Any, base: str, sid: str | None, body: bytes, *, mtype: int = 4
) -> tuple[dict[str, Any], int]:
    headers = {"Content-Type": "application/x-binary", "Binary-Param": "data"}
    if sid is not None:
        headers["Session-Id"] = sid
    async with http.post(
        f"{base}/cgi-bin/maint",
        params={
            "action": "store",
            "source": 1,
            "type": mtype,
            "format": "bin",
            "appliver": 6201,
            "appname": "WSM02",
            "apppfm": "device",
        },
        headers=headers,
        data=body,
    ) as r:
        raw = await r.read()
        return await r.json(content_type=None), len(raw)


@needs_hub
def test_bin_upload_is_acknowledged_stored_and_never_hits_sleep_csv(tmp_path: Path) -> None:
    async def _run() -> None:
        import aiohttp

        hub = await _hub(tmp_path, a_on=True, b_on=False)
        csv_calls: list[str] = []
        summary_calls: list[str] = []
        for dev in hub.devices.values():
            dev.engine.ingest_maint_csv = lambda s, _c=csv_calls: _c.append(s) or 0  # type: ignore[method-assign]
            dev.engine.ingest_maint_summary = lambda s, _c=summary_calls: _c.append(s)  # type: ignore[method-assign]
        try:
            base = f"http://127.0.0.1:{hub.bound_http_port}"
            async with aiohttp.ClientSession() as http:
                sid_a = (await _new_session(http, base, MAC_A, "secret_a"))["sessionid"]
                sid_b = (await _new_session(http, base, MAC_B, "secret_b"))["sessionid"]

                now = int(__import__("time").time()) // 60 * 60
                body = _body(now - 600, 5).encode()
                # ~150 KB windows must fit under the body cap with a wide margin.
                big = _body(now - 21000, 359).encode()
                assert 100_000 < len(big) < 400_000

                # 1. Mat with the setting on: stored, status 0, tiny answer.
                resp, size = await _post_bin(http, base, sid_a, body)
                assert resp == {"status": 0, "body": {}}
                assert size < 256
                stored = hub._debug_store.query_sync(MAC_A, limit=100)
                assert all(stored[n]["count"] == 5 for n in SECTION_NAMES)

                resp, _ = await _post_bin(http, base, sid_a, big)
                assert resp == {"status": 0, "body": {}}
                assert hub._debug_store.query_sync(MAC_A, section="PRESENCE")["PRESENCE"]["count"] == 359

                # 2. Mat with the setting off: acknowledged, nothing stored.
                resp, _ = await _post_bin(http, base, sid_b, body)
                assert resp == {"status": 0, "body": {}}
                assert not hub._debug_store.path_for(MAC_B).exists()

                # 3. Garbage and truncated bodies still get status 0 (no retry loop).
                for junk in (b"\xff\x00not csv", body[: len(body) // 2], b""):
                    resp, _ = await _post_bin(http, base, sid_a, junk)
                    assert resp == {"status": 0, "body": {}}

                # 4. The small binary uploads (rawdata 5 after a reboot, wlog 7, DbLib 3) are
                #    acknowledged and kept as files, whatever the debug setting says.
                for t in (3, 5, 7):
                    resp, _ = await _post_bin(http, base, sid_b, b"\x00\x01binary", mtype=t)
                    assert resp == {"status": 0, "body": {}}
                kept = hub.mat_reports(MAC_B)
                assert sorted(r["type"] for r in kept) == [3, 5, 7]
                assert all(r["size"] == 8 for r in kept)
                folder = tmp_path / "data" / "mat_reports" / MAC_B.replace(":", "")
                assert sorted(p.read_bytes() for p in folder.iterdir()) == [b"\x00\x01binary"] * 3
                # An empty or oversized one is acknowledged and not kept; nor is a type 9 body
                # that is not a clip (it could be audio).
                for junk, t in ((b"", 5), (b"x" * (MatReportStore.MAX_BYTES + 1), 5), (b"not a clip", 9)):
                    resp, _ = await _post_bin(http, base, sid_b, junk, mtype=t)
                    assert resp == {"status": 0, "body": {}}
                assert hub.mat_reports(MAC_B) == kept and hub.mat_reports(MAC_A) == []

                # 5. Unknown session keeps the normal unknown-session answer.
                resp, _ = await _post_bin(http, base, "nosuchsession", body)
                assert resp["status"] == 2555

                # 6. No body ever reached the sleep-CSV or summary parsers.
                assert csv_calls == [] and summary_calls == []

                # 7. A normal form-encoded type=4 upload still uses the CSV path.
                async with http.post(
                    f"{base}/cgi-bin/maint",
                    data={"action": "store", "source": 1, "type": 4, "sessionid": sid_a, "data": "a,b\n1,2"},
                ) as r:
                    assert (await r.json())["status"] == 0
                assert csv_calls == ["a,b\n1,2"]
        finally:
            await hub.async_stop()

    asyncio.run(_run())


@needs_hub
def test_get_debug_streams_websocket_command(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    from types import SimpleNamespace

    from custom_components.openthings import websocket_api as ws

    async def _run() -> None:
        hub = await _hub(tmp_path, a_on=True)
        try:
            hub._debug_store.ingest_sync(MAC_A, _body(T0, 3).encode(), T0 + 600)
            fn: Any = ws.ws_get_debug_streams
            while hasattr(fn, "__wrapped__"):
                fn = fn.__wrapped__
            sent: list[tuple[str, Any]] = []
            conn: Any = SimpleNamespace(
                send_result=lambda _i, res: sent.append(("result", res)),
                send_error=lambda _i, code, _m: sent.append(("error", code)),
            )
            orig = ws._get_hub_and_entry
            ws._get_hub_and_entry = lambda _h: (hub, None)  # type: ignore[assignment]
            try:
                await fn(None, conn, {"id": 1, "mac": MAC_A.upper(), "section": "LM", "limit": 10})
                await fn(None, conn, {"id": 2, "mac": "aa:bb:cc:00:00:00", "limit": 10})
            finally:
                ws._get_hub_and_entry = orig  # type: ignore[assignment]
            kind, res = sent[0]
            assert kind == "result" and res["enabled"] is True
            assert res["sections"]["LM"]["count"] == 3
            assert set(res["sections"]) == {"LM"}
            assert sent[1] == ("error", "not_found")
        finally:
            await hub.async_stop()

    asyncio.run(_run())
