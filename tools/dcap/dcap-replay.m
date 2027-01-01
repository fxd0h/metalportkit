// dcap-replay: runs a dcap bundle (dcap.h) again, on a Metal 4 queue only (mtl4run.h).
//   dcap-replay BUNDLE                       match: the captured pipeline on the captured inputs == the captured outputs
//   dcap-replay BUNDLE --msl F [--entry E]   candidate: F's kernel vs the captured pipeline, bit-exact or ulp per channel
//   dcap-replay BUNDLE --lib F.metallib [--entry E]   candidate from a compiled library (no --entry: the captured
//                                            entry name if the library has it, else its only function)
//       --msl and --lib repeat, one candidate each; --entry belongs to the candidate before it.
//       --dxil F.dxil after a candidate: the container it was converted from, whose root signature names its static samplers (each program has its own
//       list). Before any candidate: the captured program's container, for samplers that the bundle names but does not describe.
//       --static-samplers OFFSET:COUNT | none   where the captured program's table is, for a bundle that does not say
//   dcap-replay BUNDLE --time [--n 20] [--msl F]   GPU time of the dispatch (inputs restored before every run)
//       One candidate: all reference runs, then all candidate runs. --interleave, or more than one candidate: one run
//       of each in turn (A B A B), with the median of the per-round ratio to the reference.
//       --dump DIR [--dump-only GLOB]   the written textures of the captured program (.ref) and of the candidates (.candN), all or those that fit
//       --dump-buffers                  with --dump: also every buffer with an after state, whole, as the replay left it (buf-NNN.ref, NNN = its
//                                       place in the manifest); in a heap, addresses and resource ids are the replay's own
//       --incomplete   run a bundle although files that its manifest names are gone
//   dcap-replay BUNDLE --gfx10-oracle       not adapted (exit 3, says why)
//   dcap-replay --synthetic ...              no bundle: compiled programs on made-up inputs (synthetic-inputs.h)
// --json OUT writes the report as JSON too. Exit: 0 match/equal, 2 mismatch, 1 error, 3 unsupported.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <fnmatch.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include "mtl4run.h"
#include "static-samplers.h"

static NSString *bundle;
static NSDictionary *M;

static void die(const char *fmt, NSString *s) { fprintf(stderr, "dcap-replay: "); fprintf(stderr, fmt, s.UTF8String); fprintf(stderr, "\n"); exit(1); }
static uint64_t hex(id v) { return [v isKindOfClass:[NSString class]] ? strtoull([v UTF8String], NULL, 0) : [v unsignedLongLongValue]; }
static NSData *file(NSString *name) { return name.length ? [NSData dataWithContentsOfFile:[bundle stringByAppendingPathComponent:name] options:NSDataReadingMappedIfSafe error:nil] : nil; }

// DCB1 sparse file -> spans over its mapped data.
typedef struct { uint64_t off, len; const uint8_t *data; } span;
static NSMutableArray *keep;
static span *sparse(NSString *name, uint64_t *count)
{
    *count = 0;
    NSData *d = file(name);
    if (!d || d.length < 24 || memcmp(d.bytes, "DCB1", 4)) return NULL;
    [keep addObject:d];
    const uint8_t *p = d.bytes;
    uint64_t n; memcpy(&n, p + 16, 8);
    span *s = calloc(n + 1, sizeof *s);
    const uint8_t *data = p + 24 + 16 * n;
    for (uint64_t i = 0; i < n; i++) {
        memcpy(&s[i].off, p + 24 + 16 * i, 8); memcpy(&s[i].len, p + 32 + 16 * i, 8);
        s[i].data = data; data += s[i].len;
    }
    *count = n;
    return s;
}

// ---- state ----
typedef struct { uint64_t gpu, len; id<MTLBuffer> __strong b; span *before; uint64_t nb; span *after; uint64_t na; uint8_t *dirty; } rbuf;
static rbuf *B; static long nB;
typedef struct { id<MTLTexture> __strong t; NSDictionary *e; } rtex;
static rtex *T; static long nT;
// Old resource id -> new. Textures and samplers are numbered apart and both from small numbers: one map for the two gives textures the ids of samplers.
static NSMutableDictionary<NSNumber *, NSNumber *> *ridmap, *smpmap;
static id<MTLBuffer> tlab;
static id<MTLResidencySet> made_here;   // everything this file makes
static NSMapTable *own_tlab;             // pipeline -> its own top-level arguments (static samplers of its own)
static NSArray *groups;
static MTLSize threads;
static long relocated, unrelocated_heap;
// Words of the capture that name nothing in it: left as they are they are addresses and ids of a process that is gone, and
// a program that reads through one can make the kernel restart the GPU. So the bundle is refused, or with --zero-unmapped
// they are made to name a zero page and a 1 x 1 zero texture.
static long stale_f0, stale_f1, stale_root;
static NSMutableArray<NSString *> *stale_ex;
static int zero_unmapped, keep_unmapped;   // keep: DCAP_TEST_KEEP_UNMAPPED=1, the old words stay (to show what they do; run it alone)
static id<MTLBuffer> zero_page;
static id<MTLTexture> zero_tex;
static void stale(long *count, NSString *where, uint64_t v)
{
    if ((*count)++ < 4) [stale_ex addObject:[NSString stringWithFormat:@"%@=0x%llx", where, v]];
}

static long find(uint64_t a)
{
    for (long i = 0; i < nB; i++) if (a >= B[i].gpu && a < B[i].gpu + B[i].len) return i;
    return -1;
}
static uint64_t reloc(uint64_t a, int *ok)
{
    long i = a ? find(a) : -1;
    *ok = i >= 0;
    return i >= 0 ? B[i].b.gpuAddress + (a - B[i].gpu) : a;
}

// --relocate-data: 8-byte aligned words inside captured buffers whose value is an address inside a captured buffer
// (pointers stored in data, e.g. a translator's page table) are moved to the replay buffers' addresses. Kept as patches
// (buffer, offset, old, new): re-applied after every reset and mapped into the before/after states used to judge.
typedef struct { uint32_t buf; uint64_t off, old, val; } dpatch;
static dpatch *P; static uint64_t nP, capP;
static int relocate_data_v;
static NSString *dump_only;  // --dump-only GLOB: of --dump, the files whose name fits
static int dump_wants(NSString *name) { return !dump_only || !fnmatch(dump_only.UTF8String, name.UTF8String, 0); }
static int dump_buffers;     // --dump-buffers: of --dump, also each buffer the manifest gives an after state (buf-NNN.ref, whole)
static NSString *dump_dir;   // --dump DIR: the reference's written texture subresources (raw, as captured), and each candidate's that differ from them (.candN)
static void patch_apply(void)
{
    for (uint64_t k = 0; k < nP; k++) memcpy((uint8_t *)B[P[k].buf].b.contents + P[k].off, &P[k].val, 8);
}
// The same patches in a CPU copy of buffer i's before/after state: where the word still holds the old pointer.
static void patch_state(long i, uint8_t *out)
{
    for (uint64_t k = 0; k < nP; k++) {
        if (P[k].buf != (uint32_t)i) continue;
        uint64_t v; memcpy(&v, out + P[k].off, 8);
        if (v == P[k].old) memcpy(out + P[k].off, &P[k].val, 8);
    }
}

static int fmt_block(MTLPixelFormat f, int *bw, int *bh)
{
    *bw = *bh = 1; unsigned v = (unsigned)f;
    if (v == 260) return 4;
    if (v == 261 || v == 1 || (v >= 10 && v <= 14) || v == 253) return 1;
    if ((v >= 20 && v <= 25) || (v >= 30 && v <= 34) || (v >= 40 && v <= 43) || v == 250) return 2;
    if ((v >= 53 && v <= 55) || (v >= 60 && v <= 65) || (v >= 70 && v <= 75) || v == 80 || v == 81 || (v >= 90 && v <= 94) || v == 252) return 4;
    if ((v >= 103 && v <= 105) || (v >= 110 && v <= 115)) return 8;
    if (v >= 123 && v <= 125) return 16;
    if (v == 130 || v == 131 || v == 140 || v == 141) { *bw = *bh = 4; return 8; }
    if ((v >= 132 && v <= 135) || v == 142 || v == 143 || (v >= 150 && v <= 153)) { *bw = *bh = 4; return 16; }
    return 0;
}
// Channel layout for ulp reports: 1 = f32 channels, 2 = f16 channels, 0 = integer/other; *ch channels, *csz bytes.
static int fmt_float(MTLPixelFormat f, int *ch, int *csz)
{
    switch ((unsigned)f) {
    case 55: *ch = 1; *csz = 4; return 1; case 105: *ch = 2; *csz = 4; return 1; case 125: *ch = 4; *csz = 4; return 1;
    case 252: *ch = 1; *csz = 4; return 1;
    case 25: *ch = 1; *csz = 2; return 2; case 65: *ch = 2; *csz = 2; return 2; case 115: *ch = 4; *csz = 2; return 2;
    default: *ch = 1; *csz = 1; return 0;
    }
}

static MTLBlitOption plane_opt(MTLPixelFormat f, NSUInteger plane)
{
    if (f == MTLPixelFormatDepth32Float_Stencil8) return plane ? MTLBlitOptionStencilFromDepthStencil : MTLBlitOptionDepthFromDepthStencil;
    if (f == MTLPixelFormatX32_Stencil8) return MTLBlitOptionStencilFromDepthStencil;
    return MTLBlitOptionNone;
}

// The texture too: load() uploads before the residency set of everything is on the queue, and a copy to a texture that is not resident is a fault.
static void run_blit(id<MTLBuffer> staging, id<MTLTexture> t, void (^body)(id<MTL4ComputeCommandEncoder>))
{
    m4_run(m4_resident(@[staging, t]), body);
}

// Uploads go out many to a commit (a capture has 100,000 of them and more); with DCAP_LOG_COMMITS one by one, so that the log names each.
typedef void (^upload)(id<MTL4ComputeCommandEncoder>);
static NSMutableArray<upload> *up_do;
static NSMutableArray *up_mem;
static NSUInteger up_bytes;
static char up_what[128];
static void upload_flush(void)
{
    if (!up_do.count) return;
    NSArray<upload> *todo = up_do;
    if (todo.count > 1) snprintf(up_what, sizeof up_what, "%lu texture uploads", (unsigned long)todo.count);
    m4_what = up_what;
    m4_run(m4_resident(up_mem), ^(id<MTL4ComputeCommandEncoder> b) { for (upload u in todo) u(b); });
    m4_what = "copy";
    up_do = nil; up_mem = nil; up_bytes = 0;
}
// Puts `which` (@"before" or @"after") data of root texture i on the list; upload_flush() runs it.
static void tex_upload(long i, NSString *which)
{
    static int single = -1; if (single < 0) single = getenv("DCAP_LOG_COMMITS") != NULL;
    NSDictionary *e = T[i].e;
    for (NSDictionary *s in e[@"subresources"]) {
        NSString *f = s[which];
        if (![f isKindOfClass:[NSString class]] || [f isEqual:@"same"]) f = s[@"before"];
        NSData *d = file(f);
        if (!d) continue;
        id<MTLBuffer> st = [dev newBufferWithBytes:d.bytes length:d.length options:MTLResourceStorageModeShared];
        if (!up_do) { up_do = [NSMutableArray new]; up_mem = [NSMutableArray new]; }
        id<MTLTexture> t = T[i].t;
        snprintf(up_what, sizeof up_what, "upload texture %ld format %lu type %lu level %s slice %s plane %s %sx%sx%s", i, (unsigned long)t.pixelFormat, (unsigned long)t.textureType,
                 [s[@"level"] description].UTF8String, [s[@"slice"] description].UTF8String, [s[@"plane"] description].UTF8String,
                 [s[@"w"] description].UTF8String, [s[@"h"] description].UTF8String, [s[@"d"] description].UTF8String);
        [up_mem addObject:st]; [up_mem addObject:t]; up_bytes += d.length;
        [up_do addObject:^(id<MTL4ComputeCommandEncoder> b) {
            [b copyFromBuffer:st sourceOffset:0 sourceBytesPerRow:[s[@"bytes_per_row"] unsignedLongValue]
                sourceBytesPerImage:[s[@"bytes_per_image"] unsignedLongValue]
                sourceSize:MTLSizeMake([s[@"w"] unsignedLongValue], [s[@"h"] unsignedLongValue], [s[@"d"] unsignedLongValue])
                toTexture:t destinationSlice:[s[@"slice"] unsignedLongValue] destinationLevel:[s[@"level"] unsignedLongValue]
                destinationOrigin:MTLOriginMake(0, 0, 0) options:plane_opt(t.pixelFormat, [s[@"plane"] unsignedLongValue])];
        }];
        if (single || up_do.count >= 512 || up_bytes > (256u << 20)) upload_flush();
    }
}

static NSData *tex_read(long i, NSDictionary *s)
{
    NSUInteger n = [s[@"bytes_per_image"] unsignedLongValue] * [s[@"d"] unsignedLongValue];
    id<MTLBuffer> st = [dev newBufferWithLength:n options:MTLResourceStorageModeShared];
    run_blit(st, T[i].t, ^(id<MTL4ComputeCommandEncoder> b) {
        [b copyFromTexture:T[i].t sourceSlice:[s[@"slice"] unsignedLongValue] sourceLevel:[s[@"level"] unsignedLongValue]
              sourceOrigin:MTLOriginMake(0, 0, 0)
                sourceSize:MTLSizeMake([s[@"w"] unsignedLongValue], [s[@"h"] unsignedLongValue], [s[@"d"] unsignedLongValue])
                  toBuffer:st destinationOffset:0 destinationBytesPerRow:[s[@"bytes_per_row"] unsignedLongValue]
   destinationBytesPerImage:[s[@"bytes_per_image"] unsignedLongValue] options:plane_opt(T[i].t.pixelFormat, [s[@"plane"] unsignedLongValue])];
    });
    return [NSData dataWithBytes:st.contents length:n];
}

// Buffers back to their before state: whole (first time) or only the pages marked dirty.
static void patch_apply(void);
static void buf_reset(int whole)
{
    for (long i = 0; i < nB; i++) {
        uint8_t *p = B[i].b.contents;
        uint64_t pages = (B[i].len + 4095) / 4096;
        if (whole) memset(p, 0, B[i].len);
        else for (uint64_t k = 0; k < pages; k++) if (B[i].dirty[k]) memset(p + k * 4096, 0, MIN(4096, B[i].len - k * 4096));
        for (uint64_t s = 0; s < B[i].nb; s++) {
            span sp = B[i].before[s];
            if (whole) { memcpy(p + sp.off, sp.data, sp.len); continue; }
            for (uint64_t o = sp.off & ~4095ull; o < sp.off + sp.len; o += 4096) {
                if (!B[i].dirty[o / 4096]) continue;
                uint64_t a = MAX(o, sp.off), z = MIN(o + 4096, sp.off + sp.len);
                memcpy(p + a, sp.data + (a - sp.off), z - a);
            }
        }
    }
    patch_apply();
}

static void relocate_heaps(void)
{
    // Resource heap: f0 buffer address or sampler id, f1 texture id; sampler heap: f0 sampler id.
    for (NSString *key in @[@"heap", @"sampler_heap"]) {
        long hi = [M[@"dispatch"][key] longValue];
        if (hi < 0) continue;
        uint64_t *e = B[hi].b.contents;
        uint64_t n = B[hi].len / 24;
        for (uint64_t k = 0; k < n; k++) {
            for (int f = 0; f < 2; f++) {
                uint64_t v = e[3 * k + f];
                if (!v) continue;
                NSNumber *m = f ? ridmap[@(v)] : smpmap[@(v)];   // f0 of either heap: an address or a sampler; f1: a texture
                if (m) { e[3 * k + f] = m.unsignedLongLongValue; relocated++; continue; }
                NSString *at = [NSString stringWithFormat:@"%@[%llu].f%d", key, k, f];
                if (f == 0) {
                    int ok; uint64_t r = reloc(v, &ok);
                    if (ok) { e[3 * k] = r; relocated++; continue; }
                    unrelocated_heap++; stale(&stale_f0, at, v); if (!keep_unmapped) e[3 * k] = [key isEqual:@"heap"] ? zero_page.gpuAddress : 0;
                } else { stale(&stale_f1, at, v); if (!keep_unmapped) e[3 * k + 1] = [key isEqual:@"heap"] ? zero_tex.gpuResourceID._impl : 0; }
            }
        }
    }
}

static id<MTLSamplerState> make_sampler(NSArray *f, NSString *name)
{
    MTLSamplerDescriptor *d = [MTLSamplerDescriptor new];
    d.minFilter = [f[0] unsignedLongValue]; d.magFilter = [f[1] unsignedLongValue]; d.mipFilter = [f[2] unsignedLongValue];
    d.sAddressMode = [f[3] unsignedLongValue]; d.tAddressMode = [f[4] unsignedLongValue]; d.rAddressMode = [f[5] unsignedLongValue];
    d.compareFunction = [f[6] unsignedLongValue];
    if ([f[7] unsignedLongValue]) { if (@available(macOS 26.0, *)) d.reductionMode = [f[7] unsignedLongValue]; }
    d.maxAnisotropy = MAX(1u, [f[8] unsignedLongValue]);
    uint32_t a = [f[9] unsignedIntValue], b = [f[10] unsignedIntValue]; float lo, hi; memcpy(&lo, &a, 4); memcpy(&hi, &b, 4);
    d.lodMinClamp = lo; d.lodMaxClamp = hi;
    d.borderColor = [f[11] unsignedLongValue]; d.normalizedCoordinates = [f[12] boolValue];
    d.supportArgumentBuffers = YES;
    id<MTLSamplerState> s = [dev newSamplerStateWithDescriptor:d];
    if (!s) die("sampler %s could not be made", name);
    [keep addObject:s];
    return s;
}

// The captured program's static samplers. Their table lies behind a root pointer and not in a heap, and its ids are the captured process's: left
// alone, every read through them uses whatever sampler has that number here, or none. Each entry gets this process's sampler; one that nothing
// describes ends the replay.
static NSString *ref_dxil, *static_arg;       // --dxil before a candidate, --static-samplers
static long static_at = -1, static_n;
static NSMutableDictionary *static_rep;
static void not_faithful_in(NSString *what, NSArray<NSString *> *why)
{
    printf("NOT FAITHFUL\t%s: %s\n", what.UTF8String, [why componentsJoinedByString:@"; "].UTF8String);
    fprintf(stderr, "NOT FAITHFUL\t%s: %s. Nothing was run.\n", what.UTF8String, [why componentsJoinedByString:@"; "].UTF8String);
    exit(2);
}
static void not_faithful(NSArray<NSString *> *why) { not_faithful_in(@"static samplers", why); }

// Files that the manifest names and the folder does not hold (a bundle made smaller by hand): an input without its data is unset memory, and an
// output without its after state cannot be judged. Refused; --incomplete runs it all the same and says so in the report.
static int incomplete_ok;
static NSDictionary *incomplete_rep;
static void incomplete(void)
{
    NSSet *have = [NSSet setWithArray:[[NSFileManager defaultManager] contentsOfDirectoryAtPath:bundle error:nil] ?: @[]];
    long gone[2] = {0}, all[2] = {0}; unsigned long long bytes = 0; NSString *first = nil;
    #define LOOK(w, name, n) do { NSString *f_ = (name); if ([f_ isKindOfClass:[NSString class]] && ![f_ isEqual:@"same"]) { all[w]++; if (![have containsObject:f_]) { gone[w]++; if (!(w)) bytes += (n); if (!first) first = f_; } } } while (0)
    for (NSDictionary *b in M[@"buffers"]) { LOOK(0, b[@"before"], [b[@"length"] unsignedLongLongValue]); LOOK(1, b[@"after"], 0); }
    for (NSDictionary *t in M[@"textures"]) {
        if ([t[@"parent"] longValue] >= 0 || t[@"buffer"]) continue;
        for (NSDictionary *s in t[@"subresources"]) { LOOK(0, s[@"before"], [s[@"bytes_per_image"] unsignedLongLongValue] * [s[@"d"] unsignedLongLongValue]); LOOK(1, s[@"after"], 0); }
    }
    #undef LOOK
    if (!gone[0] && !gone[1]) return;
    NSString *why = [NSString stringWithFormat:@"%ld of %ld inputs (%llu MiB) and %ld of %ld after states are named in the manifest and not in the folder, first %@", gone[0], all[0], bytes >> 20, gone[1], all[1], first];
    if (!incomplete_ok) not_faithful_in(@"incomplete bundle", @[why, @"--incomplete runs it with those inputs unset"]);
    incomplete_rep = @{ @"inputs_gone": @(gone[0]), @"inputs": @(all[0]), @"bytes_gone": @(bytes), @"after_gone": @(gone[1]) };
    fprintf(stderr, "INCOMPLETE BUNDLE\t%s: neither a picture nor a time of this run is the frame's\n", why.UTF8String);
}
static NSArray *root_samplers(NSString *path, NSMutableArray *bias, long *at)
{
    NSData *d = [NSData dataWithContentsOfFile:path];
    if (!d) die("cannot read %s", path);
    NSArray *a = dcap_root_samplers(d, bias, at);
    if (!a) die("%s: no root signature in it", path);
    return a;
}
static void static_samplers(NSData *top)
{
    NSDictionary *sm = M[@"samplers"], *said = M[@"dispatch"][@"static_samplers"];
    static_rep = [NSMutableDictionary new];
    int none = [static_arg isEqual:@"none"];
    if (static_arg && !none && sscanf(static_arg.UTF8String, "%ld:%ld", &static_at, &static_n) != 2) die("--static-samplers %s: OFFSET:COUNT or none", static_arg);
    if (!static_arg) {
        if (said) { static_at = [said[@"root"] longValue]; static_n = [said[@"count"] longValue]; }
        else if ([M[@"pipeline"][@"ir"] length]) dcap_static_layout(file(M[@"pipeline"][@"ir"]), &static_at, &static_n);
    }
    NSMutableArray<NSString *> *bad = [NSMutableArray new];
    if (static_at < 0) {
        // Nothing says where it is. A root pointer that leads to a captured sampler's id is likely one.
        int reflected = [M[@"pipeline"][@"ir"] length] > 0;
        if (!none && !reflected) for (NSUInteger o = 0; o + 8 <= top.length; o += 8) {
            uint64_t v; memcpy(&v, (const uint8_t *)top.bytes + o, 8);
            long i = find(v);
            if (i < 0 || B[i].gpu + B[i].len - v < 24) continue;
            const uint64_t *e = (const uint64_t *)((const uint8_t *)B[i].b.contents + (v - B[i].gpu));
            if (e[0] && !e[1] && sm[[NSString stringWithFormat:@"0x%llx", e[0]]])
                [bad addObject:[NSString stringWithFormat:@"root+%lu leads to 0x%llx, a captured sampler's id, and the bundle does not say whether it is a table of them (--static-samplers %lu:COUNT or none)", (unsigned long)o, e[0], (unsigned long)o]];
        }
        if (bad.count) not_faithful(bad);
        fprintf(stderr, "static samplers\tthe captured program has none%s\n", none ? " (as told)" : reflected ? "" : " that the bundle tells of");
        return;
    }
    NSMutableArray *bias = [NSMutableArray new]; long at = -1; NSArray *desc = nil;
    NSString *own = M[@"pipeline"][@"dxil"];
    if (ref_dxil) desc = root_samplers(ref_dxil, bias, &at);
    else if (own.length && file(own)) desc = dcap_root_samplers(file(own), bias, &at);
    if (desc.count && at != static_at) [bad addObject:[NSString stringWithFormat:@"the root signature puts them at root+%ld and the captured program at root+%ld", at, static_at]];
    uint64_t v = 0;
    if ((NSUInteger)static_at + 8 <= top.length) memcpy(&v, (const uint8_t *)top.bytes + static_at, 8);
    long i = v ? find(v) : -1, known = 0, made = 0;
    if (i < 0 || B[i].gpu + B[i].len - v < 24ull * (uint64_t)static_n) not_faithful(@[[NSString stringWithFormat:@"root+%ld=0x%llx leads to no captured table of %ld", static_at, v, static_n]]);
    uint64_t off = v - B[i].gpu;
    for (long k = 0; k < static_n; k++) {
        uint64_t id_, at_ = off + 24 * (uint64_t)k, new_; memcpy(&id_, (uint8_t *)B[i].b.contents + at_, 8);
        NSString *key = [NSString stringWithFormat:@"0x%llx", id_];
        NSArray *f = sm[key], *w = k < (long)desc.count ? desc[(NSUInteger)k] : nil;
        if (f && w && ![f isEqualToArray:w]) { [bad addObject:[NSString stringWithFormat:@"entry %ld (id %@): captured as %@ and in the root signature %@", k, key, [f componentsJoinedByString:@" "], [w componentsJoinedByString:@" "]]]; continue; }
        if (f) { new_ = smpmap[@(id_)].unsignedLongLongValue; known++; }
        else if (w) { new_ = make_sampler(w, key).gpuResourceID._impl; made++; }
        else { [bad addObject:[NSString stringWithFormat:@"entry %ld (id %@) is described nowhere: not among the bundle's samplers%@", k, key, desc ? @", nor in the root signature" : @", and no root signature (--dxil)"]]; continue; }
        if (nP == capP) { capP = capP ? capP * 2 : 4096; P = realloc(P, capP * sizeof *P); }
        P[nP++] = (dpatch){ (uint32_t)i, at_, id_, new_ };
        memcpy((uint8_t *)B[i].b.contents + at_, &new_, 8);
        relocated++;
    }
    if (bad.count) not_faithful(bad);
    [static_rep addEntriesFromDictionary:@{ @"root": @(static_at), @"count": @(static_n), @"from_capture": @(known), @"from_root_signature": @(made), @"checked_against_root_signature": @(desc ? known : 0) }];
    fprintf(stderr, "static samplers\troot+%ld: %ld entries, %ld described by the capture (%ld checked against the root signature), %ld by the root signature alone\n",
            static_at, static_n, known, desc ? known : 0, made);
}

// A candidate's own list, from its container: a table and top-level arguments of its own, for its runs only.
static void candidate_samplers(id<MTLComputePipelineState> p, NSString *path, NSString *name)
{
    if (!path) {
        if (static_at >= 0) fprintf(stderr, "static samplers\t%s: no --dxil, so it reads the captured program's %ld: right only if its own list is the same\n", name.UTF8String, static_n);
        return;
    }
    NSMutableArray *bias = [NSMutableArray new]; long at = -1;
    NSArray *desc = root_samplers(path, bias, &at);
    if (!desc.count) { fprintf(stderr, "static samplers\t%s: none\n", name.UTF8String); return; }
    if ((static_at >= 0 && at != static_at) || (NSUInteger)at + 8 > tlab.length)
        not_faithful(@[[NSString stringWithFormat:@"%@ takes them at root+%ld, the capture has them at root+%ld in %lu bytes: other top-level arguments", name, at, static_at, (unsigned long)tlab.length]]);
    id<MTLBuffer> t = [dev newBufferWithLength:24 * desc.count options:MTLResourceStorageModeShared];
    for (NSUInteger k = 0; k < desc.count; k++) {
        uint64_t *e = (uint64_t *)t.contents + 3 * k;
        e[0] = make_sampler(desc[k], [NSString stringWithFormat:@"%@ %lu", name, (unsigned long)k]).gpuResourceID._impl; e[1] = 0; e[2] = [bias[k] unsignedLongLongValue];
    }
    id<MTLBuffer> top = [dev newBufferWithBytes:tlab.contents length:tlab.length options:MTLResourceStorageModeShared];
    uint64_t a = t.gpuAddress; memcpy((uint8_t *)top.contents + at, &a, 8);
    [made_here addAllocation:t]; [made_here addAllocation:top]; [made_here commit]; [made_here requestResidency];
    [keep addObject:t];
    [own_tlab setObject:top forKey:p];
    fprintf(stderr, "static samplers\t%s: its own %lu\n", name.UTF8String, (unsigned long)desc.count);
}

// The program that was captured, by the backend's own name (manifest pipeline.source; for an older bundle a line in source.txt beside it), and
// whether each --lib is made from it: its file name holds that name, or --program says so. Anything else is another program on this one's inputs,
// and that looks like a small error of the translation. Refused unless --sibling.
static int sibling_ok;
static NSString *source_of(NSDictionary *m)
{
    NSString *s = m[@"pipeline"][@"source"];
    if (!s.length) s = [NSString stringWithContentsOfFile:[bundle stringByAppendingPathComponent:@"source.txt"] encoding:NSUTF8StringEncoding error:nil];
    return [s stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet] ?: @"";
}
static NSString *check_programs(NSArray<NSDictionary *> *variants)
{
    NSData *d = file(@"manifest.json");
    if (!d) return @"";
    NSDictionary *m = [NSJSONSerialization JSONObjectWithData:d options:0 error:nil];
    NSString *src = source_of(m);
    fprintf(stderr, "program\tlabel %s, converted code %s, source %s\n", [m[@"label"] description].UTF8String, [m[@"fnv"] description].UTF8String,
            src.length ? src.UTF8String : "UNKNOWN (put it in source.txt of the bundle)");
    NSMutableArray *bad = [NSMutableArray new];
    for (NSDictionary *v in variants) {
        if (![v[@"lib"] boolValue]) continue;
        NSString *n = [v[@"path"] lastPathComponent], *p = v[@"program"];
        if (src.length && (p ? [p isEqual:src] : [n containsString:src])) continue;
        [bad addObject:src.length ? [NSString stringWithFormat:@"%@ is not known to be made from %@", p ? [NSString stringWithFormat:@"%@ (%@)", n, p] : n, src]
                                  : [NSString stringWithFormat:@"%@: the captured program's source is unknown", n]];
    }
    if (bad.count && !sibling_ok) not_faithful_in(@"another program", [bad arrayByAddingObject:@"--program ID after a --lib names its source, --sibling runs other programs on these inputs"]);
    if (bad.count) fprintf(stderr, "SIBLING\t%s: not the captured program, its picture and time are not the frame's\n", [bad componentsJoinedByString:@"; "].UTF8String);
    return src;
}

static void load(void)
{
    keep = [NSMutableArray new];
    NSData *mj = file(@"manifest.json");
    if (!mj) die("%s: no manifest.json (capture failed or not written yet)", bundle);
    M = [NSJSONSerialization JSONObjectWithData:mj options:0 error:nil];
    incomplete();
    NSArray *bl = M[@"buffers"];
    nB = (long)bl.count;
    B = calloc((size_t)nB + 1, sizeof *B);
    for (long i = 0; i < nB; i++) {
        NSDictionary *e = bl[i];
        B[i].gpu = hex(e[@"gpu"]); B[i].len = [e[@"length"] unsignedLongLongValue];
        B[i].b = [dev newBufferWithLength:B[i].len options:MTLResourceStorageModeShared];
        if (!B[i].b) die("cannot allocate buffer of %s bytes", [e[@"length"] description]);
        B[i].before = sparse(e[@"before"], &B[i].nb);
        B[i].after = sparse(e[@"after"], &B[i].na);
        B[i].dirty = calloc((B[i].len + 4095) / 4096, 1);
        for (uint64_t s = 0; s < B[i].na; s++) for (uint64_t o = B[i].after[s].off; o < B[i].after[s].off + B[i].after[s].len; o += 4096) B[i].dirty[o / 4096] = 1;
    }
    buf_reset(1);
    ridmap = [NSMutableDictionary new]; smpmap = [NSMutableDictionary new];
    NSArray *tl = M[@"textures"];
    nT = (long)tl.count;
    T = calloc((size_t)nT + 1, sizeof *T);
    // Roots and buffer textures first, then views (a view's parent has a lower index or not: loop until done).
    for (int pass = 0; pass < 8; pass++)
        for (long i = 0; i < nT; i++) {
            if (T[i].t) continue;
            NSDictionary *e = tl[i];
            T[i].e = e;
            long parent = [e[@"parent"] longValue];
            MTLTextureType type = [e[@"type"] unsignedLongValue];
            MTLPixelFormat fmt = [e[@"format"] unsignedLongValue];
            if (parent >= 0) {
                if (!T[parent].t) continue;
                NSDictionary *v = e[@"view"];
                uint32_t sw = [v[@"swizzle"] unsignedIntValue];
                NSUInteger slices = type == MTLTextureTypeCube ? 6 : type == MTLTextureTypeCubeArray ? 6 * [e[@"array"] unsignedLongValue]
                                  : type == MTLTextureType3D ? 1 : [e[@"array"] unsignedLongValue];
                T[i].t = [T[parent].t newTextureViewWithPixelFormat:fmt textureType:type
                    levels:NSMakeRange([v[@"level"] unsignedLongValue], [e[@"levels"] unsignedLongValue])
                    slices:NSMakeRange([v[@"slice"] unsignedLongValue], slices)
                   swizzle:MTLTextureSwizzleChannelsMake(sw & 255, sw >> 8 & 255, sw >> 16 & 255, sw >> 24 & 255)];
            } else {
                MTLTextureDescriptor *d = [MTLTextureDescriptor new];
                d.textureType = type; d.pixelFormat = fmt;
                d.width = [e[@"width"] unsignedLongValue]; d.height = [e[@"height"] unsignedLongValue];
                d.depth = MAX(1u, [e[@"depth"] unsignedLongValue]); d.arrayLength = MAX(1u, [e[@"array"] unsignedLongValue]);
                d.mipmapLevelCount = MAX(1u, [e[@"levels"] unsignedLongValue]); d.sampleCount = MAX(1u, [e[@"samples"] unsignedLongValue]);
                d.usage = [e[@"usage"] unsignedLongValue] | MTLTextureUsageShaderRead;
                NSDictionary *bb = e[@"buffer"];
                if (bb) {
                    rbuf *o = &B[[bb[@"index"] longValue]];
                    d.storageMode = o->b.storageMode; d.resourceOptions = o->b.resourceOptions;
                    T[i].t = [o->b newTextureWithDescriptor:d offset:[bb[@"offset"] unsignedLongValue] bytesPerRow:[bb[@"bytes_per_row"] unsignedLongValue]];
                } else {
                    d.storageMode = MTLStorageModePrivate;
                    T[i].t = [dev newTextureWithDescriptor:d];
                    if (T[i].t) tex_upload(i, @"before");
                }
            }
            if (!T[i].t) die("texture %s could not be made", [NSString stringWithFormat:@"%ld %@", i, e]);
            ridmap[@(hex(e[@"rid"]))] = @(T[i].t.gpuResourceID._impl);
        }
    upload_flush();
    NSDictionary *sm = M[@"samplers"];
    for (NSString *k in sm) {
        id<MTLSamplerState> s = make_sampler(sm[k], k);
        smpmap[@(hex(k))] = @(s.gpuResourceID._impl);
    }
    stale_ex = [NSMutableArray new];
    zero_page = [dev newBufferWithLength:1 << 24 options:MTLResourceStorageModeShared];
    memset(zero_page.contents, 0, zero_page.length);
    MTLTextureDescriptor *zd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:1 height:1 mipmapped:NO];
    zd.storageMode = MTLStorageModeShared; zd.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
    zero_tex = [dev newTextureWithDescriptor:zd];
    [zero_tex replaceRegion:MTLRegionMake2D(0, 0, 1, 1) mipmapLevel:0 withBytes:&(uint32_t){0} bytesPerRow:4];
    relocate_heaps();
    if (relocate_data_v) {
        uint64_t lo = ~0ull, hi = 0;
        for (long i = 0; i < nB; i++) { if (B[i].gpu < lo) lo = B[i].gpu; if (B[i].gpu + B[i].len > hi) hi = B[i].gpu + B[i].len; }
        long hix = [M[@"dispatch"][@"heap"] longValue], six = [M[@"dispatch"][@"sampler_heap"] longValue];
        for (long i = 0; i < nB; i++) {
            if (i == hix || i == six) continue;
            uint64_t *w = B[i].b.contents;
            for (uint64_t k = 0; k < B[i].len / 8; k++) {
                uint64_t v = w[k];
                if (v < lo || v >= hi) continue;
                int ok; uint64_t r = reloc(v, &ok);
                if (!ok) continue;
                if (nP == capP) { capP = capP ? capP * 2 : 4096; P = realloc(P, capP * sizeof *P); }
                P[nP++] = (dpatch){ (uint32_t)i, k * 8, v, r };
                w[k] = r;
            }
        }
        fprintf(stderr, "dcap-replay: --relocate-data: %llu pointer words relocated\n", (unsigned long long)nP);
    }
    NSMutableData *tl8 = [file(M[@"dispatch"][@"tlab"]) mutableCopy] ?: [NSMutableData dataWithLength:16];
    static_samplers(tl8);
    for (NSUInteger o = 0; o + 8 <= tl8.length; o += 8) {
        uint64_t v; memcpy(&v, (uint8_t *)tl8.mutableBytes + o, 8);
        int ok; uint64_t r = reloc(v, &ok);
        if (ok) { memcpy((uint8_t *)tl8.mutableBytes + o, &r, 8); relocated++; continue; }
        // Root words are pointers and constants alike: one inside the span of the captured buffers is taken for a pointer.
        uint64_t lo = ~0ull, hi = 0;
        for (long i = 0; i < nB; i++) { lo = MIN(lo, B[i].gpu); hi = MAX(hi, B[i].gpu + B[i].len); }
        if (v < lo || v >= hi) continue;
        stale(&stale_root, [NSString stringWithFormat:@"root+%lu", (unsigned long)o], v);
        if (keep_unmapped) continue;
        uint64_t zp = zero_page.gpuAddress;
        memcpy((uint8_t *)tl8.mutableBytes + o, &zp, 8);
    }
    if (stale_f0 + stale_f1 + stale_root) {
        fprintf(stderr, "unmapped\theap addresses %ld, texture ids %ld, root pointers %ld that name nothing in the capture (%s): %s\n", stale_f0, stale_f1,
                stale_root, [stale_ex componentsJoinedByString:@", "].UTF8String, keep_unmapped ? "KEPT as they are (test)" : zero_unmapped ? "they name zeros now" : "refused; --zero-unmapped makes them name zeros");
        if (!zero_unmapped && !keep_unmapped) exit(3);
    }
    tlab = [dev newBufferWithBytes:tl8.bytes length:MAX(16u, tl8.length) options:MTLResourceStorageModeShared];
    // The heaps were relocated in place: their relocated form is the reset state from now on.
    for (NSString *key in @[@"heap", @"sampler_heap"]) {
        long hi = [M[@"dispatch"][key] longValue];
        if (hi < 0) continue;
        uint64_t n = 0; span *s = calloc(2, sizeof *s);
        uint8_t *copy = malloc(B[hi].len); memcpy(copy, B[hi].b.contents, B[hi].len);
        s[0] = (span){0, B[hi].len, copy}; n = 1;
        B[hi].before = s; B[hi].nb = n;
    }
    groups = M[@"dispatch"][@"groups"];
    NSArray *th = M[@"dispatch"][@"threads"];
    threads = MTLSizeMake([th[0] unsignedLongValue], [th[1] unsignedLongValue], [th[2] unsignedLongValue]);
    // Residency: everything made here.
    MTLResidencySetDescriptor *rd = [MTLResidencySetDescriptor new];
    rd.initialCapacity = (NSUInteger)(nB + nT + 4);
    id<MTLResidencySet> rs = [dev newResidencySetWithDescriptor:rd error:nil];
    for (long i = 0; i < nB; i++) [rs addAllocation:B[i].b];
    [rs addAllocation:tlab]; [rs addAllocation:zero_page]; [rs addAllocation:zero_tex];
    for (long i = 0; i < nT; i++) if ([T[i].e[@"parent"] longValue] < 0 && !T[i].e[@"buffer"]) [rs addAllocation:T[i].t];
    [rs commit];
    [rs requestResidency];
    [queue addResidencySet:rs];
    made_here = rs;
    own_tlab = [NSMapTable strongToStrongObjectsMapTable];
}

static id<MTLComputePipelineState> pipeline_from(NSString *path, NSString *entry, int is_ir)
{
    NSError *e = nil;
    id<MTLLibrary> lib = nil;
    if (is_ir) {
        NSData *d = [NSData dataWithContentsOfFile:path];
        const uint8_t *p = d.bytes; uint32_t h[4];
        if (d.length < 16) die("%s: not an IR file", path);
        memcpy(h, p, 16);
        if (h[0] != 0x564D4952u || 16ull + h[1] + h[2] + h[3] != d.length) die("%s: not a VMIR file", path);
        entry = [[NSString alloc] initWithBytes:p + 16 length:h[1] encoding:NSUTF8StringEncoding];
        dispatch_data_t dd = dispatch_data_create(p + 16 + h[1] + h[2], h[3], NULL, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
        lib = [dev newLibraryWithData:dd error:&e];
    } else {
        NSString *src = [NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:&e];
        if (!src) die("cannot read %s", path);
        MTLCompileOptions *o = [MTLCompileOptions new];
        o.mathMode = MTLMathModeSafe;
        lib = [dev newLibraryWithSource:src options:o error:&e];
    }
    if (!lib) die("library: %s", e.localizedDescription);
    id<MTLFunction> f = [lib newFunctionWithName:entry.length ? entry : @"main"];
    if (!f) die("no function %s", entry);
    id<MTLComputePipelineState> p = [dev newComputePipelineStateWithFunction:f error:&e];
    if (!p) die("pipeline: %s", e.localizedDescription);
    return p;
}

static id<MTLComputePipelineState> pipeline_from_lib(NSString *path, NSString *entry)
{
    NSError *e = nil;
    id<MTLLibrary> lib = [dev newLibraryWithURL:[NSURL fileURLWithPath:path] error:&e];
    if (!lib) die("library: %s", e.localizedDescription);
    if (!entry.length) {
        NSString *captured = M[@"pipeline"][@"entry"];
        if (captured.length && [lib.functionNames containsObject:captured]) entry = captured;
        else if (lib.functionNames.count == 1) entry = lib.functionNames[0];
        else die("give --entry: the library holds %s", [lib.functionNames componentsJoinedByString:@", "]);
    }
    id<MTLFunction> f = [lib newFunctionWithName:entry];
    if (!f) die("no function %s", entry);
    id<MTLComputePipelineState> p = [dev newComputePipelineStateWithFunction:f error:&e];
    if (!p) die("pipeline: %s", e.localizedDescription);
    return p;
}

static id<MTLComputePipelineState> reference(void)
{
    NSDictionary *p = M[@"pipeline"];
    if ([p[@"ir"] length]) return pipeline_from([bundle stringByAppendingPathComponent:p[@"ir"]], p[@"entry"], 1);
    if ([p[@"metal"] length]) return pipeline_from([bundle stringByAppendingPathComponent:p[@"metal"]], p[@"entry"], 0);
    die("%s: the bundle has no program (pipeline.ir / pipeline.metal)", [p description]);
    return nil;
}

// One run: the dispatch alone in a command buffer. Returns GPU microseconds.
// `times`: the whole dispatch that often in one encoder, with nothing between the copies, as many small dispatches of one
// pass overlap. For timing a dispatch too short to time; every copy writes the same values.
static int times = 1;
static int skip_program;   // DCAP_TEST_NO_PROGRAM=1: everything but the dispatches (does the fault need the program?)
static double run(id<MTLComputePipelineState> p)
{
    m4_what = "the dispatch";
    double us = m4_run(nil, ^(id<MTL4ComputeCommandEncoder> c) {
        long hi = [M[@"dispatch"][@"heap"] longValue], si = [M[@"dispatch"][@"sampler_heap"] longValue];
        id<MTLBuffer> top = [own_tlab objectForKey:p] ?: tlab;
        m4_bind(c, p, hi >= 0 ? B[hi].b.gpuAddress : 0, si >= 0 ? B[si].b.gpuAddress : 0, top.gpuAddress);
        int any = 0;
        for (int k = 0; k < times; k++) for (NSArray *g in groups) {
            MTLSize s = MTLSizeMake([g[0] unsignedLongValue], [g[1] unsignedLongValue], [g[2] unsignedLongValue]);
            if (!s.width || !s.height || !s.depth) continue;
            if (any++ && times == 1) m4_order(c);
            if (skip_program) continue;
            [c dispatchThreadgroups:s threadsPerThreadgroup:threads];
            m4_dispatches++;
        }
    });
    m4_what = "copy";
    return us;
}

// Restores inputs: dirty buffer pages and writable textures.
static void reset(void)
{
    buf_reset(0);
    if (stale_f0 + stale_f1 + stale_root) {
        memset(zero_page.contents, 0, zero_page.length);
        [zero_tex replaceRegion:MTLRegionMake2D(0, 0, 1, 1) mipmapLevel:0 withBytes:&(uint32_t){0} bytesPerRow:4];
    }
    for (long i = 0; i < nT; i++)
        if ([T[i].e[@"parent"] longValue] < 0 && !T[i].e[@"buffer"] && [T[i].e[@"writable"] boolValue]) tex_upload(i, @"before");
    upload_flush();
}

// ---- comparison ----
typedef struct { uint64_t bytes_diff, words_diff, nan_diff, ulp_hist[5]; uint64_t max_ulp; long first; } cmpstat;
static int64_t ordered(uint32_t b) { return (b & 0x80000000u) ? -(int64_t)(b & 0x7fffffffu) : (int64_t)b; }
static int64_t ordered16(uint16_t b) { return (b & 0x8000u) ? -(int64_t)(b & 0x7fffu) : (int64_t)b; }
static void word_ulp(cmpstat *s, int64_t a, int64_t b, int nan)
{
    s->words_diff++;
    if (nan) { s->nan_diff++; return; }
    uint64_t u = (uint64_t)llabs(a - b);
    if (u > s->max_ulp) s->max_ulp = u;
    s->ulp_hist[u <= 1 ? 0 : u <= 4 ? 1 : u <= 16 ? 2 : u <= 1024 ? 3 : 4]++;
}
static void cmp_bytes(cmpstat *s, const uint8_t *a, const uint8_t *b, uint64_t n, int kind /*1 f32, 2 f16*/, uint64_t base)
{
    if (!memcmp(a, b, n)) return;
    for (uint64_t i = 0; i < n; i++) if (a[i] != b[i]) { s->bytes_diff++; if (s->first < 0) s->first = (long)(base + i); }
    if (kind == 2) {
        for (uint64_t i = 0; i + 2 <= n; i += 2) { uint16_t x, y; memcpy(&x, a + i, 2); memcpy(&y, b + i, 2);
            if (x != y) word_ulp(s, ordered16(x), ordered16(y), ((x & 0x7c00) == 0x7c00 && (x & 0x3ff)) != ((y & 0x7c00) == 0x7c00 && (y & 0x3ff))); }
    } else {
        for (uint64_t i = 0; i + 4 <= n; i += 4) { uint32_t x, y; memcpy(&x, a + i, 4); memcpy(&y, b + i, 4);
            if (x != y) word_ulp(s, ordered(x), ordered(y), isnan(*(float *)&x) != isnan(*(float *)&y)); }
    }
}
static NSDictionary *stat_dict(cmpstat *s)
{
    return @{ @"bytes_diff": @(s->bytes_diff), @"words_diff": @(s->words_diff), @"max_ulp": @(s->max_ulp), @"nan_mismatch": @(s->nan_diff),
              @"ulp_hist_1_4_16_1024_more": @[@(s->ulp_hist[0]), @(s->ulp_hist[1]), @(s->ulp_hist[2]), @(s->ulp_hist[3]), @(s->ulp_hist[4])],
              @"first_byte": @(s->first) };
}

// Snapshot of every output-able place: buffers whole, writable texture subresources.
typedef struct { uint8_t **buf; NSMutableArray *tex; } snap;
static snap take(void)
{
    snap s; s.buf = calloc((size_t)nB + 1, sizeof *s.buf); s.tex = [NSMutableArray new];
    for (long i = 0; i < nB; i++) { s.buf[i] = malloc(B[i].len); memcpy(s.buf[i], B[i].b.contents, B[i].len); }
    for (long i = 0; i < nT; i++) {
        if ([T[i].e[@"parent"] longValue] >= 0 || T[i].e[@"buffer"] || ![T[i].e[@"writable"] boolValue]) continue;
        for (NSDictionary *sub in T[i].e[@"subresources"]) [s.tex addObject:@[@(i), sub, tex_read(i, sub)]];
    }
    return s;
}
// One number for what differs between two snapshots: where, and the bytes. Two candidates with the same number (and the same count) wrote the same.
static NSString *differs_fnv(snap a, snap b)
{
    __block uint64_t h = 14695981039346656037ull;
    void (^mix)(const uint8_t *, uint64_t) = ^(const uint8_t *p, uint64_t n) { for (uint64_t k = 0; k < n; k++) h = (h ^ p[k]) * 1099511628211ull; };
    for (long i = 0; i < nB; i++) for (uint64_t o = 0; o < B[i].len; o += 4096) {
        uint64_t n = MIN(4096, B[i].len - o), at[2] = { (uint64_t)i, o };
        if (memcmp(a.buf[i] + o, b.buf[i] + o, n)) { mix((uint8_t *)at, 16); mix(a.buf[i] + o, n); }
    }
    for (NSUInteger k = 0; k < a.tex.count; k++) {
        NSData *x = a.tex[k][2]; uint64_t at = k;
        if (![x isEqual:b.tex[k][2]]) { mix((uint8_t *)&at, 8); mix(x.bytes, x.length); }
    }
    return [NSString stringWithFormat:@"%016llx", h];
}
static void drop(snap s) { for (long i = 0; i < nB; i++) free(s.buf[i]); free(s.buf); }

// The captured after state of buffer i, page by page (before + changed pages).
static void expected_buf(long i, uint8_t *out)
{
    memset(out, 0, B[i].len);
    // Heaps were relocated: their expected state is the relocated before (they are inputs).
    for (uint64_t k = 0; k < B[i].nb; k++) memcpy(out + B[i].before[k].off, B[i].before[k].data, B[i].before[k].len);
    for (uint64_t k = 0; k < B[i].na; k++) memcpy(out + B[i].after[k].off, B[i].after[k].data, B[i].after[k].len);
    patch_state(i, out);
}

// Compares a snapshot with another snapshot (b) or with the captured after state (b.buf == NULL). Marks differing
// pages dirty so resets restore them.
static NSDictionary *compare(snap a, snap *b, int *equal)
{
    NSMutableArray *rows = [NSMutableArray new];
    *equal = 1;
    cmpstat total = {0}; total.first = -1;
    for (long i = 0; i < nB; i++) {
        uint8_t *want = b ? b->buf[i] : malloc(B[i].len);
        if (!b) expected_buf(i, want);
        cmpstat s = {0}; s.first = -1;
        cmp_bytes(&s, a.buf[i], want, B[i].len, 1, 0);
        for (uint64_t o = 0; o < B[i].len; o += 4096)
            if (memcmp(a.buf[i] + o, want + o, MIN(4096, B[i].len - o))) B[i].dirty[o / 4096] = 1;
        if (!b) free(want);
        if (s.bytes_diff) {
            *equal = 0;
            NSMutableDictionary *r = [stat_dict(&s) mutableCopy];
            r[@"buffer"] = @(i); r[@"role"] = M[@"buffers"][i][@"role"]; r[@"as"] = @"f32 words";
            [rows addObject:r];
            total.bytes_diff += s.bytes_diff; total.words_diff += s.words_diff; total.nan_diff += s.nan_diff;
            if (s.max_ulp > total.max_ulp) total.max_ulp = s.max_ulp;
            for (int k = 0; k < 5; k++) total.ulp_hist[k] += s.ulp_hist[k];
        }
    }
    for (NSUInteger k = 0; k < a.tex.count; k++) {
        long i = [a.tex[k][0] longValue]; NSDictionary *sub = a.tex[k][1]; NSData *got = a.tex[k][2];
        NSData *want = b ? b->tex[k][2] : nil;
        if (!b) {
            NSString *f = sub[@"after"];
            want = (![f isKindOfClass:[NSString class]] || [f isEqual:@"same"]) ? file(sub[@"before"]) : file(f);
        }
        if (!want || want.length != got.length) { *equal = 0; [rows addObject:@{ @"texture": @(i), @"error": @"no reference data" }]; continue; }
        if (!memcmp(got.bytes, want.bytes, got.length)) continue;
        *equal = 0;
        int ch, csz, kind = fmt_float(T[i].t.pixelFormat, &ch, &csz);
        NSMutableArray *per = [NSMutableArray new];
        // Per channel: split the texels' channels.
        for (int c = 0; c < ch; c++) {
            cmpstat s = {0}; s.first = -1;
            for (NSUInteger o = (NSUInteger)(c * csz); o + (NSUInteger)csz <= got.length; o += (NSUInteger)(ch * csz))
                cmp_bytes(&s, (const uint8_t *)got.bytes + o, (const uint8_t *)want.bytes + o, (uint64_t)csz, kind ? kind : 1, o);
            [per addObject:stat_dict(&s)];
        }
        [rows addObject:@{ @"texture": @(i), @"level": sub[@"level"], @"slice": sub[@"slice"], @"format": @(T[i].t.pixelFormat),
                           @"channels": per, @"as": kind == 1 ? @"f32" : kind == 2 ? @"f16" : @"bytes" }];
    }
    return @{ @"equal": @(*equal), @"diffs": rows, @"buffers_total": stat_dict(&total) };
}

// Judge on the dispatch's own writes (captures of a live process: the after state can hold changes made by other
// work while the copies ran - other queues, the CPU). written = words the reference changed from the before state;
// of them how many equal the captured after state; foreign = words the after state changed that the reference left
// at their before value. MATCH-WRITES: written > 0 and every written word equals the after state.
static NSDictionary *writes_report(snap a, int *ok)
{
    uint64_t written = 0, wmatch = 0, wbad = 0, foreign = 0;
    NSMutableArray *bad = [NSMutableArray new];
    for (long i = 0; i < nB; i++) {
        uint8_t *bef = calloc(B[i].len, 1), *aft = malloc(B[i].len);
        for (uint64_t k = 0; k < B[i].nb; k++) memcpy(bef + B[i].before[k].off, B[i].before[k].data, B[i].before[k].len);
        patch_state(i, bef);
        expected_buf(i, aft);
        uint64_t w = 0, wb = 0;
        const uint32_t *r = (const uint32_t *)a.buf[i], *x = (const uint32_t *)bef, *y = (const uint32_t *)aft;
        for (uint64_t k = 0; k < B[i].len / 4; k++) {
            if (r[k] != x[k]) { w++; if (r[k] == y[k]) wmatch++; else wb++; }
            else if (y[k] != x[k]) foreign++;
        }
        written += w; wbad += wb;
        if (wb) [bad addObject:@{ @"buffer": @(i), @"written": @(w), @"mismatch": @(wb) }];
        free(bef); free(aft);
    }
    uint64_t tw = 0, tbad = 0, tforeign = 0;
    for (NSUInteger k = 0; k < a.tex.count; k++) {
        NSDictionary *sub = a.tex[k][1]; NSData *got = a.tex[k][2];
        NSData *bef = file(sub[@"before"]);
        NSString *f = sub[@"after"];
        NSData *aft = (![f isKindOfClass:[NSString class]] || [f isEqual:@"same"]) ? bef : file(f);
        if (!bef || !aft || bef.length != got.length || aft.length != got.length) continue;
        const uint8_t *r = got.bytes, *x = bef.bytes, *y = aft.bytes;
        for (NSUInteger o = 0; o < got.length; o++) {
            if (r[o] != x[o]) { tw++; if (r[o] != y[o]) tbad++; }
            else if (y[o] != x[o]) tforeign++;
        }
    }
    *ok = (written + tw) > 0 && wbad == 0 && tbad == 0;
    return @{ @"buffer_words_written": @(written), @"written_equal_after": @(wmatch), @"written_mismatch": @(wbad),
              @"foreign_words": @(foreign), @"texture_bytes_written": @(tw), @"texture_written_mismatch": @(tbad),
              @"texture_foreign_bytes": @(tforeign), @"mismatch_buffers": bad };
}

static double median(NSMutableArray<NSNumber *> *v, double q)
{
    [v sortUsingSelector:@selector(compare:)];
    return v.count ? [v[(NSUInteger)MIN((double)v.count - 1, floor(q * (double)(v.count - 1) + 0.5))] doubleValue] : 0;
}

#include "synthetic-inputs.h"

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc > 1 && !strcmp(argv[1], "--synthetic")) {
            // Its rows are held back until the GPU is known to have run through.
            char *text = NULL; size_t len = 0;
            sy_out = open_memstream(&text, &len);
            m4_open(); m4_what = "synthetic dispatch";
            int r = synthetic(argc, argv);
            if (m4_commits) m4_ran_through();
            fclose(sy_out); fwrite(text, 1, len, stdout);
            return r;
        }
        if (argc < 2) { fprintf(stderr, "usage: dcap-replay BUNDLE [--dxil F] [--static-samplers OFFSET:COUNT | none] [--msl F | --lib F.metallib [--entry E] [--dxil F] [--program ID]]... [--sibling] [--time [--n N] [--repeat K] [--interleave] [--steady MS]] [--zero-unmapped] [--incomplete] [--dump DIR [--dump-only GLOB]] [--gfx10-oracle] [--json OUT]\n"); return 1; }
        bundle = [NSString stringWithUTF8String:argv[1]];
        NSString *early_entry = nil, *json = nil;
        NSMutableArray<NSMutableDictionary *> *variants = [NSMutableArray new];   // the candidates, in command-line order
        int timing = 0, n = 20, oracle = 0, interleave = 0, repeat = 1;
        double steady = 0;
        for (int i = 2; i < argc; i++) {
            if ((!strcmp(argv[i], "--msl") || !strcmp(argv[i], "--lib")) && i + 1 < argc) {
                NSNumber *is_lib = @(!strcmp(argv[i], "--lib"));
                [variants addObject:[@{ @"path": [NSString stringWithUTF8String:argv[++i]], @"lib": is_lib } mutableCopy]];
            } else if (!strcmp(argv[i], "--entry") && i + 1 < argc) {
                NSString *e = [NSString stringWithUTF8String:argv[++i]];
                if (variants.count) variants.lastObject[@"entry"] = e; else early_entry = e;
            } else if (!strcmp(argv[i], "--program") && i + 1 < argc && variants.count) {
                variants.lastObject[@"program"] = [NSString stringWithUTF8String:argv[++i]];
            } else if (!strcmp(argv[i], "--sibling")) { sibling_ok = 1;
            } else if (!strcmp(argv[i], "--dxil") && i + 1 < argc) {
                NSString *x = [NSString stringWithUTF8String:argv[++i]];
                if (variants.count) variants.lastObject[@"dxil"] = x; else ref_dxil = x;
            } else if (!strcmp(argv[i], "--static-samplers") && i + 1 < argc) static_arg = [NSString stringWithUTF8String:argv[++i]];
            else if (!strcmp(argv[i], "--interleave")) interleave = 1;
            else if (!strcmp(argv[i], "--json") && i + 1 < argc) json = [NSString stringWithUTF8String:argv[++i]];
            else if (!strcmp(argv[i], "--n") && i + 1 < argc) n = atoi(argv[++i]);
            else if (!strcmp(argv[i], "--time")) timing = 1;
            else if (!strcmp(argv[i], "--steady") && i + 1 < argc) steady = atof(argv[++i]);
            else if (!strcmp(argv[i], "--repeat") && i + 1 < argc) repeat = MAX(1, atoi(argv[++i]));
            else if (!strcmp(argv[i], "--zero-unmapped")) zero_unmapped = 1;
            else if (!strcmp(argv[i], "--incomplete")) incomplete_ok = 1;
            else if (!strcmp(argv[i], "--dump-only") && i + 1 < argc) dump_only = [NSString stringWithUTF8String:argv[++i]];
            else if (!strcmp(argv[i], "--relocate-data")) relocate_data_v = 1;
            else if (!strcmp(argv[i], "--dump-buffers")) dump_buffers = 1;
            else if (!strcmp(argv[i], "--dump") && i + 1 < argc) dump_dir = [NSString stringWithUTF8String:argv[++i]];
            else if (!strcmp(argv[i], "--gfx10-oracle")) oracle = 1;
            else { fprintf(stderr, "dcap-replay: unknown argument %s\n", argv[i]); return 1; }
        }
        if (oracle) {
            printf("{\"mode\":\"gfx10-oracle\",\"result\":\"UNSUPPORTED\",\"why\":\"a bundle holds the Metal-side state (converted program, "
                   "Metal addresses); an RDNA2 interpreter needs the console program, its user SGPRs and memory at console addresses. "
                   "Needs a title-address map of every captured buffer (the page table's wrap title addresses) and the console code "
                   "object of the program; not captured yet\"}\n");
            return 3;
        }
        if (n < 1) n = 1;
        keep_unmapped = getenv("DCAP_TEST_KEEP_UNMAPPED") != NULL;
        skip_program = getenv("DCAP_TEST_NO_PROGRAM") != NULL;
        NSString *source = check_programs(variants);
        m4_open();
        load();
        NSMutableDictionary *rep = [@{ @"bundle": bundle, @"device": dev.name, @"label": M[@"label"] ?: @"", @"fnv": M[@"fnv"] ?: @"",
                                       @"relocated_words": @(relocated), @"heap_f0_not_relocated": @(unrelocated_heap),
                                       @"capture_unmapped": M[@"unmapped"] ?: @{},
                                       @"unmapped": @{ @"heap_f0": @(stale_f0), @"heap_f1": @(stale_f1), @"root": @(stale_root), @"examples": stale_ex,
                                                         @"read_as": keep_unmapped ? @"kept" : stale_f0 + stale_f1 + stale_root ? @"zeros" : @"none" } } mutableCopy];
        id<MTLComputePipelineState> ref = reference();
        NSMutableArray<id<MTLComputePipelineState>> *cands = [NSMutableArray new];
        if (early_entry && variants.count && !variants[0][@"entry"]) variants[0][@"entry"] = early_entry;
        for (NSDictionary *v in variants) {
            [cands addObject:[v[@"lib"] boolValue] ? pipeline_from_lib(v[@"path"], v[@"entry"])
                                                   : pipeline_from(v[@"path"], v[@"entry"], 0)];
            candidate_samplers(cands.lastObject, v[@"dxil"], [v[@"path"] lastPathComponent]);
        }
        rep[@"source"] = source;
        if (sibling_ok) rep[@"sibling"] = @YES;
        if (static_rep.count) rep[@"static_samplers"] = static_rep;
        if (incomplete_rep) rep[@"incomplete"] = incomplete_rep;
        int rc = 0, eq;
        // 1. reference vs captured outputs.
        run(ref);
        snap r1 = take();
        if (dump_dir) {
            [[NSFileManager defaultManager] createDirectoryAtPath:dump_dir withIntermediateDirectories:YES attributes:nil error:nil];
            for (NSArray *t in r1.tex) {
                NSDictionary *sub = t[1]; NSData *bef = file(sub[@"before"]);
                NSString *name = [NSString stringWithFormat:@"tex-%@-l%@-s%@-p%@.ref", t[0], sub[@"level"], sub[@"slice"], sub[@"plane"]];
                if ((bef && [bef isEqualToData:t[2]]) || !dump_wants(name)) continue;
                [t[2] writeToFile:[dump_dir stringByAppendingPathComponent:name] atomically:NO];
            }
            if (dump_buffers) for (long i = 0; i < nB; i++) {
                NSString *name = [NSString stringWithFormat:@"buf-%03ld.ref", i];
                if (![M[@"buffers"][(NSUInteger)i][@"after"] isKindOfClass:[NSString class]] || !dump_wants(name)) continue;
                [[NSData dataWithBytesNoCopy:r1.buf[i] length:B[i].len freeWhenDone:NO] writeToFile:[dump_dir stringByAppendingPathComponent:name] atomically:NO];
            }
        }
        rep[@"match"] = compare(r1, NULL, &eq);
        // A live capture whose after state holds foreign changes is judged on the dispatch's own writes.
        int wok = 0;
        rep[@"writes"] = writes_report(r1, &wok);
        if (!eq && !wok) rc = 2;
        // Determinism: the reference again on restored inputs.
        reset(); run(ref);
        snap r2 = take();
        int det; rep[@"deterministic"] = @([compare(r2, &r1, &det)[@"equal"] boolValue]);
        drop(r2);
        // 2. each candidate vs reference.
        NSMutableArray *judged = [NSMutableArray new];
        for (NSUInteger k = 0; k < cands.count; k++) {
            reset(); run(cands[k]);
            snap c = take();
            int ceq;
            NSMutableDictionary *r = [compare(c, &r1, &ceq) mutableCopy];
            if (!ceq) rc = 2;
            r[@"differs_fnv"] = ceq ? @"" : differs_fnv(c, r1);
            if (dump_dir) for (NSUInteger q = 0; q < c.tex.count; q++) {   // what differs from the captured program's
                NSArray *t = c.tex[q]; NSDictionary *sub = t[1];
                if ([t[2] isEqual:r1.tex[q][2]]) continue;
                NSString *name = [NSString stringWithFormat:@"tex-%@-l%@-s%@-p%@.cand%lu", t[0], sub[@"level"], sub[@"slice"], sub[@"plane"], (unsigned long)k + 1];
                if (dump_wants(name)) [t[2] writeToFile:[dump_dir stringByAppendingPathComponent:name] atomically:NO];
            }
            drop(c);
            if (k == 0) rep[@"candidate"] = [r copy];
            r[@"file"] = [variants[k][@"path"] lastPathComponent];
            [judged addObject:r];
        }
        if (cands.count > 1) rep[@"candidates"] = judged;
        drop(r1);
        // 3. timing. Names: reference, candidate, candidate2, ...
        if (timing) {
            if (repeat > 1 && groups.count > 1) die("%s", @"--repeat needs a bundle of one dispatch");
            times = repeat;
            rep[@"repeat"] = @(repeat);
            NSMutableArray<NSString *> *names = [NSMutableArray arrayWithObject:@"reference"];
            NSMutableArray<id<MTLComputePipelineState>> *ps = [NSMutableArray arrayWithObject:ref];
            for (NSUInteger k = 0; k < cands.count; k++) {
                [names addObject:k ? [NSString stringWithFormat:@"candidate%lu", (unsigned long)(k + 1)] : @"candidate"];
                [ps addObject:cands[k]];
            }
            int mixed = interleave || cands.count > 1;
            NSMutableArray<NSMutableArray<NSNumber *> *> *us = [NSMutableArray new];
            for (NSUInteger w = 0; w < ps.count; w++) [us addObject:[NSMutableArray new]];
            NSMutableArray<NSString *> *order = [NSMutableArray new];   // the timed runs as they happened
            // One block per variant, or all variants in turn; two warm-up rounds either way.
            NSUInteger blocks = mixed ? 1 : ps.count;
            // --steady: the inputs are put back once and not before every run (--repeat already runs copies over each other's output), so no uploads
            // and no pauses lie between the runs, and each starts behind a filler of about that many ms, the same work for all.
            NSMutableArray<NSNumber *> *fills = [NSMutableArray new];
            if (steady > 0) { m4_fill_open(); reset(); m4_steady = steady; m4_fill_size(); }
            for (NSUInteger bl = 0; bl < blocks; bl++)
                for (int k = 0; k < n + 2; k++)
                    for (NSUInteger w = mixed ? 0 : bl; w < (mixed ? ps.count : bl + 1); w++) {
                        if (!(steady > 0)) reset();
                        double t = run(ps[w]);
                        if (k < 2) continue;
                        if (steady > 0) [fills addObject:@(m4_fill_us)];
                        [us[w] addObject:@(t)];
                        [order addObject:names[w]];
                    }
            m4_steady = 0;
            // ratios first: median() sorts its argument, which would break the pairing by round
            NSMutableArray<NSNumber *> *ratio = [NSMutableArray new];
            for (NSUInteger w = 0; w < ps.count; w++) {
                NSMutableArray<NSNumber *> *per = [NSMutableArray new];
                for (NSUInteger k = 0; k < us[w].count; k++)
                    [per addObject:@(us[0][k].doubleValue > 0 ? us[w][k].doubleValue / us[0][k].doubleValue : 0)];
                [ratio addObject:@(median(per, 0.5))];
            }
            NSMutableDictionary *tm = [NSMutableDictionary new];
            for (NSUInteger w = 0; w < ps.count; w++) {
                NSMutableArray *v = [us[w] mutableCopy];
                NSMutableDictionary *row = [@{ @"n": @(n), @"median_us": @(median(v, 0.5)), @"p10_us": @(median(v, 0.1)), @"p90_us": @(median(v, 0.9)), @"us": us[w] } mutableCopy];
                if (mixed && w) row[@"ratio_to_reference"] = ratio[w];
                tm[names[w]] = row;
            }
            rep[@"time"] = tm;
            if (steady > 0) rep[@"steady"] = @{ @"asked_ms": @(steady), @"filler_groups": @(m4_fill_groups), @"filler_p10_us": @(median(fills, 0.1)), @"filler_median_us": @(median(fills, 0.5)), @"filler_p90_us": @(median(fills, 0.9)) };
            if (mixed) rep[@"time_order"] = [order subarrayWithRange:NSMakeRange(0, MIN(order.count, 2 * ps.count))];
        }
        rep[@"queue"] = @{ @"api": @"MTL4", @"class": NSStringFromClass([(id)queue class]), @"commits": @(m4_commits), @"feedback": @(m4_feedbacks) };
        m4_proof(stderr);
        m4_ran_through();
        rep[@"gpu_restarts"] = @0;
        rep[@"result"] = rc == 0 ? (cands.count ? @"EQUAL" : eq ? @"MATCH" : @"MATCH-WRITES") : @"MISMATCH";
        NSData *out = [NSJSONSerialization dataWithJSONObject:rep options:NSJSONWritingPrettyPrinted | NSJSONWritingSortedKeys error:nil];
        fwrite(out.bytes, 1, out.length, stdout); printf("\n");
        if (json) [out writeToFile:json atomically:YES];
        return rc;
    }
}
