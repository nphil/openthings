"""Pure presence-freshness helpers (no Home Assistant imports)."""

from __future__ import annotations

from collections.abc import Iterable

# A sleeping mat only reports every 30-33 min, so 45 min of silence while
# occupied means it stopped reporting. An empty mat reports every ~2 min.
STALE_IN_BED_S = 45 * 60
STALE_EMPTY_S = 10 * 60


def mat_is_stale(last_seen: float, in_bed: bool, now: float) -> bool:
    """True when a mat that was seen before has been silent too long.

    ``last_seen`` 0 means "never seen"; that is not stale (callers report it
    as unknown / not yet seen instead).
    """
    if last_seen <= 0:
        return False
    limit = STALE_IN_BED_S if in_bed else STALE_EMPTY_S
    return (now - last_seen) > limit


MAT_NEVER_SEEN = "never_seen"
MAT_FRESH = "fresh"
MAT_STALE = "stale"


def mat_freshness(last_seen: float, in_bed: bool, now: float) -> str:
    """One authoritative word for the card: ``never_seen``, ``stale`` or ``fresh``.

    Only a mat that has never reported is ``never_seen`` (imported history does not
    count); a mat that reported before and went silent is ``stale``.
    """
    if last_seen <= 0:
        return MAT_NEVER_SEEN
    return MAT_STALE if mat_is_stale(last_seen, in_bed, now) else MAT_FRESH


def shared_bed_available(members: Iterable[tuple[float, bool]], expected: int, now: float) -> bool:
    """Shared-bed sensors are available only when every member (``expected``
    of them, at least 2) has been seen and none is stale.

    ``members`` is ``(last_seen, in_bed)`` per member found in the hub.
    """
    rows = list(members)
    if expected < 2 or len(rows) != expected:
        return False
    return all(seen > 0 and not mat_is_stale(seen, in_bed, now) for seen, in_bed in rows)


def shared_bed_in_bed(mode: str, states: list[bool]) -> bool | None:
    """Combine member ``in_bed`` flags: ``anyone`` = any, otherwise all of >= 2."""
    if not states:
        return None
    if mode == "anyone":
        return any(states)
    return len(states) >= 2 and all(states)


def newer_presence(
    cur_ts: int, mirror_ts: int, mirror_in_bed: bool
) -> tuple[bool, int] | None:
    """Presence to adopt from a storage mirror, or None to keep the current one.

    The copy with the later ``last_presence_ts`` wins, so a later exit event
    held only in the mirror is not lost.
    """
    if mirror_ts > cur_ts:
        return bool(mirror_in_bed), int(mirror_ts)
    return None
