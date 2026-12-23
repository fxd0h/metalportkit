// dcap.h - capture ONE compute dispatch of a Metal Shader Converter (MSC) style backend into a self-contained bundle:
// everything the dispatch can read (the bound resource heap, sampler heap and top-level argument buffer, every buffer
// their entries or root pointers name, every texture a heap entry names, with all its levels and slices, the samplers),
// copied on the GPU timeline right BEFORE the dispatch, and the same buffers and writable textures right AFTER it.
// The replayer (dcap-replay.m) loads a bundle, runs the pipeline again and compares with the captured outputs.
// Header only (this file and static-samplers.h), Objective-C with ARC. Generic: no project names, paths or hashes; the caller passes them.
//
// Binding model assumed (MSC default): buffer 0 = resource heap (24-byte entries {gpu address, texture resource id,
// metadata}), buffer 1 = sampler heap (entries {sampler resource id, 0, lod bias}), buffer 2 = top-level argument buffer
// (root constants, root descriptor GPU addresses, descriptor table GPU addresses). Bundle format: README.md.
//
// Use (caller = the encoder of a command stream):
//   dcap_init(spec, out_dir, cap_mb)            once, before resources are made; spec grammar: README.md
//   dcap_note_object(obj)                      for every buffer/texture handed out (only when dcap_armed_v)
//   dcap_note_sampler(rid, fields[13])         for every sampler state (only when dcap_armed_v)
//   dcap_note_source(handle, id)  the source program of the pipeline (goes into the manifest; a replay checks candidates by it)
//   dcap_note_pipeline(handle, dxil, len, ir)  for every compute pipeline (only when dcap_armed_v)
//   dcap_note_static_samplers(handle, offset, count)   where the program's table of static samplers is named in the top-level
//                                              arguments; not needed when `ir` is a converter's file (its reflection says it)
//   dcap_forget(handle)                        when a pipeline handle is released
//   dcap_present()                             once per presented frame
//   DcapJob *j = dcap_match(pipeline handle)   per dispatch, only when dcap_armed_v; nil = not this one
//   with no encoder open: dcap_before4(j, ...), encode the dispatch in its own encoder, end it, dcap_after4(j, ...)
// Metal 4 only (MTL4CommandBuffer, argument tables, residency sets). dcap_before / dcap_after, the Metal 3 calls,
// capture nothing: they print that the dispatch is not captured and write failed.txt.
// Off cost: the caller tests one int (dcap_armed_v) per dispatch.
#pragma once
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <ctype.h>
#include <os/lock.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "static-samplers.h"

#define DCAP_MAX_GROUPS 16
#define DCAP_MAX_TOKENS 512
#define DCAP_STAGE_CHUNK (1ull << 30)   // staging buffers are at most 1 GiB each
#define DCAP_ZERO_CHUNK 65536           // before-files: 64 KiB chunks, all-zero chunks left out
#define DCAP_PAGE 4096                  // after-files: 4 KiB pages that changed

struct dcap_group {
    char label[64];
    char tok[DCAP_MAX_TOKENS][17];
    int ntok;
    _Atomic long nth;
    long frame;
    _Atomic long seen;
    _Atomic int empty_retries;   // indirect captures found empty and re-armed
};
static struct dcap_group dcap_groups[DCAP_MAX_GROUPS];
static int dcap_ngroups;
static int dcap_armed_v;                // 0 off; the only thing the hot path reads
static char dcap_dir[1024];
static long long dcap_cap_bytes;
static _Atomic long dcap_frame_v;
static _Atomic int dcap_pending, dcap_written;
static os_unfair_lock dcap_lock = OS_UNFAIR_LOCK_INIT;
static NSMutableDictionary<NSNumber *, NSString *> *dcap_sources;     // pipeline handle -> the backend's name of the program it was made from
static NSMutableDictionary<NSNumber *, NSDictionary *> *dcap_pipes;   // pipeline handle -> {group, fnv, dxil, ir}
static NSMapTable<NSNumber *, id<MTLTexture>> *dcap_textures;          // resource id -> texture (weak)
static NSMapTable<NSNumber *, id<MTLBuffer>> *dcap_buffers;            // gpu address -> buffer (weak)
static NSMutableDictionary<NSNumber *, NSArray<NSNumber *> *> *dcap_samplers; // resource id -> descriptor fields
static dispatch_queue_t dcap_q;

static int dcap_hexval(char c) { return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1; }

// A process that exits (exit(), return from main) while a bundle is still being written would leave it without
// manifest.json. At exit, wait for pending bundles: DCAP_EXIT_WAIT_S seconds at most (default 900; 0 = do not wait).
static void dcap_exit_wait(void)
{
    const char *w = getenv("DCAP_EXIT_WAIT_S");
    long max_s = w && *w ? strtol(w, NULL, 10) : 900;
    int n = atomic_load(&dcap_pending);
    if (n <= 0 || max_s <= 0) return;
    fprintf(stderr, "dcap: exit waits for %d bundle(s) being written (at most %ld s)\n", n, max_s);
    for (long ms = 0; atomic_load(&dcap_pending) > 0 && ms < max_s * 1000; ms += 50) usleep(50000);
    n = atomic_load(&dcap_pending);
    fprintf(stderr, n ? "dcap: exit: %d bundle(s) still unwritten after the wait\n" : "dcap: exit: all bundles written\n", n);
}

// spec: group[;group...]; group = [label=]hex[,hex...]:n[@frame]; hex = a prefix of the 16-digit FNV-1a of the
// pipeline's DXIL. n counts dispatches (1-based) of any pipeline of the group from present number `frame` on.
// Returns the number of groups armed (0 = off; a malformed group is reported and skipped).
static int dcap_init(const char *spec, const char *dir, long long cap_mb)
{
    if (!spec || !*spec) return 0;
    char buf[16384];
    snprintf(buf, sizeof buf, "%s", spec);
    char *save = NULL;
    for (char *g = strtok_r(buf, ";", &save); g && dcap_ngroups < DCAP_MAX_GROUPS; g = strtok_r(NULL, ";", &save)) {
        struct dcap_group *G = &dcap_groups[dcap_ngroups];
        memset(G, 0, sizeof *G);
        char *eq = strchr(g, '='), *colon = strrchr(g, ':');
        if (!colon) { fprintf(stderr, "dcap: group '%s' has no ':n', skipped\n", g); continue; }
        *colon = 0;
        atomic_store(&G->nth, strtol(colon + 1, NULL, 10));
        char *at = strchr(colon + 1, '@');
        G->frame = at ? strtol(at + 1, NULL, 10) : 0;
        char *toks = g;
        if (eq && eq < colon) { *eq = 0; snprintf(G->label, sizeof G->label, "%s", g); toks = eq + 1; }
        char *s2 = NULL;
        for (char *t = strtok_r(toks, ",", &s2); t && G->ntok < DCAP_MAX_TOKENS; t = strtok_r(NULL, ",", &s2)) {
            size_t n = strlen(t), ok = n > 0 && n <= 16;
            for (size_t i = 0; ok && i < n; i++) ok = dcap_hexval(t[i]) >= 0;
            if (!ok) { fprintf(stderr, "dcap: token '%s' is not 1-16 hex digits, skipped\n", t); continue; }
            for (size_t i = 0; i < n; i++) G->tok[G->ntok][i] = (char)tolower((unsigned char)t[i]);
            G->ntok++;
        }
        if (!G->ntok || G->nth < 1) { fprintf(stderr, "dcap: group without tokens or n < 1, skipped\n"); continue; }
        if (!G->label[0]) snprintf(G->label, sizeof G->label, "%s", G->tok[0]);
        fprintf(stderr, "dcap: armed group %d label=%s tokens=%d nth=%ld from present %ld\n", dcap_ngroups, G->label, G->ntok, atomic_load(&G->nth), G->frame);
        dcap_ngroups++;
    }
    if (!dcap_ngroups) return 0;
    snprintf(dcap_dir, sizeof dcap_dir, "%s", dir && *dir ? dir : ".");
    dcap_cap_bytes = (cap_mb > 0 ? cap_mb : 24576) << 20;
    dcap_pipes = [NSMutableDictionary new]; dcap_sources = [NSMutableDictionary new];
    dcap_textures = [NSMapTable strongToWeakObjectsMapTable];
    dcap_buffers = [NSMapTable strongToWeakObjectsMapTable];
    dcap_samplers = [NSMutableDictionary new];
    dcap_q = dispatch_queue_create("dcap.write", DISPATCH_QUEUE_SERIAL);
    dcap_armed_v = 1;
    atexit(dcap_exit_wait);
    fprintf(stderr, "dcap: %d group(s) armed, bundles under %s, staging cap %lld MiB\n", dcap_ngroups, dcap_dir, dcap_cap_bytes >> 20);
    return dcap_ngroups;
}

static void dcap_present(void) { if (dcap_armed_v) atomic_fetch_add_explicit(&dcap_frame_v, 1, memory_order_relaxed); }

static void dcap_note_object(id object)
{
    if (!dcap_armed_v || !object) return;
    if ([object conformsToProtocol:@protocol(MTLTexture)]) {
        id<MTLTexture> t = object;
        os_unfair_lock_lock(&dcap_lock);
        [dcap_textures setObject:t forKey:@(t.gpuResourceID._impl)];
        os_unfair_lock_unlock(&dcap_lock);
    } else if ([object conformsToProtocol:@protocol(MTLBuffer)]) {
        id<MTLBuffer> b = object;
        os_unfair_lock_lock(&dcap_lock);
        [dcap_buffers setObject:b forKey:@(b.gpuAddress)];
        os_unfair_lock_unlock(&dcap_lock);
    }
}

// fields: min, mag, mip filter, s/t/r address modes, compare, reduction, max anisotropy, lod min bits, lod max bits,
// border colour, normalized coordinates (MTLSamplerDescriptor values; lod as float bits).
static void dcap_note_sampler(uint64_t rid, const uint64_t fields[13])
{
    if (!dcap_armed_v) return;
    NSMutableArray *a = [NSMutableArray arrayWithCapacity:13];
    for (int i = 0; i < 13; i++) [a addObject:@(fields[i])];
    os_unfair_lock_lock(&dcap_lock);
    dcap_samplers[@(rid)] = a;
    os_unfair_lock_unlock(&dcap_lock);
}

static uint64_t dcap_fnv(const void *p, size_t n)
{
    uint64_t h = 1469598103934665603ull;
    for (size_t i = 0; i < n; i++) h = (h ^ ((const uint8_t *)p)[i]) * 1099511628211ull;
    return h;
}

// The group a pipeline of this DXIL belongs to, or -1. `fnv_out` gets the hash.
static int dcap_group_of(const void *dxil, size_t len, uint64_t *fnv_out)
{
    uint64_t h = dcap_fnv(dxil, len);
    if (fnv_out) *fnv_out = h;
    char hex[17];
    snprintf(hex, sizeof hex, "%016llx", (unsigned long long)h);
    for (int g = 0; g < dcap_ngroups; g++)
        for (int t = 0; t < dcap_groups[g].ntok; t++)
            if (!strncmp(hex, dcap_groups[g].tok[t], strlen(dcap_groups[g].tok[t]))) return g;
    return -1;
}

// ir: a file with the converted program (VMIR: magic, entry length, json length, metallib length, then the three), or
// an MSL source file (".metal": the replayer compiles it; `entry` names the function). Either may be nil.
static void dcap_note_pipeline_ex(uint64_t handle, const void *dxil, size_t len, NSString *ir, NSString *entry)
{
    if (!dcap_armed_v || !handle) return;
    uint64_t fnv = 0;
    int g = dxil && len ? dcap_group_of(dxil, len, &fnv) : -1;
    if (g < 0) return;
    NSDictionary *d = @{ @"group": @(g), @"fnv": [NSString stringWithFormat:@"%016llx", (unsigned long long)fnv],
                         @"dxil": [NSData dataWithBytes:dxil length:len], @"ir": ir ?: @"", @"entry": entry ?: @"" };
    os_unfair_lock_lock(&dcap_lock);
    dcap_pipes[@(handle)] = d;
    os_unfair_lock_unlock(&dcap_lock);
}

// For a program that has no DXIL (tests, other front ends): `key` stands for the DXIL in the group match.
// Which program of the source a pipeline was made from (a hash of the program's own bytes, say). The hash of the converted code changes with every version
// of the translator, and a label can name a whole family; this is what a replay holds a candidate against.
static void dcap_note_source(uint64_t handle, const char *source)
{
    if (!dcap_armed_v || !handle || !source || !*source) return;
    NSString *s = [NSString stringWithUTF8String:source];
    os_unfair_lock_lock(&dcap_lock);
    dcap_sources[@(handle)] = s;
    os_unfair_lock_unlock(&dcap_lock);
}
static void dcap_note_pipeline(uint64_t handle, const void *dxil, size_t len, NSString *ir)
{
    dcap_note_pipeline_ex(handle, dxil, len, ir, nil);
}

static NSMutableDictionary<NSNumber *, NSArray<NSNumber *> *> *dcap_statics;   // pipeline handle -> offset, count
static void dcap_note_static_samplers(uint64_t handle, long offset, long count)
{
    if (!dcap_armed_v || !handle || count <= 0) return;
    os_unfair_lock_lock(&dcap_lock);
    if (!dcap_statics) dcap_statics = [NSMutableDictionary new];
    dcap_statics[@(handle)] = @[@(offset), @(count)];
    os_unfair_lock_unlock(&dcap_lock);
}

static void dcap_forget(uint64_t handle)
{
    if (!dcap_armed_v) return;
    os_unfair_lock_lock(&dcap_lock);
    [dcap_pipes removeObjectForKey:@(handle)]; [dcap_sources removeObjectForKey:@(handle)];
    os_unfair_lock_unlock(&dcap_lock);
}

// ---- formats: texel block size of a pixel format (0: not copied) ----
// Returns bytes per block; *bw, *bh block size; *planes 2 for depth32float_stencil8 (plane 0 depth 4 B, plane 1 stencil 1 B).
static int dcap_block(MTLPixelFormat f, int *bw, int *bh, int *planes)
{
    *bw = *bh = 1; *planes = 1;
    unsigned v = (unsigned)f;
    if (v == 260) { *planes = 2; return 4; }               // Depth32Float_Stencil8
    if (v == 261) return 1;                                // X32_Stencil8 (stencil plane)
    if (v == 1 || (v >= 10 && v <= 14) || v == 253) return 1;
    if ((v >= 20 && v <= 25) || (v >= 30 && v <= 34) || (v >= 40 && v <= 43) || v == 250) return 2;
    if ((v >= 53 && v <= 55) || (v >= 60 && v <= 65) || (v >= 70 && v <= 75) || v == 80 || v == 81 || (v >= 90 && v <= 94) || v == 252) return 4;
    if ((v >= 103 && v <= 105) || (v >= 110 && v <= 115)) return 8;
    if (v >= 123 && v <= 125) return 16;
    if (v == 130 || v == 131 || v == 140 || v == 141) { *bw = *bh = 4; return 8; }                 // BC1, BC4
    if ((v >= 132 && v <= 135) || v == 142 || v == 143 || (v >= 150 && v <= 153)) { *bw = *bh = 4; return 16; } // BC2/3/5/6H/7
    return 0;
}

static NSUInteger dcap_slices(id<MTLTexture> t)
{
    switch (t.textureType) {
    case MTLTextureTypeCube: return 6;
    case MTLTextureTypeCubeArray: return 6 * t.arrayLength;
    case MTLTextureType3D: return 1;
    default: return t.arrayLength ? t.arrayLength : 1;
    }
}

// ---- one capture ----
@interface DcapBuf : NSObject
@property(strong) id<MTLBuffer> buffer;
@property uint64_t gpu, length;
@property(strong) NSString *role;
@property(strong) NSMutableArray<id<MTLBuffer>> *before, *after;
@end
@implementation DcapBuf
@end

@interface DcapSub : NSObject
@property NSUInteger level, slice, plane, w, h, d, bpr, bpi;
@property(strong) id<MTLBuffer> before, after;
@end
@implementation DcapSub
@end

@interface DcapTex : NSObject
@property(strong) id<MTLTexture> texture;
@property NSInteger parent, buffer_index;   // -1 none
@property BOOL writable;
@property(strong) NSString *skip;
@property(strong) NSMutableArray<DcapSub *> *subs;
@end
@implementation DcapTex
@end

@interface DcapJob : NSObject
@property int group;
@property long nth, frame;
@property(strong) NSString *label, *fnv, *ir, *entry, *failed;
@property(strong) NSData *dxil, *tlab;
@property uint64_t pipeline;
@property uint32_t gx, gy, gz, tx, ty, tz;
@property BOOL indirect;
@property uint64_t ind_stride, ind_records;
@property(strong) id<MTLBuffer> ind_stage;
@property(strong) NSMutableArray<DcapBuf *> *bufs;
@property(strong) NSMutableArray<DcapTex *> *texs;
@property(strong) NSMutableDictionary *samplers, *unmapped;
@property NSInteger heap_index, sampler_index, static_at, static_n;
@property uint64_t stage_bytes;
@property double t0;
@property(strong) id staging;              // Metal 4: the residency set of the copies
@end
@implementation DcapJob
@end

static double dcap_now(void) { return [NSProcessInfo processInfo].systemUptime; }

static DcapJob *dcap_match(uint64_t pipeline)
{
    if (!dcap_armed_v) return nil;
    os_unfair_lock_lock(&dcap_lock);
    NSDictionary *d = dcap_pipes[@(pipeline)];
    os_unfair_lock_unlock(&dcap_lock);
    if (!d) return nil;
    int g = [d[@"group"] intValue];
    struct dcap_group *G = &dcap_groups[g];
    if (atomic_load_explicit(&dcap_frame_v, memory_order_relaxed) < G->frame) return nil;
    long n = atomic_fetch_add(&G->seen, 1) + 1;
    if (n != atomic_load(&G->nth)) return nil;
    DcapJob *j = [DcapJob new];
    j.group = g; j.nth = n; j.frame = atomic_load(&dcap_frame_v);
    j.label = [NSString stringWithUTF8String:G->label];
    j.fnv = d[@"fnv"]; j.dxil = d[@"dxil"]; j.ir = d[@"ir"]; j.entry = d[@"entry"];
    j.pipeline = pipeline;
    j.heap_index = j.sampler_index = j.static_at = -1;
    os_unfair_lock_lock(&dcap_lock);
    NSArray<NSNumber *> *st = dcap_statics[@(pipeline)];
    os_unfair_lock_unlock(&dcap_lock);
    long sa = -1, sn = 0;
    if (st) { sa = st[0].longValue; sn = st[1].longValue; }
    else if (j.ir.length && ![j.ir hasSuffix:@".metal"]) dcap_static_layout([NSData dataWithContentsOfFile:j.ir], &sa, &sn);
    j.static_at = sa; j.static_n = sn;
    j.t0 = dcap_now();
    atomic_fetch_add(&dcap_pending, 1);
    fprintf(stderr, "dcap: capturing %s dispatch %ld (pipeline fnv %s) at present %ld\n", G->label, n, j.fnv.UTF8String, j.frame);
    return j;
}

// Buffers of the universe sorted by address, for lookups.
struct dcap_range { uint64_t gpu, len; __unsafe_unretained id<MTLBuffer> b; };
static int dcap_range_cmp(const void *a, const void *b)
{
    uint64_t x = ((const struct dcap_range *)a)->gpu, y = ((const struct dcap_range *)b)->gpu;
    return x < y ? -1 : x > y;
}
static long dcap_find(const struct dcap_range *r, long n, uint64_t a)
{
    long lo = 0, hi = n - 1, best = -1;
    while (lo <= hi) {
        long mid = (lo + hi) / 2;
        if (r[mid].gpu <= a) { best = mid; lo = mid + 1; } else hi = mid - 1;
    }
    // Several buffers can start at or below `a` (spans over wraps): take the latest start that still covers it.
    for (long i = best; i >= 0 && i > best - 8; i--)
        if (a >= r[i].gpu && a < r[i].gpu + r[i].len) return i;
    return -1;
}

static NSInteger dcap_add_buf(DcapJob *j, NSMutableDictionary *index, id<MTLBuffer> b, NSString *role)
{
    NSNumber *k = @((uint64_t)(uintptr_t)(__bridge void *)b);
    NSNumber *have = index[k];
    if (have) return have.integerValue;
    DcapBuf *x = [DcapBuf new];
    x.buffer = b; x.gpu = b.gpuAddress; x.length = b.length; x.role = role;
    [j.bufs addObject:x];
    index[k] = @(j.bufs.count - 1);
    return (NSInteger)j.bufs.count - 1;
}

static NSInteger dcap_add_tex(DcapJob *j, NSMutableDictionary *index, NSMutableDictionary *bindex, id<MTLTexture> t)
{
    NSNumber *k = @(t.gpuResourceID._impl);
    NSNumber *have = index[k];
    if (have) return have.integerValue;
    DcapTex *x = [DcapTex new];
    x.texture = t; x.parent = -1; x.buffer_index = -1;
    x.writable = (t.usage & MTLTextureUsageShaderWrite) != 0;
    x.subs = [NSMutableArray new];
    [j.texs addObject:x];
    NSInteger me = (NSInteger)j.texs.count - 1;
    index[k] = @(me);
    if (t.parentTexture) {
        x.parent = dcap_add_tex(j, index, bindex, t.parentTexture);
        if (x.writable) j.texs[x.parent].writable = YES;
    } else if (t.buffer) {
        x.buffer_index = dcap_add_buf(j, bindex, t.buffer, @"texture-backing");
    }
    return me;
}

static id<MTLBuffer> dcap_stage(id<MTLDevice> dev, uint64_t n) { return [dev newBufferWithLength:n ? n : 16 options:MTLResourceStorageModeShared]; }

// Gathers what the dispatch can read. groups: NULL for an indirect dispatch (records of ind_stride bytes,
// MTLDispatchThreadgroupsIndirectArguments first). universe: allocations to look addresses up in (the residency
// sets'), in addition to the buffers dcap_note_object saw.
static void dcap_collect(DcapJob *j, id<MTLBuffer> heap, id<MTLBuffer> samplers, const void *tlab, size_t tlab_len,
                         const uint32_t *groups, const uint32_t threads[3], uint64_t ind_stride, uint64_t ind_records,
                         NSArray<id<MTLAllocation>> *universe)
{
    j.bufs = [NSMutableArray new];
    j.texs = [NSMutableArray new];
    j.samplers = [NSMutableDictionary new];
    j.tlab = tlab && tlab_len ? [NSData dataWithBytes:tlab length:tlab_len] : [NSData data];
    j.tx = threads[0]; j.ty = threads[1]; j.tz = threads[2];
    if (groups) { j.gx = groups[0]; j.gy = groups[1]; j.gz = groups[2]; }
    j.indirect = groups == NULL;
    j.ind_stride = ind_stride; j.ind_records = ind_records;

    // The address universe.
    NSMutableArray<id<MTLBuffer>> *all = [NSMutableArray new];
    for (id a in universe) if ([a conformsToProtocol:@protocol(MTLBuffer)]) [all addObject:a];
    os_unfair_lock_lock(&dcap_lock);
    for (id<MTLBuffer> b in dcap_buffers.objectEnumerator) if (b) [all addObject:b];
    NSDictionary *smp_known = [dcap_samplers copy];
    NSMapTable *tex_known = [dcap_textures copy];
    os_unfair_lock_unlock(&dcap_lock);
    if (heap) [all addObject:heap];
    if (samplers) [all addObject:samplers];
    long nr = (long)all.count;
    struct dcap_range *r = calloc((size_t)nr + 1, sizeof *r);
    for (long i = 0; i < nr; i++) { r[i].gpu = all[i].gpuAddress; r[i].len = all[i].length; r[i].b = all[i]; }
    qsort(r, (size_t)nr, sizeof *r, dcap_range_cmp);

    NSMutableDictionary *bindex = [NSMutableDictionary new], *tindex = [NSMutableDictionary new];
    long un_f0 = 0, un_f1 = 0;
    NSMutableArray *un_ex = [NSMutableArray new];
    if (heap) j.heap_index = dcap_add_buf(j, bindex, heap, @"resource-heap");
    if (samplers) j.sampler_index = dcap_add_buf(j, bindex, samplers, @"sampler-heap");
    // Root pointers: every 8-byte word of the argument buffer that falls in a buffer.
    for (size_t o = 0; o + 8 <= tlab_len; o += 8) {
        uint64_t v; memcpy(&v, (const uint8_t *)tlab + o, 8);
        long i = v ? dcap_find(r, nr, v) : -1;
        if (i >= 0) { dcap_add_buf(j, bindex, r[i].b, @"root"); }
    }
    // Resource heap entries: f0 buffer address, f1 texture (or texture buffer) id.
    if (heap) {
        const uint64_t *e = heap.contents;
        uint64_t n = heap.length / 24;
        for (uint64_t k = 0; e && k < n; k++) {
            uint64_t f0 = e[3 * k], f1 = e[3 * k + 1];
            if (f0) {
                long i = dcap_find(r, nr, f0);
                if (i >= 0) dcap_add_buf(j, bindex, r[i].b, @"heap");
                else if (smp_known[@(f0)]) j.samplers[@(f0)] = smp_known[@(f0)];
                else { un_f0++; if (un_ex.count < 8) [un_ex addObject:[NSString stringWithFormat:@"heap[%llu].f0=0x%llx", k, f0]]; }
            }
            if (f1) {
                id<MTLTexture> t = [tex_known objectForKey:@(f1)];
                if (t) dcap_add_tex(j, tindex, bindex, t);
                else { un_f1++; if (un_ex.count < 8) [un_ex addObject:[NSString stringWithFormat:@"heap[%llu].f1=0x%llx", k, f1]]; }
            }
        }
    }
    // DCAP_FOLLOW_DATA=<depth> (default 0): buffers named only by pointers stored INSIDE captured buffers' data (a
    // translator's page table, records holding addresses) are captured too: every 8-byte aligned word of a CPU-visible
    // captured buffer that falls in a known buffer adds it (role "data"), `depth` rounds deep. Done on the CPU at encode.
    long data_bufs = 0;
    {
        const char *fd = getenv("DCAP_FOLLOW_DATA");
        int depth = fd && *fd ? atoi(fd) : 0;
        uint64_t lo = nr ? r[0].gpu : 0, hi = 0;
        for (long i = 0; i < nr; i++) if (r[i].gpu + r[i].len > hi) hi = r[i].gpu + r[i].len;
        NSUInteger from = 0;
        for (int d = 0; d < depth; d++) {
            NSUInteger to = j.bufs.count;
            for (NSUInteger q = from; q < to; q++) {
                id<MTLBuffer> b = j.bufs[q].buffer;
                if ((long)q == j.heap_index || (long)q == j.sampler_index || b.storageMode == MTLStorageModePrivate) continue;
                const uint64_t *w = b.contents;
                for (NSUInteger k = 0; w && k < b.length / 8; k++) {
                    uint64_t v = w[k];
                    if (v < lo || v >= hi) continue;
                    long i = dcap_find(r, nr, v);
                    if (i < 0) continue;
                    NSUInteger before = j.bufs.count;
                    dcap_add_buf(j, bindex, r[i].b, @"data");
                    if (j.bufs.count != before) data_bufs++;
                }
            }
            if (j.bufs.count == to) break;
            from = to;
        }
    }
    // Sampler heap entries: the sampler id.
    long un_s = 0;
    if (samplers) {
        const uint64_t *e = samplers.contents;
        uint64_t n = samplers.length / 24;
        for (uint64_t k = 0; e && k < n; k++) {
            for (int f = 0; f < 2; f++) {   // the sampler id in f0 (MSC runtime) or f1 (some backends)
                uint64_t v = e[3 * k + f];
                if (!v) continue;
                if (smp_known[@(v)]) j.samplers[@(v)] = smp_known[@(v)];
                else if (f == 0) un_s++;
            }
        }
    }
    // The static samplers: a table behind a root pointer, in no heap. A sampler that the caller never described is counted and named.
    long un_st = 0;
    if (j.static_at >= 0 && (size_t)j.static_at + 8 <= tlab_len) {
        uint64_t v; memcpy(&v, (const uint8_t *)tlab + j.static_at, 8);
        long i = v ? dcap_find(r, nr, v) : -1;
        const uint8_t *t = i >= 0 && r[i].b.storageMode != MTLStorageModePrivate ? (const uint8_t *)r[i].b.contents + (v - r[i].gpu) : NULL;
        if (!t || r[i].gpu + r[i].len - v < 24ull * (uint64_t)j.static_n) { un_st = j.static_n; [un_ex addObject:[NSString stringWithFormat:@"root+%ld=0x%llx (static samplers)", (long)j.static_at, v]]; }
        else for (long k = 0; k < j.static_n; k++) {
            uint64_t s; memcpy(&s, t + 24 * k, 8);
            if (smp_known[@(s)]) j.samplers[@(s)] = smp_known[@(s)];
            else { un_st++; [un_ex addObject:[NSString stringWithFormat:@"static sampler %ld=0x%llx", k, s]]; }
        }
        if (un_st) fprintf(stderr, "dcap: %s: %ld of %ld static samplers are not described: the replay will need the program's root signature\n", j.label.UTF8String, un_st, (long)j.static_n);
    }
    free(r);
    j.unmapped = [@{ @"static_samplers": @(un_st), @"heap_f0": @(un_f0), @"heap_f1": @(un_f1), @"sampler_heap": @(un_s), @"data_buffers": @(data_bufs),
                     @"examples": un_ex } mutableCopy];

    // Staging: sizes first, against the cap (before + after).
    uint64_t bytes = 0;
    for (DcapBuf *b in j.bufs) bytes += 2 * b.length;
    for (DcapTex *x in j.texs) {
        id<MTLTexture> t = x.texture;
        if (x.parent >= 0 || x.buffer_index >= 0) continue;       // a view or a buffer's texture: its owner holds the bytes
        int bw, bh, planes, bpb = dcap_block(t.pixelFormat, &bw, &bh, &planes);
        if (t.storageMode == MTLStorageModeMemoryless) x.skip = @"memoryless";
        else if (t.sampleCount > 1) x.skip = @"msaa";
        else if (!bpb) x.skip = [NSString stringWithFormat:@"format %lu", (unsigned long)t.pixelFormat];
        if (x.skip) continue;
        NSUInteger slices = dcap_slices(t);
        for (NSUInteger lv = 0; lv < t.mipmapLevelCount; lv++)
            for (NSUInteger sl = 0; sl < slices; sl++)
                for (int pl = 0; pl < planes; pl++) {
                    DcapSub *s = [DcapSub new];
                    s.level = lv; s.slice = sl; s.plane = (NSUInteger)pl;
                    s.w = MAX(1u, t.width >> lv); s.h = MAX(1u, t.height >> lv);
                    s.d = t.textureType == MTLTextureType3D ? MAX(1u, t.depth >> lv) : 1;
                    int b = planes == 2 ? (pl ? 1 : 4) : bpb;
                    s.bpr = (s.w + (NSUInteger)bw - 1) / (NSUInteger)bw * (NSUInteger)b;
                    s.bpi = s.bpr * ((s.h + (NSUInteger)bh - 1) / (NSUInteger)bh);
                    [x.subs addObject:s];
                    bytes += s.bpi * s.d * (x.writable ? 2 : 1);
                }
    }
    j.stage_bytes = bytes;
    if ((long long)bytes > dcap_cap_bytes) {
        j.failed = [NSString stringWithFormat:@"staging %llu MiB > cap %lld MiB (raise the cap)", bytes >> 20, dcap_cap_bytes >> 20];
        fprintf(stderr, "dcap: %s dispatch %ld NOT captured: %s\n", j.label.UTF8String, j.nth, j.failed.UTF8String);
    }
}

// `blit`: a Metal 4 compute encoder.
static void dcap_copy_before(DcapJob *j, id<MTLDevice> dev, id blit, id<MTLBuffer> ind_buf, uint64_t ind_off)
{
    for (DcapBuf *b in j.bufs) {
        b.before = [NSMutableArray new];
        for (uint64_t o = 0; o < b.length; o += DCAP_STAGE_CHUNK) {
            uint64_t n = MIN(DCAP_STAGE_CHUNK, b.length - o);
            id<MTLBuffer> s = dcap_stage(dev, n);
            if (!s) { j.failed = @"staging allocation failed"; break; }
            [blit copyFromBuffer:b.buffer sourceOffset:o toBuffer:s destinationOffset:0 size:n];
            [b.before addObject:s];
        }
    }
    for (DcapTex *x in j.texs)
        for (DcapSub *s in x.subs) {
            s.before = dcap_stage(dev, s.bpi * s.d);
            if (!s.before) { j.failed = @"staging allocation failed"; continue; }
            MTLBlitOption opt = x.texture.pixelFormat == MTLPixelFormatDepth32Float_Stencil8
                ? (s.plane ? MTLBlitOptionStencilFromDepthStencil : MTLBlitOptionDepthFromDepthStencil)
                : x.texture.pixelFormat == MTLPixelFormatX32_Stencil8 ? MTLBlitOptionStencilFromDepthStencil : MTLBlitOptionNone;
            [blit copyFromTexture:x.texture sourceSlice:s.slice sourceLevel:s.level sourceOrigin:MTLOriginMake(0, 0, 0)
                       sourceSize:MTLSizeMake(s.w, s.h, s.d) toBuffer:s.before destinationOffset:0
           destinationBytesPerRow:s.bpr destinationBytesPerImage:s.bpi options:opt];
        }
    if (j.indirect && ind_buf && j.ind_records) {
        uint64_t n = j.ind_stride * (j.ind_records - 1) + 12;
        j.ind_stage = dcap_stage(dev, n);
        [blit copyFromBuffer:ind_buf sourceOffset:ind_off toBuffer:j.ind_stage destinationOffset:0 size:n];
    }
}

// ---- writing ----
static int dcap_write_all(FILE *f, const void *p, size_t n) { return fwrite(p, 1, n, f) == n; }

// Sparse file: "DCB1", chunk size (u32), total length (u64), count (u64), count x {offset u64, length u64}, then data.
static int dcap_write_sparse(NSString *path, uint64_t length, uint32_t chunk, NSArray<NSValue *> *spans,
                             const uint8_t *(^at)(uint64_t off))
{
    FILE *f = fopen(path.fileSystemRepresentation, "wb");
    if (!f) return 0;
    uint64_t n = spans.count;
    int ok = dcap_write_all(f, "DCB1", 4) && dcap_write_all(f, &chunk, 4) && dcap_write_all(f, &length, 8) && dcap_write_all(f, &n, 8);
    for (NSValue *v in spans) { NSRange r = v.rangeValue; uint64_t o = r.location, l = r.length; ok = ok && dcap_write_all(f, &o, 8) && dcap_write_all(f, &l, 8); }
    for (NSValue *v in spans) { NSRange r = v.rangeValue; ok = ok && dcap_write_all(f, at(r.location), r.length); }
    return fclose(f) == 0 && ok;
}

static const uint8_t *dcap_byte_at(NSArray<id<MTLBuffer>> *parts, uint64_t off)
{
    return (const uint8_t *)parts[off / DCAP_STAGE_CHUNK].contents + off % DCAP_STAGE_CHUNK;
}

static int dcap_empty_retries(void)
{
    const char *e = getenv("DCAP_EMPTY_RETRIES");
    return e && *e ? (int)strtol(e, NULL, 10) : 64;
}
// True for an indirect job whose captured records all have a zero group count (and retries are on).
static int dcap_empty_indirect(DcapJob *j)
{
    if (!j.indirect || !j.ind_stage || !j.ind_records || dcap_empty_retries() <= 0) return 0;
    const uint8_t *p = j.ind_stage.contents;
    for (uint64_t k = 0; k < j.ind_records; k++) {
        uint32_t v[3]; memcpy(v, p + k * j.ind_stride, 12);
        if (v[0] && v[1] && v[2]) return 0;
    }
    return 1;
}

static void dcap_write(DcapJob *j, NSString *dir)
{
    NSFileManager *fm = [NSFileManager defaultManager];
    NSMutableDictionary *m = [NSMutableDictionary new];
    m[@"format"] = @"dcap"; m[@"version"] = @1;
    m[@"label"] = j.label; m[@"nth"] = @(j.nth); m[@"present"] = @(j.frame); m[@"fnv"] = j.fnv;
    NSMutableDictionary *pipe = [@{ @"handle": [NSString stringWithFormat:@"0x%llx", j.pipeline], @"entry": j.entry ?: @"" } mutableCopy];
    os_unfair_lock_lock(&dcap_lock);
    NSString *source = dcap_sources[@(j.pipeline)];
    os_unfair_lock_unlock(&dcap_lock);
    if (source) pipe[@"source"] = source;
    if (j.dxil.length) { [j.dxil writeToFile:[dir stringByAppendingPathComponent:@"pipeline.dxil"] atomically:NO]; pipe[@"dxil"] = @"pipeline.dxil"; }
    if (j.ir.length) {
        NSString *ext = [j.ir hasSuffix:@".metal"] ? @"pipeline.metal" : @"pipeline.ir";
        NSError *e = nil;
        if ([fm copyItemAtPath:j.ir toPath:[dir stringByAppendingPathComponent:ext] error:&e]) pipe[[ext pathExtension]] = ext;
        else pipe[@"missing"] = [NSString stringWithFormat:@"%@: %@", j.ir, e.localizedDescription];
    }
    m[@"pipeline"] = pipe;
    [j.tlab writeToFile:[dir stringByAppendingPathComponent:@"tlab.bin"] atomically:NO];
    NSMutableDictionary *disp = [@{ @"threads": @[@(j.tx), @(j.ty), @(j.tz)], @"tlab": @"tlab.bin",
                                    @"heap": @(j.heap_index), @"sampler_heap": @(j.sampler_index) } mutableCopy];
    if (j.indirect) {
        NSMutableArray *g = [NSMutableArray new];
        const uint8_t *p = j.ind_stage.contents;
        for (uint64_t k = 0; p && k < j.ind_records; k++) {
            uint32_t v[3]; memcpy(v, p + k * j.ind_stride, 12);
            [g addObject:@[@(v[0]), @(v[1]), @(v[2])]];
        }
        disp[@"groups"] = g;
        disp[@"indirect"] = @YES;
    } else disp[@"groups"] = @[@[@(j.gx), @(j.gy), @(j.gz)]];
    if (j.static_at >= 0) disp[@"static_samplers"] = @{ @"root": @(j.static_at), @"count": @(j.static_n) };
    m[@"dispatch"] = disp;

    static uint8_t zero[DCAP_ZERO_CHUNK];
    uint64_t written = 0, changed_total = 0;
    NSMutableArray *bl = [NSMutableArray new];
    for (NSUInteger i = 0; i < j.bufs.count; i++) {
        DcapBuf *b = j.bufs[i];
        NSArray *bp = b.before, *ap = b.after;
        NSMutableArray<NSValue *> *spans = [NSMutableArray new];
        for (uint64_t o = 0; o < b.length; o += DCAP_ZERO_CHUNK) {
            uint64_t n = MIN((uint64_t)DCAP_ZERO_CHUNK, b.length - o);
            if (memcmp(dcap_byte_at(bp, o), zero, n)) [spans addObject:[NSValue valueWithRange:NSMakeRange(o, n)]];
        }
        NSString *bf = [NSString stringWithFormat:@"buf-%03lu.before", (unsigned long)i];
        dcap_write_sparse([dir stringByAppendingPathComponent:bf], b.length, DCAP_ZERO_CHUNK, spans, ^(uint64_t o) { return dcap_byte_at(bp, o); });
        uint64_t nz = 0; for (NSValue *v in spans) nz += v.rangeValue.length;
        written += nz;
        NSMutableDictionary *e = [@{ @"gpu": [NSString stringWithFormat:@"0x%llx", b.gpu], @"length": @(b.length), @"role": b.role,
                                     @"before": bf, @"nonzero_bytes": @(nz) } mutableCopy];
        if (ap.count) {
            NSMutableArray<NSValue *> *ch = [NSMutableArray new];
            for (uint64_t o = 0; o < b.length; o += DCAP_PAGE) {
                uint64_t n = MIN((uint64_t)DCAP_PAGE, b.length - o);
                if (memcmp(dcap_byte_at(bp, o), dcap_byte_at(ap, o), n)) [ch addObject:[NSValue valueWithRange:NSMakeRange(o, n)]];
            }
            NSString *af = [NSString stringWithFormat:@"buf-%03lu.after", (unsigned long)i];
            dcap_write_sparse([dir stringByAppendingPathComponent:af], b.length, DCAP_PAGE, ch, ^(uint64_t o) { return dcap_byte_at(ap, o); });
            e[@"after"] = af;
            e[@"changed_pages"] = @(ch.count);
            changed_total += ch.count;
            written += ch.count * DCAP_PAGE;
        }
        [bl addObject:e];
    }
    m[@"buffers"] = bl;
    NSMutableArray *tl = [NSMutableArray new];
    for (NSUInteger i = 0; i < j.texs.count; i++) {
        DcapTex *x = j.texs[i];
        id<MTLTexture> t = x.texture;
        NSMutableDictionary *e = [@{ @"rid": [NSString stringWithFormat:@"0x%llx", t.gpuResourceID._impl], @"type": @(t.textureType),
            @"format": @(t.pixelFormat), @"width": @(t.width), @"height": @(t.height), @"depth": @(t.depth),
            @"levels": @(t.mipmapLevelCount), @"array": @(t.arrayLength), @"samples": @(t.sampleCount), @"usage": @(t.usage),
            @"storage": @(t.storageMode), @"writable": @(x.writable), @"parent": @(x.parent) } mutableCopy];
        if (x.parent >= 0) {
            MTLTextureSwizzleChannels sw = t.swizzle;
            e[@"view"] = @{ @"level": @(t.parentRelativeLevel), @"slice": @(t.parentRelativeSlice),
                            @"swizzle": @((uint32_t)sw.red | (uint32_t)sw.green << 8 | (uint32_t)sw.blue << 16 | (uint32_t)sw.alpha << 24) };
        }
        if (x.buffer_index >= 0)
            e[@"buffer"] = @{ @"index": @(x.buffer_index), @"offset": @(t.bufferOffset), @"bytes_per_row": @(t.bufferBytesPerRow) };
        if (x.skip) e[@"skip"] = x.skip;
        NSMutableArray *sl = [NSMutableArray new];
        for (DcapSub *s in x.subs) {
            NSString *base = [NSString stringWithFormat:@"tex-%03lu-l%lu-s%lu-p%lu", (unsigned long)i, (unsigned long)s.level,
                              (unsigned long)s.slice, (unsigned long)s.plane];
            NSUInteger n = s.bpi * s.d;
            NSMutableDictionary *se = [@{ @"level": @(s.level), @"slice": @(s.slice), @"plane": @(s.plane), @"w": @(s.w), @"h": @(s.h),
                                          @"d": @(s.d), @"bytes_per_row": @(s.bpr), @"bytes_per_image": @(s.bpi) } mutableCopy];
            if (s.before) {
                [[NSData dataWithBytesNoCopy:s.before.contents length:n freeWhenDone:NO]
                    writeToFile:[dir stringByAppendingPathComponent:[base stringByAppendingString:@".before"]] atomically:NO];
                se[@"before"] = [base stringByAppendingString:@".before"];
                written += n;
            }
            if (s.after) {
                if (memcmp(s.before.contents, s.after.contents, n)) {
                    [[NSData dataWithBytesNoCopy:s.after.contents length:n freeWhenDone:NO]
                        writeToFile:[dir stringByAppendingPathComponent:[base stringByAppendingString:@".after"]] atomically:NO];
                    se[@"after"] = [base stringByAppendingString:@".after"];
                    written += n;
                } else se[@"after"] = @"same";
            }
            [sl addObject:se];
        }
        e[@"subresources"] = sl;
        [tl addObject:e];
    }
    m[@"textures"] = tl;
    NSMutableDictionary *sm = [NSMutableDictionary new];
    for (NSNumber *k in j.samplers) sm[[NSString stringWithFormat:@"0x%llx", k.unsignedLongLongValue]] = j.samplers[k];
    m[@"samplers"] = sm;
    m[@"sampler_fields"] = @"min mag mip s t r compare reduction anisotropy lod_min_bits lod_max_bits border normalized";
    m[@"unmapped"] = j.unmapped;
    m[@"stats"] = @{ @"written_bytes": @(written), @"changed_pages": @(changed_total), @"staging_bytes": @(j.stage_bytes),
                     @"capture_ms": @((dcap_now() - j.t0) * 1e3) };
    NSData *json = [NSJSONSerialization dataWithJSONObject:m options:NSJSONWritingPrettyPrinted | NSJSONWritingSortedKeys error:nil];
    [json writeToFile:[dir stringByAppendingPathComponent:@"manifest.json"] atomically:YES];
    fprintf(stderr, "dcap: wrote %s (%llu MiB, %llu changed pages, %lu buffers, %lu textures, %lu samplers, unmapped f0 %ld f1 %ld)\n",
            dir.UTF8String, written >> 20, changed_total, (unsigned long)j.bufs.count, (unsigned long)j.texs.count,
            (unsigned long)j.samplers.count, [j.unmapped[@"heap_f0"] longValue], [j.unmapped[@"heap_f1"] longValue]);
}

// The bundle's directory, made now. nil: the capture had failed, which is now written there.
static NSString *dcap_open_dir(DcapJob *j)
{
    NSString *dir = [NSString stringWithFormat:@"%s/%@-%ld", dcap_dir, j.label, j.nth];
    if ([[NSFileManager defaultManager] fileExistsAtPath:dir]) dir = [dir stringByAppendingFormat:@"-%d", getpid()];
    [[NSFileManager defaultManager] createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
    if (j.failed) {
        [[j.failed stringByAppendingString:@"\n"] writeToFile:[dir stringByAppendingPathComponent:@"failed.txt"] atomically:NO encoding:NSUTF8StringEncoding error:nil];
        atomic_fetch_sub(&dcap_pending, 1);
        fprintf(stderr, "dcap: %s dispatch %ld NOT captured: %s\n", j.label.UTF8String, j.nth, j.failed.UTF8String);
        return nil;
    }
    return dir;
}

static void dcap_copy_after(DcapJob *j, id<MTLDevice> dev, id blit)
{
    for (DcapBuf *b in j.bufs) {
        b.after = [NSMutableArray new];
        for (uint64_t o = 0; o < b.length; o += DCAP_STAGE_CHUNK) {
            uint64_t n = MIN(DCAP_STAGE_CHUNK, b.length - o);
            id<MTLBuffer> s = dcap_stage(dev, n);
            [blit copyFromBuffer:b.buffer sourceOffset:o toBuffer:s destinationOffset:0 size:n];
            [b.after addObject:s];
        }
    }
    for (DcapTex *x in j.texs) {
        if (!x.writable) continue;
        for (DcapSub *s in x.subs) {
            if (!s.before) continue;
            s.after = dcap_stage(dev, s.bpi * s.d);
            MTLBlitOption opt = x.texture.pixelFormat == MTLPixelFormatDepth32Float_Stencil8
                ? (s.plane ? MTLBlitOptionStencilFromDepthStencil : MTLBlitOptionDepthFromDepthStencil)
                : x.texture.pixelFormat == MTLPixelFormatX32_Stencil8 ? MTLBlitOptionStencilFromDepthStencil : MTLBlitOptionNone;
            [blit copyFromTexture:x.texture sourceSlice:s.slice sourceLevel:s.level sourceOrigin:MTLOriginMake(0, 0, 0)
                       sourceSize:MTLSizeMake(s.w, s.h, s.d) toBuffer:s.after destinationOffset:0
           destinationBytesPerRow:s.bpr destinationBytesPerImage:s.bpi options:opt];
        }
    }
}

// The GPU work of the capture is over: write the bundle on a background queue.
static void dcap_finish(DcapJob *j, NSString *dir, BOOL failed, NSString *err)
{
        dispatch_async(dcap_q, ^{
            @autoreleasepool {
                if (failed) {
                    [[NSString stringWithFormat:@"command buffer error: %@\n", err] writeToFile:[dir stringByAppendingPathComponent:@"failed.txt"]
                                                                                       atomically:NO encoding:NSUTF8StringEncoding error:nil];
                    fprintf(stderr, "dcap: %s NOT written: command buffer error\n", dir.UTF8String);
                } else if (dcap_empty_indirect(j)) {
                    // An indirect dispatch whose records all have a zero group count ran nothing: nothing to replay.
                    // Re-arm the group for its next matching dispatch (DCAP_EMPTY_RETRIES, default 64; 0 = write it anyway).
                    struct dcap_group *G = &dcap_groups[j.group];
                    int r = atomic_fetch_add(&G->empty_retries, 1) + 1;
                    [@"indirect dispatch with zero groups: not written, group re-armed\n" writeToFile:[dir stringByAppendingPathComponent:@"empty.txt"]
                                                                                          atomically:NO encoding:NSUTF8StringEncoding error:nil];
                    uint32_t w[5] = { 0 };
                    memcpy(w, j.ind_stage.contents, j.ind_stride >= 20 ? 20 : 12);
                    if (r <= dcap_empty_retries()) {
                        // Attempt r skips r-1 matching dispatches: retries walk through the positions in a frame instead
                        // of landing on the same (empty) one every frame.
                        atomic_store(&G->nth, atomic_load(&G->seen) + r);
                        fprintf(stderr, "dcap: %s dispatch %ld had zero groups (record0 %u %u %u %u %u, %llu records, attempt %d): re-armed %d ahead\n",
                                j.label.UTF8String, j.nth, w[0], w[1], w[2], w[3], w[4], (unsigned long long)j.ind_records, r, r);
                    } else fprintf(stderr, "dcap: %s dispatch %ld had zero groups; retries exhausted (%d)\n", j.label.UTF8String, j.nth, r - 1);
                } else {
                    dcap_write(j, dir);
                    atomic_fetch_add(&dcap_written, 1);
                }
                // Drop the staging memory now, not when the job object dies.
                for (DcapBuf *b in j.bufs) { b.before = nil; b.after = nil; }
                for (DcapTex *x in j.texs) for (DcapSub *s in x.subs) { s.before = nil; s.after = nil; }
                atomic_fetch_sub(&dcap_pending, 1);
            }
        });
}

// ---- Metal 3: not captured ----
// A caller that submits on a Metal 3 queue still compiles; it is told so instead of getting a bundle without a word.
static void dcap_before(DcapJob *j, ...)
{
    if (!j) return;
    j.failed = @"the program submits on a Metal 3 queue (dcap_before); dcap captures Metal 4 only (dcap_before4 / dcap_after4)";
    dcap_open_dir(j);       // writes failed.txt and prints the line
}

static void dcap_after(DcapJob *j, ...) { (void)j; }

// ---- Metal 4 ----
// The caller binds by address (argument table) and keeps what a dispatch reads resident through residency sets, so the
// calls take addresses and those sets. The heaps must start their buffers, as the replayer binds them at offset 0.
// Metal 4 tracks no hazards: each copy encoder waits for the work before it and holds back the dispatches after it.
// The staging buffers get a residency set of their own, attached to `cb`.
static id<MTLBuffer> dcap_buffer_at(NSArray *universe, uint64_t gpu, uint64_t *off)
{
    for (id a in universe) {
        if (![a conformsToProtocol:@protocol(MTLBuffer)]) continue;
        id<MTLBuffer> b = a;
        if (gpu >= b.gpuAddress && gpu < b.gpuAddress + b.length) { if (off) *off = gpu - b.gpuAddress; return b; }
    }
    return nil;
}

API_AVAILABLE(macos(26.0))
static id<MTL4ComputeCommandEncoder> dcap_encoder4(id<MTL4CommandBuffer> cb)
{
    id<MTL4ComputeCommandEncoder> c = [cb computeCommandEncoder];
    [c barrierAfterQueueStages:MTLStageDispatch | MTLStageBlit beforeStages:MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice];
    return c;
}

API_AVAILABLE(macos(26.0))
static void dcap_end4(id<MTL4ComputeCommandEncoder> c)
{
    [c barrierAfterStages:MTLStageBlit beforeQueueStages:MTLStageDispatch | MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice];
    [c endEncoding];
}

// Call with no encoder open. groups: NULL for an indirect dispatch (ind_gpu: the address of its first record).
API_AVAILABLE(macos(26.0))
static void dcap_before4(DcapJob *j, id<MTL4CommandBuffer> cb, uint64_t heap_gpu, uint64_t samplers_gpu, const void *tlab,
                         size_t tlab_len, const uint32_t *groups, const uint32_t threads[3], uint64_t ind_gpu,
                         uint64_t ind_stride, uint64_t ind_records, NSArray<id<MTLResidencySet>> *sets)
{
    NSMutableArray<id<MTLAllocation>> *universe = [NSMutableArray new];
    for (id<MTLResidencySet> rs in sets) [universe addObjectsFromArray:rs.allAllocations];
    os_unfair_lock_lock(&dcap_lock);
    for (id<MTLBuffer> b in dcap_buffers.objectEnumerator) if (b) [universe addObject:b];
    os_unfair_lock_unlock(&dcap_lock);
    uint64_t ho = 0, so = 0, io = 0;
    id<MTLBuffer> heap = heap_gpu ? dcap_buffer_at(universe, heap_gpu, &ho) : nil;
    id<MTLBuffer> samplers = samplers_gpu ? dcap_buffer_at(universe, samplers_gpu, &so) : nil;
    id<MTLBuffer> ind = !groups && ind_gpu ? dcap_buffer_at(universe, ind_gpu, &io) : nil;
    dcap_collect(j, heap, samplers, tlab, tlab_len, groups, threads, ind_stride, ind_records, universe);
    if ((heap_gpu && (!heap || ho)) || (samplers_gpu && (!samplers || so)))
        j.failed = @"a heap address is not the start of a known buffer";
    else if (!groups && !ind)
        j.failed = @"the indirect arguments are in no known buffer";
    if (j.failed) return;
    NSError *e = nil;
    MTLResidencySetDescriptor *rd = [MTLResidencySetDescriptor new];
    id<MTLResidencySet> staging = [cb.device newResidencySetWithDescriptor:rd error:&e];
    if (!staging) { j.failed = @"no residency set for the copies"; return; }
    j.staging = staging;
    id<MTL4ComputeCommandEncoder> c = dcap_encoder4(cb);
    dcap_copy_before(j, cb.device, c, ind, io);
    dcap_end4(c);
    for (DcapBuf *b in j.bufs) for (id<MTLBuffer> x in b.before) [staging addAllocation:x];
    for (DcapTex *x in j.texs) for (DcapSub *u in x.subs) if (u.before) [staging addAllocation:u.before];
    if (j.ind_stage) [staging addAllocation:j.ind_stage];
    [staging commit];
    [cb useResidencySet:staging];
}

// Call with no encoder open, then commit `cb` with `options`: the bundle is written when its feedback arrives.
API_AVAILABLE(macos(26.0))
static void dcap_after4(DcapJob *j, id<MTL4CommandBuffer> cb, MTL4CommitOptions *options)
{
    NSString *dir = dcap_open_dir(j);
    if (!dir) return;
    id<MTL4ComputeCommandEncoder> c = dcap_encoder4(cb);
    dcap_copy_after(j, cb.device, c);
    dcap_end4(c);
    id<MTLResidencySet> staging = j.staging;
    for (DcapBuf *b in j.bufs) for (id<MTLBuffer> x in b.after) [staging addAllocation:x];
    for (DcapTex *x in j.texs) for (DcapSub *u in x.subs) if (u.after) [staging addAllocation:u.after];
    [staging commit];
    [options addFeedbackHandler:^(id<MTL4CommitFeedback> f) {
        dcap_finish(j, dir, f.error != nil, f.error.localizedDescription);
        (void)staging;      // alive until the GPU is done with it
    }];
}

// True when every capture that started has been written (for tests and for a run that stops at a frame).
static int dcap_idle(void) { return atomic_load(&dcap_pending) == 0; }
