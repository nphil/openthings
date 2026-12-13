"""Reliability regressions for sleep_engine (v0.4.0 work order, WP1 items D B C O F E G I)."""

from __future__ import annotations

import json

from custom_components.openthings import sleep_engine as se
from custom_components.openthings.sleep_engine import NightSession, SleepEngine

HEADER = (
    "userid,start_time,sleep_stage,sleep_stage_bef_rewrite,still_awake,hr_median,rr_median,"
    "snoring,hrrr_gain,press_mean,mcu_temp,mic_rms,breathing_event_probability,"
    "apnea_hypopnea_index,hrv_sdnn_1,hrv_rmssd,afib_proba,mvt_score,hrv_quality_score"
)
T = 1797100000


def row(ts, st, hr=60.0, rr=15.0, mv=4, pm=7500):
    return f"1,{ts},{st},{st},{1 if st == 0 else 0},{hr},{rr},0,255,{pm},28.5,400,0,0,48,36,0,{mv},80"


def csv(rows):
    return "\n".join([HEADER] + rows)


def run(eng, start, n, st, **kw):
    eng.ingest_maint_csv(csv([row(start + i * 60, st, **kw) for i in range(n)]))


def metrics(eng, night):
    ordered = [eng.nights[i] for i in eng._ordered_night_ids()]
    return se.compute_withings_score(night, ordered)["metrics"]


def test_d_restart_keeps_short_detached_sleep_block():
    e = SleepEngine()
    run(e, T, 360, 1)
    run(e, T + 360 * 60 + 2 * 3600, 20, 2)
    n = e.nights[e._ordered_night_ids()[-1]]
    before = metrics(e, n)["total_sleep_s"]
    e2 = SleepEngine.from_storage_dict(e.to_storage_dict())
    n2 = e2.nights[e2._ordered_night_ids()[-1]]
    assert metrics(e2, n2)["total_sleep_s"] == before
    assert len(n2.samples) == len(n.samples)


def test_d_restart_while_in_bed_never_trims_active_night():
    e = SleepEngine()
    run(e, T, 360, 0)  # awake-only blip block, no sleep stage
    run(e, T + 360 * 60 + 2 * 3600, 15, 0)
    e.ingest_event(74, T + 360 * 60 + 2 * 3600 + 16 * 60)
    n = e.nights[e._ordered_night_ids()[-1]]
    count = len(n.samples)
    e2 = SleepEngine.from_storage_dict(e.to_storage_dict())
    assert e2.in_bed
    assert len(e2.nights[e2._ordered_night_ids()[-1]].samples) == count


def test_b_delayed_old_upload_does_not_hijack_live_night():
    e = SleepEngine()
    e.ingest_event(74, T)
    run(e, T + 60, 60, 2)
    snap = e.current_snapshot()
    e.ingest_maint_csv(csv([row(T - 2 * 86400, 1)]))
    mid = e.current_snapshot()
    assert mid["night_id"] == snap["night_id"]
    assert mid["sleep_stage"] == snap["sleep_stage"] == "deep"


def test_c_empty_warmup_row_keeps_bed_entry_on_csv_path():
    e = SleepEngine()
    e.ingest_event(74, T)
    e.ingest_maint_csv(csv([row(T + 60, 15, hr=0, rr=0)]))
    assert e.in_bed is True
    h = SleepEngine()
    h.ingest_event(74, T)
    h.ingest_storewamhf(
        [{"model": 63, "types": [44, 11, 57, 66], "dates": [T + 60], "vasistas": [[15, 0.0, 0.0, 8020]]}]
    )
    assert h.in_bed is True


def test_o_occupied_row_at_exit_timestamp_does_not_reenter_bed():
    e = SleepEngine()
    e.ingest_event(74, T)
    run(e, T + 60, 20, 1)
    tx = T + 21 * 60
    e.ingest_event(75, tx)
    assert e.in_bed is False
    e.ingest_maint_csv(csv([row(tx, 1)]))
    assert e.in_bed is False


def test_f_delayed_summary_routes_to_matching_night():
    e = SleepEngine()
    run(e, T, 300, 1)
    e.ingest_event(75, T + 301 * 60)
    tb = T + 300 * 60 + 16 * 3600
    e.ingest_event(74, tb)
    run(e, tb + 60, 20, 1)
    night_b = e._latest_night()
    before = metrics(e, night_b)["total_sleep_s"]
    e.ingest_maint_summary(
        json.dumps({"startdate": T, "enddate": T + 300 * 60, "sleep_light": 21600, "completed": 1})
    )
    assert metrics(e, night_b)["total_sleep_s"] == before
    assert not night_b.completed
    assert "sleep_light" not in night_b.activity_summary


def test_f_summary_without_dates_still_applies_to_latest():
    e = SleepEngine()
    run(e, T, 30, 1)
    e.ingest_maint_summary(json.dumps({"sleep_light": 1800, "completed": 1}))
    assert e._latest_night().activity_summary.get("sleep_light") == 1800


def test_e_merge_skips_when_firmware_total_exceeds_minute_sleep():
    e = SleepEngine()
    e.ingest_activity(
        "store",
        {"activityid": 1, "startdate": T, "enddate": T + 4 * 3600, "sleep_light": 4 * 3600, "awake": 0, "completed": 1},
    )
    run(e, T + 4 * 3600 - 10 * 60, 10, 1)
    run(e, T + 4 * 3600 + 3600, 30, 1)
    ids = e._ordered_night_ids()
    assert len(ids) == 2
    assert metrics(e, e.nights[ids[0]])["total_sleep_s"] >= 240 * 60


def test_e_dense_sessions_still_merge():
    e = SleepEngine()
    run(e, T, 120, 1)
    run(e, T + 120 * 60 + 3600, 120, 1)
    assert len(e._ordered_night_ids()) == 1


def test_g_rejected_onset_counts_no_sleep():
    e = SleepEngine()
    run(e, T, 19, 1, mv=40)
    run(e, T + 19 * 60 + 30 * 60, 40, 0)
    m = metrics(e, e.nights[e._ordered_night_ids()[-1]])
    assert m["sleep_start_ts"] is None
    assert m["total_sleep_s"] == 0
    assert m["asleep_minutes"] == 0


def test_i_regularity_ignores_later_nights():
    def mk(start, dur):
        return NightSession(night_id=str(start), start_ts=start, end_ts=start + dur, completed=True)

    n1 = mk(T, 8 * 3600)
    n2 = mk(T + 86400 + 3 * 3600, 6 * 3600)
    n3 = mk(T + 2 * 86400 + 4 * 3600, 5 * 3600)
    assert se._regularity_score(n1, [n1]) == se._regularity_score(n1, [n1, n2, n3])
    assert se._regularity_score(n3, [n1, n2, n3]) == se._regularity_score(n3, [n1, n2])
