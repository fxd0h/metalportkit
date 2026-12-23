// Synthetic program for the dcap unit test: an MSC-style kernel (resource heap at buffer 0, sampler heap at 1, top-level
// arguments at 2) reading a buffer through a heap entry, a root pointer, a texture (read and sample), a sampler, and
// writing a buffer and a texture. One command buffer: prep, target #1, prep2 (changes the input), target #2 (captured,
// direct), post (overwrites the outputs), target-indirect #1 (captured, indirect). It submits on an MTL4CommandQueue only. The captured BEFORE state must be
// the one right before target #2 and the AFTER state the one right after it: prep2 and post make every other moment differ.
//   synthetic OUT_DIR KERNEL.metal
#import "../dcap.h"

static id<MTLDevice> dev;
static id note(id o) { dcap_note_object(o); return o; }
static id<MTL4CommandQueue> q;
static id<MTL4CommandAllocator> al;

static id<MTL4CommandBuffer> begin(void)
{
    id<MTL4CommandBuffer> cb = [dev newCommandBuffer];
    [cb beginCommandBufferWithAllocator:al];
    return cb;
}
// Commits and waits. Metal 4 reports errors through the commit feedback only.
static void run(id<MTL4CommandBuffer> cb, MTL4CommitOptions *opt)
{
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block NSError *err = nil;
    [opt addFeedbackHandler:^(id<MTL4CommitFeedback> f) { err = f.error; dispatch_semaphore_signal(done); }];
    [cb endCommandBuffer];
    [q commit:&cb count:1 options:opt];
    if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 60 * NSEC_PER_SEC)) || err) {
        fprintf(stderr, "cb: %s\n", err ? err.localizedDescription.UTF8String : "no feedback in 60 s"); exit(1);
    }
}
static id<MTL4ComputeCommandEncoder> encoder(id<MTL4CommandBuffer> cb)
{
    id<MTL4ComputeCommandEncoder> c = [cb computeCommandEncoder];
    [c barrierAfterQueueStages:MTLStageDispatch | MTLStageBlit beforeStages:MTLStageDispatch | MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice];
    return c;
}
static void between(id<MTL4ComputeCommandEncoder> c)
{
    [c barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc < 3) { fprintf(stderr, "usage: synthetic OUT_DIR KERNEL.metal\n"); return 1; }
        NSString *ksrc = [NSString stringWithUTF8String:argv[2]];
        dev = MTLCreateSystemDefaultDevice();
        q = [dev newMTL4CommandQueue];
        al = [dev newCommandAllocator];
        if (!q || !al) { fprintf(stderr, "no Metal 4 queue\n"); return 1; }
        // Stand-ins for the programs' DXIL: the group spec names their FNV prefixes.
        const char *keyA = "synthetic program A (direct)", *keyB = "synthetic program B (indirect)";
        char spec[256];
        snprintf(spec, sizeof spec, "direct=%016llx:2;indirect=%.8llx:1", (unsigned long long)dcap_fnv(keyA, strlen(keyA)),
                 (unsigned long long)dcap_fnv(keyB, strlen(keyB)) >> 32);
        if (dcap_init(spec, argv[1], 256) != 2) { fprintf(stderr, "init failed\n"); return 1; }

        NSError *e = nil;
        NSString *src = [NSString stringWithContentsOfFile:ksrc encoding:NSUTF8StringEncoding error:&e];
        MTLCompileOptions *o = [MTLCompileOptions new];
        o.mathMode = MTLMathModeSafe;
        id<MTLLibrary> lib = [dev newLibraryWithSource:src options:o error:&e];
        if (!lib) { fprintf(stderr, "%s\n", e.localizedDescription.UTF8String); return 1; }
        id<MTLComputePipelineState> target = [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"main0"] error:&e];
        id<MTLComputePipelineState> target2 = [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"main0"] error:&e];
        id<MTLComputePipelineState> prep = [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"prep"] error:&e];
        id<MTLComputePipelineState> post = [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"post"] error:&e];
        if (!target || !prep || !post || !target2) { fprintf(stderr, "pipelines\n"); return 1; }
        uint64_t hA = (uint64_t)(uintptr_t)(__bridge void *)target, hB = (uint64_t)(uintptr_t)(__bridge void *)target2;
        dcap_note_pipeline_ex(hA, keyA, strlen(keyA), ksrc, @"main0");
        dcap_note_pipeline_ex(hB, keyB, strlen(keyB), ksrc, @"main0");
        dcap_note_source(hA, "5a5a0001"); dcap_note_source(hB, "5a5a0002");

        const NSUInteger N = 64;
        id<MTLBuffer> in = note([dev newBufferWithLength:1 << 16 options:MTLResourceStorageModeShared]);
        id<MTLBuffer> side = note([dev newBufferWithLength:1 << 16 options:MTLResourceStorageModeShared]);
        id<MTLBuffer> out = note([dev newBufferWithLength:1 << 16 options:MTLResourceStorageModeShared]);
        id<MTLBuffer> heap = note([dev newBufferWithLength:24 * 16 options:MTLResourceStorageModeShared]);
        id<MTLBuffer> sheap = note([dev newBufferWithLength:24 * 4 options:MTLResourceStorageModeShared]);
        id<MTLBuffer> ind = note([dev newBufferWithLength:64 options:MTLResourceStorageModeShared]);
        float *sf = side.contents;
        for (NSUInteger i = 0; i < N; i++) sf[i] = 0.25f * (float)i;
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Float width:8 height:8 mipmapped:YES];
        td.usage = MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView;
        td.storageMode = MTLStorageModePrivate;
        id<MTLTexture> tex = note([dev newTextureWithDescriptor:td]);
        // The heap names a swizzled view of it, as a title's views are.
        id<MTLTexture> view = note([tex newTextureViewWithPixelFormat:MTLPixelFormatRGBA32Float textureType:MTLTextureType2D
                                                            levels:NSMakeRange(0, tex.mipmapLevelCount) slices:NSMakeRange(0, 1)
                                                           swizzle:MTLTextureSwizzleChannelsMake(MTLTextureSwizzleGreen, MTLTextureSwizzleRed, MTLTextureSwizzleBlue, MTLTextureSwizzleAlpha)]);
        MTLTextureDescriptor *wd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR32Float width:8 height:8 mipmapped:NO];
        wd.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
        wd.storageMode = MTLStorageModePrivate;
        id<MTLTexture> wtex = note([dev newTextureWithDescriptor:wd]);
        {   // texel values: level 0 = i*0.5, level 1+ = 7
            id<MTLBuffer> st = [dev newBufferWithLength:8 * 8 * 16 options:MTLResourceStorageModeShared];
            float *p = st.contents;
            for (int i = 0; i < 64 * 4; i++) p[i] = 0.5f * (float)i;
            id<MTLResidencySet> ts = [dev newResidencySetWithDescriptor:[MTLResidencySetDescriptor new] error:nil];
            [ts addAllocation:st]; [ts addAllocation:tex]; [ts commit];
            void (^put)(void (^)(id<MTL4ComputeCommandEncoder>)) = ^(void (^body)(id<MTL4ComputeCommandEncoder>)) {
                id<MTL4CommandBuffer> cb = begin(); [cb useResidencySet:ts];
                id<MTL4ComputeCommandEncoder> b = encoder(cb); body(b); [b endEncoding]; run(cb, [MTL4CommitOptions new]);
            };
            put(^(id<MTL4ComputeCommandEncoder> b) { [b copyFromBuffer:st sourceOffset:0 sourceBytesPerRow:128 sourceBytesPerImage:1024 sourceSize:MTLSizeMake(8, 8, 1)
                    toTexture:tex destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)]; });
            for (NSUInteger l = 1; l < tex.mipmapLevelCount; l++) {
                for (int i = 0; i < 64 * 4; i++) p[i] = 7.0f;
                put(^(id<MTL4ComputeCommandEncoder> b) { [b copyFromBuffer:st sourceOffset:0 sourceBytesPerRow:16 * MAX(1u, 8u >> l) sourceBytesPerImage:0
                       sourceSize:MTLSizeMake(MAX(1u, 8u >> l), MAX(1u, 8u >> l), 1) toTexture:tex destinationSlice:0 destinationLevel:l
                destinationOrigin:MTLOriginMake(0, 0, 0)]; });
            }
        }
        MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new];
        sd.minFilter = sd.magFilter = MTLSamplerMinMagFilterLinear;
        sd.supportArgumentBuffers = YES;
        id<MTLSamplerState> smp = [dev newSamplerStateWithDescriptor:sd];
        uint64_t sf13[13] = { 1, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0x7f7fffff, 0, 1 };
        float lomax = FLT_MAX; uint32_t lb; memcpy(&lb, &lomax, 4); sf13[10] = lb;
        dcap_note_sampler(smp.gpuResourceID._impl, sf13);
        uint64_t *h = heap.contents;
        h[0] = side.gpuAddress; h[2] = 4 * N;                                     // [0] side buffer
        h[3] = out.gpuAddress + 256; h[5] = 4 * N;                               // [1] output (offset into its buffer)
        h[7] = view.gpuResourceID._impl;                                          // [2] texture view
        h[10] = wtex.gpuResourceID._impl;                                         // [3] RW texture
        ((uint64_t *)sheap.contents)[0] = smp.gpuResourceID._impl;
        struct { uint32_t k, pad; uint64_t in, table, fixed; } root = { 3, 0, in.gpuAddress, heap.gpuAddress, 0 };
        // DCAP_TEST_STATIC=1: k = 9 reads two static samplers (point and wrap; linear and clamp) from a table 48 bytes into a buffer that only the root names.
        // DCAP_TEST_STATIC=undescribed: the first is never handed to dcap_note_sampler.
        id<MTLBuffer> fixedb = note([dev newBufferWithLength:1 << 14 options:MTLResourceStorageModeShared]);
        const char *st = getenv("DCAP_TEST_STATIC");
        if (st) {
            root.k = 9; root.fixed = fixedb.gpuAddress + 48;
            for (int i = 0; i < 2; i++) {
                MTLSamplerDescriptor *d = [MTLSamplerDescriptor new];
                d.minFilter = d.magFilter = i ? MTLSamplerMinMagFilterLinear : MTLSamplerMinMagFilterNearest; d.mipFilter = i ? MTLSamplerMipFilterLinear : MTLSamplerMipFilterNearest;
                d.sAddressMode = d.tAddressMode = d.rAddressMode = i ? MTLSamplerAddressModeClampToEdge : MTLSamplerAddressModeRepeat;
                d.lodMaxClamp = 12.0f; d.supportArgumentBuffers = YES;
                static id<MTLSamplerState> made[2]; made[i] = [dev newSamplerStateWithDescriptor:d];
                uint64_t f[13] = { i, i, 1 + i, i ? 0 : 2, i ? 0 : 2, i ? 0 : 2, 0, 0, 1, 0, 0x41400000, 0, 1 };
                if (i || strcmp(st, "undescribed")) dcap_note_sampler(made[i].gpuResourceID._impl, f);
                ((uint64_t *)fixedb.contents)[6 + 3 * i] = made[i].gpuResourceID._impl;
            }
            dcap_note_static_samplers(hA, 24, 2); dcap_note_static_samplers(hB, 24, 2);
        }
        // DCAP_TEST_DATA_PTR=1: side's data holds a pointer to `extra` (no heap entry names it); k = 7 reads through it.
        id<MTLBuffer> extra = note([dev newBufferWithLength:1 << 16 options:MTLResourceStorageModeShared]);
        if (getenv("DCAP_TEST_DATA_PTR")) {
            root.k = 7;
            float *x = extra.contents; for (int i = 0; i < 64; i++) x[i] = 100.0f + (float)i;
            *(uint64_t *)((uint8_t *)side.contents + 4096) = extra.gpuAddress;
        }
        uint32_t *ia = ind.contents; ia[0] = 1; ia[1] = 1; ia[2] = 1;
        // DCAP_TEST_EMPTY_FIRST=1: the first indirect dispatch has zero groups -> not written, re-armed, the next one captured.
        int empty_first = getenv("DCAP_TEST_EMPTY_FIRST") != NULL;
        if (empty_first) ia[0] = 0;
        // DCAP_TEST_GPU_ARGS=1: the CPU leaves the records at zero; a dispatch earlier in the SAME command buffer writes
        // 1x1x1. The bundle must hold the GPU-written groups (not empty, not re-armed) and replay MATCH.
        int gpu_args = getenv("DCAP_TEST_GPU_ARGS") != NULL;
        if (gpu_args) { ia[0] = 0; ia[1] = 0; ia[2] = 0; }

        // Metal 4 has no setBytes: the constants live in buffers and go into the argument table by address.
        id<MTLBuffer> rootb = [dev newBufferWithBytes:&root length:sizeof root options:MTLResourceStorageModeShared];
        uint32_t one = 1, five = 5;
        id<MTLBuffer> m1 = [dev newBufferWithBytes:&one length:4 options:MTLResourceStorageModeShared];
        id<MTLBuffer> m5 = [dev newBufferWithBytes:&five length:4 options:MTLResourceStorageModeShared];
        id<MTLResidencySet> rs = [dev newResidencySetWithDescriptor:[MTLResidencySetDescriptor new] error:nil];
        for (id<MTLAllocation> a in @[in, side, out, heap, sheap, ind, tex, wtex, extra, rootb, m1, m5, fixedb]) [rs addAllocation:a];
        [rs commit]; [rs requestResidency]; [q addResidencySet:rs];
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new];
        ad.maxBufferBindCount = 3; ad.maxTextureBindCount = 1; ad.initializeBindings = YES;
        id<MTL4ArgumentTable> table = [dev newArgumentTableWithDescriptor:ad error:&e];
        if (!table) { fprintf(stderr, "argument table\n"); return 1; }
        uint32_t threads[3] = { 64, 1, 1 }, groups[3] = { 1, 1, 1 };
        MTLSize g1 = MTLSizeMake(1, 1, 1), t64 = MTLSizeMake(64, 1, 1);
        __block id<MTL4CommandBuffer> cb = begin();
        __block id<MTL4ComputeCommandEncoder> c = nil;
        void (^open)(void) = ^{ c = encoder(cb); [c setArgumentTable:table]; };
        void (^close)(void) = ^{ [c endEncoding]; c = nil; };
        void (^bind)(id<MTLComputePipelineState>) = ^(id<MTLComputePipelineState> p) {
            [c setComputePipelineState:p]; [table setAddress:heap.gpuAddress atIndex:0]; [table setAddress:sheap.gpuAddress atIndex:1];
            [table setAddress:rootb.gpuAddress atIndex:2];
        };
        void (^prepare)(id<MTLBuffer>) = ^(id<MTLBuffer> m) {
            [c setComputePipelineState:prep]; [table setAddress:in.gpuAddress atIndex:0]; [table setAddress:m.gpuAddress atIndex:1];
            [c dispatchThreadgroups:g1 threadsPerThreadgroup:t64];
        };
        MTL4CommitOptions *opt = [MTL4CommitOptions new];
        open();
        prepare(m1);
        between(c);
        DcapJob *j1 = dcap_match(hA);  // dispatch 1 of the group: not the one asked for
        if (j1) { fprintf(stderr, "matched too early\n"); return 1; }
        bind(target); [c dispatchThreadgroups:g1 threadsPerThreadgroup:t64];
        between(c);
        prepare(m5);
        close();
        DcapJob *j2 = dcap_match(hA);
        if (!j2) { fprintf(stderr, "dispatch 2 not matched\n"); return 1; }
        // DCAP_TEST_BAD_HEAP=1: a heap address inside its buffer -> no bundle, failed.txt says why.
        // DCAP_TEST_METAL3=1: the calls a Metal 3 backend makes (no Metal 3 object here) -> no bundle, one line says so.
        int metal3 = getenv("DCAP_TEST_METAL3") != NULL;
        if (metal3) dcap_before(j2, nil, nil, heap, sheap, &root, sizeof root, groups, threads, nil, 0, 0, 0, nil); else
        dcap_before4(j2, cb, heap.gpuAddress + (getenv("DCAP_TEST_BAD_HEAP") ? 24 : 0), sheap.gpuAddress, &root, sizeof root, groups, threads, 0, 0, 0, @[rs]);
        open(); bind(target); [c dispatchThreadgroups:g1 threadsPerThreadgroup:t64]; close();
        if (metal3) dcap_after(j2, nil, nil); else dcap_after4(j2, cb, opt);
        open();
        [c setComputePipelineState:post]; [table setAddress:out.gpuAddress atIndex:0]; [table setTexture:wtex.gpuResourceID atIndex:0];
        [c dispatchThreadgroups:g1 threadsPerThreadgroup:t64];
        close();
        if (gpu_args) {
            id<MTLComputePipelineState> ap = [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"args"] error:&e];
            open(); [c setComputePipelineState:ap]; [table setAddress:ind.gpuAddress atIndex:0];
            [c dispatchThreadgroups:g1 threadsPerThreadgroup:g1]; close();
        }
        DcapJob *j3 = dcap_match(hB);
        if (!j3) { fprintf(stderr, "indirect not matched\n"); return 1; }
        dcap_before4(j3, cb, heap.gpuAddress, sheap.gpuAddress, &root, sizeof root, NULL, threads, ind.gpuAddress, 12, 1, @[rs]);
        // the indirect arguments are read by the dispatch: order it after their writer
        open(); bind(target2); [c dispatchThreadgroupsWithIndirectBuffer:ind.gpuAddress threadsPerThreadgroup:t64]; close();
        dcap_after4(j3, cb, opt);
        run(cb, opt);
        // DCAP_TEST_EXIT_EARLY=1: leave right after the GPU work, like a run that stops at a frame; the exit wait must
        // still finish every bundle (run.sh checks manifest.json).
        if (getenv("DCAP_TEST_EXIT_EARLY")) return 0;
        for (int i = 0; i < 500 && !dcap_idle(); i++) usleep(10000);
        if (empty_first) {
            if (!dcap_idle() || atomic_load(&dcap_written) != 1) { fprintf(stderr, "empty indirect: want 1 bundle so far\n"); return 1; }
            ia[0] = 1;
            id<MTL4CommandBuffer> cb2 = begin();
            MTL4CommitOptions *opt2 = [MTL4CommitOptions new];
            DcapJob *j4 = dcap_match(hB);
            if (!j4) { fprintf(stderr, "empty indirect: group not re-armed\n"); return 1; }
            dcap_before4(j4, cb2, heap.gpuAddress, sheap.gpuAddress, &root, sizeof root, NULL, threads, ind.gpuAddress, 12, 1, @[rs]);
            cb = cb2;
            open(); bind(target2); [c dispatchThreadgroupsWithIndirectBuffer:ind.gpuAddress threadsPerThreadgroup:t64]; close();
            dcap_after4(j4, cb2, opt2);
            run(cb2, opt2);
            for (int i = 0; i < 500 && !dcap_idle(); i++) usleep(10000);
            if (atomic_load(&dcap_written) != 2) { fprintf(stderr, "empty indirect: re-armed capture not written\n"); return 1; }
            fprintf(stderr, "synthetic: empty indirect re-armed and dispatch %ld captured\n", j4.nth);
            return 0;
        }
        if (!dcap_idle() || atomic_load(&dcap_written) != 2) { fprintf(stderr, "bundles not written\n"); return 1; }
        // Micro bench: what an armed but non-matching dispatch costs the encoder (the lookup), and the off cost (one int).
        uint64_t other = 0x1234;
        double t0 = dcap_now();
        for (int i = 0; i < 1000000; i++) (void)dcap_match(other);
        double armed_ns = (dcap_now() - t0) * 1e3;
        int off = 0; volatile int sink = 0;
        t0 = dcap_now();
        for (int i = 0; i < 1000000; i++) { if (__builtin_expect(dcap_armed_v == 0, 1)) sink += off; }
        double off_ns = (dcap_now() - t0) * 1e3;
        printf("synthetic: 2 bundles written; micro: armed non-matching dispatch lookup %.1f ns, off check %.2f ns (n=1e6)\n", armed_ns, off_ns);
        return 0;
    }
}
