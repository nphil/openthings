"""One judge for presence, and "Everyone asleep": someone up for a snack is awake, not gone."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_partner_signal import EMPTY_A, LYING_A, _feed, _minute, _two_in_bed

from custom_components.openthings.binary_sensor import OpenThingsSharedBedBinarySensor
from custom_components.openthings.const import (
    ASLEEP_CONFIRM_S,
    EVENT_ASLEEP,
    EVENT_AWAKE,
    EVENT_IN_BED,
    EVENT_OUT_OF_BED,
    MODEL_WSM02,
    UP_MAX_S,
)
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.sleep_engine import NEW_NIGHT_GAP_S, MinuteSample, SleepEngine

A, B = "00:24:e4:aa:00:01", "00:24:e4:aa:00:02"
H = 3600


# --- The mat decides, its minute rows do not overrule it ------------------------------------------


def _left_beside_the_partner() -> SleepEngine:
    a, _b = _two_in_bed()
    a.mat_ends_stay = a.partner_in_bed = True
    _feed(a, 1, [(1, 80, 18, LYING_A)] * 70)
    a.ingest_event(EVENT_OUT_OF_BED, _minute(71))
    assert a.in_bed is False
    return a


def test_rows_with_the_partners_weight_do_not_undo_the_mats_own_exit() -> None:
    a = _left_beside_the_partner()
    _feed(a, 72, [(1, 65, 15, EMPTY_A + 1000)] * 30)  # the vendor's rows go on reading a sleeper
    assert a.in_bed is False
    a.ingest_event(EVENT_IN_BED, _minute(110))
    assert a.in_bed is True


def test_rows_with_the_sleepers_weight_replace_a_lost_entry_event() -> None:
    a = _left_beside_the_partner()
    _feed(a, 90, [(0, 80, 18, LYING_A)])
    assert a.in_bed is True and a.bed_entry_ts == _minute(90)


def test_a_missed_sleeper_does_not_become_the_empty_level() -> None:
    a = _left_beside_the_partner()
    _feed(a, 90, [(15, 0, 0, LYING_A)] * 3)  # entry event lost, the first minutes read empty
    _feed(a, 93, [(0, 80, 18, LYING_A)])
    assert a.in_bed is True


def test_the_mats_next_sleep_message_makes_up_for_a_lost_entry_event() -> None:
    """Also for someone lighter than usual: the mat sends these only with someone in bed."""
    a = _left_beside_the_partner()
    _feed(a, 90, [(0, 90, 20, EMPTY_A + 1000)])
    assert a.in_bed is False
    a.ingest_event(EVENT_AWAKE, _minute(91))
    _feed(a, 92, [(0, 90, 20, EMPTY_A + 1000)])
    assert a.in_bed is True


@pytest.mark.parametrize("unknown", ["old firmware", "no word from the mat", "no earlier stay to compare with", "partner not in bed"])
def test_without_a_judge_or_a_yardstick_rows_still_count(unknown: str) -> None:
    a = _left_beside_the_partner()
    if unknown == "old firmware":
        a.mat_ends_stay = False
    elif unknown == "no word from the mat":
        a.mat_in_bed = None
    elif unknown == "partner not in bed":
        a.partner_in_bed = False
    else:
        a.load_ref_hist = []
    _feed(a, 72, [(1, 65, 15, EMPTY_A + 1000)])
    assert a.in_bed is True


# --- Up for the moment ----------------------------------------------------------------------------


def _engine(t: int, in_bed_s: int, slept_s: int = 0) -> SleepEngine:
    """Someone who lay down at ``t``, slept this long and got up."""
    eng = SleepEngine()
    eng.set_sleep_push_supported(True)
    eng.ingest_event(EVENT_IN_BED, t)
    night = eng._latest_night()
    for i in range(slept_s // 60):
        ts = t + in_bed_s - slept_s + 60 * i
        night.samples[ts] = MinuteSample(t=ts, stage=1, hr=55.0, rr=14.0)
    night.end_ts = t + in_bed_s
    eng.ingest_event(EVENT_OUT_OF_BED, t + in_bed_s)
    eng.tick(t + in_bed_s)
    return eng


def _up(eng: SleepEngine, left: int, away: int) -> bool:
    eng.tick(left + away)
    return eng.up


T0 = 1_800_000_000


def test_a_snack_before_sleep_counts_as_up_for_two_hours() -> None:
    eng, left = _engine(T0, H), T0 + H
    assert _up(eng, left, 60) and _up(eng, left, 40 * 60) and _up(eng, left, UP_MAX_S - 1)
    assert not _up(eng, left, UP_MAX_S)


def test_after_a_nights_sleep_getting_up_counts_until_the_night_closes() -> None:
    eng, left = _engine(T0, 5 * H, slept_s=4 * H), T0 + 5 * H
    assert _up(eng, left, NEW_NIGHT_GAP_S - 1) and not _up(eng, left, NEW_NIGHT_GAP_S)
    eng, left = _engine(T0, 5 * H, slept_s=3 * H), T0 + 5 * H
    assert _up(eng, left, NEW_NIGHT_GAP_S)


def test_the_partners_sleep_on_the_empty_mat_is_not_theirs() -> None:
    eng, left = _engine(T0, 5 * H, slept_s=3 * H + 1800), T0 + 5 * H
    night = max(eng.nights.values(), key=lambda n: n.start_ts)
    for i in range(1, 40):  # the vendor's rows go on
        night.samples[left + 60 * i] = MinuteSample(t=left + 60 * i, stage=1, hr=60.0, rr=15.0)
    eng.ingest_event(EVENT_IN_BED, left + 40 * 60)  # back for a moment, and up again
    eng.ingest_event(EVENT_OUT_OF_BED, left + 42 * 60)
    assert eng.bed_run_slept_s == 3 * H + 1800 and _up(eng, left + 42 * 60, H)


def test_up_is_known_the_moment_the_stay_ends() -> None:
    """No tick in between: the hub tells everyone about the exit at once."""
    eng = SleepEngine()
    eng.ingest_event(EVENT_IN_BED, T0)
    eng.ingest_event(EVENT_OUT_OF_BED, T0 + H)
    assert eng.up is True


def test_sitting_down_for_a_few_minutes_is_nobodys_night() -> None:
    assert not _up(_engine(T0, 300), T0 + 300, 60)


def test_a_short_return_does_not_forget_the_night() -> None:
    eng = _engine(T0, H)
    eng.ingest_event(EVENT_IN_BED, T0 + H + 1200)
    eng.tick(T0 + H + 1210)
    assert eng.up is False  # in bed is in bed
    eng.ingest_event(EVENT_OUT_OF_BED, T0 + H + 1300)
    assert _up(eng, T0 + H + 1300, 60)
    back = SleepEngine.from_storage_dict(eng.to_storage_dict())  # and a restart does not either
    assert _up(back, T0 + H + 1300, 120)
    # A stay long after belongs to another night.
    eng.ingest_event(EVENT_IN_BED, T0 + 10 * H)
    assert eng.bed_run_ts == T0 + 10 * H


# --- The sensor -----------------------------------------------------------------------------------


@pytest.fixture
def bed(tmp_path: Path) -> OpenThingsHub:
    hub = OpenThingsHub(
        None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs",
        device_configs=[
            {"mac": mac, "name": name, "model": MODEL_WSM02, "secret": name * 4, "bed_id": "bed", "bed_name": "Bed", "bed_side": side}
            for mac, name, side in ((A, "Ann", "left"), (B, "Ben", "right"))
        ],
    )
    for dev in hub.devices.values():
        dev.firmware_version, dev.last_seen = 128, time.time()
    return hub


def _sleeps(hub: OpenThingsHub, mac: str, now: int) -> None:
    eng = hub.devices[mac].engine
    eng.set_sleep_push_supported(True)
    eng.ingest_event(EVENT_IN_BED, now - 2 * H)
    eng.ingest_event(EVENT_ASLEEP, now - H, 45.0)
    eng.tick(now - H + ASLEEP_CONFIRM_S)
    eng.tick(now)


def test_everyone_asleep_waits_for_whoever_got_up(bed: OpenThingsHub) -> None:
    sensor = OpenThingsSharedBedBinarySensor(bed, "bed", "Bed", "everyone", "asleep")
    assert sensor.name == "Everyone asleep"
    now = int(time.time())
    assert sensor.is_on is False  # nobody in bed
    _sleeps(bed, A, now)
    assert sensor.is_on is True  # Ben has not been to bed tonight: Ann sleeps alone

    ben = bed.devices[B].engine
    ben.ingest_event(EVENT_IN_BED, now - H)
    ben.tick(now)
    assert sensor.is_on is False and sensor.extra_state_attributes == {"awake": ["Ben"]}
    ben.ingest_event(EVENT_OUT_OF_BED, now - 60)
    ben.tick(now)
    assert sensor.is_on is False and sensor.extra_state_attributes == {"awake": ["Ben"]}  # a snack
    ben.tick(now - 60 + UP_MAX_S)
    bed._fusion_snap_cache.clear()
    assert sensor.is_on is True and sensor.extra_state_attributes == {"awake": []}  # not coming back


def test_everyone_asleep_when_both_sleep(bed: OpenThingsHub) -> None:
    sensor = OpenThingsSharedBedBinarySensor(bed, "bed", "Bed", "everyone", "asleep")
    now = int(time.time())
    _sleeps(bed, A, now)
    _sleeps(bed, B, now)
    assert sensor.is_on is True and sensor.available is True
