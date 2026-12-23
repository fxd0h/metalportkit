// synthetic-inputs.h: dcap-replay --synthetic. Programs of the Metal Shader Converter's binding model on made-up inputs, with no bundle.
// Every heap entry is valid: a buffer address inside one 32 MiB buffer and one of 48 textures, so any index reads something finite.
// The branches taken are NOT the captured program's: choose seeds that enter the loops, and say so beside the number.
//   --synthetic NAME[@J]=F.metallib ...   the first is the reference; J joins J groups of 32 threads (0 = as declared,
//                                         J > 0 dispatchThreads, J < 0 whole joined groups)
//   --threads X,Y  --groups X,Y  --repeat K (dispatches per command buffer)  --serial (a barrier between them)
//   --n N (rounds, A B C A B C; 0 = compare only)  --seed S  --texture WxH:rgba32f|rgba16f  --block B (B x B equal texels)
//   --user-dwords D (random words at the head of the top-level buffer; a buffer address and the sampler table follow)
//   --special P (one float in P, in the buffer and in the textures, is a NaN, +Inf, -Inf, -0 or a denormal; default 0 = none)
//   --dump F (the reference's output bytes: textures in order, then the buffer)
#pragma once
#include <math.h>
#define SY_HEAP 2097151u
#define SY_NT 48
#define SY_W 256
typedef struct { uint64_t va, tex, meta; } sy_entry;
static FILE *sy_out;   // the rows, printed at the end
static uint32_t sy_rng;
static uint32_t sy_next(void) { sy_rng ^= sy_rng << 13; sy_rng ^= sy_rng >> 17; sy_rng ^= sy_rng << 5; return sy_rng; }
static int sy_cmp(const void *a, const void *b) { double x = *(const double *)a, y = *(const double *)b; return x < y ? -1 : x > y; }
static float sy_special(float f, int every)
{
    if (!every || sy_next() % (uint32_t)every) return f;
    static const uint32_t v[] = {0x7fc00000u, 0x7f800000u, 0xff800000u, 0x80000000u, 0x00000400u, 0xffc00001u};
    uint32_t u = v[sy_next() % 6]; memcpy(&f, &u, 4); return f;
}
static float sy_ch(const uint8_t *p, size_t j, int half) { return half ? (float)((const __fp16 *)p)[j] : ((const float *)p)[j]; }

static int synthetic(int argc, char **argv)
{
    int tx = 8, ty = 4, tz = 1, gx = 1, gy = 1, K = 1, N = 20, seed = 1, serial = 0, bk = 1, ud = 8, w = SY_W, h = SY_W, half = 0, m = 0, special = 0;
    const char *dump = NULL; char *spec[32];
    for (int i = 2; i < argc; i++) {
        const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : ""; char f[16] = ""; int ok = 1;
        if (!strcmp(a, "--serial")) { serial = 1; continue; }
        if (a[0] != '-') { if (m == 32 || !strchr(a, '=')) { fprintf(stderr, "dcap-replay: error: bad program %s\n", a); return 1; } spec[m++] = argv[i]; continue; }
        if (!strcmp(a, "--threads")) ok = sscanf(v, "%d,%d,%d", &tx, &ty, &tz) >= 2 && tz > 0;
        else if (!strcmp(a, "--groups")) ok = sscanf(v, "%d,%d", &gx, &gy) == 2;
        else if (!strcmp(a, "--repeat")) ok = (K = atoi(v)) > 0;
        else if (!strcmp(a, "--n")) ok = sscanf(v, "%d", &N) == 1 && N >= 0 && N <= 256;
        else if (!strcmp(a, "--seed")) ok = sscanf(v, "%d", &seed) == 1;
        else if (!strcmp(a, "--block")) ok = (bk = atoi(v)) > 0;
        else if (!strcmp(a, "--user-dwords")) ok = sscanf(v, "%d", &ud) == 1 && ud >= 0 && ud <= 512 && ud % 2 == 0;
        else if (!strcmp(a, "--texture")) { ok = sscanf(v, "%dx%d:%15s", &w, &h, f) == 3 && w > 0 && h > 0 && (!strcmp(f, "rgba32f") || !strcmp(f, "rgba16f")); half = !strcmp(f, "rgba16f"); }
        else if (!strcmp(a, "--special")) ok = sscanf(v, "%d", &special) == 1 && special >= 0;
        else if (!strcmp(a, "--dump")) dump = v;
        else ok = 0;
        if (!ok) { fprintf(stderr, "dcap-replay: error: bad argument %s %s\n", a, v); return 1; }
        i++;
    }
    if (!m) { fprintf(stderr, "dcap-replay: error: --synthetic needs NAME=F.metallib\n"); return 1; }
    setlinebuf(stdout);
    const size_t BN = 32u << 20, px = half ? 8 : 16, row = (size_t)w * px, TB = row * h, all = TB * SY_NT;
    id<MTLBuffer> buf = [dev newBufferWithLength:BN options:0], heap = [dev newBufferWithLength:(size_t)SY_HEAP * 24 options:0],
                  sh = [dev newBufferWithLength:4096 * 24 options:0], top = [dev newBufferWithLength:4096 options:0];
    // Half of the words are small integers (indices, counts), half are floats in (0, 2): what constant blocks hold.
    uint32_t *b0 = malloc(BN); sy_rng = seed * 7919 + 1;
    for (size_t i = 0; i < BN / 4; i++) { uint32_t r = sy_next(); if (r & 1) { float f = (r >> 8) / 8388608.0f + 1e-3f; f = sy_special(f, special); memcpy(&b0[i], &f, 4); } else b0[i] = r >> 26; }
    uint32_t *t = top.contents;
    for (int i = 0; i < ud; i++) t[i] = sy_next() & 63;
    ((uint64_t *)(t + ud))[0] = buf.gpuAddress; ((uint64_t *)(t + ud))[1] = sh.gpuAddress;
    MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new];
    sd.supportArgumentBuffers = YES; sd.minFilter = sd.magFilter = MTLSamplerMinMagFilterLinear;
    sd.sAddressMode = sd.tAddressMode = sd.rAddressMode = MTLSamplerAddressModeRepeat;
    id<MTLSamplerState> smp = [dev newSamplerStateWithDescriptor:sd];
    sy_entry *se = sh.contents;
    for (int i = 0; i < 4096; i++) se[i] = (sy_entry){smp.gpuResourceID._impl, 0, 0};
    // 256 x 256 noise per texture, repeated over the texture.
    float *noise = malloc((size_t)SY_W * SY_W * 16 * SY_NT); uint8_t *init = malloc(all), *o0 = malloc(all), *o1 = malloc(all); sy_rng = 12345;
    for (size_t i = 0; i < (size_t)SY_W * SY_W * 4 * SY_NT; i++) noise[i] = (sy_next() >> 8) / 16777216.0f * ((i / (SY_W * SY_W * 4)) % 3 == 0 ? 4.0f : 1.0f), noise[i] = sy_special(noise[i], special);
    for (int i = 0; i < SY_NT; i++) for (int y = 0; y < h; y++) for (int x = 0; x < w; x++) for (int c = 0; c < 4; c++) {
        float f = noise[((size_t)i * SY_W * SY_W + (size_t)((y / bk) % SY_W) * SY_W + (x / bk) % SY_W) * 4 + c]; uint8_t *p = init + i * TB + y * row + x * px;
        if (half) ((__fp16 *)p)[c] = f; else ((float *)p)[c] = f; }
    free(noise);
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:half ? MTLPixelFormatRGBA16Float : MTLPixelFormatRGBA32Float width:w height:h mipmapped:NO];
    td.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite; td.storageMode = MTLStorageModeShared;
    NSMutableArray<id<MTLTexture>> *tex = [NSMutableArray new];
    for (int i = 0; i < SY_NT; i++) [tex addObject:[dev newTextureWithDescriptor:td]];
    sy_entry *he = heap.contents;
    for (uint32_t i = 0; i < SY_HEAP; i++) he[i] = (sy_entry){buf.gpuAddress + (uint64_t)(i % 1021) * 8208, tex[i % SY_NT].gpuResourceID._impl, BN / 2};
    id<MTLResidencySet> rs = m4_resident([@[buf, heap, sh, top] arrayByAddingObjectsFromArray:tex]);
    [queue addResidencySet:rs];
    MTLRegion whole = MTLRegionMake2D(0, 0, w, h);
    void (^reset)(void) = ^{ memcpy(buf.contents, b0, BN); for (int i = 0; i < SY_NT; i++) [tex[i] replaceRegion:whole mipmapLevel:0 withBytes:init + i * TB bytesPerRow:row]; };
    void (^get)(uint8_t *) = ^(uint8_t *o) { for (int i = 0; i < SY_NT; i++) [tex[i] getBytes:o + i * TB bytesPerRow:row fromRegion:whole mipmapLevel:0]; };
    id<MTLComputePipelineState> P[32]; const char *nm[32]; int J[32];
    for (int i = 0; i < m; i++) {
        char *e = strchr(spec[i], '='); *e = 0; nm[i] = spec[i]; char *at = strchr(spec[i], '@'); J[i] = at ? atoi(at + 1) : 0;
        P[i] = pipeline_from_lib([NSString stringWithUTF8String:e + 1], nil);
        if (J[i] && P[i].maxTotalThreadsPerThreadgroup < 32u * (unsigned)abs(J[i])) { fprintf(stderr, "dcap-replay: error: %s: at most %lu threads a group\n", nm[i], (unsigned long)P[i].maxTotalThreadsPerThreadgroup); return 1; }
    }
    double (^go)(id<MTLComputePipelineState>, int, int) = ^(id<MTLComputePipelineState> p, int k, int j) {
        return m4_run(nil, ^(id<MTL4ComputeCommandEncoder> c) {
            m4_bind(c, p, heap.gpuAddress, sh.gpuAddress, top.gpuAddress);
            for (int i = 0; i < k; i++) {
                if (serial && i) m4_order(c);
                if (!j) [c dispatchThreadgroups:MTLSizeMake(gx, gy, 1) threadsPerThreadgroup:MTLSizeMake(tx, ty, tz)];
                else if (j < 0) [c dispatchThreadgroups:MTLSizeMake(gx / -j, 1, 1) threadsPerThreadgroup:MTLSizeMake(-32 * j, 1, 1)];
                else [c dispatchThreads:MTLSizeMake(gx * 32, 1, 1) threadsPerThreadgroup:MTLSizeMake(32 * j, 1, 1)];
                m4_dispatches++;
            }
        }); };
    // Output: each program on restored inputs against the first, which runs twice (its own noise).
    int rc = 0; uint8_t *ob = malloc(BN); const size_t cap = 4u << 20; double *d = malloc(cap * 8);
    for (int i = -1; i < m; i++) {
        reset(); go(P[i < 0 ? 0 : i], 1, J[i < 0 ? 0 : i]); get(i < 0 ? o0 : o1);
        if (i < 0) {
            memcpy(ob, buf.contents, BN);
            if (dump) { FILE *f = fopen(dump, "wb"); if (!f || fwrite(o0, 1, all, f) != all || fwrite(ob, 1, BN, f) != BN || fclose(f)) { fprintf(stderr, "dcap-replay: error: cannot write %s\n", dump); return 1; } }
            continue;
        }
        size_t tw = 0, tdiff = 0, bd = 0, wr = 0, bad = 0, nan = 0, nd = 0; double mx = 0, sum = 0;
        for (size_t j = 0; j < all; j += px) {
            int moved = memcmp(o0 + j, init + j, px) != 0, off = memcmp(o0 + j, o1 + j, px) != 0;
            tw += moved; tdiff += off;
            if (!moved && !off) continue;
            for (int c = 0; c < 4; c++) {
                float x = sy_ch(o0 + j, c, half), y = sy_ch(o1 + j, c, half), z = sy_ch(init + j, c, half);
                wr += x != z;
                if (!isnan(x) != !isnan(y) || !isinf(x) != !isinf(y)) { nan++; continue; }
                if (isnan(x) || isinf(x) || (x == z && y == z)) continue;
                double r = fabs((double)y - x) / fmax(fabs(x), 1e-3);
                bad += x != y; if (nd < cap) d[nd++] = r; sum += r; if (r > mx) mx = r;
            }
        }
        const uint8_t *now = buf.contents;
        for (size_t j = 0; j < BN; j++) bd += ob[j] != now[j];
        qsort(d, nd, 8, sy_cmp);
        if (tdiff || bd) rc = 2;
        fprintf(sy_out, "out\t%-12s\ttexels_written=%zu\ttexels_differ=%zu\tbuffer_bytes_differ=%zu\twritten=%zu\tdiffer=%zu\tnan_or_inf_mismatch=%zu\trel_p50=%.2e\trel_p99=%.2e\trel_max=%.2e\trel_mean=%.2e\n",
               nm[i], tw, tdiff, bd, wr, bad, nan, nd ? d[nd / 2] : 0, nd ? d[(size_t)(nd * .99)] : 0, mx, nd ? sum / nd : 0);
    }
    if (N) {
        static double v[32][256], fb[32][256];
        reset();
        for (int r = 0; r < N + 2; r++) for (int j = 0; j < m; j++) { int i = (j + r) % m; double us = go(P[i], K, J[i]); if (r >= 2) { v[i][r - 2] = us; fb[i][r - 2] = m4_feedback_us; } }
        double base = 0;
        for (int i = 0; i < m; i++) {
            qsort(v[i], N, 8, sy_cmp); qsort(fb[i], N, 8, sy_cmp);
            if (!i) base = v[0][N / 2];
            fprintf(sy_out, "time\tK=%d\tn=%d\t%-12s\tmedian_us=%.1f\tp10=%.1f\tp90=%.1f\tfeedback_us=%.1f\tratio=%.3f\n", K, N, nm[i], v[i][N / 2], v[i][N / 10], v[i][N * 9 / 10], fb[i][N / 2], v[i][N / 2] / base);
        }
    }
    m4_proof(sy_out);
    return rc;
}
