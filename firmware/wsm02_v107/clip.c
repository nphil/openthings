/* WSM02 v107 snoring clip recorder.
 *
 * Linked into dead UART-shell code holes (one section per function, see build.py), never into the
 * extension area. Entry points called from elsewhere: yow_clip_feed (every microphone block),
 * yow_clip_minute (once per minute record), yow_clip_cmd (response header scanner),
 * yow_clip_flush (end of a sync), yow_clip_sync_hook (replaces one stock call at sync start).
 *
 * Variant: RAM only. One clip is encoded as IMA ADPCM into a single heap block, then uploaded
 * through the stock binary uploader during the next sync. Nothing is written to flash.
 *
 * Wire format (little endian): 16-byte header 'YSNC', version 1, codec 1, right shift,
 * flags (bit0 aborted), u16 rate 8152, u16 samples per block 1200, u32 epoch of the clip start;
 * then blocks of (int16 predictor, u8 step index, u8 zero, 600 bytes, low nibble first).
 */
#include "yow_state.h"

#ifndef CLIP_SHIFT
#define CLIP_SHIFT 8
#endif
#ifndef CLIP_HEAP_MARGIN
#define CLIP_HEAP_MARGIN 24576u
#endif

#define CLIP_FN __attribute__((used, noinline))
#define CLIP_INLINE static inline __attribute__((always_inline))

enum {
    CLIP_SAMPLES = 1200,
    CLIP_BLOCK_BYTES = 4 + CLIP_SAMPLES / 2,
    CLIP_MAX_BLOCKS = 56,
    CLIP_HEADER_BYTES = 16,
    CLIP_WIRE_MAX = CLIP_HEADER_BYTES + CLIP_MAX_BLOCKS * CLIP_BLOCK_BYTES,
    CLIP_RESP_BYTES = 256,
    CLIP_MIN_GAP_MS = 600000,
    CLIP_NIGHT_GAP_MS = 28800000,
    CLIP_MAX_PER_NIGHT = 6,
    CLIP_MAX_ATTEMPTS = 2,
    CLIP_UPLOAD_TYPE = 9,
    CLIP_NV_ITEM = 0x1F3,
    CLIP_NV_MAGIC = 0x31434C59, /* 'YLC1' */
    MIC_MUTE_ITEM = 0xF4,
    ST_RECORDING = 1,
    ST_READY = 2,
    FL_HAVE_LAST = 1,
    FL_NV_LOADED = 2,
    FL_MUTE_CLEAR = 4,
};

typedef struct {
    int16_t pred;
    uint8_t idx;
    uint8_t state;
    uint16_t nblocks;
    uint8_t aborted;
    uint8_t attempts;
    uint32_t sent;
    uint8_t wire[CLIP_WIRE_MAX];
    uint8_t resp[CLIP_RESP_BYTES];
} clip_t;

typedef struct {
    uint32_t magic;
    uint8_t on;
    uint8_t pad[3];
} clip_nv_t;

typedef int (*db_get_fn_t)(uint16_t, void *, uint16_t);
typedef int (*db_set_fn_t)(uint16_t, const void *, uint16_t);
typedef void *(*malloc_fn_t)(uint32_t);
typedef void (*free_fn_t)(void *);
typedef uint32_t (*u32_fn_t)(void);
typedef void (*sync_push_fn_t)(uint32_t, uint32_t, uint32_t);
typedef void (*mask_get_fn_t)(void *);
typedef int (*body_cb_t)(uint8_t *, uint32_t, void *);
typedef int (*post_bin_fn_t)(uint32_t, void *, body_cb_t, void *);
typedef int (*parse_fn_t)(const void *, int32_t *);

#define WIFIM_STATE (*(volatile uint8_t *)0x1fff4694u)
#define SNORE_VAR (*(volatile uint32_t *)0x1fff2730u)
#define HEAP_FREE_VAR (*(volatile uint32_t *)0x1fff3894u)
#define CALL_DB_GET(id, p, l) (((db_get_fn_t)0x5308fu)((id), (p), (l)))
#define CALL_DB_SET(id, p, l) (((db_set_fn_t)0x1e501u)((id), (p), (l)))
#define CALL_MALLOC(n) (((malloc_fn_t)0x49d11u)((n)))
#define CALL_FREE(p) (((free_fn_t)0x49d21u)((p)))
#define CALL_TICK() (((u32_fn_t)0x36ea1u)())
#define CALL_EPOCH() (((u32_fn_t)0x553e1u)())
#define CALL_SYNC_TICK() (((u32_fn_t)0x374b1u)())
#define CALL_SYNC_PUSH(a, t, c) (((sync_push_fn_t)0x9041u)((a), (t), (c)))
#define CALL_MASK_GET(p) (((mask_get_fn_t)0x1f3a1u)((p)))
#define CALL_POST_BIN(t, r, cb, ctx) (((post_bin_fn_t)0x31a0du)((t), (r), (cb), (ctx)))
#define CALL_PARSE(r, s) (((parse_fn_t)0x31505u)((r), (s)))

static const int16_t step_tab[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
};
static const int8_t idx_tab[8] = {-1, -1, -1, -1, 2, 4, 6, 8};

CLIP_INLINE int32_t to_pcm16(int32_t sample24) {
    int32_t s = sample24 >> CLIP_SHIFT;
    if (s > 32767) {
        s = 32767;
    } else if (s < -32768) {
        s = -32768;
    }
    return s;
}

CLIP_INLINE uint32_t ima_encode(int32_t *pred, int32_t *idx, int32_t sample24) {
    int32_t s = to_pcm16(sample24);
    int32_t diff = s - *pred;
    uint32_t code = 0;
    if (diff < 0) {
        code = 8;
        diff = -diff;
    }
    int32_t step = step_tab[*idx];
    int32_t vp = step >> 3;
    if (diff >= step) {
        code |= 4;
        diff -= step;
        vp += step;
    }
    step >>= 1;
    if (diff >= step) {
        code |= 2;
        diff -= step;
        vp += step;
    }
    step >>= 1;
    if (diff >= step) {
        code |= 1;
        vp += step;
    }
    int32_t p = (code & 8) ? *pred - vp : *pred + vp;
    if (p > 32767) {
        p = 32767;
    } else if (p < -32768) {
        p = -32768;
    }
    *pred = p;
    int32_t i = *idx + idx_tab[code & 7];
    if (i < 0) {
        i = 0;
    } else if (i > 88) {
        i = 88;
    }
    *idx = i;
    return code;
}

CLIP_FN void yow_clip_encode_block(clip_t *c, const int32_t *samples) {
    uint8_t *out = c->wire + CLIP_HEADER_BYTES + (uint32_t)c->nblocks * CLIP_BLOCK_BYTES;
    int32_t pred = c->pred;
    int32_t idx = c->idx;
    out[0] = (uint8_t)pred;
    out[1] = (uint8_t)((uint32_t)pred >> 8);
    out[2] = (uint8_t)idx;
    out[3] = 0;
    uint8_t *p = out + 4;
    for (uint32_t i = 0; i < CLIP_SAMPLES; i += 2) {
        uint32_t lo = ima_encode(&pred, &idx, samples[i]);
        uint32_t hi = ima_encode(&pred, &idx, samples[i + 1]);
        *p++ = (uint8_t)(lo | (hi << 4));
    }
    c->pred = (int16_t)pred;
    c->idx = (uint8_t)idx;
    c->nblocks++;
}

CLIP_FN static void clip_drop(volatile yow_state_t *st, clip_t *c) {
    st->clip_buf = 0u;
    CALL_FREE(c);
}

CLIP_FN static void clip_finish(volatile yow_state_t *st, clip_t *c) {
    if (c->nblocks == 0u) {
        clip_drop(st, c);
        return;
    }
    c->wire[7] = c->aborted;
    __asm__ volatile("dmb" ::: "memory");
    c->state = ST_READY;
    CALL_SYNC_PUSH(5u, CALL_SYNC_TICK(), 0xFFFFFFFFu);
}

CLIP_FN static void clip_start(volatile yow_state_t *st, const int32_t *samples) {
    if (st->clip_optin == 0u || (st->clip_flags & FL_MUTE_CLEAR) == 0u) {
        return;
    }
    if (st->fast_in_bed == 0u || WIFIM_STATE >= 2u || st->mic_tail_blocks != 0u) {
        return;
    }
    uint32_t now = CALL_TICK();
    uint32_t count = st->clip_count;
    if ((st->clip_flags & FL_HAVE_LAST) != 0u) {
        uint32_t gap = now - st->clip_last_ms;
        if (gap >= (uint32_t)CLIP_NIGHT_GAP_MS) {
            count = 0u;
        } else if (gap < (uint32_t)CLIP_MIN_GAP_MS) {
            return;
        }
    } else {
        count = 0u;
    }
    if (count >= CLIP_MAX_PER_NIGHT) {
        return;
    }
    if (HEAP_FREE_VAR < (uint32_t)sizeof(clip_t) + CLIP_HEAP_MARGIN) {
        return;
    }
    clip_t *c = (clip_t *)CALL_MALLOC((uint32_t)sizeof(clip_t));
    if (c == 0) {
        return;
    }
    uint8_t *w = c->wire;
    c->nblocks = 0u;
    c->aborted = 0u;
    c->attempts = 0u;
    c->sent = 0u;
    c->idx = 0u;
    c->pred = (int16_t)to_pcm16(samples[0]);
    uint32_t epoch = CALL_EPOCH();
    w[0] = 'Y';
    w[1] = 'S';
    w[2] = 'N';
    w[3] = 'C';
    w[4] = 1;
    w[5] = 1;
    w[6] = CLIP_SHIFT;
    w[7] = 0;
    w[8] = (uint8_t)(8152u & 0xFFu);
    w[9] = (uint8_t)(8152u >> 8);
    w[10] = (uint8_t)(CLIP_SAMPLES & 0xFF);
    w[11] = (uint8_t)(CLIP_SAMPLES >> 8);
    w[12] = (uint8_t)epoch;
    w[13] = (uint8_t)(epoch >> 8);
    w[14] = (uint8_t)(epoch >> 16);
    w[15] = (uint8_t)(epoch >> 24);
    c->resp[0] = 0u;
    c->state = ST_RECORDING;
    st->clip_count = (uint8_t)(count + 1u);
    st->clip_last_ms = now;
    st->clip_flags |= FL_HAVE_LAST;
    yow_clip_encode_block(c, samples);
    __asm__ volatile("dmb" ::: "memory");
    st->clip_buf = (uint32_t)c;
}

/* Called first thing in every microphone block, before the stock code and the Wi-Fi blanker. */
CLIP_FN void yow_clip_feed(const int32_t *samples, int32_t count) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC || count != CLIP_SAMPLES) {
        return;
    }
    uint8_t snoring = (uint8_t)SNORE_VAR != 0u;
    uint8_t rising = (snoring != 0u && st->clip_prev_snore == 0u) ? 1u : 0u;
    st->clip_prev_snore = snoring;
    clip_t *c = (clip_t *)st->clip_buf;
    if (c == 0) {
        if (rising != 0u) {
            clip_start(st, samples);
        }
        return;
    }
    if (c->state != ST_RECORDING) {
        return;
    }
    if (st->clip_optin == 0u || (st->clip_flags & FL_MUTE_CLEAR) == 0u) {
        clip_drop(st, c);
        return;
    }
    if (WIFIM_STATE >= 2u || st->mic_tail_blocks != 0u || st->fast_in_bed == 0u) {
        c->aborted = 1u;
        clip_finish(st, c);
        return;
    }
    yow_clip_encode_block(c, samples);
    if (c->nblocks >= CLIP_MAX_BLOCKS) {
        clip_finish(st, c);
    }
}

CLIP_FN static int clip_mute_clear(void) {
    uint8_t m = 1u;
    return CALL_DB_GET(MIC_MUTE_ITEM, &m, 1u) == 0 && m == 0u;
}

CLIP_FN static void clip_load_nv(volatile yow_state_t *st) {
    if ((st->clip_flags & FL_NV_LOADED) != 0u) {
        return;
    }
    clip_nv_t nv;
    uint8_t found = CALL_DB_GET(CLIP_NV_ITEM, &nv, (uint16_t)sizeof(nv)) == 0 && nv.magic == CLIP_NV_MAGIC;
    st->clip_flags |= FL_NV_LOADED;
    if (st->clip_cmd == 0u) {
        st->clip_optin = (found != 0u && nv.on == 1u) ? 1u : 0u;
    }
}

/* Once per minute record (processing task, next to the stock mic-mute read). */
CLIP_FN void yow_clip_minute(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC) {
        return;
    }
    clip_load_nv(st);
    if (clip_mute_clear()) {
        st->clip_flags |= FL_MUTE_CLEAR;
    } else {
        st->clip_flags &= (uint8_t)~FL_MUTE_CLEAR;
    }
}

CLIP_FN static int clip_match(const uint8_t *s, uint32_t len, const char *lit) {
    uint32_t i = 0;
    while (lit[i] != '\0') {
        uint8_t b = (i < len) ? s[i] : 0u;
        if (b >= 'A' && b <= 'Z') {
            b = (uint8_t)(b | 0x20u);
        }
        if (b != (uint8_t)lit[i]) {
            return 0;
        }
        i++;
    }
    return i == len;
}

/* X-Yow-Cmd value from the hub (a TLS response header). RAM effect is immediate. */
CLIP_FN void yow_clip_cmd(const uint8_t *s, uint32_t len) {
    volatile yow_state_t *const st = YOW_STATE;
    if (clip_match(s, len, "clips_on")) {
        st->clip_optin = 1u;
        st->clip_cmd = 1u;
    } else if (clip_match(s, len, "clips_off")) {
        st->clip_optin = 0u;
        st->clip_cmd = 2u;
    }
}

/* Writes a received clips_on / clips_off to NVRAM (sync task). */
CLIP_FN void yow_clip_flush(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC || st->clip_cmd == 0u) {
        return;
    }
    clip_nv_t nv;
    nv.magic = CLIP_NV_MAGIC;
    nv.on = (st->clip_cmd == 1u) ? 1u : 0u;
    nv.pad[0] = 0u;
    nv.pad[1] = 0u;
    nv.pad[2] = 0u;
    if (CALL_DB_SET(CLIP_NV_ITEM, &nv, (uint16_t)sizeof(nv)) == 0) {
        st->clip_cmd = 0u;
    }
}

CLIP_FN int yow_clip_body(uint8_t *dst, uint32_t max, void *ctx) {
    clip_t *c = (clip_t *)ctx;
    uint32_t total = CLIP_HEADER_BYTES + (uint32_t)c->nblocks * CLIP_BLOCK_BYTES;
    uint32_t n = total - c->sent;
    if (n > max) {
        n = max;
    }
    const uint8_t *src = c->wire + c->sent;
    for (uint32_t i = 0; i < n; i++) {
        dst[i] = src[i];
    }
    c->sent += n;
    return (int)n;
}

CLIP_FN void yow_clip_sync(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC) {
        return;
    }
    clip_load_nv(st);
    yow_clip_flush();
    clip_t *c = (clip_t *)st->clip_buf;
    if (c == 0 || c->state != ST_READY) {
        return;
    }
    if (st->clip_optin == 0u || !clip_mute_clear()) {
        clip_drop(st, c);
        return;
    }
    c->sent = 0u;
    c->resp[0] = 0u;
    int32_t status = -1;
    int rc = CALL_POST_BIN(CLIP_UPLOAD_TYPE, c->resp, yow_clip_body, c);
    if (rc == 0 && CALL_PARSE(c->resp, &status) == 0 && status == 0) {
        clip_drop(st, c);
    } else if (++c->attempts >= CLIP_MAX_ATTEMPTS) {
        clip_drop(st, c);
    }
}

/* Replaces the stock "bl 0x1F3A0" (debug mask copy) right after the session starts. */
CLIP_FN void yow_clip_sync_hook(void *mask_out) {
    CALL_MASK_GET(mask_out);
    yow_clip_sync();
}
