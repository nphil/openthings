/* Shared reserved-RAM state and calibration NVRAM ABI for WSM02 v107. */
#ifndef YOW_STATE_H
#define YOW_STATE_H

#include <stddef.h>
#include <stdint.h>

/* Interrupts off around a look and a store that another task may not come between. */
#ifdef HOST_TEST
#define NV_IRQ_OFF(was) ((was) = 0u)
#define NV_IRQ_BACK(was) ((void)(was))
#else
#define NV_IRQ_OFF(was) __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(was)::"memory")
#define NV_IRQ_BACK(was) __asm__ volatile("msr primask, %0" ::"r"(was) : "memory")
#endif

#ifdef YOW_V119
/* 119 carries a split response header line to the next TLS read (8 more bytes), so it has its own magic. 121 has
 * the same layout and keeps it, so that its connect path is the same code as 119's; the reset handler zeroes the
 * slot's magic at every boot, so an update still starts clean. */
enum { Y101_MAGIC = 0x39313159u };       /* 'Y','1','1','9' */
#elif defined(YOW_V115)
/* 115 grows the slot again (the staged Wi-Fi change), so it has its own magic. */
enum { Y101_MAGIC = 0x35313159u };       /* 'Y','1','1','5' */
#elif defined(YOW_V112)
/* A new magic, so the first start after the update clears the larger slot instead of reading old heap bytes. */
enum { Y101_MAGIC = 0x32313159u };       /* 'Y','1','1','2' */
#else
enum { Y101_MAGIC = 0x31303159u };       /* 'Y','1','0','1' */
#endif
enum { YOW_CALIB_MAGIC = 0x32414359u };  /* 'Y','C','A','2' */
enum { YOW_CALIB_ITEM = 0x1F2u };
enum { YOW_LIVE_UDP_PORT = 8446u };
#ifdef YOW_V127
/* 127 keeps two counts of a stay in partial_hi and partial_cnt. Low 12 bits: the ticks since the last heartbeat score
 * above V127_CLEAR, stopping at V127_HOUR (29.9 min on 127, which took a tick for 2 s; 59.7 min on 128); the hook keeps it. Top 4 bits: the ticks that speak against
 * "asleep", up to 8, kept by yow_v111_stay_tick as before. An empty mat reaches a score of 228. */
#ifdef YOW_V128
enum { V127_HOUR = 0xE00 };
#else
enum { V127_HOUR = 0x700 };
#endif
enum { V127_CLEAR = 240, V127_NO_PULSE = 0x10 };
#endif
#ifdef YOW_V128
/* 128 counts on in those top 4 bits: past V128_SILENCE (the 8 ticks above) one step per 32 ticks without a score of
 * V128_BEAT, the lowest that is a heartbeat (V124_NOBODY in presence_v111.h). */
enum { V128_SILENCE = 0x80, V128_BEAT = 50 };
#endif

#ifdef YOW_V130
/* 130: side_light, moved on 5 times a second by v130_side (presence_v111.h). */
enum {
    V130_ASK = 50,    /* 10 s with little weight: the hub is asked, once */
    V130_YES = 51,    /* the answer came (yow_clip_cmd); from here it counts to V130_DONE (41 s) */
    V130_DONE = 255,  /* no answer counts any more until the weight has been back for a while */
    V130_BACK = 255,  /* side_back: that while, 51 s; turning over again and again is no string of questions */
    V130_SCORE = 400, /* a clearer heartbeat is the sleeper's own, whatever the answer */
    V130_EVENT_LIGHT = 78
};
#endif

typedef struct {
    /* Offsets 0..39 preserve exact v101-v103 binary layout (pending_cmd at 35). */
    uint32_t magic;
    uint8_t fast_in_bed;
    uint8_t stock_seen_in_bed;
    uint8_t used_standby;
    uint8_t standby_retried;
    uint8_t sensitive_cached;
    uint8_t mic_tail_blocks;
    /* v111 reuses the fields the entry logic needs only out of bed, and the one the exit logic needs only in
     * bed, so the layout stays exactly the same: in bed partial_cnt (low byte of the no-heartbeat tick count),
     * stay_ref (this stay's empty level) and stay_lie (the weight on the mat while someone is alive on it);
     * out of bed idle_hold (ticks the empty level has been off) and idle_ref (the empty level now). */
    union { uint8_t forest_in_cnt; uint8_t partial_cnt; };
    union { uint8_t empty_ticks; uint8_t idle_hold; };
    union { uint16_t enter_high_cnt; uint16_t stay_ref; };
    union { uint16_t enter_drop_cnt; uint16_t stay_lie; };
    union { uint16_t exit_ema; uint16_t idle_ref; };
    uint16_t last_quiet_amp;
    uint32_t last_rms_sum;
#ifdef YOW_CLIP
    /* v109 (recorder image): the four bytes the v101-v108 images used for a never-read debug value. */
    uint16_t idle_last8; /* last free-heap sample taken with Wi-Fi down, in units of 8 bytes, 0 = none yet */
    uint16_t sync_cost8; /* largest (idle sample minus allocator low-water mark) seen since boot, units of 8 bytes */
#else
    int32_t last_delta_p;
#endif
    uint32_t saved_sync_flags;
    union { uint8_t dead_ticks; uint8_t pump_ticks; }; /* pump_ticks: 126, out of bed (pump_v126.h) */
    uint8_t prev_stock_pres;
    uint8_t boot_warmed;
    uint8_t pending_cmd;
    int32_t prev_bcg_amp;

    /* v104 live telemetry snapshot (seqlock protected by snap_seq). */
    uint32_t snap_seq;
    int32_t snap_press;
    int32_t snap_p_dc;
    int32_t snap_base_p;
    int32_t snap_delta_p;
    int32_t snap_bcg_amp;
    int32_t snap_hr2;
    int32_t snap_dp_norm;
    int16_t snap_p_forest;
    uint8_t snap_flags;
    uint8_t nv_loaded; /* 125: from 1 up to V125_REF_SEEN (presence_v111.h) while the mat is empty */

    /* v104 UDP & calibration runtime state. */
    uint32_t udp_pcb_ptr;
    uint32_t live_until_ms;
    uint32_t live_cap_ms;
    uint32_t live_dst_ip;
    uint32_t fallback_dst_ip;
    uint32_t rx_last_seq;
    uint32_t tx_seq;
    uint32_t echo_seq;
    int32_t cal_empty_p_dc;
    uint16_t live_dst_port;
    uint16_t fallback_dst_port;
    uint16_t live_period_ms;
    uint16_t dp_enter_min;
    uint16_t p_forest_enter;
    uint8_t exit_empty_ticks;
    uint8_t cal_enabled;
    uint8_t cal_anchor_active;
    uint8_t has_live_key;
    uint8_t pending_key_dirty;
    uint8_t nv_dirty;
    uint8_t calib_rev;
    uint8_t live_active;
    uint8_t timer_armed;
    uint8_t arm_pending;
    uint8_t live_key[16];
    uint8_t pending_key[16];
    uint16_t mic_rms_snap;
    uint8_t sleep_sent;
    uint8_t clip_flags; /* v107: bit0 last-clip time valid, bit1 NVRAM loaded, bit2 mic-mute item verified clear */

    /* v106: microphone peak |sample| (raw 24-bit scale) over 400-block windows. */
    uint32_t mic_peak_cur;
    uint32_t mic_peak_last;
    uint16_t mic_peak_blocks;
    uint8_t clip_optin;  /* v107: 1 only after a clips_on header (or the stored item), mirrors NVRAM item 0x1F3 */
    uint8_t clip_count;  /* v107: clips started in the current night */

    /* v107: snoring clip recorder (zero in v105/v106 images). */
#if defined(YOW_IDLE_HEAP) && !defined(YOW_CLIP)
    /* v108 has no recorder: the same 8 bytes hold the idle-heap measurement. */
    uint32_t idle_heap_last; /* most recent HEAP_FREE_VAR sample taken with Wi-Fi down, 0 = none yet */
    uint32_t idle_heap_min;  /* smallest such sample since boot, 0 = none yet */
#else
    uint32_t clip_buf;     /* heap block of the clip in progress or waiting for upload, 0 = none */
    uint32_t clip_last_ms; /* tick of the last clip start */
#endif
    union {
        uint8_t clip_prev_snore;
        uint8_t clip_eval; /* 123: the detector's ring slot at the last evaluation the recorder looked at */
    };
    uint8_t clip_cmd; /* 1 = clips_on and 2 = clips_off received, not yet written to NVRAM */
#ifdef YOW_CLIP
    uint8_t clip_dropped; /* v109: finished clips freed at sync start because too little heap was free (saturates at 255) */
    union { uint8_t clip_pad; uint8_t partial_hi; }; /* v111: high byte of the in-bed no-heartbeat tick count */
#else
    union { uint16_t clip_pad; uint8_t partial_hi; };
#endif
#ifdef YOW_V112
    /* v112: the Bluetooth key sent over the encrypted check-in, after its proof was verified, waits here until
     * the sync is over (then yow_v112_apply writes it); rk_ts is the newest proof time accepted since boot;
     * rk_rep is the outcome still to report to the hub (0 = nothing, else a V112_RK_* code). */
    uint8_t rk_key[16];
    uint32_t rk_ts;
    uint8_t rk_dirty;
    uint8_t rk_rep;
    uint8_t rk_tries; /* uploads of the outcome report tried so far */
    union {
        uint8_t rk_pad;
        uint8_t cal_weight; /* 125: partner rule, weight in 0.25 mmHg under which it looks at someone in bed */
    };
#endif
#ifdef YOW_V115
    /* v115: the Wi-Fi change sent over the encrypted check-in (admin_v112.h, v115 part). wf_buf holds the
     * decrypted {ssid length, ssid, password length, password} (wf_n bytes) from the verified header to the end
     * of the sync, then is wiped. wf_ts is the newest proof time taken since boot; wf_rep the outcome still to
     * report (0 = none, else a V112_RK_* or V115_WF_* code) with the stock join codes in wf_d0/wf_d1 and the
     * proof time it answers in wf_rts. */
    uint32_t wf_ts;
    uint32_t wf_rts;
    uint8_t wf_n;
    uint8_t wf_dirty;
    uint8_t wf_rep;
    uint8_t wf_tries;
    uint8_t wf_d0;
    uint8_t wf_d1;
    uint8_t wf_pad[1];
    uint8_t cal_ratio; /* 125: partner rule, heartbeat peak over movement (1/16) from which it is the partner; 0 = off */
    uint8_t wf_buf[100];
#endif
#ifdef YOW_V119
    /* v119: the response header scanner (tls_http_read.c) keeps the unfinished last line of a TLS read in a small
     * heap block (hc_buf, hc_len bytes) until the next read. hc_st: 0 = not inside a header block, 1 = inside
     * one, 2 = inside one and skipping the rest of a line too long to keep; hc_conn is the connection that
     * response came from (kept whether or not a line is carried). wf_pad[0] is set once the stored admin stamps
     * (admin_v112.h) were loaded into wf_ts and rk_ts. hc_fin: the outcome (V112_RK_* / V115_WF_* code) of a
     * Wi-Fi trial that is decided but whose record is not yet erased, hc_stamp the correlation stamp of that
     * request (trial record word 1): it is reported with that stamp once the erase is confirmed. */
    uint32_t hc_buf;
    uint32_t hc_conn;
    uint8_t hc_len;
    uint8_t hc_st;
    uint8_t hc_fin;
    uint8_t radio_naps; /* 121: 1 = the chip accepted power save on this association; unused in 119 */
    uint32_t hc_stamp;
#endif
#ifdef YOW_V130
    /* 130: the question whether the other side of the bed is occupied (v130_side, presence_v111.h). */
    uint8_t side_light;
    uint8_t side_back;
    union {
        uint8_t side_pad[2];
        uint8_t want_detail; /* 131: the hub asked for all stored minutes; cleared at the end of the sync */
    };
#endif
#if defined(HOST_TEST) && defined(YOW_V125) && !defined(YOW_V115)
    uint8_t cal_weight, cal_ratio; /* the host simulation of 125 leaves out the admin code whose spare bytes hold them */
#endif
} yow_state_t;

typedef struct {
    uint32_t magic;
    uint16_t dp_enter_min;
    uint16_t p_forest_enter;
    uint8_t exit_empty_ticks;
    uint8_t flags; /* bit0: cal_enabled, bit1: has_live_key, bit2: anchor_active */
    uint16_t reserved; /* 125: cal_ratio | cal_weight << 8; 0 in every older build */
    int32_t cal_empty_p_dc;
    uint8_t live_key[16];
    uint32_t checksum;
} yow_calib_nv_t;

#if defined(YOW_V130) && defined(YOW_V119)
_Static_assert(sizeof(yow_state_t) == 0x160, "v130 uses the whole 352-byte slot");
_Static_assert(offsetof(yow_state_t, side_light) == 0x15C, "v130 fields follow the v119 slot");
#elif defined(YOW_V119)
_Static_assert(sizeof(yow_state_t) == 0x15C, "v119 uses the whole 348-byte slot");
_Static_assert(offsetof(yow_state_t, rk_key) == 192, "v112 fields follow the v111 slot");
#elif defined(YOW_V115)
_Static_assert(sizeof(yow_state_t) == 0x14C, "v115 uses the whole 332-byte slot");
_Static_assert(offsetof(yow_state_t, rk_key) == 192, "v112 fields follow the v111 slot");
#elif defined(YOW_V112)
_Static_assert(sizeof(yow_state_t) == 0xD8, "v112 uses the whole 216-byte slot");
_Static_assert(offsetof(yow_state_t, rk_key) == 192, "v112 fields follow the v111 slot");
#elif !(defined(HOST_TEST) && defined(YOW_V125))
_Static_assert(sizeof(yow_state_t) <= 0xC0, "yow_state_t exceeds 192-byte slot");
_Static_assert(sizeof(yow_state_t) == 0xC0, "v107 uses the whole 192-byte slot");
#endif
_Static_assert(offsetof(yow_state_t, pending_cmd) == 35, "pending_cmd offset mismatch");
_Static_assert(offsetof(yow_state_t, sleep_sent) == 166, "sleep_sent must replace the v104 reserved_pad low byte");
#ifdef YOW_CLIP
_Static_assert(offsetof(yow_state_t, idle_last8) == 24, "idle_last8 replaces last_delta_p");
_Static_assert(offsetof(yow_state_t, clip_dropped) == 190, "clip_dropped replaces clip_pad");
#endif
_Static_assert(offsetof(yow_state_t, clip_flags) == 167, "clip_flags must replace the v106 reserved_pad");
_Static_assert(offsetof(yow_state_t, clip_optin) == 178, "clip_optin must replace the v106 reserved_pad2");
#if defined(YOW_IDLE_HEAP) && !defined(YOW_CLIP)
_Static_assert(offsetof(yow_state_t, idle_heap_last) == 180, "idle_heap_last replaces clip_buf");
_Static_assert(offsetof(yow_state_t, idle_heap_min) == 184, "idle_heap_min replaces clip_last_ms");
#else
_Static_assert(offsetof(yow_state_t, clip_buf) == 180, "clip_buf offset mismatch");
_Static_assert(offsetof(yow_state_t, clip_last_ms) == 184, "clip_last_ms offset mismatch");
#endif
_Static_assert(sizeof(yow_calib_nv_t) == 36, "yow_calib_nv_t size mismatch");

#ifdef HOST_TEST
extern yow_state_t host_yow_state;
#define YOW_STATE (&host_yow_state)
#else
#define YOW_STATE ((volatile yow_state_t *)0x1fff5c68u)
#endif

#endif
