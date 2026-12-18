/*
 * mpk-digest (metalportkit), SMHasher3 shim. Port of crates/mpk-base/src/digest.rs.
 * The production digest has no seed; the seed here is a test-harness extension: for seed != 0 every accumulator
 * start value is XORed with fin(seed ^ (i+1)*P2). With seed 0 the output equals the production digest.
 */
#include "Platform.h"
#include "Hashlib.h"

namespace mpkd {
static const uint64_t P1 = UINT64_C(0x9E3779B97F4A7C15), P2 = UINT64_C(0xC2B2AE3D27D4EB4F),
                      P3 = UINT64_C(0x165667B19E3779F9), SEED = UINT64_C(0x243F6A8885A308D3);

static inline uint64_t fin( uint64_t x ) {
    x = (x ^ (x >> 30)) * UINT64_C(0xBF58476D1CE4E5B9);
    x = (x ^ (x >> 27)) * UINT64_C(0x94D049BB133111EB);
    return x ^ (x >> 31);
}
static inline uint64_t rotl( uint64_t x, int r ) { return (x << r) | (x >> (64 - r)); }

template <bool bswap, int V = 2>
static void run( const void * in, size_t len, uint64_t seed, uint64_t * oa, uint64_t * ob ) {
    const uint8_t * p = (const uint8_t *)in;
    uint64_t acc[8];
    for (int i = 0; i < 8; i++) {
        acc[i] = SEED ^ ((uint64_t)(i + 1) * P2);
        if (seed != 0) acc[i] ^= fin(seed ^ ((uint64_t)(i + 1) * P2));
    }
    size_t n = len;
    while (n > 0) {
        uint8_t b[64];
        const uint8_t * q = p;
        if (n < 64) { memset(b, 0, 64); memcpy(b, p, n); q = b; }
        for (int i = 0; i < 8; i++) {
            uint64_t w = GET_U64<bswap>(q, 8 * i);
            if (V == 2) acc[i] = rotl((acc[i] ^ w) * P1, 31);
            else { unsigned __int128 m = (unsigned __int128)(acc[i] ^ w) * P1; acc[i] = (uint64_t)m ^ (uint64_t)(m >> 64); }
        }
        size_t step = n < 64 ? n : 64;
        p += step; n -= step;
    }
    uint64_t L = len;
    uint64_t h = (L * P3) ^ SEED;
    for (int i = 0; i < 8; i++) { h = (h ^ acc[i]) * P2; h ^= h >> 29; }
    uint64_t a = fin(h ^ L);
    uint64_t g = a ^ rotl(L, 32);
    for (int i = 7; i >= 0; i--) { g = (g ^ rotl(acc[i], 17)) * P3; g ^= g >> 31; }
    *oa = a; *ob = fin(g);
}
}

template <bool bswap, int V = 2>
static void Mpk128( const void * in, const size_t len, const seed_t seed, void * out ) {
    uint64_t a, b;
    mpkd::run<bswap, V>(in, len, (uint64_t)seed, &a, &b);
    PUT_U64<bswap>(a, (uint8_t *)out, 0);
    PUT_U64<bswap>(b, (uint8_t *)out, 8);
}
template <bool bswap, int V = 2>
static void Mpk64( const void * in, const size_t len, const seed_t seed, void * out ) {
    uint64_t a, b;
    mpkd::run<bswap, V>(in, len, (uint64_t)seed, &a, &b);
    PUT_U64<bswap>(a, (uint8_t *)out, 0);
}

template <int V>
static bool mpk_selftest_v( void ) {
    // vectors of docs/formats.md (hex = lane a then lane b, big-endian digits)
    static const char * v2[5] = { "7f6f1c449aa96059837ac644a86479a2", "30fe6f5e4305049d6dd26201e758187c",
        "5bc8091bdfc04400bb6d2277449acff9", "f280591e954095dd58c342a0ed0983de", "267ff2cfcb29b4caa69b1865fdd6c673" };
    static const char * v3[5] = { "7f6f1c449aa96059837ac644a86479a2", "3393659aa7a09c205fb9cc9b7cc3f805",
        "cf62b68412d4bfb3c678e14a0e5c36cd", "7a28fd10b57b1a076abd5fcaee464562", "4d0877cafd87b4a8a9a9a1140e1dd1a8" };
    const char ** want = V == 2 ? v2 : v3;
    uint8_t k[4096];
    for (int i = 0; i < 4096; i++) k[i] = (uint8_t)i;
    size_t lens[5] = { 0, 3, 256, 64, 4096 };
    memcpy(k, "abc", 3);
    for (int t = 0; t < 5; t++) {
        uint8_t d[4096];
        if (t == 1) { memcpy(d, "abc", 3); }
        else if (t == 4) { for (int i = 0; i < 4096; i++) d[i] = (uint8_t)(i * 31); }
        else { for (int i = 0; i < 256; i++) d[i] = (uint8_t)i; }
        uint64_t a, b;
        mpkd::run<false, V>(d, lens[t], 0, &a, &b);
        char hex[40];
        snprintf(hex, sizeof hex, "%016llx%016llx", (unsigned long long)a, (unsigned long long)b);
        if (strcmp(hex, want[t]) != 0) { printf("selftest vector %d: %s != %s\n", t, hex, want[t]); return false; }
    }
    return true;
}
static bool mpk_selftest( void ) { return mpk_selftest_v<2>(); }
static bool mpk_selftest3( void ) { return mpk_selftest_v<3>(); }

REGISTER_FAMILY(mpkdigest,
   $.src_url    = "https://github.com/fxd0h/metalportkit",
   $.src_status = HashFamilyInfo::SRC_ACTIVE
 );

REGISTER_HASH(mpkdigest2__128,
   $.desc       = "mpk-digest 2, 128-bit (lane a, lane b)",
   $.hash_flags = 0,
   $.impl_flags = FLAG_IMPL_MULTIPLY | FLAG_IMPL_ROTATE | FLAG_IMPL_LICENSE_GPL3,
   $.bits = 128,
   $.verification_LE = 0x319B3DFE,
   $.verification_BE = 0,
   $.hashfn_native   = Mpk128<false>,
   $.hashfn_bswap    = Mpk128<true>,
   $.initfn          = mpk_selftest
 );

REGISTER_HASH(mpkdigest2__a64,
   $.desc       = "mpk-digest 2, lane a only (64-bit stream value)",
   $.hash_flags = 0,
   $.impl_flags = FLAG_IMPL_MULTIPLY | FLAG_IMPL_ROTATE | FLAG_IMPL_LICENSE_GPL3,
   $.bits = 64,
   $.verification_LE = 0xD2338647,
   $.verification_BE = 0,
   $.hashfn_native   = Mpk64<false>,
   $.hashfn_bswap    = Mpk64<true>,
   $.initfn          = mpk_selftest
 );

REGISTER_HASH(mpkdigest3__128,
   $.desc       = "mpk-digest candidate 3 (64x64->128 fold step), 128-bit",
   $.hash_flags = 0,
   $.impl_flags = FLAG_IMPL_MULTIPLY_64_128 | FLAG_IMPL_LICENSE_GPL3,
   $.bits = 128,
   $.verification_LE = 0x770E9AF5,
   $.verification_BE = 0,
   $.hashfn_native   = Mpk128<false, 3>,
   $.hashfn_bswap    = Mpk128<true, 3>,
   $.initfn          = mpk_selftest3
 );

REGISTER_HASH(mpkdigest3__a64,
   $.desc       = "mpk-digest candidate 3, lane a only",
   $.hash_flags = 0,
   $.impl_flags = FLAG_IMPL_MULTIPLY_64_128 | FLAG_IMPL_LICENSE_GPL3,
   $.bits = 64,
   $.verification_LE = 0x317E815A,
   $.verification_BE = 0,
   $.hashfn_native   = Mpk64<false, 3>,
   $.hashfn_bswap    = Mpk64<true, 3>,
   $.initfn          = mpk_selftest3
 );
