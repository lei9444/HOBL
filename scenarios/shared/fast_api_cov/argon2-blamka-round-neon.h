/*
 * ARM64 NEON implementation of Argon2 BlaMka round (128-bit 2x64-bit SIMD).
 * Matches extras/libargon2/src/blake2/blamka-round-opt.h (SSE2/SSSE3) bit-for-bit.
 */
#ifndef BLAKE_ROUND_MKA_NEON_H
#define BLAKE_ROUND_MKA_NEON_H

#include "blake2-impl.h"

#if defined(_MSC_VER) && defined(_M_ARM64)
#include <arm64_neon.h>
#else
#include <arm_neon.h>
#endif

static BLAKE2_INLINE uint64x2_t fBlaMka_neon(uint64x2_t x, uint64x2_t y) {
    const uint64x2_t z = vmull_u32(vmovn_u64(x), vmovn_u64(y));
    return vaddq_u64(vaddq_u64(x, y), vaddq_u64(z, z));
}

static BLAKE2_INLINE uint64x2_t rotr32_neon(uint64x2_t x) {
    return vreinterpretq_u64_u32(vrev64q_u32(vreinterpretq_u32_u64(x)));
}

#ifdef ARGON2_NEON_USE_TBL
static const uint8_t k_r24_tbl[16] = {3, 4, 5, 6, 7, 0, 1, 2, 11, 12, 13, 14, 15, 8, 9, 10};
static const uint8_t k_r16_tbl[16] = {2, 3, 4, 5, 6, 7, 0, 1, 10, 11, 12, 13, 14, 15, 8, 9};
static BLAKE2_INLINE uint64x2_t rotr24_neon(uint64x2_t x, uint8x16_t tbl) {
    return vreinterpretq_u64_u8(vqtbl1q_u8(vreinterpretq_u8_u64(x), tbl));
}
static BLAKE2_INLINE uint64x2_t rotr16_neon(uint64x2_t x, uint8x16_t tbl) {
    return vreinterpretq_u64_u8(vqtbl1q_u8(vreinterpretq_u8_u64(x), tbl));
}
#define NEON_LOAD_ROT_TBLS \
    const uint8x16_t _tbl24 = vld1q_u8(k_r24_tbl); \
    const uint8x16_t _tbl16 = vld1q_u8(k_r16_tbl)
#define ROTR24(x) rotr24_neon((x), _tbl24)
#define ROTR16(x) rotr16_neon((x), _tbl16)
#else
#define NEON_LOAD_ROT_TBLS ((void)0)
#define ROTR24(x) vsriq_n_u64(vshlq_n_u64((x), 40), (x), 24)
#define ROTR16(x) vsriq_n_u64(vshlq_n_u64((x), 48), (x), 16)
#endif

#define ROTR63(x) vsriq_n_u64(vaddq_u64((x), (x)), (x), 63)

#define G1_NEON(A0, B0, C0, D0, A1, B1, C1, D1)                                \
    do {                                                                       \
        A0 = fBlaMka_neon(A0, B0);                                             \
        A1 = fBlaMka_neon(A1, B1);                                             \
                                                                               \
        D0 = veorq_u64(D0, A0);                                                \
        D1 = veorq_u64(D1, A1);                                                \
                                                                               \
        D0 = rotr32_neon(D0);                                                  \
        D1 = rotr32_neon(D1);                                                  \
                                                                               \
        C0 = fBlaMka_neon(C0, D0);                                             \
        C1 = fBlaMka_neon(C1, D1);                                             \
                                                                               \
        B0 = veorq_u64(B0, C0);                                                \
        B1 = veorq_u64(B1, C1);                                                \
                                                                               \
        B0 = ROTR24(B0);                                                       \
        B1 = ROTR24(B1);                                                       \
    } while ((void)0, 0)

#define G2_NEON(A0, B0, C0, D0, A1, B1, C1, D1)                                \
    do {                                                                       \
        A0 = fBlaMka_neon(A0, B0);                                             \
        A1 = fBlaMka_neon(A1, B1);                                             \
                                                                               \
        D0 = veorq_u64(D0, A0);                                                \
        D1 = veorq_u64(D1, A1);                                                \
                                                                               \
        D0 = ROTR16(D0);                                                       \
        D1 = ROTR16(D1);                                                       \
                                                                               \
        C0 = fBlaMka_neon(C0, D0);                                             \
        C1 = fBlaMka_neon(C1, D1);                                             \
                                                                               \
        B0 = veorq_u64(B0, C0);                                                \
        B1 = veorq_u64(B1, C1);                                                \
                                                                               \
        B0 = ROTR63(B0);                                                       \
        B1 = ROTR63(B1);                                                       \
    } while ((void)0, 0)

#define DIAGONALIZE_NEON(A0, B0, C0, D0, A1, B1, C1, D1)                       \
    do {                                                                       \
        uint64x2_t t0 = vextq_u64(B0, B1, 1);                                  \
        uint64x2_t t1 = vextq_u64(B1, B0, 1);                                  \
        B0 = t0;                                                               \
        B1 = t1;                                                               \
                                                                               \
        t0 = C0;                                                               \
        C0 = C1;                                                               \
        C1 = t0;                                                               \
                                                                               \
        t0 = vextq_u64(D0, D1, 1);                                             \
        t1 = vextq_u64(D1, D0, 1);                                             \
        D0 = t1;                                                               \
        D1 = t0;                                                               \
    } while ((void)0, 0)

#define UNDIAGONALIZE_NEON(A0, B0, C0, D0, A1, B1, C1, D1)                     \
    do {                                                                       \
        uint64x2_t t0 = vextq_u64(B1, B0, 1);                                  \
        uint64x2_t t1 = vextq_u64(B0, B1, 1);                                  \
        B0 = t0;                                                               \
        B1 = t1;                                                               \
                                                                               \
        t0 = C0;                                                               \
        C0 = C1;                                                               \
        C1 = t0;                                                               \
                                                                               \
        t0 = vextq_u64(D1, D0, 1);                                             \
        t1 = vextq_u64(D0, D1, 1);                                             \
        D0 = t1;                                                               \
        D1 = t0;                                                               \
    } while ((void)0, 0)

#define BLAKE2_ROUND_NEON(A0, A1, B0, B1, C0, C1, D0, D1)                      \
    do {                                                                       \
        G1_NEON(A0, B0, C0, D0, A1, B1, C1, D1);                               \
        G2_NEON(A0, B0, C0, D0, A1, B1, C1, D1);                               \
        DIAGONALIZE_NEON(A0, B0, C0, D0, A1, B1, C1, D1);                      \
        G1_NEON(A0, B0, C0, D0, A1, B1, C1, D1);                               \
        G2_NEON(A0, B0, C0, D0, A1, B1, C1, D1);                               \
        UNDIAGONALIZE_NEON(A0, B0, C0, D0, A1, B1, C1, D1);                    \
    } while ((void)0, 0)

#endif
