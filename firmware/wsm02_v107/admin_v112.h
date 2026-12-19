/* WSM02 v112 admin features: instant Bluetooth wake and the Bluetooth key sent over the encrypted check-in.
 *
 * Included by clip.c in the image (linked into the dead UART-shell holes, the extension area has no room
 * left) and by v101_features.c in the host test build.
 *
 * 1. Instant wake (OTL1 op 6, handled in v104_udp_recv_cb after the SipHash tag and the replay counter
 *    were checked). yow_v112_wake runs in the lwIP thread. It does not touch Bluetooth. It sets the same
 *    pending command the `ble` remote command sets (pending_cmd = 2) and asks the stock connection
 *    manager for a sync now with the push the recorder and the sleep event use (SYNC_PUSH 0x9041). The
 *    processing task runs that sync; yow_wifim_cleanup at its end sees pending_cmd = 2, releases Wi-Fi
 *    and returns 3, which is the stock path into the Bluetooth window (0x1A5A4). Nothing happens while
 *    fast_in_bed is set.
 *
 * 2. Re-key header `X-Yow-Kl: <56 hex>` = 28 bytes: u32 ts (LE), the new key (16 bytes, shown as 32 lower
 *    case hex characters in the stock setter), u64 tag (LE) = SipHash-2-4(live_key, "RKY1" || ts || key).
 *    The live key is the one the hub derives from the mat's hardware secret and sends in X-Yow-Live-Key.
 *    yow_v112_header only verifies and stages. The write waits for the end of the sync (yow_v112_apply
 *    from yow_wifim_cleanup). The stock setter is the one of the WPP 0x0134 handler (0x10944): item 0x79
 *    holds the 32 ASCII characters and two NULs (34 bytes), written with DB_SET 0x1E501. The key is
 *    never logged or sent back. The outcome is reported by clip.c at the next check-in.
 *
 * State (yow_state.h): rk_key (staged key), rk_ts (newest proof time taken), rk_dirty, rk_rep. */
#ifndef ADMIN_V112_H
#define ADMIN_V112_H

#include "yow_state.h"

#define V112_FN __attribute__((used, noinline))
#ifdef HOST_TEST
#define V112_DMB() __atomic_thread_fence(__ATOMIC_SEQ_CST)
#else
#define V112_DMB() __asm__ volatile("dmb" ::: "memory")
#endif

enum {
    V112_RK_OK = 1,     /* the key is set (written now, or it already was) */
    V112_RK_PROOF = 2,  /* wrong proof, or no live key to check it with */
    V112_RK_WRITE = 3,  /* the stock setter failed */
    V112_RK_CLOCK = 4,  /* proof time too far from the mat's clock, or the clock is not set */
    V112_RK_FORMAT = 5, /* header of the wrong length or not hex */
    V112_KL_RAW = 28,
    V112_KL_HEX = 56,
    V112_MSG_BYTES = 24,
    V112_KEY_ITEM = 0x79,
    V112_KEY_ITEM_BYTES = 0x22,
    V112_CLOCK_MIN = 1600000000,
    V112_SKEW_S = 900
};

static inline int v112_nib(uint8_t c) {
    uint32_t d = (uint32_t)c - (uint32_t)'0';
    if (d < 10u) {
        return (int)d;
    }
    d = ((uint32_t)c | 0x20u) - (uint32_t)'a';
    return d < 6u ? (int)(10u + d) : -1;
}

/* 2n hex characters to n bytes; -1 on anything else. */
static inline int v112_unhex(const uint8_t *s, uint8_t *out, uint32_t n) {
    for (uint32_t i = 0; i < n; i++) {
        int hi = v112_nib(s[2u * i]);
        int lo = v112_nib(s[2u * i + 1u]);
        if (hi < 0 || lo < 0) {
            return -1;
        }
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    return 0;
}

/* A failure never replaces an outcome that is still waiting to be reported; a success always does. */
static inline void v112_note(volatile yow_state_t *st, uint8_t code) {
    if (st->rk_rep == 0u || code == V112_RK_OK) {
        st->rk_rep = code;
        st->rk_tries = 0u;
    }
}

/* Op 6: queue the Bluetooth window now (lwIP thread). */
V112_FN void yow_v112_wake(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC || st->fast_in_bed != 0u) {
        return;
    }
    uint8_t cmd = st->pending_cmd;
    if (cmd != 0u && cmd != 2u) {
        return; /* a reboot or live request is already waiting: not overwritten */
    }
    st->pending_cmd = 2u;
    CALL_SYNC_PUSH(5u, CALL_SYNC_TICK(), 0xFFFFFFFFu);
}

/* Response header scanner: s points right after "x-yow-". */
V112_FN void yow_v112_header(const uint8_t *s, uint32_t len) {
    volatile yow_state_t *const st = YOW_STATE;
    if (len < 3u || (s[0] | 0x20u) != 'k' || (s[1] | 0x20u) != 'l' || s[2] != ':' || st->magic != Y101_MAGIC) {
        return;
    }
    s += 3;
    len -= 3u;
    while (len != 0u && *s == ' ') {
        s++;
        len--;
    }
    uint8_t raw[V112_KL_RAW];
    if (len != V112_KL_HEX || v112_unhex(s, raw, V112_KL_RAW) != 0) {
        v112_note(st, V112_RK_FORMAT);
        return;
    }
    if (st->has_live_key == 0u) {
        v112_note(st, V112_RK_PROOF);
        return;
    }
    uint8_t msg[V112_MSG_BYTES];
    uint8_t key[16];
    msg[0] = 'R';
    msg[1] = 'K';
    msg[2] = 'Y';
    msg[3] = '1';
    for (uint32_t i = 0; i < 20u; i++) {
        msg[4u + i] = raw[i];
    }
    for (uint32_t i = 0; i < 16u; i++) {
        key[i] = st->live_key[i];
    }
    if (v104_siphash24(key, msg, V112_MSG_BYTES) != v104_rd_u64(raw + 20)) {
        v112_note(st, V112_RK_PROOF);
        return;
    }
    uint32_t ts = v104_rd_u32(raw);
    if (ts <= st->rk_ts) {
        return; /* the same proof again (every response of a check-in carries it), or an older one */
    }
    uint32_t now = CALL_EPOCH();
    uint32_t skew = (ts > now) ? (ts - now) : (now - ts);
    if (now < (uint32_t)V112_CLOCK_MIN || skew > (uint32_t)V112_SKEW_S) {
        v112_note(st, V112_RK_CLOCK);
        return;
    }
    for (uint32_t i = 0; i < 16u; i++) {
        st->rk_key[i] = raw[4u + i];
    }
    st->rk_ts = ts;
    V112_DMB();
    st->rk_dirty = 1u;
}

/* End of a sync (sync task, yow_wifim_cleanup): write the staged key with the stock setter. */
V112_FN void yow_v112_apply(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC || st->rk_dirty != 1u) {
        return;
    }
    st->rk_dirty = 0u;
    volatile uint8_t kl[V112_KEY_ITEM_BYTES];
    uint8_t cur[V112_KEY_ITEM_BYTES];
    for (uint32_t i = 0; i < V112_KEY_ITEM_BYTES; i++) {
        kl[i] = 0u;
        cur[i] = 0u;
    }
    for (uint32_t i = 0; i < 16u; i++) {
        uint8_t b = st->rk_key[i];
        uint8_t hi = (uint8_t)(b >> 4);
        uint8_t lo = (uint8_t)(b & 15u);
        kl[2u * i] = (uint8_t)(hi + (hi < 10u ? '0' : 'a' - 10));
        kl[2u * i + 1u] = (uint8_t)(lo + (lo < 10u ? '0' : 'a' - 10));
    }
    uint8_t same = (CALL_DB_GET(V112_KEY_ITEM, cur, V112_KEY_ITEM_BYTES) == 0) ? 1u : 0u;
    for (uint32_t i = 0; i < V112_KEY_ITEM_BYTES; i++) {
        if (cur[i] != kl[i]) {
            same = 0u;
        }
    }
    uint8_t code = V112_RK_WRITE;
    if (same != 0u || CALL_DB_SET(V112_KEY_ITEM, (const void *)kl, V112_KEY_ITEM_BYTES) == 0) {
        code = V112_RK_OK;
    }
    for (uint32_t i = 0; i < V112_KEY_ITEM_BYTES; i++) {
        kl[i] = 0u;
    }
    for (uint32_t i = 0; i < 16u; i++) {
        st->rk_key[i] = 0u;
    }
    v112_note(st, code);
}

#endif
