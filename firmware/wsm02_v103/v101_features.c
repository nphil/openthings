/* WSM02 v103 low-latency automation presence, Wi-Fi standby, remote cmds, and mic blanker. */
#include <stddef.h>
#include <stdint.h>

#ifdef HOST_TEST
typedef struct {
    uint32_t magic;
    uint8_t fast_in_bed;
    uint8_t stock_seen_in_bed;
    uint8_t used_standby;
    uint8_t standby_retried;
    uint8_t sensitive_cached;
    uint8_t mic_tail_blocks;
    uint8_t forest_in_cnt;
    uint8_t empty_ticks;
    uint16_t enter_high_cnt;
    uint16_t enter_drop_cnt;
    uint16_t exit_ema;
    uint16_t last_quiet_amp;
    uint32_t last_rms_sum;
    int32_t last_delta_p;
    uint32_t saved_sync_flags;
    uint8_t dead_ticks;
    uint8_t prev_stock_pres;
    uint8_t boot_warmed;
    uint8_t pending_cmd;
    int32_t prev_bcg_amp;
} yow_state_t;

extern yow_state_t host_yow_state;
extern uint8_t host_wifim_state;
extern uint32_t host_session_ts;
extern uint32_t host_rms_sum;
extern uint32_t host_rms_cnt;

int host_db_get(uint16_t id, void *buf, uint16_t len);
int host_presence_step(void *ctx, int32_t press_mmhg100, void *r2, void *r3, void *fp);
int host_presence_get(void *aura_ctx);
int host_wifim_req(void);
int host_wifim_conn(void);
void host_wifim_release(void);
void host_wifim_deinit(void);
void host_led_set(int code);
uint16_t host_mic_block(int32_t *samples, int32_t count);

#define YOW_STATE (&host_yow_state)
#define WIFIM_STATE (host_wifim_state)
#define SESSION_TS_VAR (host_session_ts)
#define RMS_SUM_VAR (host_rms_sum)
#define RMS_CNT_VAR (host_rms_cnt)
#define CALL_DB_GET(id, p, l) host_db_get((id), (p), (l))
#define CALL_PRESENCE_STEP(a, b, c, d, e) host_presence_step((a), (b), (c), (d), (e))
#define CALL_PRESENCE_GET(a) host_presence_get((a))
#define CALL_WIFIM_REQ() host_wifim_req()
#define CALL_WIFIM_CONN() host_wifim_conn()
#define CALL_WIFIM_RELEASE() host_wifim_release()
#define CALL_WIFIM_DEINIT() host_wifim_deinit()
#define CALL_LED_SET(c) host_led_set((c))
#define CALL_MIC_BLOCK(s, n) host_mic_block((s), (n))
#define V101_FN static inline __attribute__((unused))
#else
typedef int (*db_get_fn_t)(uint16_t, void *, uint16_t);
typedef int (*presence_step_fn_t)(void *, int32_t, void *, void *, void *);
typedef int (*presence_get_fn_t)(void *);
typedef int (*void_int_fn_t)(void);
typedef void (*void_void_fn_t)(void);
typedef void (*led_fn_t)(int);
typedef uint16_t (*mic_block_fn_t)(int32_t *, int32_t);

typedef struct {
    uint32_t magic;
    uint8_t fast_in_bed;
    uint8_t stock_seen_in_bed;
    uint8_t used_standby;
    uint8_t standby_retried;
    uint8_t sensitive_cached;
    uint8_t mic_tail_blocks;
    uint8_t forest_in_cnt;
    uint8_t empty_ticks;
    uint16_t enter_high_cnt;
    uint16_t enter_drop_cnt;
    uint16_t exit_ema;
    uint16_t last_quiet_amp;
    uint32_t last_rms_sum;
    int32_t last_delta_p;
    uint32_t saved_sync_flags;
    uint8_t dead_ticks;
    uint8_t prev_stock_pres;
    uint8_t boot_warmed;
    uint8_t pending_cmd;
    int32_t prev_bcg_amp;
} yow_state_t;

#define YOW_STATE ((volatile yow_state_t *)0x1fff5c68u)
#define WIFIM_STATE (*(volatile uint8_t *)0x1fff4694u)
#define SESSION_TS_VAR (*(volatile uint32_t *)0x1fff374cu)
#define RMS_SUM_VAR (*(volatile uint32_t *)0x1fff2d40u)
#define RMS_CNT_VAR (*(volatile uint32_t *)0x1fff2d3cu)

#define CALL_DB_GET(id, p, l) (((db_get_fn_t)0x5308fu)((id), (p), (l)))
#define CALL_PRESENCE_STEP(a, b, c, d, e) \
    (((presence_step_fn_t)0x458cdu)((a), (b), (c), (d), (e)))
#define CALL_PRESENCE_GET(a) (((presence_get_fn_t)0x5965fu)((a)))
#define CALL_WIFIM_REQ() (((void_int_fn_t)0x2bea5u)())
#define CALL_WIFIM_CONN() (((void_int_fn_t)0x2c7d9u)())
#define CALL_WIFIM_RELEASE() (((void_void_fn_t)0x2c75du)())
#define CALL_WIFIM_DEINIT() (((void_void_fn_t)0x2becdu)())
#define CALL_LED_SET(c) (((led_fn_t)0x32815u)((c)))
#define CALL_MIC_BLOCK(s, n) (((mic_block_fn_t)0x5a3cbu)((s), (n)))
#define V101_FN __attribute__((section(".text.v101"), noinline))
#endif

_Static_assert(sizeof(yow_state_t) <= 64, "yow_state_t exceeds 64-byte slot");
_Static_assert(offsetof(yow_state_t, pending_cmd) == 35, "pending_cmd offset mismatch");

enum { Y101_MAGIC = 0x31303159u }; /* 'Y','1','0','1' */

static inline void v101_init_state_if_needed(void) {
    if (YOW_STATE->magic != Y101_MAGIC) {
        volatile uint8_t *raw = (volatile uint8_t *)YOW_STATE;
        for (uint32_t i = 0; i < sizeof(yow_state_t); i++) {
            raw[i] = 0;
        }
        YOW_STATE->magic = Y101_MAGIC;
        YOW_STATE->sensitive_cached = 1;
    }
}

V101_FN int yow_presence_hook(
    void *ctx,
    int32_t press_mmhg100,
    void *r2,
    void *r3,
    void *fp
) {
    int ret = CALL_PRESENCE_STEP(ctx, press_mmhg100, r2, r3, fp);
    v101_init_state_if_needed();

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
        YOW_STATE->boot_warmed = 1u;
    }
    uint8_t stock_now = (stock_pres == 1) ? 1u : 0u;
    uint8_t stock_rising = (stock_now != 0u && YOW_STATE->prev_stock_pres == 0u) ? 1u : 0u;
    uint8_t stock_falling = (stock_now == 0u && YOW_STATE->prev_stock_pres != 0u) ? 1u : 0u;

    int32_t p_dc = press_mmhg100 - drift;
    int32_t delta_p = (dc_min > 0) ? (p_dc - dc_min) : 0;
    int32_t dc_span = (dc_min > 0 && dc_max >= dc_min) ? (dc_max - dc_min) : 0;
    YOW_STATE->last_delta_p = delta_p;

    if (ret != 0) {
        uint8_t sp = 1;
        if (CALL_DB_GET(0x117, &sp, 1) == 0) {
            YOW_STATE->sensitive_cached = (sp != 0) ? 1u : 0u;
        } else {
            YOW_STATE->sensitive_cached = 1u;
        }
    }

    if (YOW_STATE->fast_in_bed == 0) {
        if (YOW_STATE->boot_warmed == 0u) {
            YOW_STATE->enter_high_cnt = 0;
            YOW_STATE->enter_drop_cnt = 0;
            YOW_STATE->forest_in_cnt = 0;
            if (ret != 0) {
                YOW_STATE->prev_bcg_amp = bcg_amp;
            }
        } else {
            uint8_t enter = 0;
            if (baseline_ready != 0 && dc_min > 0) {
                int32_t dp_min = YOW_STATE->sensitive_cached ? 300 : 400;

                if (delta_p >= dp_min) {
                    YOW_STATE->enter_drop_cnt = 0;
                    if (YOW_STATE->enter_high_cnt < 1000u) {
                        YOW_STATE->enter_high_cnt = (uint16_t)(YOW_STATE->enter_high_cnt + 1u);
                    }
                } else if (delta_p < (dp_min - 80)) {
                    if (YOW_STATE->enter_high_cnt > 0u) {
                        uint16_t dc = (uint16_t)(YOW_STATE->enter_drop_cnt + 1u);
                        YOW_STATE->enter_drop_cnt = dc;
                        if (dc > 5u) {
                            YOW_STATE->enter_high_cnt = 0;
                            YOW_STATE->enter_drop_cnt = 0;
                            YOW_STATE->forest_in_cnt = 0;
                        }
                    } else {
                        YOW_STATE->enter_drop_cnt = 0;
                    }
                }
            }

            if (ret != 0) {
                int16_t p_enter = YOW_STATE->sensitive_cached ? 580 : 650;
                int32_t prev_bcg = YOW_STATE->prev_bcg_amp;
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
                    if (free_decay == 0u && YOW_STATE->forest_in_cnt < 255u) {
                        YOW_STATE->forest_in_cnt = (uint8_t)(YOW_STATE->forest_in_cnt + 1u);
                    }
                } else {
                    YOW_STATE->forest_in_cnt = 0;
                }
                YOW_STATE->prev_bcg_amp = bcg_amp;

                if (
                    baseline_ready != 0
                    && dc_min > 0
                    && YOW_STATE->enter_high_cnt >= 375u
                    && YOW_STATE->forest_in_cnt >= 2u
                ) {
                    enter = 1u;
                } else if (
                    baseline_ready != 0
                    && dc_min > 0
                    && delta_p >= 150
                    && YOW_STATE->forest_in_cnt >= 3u
                    && p_forest >= 680
                ) {
                    enter = 1u;
                }
            }

            if (stock_rising != 0u && (dc_min <= 0 || delta_p >= 120 || dp_norm >= 300)) {
                enter = 1u;
            }

            if (enter != 0) {
                YOW_STATE->fast_in_bed = 1u;
                YOW_STATE->stock_seen_in_bed = stock_rising;
                YOW_STATE->exit_ema = 1024u;
                YOW_STATE->empty_ticks = 0;
                YOW_STATE->dead_ticks = 0;
                YOW_STATE->enter_high_cnt = 0;
                YOW_STATE->enter_drop_cnt = 0;
                YOW_STATE->forest_in_cnt = 0;
            }
        }
    } else {
        if (stock_rising != 0u) {
            YOW_STATE->stock_seen_in_bed = 1u;
        }

        if (ret != 0) {
            int32_t prev_bcg = YOW_STATE->prev_bcg_amp;
            uint8_t bcg_quiet = (bcg_amp <= 148) ? 1u : 0u;
            uint8_t bcg_decaying = (
                prev_bcg > 0
                && prev_bcg < 20000000
                && bcg_amp >= 0
                && bcg_amp < 20000000
                && ((uint32_t)bcg_amp * 100u) <= ((uint32_t)prev_bcg * 93u)
            ) ? 1u : 0u;
            YOW_STATE->prev_bcg_amp = bcg_amp;

            if (
                (delta_p >= 180 && p_forest > 200)
                || (delta_p >= 120 && p_forest >= 500)
                || (dp_norm > 250 && p_forest >= 500)
                || (dc_span < 300 && p_forest >= 500)
            ) {
                YOW_STATE->empty_ticks = 0;
                YOW_STATE->dead_ticks = 0;
                uint32_t boost = (p_forest > 768) ? (uint32_t)p_forest : 768u;
                YOW_STATE->exit_ema = (uint16_t)((YOW_STATE->exit_ema + boost) >> 1);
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
                YOW_STATE->exit_ema =
                    (uint16_t)((820u * (uint32_t)YOW_STATE->exit_ema + 204u * pf) >> 10);
                if (YOW_STATE->empty_ticks < 255u) {
                    YOW_STATE->empty_ticks = (uint8_t)(YOW_STATE->empty_ticks + 1u);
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
                YOW_STATE->exit_ema =
                    (uint16_t)((820u * (uint32_t)YOW_STATE->exit_ema + 204u * pf) >> 10);
                if (YOW_STATE->empty_ticks < 255u) {
                    YOW_STATE->empty_ticks = (uint8_t)(YOW_STATE->empty_ticks + 1u);
                }
            } else if (delta_p >= 200 && p_forest <= 150) {
                uint32_t pf = (p_forest > 0) ? (uint32_t)p_forest : 0u;
                YOW_STATE->exit_ema =
                    (uint16_t)((820u * (uint32_t)YOW_STATE->exit_ema + 204u * pf) >> 10);
                if (YOW_STATE->dead_ticks < 255u) {
                    YOW_STATE->dead_ticks = (uint8_t)(YOW_STATE->dead_ticks + 1u);
                }
            } else {
                uint32_t pf = (p_forest > 0) ? (uint32_t)p_forest : 0u;
                YOW_STATE->exit_ema =
                    (uint16_t)((940u * (uint32_t)YOW_STATE->exit_ema + 84u * pf) >> 10);
            }

            uint8_t req_empty = YOW_STATE->sensitive_cached ? 12u : 18u;
            uint8_t req_dead = (YOW_STATE->stock_seen_in_bed != 0)
                ? (YOW_STATE->sensitive_cached ? 16u : 22u)
                : 12u;
            uint16_t quiet_ticks = (uint16_t)YOW_STATE->empty_ticks + (uint16_t)YOW_STATE->dead_ticks;
            if (
                (YOW_STATE->empty_ticks >= req_empty && YOW_STATE->exit_ema <= 180u)
                || (YOW_STATE->dead_ticks >= req_dead && YOW_STATE->exit_ema <= 180u)
                || (delta_p < 200 && quiet_ticks >= req_empty && YOW_STATE->exit_ema <= 180u)
                || (delta_p >= 200 && quiet_ticks >= req_dead && YOW_STATE->exit_ema <= 180u)
                || (YOW_STATE->stock_seen_in_bed != 0u && stock_falling != 0u && p_forest <= 220 && delta_p < 220)
            ) {
                YOW_STATE->fast_in_bed = 0;
                YOW_STATE->stock_seen_in_bed = 0;
                YOW_STATE->empty_ticks = 0;
                YOW_STATE->dead_ticks = 0;
                YOW_STATE->exit_ema = 0;
                YOW_STATE->enter_high_cnt = 0;
                YOW_STATE->enter_drop_cnt = 0;
                YOW_STATE->forest_in_cnt = 0;
            }
        }
    }

    YOW_STATE->prev_stock_pres = stock_now;
    return ret;
}

V101_FN int yow_presence_get(void *aura_ctx) {
    if (YOW_STATE->magic != Y101_MAGIC) {
        return CALL_PRESENCE_GET(aura_ctx);
    }
    return (int)YOW_STATE->fast_in_bed;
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
    if (YOW_STATE->magic == Y101_MAGIC && YOW_STATE->used_standby != 0 && WIFIM_STATE == 4u) {
        return 0;
    }
    return CALL_WIFIM_CONN();
}

V101_FN uint32_t yow_get_saved_sync_flags(void) {
    return YOW_STATE->saved_sync_flags;
}

V101_FN int yow_wifim_cleanup(int sync_rc) {
    v101_init_state_if_needed();
    uint8_t cmd = YOW_STATE->pending_cmd;
    if (cmd != 0u) {
        YOW_STATE->pending_cmd = 0;
        YOW_STATE->used_standby = 0;
        YOW_STATE->standby_retried = 0;
        CALL_WIFIM_RELEASE();
        CALL_WIFIM_DEINIT();
        YOW_STATE->mic_tail_blocks = 20u;
        if (cmd == 1u) {
            return 2;
        }
        if (cmd == 2u) {
            return 3;
        }
    }

    if (sync_rc == 0 && YOW_STATE->fast_in_bed == 0) {
        YOW_STATE->used_standby = 0;
        YOW_STATE->standby_retried = 0;
        return 0;
    }

    CALL_WIFIM_RELEASE();
    CALL_WIFIM_DEINIT();
    YOW_STATE->mic_tail_blocks = 20u;

    if (sync_rc != 0 && YOW_STATE->used_standby != 0 && YOW_STATE->standby_retried == 0) {
        YOW_STATE->used_standby = 0;
        YOW_STATE->standby_retried = 1u;
        SESSION_TS_VAR = 0;
        return 1;
    }

    YOW_STATE->used_standby = 0;
    YOW_STATE->standby_retried = 0;
    return 0;
}

V101_FN void yow_ble_prestart(int code) {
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
    uint8_t wifi_busy = (YOW_STATE->fast_in_bed != 0 && WIFIM_STATE >= 2u) ? 1u : 0u;

    if (wifi_busy != 0) {
        YOW_STATE->mic_tail_blocks = 20u;
        return v101_blank_mic_block();
    }

    if (YOW_STATE->mic_tail_blocks > 0u) {
        YOW_STATE->mic_tail_blocks = (uint8_t)(YOW_STATE->mic_tail_blocks - 1u);
        return v101_blank_mic_block();
    }

    YOW_STATE->last_rms_sum = RMS_SUM_VAR;
    uint16_t amp = CALL_MIC_BLOCK(samples, count);
    if (YOW_STATE->last_quiet_amp == 0u) {
        YOW_STATE->last_quiet_amp = amp;
    } else {
        YOW_STATE->last_quiet_amp =
            (uint16_t)((3u * (uint32_t)YOW_STATE->last_quiet_amp + (uint32_t)amp) >> 2);
    }
    return amp;
}
