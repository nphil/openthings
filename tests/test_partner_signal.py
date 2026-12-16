"""Shared bed: a mat that reads the partner must not report its own sleeper asleep.

The numbers are from a real night: one sleeper sat up against the headboard, the
mat under them kept a third of its load and picked up the sleeping partner's
heart and breathing rate, and its firmware pushed "asleep".
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings.const import (
    ASLEEP_CONFIRM_S,
    EVENT_ASLEEP,
    EVENT_IN_BED,
    MODEL_WSM02,
)
from custom_components.openthings.dual_mat_fusion import live_partner_signal
from custom_components.openthings.sleep_engine import SleepEngine

T0 = 1_800_000_000  # on a minute boundary
EMPTY_A, EMPTY_B = 2852, 2710  # empty-bed pressure, mmHg x 100
LYING_A, SITTING_A, SLUMPED_A = 9300, 5290, 4690
LYING_B = 6150


def _minute(n: int) -> int:
    return T0 + n * 60


def _feed(eng: SleepEngine, first_minute: int, rows: list[tuple[int, float, float, int]]) -> None:
    """Live upload rows: (stage, heart rate, breathing rate, pressure)."""
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "format": "byvasistas",
                "types": [44, 11, 57, 66],
                "dates": [_minute(first_minute + i) for i in range(len(rows))],
                "vasistas": [list(r) for r in rows],
            }
        ]
    )


def _empty_bed(eng: SleepEngine, press: int) -> None:
    eng.ingest_storewamhf(
        [
            {
                "model": 63,
                "format": "byvasistas",
                "types": [44, 66],
                "dates": [_minute(n) for n in (-4, -3, -2, -1)],
                "vasistas": [[15, press + 2], [15, press + 1], [15, press], [15, press]],
            }
        ]
    )


def _judge(a: SleepEngine, b: SleepEngine) -> None:
    a.set_partner_signal(live_partner_signal(a, b))
    b.set_partner_signal(live_partner_signal(b, a))


def _two_in_bed() -> tuple[SleepEngine, SleepEngine]:
    a, b = SleepEngine(), SleepEngine()
    for eng, press in ((a, EMPTY_A), (b, EMPTY_B)):
        eng.set_sleep_push_supported(True)
        _empty_bed(eng, press)
    a.ingest_event(EVENT_IN_BED, T0 + 21)
    b.ingest_event(EVENT_IN_BED, T0 + 230)
    return a, b


def test_sitting_up_beside_a_sleeping_partner_is_not_asleep() -> None:
    a, b = _two_in_bed()
    # Both lying awake: different hearts (80 against 65 bpm).
    _feed(a, 1, [(0, 79 + n % 5, 18, LYING_A) for n in range(35)])
    _feed(b, 4, [(0, 64 + n % 3, 19, LYING_B) for n in range(33)])
    _feed(a, 36, [(0, 82, 18, 5439)])  # sitting up
    _judge(a, b)
    assert a.partner_signal is False and b.partner_signal is False

    # The mat under the sitter now pushes "asleep".
    a.ingest_event(EVENT_ASLEEP, _minute(42))
    a.tick(_minute(43))
    assert a.current_snapshot()["likely_asleep"] is True

    # Its next rows carry the partner's heart rate, but the partner's own rows for
    # those minutes have not arrived yet: nothing to compare, no verdict.
    _feed(a, 37, [(0, 68, 20, SITTING_A), (0, 66, 20, SITTING_A), (0, 66, 20, SITTING_A)])
    _judge(a, b)
    assert a.partner_signal is False

    _feed(b, 37, [(0, 65, 20, LYING_B), (0, 65, 20, LYING_B), (0, 65, 19, LYING_B), (0, 64, 19, LYING_B)])
    _judge(a, b)
    assert a.partner_signal is True and b.partner_signal is False
    snap = a.current_snapshot()
    assert snap["likely_asleep"] is False and snap["asleep"] is False
    assert snap["sleep_signal"] == "partner"

    # Ten minutes after the push the confirmed sensor would have turned on.
    a.tick(_minute(42) + ASLEEP_CONFIRM_S + 16)
    assert a.current_snapshot()["asleep"] is False
    # A repeated "asleep" from the mat changes nothing while it reads the partner.
    a.ingest_event(EVENT_ASLEEP, _minute(50))
    assert a.current_snapshot()["likely_asleep"] is False

    # Half an hour of identical vitals; the partner really is asleep.
    b.ingest_event(EVENT_ASLEEP, _minute(44))
    _feed(a, 40, [(0, 64, 20, SITTING_A), (0, 64, 20, SITTING_A)])
    _feed(a, 42, [(1, 64, 18, SLUMPED_A) for _ in range(31)])
    _feed(b, 41, [(0, 64, 20, LYING_B)])
    _feed(b, 42, [(1, 64, 18, 5945) for _ in range(31)])
    _judge(a, b)
    a.tick(_minute(74))
    b.tick(_minute(74))
    assert a.current_snapshot()["asleep"] is False
    assert b.current_snapshot()["asleep"] is True and b.partner_signal is False

    # A Home Assistant restart keeps the verdict.
    restored = SleepEngine.from_storage_dict(a.to_storage_dict())
    restored.set_sleep_push_supported(True)
    restored.tick(_minute(75))
    assert restored.partner_signal is True
    assert restored.current_snapshot()["asleep"] is False

    # Lying back down: own heart again, full load. The episode ends, still awake.
    _feed(a, 73, [(0, 78, 16, 9200) for _ in range(4)])
    _feed(b, 73, [(2, 62, 16, 5900) for _ in range(4)])
    _judge(a, b)
    a.tick(_minute(77))
    snap = a.current_snapshot()
    assert a.partner_signal is False
    assert snap["likely_asleep"] is False and snap["sleep_signal"] == "push"

    # Only sleep seen after the episode counts.
    _feed(a, 77, [(1, 70, 15, 9200) for _ in range(4)])
    _feed(b, 77, [(2, 61, 16, 5900) for _ in range(4)])
    _judge(a, b)
    a.tick(_minute(81))
    assert a.current_snapshot()["likely_asleep"] is True
    a.tick(_minute(80) + ASLEEP_CONFIRM_S)
    assert a.current_snapshot()["asleep"] is True


def test_equal_vitals_on_a_fully_loaded_mat_are_left_alone() -> None:
    # Two sleepers can have the same heart rate for a while; the mat still carries its own.
    a, b = _two_in_bed()
    _feed(a, 1, [(1, 64, 18, LYING_A) for _ in range(30)])
    _feed(b, 4, [(1, 64, 18, LYING_B) for _ in range(27)])
    _judge(a, b)
    assert a.partner_signal is False and b.partner_signal is False


def test_sitting_up_from_the_start_is_judged_against_earlier_nights() -> None:
    # Never lying down this stay: the usual full load of this mat is the yardstick.
    a, b = _two_in_bed()
    a.load_ref_hist = [6300, 6450, 6500]
    _feed(b, 4, [(1, 64, 18, LYING_B) for _ in range(20)])
    _feed(a, 1, [(0, 64, 18, SLUMPED_A) for _ in range(23)])
    _judge(a, b)
    assert a.partner_signal is True

    fresh, _ = _two_in_bed()
    _feed(fresh, 1, [(0, 64, 18, SLUMPED_A) for _ in range(23)])
    fresh.set_partner_signal(live_partner_signal(fresh, b))
    assert fresh.partner_signal is False, "no earlier nights: the low load is all this mat knows"


def test_a_long_stay_is_remembered_as_the_mat_s_full_load() -> None:
    from custom_components.openthings.const import EVENT_OUT_OF_BED

    a, _ = _two_in_bed()
    _feed(a, 1, [(1, 70, 15, LYING_A) for _ in range(90)])
    a.ingest_event(EVENT_OUT_OF_BED, _minute(92))
    assert a.load_ref_hist == [LYING_A - EMPTY_A]

    # A ten-minute sit on the bed is not a reference.
    _empty_bed_later = [[15, EMPTY_A]]
    a.ingest_storewamhf([{"model": 63, "format": "byvasistas", "types": [44, 66], "dates": [_minute(95)], "vasistas": _empty_bed_later}])
    a.ingest_event(EVENT_IN_BED, _minute(100))
    _feed(a, 101, [(0, 70, 15, 5000) for _ in range(10)])
    a.ingest_event(EVENT_OUT_OF_BED, _minute(112))
    assert a.load_ref_hist == [LYING_A - EMPTY_A]


def test_hub_withholds_stage_and_vitals_while_the_mat_reads_the_partner(tmp_path: Path) -> None:
    pytest.importorskip("aiohttp")
    from custom_components.openthings.binary_sensor import BINARY_DESCRIPTIONS, OpenThingsBinarySensor
    from custom_components.openthings.hub import OpenThingsHub

    mac_a, mac_b = "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"

    def cfg(mac: str, side: str) -> dict:
        return {"mac": mac, "name": f"Mat {side}", "model": MODEL_WSM02, "secret": "s" * 32,
                "bed_name": "Main Bed", "bed_side": side}

    hub = OpenThingsHub(
        None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs",
        device_configs=[cfg(mac_a, "left"), cfg(mac_b, "right")],
    )
    a, b = _two_in_bed()
    _feed(a, 1, [(0, 80, 18, LYING_A) for _ in range(35)])
    _feed(b, 4, [(0, 65, 19, LYING_B) for _ in range(33)])
    _feed(a, 36, [(1, 65, 19, SITTING_A) for _ in range(6)])
    _feed(b, 37, [(1, 65, 19, LYING_B) for _ in range(5)])
    hub.devices[mac_a].engine, hub.devices[mac_b].engine = a, b
    hub.devices[mac_a].firmware_version = hub.devices[mac_b].firmware_version = 105

    assert hub._refresh_partner_signal(hub.devices[mac_b]) is True  # the partner's upload triggers it
    snap = hub.get_sleep_snapshot(mac_a)
    assert snap["asleep"] is False and snap["sleep_stage"] == "awake"
    assert snap["heart_rate"] is None and snap["respiratory_rate"] is None
    assert hub.get_sleep_snapshot(mac_b)["sleep_stage"] == "light"

    asleep = next(d for d in BINARY_DESCRIPTIONS if d.key == "asleep")
    assert OpenThingsBinarySensor(hub, mac_a, asleep).extra_state_attributes == {"reading_partner": True}
    assert OpenThingsBinarySensor(hub, mac_b, asleep).extra_state_attributes is None


def test_empty_bed_baseline_survives_a_restart_and_late_rows() -> None:
    # Home Assistant restarted between the last empty-bed upload and getting into bed.
    before = SleepEngine()
    _empty_bed(before, EMPTY_A)
    after = SleepEngine.from_storage_dict(before.to_storage_dict())
    after.ingest_event(EVENT_IN_BED, T0 + 21)
    assert after.stay_empty_press == EMPTY_A

    # Nothing seen before the stay: the rows from just before it arrive afterwards.
    late = SleepEngine()
    late.ingest_event(EVENT_IN_BED, T0 + 21)
    assert late.stay_empty_press is None
    _empty_bed(late, EMPTY_A)
    assert late.stay_empty_press == EMPTY_A
