/* Byte access helpers and SipHash-2-4, shared by the extension code (v104_live.h) and, in the 112 image, the
 * hole code (admin_v112.h, clip.c). The includer defines LIVE_NOINLINE first. The 112 extension does not
 * contain SipHash (V104_SIP_EXTERNAL): it calls the copy linked into the holes, which frees extension bytes. */
#ifndef V104_PRIM_H
#define V104_PRIM_H

#include <stdint.h>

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

#ifndef V104_SIP_EXTERNAL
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
#endif

#endif
