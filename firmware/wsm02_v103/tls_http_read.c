/* WSM02 v6201 HTTP/TLS staging buffer helper for YOW v100. */
#include <stdint.h>

enum { STAGING_CAP = 0x1800 };

typedef void *(*malloc_t)(uint32_t);
typedef void (*free_t)(void *);
typedef int (*tls_read_t)(void *);
typedef void (*http_parse_t)(void *, void *, const void *, uint32_t);

#define FW_MALLOC ((malloc_t)0x49d11)
#define FW_FREE ((free_t)0x49d21)
#define FW_TLS_READ ((tls_read_t)0x46d61)
#define FW_HTTP_PARSE ((http_parse_t)0x382d9)

static inline __attribute__((always_inline)) uint8_t yow_ascii_lower(uint8_t b) {
    return (b >= 'A' && b <= 'Z') ? (uint8_t)(b | 0x20u) : b;
}

static inline __attribute__((always_inline)) uint8_t yow_scan_cmd_header(const uint8_t *buf, uint32_t len) {
    for (uint32_t i = 0; i + 13u <= len; i++) {
        if (i + 4u <= len && buf[i] == '\r' && buf[i + 1] == '\n'
            && buf[i + 2] == '\r' && buf[i + 3] == '\n') {
            break;
        }
        if (i != 0u && buf[i - 1u] != '\n') {
            continue;
        }
        if (yow_ascii_lower(buf[i]) != 'x' || buf[i + 1] != '-'
            || yow_ascii_lower(buf[i + 2]) != 'y' || yow_ascii_lower(buf[i + 3]) != 'o'
            || yow_ascii_lower(buf[i + 4]) != 'w' || buf[i + 5] != '-'
            || yow_ascii_lower(buf[i + 6]) != 'c' || yow_ascii_lower(buf[i + 7]) != 'm'
            || yow_ascii_lower(buf[i + 8]) != 'd' || buf[i + 9] != ':') {
            continue;
        }
        uint32_t p = i + 10u;
        while (p < len && buf[p] == ' ') {
            p++;
        }
        if (p + 6u <= len
            && yow_ascii_lower(buf[p]) == 'r' && yow_ascii_lower(buf[p + 1]) == 'e'
            && yow_ascii_lower(buf[p + 2]) == 'b' && yow_ascii_lower(buf[p + 3]) == 'o'
            && yow_ascii_lower(buf[p + 4]) == 'o' && yow_ascii_lower(buf[p + 5]) == 't') {
            uint8_t end = (p + 6u < len) ? buf[p + 6u] : '\r';
            if (end == '\r' || end == '\n' || end == ' ') {
                return 1u;
            }
        }
        if (p + 3u <= len
            && yow_ascii_lower(buf[p]) == 'b' && yow_ascii_lower(buf[p + 1]) == 'l'
            && yow_ascii_lower(buf[p + 2]) == 'e') {
            uint8_t end = (p + 3u < len) ? buf[p + 3u] : '\r';
            if (end == '\r' || end == '\n' || end == ' ') {
                return 2u;
            }
        }
    }
    return 0u;
}

__attribute__((section(".text.v100"), used, noinline))
int v100_http_read_parse(void *const *connection_slot) {
    uint8_t *scratch = (uint8_t *)FW_MALLOC(STAGING_CAP);
    if (!scratch) return -8;

    int count = FW_TLS_READ(scratch);
    if (count >= 0) {
        if ((uint32_t)count > STAGING_CAP || !*connection_slot) {
            count = -8;
        } else {
            if (
                *(volatile uint32_t *)0x1fff5c68u == 0x31303159u
                && count >= 12
                && scratch[0] == 'H'
                && scratch[1] == 'T'
                && scratch[2] == 'T'
                && scratch[3] == 'P'
                && scratch[4] == '/'
            ) {
                uint8_t cmd = yow_scan_cmd_header(scratch, (uint32_t)count);
                if (cmd != 0u) {
                    *(volatile uint8_t *)(0x1fff5c68u + 35u) = cmd;
                }
            }
            uint8_t *connection = (uint8_t *)*connection_slot;
            FW_HTTP_PARSE(connection + 0x250, connection + 0x270,
                          scratch, (uint32_t)count);
        }
    }
    FW_FREE(scratch);
    return count;
}
