/* WSM02 HTTP/TLS staging & response header scanner for YOW v104. */
#include "yow_state.h"

#ifdef YOW_CLIP
extern void yow_clip_cmd(const uint8_t *s, uint32_t len); /* v107 recorder, in a code hole */
#endif
#ifdef YOW_V112
extern void yow_v112_header(const uint8_t *s, uint32_t len); /* v112 re-key header (admin_v112.h), in a code hole */
#endif

enum { STAGING_CAP = 0x1800 };

#ifdef HOST_TEST
void *host_fw_malloc(uint32_t size);
void host_fw_free(void *ptr);
int host_fw_tls_read(void *buf);
void host_fw_http_parse(void *p, void *s, const void *buf, uint32_t len);
#define FW_MALLOC(sz) host_fw_malloc(sz)
#define FW_FREE(p) host_fw_free(p)
#define FW_TLS_READ(b) host_fw_tls_read(b)
#define FW_HTTP_PARSE(p, s, b, l) host_fw_http_parse((p), (s), (b), (l))
#define HTTP_FN static inline __attribute__((unused))
#else
typedef void *(*malloc_t)(uint32_t);
typedef void (*free_t)(void *);
typedef int (*tls_read_t)(void *);
typedef void (*http_parse_t)(void *, void *, const void *, uint32_t);

#define FW_MALLOC ((malloc_t)0x49d11)
#define FW_FREE ((free_t)0x49d21)
#define FW_TLS_READ ((tls_read_t)0x46d61)
#define FW_HTTP_PARSE ((http_parse_t)0x382d9)
#define HTTP_FN __attribute__((section(".text.v100"), used, noinline))
#endif

static inline uint8_t yow_lower(uint8_t b) {
    return (b >= 'A' && b <= 'Z') ? (uint8_t)(b | 0x20u) : b;
}

static int yow_hex_nibble(uint8_t c) {
    if (c >= '0' && c <= '9') return (int)(c - '0');
    uint8_t lc = yow_lower(c);
    return (lc >= 'a' && lc <= 'f') ? (10 + (int)(lc - 'a')) : -1;
}

static int yow_match_ci(const uint8_t *s, uint32_t avail, const char *lit) {
    uint32_t i = 0;
    while (lit[i] != '\0') {
        if (i >= avail || yow_lower(s[i]) != (uint8_t)lit[i]) return -1;
        i++;
    }
    return (int)i;
}

static uint32_t yow_u32_parse(const uint8_t *s, uint32_t *pos, uint32_t len, uint32_t maxv, int *ok) {
    uint32_t p = *pos;
    uint32_t v = 0;
    uint32_t digs = 0;
    while (p < len && s[p] >= '0' && s[p] <= '9') {
        v = v * 10u + (uint32_t)(s[p] - '0');
        if (v > maxv) {
            *ok = 0;
            return 0;
        }
        p++;
        digs++;
    }
    if (digs == 0u) *ok = 0;
    *pos = p;
    return v;
}

#ifdef YOW_V118
/* 118: scans the complete lines of buf and returns where the unfinished last line starts (len when none).
 * *done is set when the blank line that ends the header block was seen. */
static inline uint32_t yow_scan_yow_headers(const uint8_t *buf, uint32_t len, uint32_t *done) {
#else
static inline void yow_scan_yow_headers(const uint8_t *buf, uint32_t len) {
#endif
    volatile yow_state_t *const st = YOW_STATE;
    uint32_t pos = 0;
    while (pos < len) {
        if (pos + 1u < len && buf[pos] == '\r' && buf[pos + 1u] == '\n') {
#ifdef YOW_V118
            *done = 1u;
            return len;
#else
            break;
#endif
        }
        uint32_t line_end = pos;
        while (line_end < len && buf[line_end] != '\n') line_end++;
#ifdef YOW_V118
        if (line_end >= len) return pos;
#endif
        uint32_t end = line_end;
        if (end > pos && buf[end - 1u] == '\r') end--;
        while (end > pos && (buf[end - 1u] == ' ' || buf[end - 1u] == '\t')) end--;
        const uint8_t *ln = buf + pos;
        uint32_t av = end - pos;

        int p = yow_match_ci(ln, av, "x-yow-");
        if (p > 0) {
            uint32_t u = (uint32_t)p;
            int k;
            if ((k = yow_match_ci(ln + u, av - u, "cmd:")) > 0) {
                u += (uint32_t)k;
                while (u < av && ln[u] == ' ') u++;
                if (u + 6u == av && yow_match_ci(ln + u, 6u, "reboot") == 6) st->pending_cmd = 1u;
                else if (u + 3u == av && yow_match_ci(ln + u, 3u, "ble") == 3) st->pending_cmd = 2u;
                else if (u + 4u == av && yow_match_ci(ln + u, 4u, "live") == 4) st->pending_cmd = 3u;
#ifdef YOW_CLIP
                else yow_clip_cmd(ln + u, av - u);
#endif
            } else if ((k = yow_match_ci(ln + u, av - u, "live-key:")) > 0) {
                u += (uint32_t)k;
                while (u < av && ln[u] == ' ') u++;
                if (av - u == 32u) {
                    uint8_t kt[16];
                    int ok = 1;
                    for (uint32_t i = 0; i < 16u; i++) {
                        int hi = yow_hex_nibble(ln[u + i * 2u]);
                        int lo = yow_hex_nibble(ln[u + i * 2u + 1u]);
                        if (hi < 0 || lo < 0) { ok = 0; break; }
                        kt[i] = (uint8_t)((hi << 4) | lo);
                    }
                    if (ok) {
                        for (uint32_t i = 0; i < 16u; i++) st->pending_key[i] = kt[i];
                        #ifndef HOST_TEST
                        __asm__ volatile("dmb" ::: "memory");
                        #endif
                        st->pending_key_dirty = 1u;
                    }
                }
            } else if ((k = yow_match_ci(ln + u, av - u, "live-target:")) > 0) {
                u += (uint32_t)k;
                while (u < av && ln[u] == ' ') u++;
                int ok = 1;
                uint32_t ip = 0;
                for (uint32_t oc = 0; oc < 4u; oc++) {
                    ip |= (yow_u32_parse(ln, &u, av, 255u, &ok) << (oc * 8u));
                    if (oc < 3u) {
                        if (u >= av || ln[u] != '.') { ok = 0; break; }
                        u++;
                    }
                }
                uint32_t port = YOW_LIVE_UDP_PORT;
                if (ok && u < av && ln[u] == ':') {
                    u++;
                    port = yow_u32_parse(ln, &u, av, 65535u, &ok);
                }
                if (ok && u == av && ip != 0u && port != 0u) {
                    st->fallback_dst_ip = ip;
                    st->fallback_dst_port = (uint16_t)port;
                }
#ifdef YOW_V112
            } else {
                yow_v112_header(ln + u, av - u); /* x-yow-kl: */
#endif
            }
        }
#ifndef YOW_V118
        if (line_end >= len) break;
#endif
        pos = line_end + 1u;
    }
#ifdef YOW_V118
    return len;
#endif
}

#ifdef YOW_V118
/* A response header block can arrive in several TLS reads, cut anywhere. The unfinished last line of a read is
 * kept in a small heap block (tagged with the connection it came from) and put in front of the next read, so every
 * X-Yow-* line is parsed whole. hc_st 0: between responses, in the body (a read starting with "HTTP/", or a
 * shorter read that is the start of it, opens one); 1: inside the header block; 2: inside it, skipping the rest of
 * a line too long to keep. The stock parser still gets every read as it came. The state never outlives its
 * response: a failed, empty or refused read, a new connection and a new status line all drop it. */
enum { CARRY_CAP = 255 };

static __attribute__((noinline)) void yow_v118_drop(volatile yow_state_t *st) {
    if (st->magic != Y101_MAGIC) return;
    if (st->hc_buf != 0u) FW_FREE((void *)(uintptr_t)st->hc_buf);
    st->hc_buf = 0u;
    st->hc_len = 0u;
    st->hc_st = 0u;
}

static inline void yow_v118_scan(volatile yow_state_t *st, uint32_t conn, uint8_t *scratch, uint32_t count) {
    static const uint8_t tag[5] = {'H', 'T', 'T', 'P', '/'};
    uint8_t *buf = scratch;
    uint32_t len = count;
    uint32_t pre = 0;
    while (pre < 5u && pre < len && buf[pre] == tag[pre]) pre++;
    uint8_t *held = (uint8_t *)st->hc_buf;
    if (st->hc_st != 0u && ((held != 0 && *(uint32_t *)held != conn) || (held == 0 && pre == 5u))) {
        yow_v118_drop(st); /* another connection, or a new status line where a header line should be */
        held = 0;
    }
    if (st->hc_st == 0u) {
        if (pre < 5u && pre < len) return;
        st->hc_st = 1u;
    }
    if (held != 0) {
        uint32_t hl = st->hc_len;
        buf = scratch - hl;
        len += hl;
        for (uint32_t i = 0; i < hl; i++) buf[i] = held[4u + i];
        FW_FREE(held);
        st->hc_buf = 0u;
        st->hc_len = 0u;
    }
    if (st->hc_st == 2u) {
        uint32_t i = 0;
        while (i < len && buf[i] != '\n') i++;
        if (i >= len) return;
        buf += i + 1u;
        len -= i + 1u;
        st->hc_st = 1u;
    }
    uint32_t done = 0;
    uint32_t used = yow_scan_yow_headers(buf, len, &done);
    if (done != 0u) {
        st->hc_st = 0u;
        return;
    }
    uint32_t rest = len - used;
    if (rest == 0u) return;
    uint8_t *keep = rest <= (uint32_t)CARRY_CAP ? (uint8_t *)FW_MALLOC(rest + 4u) : 0;
    if (keep == 0) {
        st->hc_st = 2u;
        return;
    }
    *(uint32_t *)keep = conn;
    for (uint32_t i = 0; i < rest; i++) keep[4u + i] = buf[used + i];
    st->hc_buf = (uint32_t)(uintptr_t)keep;
    st->hc_len = (uint8_t)rest;
}
#endif

HTTP_FN
int v100_http_read_parse(void *const *connection_slot) {
#ifdef YOW_V118
    /* room in front of the read for the line carried over from the previous one */
    uint8_t *raw = (uint8_t *)FW_MALLOC(STAGING_CAP + CARRY_CAP);
    if (!raw) {
        yow_v118_drop(YOW_STATE);
        return -8;
    }
    uint8_t *scratch = raw + CARRY_CAP;
#else
    uint8_t *scratch = (uint8_t *)FW_MALLOC(STAGING_CAP);
    if (!scratch) return -8;
#endif

    int count = FW_TLS_READ(scratch);
    if (count >= 0) {
        if ((uint32_t)count > STAGING_CAP || !*connection_slot) {
            count = -8;
        } else {
#ifdef YOW_V118
            if (YOW_STATE->magic == Y101_MAGIC && count > 0) {
                yow_v118_scan(YOW_STATE, (uint32_t)(uintptr_t)*connection_slot, scratch, (uint32_t)count);
            }
#else
            if (
                YOW_STATE->magic == Y101_MAGIC
                && count >= 12
                && scratch[0] == 'H'
                && scratch[1] == 'T'
                && scratch[2] == 'T'
                && scratch[3] == 'P'
                && scratch[4] == '/'
            ) {
                yow_scan_yow_headers(scratch, (uint32_t)count);
            }
#endif
            uint8_t *connection = (uint8_t *)*connection_slot;
            FW_HTTP_PARSE(connection + 0x250, connection + 0x270,
                          scratch, (uint32_t)count);
        }
    }
#ifdef YOW_V118
    if (count <= 0) yow_v118_drop(YOW_STATE); /* error, end of the stream, no connection, too long: the response is over */
    FW_FREE(raw);
#else
    FW_FREE(scratch);
#endif
    return count;
}
