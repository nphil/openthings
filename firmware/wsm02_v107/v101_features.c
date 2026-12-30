/* WSM02 v107 low-latency presence, Wi-Fi standby, remote cmds, mic blanker, and live UDP calibration. */
#include "yow_state.h"

#ifdef HOST_TEST
#include <stdio.h>
#endif

#ifdef HOST_TEST
extern uint8_t host_wifim_state;
extern uint32_t host_session_ts;
extern uint32_t host_rms_sum;
extern uint32_t host_rms_cnt;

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
extern uint32_t host_asleep_proba;
extern uint32_t host_wokeup_proba;
extern uint32_t host_heap_free;
extern uint32_t host_heap_min;
#define ASLEEP_PROBA_VAR (host_asleep_proba)
#define WOKEUP_PROBA_VAR (host_wokeup_proba)
#define HEAP_FREE_VAR (host_heap_free)
#define HEAP_MIN_VAR (host_heap_min)
#define CALL_SNPRINTF(b, n, f, ...) snprintf((b), (n), (f), __VA_ARGS__)
void host_log_printf(const char *fmt, uint32_t a, uint32_t b);
uint32_t host_user_id(void);
void host_event_post(const void *ev);
uint32_t host_sync_tick(void);
uint32_t host_epoch(void);
void host_sync_push(uint32_t a, uint32_t tick, uint32_t c);

#define WIFIM_STATE (host_wifim_state)
#define SESSION_TS_VAR (host_session_ts)
#define RMS_SUM_VAR (host_rms_sum)
#define RMS_CNT_VAR (host_rms_cnt)
#define CALL_DB_GET(id, p, l) host_db_get((id), (p), (l))
#define CALL_DB_SET(id, p, l) host_db_set((id), (p), (l))
#define CALL_PRESENCE_STEP(a, b, c, d, e) host_presence_step((a), (b), (c), (d), (e))
#define CALL_PRESENCE_GET(a) host_presence_get((a))
#define CALL_WIFIM_REQ() host_wifim_req()
#define CALL_WIFIM_CONN() host_wifim_conn()
#define CALL_WIFIM_RELEASE() host_wifim_release()
#define CALL_WIFIM_DEINIT() host_wifim_deinit()
#define CALL_LED_SET(c) host_led_set((c))
#define CALL_MIC_BLOCK(s, n) host_mic_block((s), (n))
#define CALL_UDP_NEW() host_udp_new()
#define CALL_UDP_BIND(pcb, ip, port) host_udp_bind((pcb), (ip), (port))
#define CALL_UDP_RECV(pcb, cb, arg) host_udp_recv((pcb), (cb), (arg))
#define CALL_UDP_REMOVE(pcb) host_udp_remove(pcb)
#define CALL_UDP_SENDTO(pcb, p, ip, port) host_udp_sendto((pcb), (p), (ip), (port))
#define CALL_PBUF_ALLOC(off, len, ty) host_pbuf_alloc((off), (len), (ty))
#define CALL_PBUF_FREE(p) host_pbuf_free((p))
#define CALL_SYS_NOW() host_sys_now()
#define CALL_SYS_TIMEOUT(ms, h, a) host_sys_timeout((ms), (h), (a))
#define CALL_TCPIP_TRY_CB(fn, a) host_tcpip_try_callback((fn), (a))
#define CALL_LOG_PRINTF(f, a, b) host_log_printf((f), (a), (b))
#define CALL_USER_ID() host_user_id()
#define CALL_EVENT_POST(ev) host_event_post((ev))
#define CALL_SYNC_TICK() host_sync_tick()
#define CALL_EPOCH() host_epoch()
#define CALL_SYNC_PUSH(a, t, c) host_sync_push((a), (t), (c))
#define V101_FN static inline __attribute__((unused))
#else
typedef int (*db_get_fn_t)(uint16_t, void *, uint16_t);
typedef int (*db_set_fn_t)(uint16_t, const void *, uint16_t);
typedef int (*presence_step_fn_t)(void *, int32_t, void *, void *, void *);
typedef int (*presence_get_fn_t)(void *);
typedef int (*void_int_fn_t)(void);
typedef void (*void_void_fn_t)(void);
typedef void (*led_fn_t)(int);
typedef uint16_t (*mic_block_fn_t)(int32_t *, int32_t);
typedef void *(*udp_new_fn_t)(void);
typedef int (*udp_bind_fn_t)(void *, const uint32_t *, uint16_t);
typedef void (*udp_recv_cb_t)(void *, void *, void *, const uint32_t *, uint16_t);
typedef void (*udp_recv_fn_t)(void *, udp_recv_cb_t, void *);
typedef int (*udp_sendto_fn_t)(void *, void *, const uint32_t *, uint16_t);
typedef void *(*pbuf_alloc_fn_t)(uint16_t, uint16_t, uint16_t);
typedef uint8_t (*pbuf_free_fn_t)(void *);
typedef uint32_t (*sys_now_fn_t)(void);
typedef void (*sys_timeout_cb_t)(void *);
typedef void (*sys_timeout_fn_t)(uint32_t, sys_timeout_cb_t, void *);
typedef int (*tcpip_cb_fn_t)(sys_timeout_cb_t, void *);
typedef int (*snprintf_fn_t)(char *, uint32_t, const char *, ...);
#define ASLEEP_PROBA_VAR (*(volatile uint32_t *)0x1fff1858u)
#define WOKEUP_PROBA_VAR (*(volatile uint32_t *)0x1fff18d4u)
#define HEAP_FREE_VAR (*(volatile uint32_t *)0x1fff3894u)
#define HEAP_MIN_VAR (*(volatile uint32_t *)0x1fff3890u)
#define CALL_SNPRINTF(b, n, f, ...) (((snprintf_fn_t)0x4ae49u)((b), (n), (f), __VA_ARGS__))
typedef void (*log_printf_fn_t)(const char *, uint32_t, uint32_t);
typedef uint32_t (*user_id_fn_t)(void);
typedef void (*event_post_fn_t)(const void *);
typedef uint32_t (*sync_tick_fn_t)(void);
typedef void (*sync_push_fn_t)(uint32_t, uint32_t, uint32_t);

#define WIFIM_STATE (*(volatile uint8_t *)0x1fff4694u)
#define SESSION_TS_VAR (*(volatile uint32_t *)0x1fff374cu)
#define RMS_SUM_VAR (*(volatile uint32_t *)0x1fff2d40u)
#define RMS_CNT_VAR (*(volatile uint32_t *)0x1fff2d3cu)

#define CALL_DB_GET(id, p, l) (((db_get_fn_t)0x5308fu)((id), (p), (l)))
#define CALL_DB_SET(id, p, l) (((db_set_fn_t)0x1e501u)((id), (p), (l)))
#define CALL_PRESENCE_STEP(a, b, c, d, e) \
    (((presence_step_fn_t)0x458cdu)((a), (b), (c), (d), (e)))
#define CALL_PRESENCE_GET(a) (((presence_get_fn_t)0x5965fu)((a)))
#define CALL_WIFIM_REQ() (((void_int_fn_t)0x2bea5u)())
#define CALL_WIFIM_CONN() (((void_int_fn_t)0x2c7d9u)())
#define CALL_WIFIM_RELEASE() (((void_void_fn_t)0x2c75du)())
#define CALL_WIFIM_DEINIT() (((void_void_fn_t)0x2becdu)())
#define CALL_LED_SET(c) (((led_fn_t)0x32815u)((c)))
#define CALL_MIC_BLOCK(s, n) (((mic_block_fn_t)0x5a3cbu)((s), (n)))
#define CALL_UDP_NEW() (((udp_new_fn_t)0x58aabu)())
#define CALL_UDP_BIND(pcb, ip, port) (((udp_bind_fn_t)0x43ea1u)((pcb), (ip), (port)))
#define CALL_UDP_RECV(pcb, cb, arg) (((udp_recv_fn_t)0x44229u)((pcb), (cb), (arg)))
#define CALL_UDP_SENDTO(pcb, p, ip, port) (((udp_sendto_fn_t)0x44109u)((pcb), (p), (ip), (port)))
#define CALL_PBUF_ALLOC(off, len, ty) (((pbuf_alloc_fn_t)0x3fe21u)((off), (len), (ty)))
#define CALL_PBUF_FREE(p) (((pbuf_free_fn_t)0x3fd75u)((p)))
#define CALL_SYS_NOW() (((sys_now_fn_t)0x58be1u)())
#define CALL_SYS_TIMEOUT(ms, h, a) (((sys_timeout_fn_t)0x43b5du)((ms), (h), (a)))
#define CALL_TCPIP_TRY_CB(fn, a) (((tcpip_cb_fn_t)0x3c3c9u)((fn), (a)))
#define CALL_LOG_PRINTF(f, a, b) (((log_printf_fn_t)0x28621u)((f), (a), (b)))
#define CALL_USER_ID() (((user_id_fn_t)0x28781u)())
#define CALL_EVENT_POST(ev) (((event_post_fn_t)0x318d9u)((ev)))
#define CALL_SYNC_TICK() (((sync_tick_fn_t)0x374b1u)())
#define CALL_SYNC_PUSH(a, t, c) (((sync_push_fn_t)0x9041u)((a), (t), (c)))
#define V101_FN __attribute__((section(".text.v101"), noinline, used))
#endif

#include "v104_live.h"

#ifdef YOW_V121
extern void yow_radio_nap(void); /* admin_v112.h, linked into the holes */
#endif

#ifdef YOW_CLIP
/* v107 recorder entry points, linked into dead UART-shell code holes (see clip.c, build.py). */
extern void yow_clip_feed(const int32_t *samples, int32_t count);
extern void yow_clip_minute(void);
extern void yow_clip_flush(void);
extern void yow_clip_idle(void);
#endif

#if defined(YOW_CLIP) || defined(YOW_V112)
#define YOW_ZERO_BYTES sizeof(yow_state_t)
#else
#define YOW_ZERO_BYTES 180u /* v106 state size: keeps the v106 and trap images byte-identical to v106 */
#endif

static inline void v101_init_state_if_needed(void) {
    if (YOW_STATE->magic != Y101_MAGIC) {
        volatile uint8_t *raw = (volatile uint8_t *)YOW_STATE;
        for (uint32_t i = 0; i < YOW_ZERO_BYTES; i++) {
            raw[i] = 0;
        }
        YOW_STATE->sensitive_cached = 1u;
        YOW_STATE->live_period_ms = 200u;
        DMB();
        YOW_STATE->magic = Y101_MAGIC;
    }
}

#if defined(YOW_V112) && defined(HOST_TEST)
#include "admin_v112.h"
#endif

#ifdef YOW_PRESENCE_V111
#ifdef HOST_TEST
#include "presence_v111.h"
#else
/* Linked into the dead UART-shell holes together with the clip recorder (presence_v111.h, clip.c, build.py). */
extern void yow_v111_idle_track(int32_t p_dc, int16_t p_forest);
extern void yow_v111_stay_begin(int32_t base_p, int32_t p_dc);
extern void yow_v111_alive(int32_t p_dc);
extern uint8_t yow_v111_stay_tick(int32_t p_dc, int16_t p_forest);
#ifdef YOW_V125
extern uint8_t yow_v125_partner(const uint8_t *cb, int32_t p_dc);
#endif
#ifdef YOW_V130
extern int yow_v130_presence(void *aura_ctx);
#endif
#if defined(YOW_V124) && !defined(YOW_V125)
#define V124_HOOK_FILE
#include "presence_v111.h"
#else
extern void yow_v111_stay_end(void);
extern uint8_t yow_v111_no_pulse(void);
#endif
#endif
#endif
#ifdef YOW_V126
#include "pump_v126.h"
#endif

V101_FN int yow_presence_hook(
    void *ctx,
    int32_t press_mmhg100,
    void *r2,
    void *r3,
    void *fp
) {
    int ret = CALL_PRESENCE_STEP(ctx, press_mmhg100, r2, r3, fp);
    v101_init_state_if_needed();
    volatile yow_state_t *const st = YOW_STATE;

    const uint8_t *cb = (const uint8_t *)ctx;
    uint32_t sample_count = *(const uint32_t *)cb;
    int16_t baseline_ready = *(const int16_t *)(cb + 0x304);
    int32_t drift = *(const int32_t *)(cb + 0x0c);
    int32_t dc_min = *(const int32_t *)(cb + 0x2b4);
    int32_t dc_max = *(const int32_t *)(cb + 0x2b8);
    int16_t p_forest = *(const int16_t *)(cb + 0x306);
    int32_t stock_pres = *(const int32_t *)(cb + 0x30c);
    int32_t hr2 = *(const int32_t *)(cb + 0x2c8);
    int32_t bcg_amp = *(const int32_t *)(cb + 0x2e8);
    int32_t dp_norm = *(const int32_t *)(cb + 0x2f8);

    if (sample_count >= 11250u) {
        st->boot_warmed = 1u;
    }
    uint8_t stock_now = (stock_pres == 1) ? 1u : 0u;
    uint8_t stock_rising = (stock_now != 0u && st->prev_stock_pres == 0u) ? 1u : 0u;
    uint8_t stock_falling = (stock_now == 0u && st->prev_stock_pres != 0u) ? 1u : 0u;

    int32_t p_dc = press_mmhg100 - drift;
    int32_t base_p = dc_min;
    if (st->cal_anchor_active != 0u && st->cal_empty_p_dc > 0) {
        base_p = st->cal_empty_p_dc;
    }
    int32_t delta_p = (base_p > 0) ? (p_dc - base_p) : 0;
    int32_t dc_span = (dc_min > 0 && dc_max >= dc_min) ? (dc_max - dc_min) : 0;
#ifndef YOW_CLIP
    st->last_delta_p = delta_p;
#endif

    if (ret != 0) {
        v104_nv_load_if_needed();
        v104_apply_pending_key();
        v104_nv_flush_if_dirty();

        uint8_t sp = 1;
        if (CALL_DB_GET(0x117, &sp, 1) == 0) {
            st->sensitive_cached = (sp != 0) ? 1u : 0u;
        } else {
            st->sensitive_cached = 1u;
        }

        if (
            st->cal_anchor_active != 0u
            && st->nv_dirty == 0u
            && baseline_ready != 0
            && dc_min > 0
            && st->fast_in_bed == 0u
            && stock_now == 0u
        ) {
            int32_t diff = dc_min - st->cal_empty_p_dc;
            if (diff >= -80 && diff <= 80) {
                st->cal_anchor_active = 0u;
                st->nv_dirty = 1u;
            }
        }
    }

    int32_t dp_min = st->sensitive_cached ? 300 : 400;
    int16_t p_enter = st->sensitive_cached ? 580 : 650;
    uint8_t req_empty = st->sensitive_cached ? 12u : 18u;
    if (st->cal_enabled != 0u) {
        if (st->dp_enter_min >= 120u && st->dp_enter_min <= 800u) {
            dp_min = (int32_t)st->dp_enter_min;
        }
        if (st->p_forest_enter >= 450u && st->p_forest_enter <= 800u) {
            p_enter = (int16_t)st->p_forest_enter;
        }
        if (st->exit_empty_ticks >= 8u && st->exit_empty_ticks <= 30u) {
            req_empty = st->exit_empty_ticks;
        }
    }

#ifdef YOW_V125
#define V125_SCORE (*(const int16_t *)(cb + 0x306)) /* the score as the stock step left it */
    /* What the mat feels is the partner: no heartbeat of its own counts, neither for getting in nor for staying. */
#ifdef YOW_V126
    /* The mat's own refill is as little a sleeper as the partner is. */
    uint8_t run = v126_run();
    if (run != 0u) {
        v126_air(st, p_dc, press_mmhg100, sample_count);
    }
    uint8_t refill = (st->fast_in_bed == 0u) ? v126_refill(st, press_mmhg100, run, (ret != 0) ? 1u : 0u) : 0u;
    uint8_t partner = (refill != 0u) ? 1u : yow_v125_partner(cb, p_dc);
#else
    uint8_t partner = yow_v125_partner(cb, p_dc);
#endif
    if (partner != 0u) {
        p_forest = 0;
        stock_falling = 0u; /* the stay ends by the count of quiet ticks, never at once */
#ifdef YOW_V128
        /* It may still be the sleeper: a beat put down to the partner breaks the silence that lets a light weight go.
         * Out of bed the count is 0 (yow_v111_stay_end). */
        if (st->partial_hi > V128_SILENCE && V125_SCORE >= V128_BEAT) {
            st->partial_hi &= 0x8Fu;
        }
#endif
    }
#define V125_SLEEPER (partner == 0u)
#else
#define V125_SLEEPER 1
#define V125_SCORE p_forest
#endif

#ifdef YOW_V127
    /* An hour in bed without one clear heartbeat (presence_v111.h): what the mat feels is nobody. */
    uint8_t nobody = 0;
    if (ret != 0 && st->fast_in_bed != 0u) {
        uint32_t n = ((uint32_t)st->partial_hi << 8) | st->partial_cnt;
        if (p_forest > V127_CLEAR) {
            n &= 0xF000u;
        } else if ((n & V127_HOUR) != V127_HOUR) {
            n++;
        } else {
            nobody = 1u;
            p_forest = 0;
        }
        st->partial_cnt = (uint8_t)n;
        st->partial_hi = (uint8_t)(n >> 8);
    }
#define V127_SOMEBODY (nobody == 0u)
#define V127_STAY_SCORE V125_SCORE
#else
#define V127_SOMEBODY 1
#define V127_STAY_SCORE p_forest
#endif

    if (st->fast_in_bed == 0) {
        if (st->boot_warmed == 0u) {
            st->enter_high_cnt = 0;
            st->enter_drop_cnt = 0;
            st->forest_in_cnt = 0;
            if (ret != 0) {
                st->prev_bcg_amp = bcg_amp;
            }
        } else {
            uint8_t enter = 0;
            if ((baseline_ready != 0 || st->cal_anchor_active != 0u) && base_p > 0) {
                if (delta_p >= dp_min) {
                    st->enter_drop_cnt = 0;
                    if (st->enter_high_cnt < 1000u) {
                        st->enter_high_cnt = (uint16_t)(st->enter_high_cnt + 1u);
                    }
                } else if (delta_p < (dp_min - 80)) {
                    if (st->enter_high_cnt > 0u) {
                        uint16_t dc = (uint16_t)(st->enter_drop_cnt + 1u);
                        st->enter_drop_cnt = dc;
                        if (dc > 5u) {
                            st->enter_high_cnt = 0;
                            st->enter_drop_cnt = 0;
                            st->forest_in_cnt = 0;
                        }
                    } else {
                        st->enter_drop_cnt = 0;
                    }
                }
            }

            if (ret != 0) {
                int32_t prev_bcg = st->prev_bcg_amp;
                uint8_t free_decay = 0;
                if (
                    hr2 > 3971
                    && prev_bcg > 148
                    && prev_bcg < 20000000
                    && bcg_amp > 0
                    && bcg_amp < 20000000
                    && ((uint32_t)bcg_amp * 100u) <= ((uint32_t)prev_bcg * 89u)
                ) {
                    free_decay = 1u;
                }

                if (p_forest >= p_enter) {
                    if (free_decay == 0u && st->forest_in_cnt < 255u) {
                        st->forest_in_cnt = (uint8_t)(st->forest_in_cnt + 1u);
                    }
                } else {
                    st->forest_in_cnt = 0;
                }
                st->prev_bcg_amp = bcg_amp;

                if (
                    (baseline_ready != 0 || st->cal_anchor_active != 0u)
                    && base_p > 0
                    && st->enter_high_cnt >= 375u
                    && st->forest_in_cnt >= 2u
                ) {
                    enter = 1u;
                } else if (
                    (baseline_ready != 0 || st->cal_anchor_active != 0u)
                    && base_p > 0
                    && delta_p >= 150
                    && st->forest_in_cnt >= 3u
                    && p_forest >= 680
                ) {
                    enter = 1u;
                }
            }

            if (V125_SLEEPER && stock_rising != 0u && (base_p <= 0 || delta_p >= 120 || dp_norm >= 300)) {
                enter = 1u;
            }

#ifdef YOW_PRESENCE_V111
            if (ret != 0 && enter == 0) {
                yow_v111_idle_track(p_dc, V125_SCORE);
            }
#endif
            if (enter != 0) {
                st->fast_in_bed = 1u;
                st->stock_seen_in_bed = stock_rising;
#ifndef YOW_PRESENCE_V111
                st->exit_ema = 1024u;
#endif
                st->empty_ticks = 0;
                st->dead_ticks = 0;
#ifdef YOW_PRESENCE_V111
                /* Sets exit_ema, clears the entry counters and freezes the empty level of this stay. */
                yow_v111_stay_begin(base_p, p_dc);
#else
                st->enter_high_cnt = 0;
                st->enter_drop_cnt = 0;
                st->forest_in_cnt = 0;
#endif
            }
        }
    } else {
        if (stock_rising != 0u) {
            st->stock_seen_in_bed = 1u;
        }

        if (ret != 0) {
            int32_t prev_bcg = st->prev_bcg_amp;
            uint8_t bcg_quiet = (bcg_amp <= 148) ? 1u : 0u;
            uint8_t bcg_decaying = (
                prev_bcg > 0
                && prev_bcg < 20000000
                && bcg_amp >= 0
                && bcg_amp < 20000000
                && ((uint32_t)bcg_amp * 100u) <= ((uint32_t)prev_bcg * 93u)
            ) ? 1u : 0u;
            st->prev_bcg_amp = bcg_amp;

            if (
                (delta_p >= 180 && p_forest > 200)
                || (delta_p >= 120 && p_forest >= 500)
                || (dp_norm > 250 && p_forest >= 500)
                || (dc_span < 300 && p_forest >= 500)
            ) {
                st->empty_ticks = 0;
                st->dead_ticks = 0;
                uint32_t boost = (p_forest > 768) ? (uint32_t)p_forest : 768u;
                st->exit_ema = (uint16_t)((st->exit_ema + boost) >> 1);
#ifdef YOW_PRESENCE_V111
                yow_v111_alive(p_dc);
            } else if (V125_SLEEPER && yow_v111_stay_tick(p_dc, V127_STAY_SCORE) != 0u && V127_SOMEBODY) {
                /* Weight on the mat, no heartbeat shown: in bed and awake. Nothing counts towards an exit. */
                st->empty_ticks = 0;
                st->dead_ticks = 0;
                stock_falling = 0u;
#endif
            } else if (
                dc_min > 0
                && dc_span >= 300
                && delta_p < 100
                && dp_norm <= 120
                && p_forest < 780
            ) {
                uint32_t pf = (p_forest <= 220)
                    ? ((p_forest > 0) ? (uint32_t)p_forest : 0u)
                    : 60u;
                st->exit_ema =
                    (uint16_t)((820u * (uint32_t)st->exit_ema + 204u * pf) >> 10);
                if (st->empty_ticks < 255u) {
                    st->empty_ticks = (uint8_t)(st->empty_ticks + 1u);
                }
            } else if (
                delta_p < 200
                && (
                    p_forest <= 220
                    || (dp_norm <= 250 && p_forest < 500 && (bcg_quiet != 0u || bcg_decaying != 0u))
                )
            ) {
                uint32_t pf = (p_forest <= 220)
                    ? ((p_forest > 0) ? (uint32_t)p_forest : 0u)
                    : 80u;
                st->exit_ema =
                    (uint16_t)((820u * (uint32_t)st->exit_ema + 204u * pf) >> 10);
                if (st->empty_ticks < 255u) {
                    st->empty_ticks = (uint8_t)(st->empty_ticks + 1u);
                }
            } else if (delta_p >= 200 && p_forest <= 150) {
                uint32_t pf = (p_forest > 0) ? (uint32_t)p_forest : 0u;
                st->exit_ema =
                    (uint16_t)((820u * (uint32_t)st->exit_ema + 204u * pf) >> 10);
                if (st->dead_ticks < 255u) {
                    st->dead_ticks = (uint8_t)(st->dead_ticks + 1u);
                }
            } else {
                uint32_t pf = (p_forest > 0) ? (uint32_t)p_forest : 0u;
                st->exit_ema =
                    (uint16_t)((940u * (uint32_t)st->exit_ema + 84u * pf) >> 10);
            }

            uint8_t req_dead = (st->stock_seen_in_bed != 0)
                ? (uint8_t)(req_empty + 4u)
                : 12u;
            uint16_t quiet_ticks = (uint16_t)st->empty_ticks + (uint16_t)st->dead_ticks;
            if (
                (st->empty_ticks >= req_empty && st->exit_ema <= 180u)
                || (st->dead_ticks >= req_dead && st->exit_ema <= 180u)
                || (delta_p < 200 && quiet_ticks >= req_empty && st->exit_ema <= 180u)
                || (delta_p >= 200 && quiet_ticks >= req_dead && st->exit_ema <= 180u)
                || (st->stock_seen_in_bed != 0u && stock_falling != 0u && p_forest <= 220 && delta_p < 220)
            ) {
                st->fast_in_bed = 0;
                st->stock_seen_in_bed = 0;
                st->empty_ticks = 0;
                st->dead_ticks = 0;
#ifdef YOW_PRESENCE_V111
                /* Hands the empty level of the stay back to the out-of-bed tracker and clears the stay. */
                yow_v111_stay_end();
#else
                st->exit_ema = 0;
                st->enter_high_cnt = 0;
                st->enter_drop_cnt = 0;
                st->forest_in_cnt = 0;
#endif
            }
        }
    }

#ifdef YOW_V126
    /* Someone the stock presence found during the refill still counts as just found when the refill is over. */
    if (refill == 0u || stock_now == 0u)
#endif
    st->prev_stock_pres = stock_now;

    /* Publish 25 Hz DSP state under seqlock for tcpip_thread UDP frames. */
    uint32_t s = st->snap_seq + 1u;
    st->snap_seq = s;
    DMB();
    st->snap_press = press_mmhg100;
    st->snap_p_dc = p_dc;
    st->snap_base_p = base_p;
#ifdef YOW_V125
    /* Live frame version 2: the stock step's movement signal (pft_mvt_dsp) and heartbeat peak (pft_hr_buffer_max),
     * the two that best tell a sleeper from a partner felt through the mattress. They change every 1 and 2 s. */
    st->snap_delta_p = *(const int32_t *)(cb + 0x2e0);
    uint32_t hr_peak = *(const uint32_t *)(cb + 0x2c0);
    st->mic_rms_snap = (uint16_t)((hr_peak > 65535u) ? 65535u : hr_peak);
#else
    st->snap_delta_p = delta_p;
#endif
    st->snap_bcg_amp = bcg_amp;
    st->snap_hr2 = hr2;
    st->snap_dp_norm = dp_norm;
    st->snap_p_forest = V125_SCORE;
    st->snap_flags = (uint8_t)(
        (st->fast_in_bed ? 1u : 0u)
        | (stock_now ? 2u : 0u)
        | (baseline_ready != 0 ? 4u : 0u)
    );
    DMB();
    st->snap_seq = s + 1u;

    return ret;
}

V101_FN int yow_presence_get(void *aura_ctx) {
#ifdef YOW_V130
    return yow_v130_presence(aura_ctx); /* presence_v111.h, in a hole: there is no room here */
#else
    if (YOW_STATE->magic != Y101_MAGIC) {
        return CALL_PRESENCE_GET(aura_ctx);
    }
    return (int)YOW_STATE->fast_in_bed;
#endif
}

V101_FN int yow_wifim_request(uint32_t sync_flags) {
    v101_init_state_if_needed();
    YOW_STATE->saved_sync_flags = sync_flags;
    if (WIFIM_STATE == 4u) {
        YOW_STATE->used_standby = 1u;
        return 0;
    }
    YOW_STATE->used_standby = 0;
    return CALL_WIFIM_REQ();
}

V101_FN int yow_wifim_connect(void) {
    v101_init_state_if_needed();
    if (YOW_STATE->used_standby != 0 && WIFIM_STATE == 4u) {
        v104_request_udp_init();
        return 0;
    }
    int rc = CALL_WIFIM_CONN();
    if (rc == 0) {
        v104_request_udp_init();
    }
    return rc;
}

V101_FN uint32_t yow_get_saved_sync_flags(void) {
    return YOW_STATE->saved_sync_flags;
}

V101_FN int yow_wifim_cleanup(int sync_rc) {
    v101_init_state_if_needed();
    v104_apply_pending_key();
#ifdef YOW_CLIP
    yow_clip_flush();
#endif
#ifdef YOW_V112
    yow_v112_apply();
#endif
    volatile yow_state_t *const st = YOW_STATE;
#ifdef YOW_V131
    st->want_detail = 0u; /* good for one sync; the hub asks again if the minutes did not come */
#endif
#ifdef YOW_V121
    if (st->used_standby == 0u) {
        st->radio_naps = 0u; /* this sync made a new join: every release powers the chip off, power save with it */
    }
#endif

    uint8_t cmd = st->pending_cmd;
    if (cmd != 0u) {
#ifdef YOW_V116
        /* A reboot, Bluetooth window or live stream takes precedence over a simultaneous
         * network change. Drop the staged request instead of moving on an unrelated sync. */
        if (st->wf_dirty) {
            for (uint32_t i = 0; i < sizeof(st->wf_buf); ++i) st->wf_buf[i] = 0u;
            st->wf_dirty = st->wf_n = 0u;
            st->wf_rts = st->wf_ts;
            st->wf_tries = st->wf_d0 = st->wf_d1 = 0u;
            st->wf_rep = 10u; /* V116_WF_INTERRUPTED */
        }
#endif
        st->pending_cmd = 0;
        st->used_standby = 0;
        st->standby_retried = 0;
        if (cmd == 3u) {
            v104_request_udp_init();
            if (st->fallback_dst_ip != 0u && st->has_live_key != 0u) {
                uint32_t now = CALL_SYS_NOW();
                st->live_dst_ip = st->fallback_dst_ip;
                st->live_dst_port = st->fallback_dst_port
                    ? st->fallback_dst_port
                    : YOW_LIVE_UDP_PORT;
                if (st->live_period_ms < 100u || st->live_period_ms > 1000u) {
                    st->live_period_ms = 200u;
                }
                st->live_until_ms = now + 15000u;
                st->live_cap_ms = now + 900000u;
                st->live_active = 1u;
                v104_schedule_timer();
            }
            return 0;
        }
        st->live_active = 0u;
        st->live_until_ms = 0u;
        CALL_WIFIM_RELEASE();
        CALL_WIFIM_DEINIT();
        st->mic_tail_blocks = 20u;
        if (cmd == 1u) {
            return 2;
        }
        if (cmd == 2u) {
            return 3;
        }
    }
#ifdef YOW_V115
    if (cmd == 0u && yow_v115_cleanup(sync_rc) != 0) {
        /* Wi-Fi was left for the change and released: the stock cold retry runs the sync again, on the new
         * network if it was saved and on the old one if not. */
        st->mic_tail_blocks = 20u;
        st->used_standby = 0;
        st->standby_retried = 0;
        SESSION_TS_VAR = 0;
        return 1;
    }
#endif

    uint32_t now = CALL_SYS_NOW();
    uint8_t keep_live = (
        st->live_active != 0u
        && (int32_t)(st->live_until_ms - now) > 0
        && (int32_t)(st->live_cap_ms - now) > 0
    ) ? 1u : 0u;
    if (keep_live == 0u) {
        st->live_active = 0u;
    }

    if (sync_rc == 0 && (st->fast_in_bed == 0 || keep_live != 0u)) {
        v104_request_udp_init();
        st->used_standby = 0;
        st->standby_retried = 0;
#ifdef YOW_V121
        if (keep_live == 0u) {
            yow_radio_nap(); /* idle and empty: the radio may nap from here on */
        }
#endif
        return 0;
    }

    CALL_WIFIM_RELEASE();
    CALL_WIFIM_DEINIT();
    st->mic_tail_blocks = 20u;

    if (sync_rc != 0 && st->used_standby != 0 && st->standby_retried == 0) {
        st->used_standby = 0;
        st->standby_retried = 1u;
        SESSION_TS_VAR = 0;
        return 1;
    }

    st->used_standby = 0;
    st->standby_retried = 0;
    return 0;
}

V101_FN void yow_ble_prestart(int code) {
    if (YOW_STATE->magic == Y101_MAGIC) {
        YOW_STATE->live_active = 0u;
        YOW_STATE->live_until_ms = 0u;
#ifdef YOW_V121
        YOW_STATE->radio_naps = 0u; /* a Bluetooth session can join by itself: that association has not napped */
#endif
    }
    if (WIFIM_STATE >= 2u) {
        CALL_WIFIM_RELEASE();
        CALL_WIFIM_DEINIT();
        if (YOW_STATE->magic == Y101_MAGIC) {
            YOW_STATE->mic_tail_blocks = 20u;
            YOW_STATE->used_standby = 0;
        }
    }
    CALL_LED_SET(code);
}

static inline uint16_t v101_blank_mic_block(void) {
    uint32_t cnt = RMS_CNT_VAR;
    uint32_t sum = RMS_SUM_VAR;
    if (cnt <= 1u || sum < YOW_STATE->last_rms_sum) {
        /* New 1-minute averaging window after 0x8190 reset; keep cnt=1 (safe divisor) and zero energy. */
        YOW_STATE->last_rms_sum = 0u;
        RMS_SUM_VAR = 0u;
        RMS_CNT_VAR = 1u;
    } else {
        RMS_SUM_VAR = YOW_STATE->last_rms_sum;
        RMS_CNT_VAR = cnt - 1u;
    }
    return YOW_STATE->last_quiet_amp;
}

V101_FN uint16_t yow_mic_block(int32_t *samples, int32_t count) {
    v101_init_state_if_needed();
#ifdef YOW_CLIP
    yow_clip_feed(samples, count);
#endif
    uint8_t wifi_busy = (YOW_STATE->fast_in_bed != 0 && WIFIM_STATE >= 2u) ? 1u : 0u;

    if (wifi_busy != 0) {
        YOW_STATE->mic_tail_blocks = 20u;
        return v101_blank_mic_block();
    }

    if (YOW_STATE->mic_tail_blocks > 0u) {
        YOW_STATE->mic_tail_blocks = (uint8_t)(YOW_STATE->mic_tail_blocks - 1u);
        return v101_blank_mic_block();
    }

#if defined(YOW_CLIP)
    if (WIFIM_STATE < 2u) {
        yow_clip_idle();
    }
#elif defined(YOW_IDLE_HEAP)
    if (WIFIM_STATE < 2u) {
        uint32_t heap = HEAP_FREE_VAR;
        YOW_STATE->idle_heap_last = heap;
        if (YOW_STATE->idle_heap_min == 0u || heap < YOW_STATE->idle_heap_min) {
            YOW_STATE->idle_heap_min = heap;
        }
    }
#endif
    YOW_STATE->last_rms_sum = RMS_SUM_VAR;
    uint16_t amp = CALL_MIC_BLOCK(samples, count);
    if (YOW_STATE->last_quiet_amp == 0u) {
        YOW_STATE->last_quiet_amp = amp;
    } else {
        YOW_STATE->last_quiet_amp =
            (uint16_t)((3u * (uint32_t)YOW_STATE->last_quiet_amp + (uint32_t)amp) >> 2);
    }
#ifndef YOW_V125
    YOW_STATE->mic_rms_snap = amp;
#endif

    uint32_t peak = YOW_STATE->mic_peak_cur;
    for (int32_t i = 0; i < count; i++) {
        int32_t v = samples[i];
        uint32_t a = (uint32_t)(v < 0 ? -v : v);
        if (a > peak) {
            peak = a;
        }
    }
    YOW_STATE->mic_peak_cur = peak;
    if (++YOW_STATE->mic_peak_blocks >= 400u) {
        YOW_STATE->mic_peak_last = peak;
        YOW_STATE->mic_peak_cur = 0u;
        YOW_STATE->mic_peak_blocks = 0u;
    }
    return amp;
}

enum { YOW_EVENT_ASLEEP = 0x4Cu, YOW_EVENT_AWAKE = 0x4Du };

V101_FN void yow_put_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

/* Replaces the debug printf in the minute record builder (still_awake: 1 = awake). */
V101_FN void yow_sleep_flag_hook(const char *fmt, uint32_t still_awake, uint32_t ts) {
    CALL_LOG_PRINTF(fmt, still_awake, ts);
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC) {
        return;
    }
#ifdef YOW_CLIP
    yow_clip_minute();
#endif
    if (st->fast_in_bed == 0u) {
        st->sleep_sent = 0u;
        return;
    }
    uint8_t asleep = (uint8_t)((still_awake & 1u) == 0u);
#ifdef YOW_PRESENCE_V111
    /* Weight on the mat with no heartbeat for a while is awake, whatever the stock flag says. */
    if (yow_v111_no_pulse() != 0u) {
        asleep = 0u;
    }
#endif
    if (asleep == st->sleep_sent) {
        return;
    }
    st->sleep_sent = asleep;

    uint32_t ev[6];
    for (uint32_t i = 0; i < 6u; i++) {
        ev[i] = 0u;
    }
    uint8_t *b = (uint8_t *)ev;
    yow_put_u32(b, ts);
    yow_put_u32(b + 4, CALL_USER_ID());
    b[8] = asleep ? YOW_EVENT_ASLEEP : YOW_EVENT_AWAKE;
    /* v106: evidence rides in the value field; formatted later by yow_event_body. */
    yow_put_u32(b + 9, (ASLEEP_PROBA_VAR & 0xFFFFu) | ((WOKEUP_PROBA_VAR & 0xFFFFu) << 16));
    yow_put_u32(b + 13, ts + 0xB4u);
    CALL_EVENT_POST(b);
    CALL_SYNC_PUSH(5u, CALL_SYNC_TICK(), 0xFFFFFFFFu);
}

/* Body of the v2/event request for types 76/77 (stock yields the default body for them).
 * Called through a wrapper that replaces the formatter's "unhandled type" exit.
 * Keys: a = asleep_forest_proba, w = wokeup_forest_proba (0..1024, from the event moment),
 * hf = heap bytes free now, hm = heap minimum ever free, mp = microphone peak |sample|.
 * v108 (YOW_IDLE_HEAP) adds fi = last and mi = smallest heap bytes free sampled with Wi-Fi down (0 = none yet).
 * v109 (YOW_CLIP) sends fi and sc instead of fi and mi (the request string has no room for a seventh key):
 * sc = largest drop of the free heap below an idle sample seen since boot, in bytes (0 = none yet), and
 * hm = lowest free heap since the last idle sample (the recorder rewrites the allocator's low-water mark).
 * The request string must stay <= 254 chars: 113 fixed + the url-encoded body (see test_v107.py). */
V101_FN int yow_event_body(const uint8_t *ev, char *buf, uint32_t len) {
    uint8_t type = ev[8];
    if (type != YOW_EVENT_ASLEEP && type != YOW_EVENT_AWAKE) {
        return 0;
    }
    uint32_t v = (uint32_t)ev[9] | ((uint32_t)ev[10] << 8) | ((uint32_t)ev[11] << 16) | ((uint32_t)ev[12] << 24);
    uint32_t mp = YOW_STATE->mic_peak_cur;
    if (YOW_STATE->mic_peak_last > mp) {
        mp = YOW_STATE->mic_peak_last;
    }
#if defined(YOW_CLIP)
    return CALL_SNPRINTF(
        buf, len, "{\"a\":%u,\"w\":%u,\"hf\":%u,\"hm\":%u,\"mp\":%u,\"fi\":%u,\"sc\":%u}",
        (unsigned)(v & 0xFFFFu), (unsigned)(v >> 16), (unsigned)HEAP_FREE_VAR,
        (unsigned)HEAP_MIN_VAR, (unsigned)mp, (unsigned)YOW_STATE->idle_last8 << 3,
        (unsigned)YOW_STATE->sync_cost8 << 3
    );
#elif defined(YOW_IDLE_HEAP)
    return CALL_SNPRINTF(
        buf, len, "{\"a\":%u,\"w\":%u,\"hf\":%u,\"hm\":%u,\"mp\":%u,\"fi\":%u,\"mi\":%u}",
        (unsigned)(v & 0xFFFFu), (unsigned)(v >> 16), (unsigned)HEAP_FREE_VAR,
        (unsigned)HEAP_MIN_VAR, (unsigned)mp, (unsigned)YOW_STATE->idle_heap_last,
        (unsigned)YOW_STATE->idle_heap_min
    );
#else
    return CALL_SNPRINTF(
        buf, len, "{\"a\":%u,\"w\":%u,\"hf\":%u,\"hm\":%u,\"mp\":%u}",
        (unsigned)(v & 0xFFFFu), (unsigned)(v >> 16), (unsigned)HEAP_FREE_VAR,
        (unsigned)HEAP_MIN_VAR, (unsigned)mp
    );
#endif
}
