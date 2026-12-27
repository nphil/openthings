/* The mat's calibration record (NVRAM item 0x1F2) and the live key: load, take over a new key, save.
 *
 * Up to 124 this is part of the extension code (included by v104_live.h). 125 needs that room and links it into the
 * console holes instead (included by clip.c); the host simulation always takes it from v104_live.h.
 * The includer defines NV_FN, CALL_DB_GET, CALL_DB_SET and DMB. */
#ifndef CALIB_NV_H
#define CALIB_NV_H

#include "yow_state.h"

#ifdef HOST_TEST
#define NV_IRQ_OFF(was) ((was) = 0u)
#define NV_IRQ_BACK(was) ((void)(was))
#else
#define NV_IRQ_OFF(was) __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(was)::"memory")
#define NV_IRQ_BACK(was) __asm__ volatile("msr primask, %0" ::"r"(was) : "memory")
#endif

#ifndef CALIB_NV_EXTERNAL
NV_FN uint32_t v104_fnv32(const void *data, uint32_t len) {
    const uint8_t *p = (const uint8_t *)data;
    uint32_t h = 2166136261u;
    for (uint32_t i = 0; i < len; i++) {
        h ^= (uint32_t)p[i];
        h *= 16777619u;
    }
    return h;
}
#endif

#ifdef YOW_V125
/* 125: the partner rule's limits travel and are stored as one word, cal_ratio | cal_weight << 8. */
static inline void v125_set_limits(volatile yow_state_t *st, uint16_t limits) {
    st->cal_ratio = (uint8_t)limits;
    st->cal_weight = (uint8_t)(limits >> 8);
}
static inline uint16_t v125_limits(volatile yow_state_t *st) {
    return (uint16_t)(st->cal_ratio | ((uint16_t)st->cal_weight << 8));
}
#define V104_DP_MAX 3000u /* above 800 it only limits the partner rule, see yow_presence_hook */
#else
#define V104_DP_MAX 800u
#endif

static inline uint16_t v104_clamp_u16(uint16_t v, uint16_t lo, uint16_t hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

static inline void v104_copy_live_key(uint8_t dst[16], const volatile uint8_t src[16]) {
    for (uint32_t i = 0; i < 16u; i++) {
        dst[i] = src[i];
    }
}

#ifdef CALIB_NV_EXTERNAL
extern void v104_nv_load_if_needed(void);
extern void v104_apply_pending_key(void);
extern void v104_nv_flush_if_dirty(void);
#else
NV_FN void v104_nv_load_if_needed(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->nv_loaded != 0u) return;
    st->nv_loaded = 1u;
    yow_calib_nv_t nv;
    if (CALL_DB_GET(YOW_CALIB_ITEM, &nv, (uint16_t)sizeof(nv)) != 0) return;
    if (nv.magic != YOW_CALIB_MAGIC) return;
    if (v104_fnv32(&nv, (uint32_t)(sizeof(nv) - 4u)) != nv.checksum) return;

    st->dp_enter_min = nv.dp_enter_min ? v104_clamp_u16(nv.dp_enter_min, 120u, V104_DP_MAX) : 0u;
#ifdef YOW_V125
    v125_set_limits(st, nv.reserved);
#endif
    st->p_forest_enter = nv.p_forest_enter ? v104_clamp_u16(nv.p_forest_enter, 450u, 800u) : 0u;
    st->exit_empty_ticks = nv.exit_empty_ticks
        ? (uint8_t)v104_clamp_u16((uint16_t)nv.exit_empty_ticks, 8u, 30u)
        : 0u;
    st->cal_enabled = (nv.flags & 1u) ? 1u : 0u;
    if ((nv.flags & 2u) != 0u) {
        for (uint32_t i = 0; i < 16u; i++) {
            st->live_key[i] = nv.live_key[i];
        }
        DMB();
        st->has_live_key = 1u;
    }
    if ((nv.flags & 4u) != 0u && nv.cal_empty_p_dc > 0) {
        st->cal_empty_p_dc = nv.cal_empty_p_dc;
        DMB();
        st->cal_anchor_active = 1u;
    }
}

NV_FN void v104_apply_pending_key(void) {
    volatile yow_state_t *const st = YOW_STATE;
    v104_nv_load_if_needed();
    if (st->pending_key_dirty == 0u) return;
    uint8_t next_k[16];
    v104_copy_live_key(next_k, st->pending_key);
    DMB();
    st->pending_key_dirty = 0u;
    uint8_t changed = (st->has_live_key == 0u) ? 1u : 0u;
    for (uint32_t i = 0; i < 16u; i++) {
        if (st->live_key[i] != next_k[i]) {
            changed = 1u;
        }
        st->live_key[i] = next_k[i];
    }
    DMB();
    st->has_live_key = 1u;
    if (changed != 0u) {
        st->nv_dirty = 1u;
    }
}

NV_FN void v104_nv_flush_if_dirty(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->nv_loaded == 0u || st->nv_dirty == 0u) return;
#ifdef YOW_V125
    /* 2 = being saved: still "not saved yet" for the live frame. Settings that arrive while this record is built or
     * written set it back to 1, and the next tick saves them whole. */
    st->nv_dirty = 2u;
    DMB();
#endif
    yow_calib_nv_t nv;
    nv.magic = YOW_CALIB_MAGIC;
    nv.dp_enter_min = st->dp_enter_min;
    nv.p_forest_enter = st->p_forest_enter;
    nv.exit_empty_ticks = st->exit_empty_ticks;
    nv.flags = (uint8_t)(
        (st->cal_enabled ? 1u : 0u)
        | (st->has_live_key ? 2u : 0u)
        | (st->cal_anchor_active ? 4u : 0u)
    );
#ifdef YOW_V125
    nv.reserved = v125_limits(st);
#else
    nv.reserved = 0u;
#endif
    nv.cal_empty_p_dc = st->cal_empty_p_dc;
    v104_copy_live_key(nv.live_key, st->live_key);
    nv.checksum = v104_fnv32(&nv, (uint32_t)(sizeof(nv) - 4u));
#ifdef YOW_V125
    uint8_t left = (CALL_DB_SET(YOW_CALIB_ITEM, &nv, (uint16_t)sizeof(nv)) == 0) ? 0u : 1u;
    uint32_t was;
    NV_IRQ_OFF(was); /* the network task may not slip its settings in between the look and the store */
    if (st->nv_dirty == 2u) {
        st->nv_dirty = left;
    }
    NV_IRQ_BACK(was);
#else
    if (CALL_DB_SET(YOW_CALIB_ITEM, &nv, (uint16_t)sizeof(nv)) == 0) {
        st->nv_dirty = 0u;
    }
#endif
}
#endif /* CALIB_NV_EXTERNAL */

#endif
