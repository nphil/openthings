"""Learning a mat's partner limits from finished nights: the maths, and the way into the mats."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.openthings import night_learning as learning
from custom_components.openthings.calibration_session import CalibrationError
from custom_components.openthings.presence_model import PresenceSettings
from custom_components.openthings.sleep_engine import MinuteSample, NightSession
from test_calibration_session import A, B, Rig, released, scenario, solo_poses
from async_helpers import until

EMPTY = 3000
OWN = 3300  # what the sleeper puts on their mat, 0.01 mmHg
FELT = 700  # ... and the partner alone
PLAIN = PresenceSettings(hour_ends=True, air_is_nobody=True)
SLEEPER, PARTNER, NOBODY = (1021, 8000, 300), (700, 250, 300), (0, 200, 0)  # score, movement, heart peak
FAINT = (700, 60, 300)  # a sleeper on the edge of their mat, as still as the partner feels


def night(
    number: int,
    alone_first: int = 0,
    alone_after: int = 0,
    own: int = OWN,
    felt: int = FELT,
    asleep: int = 200,
    partner: tuple[int, int, int] = PARTNER,
) -> learning.Night:
    """The partner in bed alone for ``alone_first`` minutes, both, the partner alone again, then nobody.

    The mat's rows call the partner a person (stage 0 or 1); the report knows better.
    """
    plan = (
        [(15, 0, NOBODY, False)] * 12
        + [(0, felt, partner, False)] * alone_first
        + [(0, own, SLEEPER, True)] * 5
        + [(1, own, SLEEPER, True)] * asleep
        + [(1, felt, partner, False)] * alone_after
        + [(15, 0, NOBODY, False)] * 12
    )
    start = 1_798_000_000 // 60 * 60 + number * 86400
    minutes, rows, report = [], {}, {}
    for i, (stage, load, row, mine) in enumerate(plan):
        t = start + 60 * i
        minutes.append((t, stage, EMPTY + load))
        rows[t] = row
        report[t] = mine
    built = learning.build_night(str(number), minutes, rows, report)
    assert built is not None
    return built


def usual(count: int, first: int = 0) -> list[learning.Night]:
    return [night(first + i) for i in range(count)]


def test_the_mat_alone_takes_the_partner_for_its_sleeper() -> None:
    away, stayed, _ = learning.wrong_minutes(night(0, alone_first=30, alone_after=30), PLAIN)
    assert away == 0 and stayed >= 58  # both stretches, but for a minute of noticing
    assert learning.wrong_minutes(night(1), PLAIN) == (0, 0, 0)


def missed(nights: list[learning.Night], limits: learning.Limits) -> int:
    """Minutes the sleeper is called away with these limits and not without them."""
    on = learning.limited(PLAIN, limits)
    return sum(max(0, learning.wrong_minutes(n, on)[0] - learning.wrong_minutes(n, PLAIN)[0]) for n in nights)


def test_nights_teach_limits_that_hold_on_nights_they_were_not_learned_from() -> None:
    nights = [*usual(5), night(5, alone_first=40), night(6, alone_after=35), night(7, alone_first=20, alone_after=20)]
    lesson = learning.learn(nights, PLAIN)
    assert lesson is not None and lesson.ready and not lesson.misses
    assert lesson.nights == 8 and lesson.now[1] > 100 and lesson.better_nights == 3
    assert lesson.after[0] == 0 and lesson.after[1] <= 12
    ratio, weight, entry = lesson.limits
    # Between what the partner puts on the mat and what the sleeper does, and never over half of that.
    assert FELT < entry <= 0.5 * OWN and FELT < weight * 25 <= 0.5 * OWN and ratio in learning.RATIOS


def test_without_a_reason_to_move_the_limits_stay_at_the_careful_default() -> None:
    ratio, weight, entry = learning.learn(usual(8), PLAIN).limits
    assert (ratio, weight, entry) == (32, round(0.3 * OWN / 25), int(0.4 * OWN))


@pytest.mark.parametrize(
    ("nights", "why"),
    [
        ([*usual(3), night(3, alone_first=40), night(4, alone_after=40)], "too few nights"),
        (usual(12), "never mistaken"),
    ],
)
def test_nothing_is_offered_without_proof(nights: list[learning.Night], why: str) -> None:
    lesson = learning.learn(nights, PLAIN)
    assert lesson is not None and not lesson.ready, why


def test_one_night_can_be_offered_but_not_sent_unasked() -> None:
    """The owner knows whether that night was real; the hub cannot."""
    lesson = learning.learn([*usual(9), night(9, alone_first=60)], PLAIN)
    assert lesson.ready and lesson.better_nights == 1 < learning.STEADY_NIGHTS


def lightly(
    one: learning.Night, at: int, count: int = 1, load: int = FELT, row: tuple[int, int, int] = PARTNER
) -> learning.Night:
    """The same night, its sleeper lying so lightly for some minutes that the mat feels only the partner."""
    asleep = [t for t, stage, press in one.minutes if stage == 1 and press == one.minutes[60][2]]
    light = set(asleep[at : at + count])
    minutes = [(t, stage, EMPTY + load if t in light else press) for t, stage, press in one.minutes]
    built = learning.build_night(one.night_id, minutes, {**one.rows, **dict.fromkeys(light, row)}, one.own)
    assert built is not None and light <= {t for t, mine in built.own.items() if mine}
    return built


def test_the_limits_that_are_sent_are_proven_themselves() -> None:
    """Seven fits that miss nobody say nothing about the eighth, the one made from all nights."""
    first = [*usual(2), *(night(2 + i, alone_first=40) for i in range(4))]
    heavy = lightly(night(6, alone_after=120, own=5000, felt=1100), 80, load=1300)
    strict = (16, round(0.4 * OWN / 25), int(0.4 * OWN))  # what that night alone asks for
    assert missed([heavy], strict) == 1 and learning.wrong_minutes(heavy, learning.limited(PLAIN, strict))[1] < 5
    lesson = learning.learn([*first, heavy], PLAIN)
    assert lesson.ready and missed([*first, heavy], lesson.limits) == 0


def test_limits_that_would_have_missed_the_sleeper_on_a_new_night_are_not_offered() -> None:
    """Knowing that night, the limits spare its sleeper. The next such night nobody knows."""
    nights = [*usual(5), *(night(5 + i, alone_first=40) for i in range(3)), *(night(8 + i, alone_after=40) for i in range(3))]
    light = lightly(night(11), 80, count=10)
    assert missed([light], learning.learn(nights, PLAIN).limits) >= 10
    lesson = learning.learn([*nights, light], PLAIN)
    assert lesson.limits is not None and missed([light], lesson.limits) == 0
    assert lesson.after[1] <= learning.MAX_LEFT * lesson.now[1] and not lesson.ready


def test_sitting_up_for_a_moment_before_lying_down_changes_nothing() -> None:
    """She sat there for two minutes, just over the limit: nobody was missed, and the limit stays."""
    nights = [*usual(6), *(night(6 + i, alone_first=40) for i in range(2))]
    learned = learning.learn(nights, PLAIN).limits
    one = night(8)
    first = [t for t, mine in one.own.items() if mine][:2]
    sat = [(t, stage, EMPTY + learned[2] + 50 if t in first else press) for t, stage, press in one.minutes]
    sitting = learning.build_night("sat", sat, one.rows, one.own)
    assert missed([sitting], learned) == 0
    lesson = learning.learn([*nights, sitting], PLAIN)
    assert lesson.ready and lesson.limits == learned


@pytest.mark.parametrize("close", ["weight", "ratio"])
def test_limits_need_room_on_every_night(close: str) -> None:
    """A light spell just outside the limits is no proof: the next one may be a little lighter, or stiller."""
    nights = [*usual(5), *(night(5 + i, alone_first=40, alone_after=30) for i in range(3))]
    ratio, weight, _entry = limits = learning.learn(nights, PLAIN).limits
    if close == "weight":
        spell = lightly(night(20), 80, count=10, load=weight * learning.WEIGHT_UNIT + 40)
    else:
        spell = lightly(night(20), 80, count=10, row=(700, 300 * 16 // (ratio - 4), 300))
    assert missed([spell], limits) == 0 < missed([spell], learning.stricter(limits))
    again = learning.learn([*nights, spell], PLAIN)
    assert again.limits != limits and (again.limits is None or missed([spell], learning.stricter(again.limits)) == 0)


def test_a_sleeper_who_lies_too_lightly_gets_no_limits() -> None:
    """The lowest entry limit the mat takes as a partner limit would keep them out of their own bed."""
    light = [night(i, own=800, felt=300, alone_first=30 if i > 4 else 0) for i in range(9)]
    lesson = learning.learn(light, PLAIN)
    assert lesson is not None and lesson.limits is None and not lesson.ready
    # Details that begin only once they are in bed would hide that: the replay starts with them in it.
    unseen = []
    for i in range(9):
        one = night(i, own=800, felt=300, alone_after=30 if i > 4 else 0)
        entered = next(t for t, mine in one.own.items() if mine)
        late = {t: row for t, row in one.rows.items() if t >= entered + 600}
        unseen.append(learning.build_night(one.night_id, one.minutes, late, one.own))
    assert missed(unseen, (16, 13, 850)) == 0
    assert learning.learn(unseen, PLAIN).limits is None


@pytest.mark.parametrize(
    ("own", "felt"),
    [(3300, 1200), (2500, 700), (5500, 1500), (2400, 900), (3300, 2600), (2000, 1900)],
    ids=["reaches far", "light", "heavy", "light beside a heavy partner", "partner nearly as heavy", "no gap"],
)
def test_every_couple_gets_an_entry_limit_of_its_own(own: int, felt: int) -> None:
    """Over what the partner puts on the mat when the two are clearly apart, and never one that misses the sleeper."""
    nights = [night(i, own=own, felt=felt, alone_first=30 if i > 5 else 0) for i in range(9)]
    lesson = learning.learn(nights, PLAIN)
    assert lesson is not None
    if felt < 0.4 * own:
        assert lesson.ready and felt < lesson.limits[2] <= 0.4 * own
    else:
        assert not lesson.ready  # the partner cannot be kept out by weight: the mat stays as it is
    if lesson.limits is not None:
        assert missed(nights, lesson.limits) == 0


def test_one_light_night_does_not_lower_the_entry_limit_of_all_others() -> None:
    lighter = night(9, own=int(0.7 * OWN))
    lesson = learning.learn([*usual(8), lighter], PLAIN)
    assert lesson.limits[2] == int(0.4 * OWN) and missed([lighter], lesson.limits) == 0


def test_someone_who_gets_in_lightly_keeps_the_limit_below_that() -> None:
    """On one night they lay on the edge for a while before they lay down: a limit has to let that in."""
    one, load = night(20), int(0.36 * OWN)
    first = [t for t, mine in one.own.items() if mine][:15]
    minutes = [(t, stage, EMPTY + load if t in first else press) for t, stage, press in one.minutes]
    edge = learning.build_night("edge", minutes, one.rows, one.own)
    assert missed([edge], (32, 40, int(0.4 * OWN))) > 0
    limits = learning.learn([*usual(6), night(6, alone_first=30), edge], PLAIN).limits
    assert limits is not None and missed([edge], learning.stricter(limits)) == 0


def test_a_light_night_counts_even_when_its_beginning_was_not_recorded() -> None:
    """Its replay begins in bed, so nothing in it shows that the limit would keep them out."""
    one = night(20, own=800, felt=300)
    entered = next(t for t, mine in one.own.items() if mine)
    late = {t: row for t, row in one.rows.items() if t >= entered + 600}
    unseen = learning.build_night("late", one.minutes, late, one.own)
    nights = [*usual(8), *(night(8 + i, alone_first=30) for i in range(3))]
    assert learning.learn(nights, PLAIN).limits is not None
    assert missed([unseen], learning.learn(nights, PLAIN).limits) == 0
    assert learning.learn([*nights, unseen], PLAIN).limits is None


def test_limits_in_use_are_replaced_only_by_clearly_better_ones() -> None:
    nights = [*usual(5), night(5, alone_first=40), night(6, alone_after=35), night(7, alone_first=20)]
    first = learning.learn(nights, PLAIN)
    assert first is not None and first.ready
    again = learning.learn(nights, PLAIN, first.limits)
    assert again is not None and not again.ready and again.used == first.limits  # nothing to gain any more
    useless = (48, 4, 0)  # never takes anyone for the partner
    better = learning.learn(nights, PLAIN, useless)
    assert better is not None and better.ready and better.now == first.now


def test_limits_in_use_are_doubted_when_a_night_shows_they_miss_the_sleeper() -> None:
    nights = [*usual(5), night(5, alone_first=40), night(6, alone_after=35), night(7, alone_first=20)]
    used = learning.learn(nights, PLAIN).limits
    assert not learning.learn(nights, PLAIN, used).misses
    light = lightly(night(8), 80, count=12)
    assert learning.learn([*nights, light], PLAIN, used).misses
    alone = learning.learn([light], PLAIN, used)  # the first night back after a long absence
    assert alone.misses and not alone.ready and alone.nights == 1


def test_the_limits_that_are_sent_make_no_night_worse_than_the_ones_in_use() -> None:
    """The light night caps the final fit, which no longer reaches its own partner; no held-out fit shows that."""
    still, stiller = (700, 120, 300), (700, 80, 300)
    nights = [
        *usual(4),
        *(night(4 + i, alone_after=35, felt=500, partner=still) for i in range(2)),
        night(6, own=1920, alone_after=20, felt=955, partner=stiller),
    ]
    used = (48, 40, 1485)
    lesson = learning.learn(nights, PLAIN, used)
    assert lesson.better_nights >= learning.STEADY_NIGHTS and lesson.after[1] <= learning.MAX_LEFT * lesson.now[1]
    was, final = (learning.wrong_minutes(nights[-1], learning.limited(PLAIN, tried))[1] for tried in (used, lesson.limits))
    assert final >= was + learning.NOTICEABLE and not lesson.ready


def test_one_worse_night_is_enough_to_offer_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    nights = [*usual(5), night(5, alone_first=40), night(6, alone_after=35), night(7, alone_first=20)]
    real = learning.wrong_minutes

    def worse(one: learning.Night, settings: PresenceSettings) -> learning.Wrong:
        found = real(one, settings)
        return found._replace(stayed=found.stayed + learning.NOTICEABLE * (one.night_id == "2" and settings.ratio != 0))

    assert learning.learn(nights, PLAIN).ready
    monkeypatch.setattr(learning, "wrong_minutes", worse)
    lesson = learning.learn(nights, PLAIN)
    assert lesson.after[1] <= learning.MAX_LEFT * lesson.now[1] and not lesson.ready


def test_minutes_nobody_can_judge_speak_against_new_limits_only() -> None:
    """The partner's mat was off: whoever lay so lightly on this one may have been its sleeper."""
    nights = [*usual(5), *(night(5 + i, alone_first=40, alone_after=30) for i in range(3))]
    ready = learning.learn(nights, PLAIN)
    assert ready.ready
    one = night(8, alone_first=40)
    blind = learning.build_night("blind", one.minutes, one.rows, dict.fromkeys(one.own, None))
    assert blind is not None and not blind.counts
    lesson = learning.learn([*nights, blind], PLAIN)
    assert not lesson.ready and lesson.nights == 8 and lesson.now == ready.now
    assert not learning.learn([*nights, blind], PLAIN, ready.limits).misses


def test_nobody_waits_for_a_lesson_that_was_stopped() -> None:
    with pytest.raises(learning.Stopped):
        learning.learn(usual(3), PLAIN, stopped=lambda: True)


def test_the_edges_of_a_stay_are_not_held_against_the_mat() -> None:
    """The report counts from the first minute and may end late; in between a missed minute counts."""
    one = night(0, alone_after=0)
    lying = [t for t, mine in one.own.items() if mine]
    rows = {**one.rows, **{t: NOBODY for t in lying[-2:]}}
    minutes = [(t, stage, EMPTY if t in lying[-2:] else press) for t, stage, press in one.minutes]
    late = learning.build_night("late", minutes, rows, one.own)
    assert learning.wrong_minutes(late, PLAIN)[0] == 0
    gone = lying[100:110]
    rows = {**one.rows, **{t: NOBODY for t in gone}}
    minutes = [(t, stage, EMPTY if t in gone else press) for t, stage, press in one.minutes]
    hole = learning.build_night("hole", minutes, rows, one.own)
    assert learning.wrong_minutes(hole, PLAIN)[0] >= 8


def test_around_an_entry_the_weight_decides_whether_the_report_is_believed() -> None:
    one = night(0)
    first = [t for t, mine in one.own.items() if mine][:3]
    late = learning.build_night("late", one.minutes, one.rows, {**one.own, **dict.fromkeys(first, False)})
    assert late is not None and not set(first) & set(late.own)
    assert learning.wrong_minutes(late, PLAIN) == (0, 0, 0)
    # The report took the partner getting in for the sleeper: limits that wait for the sleeper are right.
    early = night(1, alone_first=10)
    partner = [t for t, stage, _ in early.minutes if stage == 0][7:10]
    told = learning.build_night("early", early.minutes, early.rows, {**early.own, **dict.fromkeys(partner, True)})
    assert told is not None and not set(partner) & set(told.own)
    limits = learning.learn([*usual(5), early, night(6, alone_first=40)], PLAIN).limits
    assert missed([told], limits) == 0
    # A sleeper the mat carries and does not notice at once is missed, in the first minutes as well.
    deaf = learning.build_night("deaf", one.minutes, {**one.rows, **dict.fromkeys(first, NOBODY)}, one.own)
    assert learning.wrong_minutes(deaf, PLAIN)[0] == 3


def test_a_night_needs_an_empty_bed_and_detail_rows() -> None:
    one = night(0)
    assert learning.build_night("x", one.minutes, {}, one.own) is None
    lying = [m for m in one.minutes if m[1] != 15]
    assert learning.build_night("x", lying, one.rows, one.own) is None


# ---------------------------------------------------------------- hub and mats


def _give_nights(
    rig: Rig,
    ben_first: tuple[int, ...] = (0, 0, 0, 0, 0, 40, 35, 40),
    ann_first: tuple[int, ...] = (0,) * 8,
    ann_lightly: tuple[int, ...] = (0,) * 8,
    his_mat_off: tuple[int, ...] = (),
) -> None:
    """Finished nights on both mats, the newest last. On some, one of them is in bed alone for a while first
    and the other's mat takes them for its sleeper. ``ann_lightly``: minutes in which she is hardly felt.
    ``his_mat_off``: nights (counted back from the newest, 0) on which his mat had no power."""
    detail: dict[str, dict[int, dict[str, int]]] = {A: {}, B: {}}
    now = int(rig.manager.wall()) // 60 * 60
    for mac in (A, B):
        rig.hub.devices[mac].engine.nights.clear()
    nobody, own, felt = [(15, 0, NOBODY, None)] * 12, (1, OWN, SLEEPER), (0, FELT, PARTNER)
    for back, (ben, ann, light) in enumerate(reversed(list(zip(ben_first, ann_first, ann_lightly, strict=True))), 1):
        start = now - back * 86400 - 6 * 3600
        # Both mats show the heart of whoever lies in bed alone: that is how the report tells.
        hers = [(*felt, 60.0)] * ben + [(*own, 75.0)] * (ann + 80) + [(1, FELT, FAINT, 75.0)] * light
        his = [(*own, 60.0)] * ben + [(*felt, 75.0)] * ann + [(*own, 60.0)] * (80 + light)
        for mac, plan in ((A, hers), (B, his)):
            if mac == B and back - 1 in his_mat_off:
                continue
            plan = nobody + plan + [(*own, 75.0 if mac == A else 60.0)] * 70 + nobody
            samples = {}
            for i, (stage, load, row, hr) in enumerate(plan):
                t = start + 60 * i
                samples[t] = MinuteSample(
                    t=t, stage=stage, press_mean=EMPTY + load, mvt_score=4, hr=hr, rr=14.0 if hr else None
                )
                detail[mac][t] = dict(zip(("presence_forest_proba", "pft_mvt_dsp", "pft_hr_buffer_max"), row))
            nid = f"{time.strftime('%Y-%m-%d_%H%M', time.localtime(start))}"
            session = NightSession(nid, start, max(samples), in_progress=False, completed=True, samples=samples)
            engine = rig.hub.devices[mac].engine
            engine.nights[nid] = session
            engine._recompute_night(session)

    async def query(mac: str, start: Any = None, end: Any = None, section: str | None = None, limit: Any = None) -> dict:
        assert section == "PRESENCE"
        return {"PRESENCE": {"rows": [{"start_time": t, **row} for t, row in detail[mac].items()]}}

    rig.hub.async_query_debug_streams = query  # type: ignore[method-assign]
    rig.detail = detail  # type: ignore[attr-defined]
    for mac in (A, B):
        rig.hub._debug_rows[mac] = {"ASLEEP": {t: {} for t in detail[mac]}}


async def _taught(rig: Rig) -> dict[str, Any]:
    rig.manager._checked.clear()
    rig.manager.after_upload(A)
    await until(lambda: rig.manager._learning is None and not rig.manager._tasks, 60)
    return rig.state()["nights"]


async def _again(rig: Rig) -> dict[str, Any]:
    """The same nights once more, as if one more had just finished."""
    rig.t += 60
    rig.manager._learned_through.clear()
    rig.manager._lessons["bed"]["through"] = 0
    return await _taught(rig)


async def _use(rig: Rig, placement: str = "mattress") -> None:
    """Press "Use what they taught" and "Use these settings"."""
    rig.manager.start("nights", A, placement)
    await rig.tick(5)
    await rig.action("apply")
    await rig.tick(5)
    assert rig.phase() == "done"
    await rig.action("discard")


def _held(rig: Rig, mac: str = A) -> tuple[int, int, int]:
    return rig.mats[mac].ratio, rig.mats[mac].weight, rig.mats[mac].dp_enter


def _outdate(rig: Rig, mac: str = A) -> None:
    """As if the mat still held limits of a different time, which no longer do anything."""
    dev = rig.hub.devices[mac]
    dev.calibration_profile = {**dev.calibration_profile, "partner_ratio": 48, "partner_weight_mmhg": 1.0, "dp_enter_min": 0}
    rig.mats[mac].ratio, rig.mats[mac].weight, rig.mats[mac].dp_enter = 48, 4, 0


def test_nights_calibrate_the_bed_without_anyone_lying_down() -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        assert rig.state()["nights"] is None
        with pytest.raises(CalibrationError) as refused:
            rig.manager.start("nights", A, "mattress")
        assert refused.value.code == "not_learned"

        _give_nights(rig)
        taught = await _taught(rig)
        assert taught["ready"] and not taught["in_use"] and taught["nights"] == 8
        assert taught["wrong_before"] > 100 and taught["wrong_after"] < 0.6 * taught["wrong_before"]
        assert not rig.mats[A].writes and rig.phase() == "idle"  # nothing reaches a mat by itself

        rig.manager.start("nights", A, "topper")
        await rig.tick(5)
        state = rig.state()
        assert (state["phase"], state["part"]) == ("result", "nights")
        ann, ben = state["result"]["mats"]
        assert (ann["name"], ann["better_nights"], ben["name"]) == ("Ann", 3, "Ben")
        assert ann["wrong_after"] < ann["wrong_before"] and ben["wrong_after"] == ben["wrong_before"]
        await rig.action("apply")
        await rig.tick(5)
        assert rig.phase() == "done" and released(rig)
        profile = rig.hub.devices[A].calibration_profile
        assert _held(rig) == rig.manager._lessons["bed"]["mats"][A]["limits"]
        assert profile["calibrated_by"] == "nights" and profile["placement"] == "topper"
        assert _held(rig, B) == (0, 0, 0) and not rig.mats[B].writes  # his mat was never wrong: left alone
        after = rig.state()["nights"]
        assert after["in_use"] and not after["ready"]  # used up: the next lesson decides again

    scenario(run)


def test_in_use_better_limits_go_to_the_mat_by_themselves_and_worse_ones_do_not() -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        sent = len(rig.mats[A].writes)
        await _again(rig)
        assert rig.phase() == "idle" and len(rig.mats[A].writes) == sent  # as good as it gets: no session

        _outdate(rig)
        await _again(rig)
        assert rig.phase() == "connecting"
        await rig.tick(10)
        assert rig.phase() == "idle" and released(rig)  # nobody asked, so no screen is left behind
        assert _held(rig) == rig.manager._lessons["bed"]["mats"][A]["limits"]
        assert rig.hub.devices[A].calibration_profile["calibrated_by"] == "nights"

    scenario(run)


def test_one_night_alone_renews_nothing() -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        _outdate(rig)
        _give_nights(rig, ben_first=(0, 0, 0, 0, 0, 0, 0, 60))
        assert (await _again(rig))["ready"] and rig.phase() == "idle"  # offered, not sent

    scenario(run)


def test_a_lesson_is_only_about_the_limits_it_was_learned_with() -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        _outdate(rig)
        _give_nights(rig, ben_first=(0, 0, 0, 0, 0, 0, 0, 60))
        assert (await _again(rig))["ready"]
        rig.manager._doubt(rig.hub.devices[A], "Her mat read an empty bed.")
        rig.manager._deliver_pending(rig.hub.devices[A])
        await rig.delivered()
        assert _held(rig) == (0, 0, 0) and not rig.state()["nights"]["ready"]
        assert (await _again(rig))["ready"]  # now judged against no limits

    scenario(run)


def test_only_a_mat_it_was_chosen_for_is_renewed() -> None:
    """His mat has something to gain as well, but nobody has said yes to that yet."""

    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        _outdate(rig)
        _give_nights(rig, ann_first=(30, 0, 30, 0, 30, 0, 0, 0))
        await _again(rig)
        assert set(rig.manager._on_offer("bed", list(rig.hub.devices.values()))) == {A, B}
        await rig.tick(10)
        assert _held(rig)[0] != 48 and not rig.mats[B].writes
        left = rig.state()["nights"]
        assert left["ready"] and left["in_use"]
        his = rig.manager._lessons["bed"]["mats"][B]  # hers speaks about limits she no longer has
        assert (left["wrong_before"], left["wrong_after"]) == (his["now"][1], his["after"][1])
        await _use(rig)
        assert _held(rig, B)[0] and rig.hub.devices[B].calibration_profile["calibrated_by"] == "nights"

    scenario(run)


def test_a_mat_that_asks_for_a_new_calibration_stops_every_renewal_of_its_bed() -> None:
    """His limits were switched off by a guard. A renewal of hers must not bring them back."""

    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig, ann_first=(30, 0, 30, 0, 30, 0, 0, 0))
        await _taught(rig)
        await _use(rig)
        assert _held(rig, B)[0]
        rig.manager._doubt(rig.hub.devices[B], "His mat read an empty bed.")
        rig.manager._deliver_pending(rig.hub.devices[B])
        await rig.delivered()
        assert _held(rig, B) == (0, 0, 0)
        assert not rig.state()["nights"]["ready"]  # what just failed is not offered again
        _outdate(rig)
        taught = await _again(rig)
        await rig.tick(10)
        assert taught["ready"] and _held(rig)[0] == 48 and _held(rig, B) == (0, 0, 0)
        assert rig.hub.devices[B].calibration_profile["needs_recalibration"]

    scenario(run)


def test_a_renewal_the_mat_does_not_take_ends_at_once_and_holds_nothing() -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        _outdate(rig)
        rig.mats[A].deaf = True
        await _again(rig)
        await rig.tick(30)
        assert rig.manager._session is None and released(rig) and _held(rig)[0] == 48
        profile = rig.hub.devices[A].calibration_profile
        assert (profile["partner_ratio"], profile["partner_weight_mmhg"]) == (48, 1.0)

    scenario(run)


def test_someone_getting_in_keeps_the_settings_back_and_their_minutes() -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        rig.manager.start("nights", A, "mattress")
        await rig.tick(5)
        assert rig.phase() == "result"
        assert not rig.hub.presence_held(A) and not rig.hub.devices[A].engine.ignored
        rig.lie({A: OWN}, (A,))
        await rig.tick(2)
        with pytest.raises(CalibrationError) as refused:
            await rig.action("apply")
        assert refused.value.code == "bed_occupied" and not rig.mats[A].writes
        assert rig.phase() == "result"
        rig.lie({})
        await rig.tick(8)
        await rig.action("apply")
        await rig.tick(5)
        assert rig.phase() == "done" and _held(rig)[0]

    scenario(run)


@pytest.mark.parametrize("seconds", [2, 15])
def test_a_mat_that_went_silent_is_not_sent_anything(seconds: int) -> None:
    """Whatever it said last, nobody knows who lies on it now."""

    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        rig.manager.start("nights", A, "mattress")
        await rig.tick(5)
        rig.mats[B].silent = True
        await rig.tick(seconds)
        with pytest.raises(CalibrationError) as refused:
            await rig.action("apply")
        assert refused.value.code == "mat_offline" and not rig.mats[A].writes

    scenario(run)


def test_limits_that_miss_the_sleeper_on_a_newer_night_are_switched_off() -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        assert _held(rig)[0]
        _give_nights(rig, ann_lightly=(0, 0, 0, 0, 0, 0, 0, 15))
        await _again(rig)
        await rig.delivered()
        assert _held(rig) == (0, 0, 0)
        profile = rig.hub.devices[A].calibration_profile
        assert not profile["partner_ratio"] and "Calibrate this bed again" in profile["needs_recalibration"]
        assert rig.phase() == "idle"

    scenario(run)


def test_a_night_his_mat_was_off_says_nothing_against_her_limits() -> None:
    """Her mat felt him, and without his the report takes him for her."""

    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        _give_nights(rig, his_mat_off=(2,))
        rig.hub._debug_rows[B] = rig.hub._debug_rows[A]
        await _again(rig)
        lesson = rig.manager._lessons["bed"]["mats"][A]
        assert lesson["nights"] == 7 and not lesson["misses"]
        await rig.delivered()
        assert _held(rig)[0] and "needs_recalibration" not in rig.hub.devices[A].calibration_profile

    scenario(run)


def test_a_gap_in_his_details_does_not_hide_that_her_limits_missed_her() -> None:
    """His mat still says minute by minute that he lay in bed, so the report knows who was who."""

    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        _give_nights(rig, ann_lightly=(0, 0, 0, 0, 0, 0, 0, 15))
        spell = {t for t, row in rig.detail[A].items() if row["pft_mvt_dsp"] == FAINT[1]}
        assert len(spell) == 15
        rig.detail[B] = {t: row for t, row in rig.detail[B].items() if t not in spell}
        await _again(rig)
        await rig.delivered()
        assert _held(rig) == (0, 0, 0)

    scenario(run)


def test_his_night_arriving_late_is_not_held_against_her_limits() -> None:
    """His details are there and show a heartbeat, his minutes are not: the report takes him for her."""

    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        _give_nights(rig)
        his = rig.hub.devices[B].engine.nights
        del his[max(his)]
        await _again(rig)
        assert not rig.manager._lessons["bed"]["mats"][A]["misses"]
        await rig.delivered()
        assert _held(rig)[0]

    scenario(run)


def test_nothing_is_offered_while_the_nights_are_looked_at() -> None:
    """The newest night may speak against what is still on offer."""

    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        assert (await _taught(rig))["ready"]
        rig.t += 60
        rig.manager._learned_through.clear()
        rig.manager._lessons["bed"]["through"] = 0
        rig.manager._checked.clear()
        rig.manager.after_upload(A)
        with pytest.raises(CalibrationError) as refused:
            rig.manager.start("nights", A, "mattress")
        assert refused.value.code == "learning"
        await until(lambda: rig.manager._learning is None and not rig.manager._tasks, 60)
        rig.manager.start("nights", A, "mattress")
        await rig.tick(5)
        assert rig.phase() == "result"
        # ... and no lesson is learned while the result waits for a tap.
        rig.manager._learned_through.clear()
        rig.manager._lessons["bed"]["through"] = 0
        rig.manager._checked.clear()
        rig.manager.after_upload(A)
        assert rig.manager._learning is None

    scenario(run)


def test_what_is_sent_is_what_was_proven() -> None:
    """The mat keeps thresholds of a calibration that was switched off. The nights never tried those."""

    async def run(make: Any) -> None:
        rig = make(firmware=128)
        mat = rig.mats[A]
        mat.pf_enter, mat.exit_ticks, mat.cal = 800, 30, False
        rig.hub.devices[A].calibration_profile = {"cal_enabled": False, "p_forest_enter": 800, "exit_empty_ticks": 30}
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        assert mat.cal and _held(rig)[0] and (mat.pf_enter, mat.exit_ticks) == (0, 0)
        profile = rig.hub.devices[A].calibration_profile
        assert (profile["p_forest_enter"], profile["exit_empty_ticks"]) == (0, 0)

    scenario(run)


@pytest.mark.parametrize("fault", ["restart", "disk"])
def test_what_speaks_against_limits_is_never_lost(tmp_path, fault: str) -> None:
    """Home Assistant stops right after the lesson was written, or it cannot be written at all."""

    async def run(make: Any) -> None:
        rig = make(firmware=128)
        rig.manager.data_dir = tmp_path
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        profile = dict(rig.hub.devices[A].calibration_profile)
        limits = _held(rig)
        _give_nights(rig, ann_lightly=(0, 0, 0, 0, 0, 0, 0, 15))
        if fault == "disk":
            real = rig.manager._write_file

            def broken(kind: str, *args: Any) -> None:
                if kind == "learned":
                    raise OSError("disk full")
                real(kind, *args)

            rig.manager._write_file = broken  # type: ignore[method-assign]
        await _again(rig)
        if fault == "restart":
            wall = rig.manager.wall()
            rig = make(firmware=128)
            rig.manager.data_dir = tmp_path
            rig.wall0 = wall
            rig.hub.devices[A].calibration_profile = profile  # as last saved
            rig.mats[A].cal, (rig.mats[A].ratio, rig.mats[A].weight, rig.mats[A].dp_enter) = True, limits
            await rig.manager.async_load()
            rig.manager.after_upload(A)
        await rig.delivered()
        assert _held(rig) == (0, 0, 0)
        assert rig.hub.devices[A].calibration_profile["needs_recalibration"]

    scenario(run)


async def _save_by_hand(rig: Rig, mac: str, **params: Any) -> None:
    task = asyncio.create_task(rig.hub.async_calibration_command(mac, "save_profile", params))
    await until(lambda: bool(rig.hub._calib_ack_waiters), 5)
    next(iter(rig.hub._calib_ack_waiters.values())).set_result(params)
    assert (await task)["ok"]


@pytest.mark.parametrize("enabled", [True, False])
def test_a_change_by_hand_ends_the_renewals(enabled: bool) -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        await _save_by_hand(rig, A, cal_enabled=enabled, dp_enter_min=0)
        _outdate(rig)
        rig.hub.devices[A].calibration_profile["cal_enabled"] = enabled
        writes = len(rig.mats[A].writes)
        rig.wall0 += 7300  # the hub dates such a change by the real clock
        await _again(rig)
        await rig.tick(10)
        assert rig.phase() == "idle" and len(rig.mats[A].writes) == writes
        assert not rig.state()["nights"]["in_use"]
        assert rig.manager._lessons["bed"]["mats"][A]["used"] == ((48, 4, 0) if enabled else None)

    scenario(run)


def test_a_lesson_belongs_to_the_two_mats_that_recorded_it() -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        assert (await _taught(rig))["ready"]
        record = rig.manager._lessons["bed"]
        record["mats"]["00:24:e4:aa:00:03"] = record["mats"].pop(B)  # his was another mat then
        assert rig.state()["nights"] is None
        with pytest.raises(CalibrationError) as refused:
            rig.manager.start("nights", A, "mattress")
        assert refused.value.code == "not_learned"

    scenario(run)


def test_a_reset_forgets_the_parts_on_disk_and_uses_the_lesson_up(tmp_path) -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        rig.manager.data_dir = tmp_path
        assert (await rig.record("solo", A, solo_poses(A, B)))["phase"] == "done"
        assert (tmp_path / "parts_bed.json.gz").exists()
        await rig.action("discard")
        rig.lie({})
        await rig.tick(5)
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        assert _held(rig)[0]
        await _again(rig)
        await rig.manager.action("reset", A)
        await rig.delivered()
        assert not (tmp_path / "parts_bed.json.gz").exists() and _held(rig) == (0, 0, 0)
        assert not rig.state()["nights"]["ready"] and not rig.state()["nights"]["in_use"]
        assert (await _again(rig))["ready"]  # the next night may offer it again

    scenario(run)


def test_an_unload_does_not_wait_for_a_lesson_and_starts_nothing(tmp_path) -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        rig.manager.data_dir = tmp_path
        _give_nights(rig)
        await _taught(rig)
        await _use(rig)
        _outdate(rig)
        real, busy, go = rig.hub._run_blocking, asyncio.Event(), threading.Event()

        async def slow(fn: Any, *args: Any) -> Any:
            if fn.__name__ == "_lessons":
                busy.set()
                return await asyncio.to_thread(lambda: (go.wait(20), fn(*args))[1])
            return await real(fn, *args)

        rig.hub._run_blocking = slow  # type: ignore[method-assign]
        rig.t += 60
        rig.manager._learned_through.clear()
        before = rig.manager._lessons["bed"] = {**rig.manager._lessons["bed"], "through": 0}
        rig.manager._checked.clear()
        rig.manager.after_upload(A)
        await asyncio.wait_for(busy.wait(), 20)
        await asyncio.wait_for(rig.manager.async_stop(), 5)
        go.set()
        await asyncio.sleep(0.05)
        assert rig.manager._session is None and rig.manager._lessons["bed"] == before
        assert not rig.manager._tasks and _held(rig)[0] == 48

    scenario(run)


@pytest.mark.parametrize("reason", ["positions", "flagged"])
def test_a_guided_or_doubted_calibration_is_never_replaced_unasked(reason: str) -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        dev = rig.hub.devices[A]
        dev.calibration_profile = {
            "cal_enabled": True, "partner_ratio": 48, "partner_weight_mmhg": 1.0, "dp_enter_min": 0,
            "placement": "mattress", "calibrated_by": "positions" if reason == "positions" else "nights",
            **({"needs_recalibration": "The mat moved."} if reason == "flagged" else {}),
        }
        _give_nights(rig)
        taught = await _taught(rig)
        assert taught["ready"] and rig.phase() == "idle" and not rig.mats[A].writes

    scenario(run)


def test_learning_waits_for_the_details_and_an_empty_bed_and_runs_once_per_night(tmp_path) -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        rig.manager.data_dir = tmp_path
        _give_nights(rig)
        rows = rig.hub._debug_rows[B]["ASLEEP"]
        newest = sorted(rows)[-120:]
        held = {t: rows.pop(t) for t in newest}
        assert await _taught(rig) is None  # his mat's details of the last two hours are still to come
        rows.update(held)
        rig.hub.devices[B].engine.in_bed = True
        assert await _taught(rig) is None
        rig.hub.devices[B].engine.in_bed = False

        runs: list[int] = []
        real = rig.hub._run_blocking

        async def counted(fn: Any, *args: Any) -> Any:
            runs.append(fn.__name__ == "_lessons")
            return await real(fn, *args)

        rig.hub._run_blocking = counted  # type: ignore[method-assign]
        first = await _taught(rig)
        assert await _taught(rig) == first and sum(runs) == 1

        # The next start of Home Assistant knows it from the file, and does not learn again.
        other = make(firmware=128)
        other.manager.data_dir = tmp_path
        await other.manager.async_load()
        assert other.state()["nights"] == first
        _give_nights(other)
        other.manager._run = None
        assert await _taught(other) == first

    scenario(run)


def test_after_an_update_with_new_rules_the_same_nights_teach_again(tmp_path) -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        rig.manager.data_dir = tmp_path
        _give_nights(rig)
        first = await _taught(rig)

        other = make(firmware=128)
        other.manager.data_dir = tmp_path
        await other.manager.async_load()
        del other.manager._lessons["bed"]["rules"]  # as written by 0.14.1, which knew no such number
        assert other.state()["nights"] == first  # it counts until the new one is there
        _give_nights(other)
        other.t += 60
        again = await _taught(other)
        assert again["learned_at"] > first["learned_at"]
        assert other.manager._lessons["bed"]["rules"] == learning.RULES
        other.t += 60
        assert await _taught(other) == again  # once is enough

    scenario(run)


def test_a_fault_while_learning_changes_nothing_and_is_not_repeated_every_minute() -> None:
    async def run(make: Any) -> None:
        rig = make(firmware=128)
        _give_nights(rig)
        calls = SimpleNamespace(n=0)

        async def broken(*_a: Any, **_k: Any) -> Any:
            calls.n += 1
            raise OSError("disk")

        rig.hub.async_query_debug_streams = broken  # type: ignore[method-assign]
        assert await _taught(rig) is None
        assert await _taught(rig) is None
        assert calls.n == 1 and rig.phase() == "idle"

    scenario(run)


def test_one_mat_or_older_firmware_learns_nothing() -> None:
    async def run(make: Any) -> None:
        single = make((A,), firmware=128)
        assert single.manager._pair(A) is None and single.state()["nights"] is None
        old = make(firmware=124)
        assert old.manager._pair(A) is None

    scenario(run)
