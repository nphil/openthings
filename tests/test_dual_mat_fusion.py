"""Unit and hub-integration tests for non-destructive dual-mat cross-correlation fusion."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.openthings.binary_sensor import BINARY_DESCRIPTIONS, OpenThingsBinarySensor
from custom_components.openthings.const import BED_SIDE_LEFT, BED_SIDE_RIGHT, BED_SIDE_SINGLE, MODEL_WSM02
from custom_components.openthings.dual_mat_fusion import (
    build_fused_night_detail,
    build_fused_overview,
    build_fused_snapshot,
    fuse_night_session,
)
from custom_components.openthings.hub import OpenThingsHub
from custom_components.openthings.sensor import WSM02_SENSORS, OpenThingsSensor
from custom_components.openthings.sleep_engine import SleepEngine

LEFT_MAC = "aa:bb:cc:dd:ee:11"
RIGHT_MAC = "aa:bb:cc:dd:ee:22"
SOLO_MAC = "aa:bb:cc:dd:ee:33"


def _csv_rows(rows: list[dict[str, object]]) -> str:
    """Build a 19-column WSM02 maint?action=store&type=4 CSV payload."""
    lines = ["userid,ts,stage,stage_raw,still_awake,hr,rr,snoring,hrrr_gain,press_mean,mcu_temp,mic_rms,breathing_prob,ahi,hrv_sdnn,hrv_rmssd,afib_proba,mvt_score,hrv_quality"]
    for r in rows:
        cols = [
            r.get("uid", 1),
            r["t"],
            r.get("stage", 1),
            r.get("stage_raw", r.get("stage", 1)),
            r.get("still_awake", 0),
            r.get("hr", 60.0),
            r.get("rr", 15.0),
            r.get("snoring", 0),
            r.get("hrrr_gain", 120),
            r.get("press_mean", 7500),
            r.get("mcu_temp", 29.0),
            r.get("mic_rms", 400),
            r.get("breathing_prob", 5),
            r.get("ahi", 0),
            r.get("hrv_sdnn", 55),
            r.get("hrv_rmssd", 42),
            r.get("afib_proba", 0),
            r.get("mvt_score", 4),
            r.get("hrv_quality", 80),
        ]
        lines.append(",".join(str(c) for c in cols))
    return "\n".join(lines)


def _make_shared_hub() -> OpenThingsHub:
    return OpenThingsHub(
        None,
        device_configs=[
            {
                "mac": LEFT_MAC,
                "name": "Left Mat",
                "model": MODEL_WSM02,
                "secret": "synthetic_secret_left",
                "user_id": 1,
                "user_name": "Alex",
                "bed_id": "primary_bed",
                "bed_name": "Primary Bed",
                "bed_side": BED_SIDE_LEFT,
            },
            {
                "mac": RIGHT_MAC,
                "name": "Right Mat",
                "model": MODEL_WSM02,
                "secret": "synthetic_secret_right",
                "user_id": 2,
                "user_name": "Sam",
                "bed_id": "primary_bed",
                "bed_name": "Primary Bed",
                "bed_side": BED_SIDE_RIGHT,
            },
        ]
    )


def test_snoring_attribution_reassigns_bleed_and_preserves_primary_and_ties() -> None:
    """Louder mat retains snoring, quieter mat bleed is reassigned, and equal ties stay intact."""
    t0 = 1770000000
    left = SleepEngine()
    right = SleepEngine()

    # Minute 0-2: Left snores loudly (mic 3200), Right hears bleed (mic 1100), slight +15s clock offset.
    # Minute 3: Both snore equally (mic 2200 vs 2300, identical cues) -> symmetric tie keeps both!
    # Minute 4: Quiet sleep on both.
    left.ingest_maint_csv(
        _csv_rows(
            [
                {"t": t0 + 0, "stage": 1, "snoring": 1, "mic_rms": 3200, "hr": 62, "rr": 15},
                {"t": t0 + 60, "stage": 1, "snoring": 1, "mic_rms": 3100, "hr": 61, "rr": 15},
                {"t": t0 + 120, "stage": 2, "snoring": 1, "mic_rms": 3400, "hr": 60, "rr": 15},
                {"t": t0 + 180, "stage": 1, "snoring": 1, "mic_rms": 2200, "hr": 61, "rr": 15},
                {"t": t0 + 240, "stage": 2, "snoring": 0, "mic_rms": 400, "hr": 60, "rr": 14},
            ]
        )
    )
    right.ingest_maint_csv(
        _csv_rows(
            [
                {"t": t0 + 15, "stage": 1, "snoring": 1, "mic_rms": 1100, "hr": 72, "rr": 18},
                {"t": t0 + 75, "stage": 1, "snoring": 1, "mic_rms": 1200, "hr": 71, "rr": 18},
                {"t": t0 + 135, "stage": 2, "snoring": 1, "mic_rms": 1000, "hr": 70, "rr": 18},
                {"t": t0 + 195, "stage": 1, "snoring": 1, "mic_rms": 2300, "hr": 71, "rr": 18},
                {"t": t0 + 255, "stage": 2, "snoring": 0, "mic_rms": 420, "hr": 70, "rr": 17},
            ]
        )
    )

    # Also test morning activity summary reconciliation on Right.
    right.ingest_activity(
        "store",
        {
            "startdate": t0 + 15,
            "enddate": t0 + 255,
            "sleep_light": 180,
            "sleep_deep": 120,
            "snoring_episodes": 2,
            "night_events": '{"snoring": 240}',
        },
    )

    raw_right_before = copy.deepcopy(right.to_storage_dict())

    left_view = fuse_night_session(left._latest_night(), right, RIGHT_MAC)
    right_view = fuse_night_session(right._latest_night(), left, LEFT_MAC)

    # Primary snorer (Left) keeps all 4 minutes.
    assert left_view.crosstalk["shared_snore_reassigned_min"] == 0
    assert left_view.crosstalk["fused_snoring_s"] == 240

    # Quiet partner (Right) drops the 3 bleed minutes, keeping only the symmetric tie minute (60s).
    assert right_view.crosstalk["shared_snore_reassigned_min"] == 3
    assert right_view.crosstalk["raw_snoring_s"] == 240
    assert right_view.crosstalk["fused_snoring_s"] == 60
    assert right_view.crosstalk["total_filtered_epochs"] == 3
    assert any("Dual-mat fusion filtered 3m snoring" in i for i in right_view.recovery_score["insights"])

    # Non-destructive guarantee: raw storage dict is untouched.
    assert right.to_storage_dict() == raw_right_before


def test_partner_motion_crosstalk_smooths_isolated_awake_and_vital_spike_only() -> None:
    """Isolated 1-min awake + HR/RR glitch during partner motion burst is dampened; real wakeups are preserved."""
    t0 = 1770010000
    calm = SleepEngine()
    mover = SleepEngine()

    calm.ingest_maint_csv(
        _csv_rows(
            [
                {"t": t0 + 0, "stage": 2, "hr": 60, "rr": 15, "mvt_score": 3},
                {"t": t0 + 60, "stage": 2, "hr": 61, "rr": 15, "mvt_score": 4},
                # Partner rolls heavily at +120 -> calm sleeper gets bogus 1-min awake + HR spike 85 + RR spike 24.
                {"t": t0 + 120, "stage": 0, "hr": 85, "rr": 24, "mvt_score": 5},
                {"t": t0 + 180, "stage": 2, "hr": 60, "rr": 15, "mvt_score": 3},
                {"t": t0 + 240, "stage": 2, "hr": 59, "rr": 15, "mvt_score": 3},
                # Genuine 2-minute wakeup at +300/+360 when both move -> MUST NOT be smoothed!
                {"t": t0 + 300, "stage": 0, "hr": 70, "rr": 17, "mvt_score": 25},
                {"t": t0 + 360, "stage": 0, "hr": 72, "rr": 18, "mvt_score": 22},
                {"t": t0 + 420, "stage": 1, "hr": 62, "rr": 15, "mvt_score": 4},
            ]
        )
    )
    mover.ingest_maint_csv(
        _csv_rows(
            [
                {"t": t0 + 0, "stage": 1, "hr": 72, "rr": 17, "mvt_score": 5},
                {"t": t0 + 60, "stage": 1, "hr": 71, "rr": 17, "mvt_score": 6},
                {"t": t0 + 120, "stage": 0, "hr": 82, "rr": 20, "mvt_score": 55},
                {"t": t0 + 180, "stage": 1, "hr": 73, "rr": 17, "mvt_score": 5},
                {"t": t0 + 240, "stage": 1, "hr": 72, "rr": 17, "mvt_score": 4},
                {"t": t0 + 300, "stage": 0, "hr": 78, "rr": 19, "mvt_score": 40},
                {"t": t0 + 360, "stage": 0, "hr": 76, "rr": 18, "mvt_score": 35},
                {"t": t0 + 420, "stage": 1, "hr": 72, "rr": 17, "mvt_score": 5},
            ]
        )
    )

    detail = build_fused_night_detail(calm, mover, RIGHT_MAC)
    assert detail is not None
    ct = detail["crosstalk"]
    assert ct["partner_motion_epochs"] == 1
    assert ct["partner_motion_stage_smoothed"] == 1
    assert ct["partner_motion_vital_filtered"] == 1
    assert ct["raw_wakeup_count"] == 2
    assert ct["fused_wakeup_count"] == 1

    # Epoch +120 (index 2) smoothed back to Deep (2) and HR/RR spike nulled out.
    assert detail["series"]["stage"][2] == 2
    assert detail["series"]["hr"][2] is None
    assert detail["series"]["rr"][2] is None
    # Genuine wakeup at +300/+360 (indices 5, 6) preserved as Awake (0).
    assert detail["series"]["stage"][5] == 0
    assert detail["series"]["stage"][6] == 0
    # Raw sample on calm engine remains completely unchanged.
    assert calm._latest_night().samples[t0 + 120].stage == 0
    assert calm._latest_night().samples[t0 + 120].hr == 85.0


def test_ghost_heartbeat_bleed_requires_consecutive_weak_coupling_match() -> None:
    """Off-axis mat (gain=255) mirroring strongly coupled partner for >=2 min is rejected; 1-min coincidence is kept."""
    t0 = 1770020000
    off_axis = SleepEngine()
    strong = SleepEngine()

    off_axis.ingest_maint_csv(
        _csv_rows(
            [
                # Real own HR=58 while well coupled (gain 130)
                {"t": t0 + 0, "stage": 1, "hr": 58.0, "rr": 14.0, "hrrr_gain": 130},
                # Single-minute coincidence at gain=255 matching partner -> NOT filtered (< 2 consecutive)
                {"t": t0 + 60, "stage": 1, "hr": 74.0, "rr": 18.0, "hrrr_gain": 255},
                # Divergent HR at +120 breaks run
                {"t": t0 + 120, "stage": 1, "hr": 59.0, "rr": 14.5, "hrrr_gain": 140},
                # 3 consecutive ghost bleed minutes mirroring partner (74.5/18.2, 75.0/18.0, 74.0/18.5)
                {"t": t0 + 180, "stage": 1, "hr": 74.5, "rr": 18.2, "hrrr_gain": 255},
                {"t": t0 + 240, "stage": 1, "hr": 75.0, "rr": 18.0, "hrrr_gain": 255},
                {"t": t0 + 300, "stage": 1, "hr": 74.0, "rr": 18.5, "hrrr_gain": 255},
                # Own HR returns at +360
                {"t": t0 + 360, "stage": 2, "hr": 57.5, "rr": 14.0, "hrrr_gain": 125},
            ]
        )
    )
    strong.ingest_maint_csv(
        _csv_rows(
            [
                {"t": t0 + 0, "stage": 1, "hr": 73.0, "rr": 18.0, "hrrr_gain": 90},
                {"t": t0 + 60, "stage": 1, "hr": 74.2, "rr": 18.1, "hrrr_gain": 95},
                {"t": t0 + 120, "stage": 1, "hr": 74.0, "rr": 18.0, "hrrr_gain": 92},
                {"t": t0 + 180, "stage": 1, "hr": 74.0, "rr": 18.0, "hrrr_gain": 88},
                {"t": t0 + 240, "stage": 1, "hr": 75.2, "rr": 18.2, "hrrr_gain": 90},
                {"t": t0 + 300, "stage": 1, "hr": 73.5, "rr": 18.0, "hrrr_gain": 91},
                {"t": t0 + 360, "stage": 1, "hr": 74.0, "rr": 18.0, "hrrr_gain": 90},
            ]
        )
    )

    detail = build_fused_night_detail(off_axis, strong, RIGHT_MAC)
    assert detail is not None
    ct = detail["crosstalk"]
    assert ct["ghost_hr_epochs"] == 3
    assert detail["series"]["hr"][1] is not None  # 1-min coincidence preserved
    assert detail["series"]["hr"][3] is None
    assert detail["series"]["hr"][4] is None
    assert detail["series"]["hr"][5] is None
    assert ct["fused_hr_avg"] < ct["raw_hr_avg"]
    # Partner (strongly coupled) is never falsely rejected by weakly coupled off_axis mat.
    strong_detail = build_fused_night_detail(strong, off_axis, LEFT_MAC)
    assert strong_detail is not None
    assert strong_detail["crosstalk"]["ghost_hr_epochs"] == 0


def test_hub_wiring_caching_live_snoring_and_single_bed_bypass() -> None:
    """Hub resolves shared partner, caches fused snapshots, updates on rev bump, and bypasses single beds."""
    hub = _make_shared_hub()
    assert hub.get_partner_device(LEFT_MAC).mac == RIGHT_MAC
    assert hub.get_partner_device(RIGHT_MAC).mac == LEFT_MAC

    # Add a standalone mat on a different bed_id -> no partner.
    hub.upsert_device(
        {
            "mac": SOLO_MAC,
            "name": "Guest Mat",
            "model": MODEL_WSM02,
            "secret": "synthetic_secret_solo",
            "bed_id": "guest_bed",
            "bed_name": "Guest Bed",
            "bed_side": BED_SIDE_SINGLE,
        }
    )
    assert hub.get_partner_device(SOLO_MAC) is None

    t0 = 1770030000
    left_dev = hub.devices[LEFT_MAC]
    right_dev = hub.devices[RIGHT_MAC]

    # Live epoch where Left snores loudly and Right hears bleed.
    left_dev.engine.ingest_maint_csv(
        _csv_rows([{"t": t0, "stage": 1, "snoring": 1, "mic_rms": 3600, "hr": 62, "rr": 15}])
    )
    right_dev.engine.ingest_maint_csv(
        _csv_rows([{"t": t0 + 10, "stage": 1, "snoring": 1, "mic_rms": 900, "hr": 70, "rr": 17}])
    )

    snap_right_1 = hub.get_sleep_snapshot(RIGHT_MAC)
    snap_right_2 = hub.get_sleep_snapshot(RIGHT_MAC)
    assert snap_right_1 is snap_right_2  # cache hit
    assert snap_right_1["snoring_active"] is False
    assert snap_right_1["snoring_minutes"] == 0.0
    assert snap_right_1["crosstalk"]["live_snore_reassigned"] is True

    # Left retains live snoring_active = True.
    snap_left = hub.get_sleep_snapshot(LEFT_MAC)
    assert snap_left["snoring_active"] is True
    assert snap_left["snoring_minutes"] == 1.0

    # Verify Sensor & BinarySensor entities reflect fused values and attributes.
    snore_bin_desc = next(d for d in BINARY_DESCRIPTIONS if d.key == "snoring_active")
    right_bin = OpenThingsBinarySensor(hub, RIGHT_MAC, snore_bin_desc)
    assert right_bin.is_on is False
    assert right_bin.extra_state_attributes["live_snore_reassigned"] is True

    snore_dur_desc = next(d for d in WSM02_SENSORS if d.key == "snoring_duration")
    right_dur = OpenThingsSensor(hub, RIGHT_MAC, snore_dur_desc)
    assert right_dur.native_value == 0.0
    assert right_dur.extra_state_attributes["raw_snoring_minutes"] == 1.0
    assert right_dur.extra_state_attributes["shared_snore_reassigned_min"] == 1

    # Cache invalidates when partner engine updates (partner stops snoring at t0+60, Right actually snores loudly).
    left_dev.engine.ingest_maint_csv(
        _csv_rows([{"t": t0 + 60, "stage": 1, "snoring": 0, "mic_rms": 500, "hr": 61, "rr": 15}])
    )
    right_dev.engine.ingest_maint_csv(
        _csv_rows([{"t": t0 + 65, "stage": 1, "snoring": 1, "mic_rms": 3500, "hr": 71, "rr": 18}])
    )
    snap_right_3 = hub.get_sleep_snapshot(RIGHT_MAC)
    assert snap_right_3 is not snap_right_1
    assert snap_right_3["snoring_active"] is True
    assert snap_right_3["crosstalk"]["live_snore_reassigned"] is False

    # Overview includes crosstalk per night.
    ov = hub.get_sleep_overview(RIGHT_MAC, nights=7)
    assert len(ov["nights"]) == 1
    assert ov["nights"][0]["crosstalk"]["shared_snore_reassigned_min"] == 1

    # Solo mat snapshot has no crosstalk dict (zero overhead bypass).
    solo_snap = hub.get_sleep_snapshot(SOLO_MAC)
    assert "crosstalk" not in solo_snap


def test_cuddle_gap_bridges_partner_side_drift_and_ignores_real_bathroom_trip() -> None:
    """Rule 4 bridges interior stage=15 gaps with mirror pressure transfer, never real exits."""
    t0 = 1796800000
    self_eng = SleepEngine()
    partner_eng = SleepEngine()

    self_rows: list[dict[str, object]] = []
    partner_rows: list[dict[str, object]] = []

    # 1. Pre-gap sleep (15 min): self slowly drifts from 72 -> 60 mmHg, partner at 77 mmHg
    for i in range(15):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 2, "press_mean": 7200 - i * 80, "hr": 74})
        partner_rows.append({"t": t, "stage": 1, "press_mean": 7700, "hr": 63})

    # 2. Cuddle gap #1 (8 min, indices 15..22): self drops to 58 mmHg (EMP), partner rises to 79.5 mmHg.
    # Include a 2-min firmware re-entry lag at indices 21..22 where self already climbs to 69 mmHg.
    for i in range(15, 23):
        t = t0 + i * 60
        s_p = 6900 if i >= 21 else 5800
        p_p = 7150 if i >= 21 else 7950
        self_rows.append({"t": t, "stage": 15, "press_mean": s_p, "hr": 0})
        partner_rows.append({"t": t, "stage": 1, "press_mean": p_p, "hr": 64})

    # 3. Back on own side (15 min, indices 23..37): self at 70 mmHg, partner drops back to 71.5 mmHg
    for i in range(23, 38):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 1, "press_mean": 7000, "hr": 72})
        partner_rows.append({"t": t, "stage": 1, "press_mean": 7150, "hr": 63})

    # 4. Real bathroom trip (8 min, indices 38..45): self drops -25 mmHg to 45 mmHg (EMP),
    # partner stays completely flat at 71.5 mmHg -> MUST NOT be bridged!
    for i in range(38, 46):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 15, "press_mean": 4500, "hr": 0})
        partner_rows.append({"t": t, "stage": 1, "press_mean": 7160, "hr": 62})

    # 5. Return from bathroom (12 min, indices 46..57): self back at 70 mmHg, partner still 71.5 mmHg
    for i in range(46, 58):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 1, "press_mean": 7000, "hr": 70})
        partner_rows.append({"t": t, "stage": 1, "press_mean": 7150, "hr": 62})

    # 6. Trailing empty epochs after morning wake-up (indices 58..61) -> MUST NEVER be bridged
    for i in range(58, 62):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 15, "press_mean": 4500, "hr": 0})
        partner_rows.append({"t": t, "stage": 1, "press_mean": 7800, "hr": 64})

    from custom_components.openthings.sleep_engine import MinuteSample, NightSession

    def _build_engine(rows: list[dict[str, object]], nid: str) -> SleepEngine:
        eng = SleepEngine()
        samples = {}
        for r in rows:
            ts = int(r["t"])
            st = int(r.get("stage", 1))
            hr = float(r["hr"]) if r.get("hr") else None
            samples[ts] = MinuteSample(
                t=ts,
                stage=st,
                hr=hr,
                hr_filtered=hr,
                rr=15.0 if st != 15 else None,
                rr_filtered=15.0 if st != 15 else None,
                hrrr_gain=120 if st != 15 else None,
                press_mean=int(r["press_mean"]),
            )
        night = NightSession(
            night_id=nid,
            start_ts=int(rows[0]["t"]),
            end_ts=int(rows[-1]["t"]),
            in_progress=False,
            completed=True,
            samples=samples,
        )
        eng.nights[nid] = night
        eng._recompute_night(night)
        return eng

    self_eng = _build_engine(self_rows, "2026-12-09_self")
    partner_eng = _build_engine(partner_rows, "2026-12-09_partner")

    night = self_eng._latest_night()
    assert night is not None
    raw_before = copy.deepcopy(night.to_dict())

    view = fuse_night_session(night, partner_eng, LEFT_MAC)
    # Only the 8-min cuddle gap is bridged; bathroom trip (8m) and trailing empty (4m) stay stage=15!
    assert view.crosstalk["cuddle_gap_epochs"] == 8
    assert view.crosstalk["cuddle_gap_runs"] == 1
    assert len(view.cuddle_gap_bridged_ts) == 8
    for i in range(15, 23):
        assert view.night.samples[t0 + i * 60].stage == 1
    for i in range(38, 46):
        assert view.night.samples[t0 + i * 60].stage == 15
    for i in range(58, 62):
        assert view.night.samples[t0 + i * 60].stage == 15

    # Human-readable insight surfaces cleanly, and raw night on disk is never mutated
    assert any("partner-side drift" in line for line in view.recovery_score.get("insights", []))
    assert night.to_dict() == raw_before


def test_cuddle_gap_direct_entry_mirror_and_partner_exit_guard() -> None:
    """Direct entry mirror bridges cleanly; partner leaving right after gap does not false-trigger."""
    t0 = 1796810000
    self_eng = SleepEngine()
    partner_eng = SleepEngine()

    self_rows: list[dict[str, object]] = []
    partner_rows: list[dict[str, object]] = []

    # Pre-gap: both asleep on their own sides
    for i in range(10):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 1, "press_mean": 7400, "hr": 68})
        partner_rows.append({"t": t, "stage": 1, "press_mean": 7000, "hr": 62})

    # Entry mirror cuddle gap (6 min): self drops -14 mmHg, partner jumps +6 mmHg
    for i in range(10, 16):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 15, "press_mean": 6000, "hr": 0})
        partner_rows.append({"t": t, "stage": 1, "press_mean": 7600, "hr": 62})

    # Self returns, partner stays slightly higher (no exit mirror needed because entry mirror matched)
    for i in range(16, 26):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 1, "press_mean": 7200, "hr": 68})
        partner_rows.append({"t": t, "stage": 1, "press_mean": 7550, "hr": 62})

    # Real exit where partner also gets out of bed right after -> must NOT trigger exit mirror!
    for i in range(26, 32):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 15, "press_mean": 4500, "hr": 0})
        partner_rows.append({"t": t, "stage": 1, "press_mean": 7550, "hr": 63})
    for i in range(32, 40):
        t = t0 + i * 60
        self_rows.append({"t": t, "stage": 1, "press_mean": 7200, "hr": 69})
        partner_rows.append({"t": t, "stage": 15, "press_mean": 3500, "hr": 0})

    from custom_components.openthings.sleep_engine import MinuteSample, NightSession

    def _build_engine(rows: list[dict[str, object]], nid: str) -> SleepEngine:
        eng = SleepEngine()
        samples = {}
        for r in rows:
            ts = int(r["t"])
            st = int(r.get("stage", 1))
            hr = float(r["hr"]) if r.get("hr") else None
            samples[ts] = MinuteSample(
                t=ts,
                stage=st,
                hr=hr,
                hr_filtered=hr,
                rr=15.0 if st != 15 else None,
                rr_filtered=15.0 if st != 15 else None,
                hrrr_gain=120 if st != 15 else None,
                press_mean=int(r["press_mean"]),
            )
        night = NightSession(
            night_id=nid,
            start_ts=int(rows[0]["t"]),
            end_ts=int(rows[-1]["t"]),
            in_progress=False,
            completed=True,
            samples=samples,
        )
        eng.nights[nid] = night
        eng._recompute_night(night)
        return eng

    self_eng = _build_engine(self_rows, "2026-12-09_self")
    partner_eng = _build_engine(partner_rows, "2026-12-09_partner")

    view = fuse_night_session(self_eng._latest_night(), partner_eng, LEFT_MAC)
    assert view.crosstalk["cuddle_gap_epochs"] == 6
    assert view.crosstalk["cuddle_gap_runs"] == 1
    for i in range(10, 16):
        assert view.night.samples[t0 + i * 60].stage == 1
    for i in range(26, 32):
        assert view.night.samples[t0 + i * 60].stage == 15


def test_cuddle_gap_rejects_long_upload_hole_snack_break() -> None:
    """Real out-of-bed snack break with a >5m upload hole and dropping partner pressure must not bridge."""
    from custom_components.openthings.sleep_engine import MinuteSample, NightSession

    t0 = 1796820000
    self_eng = SleepEngine()
    partner_eng = SleepEngine()
    s_samples: dict[int, MinuteSample] = {}
    p_samples: dict[int, MinuteSample] = {}

    # Pre-exit: 10 min in bed (self 83 mmHg, partner 76 mmHg)
    for i in range(10):
        t = t0 + i * 60
        s_samples[t] = MinuteSample(t=t, stage=1, hr=84.0, hr_filtered=84.0, rr=17.0, rr_filtered=17.0, hrrr_gain=120, press_mean=8300)
        p_samples[t] = MinuteSample(t=t, stage=2, hr=75.0, hr_filtered=75.0, rr=16.0, rr_filtered=16.0, hrrr_gain=120, press_mean=7600)

    # Exit (5 min EMP at 51 mmHg), then 25-min upload hole (15..40), then 4 min EMP at 45 mmHg before return
    for i in list(range(10, 15)) + list(range(40, 44)):
        t = t0 + i * 60
        s_samples[t] = MinuteSample(t=t, stage=15, press_mean=4800)
    for i in range(10, 56):
        t = t0 + i * 60
        # Partner actually dropped pressure during snack break (76 -> 65 mmHg), then rose when nudged back
        pp = 6500 if i < 46 else 7300
        p_samples[t] = MinuteSample(t=t, stage=2, hr=74.0, hr_filtered=74.0, rr=16.0, rr_filtered=16.0, hrrr_gain=120, press_mean=pp)

    # Return to bed (12 min at 78 mmHg)
    for i in range(44, 56):
        t = t0 + i * 60
        s_samples[t] = MinuteSample(t=t, stage=0, hr=78.0, hr_filtered=78.0, rr=17.0, rr_filtered=17.0, hrrr_gain=120, press_mean=7800)

    sn = NightSession(night_id="2026-12-10_s", start_ts=t0, end_ts=t0 + 55 * 60, in_progress=False, completed=True, samples=s_samples)
    pn = NightSession(night_id="2026-12-10_p", start_ts=t0, end_ts=t0 + 55 * 60, in_progress=False, completed=True, samples=p_samples)
    self_eng.nights[sn.night_id] = sn
    partner_eng.nights[pn.night_id] = pn

    view = fuse_night_session(sn, partner_eng, LEFT_MAC)
    assert view.crosstalk["cuddle_gap_epochs"] == 0
    assert view.crosstalk["cuddle_gap_runs"] == 0
    for i in list(range(10, 15)) + list(range(40, 44)):
        assert view.night.samples[t0 + i * 60].stage == 15


def _build_cuddle_lockout_pair(
    *,
    partner_stage: int = 1,
    interior_mvt: int = 6,
    interior_mic: int = 205,
    self_overlap_p: int = 7150,
    partner_overlap_p: int = 7020,
    post_stage: int = 1,
) -> tuple[Any, Any, int]:
    """Build synthetic shared-bed pair for Rule 5 positive and negative tests."""
    from custom_components.openthings.sleep_engine import MinuteSample, NightSession

    t0 = 1797055000
    self_eng = SleepEngine()
    partner_eng = SleepEngine()
    s_samples: dict[int, MinuteSample] = {}
    p_samples: dict[int, MinuteSample] = {}

    # 0..14: 15m calm stillness before overlap (self 61.0 mmHg, partner 76.5 mmHg asleep)
    for i in range(15):
        t = t0 + i * 60
        s_samples[t] = MinuteSample(
            t=t, stage=0, hr=67.5, hr_filtered=67.5, rr=18.5, rr_filtered=18.5,
            hrrr_gain=120, press_mean=6100, mvt_score=3, mic_rms=240,
        )
        p_samples[t] = MinuteSample(
            t=t, stage=1, hr=78.0, hr_filtered=78.0, rr=16.0, rr_filtered=16.0,
            hrrr_gain=120, press_mean=7650, mvt_score=6, mic_rms=220,
        )

    # 15: rollover transition tick
    t = t0 + 15 * 60
    s_samples[t] = MinuteSample(
        t=t, stage=0, hr=75.0, hr_filtered=75.0, rr=20.0, rr_filtered=20.0,
        hrrr_gain=120, press_mean=6914, mvt_score=105, mic_rms=15000,
    )
    p_samples[t] = MinuteSample(
        t=t, stage=partner_stage, hr=77.0, hr_filtered=77.0, rr=16.0, rr_filtered=16.0,
        hrrr_gain=120, press_mean=7320, mvt_score=28, mic_rms=12000,
    )

    # 16..48: 33m HR/RR lockout run labeled Awake (stage=0)
    for i in range(16, 49):
        t = t0 + i * 60
        s_samples[t] = MinuteSample(
            t=t, stage=0, hr=None, hr_filtered=None, rr=None, rr_filtered=None,
            hrrr_gain=0, press_mean=self_overlap_p, mvt_score=27 if i == 16 else interior_mvt,
            mic_rms=interior_mic,
        )
        p_samples[t] = MinuteSample(
            t=t, stage=partner_stage, hr=78.0, hr_filtered=78.0, rr=16.0, rr_filtered=16.0,
            hrrr_gain=120, press_mean=partner_overlap_p, mvt_score=7, mic_rms=200,
        )

    # 49..69: 21m post-overlap (partner rolls back at 51, self locks HR back on)
    for i in range(49, 70):
        t = t0 + i * 60
        still_over = i < 51
        s_samples[t] = MinuteSample(
            t=t,
            stage=post_stage,
            hr=None if still_over else 66.0,
            hr_filtered=None if still_over else 66.0,
            rr=None if still_over else 18.0,
            rr_filtered=None if still_over else 18.0,
            hrrr_gain=0 if still_over else 120,
            press_mean=self_overlap_p if still_over else 6590,
            mvt_score=6 if still_over else 2,
            mic_rms=200,
        )
        p_samples[t] = MinuteSample(
            t=t, stage=1, hr=77.0, hr_filtered=77.0, rr=16.0, rr_filtered=16.0,
            hrrr_gain=120, press_mean=partner_overlap_p if still_over else 7770,
            mvt_score=7, mic_rms=200,
        )

    sn = NightSession(
        night_id="2026-12-12_s", start_ts=t0, end_ts=t0 + 69 * 60,
        in_progress=False, completed=True, samples=s_samples,
        activity_summary={"awake": 49 * 60, "sleep_light": 21 * 60, "durationtosleep": 49 * 60},
    )
    pn = NightSession(
        night_id="2026-12-12_p", start_ts=t0, end_ts=t0 + 69 * 60,
        in_progress=False, completed=True, samples=p_samples,
    )
    self_eng.nights[sn.night_id] = sn
    partner_eng.nights[pn.night_id] = pn
    self_eng._recompute_night(sn)
    partner_eng._recompute_night(pn)
    return sn, partner_eng, t0


def test_cuddle_hr_lockout_recovers_sleeping_partner_overlap() -> None:
    """Rule 5 recovers calm HR-lockout epochs caused by a sleeping partner overlapping the mat."""
    sn, partner_eng, t0 = _build_cuddle_lockout_pair()
    view = fuse_night_session(sn, partner_eng, LEFT_MAC)
    assert view.crosstalk["cuddle_lockout_epochs"] == 33
    assert view.crosstalk["cuddle_lockout_runs"] == 1
    for i in range(16, 49):
        assert view.night.samples[t0 + i * 60].stage == 1
    m = view.withings_score["metrics"]
    assert m["total_sleep_s"] == (33 + 21) * 60
    assert m["sleep_start_ts"] == t0 + 16 * 60


def test_cuddle_hr_lockout_rejects_false_positives() -> None:
    """Rule 5 must never fire when partner is awake, room is loud, movement is high, pressure is unmirrored, or user wakes up."""
    cases = [
        {"partner_stage": 0},  # partner awake (e.g. awake cuddling / watching TV)
        {"interior_mic": 6000},  # loud TV / projector / talking
        {"interior_mvt": 55},  # active movement / intimacy / restless tossing
        {"self_overlap_p": 6120, "partner_overlap_p": 7640},  # no mirrored pressure transfer
        {"post_stage": 0},  # followed by staying awake rather than sleep
    ]
    for kwargs in cases:
        sn, partner_eng, _ = _build_cuddle_lockout_pair(**kwargs)
        view = fuse_night_session(sn, partner_eng, LEFT_MAC)
        assert view.crosstalk["cuddle_lockout_epochs"] == 0, f"False positive for {kwargs}"
        assert view.crosstalk["cuddle_lockout_runs"] == 0, f"False positive for {kwargs}"

