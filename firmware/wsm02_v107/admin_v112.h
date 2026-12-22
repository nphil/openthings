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
    V112_SKEW_S = 900,
    V112_REPORT_TRIES = 3 /* uploads of one outcome before it counts as exhausted */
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
#ifdef YOW_V119
    /* 119: a new outcome also takes the place of one that was tried V112_REPORT_TRIES times without an answer */
    if (st->rk_rep == 0u || code == V112_RK_OK || st->rk_tries >= V112_REPORT_TRIES) {
#else
    if (st->rk_rep == 0u || code == V112_RK_OK) {
#endif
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

#ifdef YOW_V115
static void v115_wifi_header(volatile yow_state_t *st, const uint8_t *s, uint32_t len);
static int v115_adm_key(uint8_t *out);
#ifdef YOW_V119
static int v119_stamps(volatile yow_state_t *st);
static int v119_stamp_save(volatile yow_state_t *st);
#endif
#endif

/* Response header scanner: s points right after "x-yow-". */
V112_FN void yow_v112_header(const uint8_t *s, uint32_t len) {
    volatile yow_state_t *const st = YOW_STATE;
#ifdef YOW_V115
    if (len >= 5u && (s[0] | 0x20u) == 'w' && (s[1] | 0x20u) == 'i' && (s[2] | 0x20u) == 'f' && (s[3] | 0x20u) == 'i' &&
        s[4] == ':' && st->magic == Y101_MAGIC) {
#ifdef YOW_V119
        if (v119_stamps(st) != 0) {
            return; /* the replay history cannot be read: nothing is staged, the offer comes again */
        }
#endif
        v115_wifi_header(st, s + 5, len - 5u);
        return;
    }
#endif
    if (len < 3u || (s[0] | 0x20u) != 'k' || (s[1] | 0x20u) != 'l' || s[2] != ':' || st->magic != Y101_MAGIC) {
        return;
    }
#ifdef YOW_V119
    if (v119_stamps(st) != 0) {
        return;
    }
#endif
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
    uint8_t msg[V112_MSG_BYTES];
    uint8_t key[16];
#ifdef YOW_V115
    /* 115: the proof is checked under the key the mat derives itself from its hardware secret (B27), never
     * under the live key the hub sends. */
    if (v115_adm_key(key) != 0) {
        v112_note(st, V112_RK_PROOF);
        return;
    }
#else
    if (st->has_live_key == 0u) {
        v112_note(st, V112_RK_PROOF);
        return;
    }
#endif
    msg[0] = 'R';
    msg[1] = 'K';
    msg[2] = 'Y';
    msg[3] = '1';
    for (uint32_t i = 0; i < 20u; i++) {
        msg[4u + i] = raw[i];
    }
#ifndef YOW_V115
    for (uint32_t i = 0; i < 16u; i++) {
        key[i] = st->live_key[i];
    }
#endif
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

#ifdef YOW_V113
enum {
    V113_RK_NO_ROW = 6,
    V113_RK_AMBIGUOUS = 7,
    V113_RK_READBACK = 8,
    V113_ACCOUNTS = 0xCF,
    V113_ROW_BYTES = 0x26,
    V113_ROWS = 8,
    V113_TABLE_BYTES = V113_ROWS * V113_ROW_BYTES,
    V113_ID_BYTES = 4,
    V113_KEY_BYTES = 32,
};

typedef int (*v113_get_row_fn_t)(void *, uint32_t);

static inline uint32_t v113_user_id(const uint8_t *row) {
    return v104_rd_u32(row);
}

static inline uint8_t v113_same(const uint8_t *a, const volatile uint8_t *b, uint32_t n) {
    for (uint32_t i = 0; i < n; i++) {
        if (a[i] != b[i]) {
            return 0u;
        }
    }
    return 1u;
}

#ifndef YOW_V114
/* 0x2D358 authenticates against 0xCF through 0x4E87C and stops at the first empty row.
 * Without an account selector in the authenticated request, only a sole row in slot 0 is unambiguous.
 * Write 0x79 first so a failure there cannot change the key the verifier accepts. */
V112_FN static uint8_t v113_apply(const volatile uint8_t *kl) {
    uint8_t *table = CALL_MALLOC(V113_TABLE_BYTES);
    if (table == 0) {
        return V112_RK_WRITE;
    }
    uint8_t result = V113_RK_NO_ROW;
    if (CALL_DB_GET(V113_ACCOUNTS, table, V113_TABLE_BYTES) != 0 || v113_user_id(table) == 0u) {
        goto out;
    }
    for (uint32_t i = 1; i < V113_ROWS; i++) {
        if (v113_user_id(table + i * V113_ROW_BYTES) != 0u) {
            result = V113_RK_AMBIGUOUS;
            goto out;
        }
    }
    uint8_t cur[V112_KEY_ITEM_BYTES];
    if (CALL_DB_GET(V112_KEY_ITEM, cur, V112_KEY_ITEM_BYTES) != 0 ||
        !v113_same(cur, kl, V112_KEY_ITEM_BYTES)) {
        if (CALL_DB_SET(V112_KEY_ITEM, (const void *)kl, V112_KEY_ITEM_BYTES) != 0) {
            result = V112_RK_WRITE;
            goto out;
        }
        if (CALL_DB_GET(V112_KEY_ITEM, cur, V112_KEY_ITEM_BYTES) != 0 ||
            !v113_same(cur, kl, V112_KEY_ITEM_BYTES)) {
            result = V113_RK_READBACK;
            goto out;
        }
    }
    uint8_t *row_key = table + V113_ID_BYTES;
    if (!v113_same(row_key, kl, V113_KEY_BYTES)) {
        for (uint32_t i = 0; i < V113_KEY_BYTES; i++) {
            row_key[i] = kl[i];
        }
        if (CALL_DB_SET(V113_ACCOUNTS, table, V113_TABLE_BYTES) != 0) {
            result = V112_RK_WRITE;
            goto out;
        }
    }
    uint32_t user = v113_user_id(table);
    int rc = ((v113_get_row_fn_t)0x4E87Du)(table, 0u);
    result = (rc == 0 && v113_user_id(table) == user &&
              v113_same(row_key, kl, V113_KEY_BYTES)) ? V112_RK_OK : V113_RK_READBACK;
out:
    for (uint32_t i = 0; i < V113_TABLE_BYTES; i++) {
        ((volatile uint8_t *)table)[i] = 0u;
    }
    CALL_FREE(table);
    return result;
}
#endif /* !YOW_V114 */
#endif /* YOW_V113 */

#ifdef YOW_V114
enum {
    V114_RK_NO_USER = 9,
    V114_USER_ITEM = 0x48,
    V114_USER_ITEM_BYTES = 0x52,
    V114_ROW_WORDS = 10,
};

typedef int (*v114_insert_fn_t)(const void *);

/* The account the hub lists in the session's accountids is the mat's current user (item 0x48, first u32).
 * The stock sync deletes every row of 0xCF that is not in that list (0x32022..0x320DA), so the row to
 * write is the one with that id. Present: only its 32 key bytes change. Absent (or no table): the stock
 * insert 0x4E96E puts {id, key, 0, 0} in front and zero-initialises a missing table. Other rows are never
 * touched. No user yet: nothing is written. Item 0x79 is written and verified first, as in 113. */
V112_FN static uint8_t v114_apply(const volatile uint8_t *kl) {
    uint32_t item48[V114_USER_ITEM_BYTES / 4u + 1u];
    if (CALL_DB_GET(V114_USER_ITEM, item48, V114_USER_ITEM_BYTES) != 0 || item48[0] == 0u) {
        return V114_RK_NO_USER;
    }
    const uint32_t user = item48[0];
    uint8_t *table = CALL_MALLOC(V113_TABLE_BYTES);
    if (table == 0) {
        return V112_RK_WRITE;
    }
    uint8_t result;
    uint8_t cur[V112_KEY_ITEM_BYTES];
    if (CALL_DB_GET(V112_KEY_ITEM, cur, V112_KEY_ITEM_BYTES) != 0 ||
        !v113_same(cur, kl, V112_KEY_ITEM_BYTES)) {
        if (CALL_DB_SET(V112_KEY_ITEM, (const void *)kl, V112_KEY_ITEM_BYTES) != 0) {
            result = V112_RK_WRITE;
            goto out;
        }
        if (CALL_DB_GET(V112_KEY_ITEM, cur, V112_KEY_ITEM_BYTES) != 0 ||
            !v113_same(cur, kl, V112_KEY_ITEM_BYTES)) {
            result = V113_RK_READBACK;
            goto out;
        }
    }
    uint32_t row[V114_ROW_WORDS];
    if (CALL_DB_GET(V113_ACCOUNTS, table, V113_TABLE_BYTES) != 0) {
        for (uint32_t i = 0; i < V113_TABLE_BYTES; i++) {
            table[i] = 0u;
        }
    }
    uint32_t at = V113_ROWS;
    for (uint32_t i = 0; i < V113_ROWS && at == V113_ROWS; i++) {
        if (v113_user_id(table + i * V113_ROW_BYTES) == user) {
            at = i;
        }
    }
    if (at != V113_ROWS) {
        uint8_t *row_key = table + at * V113_ROW_BYTES + V113_ID_BYTES;
        if (!v113_same(row_key, kl, V113_KEY_BYTES)) {
            for (uint32_t i = 0; i < V113_KEY_BYTES; i++) {
                row_key[i] = kl[i];
            }
            if (CALL_DB_SET(V113_ACCOUNTS, table, V113_TABLE_BYTES) != 0) {
                result = V112_RK_WRITE;
                goto out;
            }
        }
    } else {
        uint8_t *bytes = (uint8_t *)row;
        for (uint32_t i = 0; i < V114_ROW_WORDS * 4u; i++) {
            bytes[i] = 0u;
        }
        row[0] = user;
        for (uint32_t i = 0; i < V113_KEY_BYTES; i++) {
            bytes[V113_ID_BYTES + i] = kl[i];
        }
        ((v114_insert_fn_t)0x4E96Fu)(row);
    }
    result = V113_RK_READBACK;
    for (uint32_t i = 0; i < V113_ROWS; i++) {
        if (((v113_get_row_fn_t)0x4E87Du)(row, i) != 0) {
            break;
        }
        if (row[0] == user) {
            if (v113_same((const uint8_t *)row + V113_ID_BYTES, kl, V113_KEY_BYTES)) {
                result = V112_RK_OK;
            }
            break;
        }
    }
out:
    for (uint32_t i = 0; i < V113_TABLE_BYTES; i++) {
        ((volatile uint8_t *)table)[i] = 0u;
    }
    CALL_FREE(table);
    return result;
}
#endif

/* End of a sync (sync task, yow_wifim_cleanup): write the staged key with the stock setter. */
V112_FN void yow_v112_apply(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC || st->rk_dirty != 1u) {
        return;
    }
    st->rk_dirty = 0u;
    volatile uint8_t kl[V112_KEY_ITEM_BYTES];
#ifndef YOW_V113
    uint8_t cur[V112_KEY_ITEM_BYTES];
#endif
    for (uint32_t i = 0; i < V112_KEY_ITEM_BYTES; i++) {
        kl[i] = 0u;
#ifndef YOW_V113
        cur[i] = 0u;
#endif
    }
    for (uint32_t i = 0; i < 16u; i++) {
        uint8_t b = st->rk_key[i];
        uint8_t hi = (uint8_t)(b >> 4);
        uint8_t lo = (uint8_t)(b & 15u);
        kl[2u * i] = (uint8_t)(hi + (hi < 10u ? '0' : 'a' - 10));
        kl[2u * i + 1u] = (uint8_t)(lo + (lo < 10u ? '0' : 'a' - 10));
    }
#ifdef YOW_V119
    /* the stamp of the request is stored before it is acted on: a reboot cannot replay it */
    uint8_t code = v119_stamp_save(st) == 0 ? v114_apply(kl) : (uint8_t)V112_RK_WRITE;
#elif defined(YOW_V114)
    uint8_t code = v114_apply(kl);
#elif defined(YOW_V113)
    uint8_t code = v113_apply(kl);
#else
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
#endif
    for (uint32_t i = 0; i < V112_KEY_ITEM_BYTES; i++) {
        kl[i] = 0u;
    }
    for (uint32_t i = 0; i < 16u; i++) {
        st->rk_key[i] = 0u;
    }
    v112_note(st, code);
}

#ifdef YOW_V115
/* ---- 115: change the Wi-Fi network over the encrypted check-in, and the device-derived admin key (B27) ----
 *
 * Admin key. The mat derives it itself: SHA-256("ot-adm1:" + mac + ":" + secret)[0..16], mac = the 12 hex
 * digits of item 1 as lower case aa:bb:cc:dd:ee:ff, secret = the text of item 3 (the mat's hardware secret,
 * the string the hub keeps as the mat's secret). The hub derives the same value (admin_key in
 * custom_components/openthings/calibration.py). It is a different label than the live key, so a leaked live
 * key proves nothing here. Both admin headers (X-Yow-Kl, X-Yow-Wifi) are checked under it, and so are the
 * reports the mat sends back (YRKS, YWFS).
 *
 * Header `X-Yow-Wifi: <hex>` = u32 ts (LE), u8 version 1, u8 n, n bytes cipher, u64 tag (LE).
 *   plain  = {ssid length, ssid (1..32), password length, password (0 or 8..64)}, n = 2 + both lengths;
 *   cipher = plain XOR keystream, keystream block b (8 bytes) = SipHash-2-4(admin key, "YWK1" || ts || b);
 *   tag    = SipHash-2-4(admin key, "YWF1" || ts || 1 || n || cipher).
 * yow_v112_header (via v115_wifi_header) checks the tag, then the clock (+-900 s) and that ts is newer than the
 * last one taken, decrypts and stages the plain text in the state slot. Nothing else happens during the check-in.
 *
 * At the end of a sync that went well (yow_v115_cleanup from yow_wifim_cleanup):
 *   1. Test: leave the current network, run the stock WPP join (0x55F84, the one behind WPP 0x0103) with the new
 *      name and password: scan, join, DHCP. The stock saves nothing in this step. Its codes say why a join
 *      failed (2 no such network, 3 wrong password, 4 refused, 5 association failed, 6 handshake timed out,
 *      1 other, and DHCP failed). On a failure nothing in the Wi-Fi table is touched: report and go back.
 *   2. Commit: write the trial record (item 0x1F4: proof time, tries, ssid), then the stock saver 0x562D6 (the
 *      one behind the same WPP join): the new network becomes priority 1 of the stock five-slot table (item
 *      0x126) and the old one moves to priority 2, never deleted. The stock join walks that table in priority
 *      order, so a network that cannot be joined (power cut, AP gone) falls back to the old one by itself.
 *   3. Run the sync again (the stock cold retry), now on the new network.
 *   4. At the end of each later sync (v115_settle) with a trial record: new network is priority 1 and the sync
 *      went well = moved, record erased. Another network got priority 1 = the new one was not joinable, its slot
 *      is deleted (stock 0x5601C). The new network is priority 1 but the sync failed V115_TRIES times in a row
 *      = hub not reachable there: slot deleted, sync again on the old network.
 * A staged change of the same ssid (a new password) skips the trial: the test join already proved it.
 * The outcome is reported as a signed `YWFS` upload (clip.c). */
enum {
    V115_WF_JOIN = 6,  /* the new network could not be joined: wf_d0 = stock join code */
    V115_WF_DHCP = 7,  /* joined, but no address */
    V115_WF_HUB = 8,   /* committed, but the hub could not be reached on it: rolled back */
    V115_WF_LOST = 9,  /* committed, but the mat could not join it any more: rolled back */
    V116_WF_INTERRUPTED = 10,
    V119_WF_RADIO = 11, /* the stock radio request failed: no join was tried */
    V115_PLAIN_MAX = 98,
    V115_RAW_MAX = 112,
    V115_TABLE_ITEM = 0x126,
    V115_TABLE_BYTES = 0x404,
    V115_SLOT_BYTES = 0x6C,
    V115_SLOTS = 5,
    V115_PRIO_AT = 0x3FC,
    V115_CFG_BYTES = 0x188,
    V115_OUT_BYTES = 0x50,
    V115_TRIAL_ITEM = 0x1F4,
#ifdef YOW_V119
    V115_TRIAL_BYTES = 48 + V115_SLOT_BYTES + 16, /* fingerprint, backup slot and IP */
#elif defined(YOW_V116)
    V115_TRIAL_BYTES = 44 + V115_SLOT_BYTES + 16, /* also keep the slot and IP if replacing it in place */
#else
    V115_TRIAL_BYTES = 44,
#endif
    V115_TRIES = 3
};
#ifdef YOW_V119
#define V115_TRIAL_MAGIC 0x32465759u /* 'Y','W','F','2' */
#else
#define V115_TRIAL_MAGIC 0x31465759u /* 'Y','W','F','1' */
#endif

typedef int (*v115_join_fn_t)(void *, void *, void *, void *, void *);
typedef int (*v115_int_fn_t)(void);
typedef void (*v115_void_fn_t)(void);
typedef void (*v115_ptr_fn_t)(void *);
typedef void (*v115_u32_fn_t)(uint32_t);
typedef void (*v115_upd_fn_t)(void *, const void *, uint32_t);
typedef void (*v115_fin_fn_t)(void *, void *);
#define CALL_V115_JOIN(c, u, b, ip, o) (((v115_join_fn_t)0x55f85u)((c), (u), (b), (ip), (o)))
#define CALL_V115_SAVE(c) (((v115_ptr_fn_t)0x562d7u)((c)))
#define CALL_V115_DEL(i) (((v115_u32_fn_t)0x5601du)((i)))
#define CALL_V119_ERASE(i) (((v115_u32_fn_t)0x1e59du)((i)))
#define CALL_V115_REQ() (((v115_int_fn_t)0x2bea5u)())
#define CALL_V115_RELEASE() (((v115_void_fn_t)0x2c75du)())
#define CALL_V115_DEINIT() (((v115_void_fn_t)0x2becdu)())
#define CALL_V115_MAC(p) (((v115_ptr_fn_t)0xe355u)((p)))
#define CALL_V115_SECRET(p) (((v115_ptr_fn_t)0x4dd95u)((p)))
#define CALL_V115_SHA_INIT(c) (((v115_ptr_fn_t)0x1b6b9u)((c)))
#define CALL_V115_SHA_UPDATE(c, d, n) (((v115_upd_fn_t)0x1b711u)((c), (d), (n)))
#define CALL_V115_SHA_FINAL(c, o) (((v115_fin_fn_t)0x1b735u)((c), (o)))

static void v115_zero(volatile uint8_t *p, uint32_t n) {
    for (uint32_t i = 0; i < n; i++) {
        p[i] = 0u;
    }
}

static uint8_t v115_same(const uint8_t *a, const uint8_t *b, uint32_t n) {
    for (uint32_t i = 0; i < n; i++) {
        if (a[i] != b[i]) {
            return 0u;
        }
    }
    return 1u;
}

V112_FN static int v115_adm_key(uint8_t *out) {
    uint8_t mac[0x14];
    uint8_t sec[0x14];
    uint8_t msg[8 + 17 + 1 + 0x11];
    uint32_t ctx[28];
    uint8_t dig[32];
    v115_zero(mac, sizeof(mac));
    v115_zero(sec, sizeof(sec));
    CALL_V115_MAC(mac);
    CALL_V115_SECRET(sec);
    uint32_t n = 0;
    static const char label[8] = {'o', 't', '-', 'a', 'd', 'm', '1', ':'};
    for (uint32_t i = 0; i < 8u; i++) {
        msg[n++] = (uint8_t)label[i];
    }
    uint32_t digits = 0;
    for (uint32_t i = 0; i < 0x12u && mac[i] != 0u && digits < 13u; i++) {
        int d = v112_nib(mac[i]);
        if (d < 0) {
            continue;
        }
        if (digits != 12u) {
            if (digits != 0u && (digits & 1u) == 0u) {
                msg[n++] = ':';
            }
            msg[n++] = (uint8_t)((uint32_t)d + ((uint32_t)d < 10u ? '0' : 'a' - 10));
        }
        digits++;
    }
    uint32_t sl = 0;
    while (sl < 0x11u && sec[sl] != 0u) {
        sl++;
    }
    int rc = -1;
    if (digits == 12u && sl != 0u) {
        msg[n++] = ':';
        for (uint32_t i = 0; i < sl; i++) {
            msg[n++] = sec[i];
        }
        CALL_V115_SHA_INIT(ctx);
        CALL_V115_SHA_UPDATE(ctx, msg, n);
        CALL_V115_SHA_FINAL(ctx, dig);
        for (uint32_t i = 0; i < 16u; i++) {
            out[i] = dig[i];
        }
        rc = 0;
    }
    v115_zero(sec, sizeof(sec));
    v115_zero(msg, sizeof(msg));
    v115_zero((uint8_t *)ctx, sizeof(ctx));
    v115_zero(dig, sizeof(dig));
    return rc;
}

/* A failure never replaces an outcome still waiting to be reported; a success always does. */
V112_FN static void v115_note(volatile yow_state_t *st, uint8_t code, uint8_t d0, uint8_t d1, uint32_t ts) {
#ifdef YOW_V119
    if (st->wf_rep == 0u || code == V112_RK_OK || st->wf_tries >= V112_REPORT_TRIES) {
#else
    if (st->wf_rep == 0u || code == V112_RK_OK) {
#endif
        st->wf_rep = code;
        st->wf_tries = 0u;
        st->wf_d0 = d0;
        st->wf_d1 = d1;
        st->wf_rts = ts;
    }
}

/* XOR the keystream of proof time ts over buf. */
V112_FN static void v115_xor(const uint8_t *key, uint32_t ts, uint8_t *buf, uint32_t n) {
    uint8_t m[12];
    m[0] = 'Y';
    m[1] = 'W';
    m[2] = 'K';
    m[3] = '1';
    v104_wr_u32(m + 4, ts);
    for (uint32_t b = 0; b * 8u < n; b++) {
        v104_wr_u32(m + 8, b);
        uint64_t ks = v104_siphash24(key, m, 12u);
        for (uint32_t j = 0; j < 8u && b * 8u + j < n; j++) {
            buf[b * 8u + j] ^= (uint8_t)(ks >> (8u * j));
        }
    }
}

V112_FN static void v115_wifi_header(volatile yow_state_t *st, const uint8_t *s, uint32_t len) {
    while (len != 0u && *s == ' ') {
        s++;
        len--;
    }
    uint8_t raw[V115_RAW_MAX];
    uint32_t n = len / 2u;
    if ((len & 1u) != 0u || n < 14u || n > (uint32_t)V115_RAW_MAX || v112_unhex(s, raw, n) != 0 || raw[4] != 1u ||
        n != 14u + (uint32_t)raw[5]) {
        v115_note(st, V112_RK_FORMAT, 0u, 0u, st->wf_ts);
        return;
    }
    uint32_t ts = v104_rd_u32(raw);
    if (ts <= st->wf_ts) {
        return; /* the same proof again (every response of a check-in carries it), or an older one */
    }
    uint32_t clen = raw[5];
    uint8_t key[16];
    uint8_t msg[4 + 6 + V115_PLAIN_MAX];
/* 115 read the last accepted stamp (volatile) at the error site. 116 must
 * echo the rejected offer so the hub can match it to the pending job. */
#ifdef YOW_V116
#define V115_REPORT_TS ts
#else
#define V115_REPORT_TS st->wf_ts
#endif
    if (v115_adm_key(key) != 0) {
        v115_note(st, V112_RK_PROOF, 0u, 0u, V115_REPORT_TS);
        return;
    }
    msg[0] = 'Y';
    msg[1] = 'W';
    msg[2] = 'F';
    msg[3] = '1';
    for (uint32_t i = 0; i < 6u + clen; i++) {
        msg[4u + i] = raw[i];
    }
    if (clen > (uint32_t)V115_PLAIN_MAX || v104_siphash24(key, msg, 10u + clen) != v104_rd_u64(raw + 6u + clen)) {
        v115_note(st, V112_RK_PROOF, 0u, 0u, V115_REPORT_TS);
        v115_zero(key, 16u);
        return;
    }
    uint32_t now = CALL_EPOCH();
    uint32_t skew = (ts > now) ? (ts - now) : (now - ts);
    if (now < (uint32_t)V112_CLOCK_MIN || skew > (uint32_t)V112_SKEW_S) {
        v115_note(st, V112_RK_CLOCK, 0u, 0u, V115_REPORT_TS);
        v115_zero(key, 16u);
        return;
    }
#undef V115_REPORT_TS
    uint8_t *plain = raw + 6;
    v115_xor(key, ts, plain, clen);
    v115_zero(key, 16u);
    uint32_t sl = plain[0];
    uint32_t pl = (clen >= 2u && sl < clen) ? plain[1u + sl] : 0xFFu;
    if (sl == 0u || sl > 32u || pl > 64u || (pl != 0u && pl < 8u) || clen != 2u + sl + pl) {
        v115_note(st, V112_RK_FORMAT, 0u, 0u, ts);
        v115_zero(raw, sizeof(raw));
        return;
    }
    for (uint32_t i = 0; i < clen; i++) {
        st->wf_buf[i] = plain[i];
    }
    v115_zero(raw, sizeof(raw));
    st->wf_n = (uint8_t)clen;
    st->wf_ts = ts;
    V112_DMB();
    st->wf_dirty = 1u;
}

/* The slot of the stock table (0x404 bytes) that holds ssid, or the one with priority 1 when ssid is 0; -1 if none. */
V112_FN static int v115_find(const uint8_t *table, const uint8_t *ssid, uint32_t sl) {
    for (uint32_t i = 0; i < (uint32_t)V115_SLOTS; i++) {
        uint8_t prio = table[V115_PRIO_AT + i];
        if (prio == 0u) {
            continue;
        }
        const uint8_t *slot = table + i * V115_SLOT_BYTES;
        if (ssid == 0) {
            if (prio == 1u) {
                return (int)i;
            }
        } else if (v104_rd_u32(slot + 0x20) == sl && v115_same(slot, ssid, sl) != 0u) {
            return (int)i;
        }
    }
    return -1;
}

#ifndef YOW_V119 /* 119 mirrors from the table it already holds (v119_mirror) */
/* Make item 9 (the single stock config the join falls back to when every slot failed) the slot that is
 * priority 1 now. The stock saver wrote the new network there. */
V112_FN static void v115_mirror(void) {
    uint8_t *table = CALL_MALLOC(V115_TABLE_BYTES);
    if (table == 0) {
        return;
    }
    if (CALL_DB_GET(V115_TABLE_ITEM, table, V115_TABLE_BYTES) == 0) {
        int first = v115_find(table, 0, 0u);
        if (first >= 0) {
            CALL_DB_SET(9u, table + (uint32_t)first * V115_SLOT_BYTES, V115_SLOT_BYTES);
        }
    }
    v115_zero(table, V115_TABLE_BYTES);
    CALL_FREE(table);
}

#endif

#ifdef YOW_V119
#include "wifi_v119.h"
#elif defined(YOW_V116)
/* Both paths use the same trial. The stock saver keys by SSID: changing the
 * current password would otherwise overwrite the only working slot. */
V112_FN static int v116_commit(uint8_t *cfg, uint8_t *table, uint32_t ts) {
    uint32_t words[V115_TRIAL_BYTES / 4u];
    uint8_t *rec = (uint8_t *)words;
    uint32_t sl = v104_rd_u32(cfg + 0x20);
    int cur = v115_find(table, 0, 0u);
    if (cur < 0 || sl == 0u || sl > 32u ||
        (CALL_DB_GET(V115_TRIAL_ITEM, rec, V115_TRIAL_BYTES) == 0 && words[0] == V115_TRIAL_MAGIC)) {
        return V112_RK_WRITE;
    }
    v115_zero(rec, V115_TRIAL_BYTES);
    words[0] = V115_TRIAL_MAGIC;
    words[1] = ts;
    rec[9] = (uint8_t)sl;
    for (uint32_t i = 0; i < sl; i++) {
        rec[12u + i] = cfg[i];
    }
    if (cur == v115_find(table, cfg, sl)) {
        rec[10] = 1u;
        for (uint32_t i = 0; i < V115_SLOT_BYTES; i++) {
            rec[44u + i] = table[(uint32_t)cur * V115_SLOT_BYTES + i];
        }
        for (uint32_t i = 0; i < 16u; i++) {
            rec[44u + V115_SLOT_BYTES + i] = table[0x3acu + (uint32_t)cur * 16u + i];
        }
    }
    int saved = V112_RK_WRITE;
    if (CALL_DB_SET(V115_TRIAL_ITEM, rec, V115_TRIAL_BYTES) == 0 &&
        CALL_DB_GET(V115_TRIAL_ITEM, table, V115_TRIAL_BYTES) == 0 &&
        v115_same(table, rec, V115_TRIAL_BYTES)) {
        CALL_V115_SAVE(cfg);
        if (CALL_DB_GET(V115_TABLE_ITEM, table, V115_TABLE_BYTES) == 0) {
            int first = v115_find(table, 0, 0u);
            if (first >= 0 && v115_same(table + (uint32_t)first * V115_SLOT_BYTES, cfg, V115_SLOT_BYTES)) {
                saved = 0;
            } else {
                v115_mirror();
                v115_zero(rec, V115_TRIAL_BYTES);
                CALL_DB_SET(V115_TRIAL_ITEM, rec, V115_TRIAL_BYTES);
            }
        }
    }
    v115_zero(rec, V115_TRIAL_BYTES);
    return saved;
}

/* Successful WPP probe. A new installation has no network to roll back to.
 * For a move, return a correlation stamp in the otherwise unused final word. */
V112_FN void yow_v116_ble_save(uint8_t *cfg, uint8_t *out) {
    uint8_t *table = CALL_MALLOC(V115_TABLE_BYTES);
    out[0x45] = 3u;
    if (table == 0) {
        return;
    }
    if (((v115_int_fn_t)0x55e39u)() == 0) {
        CALL_V115_SAVE(cfg);
        if (CALL_DB_GET(V115_TABLE_ITEM, table, V115_TABLE_BYTES) == 0) {
            int first = v115_find(table, 0, 0u);
            if (first >= 0 && v115_same(table + (uint32_t)first * V115_SLOT_BYTES, cfg, V115_SLOT_BYTES)) {
                out[0x45] = 0u;
            }
        }
    } else if (CALL_DB_GET(V115_TABLE_ITEM, table, V115_TABLE_BYTES) == 0) {
        uint32_t stamp = (CALL_TICK() & 0x3fffffffu) | 0x80000000u;
        if (v116_commit(cfg, table, stamp) == 0) {
            v104_wr_u32(out + 0x48, stamp);
            out[0x45] = 0u;
        }
    }
    v115_zero(table, V115_TABLE_BYTES);
    CALL_FREE(table);
}
#endif

#ifndef YOW_V119
/* 0 = no trial, 1 = sync again (Wi-Fi released), 2 = trial still running */
V112_FN static int v115_settle(volatile yow_state_t *st, int sync_rc) {
    uint32_t recw[V115_TRIAL_BYTES / 4u];
    uint8_t *rec = (uint8_t *)recw;
#ifdef YOW_V116
    rec[10] = 0u; /* a short 115 record has no backup */
#endif
    if (CALL_DB_GET(V115_TRIAL_ITEM, rec, V115_TRIAL_BYTES) != 0 || recw[0] != V115_TRIAL_MAGIC) {
        return 0;
    }
    uint8_t *table = CALL_MALLOC(V115_TABLE_BYTES);
    if (table == 0) {
        return 2;
    }
    int idx = -1;
    int first = -1;
    uint32_t sl = rec[9];
    int have = (sl <= 32u && CALL_DB_GET(V115_TABLE_ITEM, table, V115_TABLE_BYTES) == 0);
    if (have) {
        idx = v115_find(table, rec + 12, sl);
        first = v115_find(table, 0, 0u);
    }
    v115_zero(table, V115_TABLE_BYTES);
    CALL_FREE(table);
    if (!have) {
        return 2;
    }
    uint8_t code = V112_RK_OK;
    int retry = 0;
    if (idx < 0) {
        code = V115_WF_LOST;
        v115_mirror();
    } else if (first != idx) {
        code = V115_WF_LOST;
#ifndef YOW_V116
        CALL_V115_DEL((uint32_t)idx);
        v115_mirror();
#endif
    } else if (sync_rc != 0) {
        if ((uint32_t)rec[8] + 1u < (uint32_t)V115_TRIES) {
            rec[8]++;
            CALL_DB_SET(V115_TRIAL_ITEM, rec, V115_TRIAL_BYTES);
            return 2;
        }
        code = V115_WF_HUB;
        retry = 1;
#ifndef YOW_V116
        CALL_V115_DEL((uint32_t)idx);
        v115_mirror();
#endif
    }
#ifdef YOW_V116
    if (code != V112_RK_OK && idx >= 0) {
        if (rec[10] == 1u) {
            typedef int (*put_slot_t)(void *, void *);
            if (((put_slot_t)0x56145u)(rec + 44, rec + 44 + V115_SLOT_BYTES) != 0) {
                return 2;
            }
            retry = 1;
        } else {
            typedef int (*delete_slot_t)(uint32_t);
            if (((delete_slot_t)0x5601du)((uint32_t)idx) != 0) {
                return 2;
            }
        }
        v115_mirror();
    }
#endif
    uint32_t ts = recw[1];
    v115_zero(rec, V115_TRIAL_BYTES);
    CALL_DB_SET(V115_TRIAL_ITEM, rec, V115_TRIAL_BYTES);
    v115_note(st, code, 0u, 0u, ts);
    if (retry != 0) {
        CALL_V115_RELEASE();
        CALL_V115_DEINIT();
    }
    return retry;
}
#endif

/* The staged change: test, commit, sync again. Returns 1 when Wi-Fi was left (the sync must run again). */
V112_FN static int v115_change(volatile yow_state_t *st) {
    uint8_t plain[V115_PLAIN_MAX];
    uint32_t n = st->wf_n;
    for (uint32_t i = 0; i < n; i++) {
        plain[i] = st->wf_buf[i];
    }
    v115_zero(st->wf_buf, sizeof(st->wf_buf));
    st->wf_n = 0u;
    st->wf_dirty = 0u;
    const uint32_t ts = st->wf_ts;
    const uint32_t sl = plain[0];
    const uint32_t pl = plain[1u + sl];
    const uint8_t *pass = plain + 2u + sl;
    uint8_t *table = CALL_MALLOC(V115_TABLE_BYTES);
    uint8_t *cfg = CALL_MALLOC(V115_CFG_BYTES);
    uint8_t *out = CALL_MALLOC(V115_OUT_BYTES);
    uint8_t code = V112_RK_WRITE;
    uint8_t d0 = 0u;
    uint8_t d1 = 0u;
    int retry = 0;
    if (table != 0 && cfg != 0 && out != 0 && CALL_DB_GET(V115_TABLE_ITEM, table, V115_TABLE_BYTES) == 0
#ifdef YOW_V119
        && v119_stamp_save(st) == 0 /* the stamp of this request is stored before anything is changed */
#endif
    ) {
        v115_zero(cfg, V115_CFG_BYTES);
        v115_zero(out, V115_OUT_BYTES);
        for (uint32_t i = 0; i < sl; i++) {
            cfg[i] = plain[1u + i];
        }
        v104_wr_u32(cfg + 0x20, sl);
        for (uint32_t i = 0; i < pl; i++) {
            cfg[0x24u + i] = pass[i];
        }
        v104_wr_u32(cfg + 0x64, pl);
        int same = v115_find(table, cfg, sl);
        int cur = v115_find(table, 0, 0u);
        const uint8_t *slot = table + (uint32_t)(same < 0 ? 0 : same) * V115_SLOT_BYTES;
        if (same >= 0 && same == cur && v104_rd_u32(slot + 0x64) == pl && v115_same(slot + 0x24, cfg + 0x24, pl) != 0u) {
            code = V112_RK_OK; /* already the network in use, with this password */
        } else {
            CALL_V115_RELEASE();
            CALL_V115_DEINIT();
            retry = 1;
#ifdef YOW_V119
            int rq = CALL_V115_REQ();
#else
            CALL_V115_REQ();
#endif
            uint8_t bssid[8];
            v115_zero(bssid, sizeof(bssid));
            out[0] = 0xFFu;
            out[1] = 0xFFu;
            out[2] = 0xFFu;
            out[0x44] = 0xFFu;
            out[0x45] = 0xFFu;
            for (uint32_t i = 0; i < 4u; i++) {
                out[0x48u + i] = 0xFFu;
            }
#ifdef YOW_V119
            int rc = rq != 0 ? rq : CALL_V115_JOIN(cfg, cfg + 0x6C, bssid, cfg + 0xAD, out);
#else
            int rc = CALL_V115_JOIN(cfg, cfg + 0x6C, bssid, cfg + 0xAD, out);
#endif
            d0 = out[0];
            d1 = out[1];
            CALL_V115_RELEASE();
            CALL_V115_DEINIT();
#ifdef YOW_V119
            if (rq != 0) {
                code = V119_WF_RADIO;
                d0 = d1 = 0u;
            } else
#endif
            if (rc != 0 || d0 != 0u || d1 != 0u) {
                code = (d0 != 0u) ? V115_WF_JOIN : V115_WF_DHCP;
            } else {
#ifdef YOW_V119
                code = (uint8_t)v119_commit(cfg, table, ts, 0u);
#elif defined(YOW_V116)
                code = (uint8_t)v116_commit(cfg, table, ts);
#else
                uint32_t recw[V115_TRIAL_BYTES / 4u];
                uint8_t *rec = (uint8_t *)recw;
                v115_zero(rec, V115_TRIAL_BYTES);
                recw[0] = V115_TRIAL_MAGIC;
                recw[1] = ts;
                rec[9] = (uint8_t)sl;
                for (uint32_t i = 0; i < sl; i++) {
                    rec[12u + i] = cfg[i];
                }
                int armed = (same >= 0) || CALL_DB_SET(V115_TRIAL_ITEM, rec, V115_TRIAL_BYTES) == 0;
                if (armed) {
                    CALL_V115_SAVE(cfg);
                    uint32_t i2 = CALL_DB_GET(V115_TABLE_ITEM, table, V115_TABLE_BYTES);
                    int now_first = (i2 == 0u) ? v115_find(table, 0, 0u) : -1;
                    if (now_first >= 0 && now_first == v115_find(table, cfg, sl)) {
                        code = (same >= 0) ? V112_RK_OK : 0u; /* a new network waits for its trial */
                    } else if (same < 0) {
                        v115_zero(rec, V115_TRIAL_BYTES);
                        CALL_DB_SET(V115_TRIAL_ITEM, rec, V115_TRIAL_BYTES);
                    }
                }
#endif
            }
        }
    }
    if (code != 0u) {
        v115_note(st, code, d0, d1, ts);
    }
    v115_zero(plain, sizeof(plain));
    if (cfg != 0) {
        v115_zero(cfg, V115_CFG_BYTES);
        CALL_FREE(cfg);
    }
    if (table != 0) {
        v115_zero(table, V115_TABLE_BYTES);
        CALL_FREE(table);
    }
    if (out != 0) {
        CALL_FREE(out);
    }
    return retry;
}

/* End of a sync (sync task, yow_wifim_cleanup). Returns 1 when Wi-Fi was released and the stock connection
 * manager must run the sync again; the caller resets the session time stamp like the stock standby retry. */
V112_FN int yow_v115_cleanup(int sync_rc) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC) {
        return 0;
    }
    int trial = v115_settle(st, sync_rc);
    if (trial == 1) {
        return 1;
    }
    /* Unlike 115, do not apply stale credentials after a failed or occupied sync. */
#ifdef YOW_V116
    if (st->wf_dirty && (trial != 0 || sync_rc != 0 || st->fast_in_bed != 0u)) {
        v115_zero(st->wf_buf, sizeof(st->wf_buf));
        st->wf_dirty = 0u;
        st->wf_n = 0u;
        v115_note(st, V116_WF_INTERRUPTED, 0u, 0u, st->wf_ts);
    }
#endif
    if (trial == 0 && st->wf_dirty == 1u && sync_rc == 0 && st->fast_in_bed == 0u) {
        return v115_change(st);
    }
    return 0;
}
#endif /* YOW_V115 */


#ifdef YOW_V121
/* 121: once Wi-Fi is kept on an idle empty bed, turn 802.11 power save on (mode 2) and leave it on for as long as
 * the association lasts: the mat stays associated and wakes itself to send. Stock never sends WLC_SET_PM, so power
 * save is off after every chip power-up, and every Wi-Fi release powers the chip off; yow_wifim_cleanup forgets
 * radio_naps after every new join. Nothing here runs before a sync.
 *
 * One command per association, called from the connection manager task only. It never waits for memory (one
 * allocation attempt) and skips when another command holds the sender. The stock sender still takes its semaphore
 * without a limit and waits 400 ticks (ms) for the chip's reply. Only an accepted command is remembered; otherwise
 * the next good empty-bed sync tries once more. */
typedef uint32_t (*v121_sem_take_fn_t)(uint32_t, uint32_t, uint32_t);
typedef uint32_t (*v121_sem_give_fn_t)(uint32_t, uint32_t);
typedef uint32_t (*v121_buf_alloc_fn_t)(void **, uint32_t, uint32_t, uint32_t);
typedef uint8_t *(*v121_buf_data_fn_t)(void *);
typedef uint32_t (*v121_ioctl_send_fn_t)(uint32_t, uint32_t, void *, void *, uint32_t);
#define CALL_SEM_TAKE(sem, ticks) (((v121_sem_take_fn_t)0x4d921u)((sem), (ticks), 0u))
#define CALL_SEM_GIVE(sem) (((v121_sem_give_fn_t)0x4d933u)((sem), 0u))
#define CALL_BUF_ALLOC(buf, len, retries) (((v121_buf_alloc_fn_t)0x4d815u)((buf), 0u, (len), (retries)))
#define CALL_BUF_DATA(buf) (((v121_buf_data_fn_t)0x4d86du)((buf)))
#define CALL_IOCTL_SEND(type, cmd, buf, resp, itf) (((v121_ioctl_send_fn_t)0xc28du)((type), (cmd), (buf), (resp), (itf)))
enum {
    V121_IOCTL_SEM = 0x1fff30cc, /* held by the sender from the request to the reply */
    V121_IOCTL_HEADER = 0x24,    /* bytes the sender needs in front of the value */
    V121_IOCTL_SET = 2,
    V121_STA_ITF = 0,
    V121_WLC_SET_PM = 86,
    V121_PM_FAST = 2,
    V121_WIFIM_UP = 4,
};

V112_FN void yow_radio_nap(void) {
    volatile yow_state_t *const st = YOW_STATE;
    void *buf;
    if (st->radio_naps != 0u || *(volatile uint8_t *)0x1fff4694u != V121_WIFIM_UP
        || CALL_SEM_TAKE(V121_IOCTL_SEM, 0u) != 0u) {
        return;
    }
    (void)CALL_SEM_GIVE(V121_IOCTL_SEM);
    if (CALL_BUF_ALLOC(&buf, V121_IOCTL_HEADER + sizeof(uint32_t), 0u) != 0u) {
        return;
    }
    *(uint32_t *)(CALL_BUF_DATA(buf) + V121_IOCTL_HEADER) = V121_PM_FAST;
    if (CALL_IOCTL_SEND(V121_IOCTL_SET, V121_WLC_SET_PM, buf, 0, V121_STA_ITF) == 0u) {
        st->radio_naps = 1u;
    }
}
#endif

#endif
