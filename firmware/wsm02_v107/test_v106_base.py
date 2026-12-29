#!/usr/bin/env python3
"""The v106 verification suite, parameterised by image variant (v106, 107t, 107); run through test_v107.py."""

import ctypes
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import constants as C
from build import build, make_recipe, read_pinned, validate_container
from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_THUMB, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_R8,
    UC_ARM_REG_R9,
    UC_ARM_REG_SP,
)

STOCK_PATH = Path(
    os.environ.get("WSM02_STOCK_PATH") or str(HERE / "wsm02_6201_stock.bin")
)
APP_EMU_SIZE = C.APP_SIZE + C.EXTRA
STOP = 0x100000
STACK = 0x2000F000

HOST_HARNESS_C = r"""
#include <stdint.h>
#include <string.h>

uint8_t host_ctx[0x400];
uint32_t host_next_hr_peak = 0, host_next_movement = 0;
uint8_t host_pump_state = 0; /* stock's pressure control and the start of its last daily run, read by 126 */
uint32_t host_pump_start = 0;
uint8_t host_db_sp = 1;
int host_db_rc = 0;
int32_t host_next_ret = 0;
int32_t host_next_stock_pres = 0;
int16_t host_next_forest = 0;
int16_t host_next_baseline_ready = 1;
int32_t host_next_drift = 0;
int32_t host_next_dc_min = 4000;
int32_t host_next_dc_max = 5000;
int32_t host_next_hr2 = 4500;
int32_t host_next_bcg_amp = 40;
int32_t host_next_dp_norm = 0;
uint32_t host_sample_count = 20000;
int host_stock_presence_get_val = 0;
int host_wifim_req_calls = 0;
int host_wifim_conn_calls = 0;
int host_wifim_release_calls = 0;
int host_wifim_deinit_calls = 0;
int host_led_calls = 0;
int host_last_led_code = -1;
int host_mic_calls = 0;
uint16_t host_mic_ret = 150;
void *host_last_fp = 0;

int host_db_get(uint16_t id, void *buf, uint16_t len);
int host_db_set(uint16_t id, const void *buf, uint16_t len);
int host_presence_step(void *ctx, int32_t press_mmhg100, void *r2, void *r3, void *fp);
int host_presence_get(void *aura_ctx);
int host_wifim_req(void);
int host_wifim_conn(void);
void host_wifim_release(void);
void host_wifim_deinit(void);
void host_led_set(int code);
uint16_t host_mic_block(int32_t *samples, int32_t count);
void *host_udp_new(void);
int host_udp_bind(void *pcb, const uint32_t *ip, uint16_t port);
void host_udp_recv(
    void *pcb,
    void (*cb)(void *arg, void *pcb, void *p, const uint32_t *addr, uint16_t port),
    void *arg
);
void host_udp_remove(void *pcb);
int host_udp_sendto(void *pcb, void *p, const uint32_t *dst_ip, uint16_t dst_port);
void *host_pbuf_alloc(uint16_t offset, uint16_t len, uint16_t type);
uint8_t host_pbuf_free(void *p);
uint8_t *host_pbuf_payload(void *p);
uint16_t host_pbuf_tot_len(void *p);
uint16_t host_pbuf_len(void *p);
uint32_t host_sys_now(void);
void host_sys_timeout(uint32_t msecs, void (*handler)(void *), void *arg);
int host_tcpip_try_callback(void (*fn)(void *), void *arg);

#include "v101_features.c"

yow_state_t host_yow_state;
uint8_t host_wifim_state = 0;
uint32_t host_session_ts = 0;
uint32_t host_rms_sum = 0;
uint32_t host_rms_cnt = 0;
yow_calib_nv_t host_nv_calib;
int host_nv_calib_valid = 0;
int host_db_set_calls = 0;
uint32_t host_now_ms = 10000;
typedef struct { void *next; uint8_t *payload; uint16_t tot_len; uint16_t len; uint8_t buf[256]; } host_pbuf_t;
static uint8_t host_dummy_pcb[32];
static void (*host_udp_recv_fn)(void *, void *, void *, const uint32_t *, uint16_t) = 0;
static void (*host_timer_fn)(void *) = 0;
static uint32_t host_timer_delay = 0;
static int host_timer_armed = 0;
static uint8_t host_tx_pkt[64];
static uint32_t host_tx_ip = 0;
static uint16_t host_tx_port = 0;
static int host_tx_count = 0;
static int host_pbuf_outstanding = 0;
static int host_tcpip_cb_count = 0;
static void (*host_pending_cb)(void *) = 0;

void host_reset_live(void) {
    host_nv_calib_valid = 0;
    memset(&host_nv_calib, 0, sizeof(host_nv_calib));
    host_db_set_calls = 0;
    host_now_ms = 10000;
    host_udp_recv_fn = 0;
    host_timer_fn = 0;
    host_timer_delay = 0;
    host_timer_armed = 0;
    memset(host_tx_pkt, 0, sizeof(host_tx_pkt));
    host_tx_ip = 0;
    host_tx_port = 0;
    host_tx_count = 0;
    host_pbuf_outstanding = 0;
    host_tcpip_cb_count = 0;
    host_pending_cb = 0;
}

void host_reset(void) {
    memset(&host_yow_state, 0, sizeof(host_yow_state));
    memset(host_ctx, 0, sizeof(host_ctx));
    host_db_sp = 1;
    host_db_rc = 0;
    host_next_ret = 0;
    host_next_stock_pres = 0;
    host_next_forest = 0;
    host_next_baseline_ready = 1;
    host_next_drift = 0;
    host_next_dc_min = 4000;
    host_next_dc_max = 5000;
    host_next_hr2 = 4500;
    host_next_bcg_amp = 40;
    host_next_dp_norm = 0;
    host_sample_count = 20000;
    host_stock_presence_get_val = 0;
    host_wifim_state = 0;
    host_session_ts = 12345;
    host_rms_sum = 0;
    host_rms_cnt = 0;
    host_wifim_req_calls = 0;
    host_wifim_conn_calls = 0;
    host_wifim_release_calls = 0;
    host_wifim_deinit_calls = 0;
    host_led_calls = 0;
    host_last_led_code = -1;
    host_mic_calls = 0;
    host_mic_ret = 150;
    host_last_fp = 0;
    host_reset_live();
}

uint8_t host_kl_item[34];
int host_kl_item_valid = 0;
int host_kl_set_calls = 0;
int host_kl_set_rc = 0;
int host_db_get(uint16_t id, void *buf, uint16_t len) {
    if (id == 0x79 && host_kl_item_valid && len == 34) {
        memcpy(buf, host_kl_item, 34);
        return 0;
    }
    if (id == 0x117 && len >= 1 && host_db_rc == 0) {
        *(uint8_t *)buf = host_db_sp;
        return 0;
    }
    if (id == YOW_CALIB_ITEM && host_nv_calib_valid && len >= sizeof(host_nv_calib)) {
        memcpy(buf, &host_nv_calib, sizeof(host_nv_calib));
        return 0;
    }
    return -1;
}

int host_db_set_fail = 0;        /* 1: the flash refuses the calibration record */
uint8_t host_db_set_entry = 0;   /* not 0: the network task changes the entry limit (x 100) during the write */
uint8_t host_db_set_dirty = 0;   /* nv_dirty as the live frame would have shown it during the write */
int host_db_set(uint16_t id, const void *buf, uint16_t len) {
    if (id == 0x79) {
        host_kl_set_calls++;
        if (host_kl_set_rc == 0 && len == 34) {
            memcpy(host_kl_item, buf, 34);
            host_kl_item_valid = 1;
        }
        return host_kl_set_rc;
    }
    if (id == YOW_CALIB_ITEM && len == sizeof(host_nv_calib)) {
        host_db_set_dirty = host_yow_state.nv_dirty;
        if (host_db_set_entry != 0) {
            host_yow_state.dp_enter_min = (uint16_t)(host_db_set_entry * 100u);
            host_yow_state.nv_dirty = 1;
            host_db_set_entry = 0;
        }
        if (host_db_set_fail != 0) return -1;
        memcpy(&host_nv_calib, buf, sizeof(host_nv_calib));
        host_nv_calib_valid = 1;
        host_db_set_calls++;
        return 0;
    }
    return -1;
}

void *host_udp_new(void) { return host_dummy_pcb; }
int host_udp_bind(void *pcb, const uint32_t *ip, uint16_t port) { (void)pcb; (void)ip; return port == YOW_LIVE_UDP_PORT ? 0 : -1; }
void host_udp_recv(void *pcb, void (*cb)(void *, void *, void *, const uint32_t *, uint16_t), void *arg) { (void)pcb; (void)arg; host_udp_recv_fn = cb; }
void host_udp_remove(void *pcb) { (void)pcb; }
int host_udp_sendto(void *pcb, void *p, const uint32_t *dst_ip, uint16_t dst_port) {
    (void)pcb;
    host_pbuf_t *hp = (host_pbuf_t *)p;
    if (hp && hp->len >= 64u) {
        memcpy(host_tx_pkt, hp->payload, 64u);
    }
    host_tx_ip = dst_ip ? *dst_ip : 0u;
    host_tx_port = dst_port;
    host_tx_count++;
    return 0;
}
void *host_pbuf_alloc(uint16_t offset, uint16_t len, uint16_t type) {
    (void)offset; (void)type;
    static host_pbuf_t pool[4];
    static int slot = 0;
    host_pbuf_t *hp = &pool[slot & 3];
    slot++;
    memset(hp, 0, sizeof(*hp));
    hp->payload = hp->buf;
    hp->tot_len = len;
    hp->len = len;
    host_pbuf_outstanding++;
    return hp;
}
uint8_t host_pbuf_free(void *p) { (void)p; host_pbuf_outstanding--; return 1; }
uint8_t *host_pbuf_payload(void *p) { return ((host_pbuf_t *)p)->payload; }
uint16_t host_pbuf_tot_len(void *p) { return ((host_pbuf_t *)p)->tot_len; }
uint16_t host_pbuf_len(void *p) { return ((host_pbuf_t *)p)->len; }
uint32_t host_sys_now(void) { return host_now_ms; }
void host_sys_timeout(uint32_t msecs, void (*handler)(void *), void *arg) {
    (void)arg;
    host_timer_delay = msecs;
    host_timer_fn = handler;
    host_timer_armed = 1;
}
int host_tcpip_try_callback(void (*fn)(void *), void *arg) {
    (void)arg;
    host_tcpip_cb_count++;
    host_pending_cb = fn;
    fn(arg);
    return 0;
}

int host_presence_step(void *ctx, int32_t press_mmhg100, void *r2, void *r3, void *fp) {
    (void)press_mmhg100;
    (void)r2;
    (void)r3;
    host_last_fp = fp;
    uint8_t *cb = (uint8_t *)ctx;
    *(int32_t *)cb = host_sample_count;
    *(int32_t *)(cb + 0x0c) = host_next_drift;
    *(int32_t *)(cb + 0x2b4) = host_next_dc_min;
    *(int32_t *)(cb + 0x2b8) = host_next_dc_max;
    *(uint32_t *)(cb + 0x2c0) = host_next_hr_peak;
    *(uint32_t *)(cb + 0x2e0) = host_next_movement;
    *(int32_t *)(cb + 0x2c8) = host_next_hr2;
    *(int32_t *)(cb + 0x2e8) = host_next_bcg_amp;
    *(int32_t *)(cb + 0x2f8) = host_next_dp_norm;
    *(int16_t *)(cb + 0x304) = host_next_baseline_ready;
    *(int16_t *)(cb + 0x306) = host_next_forest;
    *(int32_t *)(cb + 0x30c) = host_next_stock_pres;
    return host_next_ret;
}

int host_presence_get(void *aura_ctx) {
    (void)aura_ctx;
    return host_stock_presence_get_val;
}

int host_wifim_req(void) {
    host_wifim_req_calls++;
    host_wifim_state = 2;
    return 0;
}

int host_wifim_conn(void) {
    host_wifim_conn_calls++;
    host_wifim_state = 4;
    return 0;
}

void host_wifim_release(void) {
    host_wifim_release_calls++;
    if (host_wifim_state >= 3) {
        host_wifim_state = 2;
    }
}

void host_wifim_deinit(void) {
    host_wifim_deinit_calls++;
    host_wifim_state = 1;
}

void host_led_set(int code) {
    host_led_calls++;
    host_last_led_code = code;
}

uint16_t host_mic_block(int32_t *samples, int32_t count) {
    (void)samples;
    (void)count;
    host_mic_calls++;
    return host_mic_ret;
}

uint32_t host_asleep_proba = 0, host_wokeup_proba = 0, host_heap_free = 0, host_heap_min = 0;
uint8_t host_ev_log[8][24];
int host_ev_count = 0;
int host_sync_count = 0;
int host_log_count = 0;
void host_log_printf(const char *fmt, uint32_t a, uint32_t b) { (void)fmt; (void)a; (void)b; host_log_count++; }
uint32_t host_user_id(void) { return 0xA1B2C3D4u; }
void host_event_post(const void *ev) {
    if (host_ev_count < 8) memcpy(host_ev_log[host_ev_count], ev, 24);
    host_ev_count++;
}
uint32_t host_sync_tick(void) { return 0x77u; }
uint32_t host_epoch_now = 1700000000u;
uint32_t host_epoch(void) { return host_epoch_now; }
void host_sync_push(uint32_t a, uint32_t t, uint32_t c) {
    if (a == 5 && t == 0x77u && c == 0xFFFFFFFFu) host_sync_count++;
}
void sim_sleep_reset(uint8_t in_bed) {
    host_ev_count = 0; host_sync_count = 0; host_log_count = 0;
    v101_init_state_if_needed();
    host_yow_state.fast_in_bed = in_bed;
    host_yow_state.sleep_sent = 0;
}
void sim_sleep_hook(uint32_t awake, uint32_t ts) { yow_sleep_flag_hook("x", awake, ts); }
void sim_set_magic(uint32_t m) { host_yow_state.magic = m; }
void sim_set_in_bed(uint8_t v) { host_yow_state.fast_in_bed = v; }
int sim_ev_count(void) { return host_ev_count; }
int sim_sync_count(void) { return host_sync_count; }
int sim_log_count(void) { return host_log_count; }
uint8_t sim_sleep_sent(void) { return host_yow_state.sleep_sent; }
void sim_get_ev(int i, uint8_t *out) { memcpy(out, host_ev_log[i], 24); }

int sim_step(int32_t press_mmhg100, int is_tick, int16_t forest, int stock_pres) {
    host_next_ret = is_tick;
    host_next_forest = forest;
    host_next_stock_pres = stock_pres;
    yow_presence_hook(host_ctx, press_mmhg100, (void *)0x11, (void *)0x22, (void *)0x33);
    return yow_presence_get(0);
}

int32_t host_mic_samples[1200];
uint16_t sim_mic(uint32_t energy_add, uint16_t raw_amp) {
    host_rms_sum += energy_add;
    host_rms_cnt += 1;
    host_mic_ret = raw_amp;
    return yow_mic_block(host_mic_samples, 1200);
}
void sim_set_sample(int idx, int32_t v) { host_mic_samples[idx] = v; }
void sim_clear_samples(void) { memset(host_mic_samples, 0, sizeof(host_mic_samples)); }
uint32_t sim_peak_cur(void) { return host_yow_state.mic_peak_cur; }
uint32_t sim_peak_last(void) { return host_yow_state.mic_peak_last; }
void sim_seed_evidence(uint32_t a, uint32_t w, uint32_t hf, uint32_t hm) {
    host_asleep_proba = a; host_wokeup_proba = w; host_heap_free = hf; host_heap_min = hm;
}
int sim_event_body(const uint8_t *ev, char *buf, uint32_t len) { return yow_event_body(ev, buf, len); }

void sim_reset_mic_window(void) {
    host_rms_sum = 0;
    host_rms_cnt = 0;
}

int sim_wifim_req(uint32_t sync_flags) { return yow_wifim_request(sync_flags); }
int sim_wifim_conn(void) { return yow_wifim_connect(); }
int sim_wifim_cleanup(int rc) { return yow_wifim_cleanup(rc); }
void sim_ble_prestart(int code) { yow_ble_prestart(code); }
void sim_set_sensitive(uint8_t val) { host_db_sp = val; host_db_rc = 0; }
void sim_set_vitals(int32_t hr2, int32_t bcg_amp) { host_next_hr2 = hr2; host_next_bcg_amp = bcg_amp; }
void sim_set_dp_norm(int32_t dp_norm) { host_next_dp_norm = dp_norm; }
void sim_set_signals(uint32_t hr_peak, uint32_t movement) { host_next_hr_peak = hr_peak; host_next_movement = movement; }
void sim_set_pump(uint8_t state) { host_pump_state = state; }
void sim_set_clock(uint32_t now, uint32_t run_start) { host_epoch_now = now; host_pump_start = run_start; }
#ifdef YOW_V125
void sim_set_partner_rule(uint8_t ratio, uint8_t weight, uint16_t entry) {
    host_yow_state.cal_enabled = 1;
    host_yow_state.cal_ratio = ratio;
    host_yow_state.cal_weight = weight;
    host_yow_state.dp_enter_min = entry;
}
uint16_t sim_get_limits(void) { return v125_limits(&host_yow_state); }
void sim_set_cal_enabled(uint8_t on) { host_yow_state.cal_enabled = on; }
void sim_db_write(int fail, uint8_t entry) { host_db_set_fail = fail; host_db_set_entry = entry; }
uint8_t sim_dirty_during_write(void) { return host_db_set_dirty; }
uint8_t sim_nv_dirty(void) { return host_yow_state.nv_dirty; }
uint16_t sim_stored_entry(void) { return host_nv_calib.dp_enter_min; }
#endif
void sim_set_dc_range(int32_t drift, int32_t dc_min, int32_t dc_max) {
    host_next_drift = drift;
    host_next_dc_min = dc_min;
    host_next_dc_max = dc_max;
}
void sim_set_sample_count(uint32_t cnt) { host_sample_count = cnt; }
void sim_set_pending_cmd(uint8_t cmd) { host_yow_state.pending_cmd = cmd; }
uint8_t sim_get_pending_cmd(void) { return host_yow_state.pending_cmd; }
void sim_set_wifim_state(uint8_t st) { host_wifim_state = st; }
uint8_t sim_get_wifim_state(void) { return host_wifim_state; }
uint32_t sim_get_session_ts(void) { return host_session_ts; }
uint32_t sim_get_rms_sum(void) { return host_rms_sum; }
uint32_t sim_get_rms_cnt(void) { return host_rms_cnt; }
int sim_get_req_calls(void) { return host_wifim_req_calls; }
int sim_get_conn_calls(void) { return host_wifim_conn_calls; }
int sim_get_rel_calls(void) { return host_wifim_release_calls; }
int sim_get_deinit_calls(void) { return host_wifim_deinit_calls; }
int sim_get_led_calls(void) { return host_led_calls; }
int sim_get_mic_calls(void) { return host_mic_calls; }
uint8_t sim_get_used_standby(void) { return host_yow_state.used_standby; }
uint8_t sim_get_empty_ticks(void) { return host_yow_state.empty_ticks; }
uint8_t sim_get_dead_ticks(void) { return host_yow_state.dead_ticks; }
#ifdef YOW_PRESENCE_V111
uint16_t sim_get_stay_ref(void) { return host_yow_state.stay_ref; }
uint16_t sim_get_stay_lie(void) { return host_yow_state.stay_lie; }
uint16_t sim_get_idle_ref(void) { return host_yow_state.idle_ref; }
uint16_t sim_get_partial(void) { return (uint16_t)((host_yow_state.partial_hi << 8) | host_yow_state.partial_cnt); }
#endif
#ifdef YOW_V130
void sim_side(void) { (void)yow_presence_get(0); } /* the mat asks 5 times a second, sim_step once a tick */
void sim_answer(void) { yow_v130_answer(); } /* what yow_clip_cmd does with "beside" */
uint8_t sim_get_side(void) { return host_yow_state.side_light; }
#endif
uint32_t sim_get_saved_sync_flags(void) { return yow_get_saved_sync_flags(); }
void sim_reset_keep_nv(void) {
    v101_init_state_if_needed();
    memset(&host_yow_state, 0, sizeof(host_yow_state));
    v101_init_state_if_needed();
    memset(host_ctx, 0, sizeof(host_ctx));
    host_wifim_state = 4;
    host_timer_armed = 0;
    host_tx_count = 0;
    host_db_set_calls = 0;
}
uint64_t sim_siphash24(const uint8_t *key, const uint8_t *msg, uint32_t len) { return v104_siphash24(key, msg, len); }
void sim_set_pending_key(const uint8_t *key) {
    memcpy(host_yow_state.pending_key, key, 16);
    host_yow_state.pending_key_dirty = 1;
}
void sim_set_fallback_target(uint32_t ip, uint16_t port) { host_yow_state.fallback_dst_ip = ip; host_yow_state.fallback_dst_port = port; }
void sim_set_now_ms(uint32_t now_ms) { host_now_ms = now_ms; }
void sim_udp_inject(const uint8_t *pkt, uint16_t len, uint32_t src_ip, uint16_t src_port) {
    host_pbuf_t *hp = (host_pbuf_t *)host_pbuf_alloc(0, len, 0);
    memcpy(hp->payload, pkt, len);
    v104_udp_init_cb(0);
    v104_udp_recv_cb(0, host_dummy_pcb, hp, &src_ip, src_port);
}
int sim_fire_timer(void) {
    if (!host_timer_armed || !host_timer_fn) return 0;
    host_timer_armed = 0;
    host_timer_fn(0);
    return 1;
}
int sim_get_tx_count(void) { return host_tx_count; }
void sim_get_tx_pkt(uint8_t *out) { memcpy(out, host_tx_pkt, 64); }
int sim_get_timer_armed(void) { return host_timer_armed; }
uint32_t sim_get_timer_delay(void) { return host_timer_delay; }
int sim_get_pbuf_outstanding(void) { return host_pbuf_outstanding; }
int sim_get_db_set_calls(void) { return host_db_set_calls; }
uint16_t sim_get_dp_enter_min(void) { return host_yow_state.dp_enter_min; }
uint8_t sim_get_cal_enabled(void) { return host_yow_state.cal_enabled; }
uint8_t sim_get_live_active(void) { return host_yow_state.live_active; }
uint32_t sim_get_cal_empty_p_dc(void) { return (uint32_t)host_yow_state.cal_empty_p_dc; }
void sim_flush_nv(void) { v104_nv_flush_if_dirty(); }
#ifdef YOW_V112
void sim_set_epoch(uint32_t t) { host_epoch_now = t; }
void sim_set_live_key(const uint8_t *key) { memcpy(host_yow_state.live_key, key, 16); host_yow_state.has_live_key = 1; }
void sim_v112_header(const char *s, uint32_t len) { yow_v112_header((const uint8_t *)s, len); }
void sim_v112_apply(void) { yow_v112_apply(); }
void sim_v112_wake(void) { yow_v112_wake(); }
uint8_t sim_rk_dirty(void) { return host_yow_state.rk_dirty; }
uint8_t sim_rk_rep(void) { return host_yow_state.rk_rep; }
uint32_t sim_rk_ts(void) { return host_yow_state.rk_ts; }
void sim_rk_key(uint8_t *out) { memcpy(out, host_yow_state.rk_key, 16); }
void sim_kl_reset(int valid, const char *cur, int set_rc) {
    host_kl_item_valid = valid;
    host_kl_set_calls = 0;
    host_kl_set_rc = set_rc;
    memset(host_kl_item, 0, sizeof(host_kl_item));
    if (valid) memcpy(host_kl_item, cur, 32);
}
int sim_kl_set_calls(void) { return host_kl_set_calls; }
void sim_kl_item(uint8_t *out) { memcpy(out, host_kl_item, 34); }
#endif
void sim_apply_pending_key(void) { v104_apply_pending_key(); }
"""


def compile_host_sim(defines=()):
    """Compile v101_features.c + host harness into a temporary shared object (defines: extra -D flags)."""
    td = tempfile.mkdtemp(prefix="v101-host-")
    c_path = Path(td) / "harness.c"
    so_path = Path(td) / "libv101sim.so"
    c_path.write_text(HOST_HARNESS_C)
    zig_bin = (
        os.environ.get("ZIG_BIN")
        or shutil.which("zig")
        or (str(Path.home() / ".local" / "bin" / "zig") if (Path.home() / ".local" / "bin" / "zig").is_file() else "zig")
    )
    subprocess.run(
        [
            zig_bin,
            "cc",
            "-DHOST_TEST",
            *defines,
            "-shared",
            "-fPIC",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{HERE}",
            str(c_path),
            "-o",
            str(so_path),
        ],
        check=True,
        capture_output=True,
    )
    lib = ctypes.CDLL(str(so_path))
    lib.sim_step.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.c_int16, ctypes.c_int]
    lib.sim_step.restype = ctypes.c_int
    lib.sim_mic.argtypes = [ctypes.c_uint32, ctypes.c_uint16]
    lib.sim_mic.restype = ctypes.c_uint16
    lib.sim_wifim_req.argtypes = [ctypes.c_uint32]
    lib.sim_wifim_req.restype = ctypes.c_int
    lib.sim_wifim_conn.restype = ctypes.c_int
    lib.sim_wifim_cleanup.argtypes = [ctypes.c_int]
    lib.sim_wifim_cleanup.restype = ctypes.c_int
    lib.sim_ble_prestart.argtypes = [ctypes.c_int]
    lib.sim_set_sample.argtypes = [ctypes.c_int, ctypes.c_int32]
    lib.sim_peak_cur.restype = ctypes.c_uint32
    lib.sim_peak_last.restype = ctypes.c_uint32
    lib.sim_seed_evidence.argtypes = [ctypes.c_uint32] * 4
    lib.sim_event_body.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
    lib.sim_event_body.restype = ctypes.c_int
    lib.sim_sleep_reset.argtypes = [ctypes.c_uint8]
    lib.sim_sleep_hook.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.sim_set_magic.argtypes = [ctypes.c_uint32]
    lib.sim_set_in_bed.argtypes = [ctypes.c_uint8]
    lib.sim_ev_count.restype = ctypes.c_int
    lib.sim_sync_count.restype = ctypes.c_int
    lib.sim_log_count.restype = ctypes.c_int
    lib.sim_sleep_sent.restype = ctypes.c_uint8
    lib.sim_get_ev.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint8)]
    lib.sim_set_sensitive.argtypes = [ctypes.c_uint8]
    lib.sim_set_vitals.argtypes = [ctypes.c_int32, ctypes.c_int32]
    lib.sim_set_dp_norm.argtypes = [ctypes.c_int32]
    lib.sim_set_signals.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.sim_set_pump.argtypes = [ctypes.c_uint8]
    lib.sim_set_clock.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    if "-DYOW_V125" in defines:
        lib.sim_set_partner_rule.argtypes = [ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint16]
        lib.sim_get_limits.restype = ctypes.c_uint16
        lib.sim_set_cal_enabled.argtypes = [ctypes.c_uint8]
        lib.sim_db_write.argtypes = [ctypes.c_int, ctypes.c_uint8]
        lib.sim_dirty_during_write.restype = ctypes.c_uint8
        lib.sim_nv_dirty.restype = ctypes.c_uint8
        lib.sim_stored_entry.restype = ctypes.c_uint16
    lib.sim_set_dc_range.argtypes = [ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
    lib.sim_set_sample_count.argtypes = [ctypes.c_uint32]
    lib.sim_set_pending_cmd.argtypes = [ctypes.c_uint8]
    lib.sim_get_pending_cmd.restype = ctypes.c_uint8
    lib.sim_set_wifim_state.argtypes = [ctypes.c_uint8]
    lib.sim_get_wifim_state.restype = ctypes.c_uint8
    lib.sim_get_session_ts.restype = ctypes.c_uint32
    lib.sim_get_rms_sum.restype = ctypes.c_uint32
    lib.sim_get_rms_cnt.restype = ctypes.c_uint32
    lib.sim_get_req_calls.restype = ctypes.c_int
    lib.sim_get_conn_calls.restype = ctypes.c_int
    lib.sim_get_rel_calls.restype = ctypes.c_int
    lib.sim_get_deinit_calls.restype = ctypes.c_int
    lib.sim_get_led_calls.restype = ctypes.c_int
    lib.sim_get_mic_calls.restype = ctypes.c_int
    lib.sim_get_used_standby.restype = ctypes.c_uint8
    lib.sim_get_empty_ticks.restype = ctypes.c_uint8
    lib.sim_get_dead_ticks.restype = ctypes.c_uint8
    if "-DYOW_PRESENCE_V111" in defines:
        for name in ("stay_ref", "stay_lie", "idle_ref", "partial"):
            getattr(lib, f"sim_get_{name}").restype = ctypes.c_uint16
    if "-DYOW_V130" in defines:
        lib.sim_get_side.restype = ctypes.c_uint8
    lib.sim_get_saved_sync_flags.restype = ctypes.c_uint32
    lib.sim_siphash24.argtypes = [ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint32]
    lib.sim_siphash24.restype = ctypes.c_uint64
    lib.sim_set_pending_key.argtypes = [ctypes.POINTER(ctypes.c_uint8)]
    lib.sim_set_fallback_target.argtypes = [ctypes.c_uint32, ctypes.c_uint16]
    lib.sim_set_now_ms.argtypes = [ctypes.c_uint32]
    lib.sim_udp_inject.argtypes = [ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint16]
    lib.sim_fire_timer.restype = ctypes.c_int
    lib.sim_get_tx_count.restype = ctypes.c_int
    lib.sim_get_tx_pkt.argtypes = [ctypes.POINTER(ctypes.c_uint8)]
    lib.sim_get_timer_armed.restype = ctypes.c_int
    lib.sim_get_timer_delay.restype = ctypes.c_uint32
    lib.sim_get_pbuf_outstanding.restype = ctypes.c_int
    lib.sim_get_db_set_calls.restype = ctypes.c_int
    lib.sim_get_dp_enter_min.restype = ctypes.c_uint16
    lib.sim_get_cal_enabled.restype = ctypes.c_uint8
    lib.sim_get_live_active.restype = ctypes.c_uint8
    lib.sim_get_cal_empty_p_dc.restype = ctypes.c_uint32
    return td, lib


class AppMachine:
    """Minimal ARM Cortex-M4 Thumb Unicorn runner for built wsm02_yow_101.bin."""

    def __init__(self, image):
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        self.uc.mem_map(0, 0x110000)
        self.uc.mem_map(0x1FFF0000, 0x20000)
        self.uc.mem_write(C.APP_VA, image[C.APP_FILE : C.APP_FILE + APP_EMU_SIZE])
        self.stubs = {}
        self.stop_addrs = {STOP}
        self.track_sp = False
        self.min_sp = None
        self.hook = self.uc.hook_add(UC_HOOK_CODE, self._dispatch_hook)
        # v107: the recorder reads db items in the minute hook; default "not found" keeps it off.
        self.stub_return(0x5308E, lambda uc: 1)

    def _dispatch_hook(self, uc, address, _size, _user):
        if self.track_sp:
            sp = uc.reg_read(UC_ARM_REG_SP)
            if self.min_sp is None or sp < self.min_sp:
                self.min_sp = sp
        if address in self.stop_addrs:
            uc.emu_stop()
            return
        fn = self.stubs.get(address)
        if fn is not None:
            fn(uc)

    def stub_return(self, addr, fn):
        """Intercept a stock Thumb routine at entry and simulate bx lr."""
        def _wrap(uc):
            ret = fn(uc)
            if ret is not None:
                uc.reg_write(UC_ARM_REG_R0, ret & 0xFFFFFFFF)
            lr = uc.reg_read(UC_ARM_REG_LR)
            uc.reg_write(UC_ARM_REG_PC, lr | 1)
        self.stubs[addr & ~1] = _wrap

    def call_at_hook(self, bl_site_va, max_steps=100000):
        """Start execution directly at a patched BL site and stop at next instruction."""
        self.stop_addrs = {STOP, bl_site_va + 4}
        self.uc.reg_write(UC_ARM_REG_PC, bl_site_va | 1)
        self.uc.emu_start(bl_site_va | 1, bl_site_va + 4, count=max_steps)


class TestWsm02V101(unittest.TestCase):
    VARIANT = "v106"
    BODY_TAIL = ""  # extra keys an image variant appends to the asleep/awake body (v108: idle heap)

    @property
    def MAGIC(self):
        """State magic of this image variant (112 has its own, see yow_state.h)."""
        if self.VARIANT in C.V119:
            return 0x39313159
        if self.VARIANT in C.V115:
            return 0x35313159
        return 0x32313159 if self.VARIANT in C.V112 else 0x31303159

    @classmethod
    def setUpClass(cls):
        cls.stock = read_pinned(STOCK_PATH) if STOCK_PATH.is_file() else None
        if cls.stock is not None:
            cls.image, cls.meta = build(cls.stock, cls.VARIANT)
        else:
            cls.image, cls.meta = None, None
        cls.sim_dir, cls.sim = compile_host_sim()

    @classmethod
    def tearDownClass(cls):
        for p in Path(cls.sim_dir).iterdir():
            p.unlink(missing_ok=True)
        Path(cls.sim_dir).rmdir()

    def test_01_container_memory_map_and_recipe(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        parts = validate_container(self.image)
        self.assertEqual(struct.unpack_from("<I", self.image, 8)[0], C.VERSIONS[self.VARIANT])
        self.assertEqual(parts[0][4], C.VERSIONS[self.VARIANT])
        self.assertLess(self.meta["extensionUsedBeforeTail"], C.EXTRA - 4)
        self.assertEqual(
            self.image[C.app_offset(0x1A5F4) : C.app_offset(0x1A5F4) + 4],
            bytes.fromhex("4ff6ff73"),
        )

        ebss = struct.unpack_from("<I", self.image, C.app_offset(C.YOW_EBSS_PTR_VA))[0]
        heap_start, heap_size = struct.unpack_from("<II", self.image, C.app_offset(C.YOW_HEAP_DESC_VA))
        dump1 = struct.unpack_from("<I", self.image, C.app_offset(C.YOW_DUMP_LOW1_VA))[0]
        dump2 = struct.unpack_from("<I", self.image, C.app_offset(C.YOW_DUMP_LOW2_VA))[0]
        reserve = C.YOW_STATE_RESERVE
        if self.VARIANT in C.V112:
            reserve = C.STATE_RESERVE_V130 if self.VARIANT in C.V130 else C.STATE_RESERVE_V119 if self.VARIANT in C.V119 else C.STATE_RESERVE_V115 if self.VARIANT in C.V115 else C.STATE_RESERVE_V112
        slot_end = C.YOW_STATE_ADDR + reserve
        self.assertEqual(ebss, slot_end - 4)
        self.assertEqual(heap_start, slot_end)
        self.assertEqual(heap_start + heap_size, 0x20000000)
        self.assertEqual(dump1, heap_start)
        self.assertEqual(dump2, heap_start)

        recipe = make_recipe(self.stock, self.image, C.VERSIONS[self.VARIANT])
        rebuilt = bytearray(
            self.stock[: recipe["expansionAt"]]
            + bytes(recipe["expansionSize"])
            + self.stock[recipe["expansionAt"] :]
        )
        for cp in recipe["sourceCopies"]:
            s, d, n = cp["sourceOffset"], cp["offset"], cp["length"]
            rebuilt[d : d + n] = self.stock[s : s + n]
        for w in recipe["writes"]:
            o, n = w["offset"], w["length"]
            self.assertEqual(hashlib.sha256(rebuilt[o : o + n]).hexdigest(), w["beforeSha256"])
            rebuilt[o : o + n] = bytes.fromhex(w["hex"])
        self.assertEqual(bytes(rebuilt), self.image)

    def _enter_human(self, press=4700, hr2=3000, bcg_amp=250, p_forest=720, stock_pres=0):
        self.sim.sim_set_vitals(hr2, bcg_amp)
        for idx in range(1, 501):
            is_tick = 1 if idx in (250, 500) else 0
            st = self.sim.sim_step(press, is_tick, p_forest if is_tick else 0, stock_pres)
            if idx < 500:
                self.assertEqual(st, 0, f"entered early at sample {idx}")
            else:
                self.assertEqual(st, 1, "human entry failed at sample 500")

    def test_02_sim_fast_enter_and_noise_rejection(self):
        # 1. Heavy inanimate object (+1000, p_forest=3, bcg_amp=40, hr2=4500) held for 1000 samples stays 0
        self.sim.host_reset()
        self.sim.sim_set_vitals(4500, 40)
        for idx in range(1, 1001):
            is_tick = 1 if (idx % 250 == 0) else 0
            self.assertEqual(self.sim.sim_step(5000, is_tick, 3 if is_tick else 0, 0), 0)

        # 2. Cat walking across (+400 brief) and cat curled up (+400, p_forest=2, bcg_amp=90, hr2=4500) stay 0
        self.sim.host_reset()
        self.sim.sim_set_vitals(4500, 90)
        for idx in range(1, 151):
            self.assertEqual(self.sim.sim_step(4400, 0, 0, 0), 0)
        for idx in range(1, 1001):
            is_tick = 1 if (idx % 250 == 0) else 0
            self.assertEqual(self.sim.sim_step(4400, is_tick, 2 if is_tick else 0, 0), 0)

        # 3. Intermittent kneeling / changing sheets (+600 for 2.0s + 1 high tick, 10-sample lift-off, +600 again)
        self.sim.host_reset()
        self.sim.sim_set_vitals(3500, 250)
        for idx in range(1, 251):
            is_tick = 1 if idx == 250 else 0
            self.assertEqual(self.sim.sim_step(4600, is_tick, 700 if is_tick else 0, 0), 0)
        for _ in range(10):
            self.assertEqual(self.sim.sim_step(4050, 0, 0, 0), 0)
        for idx in range(1, 251):
            is_tick = 1 if idx == 250 else 0
            self.assertEqual(self.sim.sim_step(4600, is_tick, 700 if is_tick else 0, 0), 0)

        # 4. Slammed heavy suitcase (+1000, hr2=4500, bcg_amp decaying 250->215->185->158->135) blocked by free_decay
        self.sim.host_reset()
        decay_trace = [(250, 694), (215, 694), (185, 694), (158, 694), (135, 3)]
        for bcg, pf in decay_trace:
            self.sim.sim_set_vitals(4500, bcg)
            for idx in range(1, 251):
                is_tick = 1 if idx == 250 else 0
                self.assertEqual(self.sim.sim_step(5000, is_tick, pf if is_tick else 0, 0), 0)

        # 5. Real human lying down (Sensitive ON): 0 at 2.0s (tick 1), 1 at 4.0s (tick 2)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4450, hr2=3500, bcg_amp=250, p_forest=720)

        # 6. Thick-mattress subtle-pressure fallback (+150 < 300, hr2=2000, bcg_amp=90, p_forest=950 -> tick 3 = 6.0s)
        self.sim.host_reset()
        self.sim.sim_set_vitals(2000, 90)
        for idx in range(1, 751):
            is_tick = 1 if (idx % 250 == 0) else 0
            st = self.sim.sim_step(4150, is_tick, 950 if is_tick else 0, 0)
            self.assertEqual(st, 1 if idx >= 750 else 0, f"fallback mismatch at sample {idx}")

        # 7. Sensitive OFF rejects +350 / p_forest=600 and enters on +450 / p_forest=700 at tick 2 (4.0s)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(0)
        self.sim.sim_set_vitals(3500, 250)
        for idx in range(1, 501):
            is_tick = 1 if idx in (250, 500) else 0
            self.assertEqual(self.sim.sim_step(4350, is_tick, 600 if is_tick else 0, 0), 0)
        self._enter_human(press=4450, hr2=3500, bcg_amp=250, p_forest=700)

        # 8. 90s boot-warmup guard: first 11249 samples reject entry even with high pressure + ML
        self.sim.host_reset()
        self.sim.sim_set_sample_count(1000)
        self.sim.sim_set_vitals(0, 250)
        for idx in range(1, 501):
            is_tick = 1 if idx in (250, 500) else 0
            self.assertEqual(self.sim.sim_step(4700, is_tick, 950 if is_tick else 0, 1), 0)
        self.sim.sim_set_sample_count(11250)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)

    def test_03_sim_conservative_anti_roll_exit_and_standing_guard(self):
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)

        # First 78s after fast enter while stock stock_pres==0 still stays 1 unless empty>=20 ticks
        for _ in range(10):
            self.assertEqual(self.sim.sim_step(4600, 1, 800, 0), 1)

        # 16s of empty bed followed by a roll back onto mat resets empty_ticks to 0
        for _ in range(8):
            self.assertEqual(self.sim.sim_step(4020, 1, 0, 0), 1)
        self.assertEqual(self.sim.sim_get_empty_ticks(), 8)
        self.assertEqual(self.sim.sim_step(4300, 1, 600, 0), 1)
        self.assertEqual(self.sim.sim_get_empty_ticks(), 0)

        # Sitting upright (p_forest=300, live bcg_amp=250) does not advance empty_ticks or dead_ticks
        self.sim.sim_set_vitals(3000, 250)
        for _ in range(25):
            self.assertEqual(self.sim.sim_step(4100, 1, 300, 0), 1)
        self.assertEqual(self.sim.sim_get_empty_ticks(), 0)
        self.assertEqual(self.sim.sim_get_dead_ticks(), 0)

        # Continuous empty (Sensitive ON -> 12 ticks = 24s)
        self.sim.sim_set_dp_norm(0)
        for idx in range(11):
            self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 1, f"exited early at tick {idx}")
        self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 0)

        # Conservative Sensitive OFF -> 18 ticks = 36s
        self.sim.host_reset()
        self.sim.sim_set_sensitive(0)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        for idx in range(17):
            self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 1, f"exited early off at tick {idx}")
        self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 0)

        # Static inanimate weight left on bed (+500, p_forest=10):
        # Case A: stock_seen_in_bed == 1 -> clears at 16 ticks (32s, Sensitive ON) instead of sticking forever
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        self.assertEqual(self.sim.sim_step(4700, 1, 750, 1), 1)
        for idx in range(15):
            self.assertEqual(self.sim.sim_step(4500, 1, 10, 1), 1, f"cleared early at tick {idx}")
            self.assertEqual(self.sim.sim_get_empty_ticks(), 0)
            self.assertEqual(self.sim.sim_get_dead_ticks(), idx + 1)
        self.assertEqual(self.sim.sim_step(4500, 1, 10, 1), 0)

        # Case B: stock_seen_in_bed == 0 -> rolls back cleanly at 12 ticks (24s)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        for idx in range(11):
            self.assertEqual(self.sim.sim_step(4500, 1, 10, 0), 1, f"rolled back early at tick {idx}")
            self.assertEqual(self.sim.sim_get_dead_ticks(), idx + 1)
        self.assertEqual(self.sim.sim_step(4500, 1, 10, 0), 0)

        # Case C: Exact exit-bounce regression test:
        # Human enters, stock catches up (stock_pres 0->1), human exits while stock_pres stays 1,
        # empties for 12 ticks -> fast_in_bed becomes 0 on tick 12, THEN stock_pres=1 continues decaying -> MUST stay 0!
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        self.assertEqual(self.sim.sim_step(4700, 1, 800, 1), 1)
        for idx in range(11):
            self.assertEqual(self.sim.sim_step(4000, 1, 0, 1), 1, f"bounce test exited early at {idx}")
        self.assertEqual(self.sim.sim_step(4000, 1, 0, 1), 0)
        for idx in range(1, 251):
            is_tick = 1 if (idx % 50 == 0) else 0
            self.assertEqual(self.sim.sim_step(4000, is_tick, 0, 1), 0, f"bounced back on sample {idx}")
        self.assertEqual(self.sim.sim_step(4000, 1, 0, 0), 0)

        # Case D (v103): Post-exit RF tail in low-weight Branch 2b (p_forest=362, delta_p=150, dp_norm=150,
        # bcg_amp decaying 10%/tick from 500) exits cleanly at tick 12 (24s) instead of stalling for stock hr2 EMA!
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=2200, bcg_amp=500, p_forest=800)
        self.sim.sim_set_dp_norm(150)
        bcg = 500
        for idx in range(11):
            bcg = int(bcg * 0.90)
            self.sim.sim_set_vitals(2200, bcg)
            self.assertEqual(self.sim.sim_step(4150, 1, 362, 0), 1, f"RF tail exited early at tick {idx}")
        bcg = int(bcg * 0.90)
        self.sim.sim_set_vitals(2200, bcg)
        self.assertEqual(self.sim.sim_step(4150, 1, 362, 0), 0)

        # Case E (v103): Slow latex rebound crossing delta_p=200 (6 dead ticks then 6 empty ticks) exits at tick 12
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        self.sim.sim_set_vitals(4200, 60)
        for idx in range(6):
            self.assertEqual(self.sim.sim_step(4215, 1, 10, 0), 1, f"rebound early at dead tick {idx}")
        for idx in range(5):
            self.assertEqual(self.sim.sim_step(4150, 1, 10, 0), 1, f"rebound early at empty tick {idx}")
        self.assertEqual(self.sim.sim_step(4150, 1, 10, 0), 0)

        # Case F (v103): Deep still sleeper (p_forest=1021), rolled-to-edge (dp_norm=350, p_forest=789),
        # and weak-BCG thick-latex sleeper (delta_p=250, p_forest=250) stay in_bed=1 indefinitely
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=4700, hr2=2200, bcg_amp=180, p_forest=1021)
        self.sim.sim_set_dp_norm(1024)
        for _ in range(40):
            self.assertEqual(self.sim.sim_step(5024, 1, 1021, 1), 1)
        self.sim.sim_set_vitals(2200, 200)
        self.sim.sim_set_dp_norm(350)
        for _ in range(40):
            self.assertEqual(self.sim.sim_step(4350, 1, 789, 1), 1)
        self.sim.sim_set_vitals(2500, 120)
        self.sim.sim_set_dp_norm(250)
        for _ in range(40):
            self.assertEqual(self.sim.sim_step(4250, 1, 250, 0), 1)

        # Case G (v103): Partner-crosstalk entry rejection, Branch 2a crosstalk exit, and bedrest guard
        # G1: Single sleeper alone in bed (drift=40, dc_min=5340, dc_max=6600, press=5420 -> delta_p=+40, dp_norm=30, p_forest=722)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self.sim.sim_set_dc_range(40, 5340, 6600)
        self.sim.sim_set_dp_norm(30)
        self.sim.sim_set_vitals(3000, 250)
        for idx in range(30):
            self.assertEqual(self.sim.sim_step(5420, 1, 722, 0), 0, f"G1 false entry at tick {idx}")

        # G2: Human enters (press=6540 -> delta_p=+1160), exits to crosstalk (press=5450 -> delta_p=+70,
        # dp_norm=55, steady p_forest=722) -> exits cleanly on tick 12 and stays 0 for 30 more ticks
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self.sim.sim_set_dc_range(40, 5340, 6600)
        self.sim.sim_set_dp_norm(800)
        self._enter_human(press=6540, hr2=3000, bcg_amp=250, p_forest=850)
        self.sim.sim_set_dp_norm(55)
        self.sim.sim_set_vitals(3000, 250)
        for idx in range(11):
            self.assertEqual(self.sim.sim_step(5450, 1, 722, 0), 1, f"G2 exited early at tick {idx}")
        self.assertEqual(self.sim.sim_step(5450, 1, 722, 0), 0)
        for idx in range(30):
            self.assertEqual(self.sim.sim_step(5450, 1, 722, 0), 0, f"G2 bounced back at tick {idx}")

        # G3: 24h bedrest / booted-in-bed guard (dc_span=50 < 300, delta_p=+20, dp_norm=0, p_forest=600 -> stays 1)
        self.sim.host_reset()
        self.sim.sim_set_sensitive(1)
        self._enter_human(press=6500, hr2=3000, bcg_amp=250, p_forest=850)
        self.sim.sim_set_dc_range(0, 6400, 6450)
        self.sim.sim_set_dp_norm(0)
        for idx in range(30):
            self.assertEqual(self.sim.sim_step(6420, 1, 600, 1), 1, f"G3 exited during bedrest at tick {idx}")

    def test_04_sim_wifi_standby_and_mic_blanking(self):
        # Out of bed (fast_in_bed=0): stays in WIFIM_STATE=4 across syncs
        self.sim.host_reset()
        self.sim.sim_set_wifim_state(4)
        self.assertEqual(self.sim.sim_wifim_req(0x1D), 0)
        self.assertEqual(self.sim.sim_get_used_standby(), 1)
        self.assertEqual(self.sim.sim_get_req_calls(), 0)
        self.assertEqual(self.sim.sim_wifim_conn(), 0)
        self.assertEqual(self.sim.sim_get_conn_calls(), 0)
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 0)
        self.assertEqual(self.sim.sim_get_rel_calls(), 0)
        self.assertEqual(self.sim.sim_get_deinit_calls(), 0)

        # If standby sync fails (rc != 0), tears down, resets session_ts, and requests 1 cold retry
        self.assertEqual(self.sim.sim_wifim_req(0x1A), 0)
        self.assertEqual(self.sim.sim_wifim_cleanup(10), 1)
        self.assertEqual(self.sim.sim_get_rel_calls(), 1)
        self.assertEqual(self.sim.sim_get_deinit_calls(), 1)
        self.assertEqual(self.sim.sim_get_session_ts(), 0)
        self.assertEqual(self.sim.sim_get_saved_sync_flags(), 0x1A)

        # In bed (fast_in_bed=1): tears down Wi-Fi after sync and blanks mic during burst + tail
        self.sim.host_reset()
        self.sim.sim_set_wifim_state(1)
        self.assertEqual(self.sim.sim_mic(100, 120), 120)
        self.assertEqual(self.sim.sim_mic(100, 120), 120)
        self.assertEqual(self.sim.sim_get_rms_sum(), 200)
        self.assertEqual(self.sim.sim_get_rms_cnt(), 2)

        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        self.sim.sim_set_wifim_state(4)
        self.assertEqual(self.sim.sim_mic(50000, 28000), 120)
        self.assertEqual(self.sim.sim_get_rms_sum(), 200)
        self.assertEqual(self.sim.sim_get_rms_cnt(), 2)
        self.assertEqual(self.sim.sim_get_mic_calls(), 2)

        # Minute rollover during wifi_busy must stay zeroed and safe
        self.sim.sim_reset_mic_window()
        self.assertEqual(self.sim.sim_mic(50000, 29000), 120)
        self.assertEqual(self.sim.sim_get_rms_sum(), 0)
        self.assertEqual(self.sim.sim_get_rms_cnt(), 1)

        # Cleanup when fast_in_bed=1 powers Wi-Fi down cleanly
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 0)
        self.assertEqual(self.sim.sim_get_wifim_state(), 1)

        # BLE prestart tears down Wi-Fi if active
        self.sim.sim_set_wifim_state(4)
        self.sim.sim_ble_prestart(4)
        self.assertEqual(self.sim.sim_get_wifim_state(), 1)
        self.assertEqual(self.sim.sim_get_led_calls(), 1)

        # Remote commands pending_cmd=1 (reboot -> rc=2) and 2 (ble -> rc=3) tear down Wi-Fi & clear cmd
        self.sim.host_reset()
        self.sim.sim_set_wifim_state(4)
        self.assertEqual(self.sim.sim_wifim_req(0x1D), 0)
        self.sim.sim_set_pending_cmd(1)
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 2)
        self.assertEqual(self.sim.sim_get_pending_cmd(), 0)
        self.assertEqual(self.sim.sim_get_wifim_state(), 1)

        self.sim.sim_set_wifim_state(4)
        self.assertEqual(self.sim.sim_wifim_req(0x1D), 0)
        self.sim.sim_set_pending_cmd(2)
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 3)
        self.assertEqual(self.sim.sim_get_pending_cmd(), 0)
        self.assertEqual(self.sim.sim_get_wifim_state(), 1)

    def test_05_arm_unicorn_hooks_and_abi(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        # 1. Verify highfreqsync returns 120s (0x78) in ARM Unicorn when DB key 0x18e == 1
        am = AppMachine(self.image)
        am.stub_return(
            0x5308E,
            lambda uc: (uc.mem_write(uc.reg_read(UC_ARM_REG_R1), b"\x01") or 0),
        )
        am.uc.reg_write(UC_ARM_REG_SP, STACK)
        am.uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        am.uc.emu_start(0x4D2C2 | 1, STOP, count=10000)
        self.assertEqual(am.uc.reg_read(UC_ARM_REG_R0), 120)
        self.assertEqual(am.uc.reg_read(UC_ARM_REG_SP), STACK)

        # 2. Verify 0x44E02 presence_step_wrapper preserves 5th stack arg fp and flows to 0x0A456
        am2 = AppMachine(self.image)
        ctx = 0x1FFF8000
        seen = {}

        def _stock_step_factory():
            calls = [0]

            def _stock_step(uc):
                calls[0] += 1
                is_tick = 1 if calls[0] in (250, 500) else 0
                r0 = uc.reg_read(UC_ARM_REG_R0)
                r1 = uc.reg_read(UC_ARM_REG_R1)
                sp = uc.reg_read(UC_ARM_REG_SP)
                fp = struct.unpack("<I", uc.mem_read(sp, 4))[0]
                seen["step"] = (r0, r1, fp)
                uc.mem_write(ctx, struct.pack("<I", 20000))
                uc.mem_write(ctx + 0x0C, struct.pack("<i", 0))
                uc.mem_write(ctx + 0x2B4, struct.pack("<i", 4000))
                uc.mem_write(ctx + 0x2B8, struct.pack("<i", 5000))
                uc.mem_write(ctx + 0x2C8, struct.pack("<i", 3000))
                uc.mem_write(ctx + 0x2E8, struct.pack("<i", 250))
                uc.mem_write(ctx + 0x304, struct.pack("<h", 1))
                uc.mem_write(ctx + 0x306, struct.pack("<h", 720 if is_tick else 0))
                uc.mem_write(ctx + 0x30C, struct.pack("<i", 0))
                return is_tick

            return _stock_step

        am2.stub_return(0x458CC, _stock_step_factory())
        am2.stub_return(0x5308E, lambda uc: (uc.mem_write(uc.reg_read(UC_ARM_REG_R1), b"\x01") or 0))
        # Ensure yow_presence_hook clears 0x1fff5c68..+0x40 cleanly and confirms at sample 500 (not 250)
        am2.uc.mem_write(STACK, struct.pack("<I", 0xCAFEBABE))
        am2.uc.reg_write(UC_ARM_REG_SP, STACK)
        am2.uc.reg_write(UC_ARM_REG_R0, ctx)
        am2.uc.reg_write(UC_ARM_REG_R1, 4700)
        am2.uc.reg_write(UC_ARM_REG_R2, 0x22)
        am2.uc.reg_write(UC_ARM_REG_R3, 0x33)
        am2.uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        for sample_idx in range(1, 501):
            am2.uc.reg_write(UC_ARM_REG_R0, ctx)
            am2.uc.reg_write(UC_ARM_REG_R1, 4700)
            am2.uc.reg_write(UC_ARM_REG_LR, STOP | 1)
            am2.uc.mem_write(STACK, struct.pack("<I", 0xCAFEBABE))
            am2.call_at_hook(C.PRESENCE_STEP_HOOK_VA)
            self.assertEqual(am2.uc.reg_read(UC_ARM_REG_SP), STACK)
            if sample_idx == 250:
                am2.uc.reg_write(UC_ARM_REG_R0, 0x1FFF8800)
                am2.call_at_hook(C.PRESENCE_GET_HOOK_VA)
                self.assertEqual(am2.uc.reg_read(UC_ARM_REG_R0), 0)
        self.assertEqual(seen["step"], (ctx, 4700, 0xCAFEBABE))

        am2.uc.reg_write(UC_ARM_REG_R0, 0x1FFF8800)
        am2.call_at_hook(C.PRESENCE_GET_HOOK_VA)
        self.assertEqual(am2.uc.reg_read(UC_ARM_REG_R0), 1)

        # 3. Verify WIFIM retry wrapper restores r4=2, r6=0x1D, r8=0x1fff3754, r3=0 and branches to 0x1A4E6
        am3 = AppMachine(self.image)
        am3.uc.mem_write(0x1FFF4694, b"\x04")
        am3.uc.mem_write(0x1FFF374C, struct.pack("<I", 9999))
        am3.stub_return(0x2C75C, lambda _uc: 0)
        am3.stub_return(0x2BECC, lambda _uc: 0)
        am3.uc.reg_write(UC_ARM_REG_SP, STACK)
        am3.uc.reg_write(UC_ARM_REG_R6, 0x1D)
        am3.call_at_hook(C.WIFIM_REQ_HOOK_VA)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R0), 0)

        am3.stop_addrs = {C.CM_COLD_RETRY_VA}
        am3.uc.reg_write(UC_ARM_REG_R4, 10)
        am3.uc.reg_write(UC_ARM_REG_R5, 1)
        am3.uc.reg_write(UC_ARM_REG_R6, 0)
        am3.uc.reg_write(UC_ARM_REG_R8, 0)
        am3.uc.reg_write(UC_ARM_REG_PC, C.WIFIM_CLEANUP_HOOK_VA | 1)
        am3.uc.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, C.CM_COLD_RETRY_VA, count=10000)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_PC), C.CM_COLD_RETRY_VA)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R4), 2)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R6), 0x1D)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R8), 0x1FFF3754)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R3), 0)
        self.assertEqual(struct.unpack("<I", am3.uc.mem_read(0x1FFF374C, 4))[0], 0)

        # 4. Verify wifim_cleanup_wrapper handles pending_cmd=1 (r5=1 return) & 2 (jump 0x1A5A4)
        am3.uc.mem_write(0x1FFF5C68 + 35, b"\x01")
        am3.uc.reg_write(UC_ARM_REG_SP, STACK)
        am3.uc.reg_write(UC_ARM_REG_R4, 0)
        am3.uc.reg_write(UC_ARM_REG_R5, 0)
        am3.stop_addrs = {0x1A688}
        am3.uc.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, 0x1A688, count=10000)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_PC), 0x1A688)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R5), 1)
        self.assertEqual(am3.uc.mem_read(0x1FFF5C68 + 35, 1), b"\x00")

        am3.uc.mem_write(0x1FFF5C68 + 35, b"\x02")
        am3.uc.reg_write(UC_ARM_REG_SP, STACK)
        am3.uc.reg_write(UC_ARM_REG_R4, 0)
        am3.uc.reg_write(UC_ARM_REG_R8, 0)
        am3.stop_addrs = {C.CM_BLE_START_VA}
        am3.uc.emu_start(C.WIFIM_CLEANUP_HOOK_VA | 1, C.CM_BLE_START_VA, count=10000)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_PC), C.CM_BLE_START_VA)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(am3.uc.reg_read(UC_ARM_REG_R8), 0x1FFF3754)
        self.assertEqual(am3.uc.mem_read(0x1FFF5C68 + 35, 1), b"\x00")

        # 5. Verify v100_http_read_parse sets pending_cmd on HTTP/ responses and ignores non-HTTP binary chunks
        for resp_bytes, exp_val in (
            (b"HTTP/1.1 200 OK\r\nX-Yow-Cmd: reboot\r\n\r\n{}", 1),
            (b"HTTP/1.1 200 OK\r\nX-Yow-Cmd: ble\r\n\r\n{}", 2),
            (b"WSM2\x00\x00\r\nX-Yow-Cmd: reboot\r\n\r\n{}", 0),
        ):
            am4 = AppMachine(self.image)
            u4 = am4.uc
            u4.mem_write(0x1FFF5C68, struct.pack("<I", self.MAGIC))
            u4.mem_write(0x1FFF5C68 + 35, b"\x00")
            u4.mem_write(0x20003000, struct.pack("<I", 0x20003100))
            parsed_calls = []

            def _ret4(v):
                u4.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
                u4.reg_write(UC_ARM_REG_PC, u4.reg_read(UC_ARM_REG_LR))

            am4.stubs = {
                C.MALLOC & ~1: lambda _u: _ret4(0x20004000),
                C.FREE & ~1: lambda _u: _ret4(0),
                C.TLS_READ & ~1: lambda u, rb=resp_bytes: (u.mem_write(u.reg_read(UC_ARM_REG_R0), rb) or _ret4(len(rb))),
                C.HTTP_PARSE & ~1: lambda u: (parsed_calls.append(u.reg_read(UC_ARM_REG_R3)) or _ret4(0)),
            }
            u4.reg_write(UC_ARM_REG_SP, STACK)
            u4.reg_write(UC_ARM_REG_LR, STOP | 1)
            u4.reg_write(UC_ARM_REG_R0, 0x20003000)
            am4.stop_addrs = {STOP}
            u4.emu_start(self.meta["helper_va"] | 1, STOP, count=20000)
            self.assertEqual(u4.reg_read(UC_ARM_REG_R0), len(resp_bytes))
            self.assertEqual(parsed_calls, [len(resp_bytes)])
            self.assertEqual(u4.mem_read(0x1FFF5C68 + 35, 1), bytes([exp_val]))

    def test_06_v100_owner_tls_and_ota_preserved(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        # Verify v100 TLS 1.3 patches, native Wi-Fi OTA enabled, WPP 0x170 dispatch, and URL hook all work
        self.assertEqual(
            self.image[C.app_offset(C.OTA_HANDOFF_BL_VA) : C.app_offset(C.OTA_HANDOFF_BL_VA) + 4],
            bytes.fromhex("00f022fa"),
        )
        self.assertEqual(
            self.image[C.app_offset(C.OTA_DRIVER_VA) : C.app_offset(C.OTA_DRIVER_VA) + 2],
            bytes.fromhex("124b"),
        )
        self.assertEqual(
            self.image[C.app_offset(0x3218C) : C.app_offset(0x3218C) + 2],
            bytes.fromhex("00bf"),
        )
        self.assertEqual(
            self.image[C.app_offset(0x1A976) : C.app_offset(0x1A976) + 2],
            bytes.fromhex("00bf"),
        )
        self.assertEqual(
            self.image[C.app_offset(0x46D88) : C.app_offset(0x46D88) + 4],
            bytes.fromhex("41f21609"),
        )
        self.assertEqual(
            self.image[C.app_offset(0x167E0) : C.app_offset(0x167E0) + 4],
            bytes.fromhex("00207047"),
        )
        # Dispatched WPP 0x170 GET returns stock v101 status cleanly
        am = AppMachine(self.image)
        uc = am.uc
        dblib = {
            0x1F0: struct.pack("<IBB", 0x31574F59, 1, 15) + b"192.0.2.10:8445" + b"\x00" * 51,
            2: b"192.0.2.10:8445" + b"\x00" * 49,
        }
        uc.mem_write(0x20001000, bytes.fromhex("017000020100"))
        uc.mem_write(0x20001200, b"\x00" * 64)
        uc.mem_write(C.WPP_STATE_ADDR, b"\x02")
        replies = []

        def _ret(v):
            uc.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

        am.stubs = {
            C.DB_GET & ~1: lambda u: (
                _ret(1)
                if dblib.get(u.reg_read(UC_ARM_REG_R0)) is None
                else (u.mem_write(u.reg_read(UC_ARM_REG_R1), dblib[u.reg_read(UC_ARM_REG_R0)][:u.reg_read(UC_ARM_REG_R2)]) or _ret(0))
            ),
            C.SETUP_ACTIVE & ~1: lambda _u: _ret(0),
            C.REPLY_INIT & ~1: lambda u: (
                u.mem_write(u.reg_read(UC_ARM_REG_R0), bytes(C.REPLY_LEN_OFFSET) + struct.pack("<H", 5))
                or _ret(u.reg_read(UC_ARM_REG_R0))
            ),
            C.WPP_CONTEXT & ~1: lambda _u: _ret(0x20000200),
            C.WPP_REPLY & ~1: lambda u: (
                replies.append(
                    bytes(
                        u.mem_read(
                            u.reg_read(UC_ARM_REG_R2) + 5,
                            struct.unpack("<H", u.mem_read(u.reg_read(UC_ARM_REG_R2) + C.REPLY_LEN_OFFSET, 2))[0] - 5,
                        )
                    )
                )
                or _ret(0)
            ),
        }
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.reg_write(UC_ARM_REG_R0, 0x170)
        uc.reg_write(UC_ARM_REG_R1, 0x20001000)
        uc.reg_write(UC_ARM_REG_R2, 6)
        am.stop_addrs = {STOP}
        uc.emu_start(C.DISPATCH | 1, STOP, count=200000)
        self.assertEqual(uc.reg_read(UC_ARM_REG_R0), 0)
        self.assertEqual(len(replies), 1)
        self.assertIn(b"192.0.2.10:8445", replies[0])

        # URL wrapper resolves stored host
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.reg_write(UC_ARM_REG_R0, 0x20001200)
        uc.reg_write(UC_ARM_REG_R1, 64)
        uc.emu_start(self.meta["url_va"] | 1, STOP, count=200000)
        self.assertEqual(uc.reg_read(UC_ARM_REG_R0), 1)
        self.assertTrue(bytes(uc.mem_read(0x20001200, 15)) == b"192.0.2.10:8445")

        # BLE SMP gate accepts pairing in all modes (movs r0, #0; bx lr)
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.reg_write(UC_ARM_REG_R0, 0xDEADBEEF)
        am.stop_addrs = {STOP}
        uc.emu_start(0x167E0 | 1, STOP, count=100)
        self.assertEqual(uc.reg_read(UC_ARM_REG_R0), 0)
        self.assertEqual(uc.reg_read(UC_ARM_REG_SP), STACK)

    def test_07_onboarding_wpp_0134_and_0113(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")

        # 1. Verify WPP 0x0134 (WPP_CMD_ACCOUNT_SECRET_SET @ 0x10944) stores user_id + kl_secret in NVRAM
        am = AppMachine(self.image)
        uc = am.uc
        db_writes = []
        acct_writes = []
        wpp_replies = []

        def _ret(v):
            uc.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

        def _db_set(u):
            key = u.reg_read(UC_ARM_REG_R0)
            buf = bytes(u.mem_read(u.reg_read(UC_ARM_REG_R1), u.reg_read(UC_ARM_REG_R2)))
            db_writes.append((key, buf))
            return _ret(0)

        def _acct_save(u):
            ptr = u.reg_read(UC_ARM_REG_R0)
            uid = struct.unpack("<I", u.mem_read(ptr, 4))[0]
            kl = bytes(u.mem_read(ptr + 4, 33))
            acct_writes.append((uid, kl))
            return _ret(0)

        am.stubs = {
            C.DB_GET & ~1: lambda _u: _ret(-1),
            C.DB_SET & ~1: _db_set,
            0x4E96E: _acct_save,
            0x56460: lambda u: (
                wpp_replies.append((u.reg_read(UC_ARM_REG_R0), u.reg_read(UC_ARM_REG_R1), u.reg_read(UC_ARM_REG_R2), u.reg_read(UC_ARM_REG_R3)))
                or _ret(0)
            ),
        }
        kl_bytes = b"a1b2c3d4" * 4
        tlv_0135 = struct.pack(">HHIB", 0x0135, 5 + len(kl_bytes), 5484030, len(kl_bytes)) + kl_bytes
        tlv_0136 = struct.pack(">HHB", 0x0136, 1 + len(kl_bytes), len(kl_bytes)) + kl_bytes
        payload_0134 = tlv_0135 + tlv_0136
        uc.mem_write(0x20001000, payload_0134)
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.reg_write(UC_ARM_REG_R0, 0x20001000)
        uc.reg_write(UC_ARM_REG_R1, len(payload_0134))
        am.stop_addrs = {STOP}
        uc.emu_start(0x10944 | 1, STOP, count=200000)
        self.assertEqual(uc.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(acct_writes, [(5484030, kl_bytes + b"\x00")])
        self.assertIn((0x79, kl_bytes + b"\x00\x00"), db_writes)
        self.assertEqual(len(wpp_replies), 1)
        self.assertEqual(wpp_replies[0][1], 0x0134)

        # 2. Verify WPP 0x0113 (WPP_CMD_SETUP_OK @ 0x2ddd8) clears factory mode key 0xA2=0 and replies 0x0113
        am2 = AppMachine(self.image)
        u2 = am2.uc
        db_writes2 = []
        replies2 = []

        def _ret2(v):
            u2.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            u2.reg_write(UC_ARM_REG_PC, u2.reg_read(UC_ARM_REG_LR))

        am2.stubs = {
            0x55E38: lambda _u: _ret2(1),
            0x32814: lambda _u: _ret2(0),
            0x28620: lambda _u: _ret2(0),
            0x535A4: lambda _u: _ret2(0),
            0x5357A: lambda _u: _ret2(0),
            C.DB_SET & ~1: lambda u: (
                db_writes2.append((u.reg_read(UC_ARM_REG_R0), bytes(u.mem_read(u.reg_read(UC_ARM_REG_R1), u.reg_read(UC_ARM_REG_R2)))))
                or _ret2(0)
            ),
            0x2DBAC: lambda u: (
                replies2.append((u.reg_read(UC_ARM_REG_R0), u.reg_read(UC_ARM_REG_R2)))
                or _ret2(0)
            ),
        }
        u2.reg_write(UC_ARM_REG_SP, STACK)
        u2.reg_write(UC_ARM_REG_LR, STOP | 1)
        u2.reg_write(UC_ARM_REG_R0, 0x20002000)
        am2.stop_addrs = {STOP}
        u2.emu_start(0x2DDD8 | 1, STOP, count=200000)
        self.assertEqual(u2.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(db_writes2, [(0xA2, b"\x00")])
        self.assertEqual(replies2, [(0x20002000, 0x0113)])

    @staticmethod
    def _py_siphash24(key: bytes, data: bytes) -> int:
        def rotl(x, b):
            return ((x << b) | (x >> (64 - b))) & 0xFFFFFFFFFFFFFFFF
        def sipround(v0, v1, v2, v3):
            v0 = (v0 + v1) & 0xFFFFFFFFFFFFFFFF
            v1 = rotl(v1, 13) ^ v0
            v0 = rotl(v0, 32)
            v2 = (v2 + v3) & 0xFFFFFFFFFFFFFFFF
            v3 = rotl(v3, 16) ^ v2
            v0 = (v0 + v3) & 0xFFFFFFFFFFFFFFFF
            v3 = rotl(v3, 21) ^ v0
            v2 = (v2 + v1) & 0xFFFFFFFFFFFFFFFF
            v1 = rotl(v1, 17) ^ v2
            v2 = rotl(v2, 32)
            return v0, v1, v2, v3
        k0, k1 = struct.unpack("<QQ", key)
        v0 = 0x736F6D6570736575 ^ k0
        v1 = 0x646F72616E646F6D ^ k1
        v2 = 0x6C7967656E657261 ^ k0
        v3 = 0x7465646279746573 ^ k1
        n_blocks = len(data) // 8
        for i in range(n_blocks):
            m = struct.unpack_from("<Q", data, i * 8)[0]
            v3 ^= m
            v0, v1, v2, v3 = sipround(v0, v1, v2, v3)
            v0, v1, v2, v3 = sipround(v0, v1, v2, v3)
            v0 ^= m
        b = (len(data) & 0xFF) << 56
        tail = data[n_blocks * 8 :]
        for idx, byte in enumerate(tail):
            b |= byte << (8 * idx)
        v3 ^= b
        v0, v1, v2, v3 = sipround(v0, v1, v2, v3)
        v0, v1, v2, v3 = sipround(v0, v1, v2, v3)
        v0 ^= b
        v2 ^= 0xFF
        for _ in range(4):
            v0, v1, v2, v3 = sipround(v0, v1, v2, v3)
        return (v0 ^ v1 ^ v2 ^ v3) & 0xFFFFFFFFFFFFFFFF

    def _build_ctrl(self, key: bytes, op: int, seq: int, rate_hz=5, ttl_s=10, flags=1, dp_min=0, pf_min=0, ex_ticks=0, cal_flags=0, rport=0) -> bytes:
        hdr = struct.pack(
            "<4sBBBBIHHBBH8s",
            b"OTL1", op, rate_hz, ttl_s, flags, seq, dp_min, pf_min, ex_ticks, cal_flags, rport, b"\x00" * 8
        )
        tag = self._py_siphash24(key, hdr)
        return hdr + struct.pack("<Q", tag)

    def test_08_v104_live_udp_siphash_calibration_and_baseline(self):
        # 1. Verify C SipHash-2-4 matches Python byte-for-byte
        key = bytes(range(16))
        k_arr = (ctypes.c_uint8 * 16)(*key)
        for msg in (b"", b"OTL1test", b"A" * 28, b"B" * 56):
            m_arr = (ctypes.c_uint8 * len(msg))(*msg) if msg else (ctypes.c_uint8 * 1)()
            got = self.sim.sim_siphash24(k_arr, m_arr, len(msg))
            self.assertEqual(got, self._py_siphash24(key, msg))

        # 2. Configure key via pending_key and verify UDP START, bad-tag rejection, replay rejection, timeout
        self.sim.host_reset()
        self.sim.sim_set_wifim_state(4)
        self.sim.sim_set_pending_key(k_arr)
        self.sim.sim_apply_pending_key()
        self.sim.sim_flush_nv()
        self.assertEqual(self.sim.sim_get_db_set_calls(), 1)
        self.sim.sim_step(3620, 1, 5, 0)

        src_ip = struct.unpack("<I", bytes([192, 168, 1, 146]))[0]
        pkt_bad = self._build_ctrl(b"\xff" * 16, 1, 100)
        b_arr = (ctypes.c_uint8 * 36)(*pkt_bad)
        self.sim.sim_udp_inject(b_arr, 36, src_ip, 8446)
        self.assertEqual(self.sim.sim_get_tx_count(), 0)
        self.assertEqual(self.sim.sim_get_live_active(), 0)

        pkt_start = self._build_ctrl(key, 1, 100, rate_hz=10, ttl_s=10)
        s_arr = (ctypes.c_uint8 * 36)(*pkt_start)
        self.sim.sim_udp_inject(s_arr, 36, src_ip, 8446)
        self.assertEqual(self.sim.sim_get_tx_count(), 1)
        self.assertEqual(self.sim.sim_get_live_active(), 1)
        self.assertEqual(self.sim.sim_get_timer_armed(), 1)
        self.assertEqual(self.sim.sim_get_timer_delay(), 100)
        self.assertEqual(self.sim.sim_get_pbuf_outstanding(), 0)

        tx_buf = (ctypes.c_uint8 * 64)()
        self.sim.sim_get_tx_pkt(tx_buf)
        raw_tx = bytes(tx_buf)
        self.assertEqual(raw_tx[:4], b"OTT1")
        self.assertEqual(struct.unpack_from("<I", raw_tx, 52)[0], 100)
        self.assertEqual(struct.unpack_from("<Q", raw_tx, 56)[0], self._py_siphash24(key, raw_tx[:56]))

        # Replay of seq=100 must be dropped
        self.sim.sim_udp_inject(s_arr, 36, src_ip, 8446)
        self.assertEqual(self.sim.sim_get_tx_count(), 1)

        # Wi-Fi stays up even when in_bed == 1 while live_active == 1
        self._enter_human(press=4700, hr2=3000, bcg_amp=250, p_forest=720)
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 0)
        self.assertEqual(self.sim.sim_get_wifim_state(), 4)
        self.assertEqual(self.sim.sim_get_deinit_calls(), 0)

        # Dead-man timeout stops streaming cleanly after 10s without keepalive
        self.sim.sim_set_now_ms(20500)
        self.assertEqual(self.sim.sim_fire_timer(), 1)
        self.assertEqual(self.sim.sim_get_live_active(), 0)
        self.assertEqual(self.sim.sim_get_timer_armed(), 0)
        self.assertEqual(self.sim.sim_wifim_cleanup(0), 0)
        self.assertEqual(self.sim.sim_get_wifim_state(), 1)
        self.assertEqual(self.sim.sim_get_deinit_calls(), 1)

        # 3. Verify SET_CALIB persists across reset without early /session clobbering, and lowers entry delta cleanly
        self.sim.sim_set_wifim_state(4)
        pkt_cal = self._build_ctrl(key, 4, 200, dp_min=200, pf_min=520, ex_ticks=14, cal_flags=1)
        c_arr = (ctypes.c_uint8 * 36)(*pkt_cal)
        self.sim.sim_udp_inject(c_arr, 36, src_ip, 8446)
        self.sim.sim_flush_nv()
        self.assertEqual(self.sim.sim_get_dp_enter_min(), 200)
        self.assertEqual(self.sim.sim_get_cal_enabled(), 1)

        # Simulate reboot followed immediately by early /session (applying pending key BEFORE 1Hz tick)
        self.sim.sim_reset_keep_nv()
        new_key = bytes(reversed(range(16)))
        nk_arr = (ctypes.c_uint8 * 16)(*new_key)
        self.sim.sim_set_pending_key(nk_arr)
        self.sim.sim_apply_pending_key()
        self.assertEqual(self.sim.sim_get_dp_enter_min(), 200)
        self.assertEqual(self.sim.sim_get_cal_enabled(), 1)
        # Re-anchored baseline capture sets base_p cleanly
        self.sim.sim_step(3620, 1, 5, 0)
        pkt_cap = self._build_ctrl(new_key, 3, 210)
        cap_arr = (ctypes.c_uint8 * 36)(*pkt_cap)
        self.sim.sim_udp_inject(cap_arr, 36, src_ip, 8446)
        self.assertEqual(self.sim.sim_get_cal_empty_p_dc(), 3620)
        self._enter_human(press=3860, hr2=3000, bcg_amp=250, p_forest=600)

    def test_09_v104_unicorn_http_and_udp_callbacks(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        # 1. Verify v100_http_read_parse parses X-Yow-Cmd: live, X-Yow-Live-Key, and X-Yow-Live-Target
        key_hex = b"00112233445566778899aabbccddeeff"
        resp = (
            b"HTTP/1.1 200 OK\r\n"
            b"X-Yow-Cmd: live\r\n"
            b"X-Yow-Live-Key: " + key_hex + b"\r\n"
            b"X-Yow-Live-Target: 10.20.30.40:8446 \r\n"
            b"\r\n{\"status\":0}"
        )
        am = AppMachine(self.image)
        u = am.uc
        u.mem_write(0x1FFF5C68, struct.pack("<I", self.MAGIC))
        u.mem_write(0x20003000, struct.pack("<I", 0x20003100))
        def _ret(v):
            u.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        am.stubs = {
            C.MALLOC & ~1: lambda _u: _ret(0x20004000),
            C.FREE & ~1: lambda _u: _ret(0),
            C.TLS_READ & ~1: lambda uc: (uc.mem_write(uc.reg_read(UC_ARM_REG_R0), resp) or _ret(len(resp))),
            C.HTTP_PARSE & ~1: lambda _u: _ret(0),
        }
        u.reg_write(UC_ARM_REG_SP, STACK)
        u.reg_write(UC_ARM_REG_LR, STOP | 1)
        u.reg_write(UC_ARM_REG_R0, 0x20003000)
        am.stop_addrs = {STOP}
        u.emu_start(self.meta["helper_va"] | 1, STOP, count=200000)
        self.assertEqual(u.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(u.mem_read(0x1FFF5C68 + 35, 1), b"\x03")
        # pending_key @ offset 148, pending_key_dirty @ 126, fallback_dst_ip @ 92, fallback_dst_port @ 114
        self.assertEqual(bytes(u.mem_read(0x1FFF5C68 + 148, 16)), bytes.fromhex(key_hex.decode()))
        self.assertEqual(u.mem_read(0x1FFF5C68 + 126, 1), b"\x01")
        self.assertEqual(bytes(u.mem_read(0x1FFF5C68 + 92, 4)), bytes([10, 20, 30, 40]))
        self.assertEqual(struct.unpack("<H", u.mem_read(0x1FFF5C68 + 114, 2))[0], 8446)

        # 2. Verify compiled ARM Thumb v104_udp_init_cb -> v104_udp_recv_cb -> PBUF_TRANSPORT(0x54) -> SipHash
        am2 = AppMachine(self.image)
        u2 = am2.uc
        u2.mem_write(0x1FFF5C68, struct.pack("<I", self.MAGIC))
        u2.mem_write(0x1FFF5C68 + 132, bytes.fromhex(key_hex.decode()))
        u2.mem_write(0x1FFF5C68 + 125, b"\x01")  # has_live_key=1
        u2.mem_write(0x1FFF4694, b"\x04")        # WIFIM_STATE=4
        seen_alloc = []
        seen_send = []
        seen_free = []
        seen_timeout = []
        rx_cbs = []
        pbuf_tx_mem = 0x20005000
        u2.mem_write(pbuf_tx_mem + 4, struct.pack("<I", 0x20005020))

        def _ret2(v):
            u2.reg_write(UC_ARM_REG_R0, v & 0xFFFFFFFF)
            u2.reg_write(UC_ARM_REG_PC, u2.reg_read(UC_ARM_REG_LR))

        am2.stubs = {
            0x58AAA: lambda _u: _ret2(0x20004800),
            0x43EA0: lambda _u: _ret2(0),
            0x44228: lambda uc: (rx_cbs.append(uc.reg_read(UC_ARM_REG_R1)) or _ret2(0)),
            0x3FE20: lambda uc: (
                seen_alloc.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)))
                or _ret2(pbuf_tx_mem)
            ),
            0x3FD74: lambda uc: (seen_free.append(uc.reg_read(UC_ARM_REG_R0)) or _ret2(1)),
            0x44108: lambda uc: (
                seen_send.append((
                    bytes(uc.mem_read(0x20005020, 64)),
                    bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R2), 4)),
                    uc.reg_read(UC_ARM_REG_R3),
                ))
                or _ret2(0)
            ),
            0x58BE0: lambda _u: _ret2(5000),
            0x43B5C: lambda uc: (seen_timeout.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1))) or _ret2(0)),
        }
        u2.reg_write(UC_ARM_REG_SP, STACK)
        u2.reg_write(UC_ARM_REG_LR, STOP | 1)
        u2.reg_write(UC_ARM_REG_R0, 0)
        am2.stop_addrs = {STOP}
        u2.emu_start(self.meta["v101_symbols"]["v104_udp_init_cb"] | 1, STOP, count=50000)
        self.assertEqual(u2.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(len(rx_cbs), 1)
        self.assertEqual(rx_cbs[0] & ~1, self.meta["v101_symbols"]["v104_udp_recv_cb"])

        # Invoke registered rx_cb with signed START packet (rate=5Hz)
        pkt_start = self._build_ctrl(bytes.fromhex(key_hex.decode()), 1, 777, rate_hz=5, ttl_s=10)
        pbuf_rx = 0x20006000
        u2.mem_write(pbuf_rx + 4, struct.pack("<I", 0x20006020))
        u2.mem_write(pbuf_rx + 8, struct.pack("<HH", 36, 36))
        u2.mem_write(0x20006020, pkt_start)
        src_ip_ptr = 0x20006100
        u2.mem_write(src_ip_ptr, bytes([192, 168, 1, 146]))
        u2.reg_write(UC_ARM_REG_SP, STACK - 4)
        u2.mem_write(STACK - 4, struct.pack("<I", 55123))  # 5th arg: src_port
        u2.reg_write(UC_ARM_REG_LR, STOP | 1)
        u2.reg_write(UC_ARM_REG_R0, 0)
        u2.reg_write(UC_ARM_REG_R1, 0x20004800)
        u2.reg_write(UC_ARM_REG_R2, pbuf_rx)
        u2.reg_write(UC_ARM_REG_R3, src_ip_ptr)
        u2.emu_start(rx_cbs[0], STOP, count=200000)
        self.assertEqual(u2.reg_read(UC_ARM_REG_SP), STACK - 4)
        self.assertEqual(seen_alloc, [(0x54, 64, 0x280)])
        self.assertEqual(seen_free, [pbuf_rx, pbuf_tx_mem])
        self.assertEqual(seen_timeout, [(200, self.meta["v101_symbols"]["v104_live_timer_cb"] | 1)])
        self.assertEqual(len(seen_send), 1)
        tx_pkt, tx_ip, tx_port = seen_send[0]
        self.assertEqual(tx_ip, bytes([192, 168, 1, 146]))
        self.assertEqual(tx_port, 55123)
        self.assertEqual(tx_pkt[:4], b"OTT1")
        self.assertEqual(struct.unpack_from("<Q", tx_pkt, 56)[0], self._py_siphash24(bytes.fromhex(key_hex.decode()), tx_pkt[:56]))

        # 3. Verify Bootloader 6 validator (0x153C) accepts wsm02_yow_106 (EXTRA=0x2400)
        bl_slot = self.image[len(self.image) - 0x4004 : len(self.image) - 4]
        uc_bl = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        uc_bl.mem_map(0, 0x100000)
        uc_bl.mem_map(0x20000000, 0x20000)
        uc_bl.mem_write(0, bl_slot)
        img_padded = self.image + b"\x00" * 64
        crc_acc = [0]

        def _bl_hook(uc, addr, _sz, _user):
            if addr == STOP:
                uc.emu_stop()
                return
            if addr in (0x1D20, 0x2836, 0x1A38, 0x0CF4):
                uc.reg_write(UC_ARM_REG_R0, 0)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)
            elif addr == 0x0C6C:
                crc_acc[0] = 0
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)
            elif addr == 0x0CCC:
                import zlib
                buf_ptr = uc.reg_read(UC_ARM_REG_R1)
                nwords = uc.reg_read(UC_ARM_REG_R2)
                crc_acc[0] = zlib.crc32(bytes(uc.mem_read(buf_ptr, nwords * 4)), crc_acc[0])
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)
            elif addr == 0x0CE8:
                uc.reg_write(UC_ARM_REG_R0, crc_acc[0])
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)
            elif addr == 0x280A:
                dst = uc.reg_read(UC_ARM_REG_R1)
                spi_off = uc.reg_read(UC_ARM_REG_R2)
                n = uc.reg_read(UC_ARM_REG_R3)
                rel = spi_off - 0x18000
                chunk = img_padded[rel : rel + n] if 0 <= rel < len(self.image) else b"\xFF" * n
                uc.mem_write(dst, chunk.ljust(n, b"\xFF"))
                uc.reg_write(UC_ARM_REG_R0, 0)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)

        uc_bl.hook_add(UC_HOOK_CODE, _bl_hook)
        uc_bl.reg_write(UC_ARM_REG_SP, 0x20010000)
        uc_bl.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc_bl.reg_write(UC_ARM_REG_R0, 2)           # slot 2 @ 0x18000
        uc_bl.reg_write(UC_ARM_REG_R1, 0x20004000)  # out_a
        uc_bl.reg_write(UC_ARM_REG_R2, 0x20004004)  # out_b
        uc_bl.emu_start(0x153C | 1, STOP, count=2000000)
        self.assertEqual(uc_bl.reg_read(UC_ARM_REG_R0), 0)
        parts = validate_container(self.image)
        self.assertLessEqual(C.APP_VA + parts[0][2], C.FLASH_LIMIT)
        self.assertEqual(len(bl_slot), 0x4000)

    def _ev(self, i):
        buf = (ctypes.c_uint8 * 24)()
        self.sim.sim_get_ev(i, buf)
        return bytes(buf)

    @staticmethod
    def _expected_ev(ts, etype, a=0, w=0):
        return (
            struct.pack("<II", ts, 0xA1B2C3D4)
            + bytes([etype])
            + struct.pack("<II", a | (w << 16), ts + 0xB4)
        ).ljust(24, b"\0")

    def test_10_sim_sleep_flag_transitions(self):
        s = self.sim
        s.host_reset()
        s.sim_sleep_reset(1)
        s.sim_sleep_hook(1, 1000)  # awake in bed: nothing
        self.assertEqual((s.sim_ev_count(), s.sim_sync_count()), (0, 0))
        s.sim_seed_evidence(744, 301, 0, 0)
        s.sim_sleep_hook(0, 1060)  # falls asleep
        self.assertEqual((s.sim_ev_count(), s.sim_sync_count()), (1, 1))
        self.assertEqual(self._ev(0), self._expected_ev(1060, C.EVENT_ASLEEP, 744, 301))
        s.sim_sleep_hook(0, 1120)  # still asleep
        self.assertEqual((s.sim_ev_count(), s.sim_sync_count()), (1, 1))
        s.sim_seed_evidence(0x1FFFF, 1024, 0, 0)  # only the low 16 bits are used
        s.sim_sleep_hook(1, 1180)  # wakes
        self.assertEqual((s.sim_ev_count(), s.sim_sync_count()), (2, 2))
        self.assertEqual(self._ev(1), self._expected_ev(1180, C.EVENT_AWAKE, 0xFFFF, 1024))
        s.sim_sleep_hook(0xFFFFFFFE, 1240)  # only bit0 counts: even value = asleep
        self.assertEqual(s.sim_ev_count(), 3)
        s.sim_set_in_bed(0)  # out of bed: silent reset
        s.sim_sleep_hook(0, 1300)
        self.assertEqual((s.sim_ev_count(), s.sim_sleep_sent()), (3, 0))
        s.sim_set_in_bed(1)  # back in bed asleep: event again
        s.sim_sleep_hook(0, 1360)
        self.assertEqual(s.sim_ev_count(), 4)
        s.sim_set_magic(0)  # wrong magic: nothing
        s.sim_sleep_hook(1, 1420)
        self.assertEqual(s.sim_ev_count(), 4)
        self.assertEqual(s.sim_log_count(), 8)  # stock debug log preserved on every call

    def test_11_unicorn_sleep_hook_on_built_image(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        am = AppMachine(self.image)
        am.uc.mem_write(0x1FFF5C68, struct.pack("<I", self.MAGIC) + bytes([1]))
        am.uc.mem_write(C.ASLEEP_PROBA_ADDR, struct.pack("<I", 0x12340000 | 744))
        am.uc.mem_write(C.WOKEUP_PROBA_ADDR, struct.pack("<I", 301))
        posts, pushes, logs = [], [], []
        am.stub_return(0x28620, lambda uc: logs.append(uc.reg_read(UC_ARM_REG_R1)))
        am.stub_return(0x28780, lambda uc: 0x11223344)
        am.stub_return(0x374B0, lambda uc: 0x55)
        am.stub_return(
            0x318D8,
            lambda uc: posts.append(bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R0), 18))),
        )
        am.stub_return(
            0x9040,
            lambda uc: pushes.append(tuple(uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))),
        )
        am.uc.reg_write(UC_ARM_REG_SP, STACK)
        am.uc.reg_write(UC_ARM_REG_LR, 0x308F1)
        am.uc.reg_write(UC_ARM_REG_R0, 0x1234)
        am.uc.reg_write(UC_ARM_REG_R1, 0)  # asleep
        am.uc.reg_write(UC_ARM_REG_R2, 0x65432100)
        am.stop_addrs = {STOP, 0x308F0}
        am.track_sp = True
        am.uc.emu_start(C.SLEEP_HOOK_VA | 1, 0x308F0, count=10000)
        hook_stack = STACK - am.min_sp
        print(f"sleep hook stack use: {hook_stack} bytes (excludes stock callees)")
        self.assertLessEqual(hook_stack, 96)
        self.assertEqual(am.uc.reg_read(UC_ARM_REG_PC), 0x308F0)
        self.assertEqual(am.uc.reg_read(UC_ARM_REG_SP), STACK)
        self.assertEqual(logs, [0])
        ts = 0x65432100
        self.assertEqual(
            posts,
            [struct.pack("<II", ts, 0x11223344) + bytes([C.EVENT_ASLEEP]) + struct.pack("<II", 744 | (301 << 16), ts + 0xB4) + b"\0"],
        )
        self.assertEqual(pushes, [(5, 0x55, 0xFFFFFFFF)])
        # Repeating the same asleep value must not post again.
        am.uc.reg_write(UC_ARM_REG_LR, 0x308F1)
        am.uc.reg_write(UC_ARM_REG_R1, 0)
        am.uc.emu_start(C.SLEEP_HOOK_VA | 1, 0x308F0, count=10000)
        self.assertEqual((len(posts), len(pushes), len(logs)), (1, 1, 2))

    def test_12_container_sleep_hook_branch(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        off = C.app_offset(C.SLEEP_HOOK_VA)
        self.assertEqual(self.stock[off : off + 4].hex(), C.SLEEP_HOOK_STOCK)
        ins = list(Cs(CS_ARCH_ARM, CS_MODE_THUMB).disasm(self.image[off : off + 4], C.SLEEP_HOOK_VA))[0]
        self.assertEqual((ins.mnemonic, ins.op_str), ("bl", f"#{self.meta['sleep_hook_va']:#x}"))
        self.assertEqual(self.meta["sleep_hook_va"], self.meta["v101_symbols"]["yow_sleep_flag_hook"])

    def test_13_sim_event_body_values_and_scales(self):
        s = self.sim
        s.host_reset()
        s.sim_seed_evidence(0, 0, 61234, 40120)
        ev = self._expected_ev(5000, C.EVENT_ASLEEP, 744, 301)
        buf = ctypes.create_string_buffer(256)
        n = s.sim_event_body(ev, buf, 256)
        body = buf.value.decode()
        self.assertEqual(body, '{"a":744,"w":301,"hf":61234,"hm":40120,"mp":0}')
        self.assertEqual(n, len(body))
        ev = self._expected_ev(5000, C.EVENT_AWAKE, 0, 1024)
        s.sim_event_body(ev, buf, 256)
        self.assertTrue(buf.value.decode().startswith('{"a":0,"w":1024,'))
        # Other event types keep the stock (empty) answer.
        buf2 = ctypes.create_string_buffer(b"untouched", 256)
        self.assertEqual(s.sim_event_body(self._expected_ev(5000, 0x70, 1, 2), buf2, 256), 0)
        self.assertEqual(buf2.value, b"untouched")
        # Largest values still fit the 256-byte request buffer after url-encoding (x3 on 21 chars).
        s.sim_seed_evidence(0, 0, 94808, 94808)
        s.sim_event_body(self._expected_ev(5000, C.EVENT_ASLEEP, 1024, 1024), buf, 256)
        raw = buf.value.decode()
        encoded = sum(3 if c in '{}":,' else 1 for c in raw)
        self.assertLessEqual(encoded + 113 + 40, 254)  # 113 = fixed request prefix (worst case)

    def test_14_sim_mic_peak_windows(self):
        s = self.sim
        s.host_reset()
        s.sim_clear_samples()
        s.sim_set_sample(10, -5000000)
        s.sim_set_sample(11, 123)
        s.sim_mic(0, 100)
        self.assertEqual((s.sim_peak_cur(), s.sim_peak_last()), (5000000, 0))
        s.sim_clear_samples()
        for _ in range(398):
            s.sim_mic(0, 100)
        self.assertEqual((s.sim_peak_cur(), s.sim_peak_last()), (5000000, 0))
        s.sim_mic(0, 100)  # 400th unblanked block closes the window
        self.assertEqual((s.sim_peak_cur(), s.sim_peak_last()), (0, 5000000))
        s.sim_set_sample(0, 7)
        s.sim_mic(0, 100)
        self.assertEqual((s.sim_peak_cur(), s.sim_peak_last()), (7, 5000000))
        buf = ctypes.create_string_buffer(256)
        s.sim_event_body(self._expected_ev(1, C.EVENT_ASLEEP), buf, 256)
        self.assertTrue(buf.value.decode().endswith('"mp":5000000}'))
        # Blanked blocks (in bed + Wi-Fi active) must not change the peak.
        s.sim_set_in_bed(1)
        s.sim_set_wifim_state(4)
        s.sim_set_sample(0, 8000000)
        s.sim_mic(0, 100)
        self.assertEqual(s.sim_peak_cur(), 7)

    def test_15_unicorn_event_body_on_built_image(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")

        def run(etype, word, mic=(0, 0)):
            am = AppMachine(self.image)
            am.uc.mem_write(0x1FFF5C68, struct.pack("<I", self.MAGIC))
            am.uc.mem_write(C.HEAP_FREE_ADDR, struct.pack("<I", 61234))
            am.uc.mem_write(C.HEAP_MIN_ADDR, struct.pack("<I", 40120))
            ev, buf = 0x1FFF9000, 0x1FFF9100
            am.uc.mem_write(ev, struct.pack("<II", 5000, 7) + bytes([etype]) + struct.pack("<II", word, 5180))
            calls = []

            def fake_snprintf(uc):
                b, n, fmt = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
                sp = uc.reg_read(UC_ARM_REG_SP)
                args = [uc.reg_read(UC_ARM_REG_R3)] + list(struct.unpack("<8I", uc.mem_read(sp, 32)))
                f = bytes(uc.mem_read(fmt, 96)).split(b"\0")[0].decode()
                text = f.replace("%ld", "%u") % tuple(args[: f.count("%")])
                calls.append(text)
                data = text.encode()[: n - 1] + b"\0"
                uc.mem_write(b, data)
                return len(text)

            am.stub_return(0x4AE48, fake_snprintf)
            am.uc.reg_write(UC_ARM_REG_SP, STACK)
            am.uc.reg_write(UC_ARM_REG_R4, 0xDEADBEEF)
            am.uc.reg_write(UC_ARM_REG_R0, ev)
            am.uc.reg_write(UC_ARM_REG_R1, buf)
            am.uc.reg_write(UC_ARM_REG_R2, 0x100)
            am.uc.reg_write(UC_ARM_REG_R9, 0x1234)
            am.uc.reg_write(UC_ARM_REG_LR, STOP | 1)
            am.track_sp = True
            am.uc.emu_start(0x30D4C | 1, STOP, count=20000)
            self.assertEqual(am.uc.reg_read(UC_ARM_REG_SP), STACK)
            self.assertEqual(am.uc.reg_read(UC_ARM_REG_R4), 0xDEADBEEF)
            return am, calls, STACK - am.min_sp

        am, calls, depth = run(C.EVENT_ASLEEP, 744 | (301 << 16))
        self.assertEqual(calls, ['{"a":744,"w":301,"hf":61234,"hm":40120,"mp":0%s}' % self.BODY_TAIL])
        self.assertEqual(am.uc.reg_read(UC_ARM_REG_R0), len(calls[0]))
        print(f"event body stack use incl. stock formatter prologue: {depth} bytes (excludes snprintf)")
        self.assertLessEqual(depth, 64)
        am, calls, _ = run(C.EVENT_AWAKE, 0 | (1024 << 16))
        self.assertEqual(calls, ['{"a":0,"w":1024,"hf":61234,"hm":40120,"mp":0%s}' % self.BODY_TAIL])
        # Stock behaviour is intact: presence start event, and unhandled types.
        am, calls, _ = run(0x4A, 1700000000)
        self.assertEqual(calls, ['{"startdate":1700000000}'])
        am, calls, _ = run(0x70, 5)
        self.assertEqual(calls, [])
        self.assertEqual(am.uc.reg_read(UC_ARM_REG_R0), 0)

    def test_16_container_event_body_branch(self):
        if self.image is None:
            self.skipTest("Set WSM02_STOCK_PATH to wsm02_6201_stock.bin to run binary image tests")
        off = C.app_offset(C.EVENT_BODY_HOOK_VA)
        self.assertEqual(self.stock[off : off + 8].hex(), C.EVENT_BODY_STOCK)
        ins = list(Cs(CS_ARCH_ARM, CS_MODE_THUMB).disasm(self.image[off : off + 4], C.EVENT_BODY_HOOK_VA))[0]
        self.assertEqual((ins.mnemonic, ins.op_str), ("b.w", f"#{self.meta['event_body_wrapper_va']:#x}"))
        self.assertEqual(self.image[off + 4 : off + 8].hex(), "00bf00bf")
        used = self.meta["extensionUsedBeforeTail"]
        print(f"extension used {used}, free {self.meta['extensionFreeBeforeTail']}")
        self.assertGreaterEqual(self.meta["extensionFreeBeforeTail"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
