/* WSM02 v111 presence exit: the mat calls someone away only when their weight is gone.
 *
 * Included by clip.c in the image (so the code is linked into the dead UART-shell holes, the extension
 * area has no room left) and by v101_features.c in the host test build.
 *
 * Units: pressure in 0.01 mmHg, in the p_dc domain of the stock presence code. One tick = 2 s
 * (the stock step returns non-zero once per 250 samples at 125 Hz).
 *
 * Out of bed the hook learns the empty level of the mat (idle_ref). Entering a bed freezes it as
 * stay_ref, so load = p_dc - stay_ref is the weight on the mat during this stay. stay_lie follows the
 * load while someone is shown alive on the mat (heartbeat score above 200); it falls fast and rises
 * slowly. The weight counts as gone when load < max(V111_FLOOR, stay_lie / 4). While the weight is not
 * gone and no heartbeat is shown, the person is propped up or lying awake: the hook holds every exit
 * counter at zero. After V111_PARTIAL_MAX ticks without one heartbeat score above 200 the hold ends,
 * so an empty level that moved during the stay cannot keep the bed occupied for ever.
 *
 * 124 (YOW_V124): little weight is not enough to call someone away. Someone lying on the edge of the mat
 * leaves 2 to 5 mmHg on it, but still shows a heartbeat score of 60 to 310; an empty mat shows under 50.
 * Below the weight limit a score of V124_NOBODY or more holds the stay like weight does, for up to an hour after the
 * last score above 200. A partner in the bed can be felt on the empty mat at the same scores, so then the exit may
 * come late; the mat cannot tell the two apart.
 *
 * State (see yow_state.h): in bed partial_cnt/partial_hi (tick count), stay_ref, stay_lie; out of bed
 * idle_ref and idle_hold (ticks the empty level has looked different). */
#ifndef PRESENCE_V111_H
#define PRESENCE_V111_H

#include "yow_state.h"

#define V111_FN __attribute__((used, noinline))

enum {
    V111_FLOOR = 400,         /* smallest weight (0.01 mmHg) that still counts as someone on the mat */
    V111_STEP = 400,          /* an empty level change below this is followed slowly; a bigger jump waits */
    V111_ADOPT_TICKS = 30,    /* ticks of "nobody alive" before a bigger jump is taken as the new empty level */
    V111_PARTIAL_MAX = 1800,  /* ticks (60 min) of weight without any heartbeat before the hold ends */
    V111_ASLEEP_BLOCK = 8,    /* ticks of weight without heartbeat after which "asleep" is not claimed */
    V124_PARTIAL_MAX = 1792,  /* 124: V111_PARTIAL_MAX as a number that takes less code (59.7 min) */
    V124_NOBODY = 50          /* heartbeat score an empty mat stays under */
};

static inline uint16_t v111_partial_get(volatile yow_state_t *st) {
    return (uint16_t)(((uint16_t)st->partial_hi << 8) | st->partial_cnt);
}

static inline void v111_partial_set(volatile yow_state_t *st, uint16_t v) {
    st->partial_cnt = (uint8_t)v;
    st->partial_hi = (uint8_t)(v >> 8);
}

/* On leaving bed (the exit logic has already cleared fast_in_bed and the exit counters): hand this stay's
 * empty level back to the out-of-bed tracker and clear the stay. In the image 124 builds this function and the
 * next into the hook's file (V124_HOOK_FILE) and the rest into the holes, which have no room for all. */
#if !defined(YOW_V124) || defined(V124_HOOK_FILE) || defined(HOST_TEST)
#ifdef V124_HOOK_FILE
#define V124_FN static inline
#else
#define V124_FN V111_FN
#endif
V124_FN void yow_v111_stay_end(void) {
    volatile yow_state_t *const st = YOW_STATE;
    st->idle_ref = st->stay_ref;
    st->stay_ref = 0;
    st->stay_lie = 0;
    v111_partial_set(st, 0);
}

/* 1 when weight has been on the mat for a while with no heartbeat: awake, whatever the stock flag says. */
V124_FN uint8_t yow_v111_no_pulse(void) {
    return (v111_partial_get(YOW_STATE) >= V111_ASLEEP_BLOCK) ? 1u : 0u;
}
#endif

#ifndef V124_HOOK_FILE
/* Out of bed, once per tick (not on the tick that enters bed): follow the empty level. */
V111_FN void yow_v111_idle_track(int32_t p_dc, int16_t p_forest) {
    volatile yow_state_t *const st = YOW_STATE;
    if (p_dc <= 0 || p_dc > 65535) {
        return;
    }
    if (p_forest > 150) {
        st->idle_hold = 0;
        return;
    }
    int32_t ref = st->idle_ref;
    if (ref == 0) {
        st->idle_ref = (uint16_t)p_dc;
        st->idle_hold = 0;
        return;
    }
    int32_t diff = p_dc - ref;
    if (diff < 0) {
        ref += (diff - 3) >> 2;
        st->idle_hold = 0;
    } else if (diff <= V111_STEP) {
        ref += diff / 16;
        st->idle_hold = 0;
    } else {
        if (st->idle_hold < 255u) {
            st->idle_hold = (uint8_t)(st->idle_hold + 1u);
        }
        if (st->idle_hold >= V111_ADOPT_TICKS) {
            ref += diff / 8;
        }
    }
    st->idle_ref = (uint16_t)ref;
}

/* On entering bed (the entry logic has already set fast_in_bed and the exit counters): start the exit
 * score, clear the entry counters and freeze the empty level for this stay. Without a learned level
 * (boot with someone in bed) the stock baseline stands in; 0 = no reference, the stay then exits by the
 * build 110 rules. */
V111_FN void yow_v111_stay_begin(int32_t base_p, int32_t p_dc) {
    volatile yow_state_t *const st = YOW_STATE;
    uint16_t ref = st->idle_ref;
    if (ref == 0u && base_p > 0 && base_p <= 65535) {
        ref = (uint16_t)base_p;
    }
    st->exit_ema = 1024u;
    st->stay_ref = ref;
    int32_t load = (ref != 0u) ? (p_dc - (int32_t)ref) : 0;
    st->stay_lie = (uint16_t)((load < 0) ? 0 : ((load > 65535) ? 65535 : load));
    v111_partial_set(st, 0);
}

/* In bed, on a tick that shows someone alive (strong presence): restart the no-heartbeat count and let
 * stay_lie follow the weight (down fast, up slowly). */
V111_FN void yow_v111_alive(int32_t p_dc) {
    volatile yow_state_t *const st = YOW_STATE;
    v111_partial_set(st, 0);
    int32_t load = p_dc - (int32_t)st->stay_ref;
    if (st->stay_ref != 0u && load > 0) {
        int32_t lie = st->stay_lie;
        lie += (load < lie) ? ((load - lie - 3) >> 2) : ((load - lie) >> 4);
        st->stay_lie = (uint16_t)((lie < 0) ? 0 : ((lie > 65535) ? 65535 : lie));
    }
}

/* In bed, on a tick that is not strong presence. Returns 1 when weight is on the mat but no one is shown
 * alive on it. */
V111_FN uint8_t yow_v111_stay_tick(int32_t p_dc, int16_t p_forest) {
    volatile yow_state_t *const st = YOW_STATE;
    if (p_forest > 200) {
        yow_v111_alive(p_dc);
    }
    int32_t ref = st->stay_ref;
    if (ref == 0) {
        return 0;
    }
    int32_t load = p_dc - ref;
    int32_t thr = (int32_t)(st->stay_lie >> 2);
    if (thr < V111_FLOOR) {
        thr = V111_FLOOR;
    }
#ifdef YOW_V124
    uint32_t n = v111_partial_get(st);
    if (n >= V124_PARTIAL_MAX) {
        return 0;
    }
    if (load >= thr) {
        if (p_forest > 150) {
            return 1;
        }
        p_forest = V124_NOBODY; /* enough weight: no score needed */
    }
    v111_partial_set(st, (uint16_t)(n + 1u));
    if (p_forest < V124_NOBODY) {
        return 0;
    }
    return 1;
#else
    if (load < thr) {
        return 0;
    }
    uint16_t n = v111_partial_get(st);
    if (n >= V111_PARTIAL_MAX) {
        return 0;
    }
    if (p_forest <= 150) {
        v111_partial_set(st, (uint16_t)(n + 1u));
    }
    return 1;
#endif
}
#endif /* V124_HOOK_FILE */

#endif
