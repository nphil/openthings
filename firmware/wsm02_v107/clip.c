/* WSM02 v109 snoring clip recorder.
 *
 * Linked into dead UART-shell code holes (one section per function, see build.py), never into the
 * extension area. Entry points called from elsewhere: yow_clip_feed (every microphone block),
 * yow_clip_minute (once per minute record), yow_clip_cmd (response header scanner),
 * yow_clip_flush (end of a sync), yow_clip_sync_hook (replaces one stock call at sync start),
 * yow_clip_idle (every microphone block with Wi-Fi down: idle heap and sync cost measurement).
 *
 * RAM only. One clip is encoded as IMA ADPCM into a single heap block, then uploaded through the
 * stock binary uploader during the next sync. Nothing is written to flash.
 *
 * Start: up to 122, on the rising edge of the stock snoring flag, which the detector raises about
 * three minutes after the snoring began. 123 (YOW_V123) starts from the detector's own live
 * probability instead, keeps trying while it stays high, and picks the right shift per clip.
 *
 * The clip length is chosen when the clip starts, from the heap that is really free: what a sync
 * needs (the larger of 11,264 bytes and the largest cost measured on this mat) plus a margin stay
 * free. Fewer than 8 blocks fit: no clip. The sample rate is halved (pairs of samples averaged), so
 * one wire block of 1200 samples covers two microphone blocks. 129 (YOW_V129) averages eight samples
 * instead: what a mattress lets through of a snore lies below 200 Hz, above that a clip held only hiss.
 * One wire block then covers eight microphone blocks and the same memory four times the sound.
 *
 * Wire format (little endian): 16-byte header 'YSNC', version 1, codec 1, right shift,
 * flags (bit0 aborted), u16 rate 4076 (129: 1019), u16 samples per block 1200, u32 epoch of the clip start;
 * then blocks of (int16 predictor, u8 step index, u8 zero, 600 bytes, low nibble first). The block
 * count is the body length; only complete blocks are sent.
 */
#include "yow_state.h"

#ifndef CLIP_SHIFT
#define CLIP_SHIFT 8
#endif
#ifndef CLIP_HEAP_MARGIN
#define CLIP_HEAP_MARGIN 4096u
#endif

#define CLIP_FN __attribute__((used, noinline))
#define CLIP_INLINE static inline __attribute__((always_inline))

enum {
    CLIP_MIC_SAMPLES = 1200, /* microphone samples per call of yow_clip_feed */
    CLIP_SAMPLES = 1200,     /* output samples per wire block */
#ifdef YOW_V129
    CLIP_AVERAGED = 8, /* microphone samples averaged into one output sample */
#else
    CLIP_AVERAGED = 2,
#endif
    CLIP_PARTS = CLIP_SAMPLES * CLIP_AVERAGED / CLIP_MIC_SAMPLES, /* microphone blocks in one wire block */
    CLIP_PART_BYTES = CLIP_SAMPLES / 2 / CLIP_PARTS,
    CLIP_BLOCK_BYTES = 4 + CLIP_SAMPLES / 2,
    CLIP_RATE = 8152 / CLIP_AVERAGED,
    CLIP_MAX_BLOCKS = 56,
    CLIP_MIN_BLOCKS = 8,
    CLIP_HEADER_BYTES = 16,
    CLIP_RESP_BYTES = 256,
    CLIP_SYNC_RESERVE_MIN = 11264,
    CLIP_MALLOC_HEADER = 8, /* heap_5 block header, counted against the free heap besides the request */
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
    uint16_t nblocks; /* complete blocks */
    uint8_t aborted;
    uint8_t attempts;
    uint32_t sent;
    uint8_t cap;   /* blocks this allocation holds */
    uint8_t phase; /* microphone blocks already in the open wire block: 0 opens one, CLIP_PARTS - 1 completes it */
    uint8_t resp[CLIP_RESP_BYTES];
    uint8_t wire[]; /* CLIP_HEADER_BYTES, then cap blocks */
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
#define HEAP_MIN_VAR (*(volatile uint32_t *)0x1fff3890u)
#define CALL_DB_GET(id, p, l) (((db_get_fn_t)0x5308fu)((id), (p), (l)))
#define CALL_DB_SET(id, p, l) (((db_set_fn_t)0x1e501u)((id), (p), (l)))
#define CALL_MALLOC(n) (((malloc_fn_t)0x49d11u)((n)))
#define CALL_FREE(p) (((free_fn_t)0x49d21u)((p)))
#define CALL_TICK() (((u32_fn_t)0x36ea1u)())
#define CALL_EPOCH() (((u32_fn_t)0x553e1u)())
#ifdef YOW_V130
#define CALL_USER_ID() (((u32_fn_t)0x28781u)())
#define CALL_EVENT_POST(ev) (((void (*)(const void *))0x318d9u)((ev)))
#define CALL_PRESENCE_GET(a) (((int (*)(void *))0x5965fu)((a)))
#endif
#define CALL_SYNC_TICK() (((u32_fn_t)0x374b1u)())
#define CALL_SYNC_PUSH(a, t, c) (((sync_push_fn_t)0x9041u)((a), (t), (c)))
#define CALL_MASK_GET(p) (((mask_get_fn_t)0x1f3a1u)((p)))
#define CALL_POST_BIN(t, r, cb, ctx) (((post_bin_fn_t)0x31a0du)((t), (r), (cb), (ctx)))
#define CALL_PARSE(r, s) (((parse_fn_t)0x31505u)((r), (s)))

#ifdef YOW_V112
/* SipHash lives here (not in the extension) in the 112 image: the hole copy serves the extension too. */
#define LIVE_NOINLINE static __attribute__((used, noinline))
#include "v104_prim.h"
#include "admin_v112.h"

enum {
    V112_REPORT_BYTES = 20
};

typedef struct {
    uint8_t body[V112_REPORT_BYTES];
    uint32_t sent;
    uint8_t resp[CLIP_RESP_BYTES];
} v112_report_t;
#endif

#ifdef YOW_V123
/* The stock snoring detector's buffers (context 0x1FFF2590, detector 0x45F00 in the processing task). */
#define SNORE_AMP ((volatile const uint16_t *)0x1fff2590u) /* mean |sample| of each microphone block, about 30 s */
#define SNORE_PROB ((volatile const int16_t *)0x1fff2734u) /* last 90 forest outputs, one each 1.9 s, 1024 = 100 % */
#define SNORE_NEXT ((uint32_t)(uint16_t)SNORE_PROB[CLIP_PROB_SLOTS]) /* 0x1FFF27E8: slot of SNORE_PROB written next */
_Static_assert(CLIP_SHIFT == 5, "clip_pick_shift returns 2 to 5");

enum {
    CLIP_AMP_SLOTS = 203,
    CLIP_PROB_SLOTS = 90,
    CLIP_LIVE_LEVEL = 512, /* 50 %: from here the hub counts snoring too */
    CLIP_LIVE_RUN = 24,    /* evaluations in a row (about 45 s) before a clip starts: shorter highs are common in quiet nights */
};
#endif

static const int16_t step_tab[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
};
static const int8_t idx_tab[8] = {-1, -1, -1, -1, 2, 4, 6, 8};

CLIP_INLINE int32_t to_pcm16(int32_t sample24, uint32_t shift) {
#ifdef YOW_V123
    return __builtin_arm_ssat(sample24 >> shift, 16); /* saturates; one instruction, the shift is in a register here */
#else
    int32_t s = sample24 >> shift;
    if (s > 32767) {
        s = 32767;
    } else if (s < -32768) {
        s = -32768;
    }
    return s;
#endif
}

#ifdef YOW_V129
/* Average of eight microphone samples (24 bits each, so the sum fits), shifted to 16 bits. */
CLIP_INLINE int32_t clip_avg(const int32_t *samples, uint32_t shift) {
    int32_t sum = 0;
    for (uint32_t i = 0; i < CLIP_AVERAGED; i++) {
        sum += samples[i];
    }
    return to_pcm16(sum, shift + 3u);
}
#else
/* Average of two microphone samples, each already shifted to 16 bits. */
CLIP_INLINE int32_t clip_avg(const int32_t *samples, uint32_t shift) {
    return (to_pcm16(samples[0], shift) + to_pcm16(samples[1], shift)) >> 1;
}
#endif

CLIP_INLINE uint32_t ima_encode(int32_t *pred, int32_t *idx, int32_t s) {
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

#ifdef YOW_V129
/* One microphone block: 1200 samples become 150 averaged samples, 75 bytes of an eighth of a wire block. */
CLIP_FN void yow_clip_encode_part(clip_t *c, const int32_t *samples) {
    uint8_t *out = c->wire + CLIP_HEADER_BYTES + (uint32_t)c->nblocks * CLIP_BLOCK_BYTES;
    const uint32_t shift = c->wire[6];
    int32_t pred = c->pred;
    int32_t idx = c->idx;
    uint32_t part = c->phase;
    if (part == 0u) {
        out[0] = (uint8_t)pred;
        out[1] = (uint8_t)((uint32_t)pred >> 8);
        out[2] = (uint8_t)idx;
        out[3] = 0;
    }
    out += 4u + part * CLIP_PART_BYTES;
    uint32_t low = 0u;
    for (uint32_t i = 0; i < CLIP_MIC_SAMPLES / CLIP_AVERAGED; i++) {
        uint32_t code = ima_encode(&pred, &idx, clip_avg(samples, shift));
        samples += CLIP_AVERAGED;
        if ((i & 1u) == 0u) {
            low = code;
        } else {
            *out++ = (uint8_t)(low | (code << 4));
        }
    }
    c->pred = (int16_t)pred;
    c->idx = (uint8_t)idx;
    part++;
    if (part == CLIP_PARTS) {
        part = 0u;
        c->nblocks++;
    }
    c->phase = (uint8_t)part;
}
#define CLIP_ENCODE yow_clip_encode_part
#else
/* One microphone block: 1200 samples become 600 averaged samples, 300 bytes of half a wire block. */
CLIP_FN void yow_clip_encode_half(clip_t *c, const int32_t *samples) {
    uint8_t *out = c->wire + CLIP_HEADER_BYTES + (uint32_t)c->nblocks * CLIP_BLOCK_BYTES;
#ifdef YOW_V123
    const uint32_t shift = c->wire[6];
#else
    const uint32_t shift = CLIP_SHIFT;
#endif
    int32_t pred = c->pred;
    int32_t idx = c->idx;
    if (c->phase == 0u) {
        out[0] = (uint8_t)pred;
        out[1] = (uint8_t)((uint32_t)pred >> 8);
        out[2] = (uint8_t)idx;
        out[3] = 0;
        out += 4;
    } else {
        out += 4 + CLIP_PART_BYTES;
    }
    for (uint32_t i = 0; i < CLIP_MIC_SAMPLES; i += 4) {
        uint32_t lo = ima_encode(&pred, &idx, clip_avg(samples + i, shift));
        uint32_t hi = ima_encode(&pred, &idx, clip_avg(samples + i + 2, shift));
        *out++ = (uint8_t)(lo | (hi << 4));
    }
    c->pred = (int16_t)pred;
    c->idx = (uint8_t)idx;
    if (c->phase == 0u) {
        c->phase = 1u;
    } else {
        c->phase = 0u;
        c->nblocks++;
    }
}
#define CLIP_ENCODE yow_clip_encode_half
#endif

CLIP_FN static void clip_drop(volatile yow_state_t *st, clip_t *c) {
    st->clip_buf = 0u;
    CALL_FREE(c);
}

CLIP_FN static void clip_finish(volatile yow_state_t *st, clip_t *c) {
    if (c->nblocks == 0u) {
        clip_drop(st, c);
        return;
    }
    c->wire[7] = c->aborted; /* an unfinished last block is not counted and not sent */
    __asm__ volatile("dmb" ::: "memory");
    c->state = ST_READY;
    CALL_SYNC_PUSH(5u, CALL_SYNC_TICK(), 0xFFFFFFFFu);
}

/* What one sync takes from the free heap: the larger of the fixed floor and the largest cost measured. */
CLIP_FN static uint32_t clip_sync_reserve(volatile yow_state_t *st) {
    uint32_t measured = (uint32_t)st->sync_cost8 << 3;
    return measured > (uint32_t)CLIP_SYNC_RESERVE_MIN ? measured : (uint32_t)CLIP_SYNC_RESERVE_MIN;
}

#ifdef YOW_V123
/* True once per new detector evaluation while the last CLIP_LIVE_RUN are at the snoring level. */
CLIP_FN static int clip_snoring_now(volatile yow_state_t *st) {
    uint32_t next = SNORE_NEXT;
    if (next == st->clip_eval) {
        return 0;
    }
    st->clip_eval = (uint8_t)next;
    for (uint32_t back = CLIP_LIVE_RUN; back != 0u; back--) {
        next = (next != 0u ? next : CLIP_PROB_SLOTS) - 1u;
        if (SNORE_PROB[next] < CLIP_LIVE_LEVEL) {
            return 0;
        }
    }
    return 1;
}

/* Right shift for a new clip, from the loudest block of the last 30 s: that level times 8 (the headroom for
 * the peaks inside a block) still fits 16 bits. Below 16,383: 2; below 32,767: 3; below 65,535: 4. The stored
 * levels stop at 65535: a sound that loud keeps 5 (CLIP_SHIFT). Anything beyond the headroom saturates. */
CLIP_FN static uint32_t clip_pick_shift(void) {
    uint32_t loud = 0u;
    for (uint32_t i = 0u; i < CLIP_AMP_SLOTS; i++) {
        uint32_t level = SNORE_AMP[i];
        if (level > loud) {
            loud = level;
        }
    }
    return 20u - (uint32_t)__builtin_clz((loud + 1u) | 0x2000u);
}
#endif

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
    uint32_t free_now = HEAP_FREE_VAR;
    uint32_t fixed = (uint32_t)offsetof(clip_t, wire) + CLIP_HEADER_BYTES + CLIP_MALLOC_HEADER;
    uint32_t keep = clip_sync_reserve(st) + CLIP_HEAP_MARGIN + fixed;
    if (free_now < keep + (uint32_t)CLIP_MIN_BLOCKS * CLIP_BLOCK_BYTES) {
        return;
    }
    uint32_t blocks = (free_now - keep) / CLIP_BLOCK_BYTES;
    if (blocks > CLIP_MAX_BLOCKS) {
        blocks = CLIP_MAX_BLOCKS;
    }
    clip_t *c = (clip_t *)CALL_MALLOC((uint32_t)offsetof(clip_t, wire) + CLIP_HEADER_BYTES + blocks * CLIP_BLOCK_BYTES);
#ifdef YOW_V123
    /* The attempt is remembered whether it got memory or not: a null allocation waits out the gap like a clip
     * instead of being asked again at every evaluation. A night that expired here stays reset; only a clip counts. */
    st->clip_count = (uint8_t)(count + (c != 0 ? 1u : 0u));
    st->clip_last_ms = now;
    st->clip_flags |= FL_HAVE_LAST;
#endif
    if (c == 0) {
        return;
    }
    /* The allocator's low-water mark restarts here, so the clip itself is not counted as sync cost. */
    uint32_t after = HEAP_FREE_VAR;
    HEAP_MIN_VAR = after;
    st->idle_last8 = (uint16_t)(after >> 3);
    uint8_t *w = c->wire;
#ifdef YOW_V123
    const uint32_t shift = clip_pick_shift();
#else
    const uint32_t shift = CLIP_SHIFT;
#endif
    c->nblocks = 0u;
    c->aborted = 0u;
    c->attempts = 0u;
    c->sent = 0u;
    c->cap = (uint8_t)blocks;
    c->phase = 0u;
    c->idx = 0u;
    c->pred = (int16_t)clip_avg(samples, shift);
    uint32_t epoch = CALL_EPOCH();
    w[0] = 'Y';
    w[1] = 'S';
    w[2] = 'N';
    w[3] = 'C';
    w[4] = 1;
    w[5] = 1;
    w[6] = (uint8_t)shift;
    w[7] = 0;
    w[8] = (uint8_t)(CLIP_RATE & 0xFFu);
    w[9] = (uint8_t)(CLIP_RATE >> 8);
    w[10] = (uint8_t)(CLIP_SAMPLES & 0xFF);
    w[11] = (uint8_t)(CLIP_SAMPLES >> 8);
    w[12] = (uint8_t)epoch;
    w[13] = (uint8_t)(epoch >> 8);
    w[14] = (uint8_t)(epoch >> 16);
    w[15] = (uint8_t)(epoch >> 24);
    c->resp[0] = 0u;
    c->state = ST_RECORDING;
#ifndef YOW_V123
    st->clip_count = (uint8_t)(count + 1u);
    st->clip_last_ms = now;
    st->clip_flags |= FL_HAVE_LAST;
#endif
    CLIP_ENCODE(c, samples);
    __asm__ volatile("dmb" ::: "memory");
    st->clip_buf = (uint32_t)c;
}

/* Called first thing in every microphone block, before the stock code and the Wi-Fi blanker. */
CLIP_FN void yow_clip_feed(const int32_t *samples, int32_t count) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC || count != CLIP_MIC_SAMPLES) {
        return;
    }
#ifdef YOW_V123
    clip_t *c = (clip_t *)st->clip_buf;
    if (c == 0) {
        /* level, not edge: a start refused by a gate is tried again at the next evaluation */
        if (st->clip_optin != 0u && clip_snoring_now(st) != 0) {
            clip_start(st, samples);
        }
        return;
    }
#else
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
#endif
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
    CLIP_ENCODE(c, samples);
    if (c->phase == 0u && c->nblocks >= c->cap) {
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

#ifdef YOW_V130
void yow_v130_answer(void); /* presence_v111.h */
#endif

/* X-Yow-Cmd value from the hub (a TLS response header). RAM effect is immediate. */
CLIP_FN void yow_clip_cmd(const uint8_t *s, uint32_t len) {
    volatile yow_state_t *const st = YOW_STATE;
    if (clip_match(s, len, "clips_on")) {
        st->clip_optin = 1u;
        st->clip_cmd = 1u;
    } else if (clip_match(s, len, "clips_off")) {
        st->clip_optin = 0u;
        st->clip_cmd = 2u;
#ifdef YOW_V130
    } else if (clip_match(s, len, "beside")) {
        yow_v130_answer();
#endif
#ifdef YOW_V131
    } else if (clip_match(s, len, "detail")) {
        st->want_detail = 1u;
#endif
    }
}

#if defined(YOW_V131) && !defined(HOST_TEST)
/* 131: stock sends the full minute data (CSV) and the debug streams at most every 6 hours, by a constant in each of two
 * places. Both now ask here for that constant: nothing to wait for in a sync in which the hub sent "detail", stock's
 * 0x545F s in every other. The sites want it in different registers and still need the other ones, so no C call. */
#define V131_LIMIT(name, reg)                                                                                  \
    __attribute__((naked)) CLIP_FN void name(void) {                                                           \
        __asm__ volatile("movw " reg ", #:lower16:%c0\n movt " reg ", #:upper16:%c0\n ldrb " reg ", [" reg "]\n" \
                         "cmp " reg ", #0\n ite eq\n movweq " reg ", #0x545f\n movne " reg ", #0\n bx lr"        \
                         : : "i"(0x1fff5c68u + offsetof(yow_state_t, want_detail)));                           \
    }
V131_LIMIT(yow_v131_limit_csv, "r3")
V131_LIMIT(yow_v131_limit_debug, "r2")
#endif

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

#ifdef YOW_V115
/* 115: both outcome reports (YRKS re-key, YWFS Wi-Fi change) are signed with the admin key the mat derives
 * itself (admin_v112.h), not the live key. 'YWFS': 'YWFS', 1, outcome, stock join code, DHCP code, u32 time of
 * the proof it answers, u64 SipHash-2-4 tag over the first 12 bytes. Same uploader, same try limit as YRKS. */
CLIP_FN int yow_v112_body(uint8_t *dst, uint32_t max, void *ctx) {
    v112_report_t *r = (v112_report_t *)ctx;
    uint32_t n = (uint32_t)V112_REPORT_BYTES - r->sent;
    if (n > max) {
        n = max;
    }
    for (uint32_t i = 0; i < n; i++) {
        dst[i] = r->body[r->sent + i];
    }
    r->sent += n;
    return (int)n;
}

CLIP_FN static void v115_send(volatile yow_state_t *st, uint8_t wifi) {
    uint8_t rep = wifi ? st->wf_rep : st->rk_rep;
    uint8_t tries = wifi ? st->wf_tries : st->rk_tries;
    if (rep == 0u || tries >= V112_REPORT_TRIES) {
        return;
    }
    uint8_t key[16];
    if (v115_adm_key(key) != 0) {
        return;
    }
    v112_report_t *r = (v112_report_t *)CALL_MALLOC(sizeof(v112_report_t));
    if (r == 0) {
        return;
    }
    r->body[0] = 'Y';
    r->body[1] = wifi ? 'W' : 'R';
    r->body[2] = wifi ? 'F' : 'K';
    r->body[3] = 'S';
    r->body[4] = 1u;
    r->body[5] = rep;
    r->body[6] = wifi ? st->wf_d0 : 0u;
    r->body[7] = wifi ? st->wf_d1 : 0u;
    v104_wr_u32(r->body + 8, wifi ? st->wf_rts : st->rk_ts);
    v104_wr_u64(r->body + 12, v104_siphash24(key, r->body, 12u));
    r->sent = 0u;
    r->resp[0] = 0u;
    if (wifi) {
        st->wf_tries++;
    } else {
        st->rk_tries++;
    }
    int32_t status = -1;
    int rc = CALL_POST_BIN(CLIP_UPLOAD_TYPE, r->resp, yow_v112_body, r);
    if (rc == 0 && CALL_PARSE(r->resp, &status) == 0 && status == 0) {
        if (wifi) {
            st->wf_rep = 0u;
        } else {
            st->rk_rep = 0u;
        }
    }
    CALL_FREE(r);
}
#elif defined(YOW_V112)
CLIP_FN int yow_v112_body(uint8_t *dst, uint32_t max, void *ctx) {
    v112_report_t *r = (v112_report_t *)ctx;
    uint32_t n = (uint32_t)V112_REPORT_BYTES - r->sent;
    if (n > max) {
        n = max;
    }
    for (uint32_t i = 0; i < n; i++) {
        dst[i] = r->body[r->sent + i];
    }
    r->sent += n;
    return (int)n;
}

/* Reports the outcome of a re-key to the hub as one small upload of the stock binary uploader (type 9, like
 * a clip, but the magic is YRKS): 'YRKS', 1, outcome, 0, 0, u32 time of the proof taken, u64 SipHash-2-4 tag
 * under the live key over the first 12 bytes. Tried at most V112_REPORT_TRIES times per outcome; the hub
 * repeating the header starts a new outcome. */
CLIP_FN static void v112_report(volatile yow_state_t *st) {
    if (st->rk_rep == 0u || st->rk_tries >= V112_REPORT_TRIES || st->has_live_key == 0u) {
        return;
    }
    v112_report_t *r = (v112_report_t *)CALL_MALLOC(sizeof(v112_report_t));
    if (r == 0) {
        return;
    }
    uint8_t key[16];
    for (uint32_t i = 0; i < 16u; i++) {
        key[i] = st->live_key[i];
    }
    r->body[0] = 'Y';
    r->body[1] = 'R';
    r->body[2] = 'K';
    r->body[3] = 'S';
    r->body[4] = 1u;
    r->body[5] = st->rk_rep;
    r->body[6] = 0u;
    r->body[7] = 0u;
    v104_wr_u32(r->body + 8, st->rk_ts);
    v104_wr_u64(r->body + 12, v104_siphash24(key, r->body, 12u));
    r->sent = 0u;
    r->resp[0] = 0u;
    st->rk_tries++;
    int32_t status = -1;
    int rc = CALL_POST_BIN(CLIP_UPLOAD_TYPE, r->resp, yow_v112_body, r);
    if (rc == 0 && CALL_PARSE(r->resp, &status) == 0 && status == 0) {
        st->rk_rep = 0u;
    }
    CALL_FREE(r);
}
#endif

CLIP_FN void yow_clip_sync(void) {
    volatile yow_state_t *const st = YOW_STATE;
    if (st->magic != Y101_MAGIC) {
        return;
    }
    clip_load_nv(st);
    yow_clip_flush();
#ifdef YOW_V112
#ifdef YOW_V115
    v115_send(st, 0u);
    v115_send(st, 1u);
#else
    v112_report(st);
#endif
#endif
    clip_t *c = (clip_t *)st->clip_buf;
    if (c == 0 || c->state != ST_READY) {
        return;
    }
    if (st->clip_optin == 0u || !clip_mute_clear()) {
        clip_drop(st, c);
        return;
    }
    if (HEAP_FREE_VAR < CLIP_HEAP_MARGIN) {
        /* This runs with the session already up, so the handshake is paid for and the clip's sizing at
         * its start is what covers it. Free heap below the margin means the sync has eaten into memory
         * that was promised to stay free: free the clip, never retry it. */
        clip_drop(st, c);
        if (st->clip_dropped != 0xFFu) {
            st->clip_dropped++;
        }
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

/* Every microphone block with Wi-Fi down and no blanking tail. Measures what a sync costs: the
 * allocator's low-water mark was reset to the previous sample, so previous sample minus mark is the
 * deepest dip since then. Then the mark restarts from the current free heap. */
CLIP_FN void yow_clip_idle(void) {
    volatile yow_state_t *const st = YOW_STATE;
    uint32_t heap = HEAP_FREE_VAR;
    uint32_t last = (uint32_t)st->idle_last8 << 3;
    if (last != 0u) {
        uint32_t low = HEAP_MIN_VAR;
        if (last > low) {
            uint32_t cost = (last - low + 7u) >> 3;
            if (cost > 0xFFFFu) {
                cost = 0xFFFFu;
            }
            if (cost > st->sync_cost8) {
                st->sync_cost8 = (uint16_t)cost;
            }
        }
    }
    HEAP_MIN_VAR = heap;
    st->idle_last8 = (uint16_t)(heap >> 3);
}

#ifdef YOW_PRESENCE_V111
#include "presence_v111.h"
#endif

#ifdef YOW_V125
#define NV_FN CLIP_FN
#ifndef DMB
#define DMB() __asm__ volatile("dmb" ::: "memory")
#endif
#include "calib_nv.h"
#endif
