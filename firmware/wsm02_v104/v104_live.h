/* WSM02 v104 low-latency authenticated UDP live calibration & NVRAM helpers. */
#ifndef V104_LIVE_H
#define V104_LIVE_H

#include "yow_state.h"

#ifdef HOST_TEST
#define LIVE_CB static inline __attribute__((unused))
#define LIVE_NOINLINE static __attribute__((unused))
#define V104_PBUF_PAYLOAD(p) host_pbuf_payload(p)
#define V104_PBUF_TOT_LEN(p) host_pbuf_tot_len(p)
#define V104_PBUF_LEN(p) host_pbuf_len(p)
#define DMB() ((void)0)
#else
#define LIVE_CB __attribute__((section(".text.v101"), noinline, used))
#define LIVE_NOINLINE __attribute__((section(".text.v101"), noinline)) static
typedef void (*udp_remove_fn_t)(void *);
#define CALL_UDP_REMOVE(pcb) (((udp_remove_fn_t)0x44241u)(pcb))
#define V104_PBUF_PAYLOAD(p) (*(uint8_t **)((uint8_t *)(p) + 4))
#define V104_PBUF_TOT_LEN(p) (*(const uint16_t *)((const uint8_t *)(p) + 8))
#define V104_PBUF_LEN(p) (*(const uint16_t *)((const uint8_t *)(p) + 10))
#define DMB() __asm__ volatile("dmb" ::: "memory")
#endif

enum {
    V104_OP_START = 1u,
    V104_OP_STOP = 2u,
    V104_OP_CAPTURE_BASELINE = 3u,
    V104_OP_SET_CALIB = 4u,
    V104_OP_RESET_CALIB = 5u,
};

enum {
    V104_CTRL_MAGIC = 0x314C544Fu, /* 'O','T','L','1' */
    V104_TELEM_MAGIC = 0x3154544Fu /* 'O','T','T','1' */
};

static inline uint32_t v104_rd_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static inline uint16_t v104_rd_u16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static inline uint64_t v104_rd_u64(const uint8_t *p) {
    return (uint64_t)v104_rd_u32(p) | ((uint64_t)v104_rd_u32(p + 4) << 32);
}

static inline void v104_wr_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)(v >> 8);
}

static inline void v104_wr_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static inline void v104_wr_u64(uint8_t *p, uint64_t v) {
    v104_wr_u32(p, (uint32_t)(v & 0xFFFFFFFFu));
    v104_wr_u32(p + 4, (uint32_t)(v >> 32));
}

static inline uint64_t v104_rotl64(uint64_t x, uint32_t b) {
    return (x << b) | (x >> (64u - b));
}

LIVE_NOINLINE void v104_sipround(uint64_t *v0, uint64_t *v1, uint64_t *v2, uint64_t *v3) {
    *v0 += *v1; *v1 = v104_rotl64(*v1, 13u); *v1 ^= *v0; *v0 = v104_rotl64(*v0, 32u);
    *v2 += *v3; *v3 = v104_rotl64(*v3, 16u); *v3 ^= *v2;
    *v0 += *v3; *v3 = v104_rotl64(*v3, 21u); *v3 ^= *v0;
    *v2 += *v1; *v1 = v104_rotl64(*v1, 17u); *v1 ^= *v2; *v2 = v104_rotl64(*v2, 32u);
}

LIVE_NOINLINE uint64_t v104_siphash24(const uint8_t key[16], const uint8_t *msg, uint32_t len) {
    uint64_t k0 = v104_rd_u64(key);
    uint64_t k1 = v104_rd_u64(key + 8);
    uint64_t v0 = 0x736f6d6570736575ULL ^ k0;
    uint64_t v1 = 0x646f72616e646f6dULL ^ k1;
    uint64_t v2 = 0x6c7967656e657261ULL ^ k0;
    uint64_t v3 = 0x7465646279746573ULL ^ k1;
    uint32_t blocks = len >> 3;
    for (uint32_t i = 0; i < blocks; i++) {
        uint64_t m = v104_rd_u64(msg + i * 8u);
        v3 ^= m;
        v104_sipround(&v0, &v1, &v2, &v3);
        v104_sipround(&v0, &v1, &v2, &v3);
        v0 ^= m;
    }
    uint64_t b = (uint64_t)len << 56;
    const uint8_t *tail = msg + blocks * 8u;
    switch (len & 7u) {
        case 7: b |= (uint64_t)tail[6] << 48; /* fall through */
        case 6: b |= (uint64_t)tail[5] << 40; /* fall through */
        case 5: b |= (uint64_t)tail[4] << 32; /* fall through */
        case 4: b |= (uint64_t)tail[3] << 24; /* fall through */
        case 3: b |= (uint64_t)tail[2] << 16; /* fall through */
        case 2: b |= (uint64_t)tail[1] << 8;  /* fall through */
        case 1: b |= (uint64_t)tail[0];       /* fall through */
        default: break;
    }
    v3 ^= b;
    v104_sipround(&v0, &v1, &v2, &v3);
    v104_sipround(&v0, &v1, &v2, &v3);
    v0 ^= b;
    v2 ^= 0xffULL;
    v104_sipround(&v0, &v1, &v2, &v3);
    v104_sipround(&v0, &v1, &v2, &v3);
    v104_sipround(&v0, &v1, &v2, &v3);
    v104_sipround(&v0, &v1, &v2, &v3);
    return v0 ^ v1 ^ v2 ^ v3;
}

LIVE_NOINLINE uint32_t v104_fnv32(const void *data, uint32_t len) {
    const uint8_t *p = (const uint8_t *)data;
    uint32_t h = 2166136261u;
    for (uint32_t i = 0; i < len; i++) {
        h ^= (uint32_t)p[i];
        h *= 16777619u;
    }
    return h;
}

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

LIVE_NOINLINE void v104_nv_load_if_needed(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->nv_loaded != 0u) return;
    st->nv_loaded = 1u;
    yow_calib_nv_t nv;
    if (CALL_DB_GET(YOW_CALIB_ITEM, &nv, (uint16_t)sizeof(nv)) != 0) return;
    if (nv.magic != YOW_CALIB_MAGIC) return;
    if (v104_fnv32(&nv, (uint32_t)(sizeof(nv) - 4u)) != nv.checksum) return;

    st->dp_enter_min = nv.dp_enter_min ? v104_clamp_u16(nv.dp_enter_min, 120u, 800u) : 0u;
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

LIVE_NOINLINE void v104_apply_pending_key(void) {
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

LIVE_NOINLINE void v104_nv_flush_if_dirty(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->nv_loaded == 0u || st->nv_dirty == 0u) return;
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
    nv.reserved = 0u;
    nv.cal_empty_p_dc = st->cal_empty_p_dc;
    v104_copy_live_key(nv.live_key, st->live_key);
    nv.checksum = v104_fnv32(&nv, (uint32_t)(sizeof(nv) - 4u));
    if (CALL_DB_SET(YOW_CALIB_ITEM, &nv, (uint16_t)sizeof(nv)) == 0) {
        st->nv_dirty = 0u;
    }
}

typedef struct {
    int32_t press;
    int32_t p_dc;
    int32_t base_p;
    int32_t delta_p;
    int32_t bcg_amp;
    int32_t hr2;
    int32_t dp_norm;
    int16_t p_forest;
    uint8_t flags;
} v104_snap_t;

LIVE_NOINLINE void v104_read_snap(v104_snap_t *out) {
    for (uint32_t attempt = 0; attempt < 4u; attempt++) {
        uint32_t s1 = YOW_STATE->snap_seq;
        if ((s1 & 1u) != 0u) continue;
        DMB();
        out->press = YOW_STATE->snap_press;
        out->p_dc = YOW_STATE->snap_p_dc;
        out->base_p = YOW_STATE->snap_base_p;
        out->delta_p = YOW_STATE->snap_delta_p;
        out->bcg_amp = YOW_STATE->snap_bcg_amp;
        out->hr2 = YOW_STATE->snap_hr2;
        out->dp_norm = YOW_STATE->snap_dp_norm;
        out->p_forest = YOW_STATE->snap_p_forest;
        out->flags = YOW_STATE->snap_flags;
        DMB();
        if (YOW_STATE->snap_seq == s1) return;
    }
    out->press = YOW_STATE->snap_press;
    out->p_dc = YOW_STATE->snap_p_dc;
    out->base_p = YOW_STATE->snap_base_p;
    out->delta_p = YOW_STATE->snap_delta_p;
    out->bcg_amp = YOW_STATE->snap_bcg_amp;
    out->hr2 = YOW_STATE->snap_hr2;
    out->dp_norm = YOW_STATE->snap_dp_norm;
    out->p_forest = YOW_STATE->snap_p_forest;
    out->flags = YOW_STATE->snap_flags;
}

LIVE_NOINLINE void v104_send_one_telemetry(void *pcb, uint32_t dst_ip, uint16_t dst_port) {
    volatile yow_state_t *const st = YOW_STATE;
    if (!pcb || dst_ip == 0u || dst_port == 0u || st->has_live_key == 0u) return;
    void *p = CALL_PBUF_ALLOC(0x54u, 64u, 0x280u);
    if (!p) return;
    uint8_t *buf = V104_PBUF_PAYLOAD(p);
    v104_snap_t sn;
    v104_read_snap(&sn);
    uint8_t flags = (uint8_t)(
        (sn.flags & 0x07u)
        | (st->cal_enabled ? 0x08u : 0u)
        | (st->nv_dirty ? 0x10u : 0u)
        | (st->cal_anchor_active ? 0x20u : 0u)
        | (st->live_active ? 0x40u : 0u)
    );
    uint32_t tx_seq = st->tx_seq + 1u;
    st->tx_seq = tx_seq;
    uint32_t uptime = CALL_SYS_NOW();
    int32_t base_p = sn.base_p;
    int32_t delta_p = sn.delta_p;
    if (st->cal_anchor_active != 0u && st->cal_empty_p_dc > 0) {
        base_p = st->cal_empty_p_dc;
        delta_p = sn.p_dc - base_p;
    }

    v104_wr_u32(buf + 0, V104_TELEM_MAGIC);
    buf[4] = 1u;
    buf[5] = flags;
    buf[6] = st->calib_rev;
    buf[7] = st->exit_empty_ticks;
    v104_wr_u32(buf + 8, tx_seq);
    v104_wr_u32(buf + 12, uptime);
    v104_wr_u32(buf + 16, (uint32_t)sn.press);
    v104_wr_u32(buf + 20, (uint32_t)sn.p_dc);
    v104_wr_u32(buf + 24, (uint32_t)base_p);
    v104_wr_u32(buf + 28, (uint32_t)delta_p);
    v104_wr_u32(buf + 32, (uint32_t)sn.bcg_amp);
    v104_wr_u32(buf + 36, (uint32_t)sn.hr2);
    v104_wr_u32(buf + 40, (uint32_t)sn.dp_norm);
    v104_wr_u16(buf + 44, (uint16_t)sn.p_forest);
    v104_wr_u16(buf + 46, st->mic_rms_snap);
    v104_wr_u16(buf + 48, st->dp_enter_min);
    v104_wr_u16(buf + 50, st->p_forest_enter);
    v104_wr_u32(buf + 52, st->echo_seq);

    uint8_t key[16];
    v104_copy_live_key(key, st->live_key);
    uint64_t tag = v104_siphash24(key, buf, 56u);
    v104_wr_u64(buf + 56, tag);

    uint32_t ip_local = dst_ip;
    (void)CALL_UDP_SENDTO(pcb, p, &ip_local, dst_port);
    (void)CALL_PBUF_FREE(p);
}

LIVE_CB void v104_live_timer_cb(void *arg) {
    (void)arg;
    volatile yow_state_t *const st = YOW_STATE;
    st->timer_armed = 0u;
    uint32_t now = CALL_SYS_NOW();
    if (
        st->live_active == 0u
        || st->has_live_key == 0u
        || st->udp_pcb_ptr == 0u
        || st->live_dst_ip == 0u
        || st->live_dst_port == 0u
        || WIFIM_STATE != 4u
        || (int32_t)(st->live_until_ms - now) <= 0
        || (int32_t)(st->live_cap_ms - now) <= 0
    ) {
        st->live_active = 0u;
        return;
    }
    v104_send_one_telemetry(
        (void *)(uintptr_t)st->udp_pcb_ptr,
        st->live_dst_ip,
        st->live_dst_port
    );
    uint16_t period = st->live_period_ms;
    if (period < 100u || period > 1000u) period = 200u;
    st->timer_armed = 1u;
    CALL_SYS_TIMEOUT((uint32_t)period, v104_live_timer_cb, (void *)0);
}

LIVE_CB void v104_arm_timer_cb(void *arg) {
    (void)arg;
    volatile yow_state_t *const st = YOW_STATE;
    st->arm_pending = 0u;
    if (st->live_active == 0u || st->timer_armed != 0u) return;
    v104_live_timer_cb((void *)0);
}

static inline void v104_schedule_timer(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->timer_armed == 0u && st->arm_pending == 0u) {
        st->arm_pending = 1u;
        if (CALL_TCPIP_TRY_CB(v104_arm_timer_cb, (void *)0) != 0) {
            st->arm_pending = 0u;
        }
    }
}

LIVE_CB void v104_udp_recv_cb(
    void *arg,
    void *pcb,
    void *p,
    const uint32_t *src_ip,
    uint16_t src_port
) {
    (void)arg;
    if (!p) return;
    volatile yow_state_t *const st = YOW_STATE;
    uint16_t tot_len = V104_PBUF_TOT_LEN(p);
    uint16_t seg_len = V104_PBUF_LEN(p);
    const uint8_t *buf = V104_PBUF_PAYLOAD(p);
    if (
        tot_len < 36u
        || seg_len < 36u
        || !buf
        || !src_ip
        || *src_ip == 0u
        || src_port == 0u
        || st->has_live_key == 0u
        || v104_rd_u32(buf) != V104_CTRL_MAGIC
    ) {
        (void)CALL_PBUF_FREE(p);
        return;
    }

    uint8_t key[16];
    v104_copy_live_key(key, st->live_key);
    uint64_t expected = v104_siphash24(key, buf, 28u);
    uint64_t got = v104_rd_u64(buf + 28);
    uint64_t diff = expected ^ got;
    if ((uint32_t)(diff >> 32) != 0u || (uint32_t)diff != 0u) {
        (void)CALL_PBUF_FREE(p);
        return;
    }

    uint32_t seq = v104_rd_u32(buf + 8);
    uint32_t last_seq = st->rx_last_seq;
    if (seq == 0u || (last_seq != 0u && (int32_t)(seq - last_seq) <= 0)) {
        (void)CALL_PBUF_FREE(p);
        return;
    }
    st->rx_last_seq = seq;
    st->echo_seq = seq;

    uint8_t op = buf[4];
    uint8_t rate_hz = buf[5];
    uint8_t ttl_s = buf[6];
    uint8_t flags = buf[7];
    uint16_t dp_enter = v104_rd_u16(buf + 12);
    uint16_t pf_enter = v104_rd_u16(buf + 14);
    uint8_t exit_ticks = buf[16];
    uint8_t cal_flags = buf[17];
    uint16_t rport = v104_rd_u16(buf + 18);
    uint32_t peer_ip = *src_ip;
    uint16_t peer_port = (rport != 0u) ? rport : src_port;
    (void)CALL_PBUF_FREE(p);

    if (op == V104_OP_START) {
        uint16_t r = rate_hz;
        if (r < 1u) r = 1u;
        if (r > 10u) r = 10u;
        uint32_t ttl = ttl_s;
        if (ttl < 1u) ttl = 1u;
        if (ttl > 30u) ttl = 30u;
        uint32_t now = CALL_SYS_NOW();
        st->live_dst_ip = peer_ip;
        st->live_dst_port = peer_port;
        st->live_period_ms = (uint16_t)(1000u / r);
        st->live_until_ms = now + ttl * 1000u;
        if (st->live_active == 0u || (flags & 1u) != 0u) {
            st->live_cap_ms = now + 900000u;
        }
        st->live_active = 1u;
        if (st->timer_armed == 0u) {
            v104_live_timer_cb((void *)0);
        } else {
            v104_send_one_telemetry(pcb, peer_ip, peer_port);
        }
    } else if (op == V104_OP_STOP) {
        st->live_active = 0u;
        st->live_until_ms = 0u;
        v104_send_one_telemetry(pcb, peer_ip, peer_port);
    } else if (op == V104_OP_CAPTURE_BASELINE) {
        v104_snap_t sn;
        v104_read_snap(&sn);
        st->cal_empty_p_dc = sn.p_dc;
        DMB();
        st->cal_anchor_active = 1u;
        st->calib_rev = (uint8_t)(st->calib_rev + 1u);
        st->nv_dirty = 1u;
        st->live_dst_ip = peer_ip;
        st->live_dst_port = peer_port;
        if (st->live_active != 0u) {
            st->live_until_ms = CALL_SYS_NOW() + 12000u;
        }
        v104_send_one_telemetry(pcb, peer_ip, peer_port);
    } else if (op == V104_OP_SET_CALIB) {
        st->dp_enter_min = dp_enter ? v104_clamp_u16(dp_enter, 120u, 800u) : 0u;
        st->p_forest_enter = pf_enter ? v104_clamp_u16(pf_enter, 450u, 800u) : 0u;
        st->exit_empty_ticks = exit_ticks
            ? (uint8_t)v104_clamp_u16((uint16_t)exit_ticks, 8u, 30u)
            : 0u;
        st->cal_enabled = (cal_flags & 1u) ? 1u : 0u;
        st->calib_rev = (uint8_t)(st->calib_rev + 1u);
        st->nv_dirty = 1u;
        st->live_dst_ip = peer_ip;
        st->live_dst_port = peer_port;
        v104_send_one_telemetry(pcb, peer_ip, peer_port);
    } else if (op == V104_OP_RESET_CALIB) {
        st->dp_enter_min = 0u;
        st->p_forest_enter = 0u;
        st->exit_empty_ticks = 0u;
        st->cal_enabled = 0u;
        st->cal_anchor_active = 0u;
        st->cal_empty_p_dc = 0;
        st->calib_rev = (uint8_t)(st->calib_rev + 1u);
        st->nv_dirty = 1u;
        st->live_dst_ip = peer_ip;
        st->live_dst_port = peer_port;
        v104_send_one_telemetry(pcb, peer_ip, peer_port);
    }
}

LIVE_CB void v104_udp_init_cb(void *arg) {
    (void)arg;
    volatile yow_state_t *const st = YOW_STATE;
    if (st->udp_pcb_ptr != 0u) return;
    void *pcb = CALL_UDP_NEW();
    if (!pcb) return;
    if (CALL_UDP_BIND(pcb, (const uint32_t *)0, YOW_LIVE_UDP_PORT) != 0) {
        CALL_UDP_REMOVE(pcb);
        return;
    }
    CALL_UDP_RECV(pcb, v104_udp_recv_cb, (void *)0);
    st->udp_pcb_ptr = (uint32_t)(uintptr_t)pcb;
}

static inline void v104_request_udp_init(void) {
    if (YOW_STATE->udp_pcb_ptr == 0u) {
        (void)CALL_TCPIP_TRY_CB(v104_udp_init_cb, (void *)0);
    }
}

#endif
