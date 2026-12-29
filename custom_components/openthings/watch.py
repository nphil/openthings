"""A sleeper's own watch, or other sensors, as a second witness of their night. Optional, per mat.

The mat's rows are never changed. What a night's witness says is kept beside them (`NightSession.watch`)
and applied to a copy as the last step before the report, after the two mats of a bed were compared:

- Heart rate: skin beats mattress. Where the mat is far off every reading of the watch around that
  minute, or has none, the watch's reading takes its place.
- Awake: only proof counts, such as a phone in use. A watch's own idea of sleep and its stages is not
  used, it is no better than the mat's.

A LibreWatch entity stands for its whole watch: minute readings with their own times, and the proof of
being awake. Any other entity is read from Home Assistant's recorder, so it helps only if it updates
every few minutes during the night.

The first half is pure. `WatchLinks` fetches; it is the only part that needs Home Assistant.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from functools import partial
from statistics import fmean, median
from typing import Any

_LOGGER = logging.getLogger(__name__)

OFF_BY = 8  # bpm from every reading of the watch around the minute: the mat is wrong
AROUND_MIN = 2  # minutes on either side
MIN_AROUND = 2  # readings needed there to say anything
MAX_SHIFT_MIN = 5  # the two clocks, or how each dates its minute, may differ by this much
MIN_COMPARED = 60  # minutes with both, below which a night's shift is not known and the watch is left out
CAP = 20  # bpm: a wild reading must not decide the shift

LIBREWATCH = "librewatch"
LOOK_BACK_S = 90 * 86400  # as long as LibreWatch keeps minute readings by default
SETTLED_S = 24 * 3600  # a watch hands its night over within a day; until then look again
AGAIN_S = 1800
HOLD_MIN = 3  # an entity that does not change is not written again: its value counts this much longer

ASLEEP = (1, 2, 3)
_STAGE_TOTALS = {
    1: ("sleep_light", "lightsleepduration"),
    2: ("sleep_deep", "deepsleepduration"),
    3: ("sleep_rem", "remsleepduration"),
}
_AWAKE_TOTALS = ("awake", "wakeupduration")
_STAGE_COUNTS = ("wakeupcount", "durationtosleep", "durationtowakeup", "durationtobedout")


def _minute(ts: float) -> int:
    return int(ts) // 60 * 60


def clock_shift(mat: Mapping[int, float], watch: Mapping[int, float]) -> int | None:
    """Minutes to add to the mat's time to meet the watch's, None when too little overlaps."""
    best: tuple[float, int, int] | None = None
    for shift in range(-MAX_SHIFT_MIN, MAX_SHIFT_MIN + 1):
        off = [min(CAP, abs(hr - watch[t + shift * 60])) for t, hr in mat.items() if t + shift * 60 in watch]
        if len(off) >= MIN_COMPARED:
            found = (round(fmean(off), 3), abs(shift), shift)
            best = found if best is None else min(best, found)
    return None if best is None else best[2]


def night_record(
    samples: Mapping[int, Any], heart: Mapping[int, float], awake: Iterable[tuple[int, int]]
) -> dict[str, Any]:
    """What to keep of a witness beside a night: plain data, in the mat's own time."""
    mat = {_minute(t): s.hr for t, s in samples.items() if s.stage != 15 and s.hr and 35 <= s.hr <= 150}
    shift = clock_shift(mat, heart)
    minutes = [_minute(t) for t in samples]
    record: dict[str, Any] = {"awake": [[int(start), int(end)] for start, end in awake]}
    if shift is not None:
        first = min(minutes) - AROUND_MIN * 60
        span = range(first, max(minutes) + AROUND_MIN * 60 + 1, 60)
        record |= {"shift": shift, "t0": first, "hr": [heart.get(t + shift * 60) for t in span]}
    return record


def apply_watch(
    samples: dict[int, Any], summary: dict[str, Any], events: dict[str, Any], record: Mapping[str, Any]
) -> dict[str, int]:
    """Correct this copy of a night in place; says how many minutes were compared, agreed and changed.

    `sleep_engine.correct_by_watch` calls it and sees to the night's heart totals.
    """
    stats = {"compared": 0, "agreed": 0, "corrected": 0, "awake_min": 0}
    heart, t0 = record.get("hr") or [], record.get("t0", 0)
    awake = record.get("awake") or []
    for t, s in samples.items():
        if s.stage == 15:
            continue
        at = (_minute(t) - t0) // 60
        near = [v for v in heart[max(0, at - AROUND_MIN) : at + AROUND_MIN + 1] if v is not None] if at >= 0 else []
        if len(near) >= MIN_AROUND:
            stats["compared"] += 1
            if s.hr and min(abs(s.hr - v) for v in near) <= OFF_BY:
                stats["agreed"] += 1
            else:
                s.hr = float(median(near))
                stats["corrected"] += 1
        if s.stage in ASLEEP and any(start < t + 60 and end > t for start, end in awake):
            _move_minute(summary, events, s.stage)
            s.stage = 0
            stats["awake_min"] += 1
    if stats["awake_min"]:
        for totals in (summary, events):
            for key in _STAGE_COUNTS:
                totals.pop(key, None)
    return stats


def _move_minute(summary: dict[str, Any], events: dict[str, Any], stage: int) -> None:
    """One minute less in the mat's own total of this stage, one more awake."""
    for totals, asleep_key, awake_key in zip((summary, events), _STAGE_TOTALS[stage], _AWAKE_TOTALS, strict=True):
        if totals.get(asleep_key) is not None:
            totals[asleep_key] = max(0, int(totals[asleep_key]) - 60)
        if totals.get(awake_key) is not None:
            totals[awake_key] = int(totals[awake_key]) + 60


class WatchLinks:
    """Fetches what each linked watch or sensor said about the finished nights of its mat."""

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self._tried: dict[tuple[str, str, str], float] = {}  # (mac, night, source) -> when it was last asked for
        self._task: asyncio.Task[None] | None = None

    def tick(self) -> None:
        """Called once a minute: start a round when a night is due and none is running."""
        if self.hub.hass is None or (self._task is not None and not self._task.done()):
            return
        due = [(dev, night) for dev in self.hub.devices.values() for night in self._due(dev)]
        if due:
            self._task = asyncio.get_running_loop().create_task(self._round(due))

    async def async_stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    @staticmethod
    def source(dev: Any) -> str:
        """Names the link, so another one, or none, replaces what an earlier one said."""
        return "|".join((dev.heart_entity_id, dev.awake_entity_id)) if dev.heart_entity_id or dev.awake_entity_id else ""

    def _due(self, dev: Any) -> list[Any]:
        source, now = self.source(dev), time.time()
        due = []
        for night in dev.engine.nights.values():
            old = night.watch.get("source", "")
            if not source or not night.samples:
                if old:
                    due.append(night)  # unlinked: take the corrections back
                continue
            if night.in_progress or night.end_ts < now - LOOK_BACK_S:
                continue
            if old == source and night.watch["as_of"] >= night.end_ts + SETTLED_S:
                continue
            if now - self._tried.get((dev.mac, night.night_id, source), 0) >= AGAIN_S:
                due.append(night)
        return due

    async def _round(self, due: list[tuple[Any, Any]]) -> None:
        for dev, night in due:
            source = self.source(dev)
            self._tried[(dev.mac, night.night_id, source)] = time.time()
            record: dict[str, Any] = {}
            if source:
                try:
                    heart, awake = await self._read(dev, night.start_ts - 600, night.end_ts + 600)
                except Exception as err:  # noqa: BLE001 - another integration's fault must not reach the mats
                    _LOGGER.info("Could not read the sensors linked to mac=%s: %s", dev.mac, type(err).__name__)
                    continue
                record = {**night_record(night.samples, heart, awake), "source": source, "as_of": int(time.time())}
            if dev.engine.set_watch(night.night_id, record):
                self.hub.night_corrected(dev.mac)
            await asyncio.sleep(0)

    async def _read(self, dev: Any, start: int, end: int) -> tuple[dict[int, float], list[tuple[int, int]]]:
        """(minute -> heart rate, [start, end] of being awake for sure) between two times."""
        from homeassistant.helpers import entity_registry as er

        begin, until = datetime.fromtimestamp(start, UTC), datetime.fromtimestamp(end, UTC)
        heart: dict[int, float] = {}
        awake: list[tuple[int, int]] = []
        entry = er.async_get(self.hub.hass).async_get(dev.heart_entity_id) if dev.heart_entity_id else None
        if entry is not None and entry.platform == LIBREWATCH and entry.device_id:
            span = {"device_id": entry.device_id, "start": begin, "end": until}
            samples = await self._ask("get_samples", {**span, "metrics": ["heart_rate"]})
            heart = {_minute(t): float(v) for t, v in samples["metrics"]["heart_rate"]["samples"]}
            awake = [(a["start"], a["end"]) for a in (await self._ask("get_sleep", span))["awake"]]
        elif dev.heart_entity_id:
            for changed, value in await self._history(dev.heart_entity_id, begin, until):
                try:
                    bpm = float(value)
                except ValueError:
                    bpm = 0.0
                for t in range(_minute(changed), _minute(changed) + HOLD_MIN * 60 + 1, 60):
                    heart.pop(t, None)
                    if 30 <= bpm <= 220:
                        heart[t] = bpm
        if dev.awake_entity_id:
            states = await self._history(dev.awake_entity_id, begin, until)
            ends = [changed for changed, _ in states[1:]] + [float(end)]
            awake += [(int(at), int(to)) for (at, state), to in zip(states, ends, strict=True) if state == "on"]
        return heart, awake

    async def _ask(self, service: str, data: dict[str, Any]) -> Any:
        return await self.hub.hass.services.async_call(
            LIBREWATCH, service, data, blocking=True, return_response=True
        )

    async def _history(self, entity_id: str, start: datetime, end: datetime) -> list[tuple[float, str]]:
        """(when, state) of an entity between two times, the state it began with included."""
        from homeassistant.components.recorder import get_instance, history

        found = await get_instance(self.hub.hass).async_add_executor_job(
            partial(history.state_changes_during_period, self.hub.hass, start, end, entity_id, no_attributes=True)
        )
        return [(max(s.last_changed, start).timestamp(), s.state) for s in found.get(entity_id, [])]
