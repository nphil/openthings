/* WSM02 v126: the mat's own pump is nobody (bug B41). Included by v101_features.c.
 *
 * Stock's daily run tops an empty mat below 30 mmHg up to 40, once, from noon on. The new air passes the entry limit, and
 * the noise of the pump can look like a heartbeat for a moment: a mat reported someone in an empty bed 11 s
 * after the refill began, and the air then weighed like a person without a heartbeat, which holds a stay for an hour.
 *
 * Out of bed, for 5 minutes from the start of the run: nobody gets in while stock still works on the pressure, or on
 * less pressure than the run can leave plus the smallest sleeper. A sleeper takes the mat over that at once, and stock
 * ends the refill at 40 mmHg whoever pressed it there. The 5 minutes never start over while runs follow each other, so
 * a mat that leaks and pumps again and again hides nobody for longer.
 * In and out of bed: the empty level the weight is measured from follows the air (v126_air).
 * Not covered: a run to 150 mmHg (never seen on a mat) that stock breaks off half way because it takes the pump for
 * someone itself; that enters as in 125.
 *
 * Stock keeps the start and the state of the run; pump_ticks (yow_state.h, out of bed only) counts the 5 minutes.
 * Units: 0.01 mmHg, 250 calls a second, one tick = 1 s (126 and 127 were written for 125 and 2 s, so there the 5 minutes
 * are 2.5; that covers a refill and its echo, and 128 keeps it). */
#ifndef PUMP_V126_H
#define PUMP_V126_H

#include "yow_state.h"

enum {
    V126_RUN_S = 300,       /* a refill takes about 12 s and echoes in the score for a minute; the rare run to 150 mmHg,
                             * a minute's wait and the release about 4 minutes */
    V126_RUN_TICKS = 151,   /* the same as pump_ticks, which stops at 1 */
    V126_RUN_LEVEL = 4000,  /* where stock ends both */
    V126_SLEEPER = 400      /* the smallest weight that counts as someone (V111_FLOOR) */
};

/* State of stock's pressure control (0x96F4, written by the acquisition task at 0x7FD2): in the daily run 3 pumping, 9
 * waiting, 4 letting air out. Stock starts it on an empty bed only and stops it when its own, slower presence sees
 * someone. The other states (1 and 2 for a mat nearly flat or far too full, 5 to 8 after a start) also run with someone
 * on the mat. The start of the last run, in seconds, is written at 0x9A52; 0 = none since the mat started. */
#ifdef HOST_TEST
extern uint8_t host_pump_state;
extern uint32_t host_pump_start;
#define PUMP_STATE host_pump_state
#define PUMP_START host_pump_start
#else
#define PUMP_STATE (*(const volatile uint8_t *)0x1fff0d66u)
#define PUMP_START (*(const volatile uint32_t *)0x1fff2db4u)
#endif
#ifndef CALL_EPOCH
#define CALL_EPOCH() (((uint32_t (*)(void))0x553e1u)())
#endif

/* 1 for V126_RUN_S from the start of the daily run. */
static inline uint8_t v126_run(void) {
    uint32_t start = PUMP_START;
    return (start != 0u && CALL_EPOCH() - start < V126_RUN_S) ? 1u : 0u;
}

/* During the run, every call before the entry and exit rules. While the pump works, the empty level goes after the
 * pressure by 0.01 mmHg in five of twelve calls, 1.04 mmHg a second: a little less than the pump adds (1.07 to 1.30 in five
 * refills). So it cannot take the weight of someone who gets in meanwhile for air, however slowly they do; what it lags,
 * under 4 mmHg, yow_v111_idle_track catches up. Never past where the refill ends, and in bed only once the weight counts
 * as gone (the limit of yow_v111_stay_tick). */
LIVE_NOINLINE void v126_air(volatile yow_state_t *st, int32_t p_dc, int32_t press, uint32_t call) {
#ifdef YOW_V128
    if (PUMP_STATE != 3u || call % 12u > 4u) { /* 250 calls a second: 126 and 127 rise 2.08 mmHg a second, over the pump */
#else
    if (PUMP_STATE != 3u || call % 6u == 0u) {
#endif
        return;
    }
    volatile uint16_t *level = &st->idle_ref;
    int32_t gone = 65535;
    if (st->fast_in_bed != 0u) {
        level = &st->stay_ref;
        gone = (int32_t)(st->stay_lie >> 2);
        if (gone < V126_SLEEPER) {
            gone = V126_SLEEPER;
        }
    }
    int32_t ref = *level;
    if (ref != 0 && p_dc > ref && p_dc - ref < gone && ref < p_dc - press + V126_RUN_LEVEL) {
        *level = (uint16_t)(ref + 1);
    }
}

/* Every call out of bed: 1 while the run explains the weight on the mat. */
static inline uint8_t v126_refill(volatile yow_state_t *st, int32_t press, uint8_t run, uint8_t tick) {
    if (run == 0u) {
        st->pump_ticks = 0;
        return 0;
    }
    uint8_t left = st->pump_ticks;
    if (left == 0u) {
        left = V126_RUN_TICKS;
    }
    if (tick != 0u && left > 1u) {
        left = (uint8_t)(left - 1u);
    }
    st->pump_ticks = left;
    if (left == 1u) {
        return 0;
    }
    uint8_t s = PUMP_STATE;
    return (s == 3u || s == 4u || s == 9u || press < V126_RUN_LEVEL + V126_SLEEPER) ? 1u : 0u;
}

#endif
