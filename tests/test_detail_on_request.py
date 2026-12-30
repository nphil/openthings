"""Firmware 131+: the hub asks a mat for its stored minutes, once after a stay and whenever someone wants them.

The mat looks at the request right after the reply to its minute rows and forgets it at the end of the sync, so only that
reply counts, and the hub has to ask again until the minutes are there. Invented beds only.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from custom_components.openthings import hub as hub_module
from custom_components.openthings.const import (
    DETAIL_AFTER_EXIT_S,
    DETAIL_ON_REQUEST_MIN_FIRMWARE,
    DETAIL_TRIES,
    EVENT_ASLEEP,
    EVENT_IN_BED,
    EVENT_OUT_OF_BED,
)
from custom_components.openthings.debug_streams import SECTION_HEADERS
from custom_components.openthings.storage import DebugStreamStore
from tests.test_hub_auth import IP_A, MAT_A, Req, call, event, login, make_hub, status


class Mat:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hub, self.later, self.sid = make_hub(tmp_path), 0.0, ""
        real = time.time
        monkeypatch.setattr(hub_module.time, "time", lambda: real() + self.later)

    async def join(self, fw: int = DETAIL_ON_REQUEST_MIN_FIRMWARE) -> None:
        self.sid, _ = await login(self.hub, remote=IP_A, fw=fw)

    async def _send(self, handler: str, form: dict[str, Any], **kw: Any) -> str | None:
        resp = await call(self.hub, handler, Req(form, remote=IP_A, **{"secure": True, **kw}))
        assert status(resp) == 0
        return resp.headers.get("X-Yow-Cmd")

    async def rows(self, **kw: Any) -> str | None:
        return await self._send("_handle_measure", {"action": "storewamhf", "sessionid": self.sid, "userid": 42, "measuregrps": "[]"}, **kw)

    async def csv(self, monkeypatch: pytest.MonkeyPatch, rows: int) -> str | None:
        """The full minutes; how the sleep engine reads them is tested elsewhere, here only how many there were."""
        monkeypatch.setattr(self.hub.devices[MAT_A].engine, "ingest_maint_csv", lambda _data: rows)
        return await self._send("_handle_maint", {"action": "store", "type": "4", "sessionid": self.sid, "data": "x"})

    async def detail(self, minutes: int = 1) -> None:
        head = SECTION_HEADERS["MOV"]
        now = int(hub_module.time.time()) // 60 * 60
        rows = "".join(f"42,{now - 60 * k},3\n" for k in range(minutes, 0, -1))
        body = f"--- Begin of CSV for debug : MOV ---\n{head}\n{rows}--- End of CSV for debug : MOV ---\n\n".encode()
        query = {"action": "store", "source": "1", "type": "4", "format": "bin"}
        req = Req({}, remote=IP_A, secure=True, query=query, headers={"Session-Id": self.sid}, body=body)
        assert status(await call(self.hub, "_handle_maint", req)) == 0

    async def event(self, etype: int, ago: int = 0) -> str | None:
        resp = await call(self.hub, "_handle_event", event(self.sid, etype, int(hub_module.time.time()) - ago, remote=IP_A, secure=True))
        assert status(resp) == 0
        return resp.headers.get("X-Yow-Cmd")


def play(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Any, **join: int) -> None:
    async def go() -> None:
        mat = Mat(tmp_path, monkeypatch)
        mat.hub._debug_store = DebugStreamStore(tmp_path)
        await mat.join(**join)
        await script(mat)

    asyncio.run(go())


def test_a_request_is_repeated_until_the_minutes_come(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(mat: Mat) -> None:
        mat.hub.devices[MAT_A].hardware_settings["debug_streams"] = True
        assert await mat.rows() is None
        assert mat.hub.request_detail(MAT_A)
        assert await mat.rows() == "detail"
        assert await mat.csv(monkeypatch, 5) is None, "asked in the reply to the rows only"
        assert await mat.rows() == "detail", "the detailed night data is still missing"
        await mat.detail(minutes=0)
        assert await mat.rows() == "detail", "an upload without minutes is no answer"
        await mat.detail()
        assert await mat.rows() is None

    play(tmp_path, monkeypatch, script)


def test_without_detailed_night_data_the_full_minutes_are_the_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(mat: Mat) -> None:
        mat.hub.devices[MAT_A].hardware_settings["debug_streams"] = False
        mat.hub.request_detail(MAT_A)
        assert await mat.rows() == "detail"
        await mat.csv(monkeypatch, 0)
        assert await mat.rows() == "detail"
        await mat.csv(monkeypatch, 5)
        assert await mat.rows() is None

    play(tmp_path, monkeypatch, script)


def test_a_routine_upload_before_the_request_does_not_replace_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(mat: Mat) -> None:
        mat.hub.devices[MAT_A].hardware_settings["debug_streams"] = True
        await mat.event(EVENT_IN_BED)
        mat.later = 3600
        await mat.event(EVENT_OUT_OF_BED)
        await mat.detail()
        mat.later += DETAIL_AFTER_EXIT_S + 1
        assert await mat.rows() == "detail", "the minute of getting up was not in that upload"

    play(tmp_path, monkeypatch, script)


def test_it_gives_up_after_a_few_syncs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(mat: Mat) -> None:
        mat.hub.request_detail(MAT_A)
        assert [await mat.rows() for _ in range(DETAIL_TRIES + 2)] == ["detail"] * DETAIL_TRIES + [None, None]
        assert mat.hub.request_detail(MAT_A)
        assert await mat.rows() == "detail"

    play(tmp_path, monkeypatch, script)


def test_the_end_of_a_stay_asks_once_the_last_minute_is_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(mat: Mat) -> None:
        mat.hub.devices[MAT_A].hardware_settings["debug_streams"] = True
        await mat.event(EVENT_IN_BED)
        assert await mat.rows() is None
        mat.later = 3600
        assert await mat.event(EVENT_OUT_OF_BED) is None
        assert await mat.rows() is None, "the minute of getting up is not written yet"
        mat.later += DETAIL_AFTER_EXIT_S + 1
        assert await mat.rows() == "detail"
        await mat.detail()
        assert await mat.rows() is None

    play(tmp_path, monkeypatch, script)


def test_someone_back_in_bed_is_not_disturbed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(mat: Mat) -> None:
        await mat.event(EVENT_IN_BED)
        mat.later = 3600
        await mat.event(EVENT_OUT_OF_BED)
        mat.later += 60
        await mat.event(EVENT_IN_BED)
        mat.later += 3600
        assert await mat.rows() is None
        mat.hub.request_detail(MAT_A)
        await mat.event(EVENT_IN_BED)
        assert await mat.rows() == "detail", "someone asked for these"

    play(tmp_path, monkeypatch, script)


def test_what_the_mat_said_last_counts_not_what_arrived_last(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def late_exit(mat: Mat) -> None:
        mat.later = 3600
        await mat.event(EVENT_IN_BED)
        await mat.event(EVENT_OUT_OF_BED, ago=600)  # an old one, kept back by a lost connection
        mat.later += DETAIL_AFTER_EXIT_S + 1
        assert await mat.rows() is None

    async def lost_entry(mat: Mat) -> None:
        await mat.event(EVENT_IN_BED)
        mat.later = 3600
        await mat.event(EVENT_OUT_OF_BED)
        mat.later += 120
        await mat.event(EVENT_ASLEEP)
        mat.later += DETAIL_AFTER_EXIT_S
        assert await mat.rows() is None, "the mat says asleep only with someone in bed"

    play(tmp_path / "a", monkeypatch, late_exit)
    play(tmp_path / "b", monkeypatch, lost_entry)


def test_a_mat_put_back_on_older_firmware_is_not_asked_any_more(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(mat: Mat) -> None:
        mat.hub.request_detail(MAT_A)
        await mat.join(fw=DETAIL_ON_REQUEST_MIN_FIRMWARE - 1)
        assert await mat.rows() is None

    play(tmp_path, monkeypatch, script)


def test_another_command_goes_first_and_plain_http_never_carries_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(mat: Mat) -> None:
        mat.hub.request_detail(MAT_A)
        assert [await mat.rows(secure=False) for _ in range(DETAIL_TRIES + 1)] == [None] * (DETAIL_TRIES + 1)
        mat.hub.queue_device_command(MAT_A, "reboot")
        assert await mat.rows() == "reboot"
        assert await mat.rows() == "detail"

    play(tmp_path, monkeypatch, script)


def test_an_older_mat_is_never_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def script(mat: Mat) -> None:
        assert not mat.hub.request_detail(MAT_A)
        await mat.event(EVENT_IN_BED)
        mat.later = 3600
        await mat.event(EVENT_OUT_OF_BED)
        mat.later += DETAIL_AFTER_EXIT_S + 1
        assert await mat.rows() is None

    play(tmp_path, monkeypatch, script, fw=DETAIL_ON_REQUEST_MIN_FIRMWARE - 1)
