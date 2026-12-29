/* WSM02 v111 presence exit: the mat calls someone away only when their weight is gone.
 *
 * Included by clip.c in the image (so the code is linked into the dead UART-shell holes, the extension
 * area has no room left) and by v101_features.c in the host test build.
 *
 * Units: pressure in 0.01 mmHg, in the p_dc domain of the stock presence code. One tick = 1 s: the stock step returns
 * non-zero once per 250 samples, 250 a second (measured on two mats: what it writes once per tick changes
 * twice in 2 s). Builds before 128 took a tick for 2 s, so a time named for them below is half as long on a mat.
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
 * 125 (YOW_V125): a calibration can tell the two apart for one bed (yow_v125_partner). Off until the hub has set its
 * two limits, and then 124's rule stands for everyone the limits do not name as the partner.
 *
 * 127 (YOW_V127): the hour really ends a stay (bug B42). Stock forgets the pressure levels it learned every day at
 * 11:59; when it then learns a wrong one, the empty mat scores 218 minute after minute. Above 200 that counted as
 * someone alive and started the hour over for ever. Now yow_presence_hook counts every tick in bed since the last score
 * above 240 (V127_CLEAR), whatever else is true, and when the hour is over nothing holds the stay and a lower score is
 * no heartbeat. Until then 127 decides exactly like 126. Someone on the edge of the mat went 22 minutes without a score
 * above 240 at most.
 *
 * 128 (YOW_V128): leftover air is not a person (bug B34). After hours of weight an empty mat can keep 4 to 12 mmHg over
 * its old empty level, which held the stay for up to an hour. Weight under V128_AIR stops holding a stay after about 3
 * minutes in a row with a score under V124_NOBODY; one tick at that score or more, or more weight, starts the 3 minutes
 * over. More weight than that keeps 127's hour. The top 4 bits of partial_hi count the silence: 8 ticks to V111_ASLEEP_BLOCK
 * as before, then a step every 32 ticks of the hour's count. The hour is one now, not 30 minutes.
 *
 * 130 (YOW_V130): someone who gets up beside a partner is seen (bug B36). The limits of 125 name the partner only when
 * their heartbeat is strong for how little the mat moves; a faint one that comes and goes held the stay of an empty mat.
 * In what a mat feels, someone on its edge and nobody next to a partner look the same, so the mat asks: with less than
 * cal_weight on it for 10 s it sends event 78 and syncs. The hub answers "beside" at once or never, and only while the
 * other mat has said in this stay that someone is in bed and has not asked itself. For 41 s after that answer a score up
 * to V130_SCORE is the partner's and the usual count of quiet ticks ends the stay. A clearer heartbeat, the weight coming
 * back, no answer or no limits (a mat on its own never has any) leave 128's rules alone. What this cannot tell apart:
 * someone on the edge under cal_weight with a faint heartbeat while the partner is in bed is taken for gone.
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
    V124_NOBODY = 50,         /* heartbeat score an empty mat stays under */
    V128_AIR = 1600,          /* 128: weight below this can be air that has not left the mat yet */
    V128_SILENT = 0xE0,       /* 128: partial_hi once such weight was silent for 161 to 200 ticks (about 3 min) */
    V125_REF_SEEN = 255,      /* nv_loaded once the mat was empty for 8.5 minutes since the start: its empty level is real */
    V125_WEIGHT_UNIT = 25     /* cal_weight counts in 0.25 mmHg */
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
#if !defined(YOW_V124) || defined(YOW_V125) || defined(V124_HOOK_FILE) || defined(HOST_TEST)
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
#ifdef YOW_V127
    return (uint8_t)(YOW_STATE->partial_hi >> 7); /* V111_ASLEEP_BLOCK times V127_NO_PULSE */
#else
    return (v111_partial_get(YOW_STATE) >= V111_ASLEEP_BLOCK) ? 1u : 0u;
#endif
}
#endif

#ifdef YOW_V125
/* The partner rule is set up, and the empty level it measures from is proven (v125_nobody). */
static inline uint8_t v125_ready(volatile yow_state_t *st) {
    return (st->cal_enabled != 0u && st->cal_ratio != 0u && st->nv_loaded == V125_REF_SEEN) ? 1u : 0u;
}

/* Out of bed, once per tick. nv_loaded counts from 1 (settings loaded) to V125_REF_SEEN: 8.5 minutes in a row with the
 * score of an empty mat and no jump in the weight. Nobody lies or sits on a mat that long without a score of 50. */
static inline void v125_nobody(volatile yow_state_t *st, uint8_t nobody) {
    uint8_t n = st->nv_loaded;
    if (n != V125_REF_SEEN && n != 0u) {
        st->nv_loaded = nobody ? (uint8_t)(n + 1u) : 1u;
    }
}
#endif

#ifndef V124_HOOK_FILE
/* Out of bed, once per tick (not on the tick that enters bed): follow the empty level. */
V111_FN void yow_v111_idle_track(int32_t p_dc, int16_t p_forest) {
    volatile yow_state_t *const st = YOW_STATE;
    if (p_dc <= 0 || p_dc > 65535) {
#ifdef YOW_V125
        v125_nobody(st, 0u);
#endif
        return;
    }
#ifdef YOW_V125
    v125_nobody(st, (p_forest < V124_NOBODY && p_dc - (int32_t)st->idle_ref <= V111_STEP) ? 1u : 0u);
#endif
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
#ifdef YOW_V125
        /* While the partner rule works, a jump as big as a sleeper is only taken for the empty level after 8.5 minutes
         * without a heartbeat: someone who sits still for a minute must not become part of the empty bed. */
        uint8_t wait = (v125_ready(st) != 0u && st->dp_enter_min > 800u && diff >= (int32_t)st->dp_enter_min)
            ? 255u : (uint8_t)V111_ADOPT_TICKS;
        if (st->idle_hold >= wait) {
#else
        if (st->idle_hold >= V111_ADOPT_TICKS) {
#endif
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
#ifdef YOW_V125
    v125_nobody(st, 0u); /* getting in starts an unfinished count over; a finished one stays */
#endif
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
#ifdef YOW_V127
    st->partial_hi &= 0x0Fu; /* the hour is the hook's */
#else
    v111_partial_set(st, 0);
#endif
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
#ifndef YOW_V127
    uint32_t n = v111_partial_get(st);
    if (n >= V124_PARTIAL_MAX) {
        return 0;
    }
#endif
#ifdef YOW_V128
    uint8_t silent = (p_forest < V128_BEAT && load < V128_AIR) ? 1u : 0u;
    if (silent == 0u && st->partial_hi > V128_SILENCE) {
        st->partial_hi &= 0x8Fu;
    }
#endif
    if (load >= thr) {
        if (p_forest > 150) {
            return 1;
        }
#ifdef YOW_V128
        if (st->partial_hi < V128_SILENT)
#endif
        {
            p_forest = V124_NOBODY; /* enough weight: no score needed */
        }
    }
#ifdef YOW_V127
    uint8_t hi = st->partial_hi;
#ifdef YOW_V128
    if (hi < V111_ASLEEP_BLOCK * V127_NO_PULSE || (silent != 0u && hi < V128_SILENT && (st->partial_cnt & 31u) == 0u)) {
#else
    if (hi < V111_ASLEEP_BLOCK * V127_NO_PULSE) {
#endif
        st->partial_hi = (uint8_t)(hi + V127_NO_PULSE);
    }
#else
    v111_partial_set(st, (uint16_t)(n + 1u));
#endif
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
#ifdef YOW_V125
/* 1 when what the mat feels is the partner through the mattress. The limits come from a calibration of this bed.
 * In bed: less weight is left than this side's sleeper ever has lying down (cal_weight), and the heartbeat peak is high
 * for how little the mat moves (cal_ratio). Out of bed: less weight over the empty level than this side's sleeper puts
 * on it (dp_enter_min, only above the 8 mmHg the plain entry limit can have). There the weight alone decides, because
 * a partner who turns over looks like a sleeper for minutes. All weights are fixed by the calibration: a learned one
 * would follow the partner's.
 * Both need an empty level that is really empty. A mat that restarts with someone on it learns their weight as empty,
 * so the rule waits until the mat has been empty for 8.5 minutes since the start (V125_REF_SEEN, v125_nobody).
 * cb is the stock presence context. */
V111_FN uint8_t yow_v125_partner(const uint8_t *cb, int32_t p_dc) {
    volatile yow_state_t *const st = YOW_STATE;
    if (v125_ready(st) == 0u) {
        return 0;
    }
    if (st->fast_in_bed == 0u) {
        uint32_t entry = st->dp_enter_min;
        return (entry > 800u && st->idle_ref != 0u && p_dc - (int32_t)st->idle_ref < (int32_t)entry) ? 1u : 0u;
    }
    if (st->stay_ref == 0u || p_dc - (int32_t)st->stay_ref >= (int32_t)st->cal_weight * V125_WEIGHT_UNIT) {
        return 0;
    }
#ifdef YOW_V130
    if ((uint8_t)(st->side_light - V130_YES) < V130_DONE - V130_YES && *(const int16_t *)(cb + 0x306) <= V130_SCORE) {
        return 1;
    }
#endif
    uint32_t hr_peak = *(const uint32_t *)(cb + 0x2c0);
    uint32_t movement = *(const uint32_t *)(cb + 0x2e0);
    return (hr_peak != 0u && hr_peak * 16u >= movement * st->cal_ratio) ? 1u : 0u;
}
#endif
#ifdef YOW_V130
static inline void v130_ask(void) {
    uint32_t ev[6] = {0};
    uint8_t *b = (uint8_t *)ev;
    uint32_t now = CALL_EPOCH();
    ev[0] = now; /* the hub answers only a question that is new */
    ev[1] = CALL_USER_ID();
    b[8] = V130_EVENT_LIGHT;
    now += 0xB4u;
    b[13] = (uint8_t)now;
    b[14] = (uint8_t)(now >> 8);
    b[15] = (uint8_t)(now >> 16);
    b[16] = (uint8_t)(now >> 24);
    CALL_EVENT_POST(b);
    CALL_SYNC_PUSH(5u, CALL_SYNC_TICK(), 0xFFFFFFFFu);
}

static inline void v130_side(volatile yow_state_t *st) {
    uint8_t n = st->side_light;
    if (st->fast_in_bed == 0u || v125_ready(st) == 0u || st->stay_ref == 0u) {
        n = 0; /* out of bed, or a mat without limits: one on its own never asks */
        st->side_back = 0;
    } else if (st->snap_p_dc - (int32_t)st->stay_ref >= (int32_t)st->cal_weight * V125_WEIGHT_UNIT) {
        if (n < V130_ASK) {
            n = 0;
        } else {
            n = V130_DONE; /* the weight is back: an answer ends at once */
            if (++st->side_back == V130_BACK) {
                n = 0;
                st->side_back = 0;
            }
        }
    } else {
        st->side_back = 0;
        if (n == V130_ASK || n == V130_DONE) {
            return; /* only an answer moves the first on (yow_clip_cmd), only the weight the second */
        }
        n++;
        if (n == V130_ASK) {
            st->side_light = n;
            v130_ask();
            return;
        }
    }
    st->side_light = n;
}

/* X-Yow-Cmd "beside", in the sync task. An answer nobody waits for any more says nothing, and the processing task may not
 * take the question back between the look and the store. */
V111_FN void yow_v130_answer(void) {
    uint32_t was;
    NV_IRQ_OFF(was);
    if (YOW_STATE->side_light == V130_ASK) {
        YOW_STATE->side_light = V130_YES;
    }
    NV_IRQ_BACK(was);
}

/* The body of yow_presence_get: stock asks here who is in bed, right before it posts its own in-bed and out-of-bed events
 * from the same task. */
V111_FN int yow_v130_presence(void *aura_ctx) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC) {
        return CALL_PRESENCE_GET(aura_ctx);
    }
    v130_side(st);
    return (int)st->fast_in_bed;
}
#endif
#endif /* V124_HOOK_FILE */

#endif
