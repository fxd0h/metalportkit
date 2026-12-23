// mtl4run.h: one command buffer on a Metal 4 queue, timed on the GPU. No Metal 3 queue, command buffer or encoder.
// Header lines: macOS 27.x SDK, Metal.framework/Headers.
//   queue            newMTL4CommandQueue                      MTLDevice.h:1404
//   allocator        newCommandAllocator, reset               MTLDevice.h:1385, MTL4CommandAllocator.h:50
//   command buffer   newCommandBuffer, begin, end             MTLDevice.h:1423, MTL4CommandBuffer.h:71, :105
//   encoder          computeCommandEncoder (also copies)      MTL4CommandBuffer.h:132
//   argument table   newArgumentTableWithDescriptor           MTLDevice.h:1435; setAddress:atIndex: MTL4ArgumentTable.h:69;
//                    setArgumentTable:                        MTL4ComputeCommandEncoder.h:661
//   residency        addResidencySet:, useResidencySet:       MTL4CommandQueue.h:318, MTL4CommandBuffer.h:144
//   barrier          barrierAfterEncoderStages:... Dispatch -> Dispatch, visibility Device   MTL4CommandEncoder.h:241
//   queue barrier    barrierAfterQueueStages:...              MTL4CommandEncoder.h:134 (Metal 4 tracks no hazards)
//   commit, errors   commit:count:options:                    MTL4CommandQueue.h:257; feedback :68, MTL4CommitFeedback.h:34-40
//   end mark         a second dispatch in an encoder of its own, behind a queue barrier: writes the number of the commit
//   timestamps       newCounterHeapWithDescriptor             MTLDevice.h:1519; writeTimestampIntoHeap: MTL4CommandBuffer.h:174;
//                    resolveCounterRange:                     MTL4Counters.h:92; queryTimestampFrequency MTLDevice.h:1543
#pragma once
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <objc/runtime.h>
#include <stdio.h>
#include <stdlib.h>
#include <math.h>

static id<MTLDevice> dev;
static id<MTL4CommandQueue> queue;
static id<MTL4CommandAllocator> m4_alloc;
static id<MTL4ArgumentTable> m4_table;
static id<MTL4CounterHeap> m4_stamps;
static uint64_t m4_hz;
static unsigned long m4_commits, m4_feedbacks, m4_dispatches, m4_barriers;
static double m4_feedback_us;   // the last run by the queue's own feedback: a cross-check of the timestamps

static id<MTLComputePipelineState> m4_end;   // the end mark: see m4_run
static id<MTL4ArgumentTable> m4_end_table;
static id<MTLBuffer> m4_mark;                // word 0 what the GPU wrote last, word 64 what this commit has to write
static unsigned long m4_no_mark;             // DCAP_TEST_NO_MARK=N: commit N does not write its mark (test of the check)
static const char *m4_what = "copy";         // what the commit runs, for the error line
static FILE *m4_log;                         // DCAP_LOG_COMMITS=FILE: number, unix time of commit and of its end, what it ran
static double m4_now(void) { return [NSDate date].timeIntervalSince1970; }
static double m4_began;                      // unix time of the first use of the GPU
#define M4_EX_RESTART 4                      // the GPU did not finish the work, restarted, or nobody can say

// GPU restarts of the whole machine since m4_open, from the kernel log (tools/runkit/lib/runkit_gpurestart.py): the
// number, or -1 when the log cannot say. The queue's own feedback carries no error when the kernel restarts the GPU.
static int m4_restarts(char *line, size_t n)
{
    const char *lib = getenv("DCAP_RUNKIT_LIB") ?: DCAP_RUNKIT_LIB, *cmd = getenv("DCAP_GPU_LOG_COMMAND") ?: "";
    NSTask *t = [NSTask new];
    t.executableURL = [NSURL fileURLWithPath:@"/usr/bin/env"];
    NSString *look = @"import sys, time\nsys.path.insert(0, sys.argv[1])\nimport runkit_gpurestart as g\ntime.sleep(1)\n"
         "r = g.look(float(sys.argv[2]), time.time(), sys.argv[3] or None, timeout=60)\n"
         "print(-1 if r is None else r[0], g.words(*(r or (None, []))))";
    t.arguments = @[@"python3", @"-I", @"-c", look, [NSString stringWithUTF8String:lib], [NSString stringWithFormat:@"%.3f", m4_began], [NSString stringWithUTF8String:cmd]];
    NSPipe *p = [NSPipe pipe];
    t.standardOutput = p;
    snprintf(line, n, "gpu_restarts=not known");
    if (![t launchAndReturnError:nil]) return -1;
    NSData *d = [p.fileHandleForReading readDataToEndOfFile];
    [t waitUntilExit];
    NSString *s = [[[NSString alloc] initWithData:d encoding:NSUTF8StringEncoding] stringByTrimmingCharactersInSet:NSCharacterSet.newlineCharacterSet];
    NSRange sp = [s rangeOfString:@" "];
    if (t.terminationStatus || sp.location == NSNotFound) return -1;
    snprintf(line, n, "%s", [s substringFromIndex:sp.location + 1].UTF8String);
    return s.intValue;
}

// Ends the program with no result unless the GPU ran through: call it before anything is reported.
static void m4_ran_through(void)
{
    char line[256];
    int n = m4_restarts(line, sizeof line);
    fprintf(stderr, "ended\t%lu of %lu commits wrote their end mark\t%s\n", m4_feedbacks, m4_commits, line);
    if (!n) return;
    fprintf(stderr, "dcap-replay: error: %s: every output and time of this run is void\n", n < 0 ? "the kernel log cannot say whether the GPU restarted" : "the GPU restarted during the run");
    exit(M4_EX_RESTART);
}

static void m4_die(const char *what, NSError *e) { fprintf(stderr, "dcap-replay: error: %s: %s\n", what, e.localizedDescription.UTF8String ?: "?"); exit(1); }

static void m4_open(void)
{
    NSError *e = nil;
    dev = MTLCreateSystemDefaultDevice();
    if (!dev) m4_die("no Metal device", nil);
    queue = [dev newMTL4CommandQueue];
    if (!queue || ![queue conformsToProtocol:objc_getProtocol("MTL4CommandQueue")] || [queue conformsToProtocol:objc_getProtocol("MTLCommandQueue")]) m4_die("no Metal 4 queue", nil);
    m4_alloc = [dev newCommandAllocator];
    MTL4ArgumentTableDescriptor *td = [MTL4ArgumentTableDescriptor new];
    td.maxBufferBindCount = 3; td.initializeBindings = YES;
    m4_table = [dev newArgumentTableWithDescriptor:td error:&e];
    if (!m4_table) m4_die("argument table", e);
    MTL4CounterHeapDescriptor *hd = [MTL4CounterHeapDescriptor new];
    hd.type = MTL4CounterHeapTypeTimestamp; hd.count = 3;
    m4_stamps = [dev newCounterHeapWithDescriptor:hd error:&e];
    if (!m4_stamps) m4_die("counter heap", e);
    m4_began = [NSDate date].timeIntervalSince1970;
    id<MTLLibrary> el = [dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "kernel void dcap_end(device uint *w [[buffer(0)]]) { w[0] = w[64]; }" options:nil error:&e];
    m4_end = el ? [dev newComputePipelineStateWithFunction:[el newFunctionWithName:@"dcap_end"] error:&e] : nil;
    if (!m4_end) m4_die("the end mark's kernel", e);
    m4_mark = [dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];
    td.maxBufferBindCount = 1;
    m4_end_table = [dev newArgumentTableWithDescriptor:td error:&e];
    if (!m4_end_table) m4_die("argument table", e);
    [m4_end_table setAddress:m4_mark.gpuAddress atIndex:0];
    MTLResidencySetDescriptor *rd = [MTLResidencySetDescriptor new];
    id<MTLResidencySet> rs = [dev newResidencySetWithDescriptor:rd error:&e];
    if (!rs) m4_die("residency set", e);
    [rs addAllocation:m4_mark];
    [rs commit];
    [queue addResidencySet:rs];
    m4_hz = [dev queryTimestampFrequency];
    if (!m4_hz) m4_die("timestamp frequency is 0", nil);
    if (getenv("DCAP_LOG_COMMITS") && !(m4_log = fopen(getenv("DCAP_LOG_COMMITS"), "w"))) m4_die("DCAP_LOG_COMMITS cannot be written", nil);
    m4_no_mark = strtoul(getenv("DCAP_TEST_NO_MARK") ?: "0", NULL, 10);
}

// m4_steady > 0: every m4_run of `m4_what` "the dispatch" starts with that many ms of plain arithmetic in the same command buffer, before the first
// timestamp: after a pause the GPU's clock is low and rises during the first milliseconds, and a dispatch of 0.3 ms measures the ramp.
static double m4_steady;
static id<MTLComputePipelineState> m4_fill;
static unsigned m4_fill_groups = 256;
static double m4_fill_us;                    // the last filler by its own timestamps
static void m4_fill_open(void)
{
    NSError *e = nil;
    id<MTLLibrary> l = [dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "kernel void dcap_fill(device uint *w [[buffer(0)]], uint i [[thread_position_in_grid]]) { float x = float(i & 1023) * 1e-3f + 0.5f;\n"
        "  for (uint k = 0; k < 4096; k++) x = fma(x, 0.9999f, 0.0001f * float(k & 7)); if (x == 12345.0f) w[128] = 1; }" options:nil error:&e];
    m4_fill = l ? [dev newComputePipelineStateWithFunction:[l newFunctionWithName:@"dcap_fill"] error:&e] : nil;
    if (!m4_fill) m4_die("the filler's kernel", e);
}

static double m4_run(id<MTLResidencySet> extra, void (^body)(id<MTL4ComputeCommandEncoder>));
// The filler's size, found under its own load and then left alone: every timed run gets the same work before it. Four rounds of 11 runs, each
// round corrected by its median: on a busy GPU a single run can say anything, longer by another program's slice or shorter by a late first stamp.
// Never more than 20,000 groups, some 16 ms on an M5 Max.
static int m4_by_size(const void *a, const void *b) { double x = *(const double *)a, y = *(const double *)b; return (x > y) - (x < y); }
static void m4_fill_size(void)
{
    const char *was = m4_what;
    m4_what = "the dispatch";
    for (int k = 0; k < 4; k++) {
        double v[11];
        for (int i = 0; i < 11; i++) { m4_run(nil, ^(id<MTL4ComputeCommandEncoder> c) { (void)c; }); v[i] = m4_fill_us; }
        qsort(v, 11, sizeof *v, m4_by_size);
        m4_fill_groups = (unsigned)MIN(20000.0, MAX(1.0, m4_fill_groups * MIN(16.0, m4_steady * 1e3 / v[5])));
    }
    m4_what = was;
}

static id<MTLResidencySet> m4_resident(NSArray *allocations)
{
    MTLResidencySetDescriptor *rd = [MTLResidencySetDescriptor new];
    rd.initialCapacity = allocations.count;
    NSError *e = nil;
    id<MTLResidencySet> rs = [dev newResidencySetWithDescriptor:rd error:&e];
    if (!rs) m4_die("residency set", e);
    for (id a in allocations) [rs addAllocation:a];
    [rs commit];
    return rs;
}

// Runs `body` in one compute encoder and waits. Returns GPU microseconds between the two timestamps.
static double m4_run(id<MTLResidencySet> extra, void (^body)(id<MTL4ComputeCommandEncoder>))
{
    [m4_alloc reset];
    [m4_stamps invalidateCounterRange:NSMakeRange(0, 3)];
    int fill = m4_steady > 0 && !strcmp(m4_what, "the dispatch");
    id<MTL4CommandBuffer> cb = [dev newCommandBuffer];
    [cb beginCommandBufferWithAllocator:m4_alloc];
    if (extra) [cb useResidencySet:extra];
    if (fill) {
        [cb writeTimestampIntoHeap:m4_stamps atIndex:2];
        id<MTL4ComputeCommandEncoder> f = [cb computeCommandEncoder];
        [f barrierAfterQueueStages:MTLStageDispatch | MTLStageBlit beforeStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
        [f setArgumentTable:m4_end_table];
        [f setComputePipelineState:m4_fill];
        [f dispatchThreadgroups:MTLSizeMake(m4_fill_groups, 1, 1) threadsPerThreadgroup:MTLSizeMake(256, 1, 1)];
        [f endEncoding];
    }
    [cb writeTimestampIntoHeap:m4_stamps atIndex:0];
    id<MTL4ComputeCommandEncoder> c = [cb computeCommandEncoder];
    [c barrierAfterQueueStages:MTLStageDispatch | MTLStageBlit beforeStages:MTLStageDispatch | MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice];
    body(c);
    [c endEncoding];
    [cb writeTimestampIntoHeap:m4_stamps atIndex:1];
    // The end mark, outside the timed part and behind everything above: a commit cut by a fault does not write it.
    volatile uint32_t *mark = m4_mark.contents;
    uint32_t want = (uint32_t)m4_commits + 1;
    mark[0] = 0; mark[64] = want;
    id<MTL4ComputeCommandEncoder> z = [cb computeCommandEncoder];
    [z barrierAfterQueueStages:MTLStageDispatch | MTLStageBlit beforeStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
    [z setArgumentTable:m4_end_table];
    [z setComputePipelineState:m4_end];
    if (want != m4_no_mark) [z dispatchThreadgroups:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)];
    [z endEncoding];
    [cb endCommandBuffer];
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block NSError *err = nil; __block double fb_us = 0;
    MTL4CommitOptions *o = [MTL4CommitOptions new];
    [o addFeedbackHandler:^(id<MTL4CommitFeedback> f) { err = f.error; fb_us = (f.GPUEndTime - f.GPUStartTime) * 1e6; dispatch_semaphore_signal(done); }];
    double sent = m4_now();
    [queue commit:&cb count:1 options:o];
    m4_commits++;
    if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 60 * NSEC_PER_SEC))) m4_die("no feedback from the Metal 4 queue in 60 s", nil);
    m4_feedbacks++;
    if (m4_log) { fprintf(m4_log, "%lu\t%.6f\t%.6f\t%.1f\t%u\t%s\n", m4_commits, sent, m4_now(), fb_us, mark[0], m4_what); fflush(m4_log); }
    if (err || mark[0] != want) {
        char line[256];
        m4_restarts(line, sizeof line);
        fprintf(stderr, "dcap-replay: error: commit %u (%s) did not run to its end: end mark %u, feedback error %s, %s. No result.\n",
                want, m4_what, mark[0], err ? err.localizedDescription.UTF8String : "none", line);
        exit(M4_EX_RESTART);
    }
    m4_feedback_us = fb_us;
    NSData *d = [m4_stamps resolveCounterRange:NSMakeRange(0, fill ? 3 : 2)];
    if (d.length < 2 * sizeof(MTL4TimestampHeapEntry)) m4_die("timestamps not resolved", nil);
    const MTL4TimestampHeapEntry *t = d.bytes;
    if (!t[0].timestamp || t[1].timestamp < t[0].timestamp || (!fill && t[1].timestamp == t[0].timestamp)) m4_die("timestamps are empty or not in order", nil);
    if (fill) {
        if (d.length < 3 * sizeof *t || !t[2].timestamp || t[0].timestamp <= t[2].timestamp) m4_die("the filler's timestamps are empty or not in order", nil);
        m4_fill_us = (double)(t[0].timestamp - t[2].timestamp) * 1e6 / (double)m4_hz;
    }
    return (double)(t[1].timestamp - t[0].timestamp) * 1e6 / (double)m4_hz;
}

static void m4_bind(id<MTL4ComputeCommandEncoder> c, id<MTLComputePipelineState> p, uint64_t heap, uint64_t samplers, uint64_t top)
{
    if (heap) [m4_table setAddress:heap atIndex:0];
    if (samplers) [m4_table setAddress:samplers atIndex:1];
    [m4_table setAddress:top atIndex:2];
    [c setArgumentTable:m4_table];
    [c setComputePipelineState:p];
}

// What a serial encoder does between two dispatches.
static void m4_order(id<MTL4ComputeCommandEncoder> c)
{
    [c barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
    m4_barriers++;
}

// The proof line. Every GPU command of this program goes through m4_run, and each commit was answered by Metal 4 feedback.
static void m4_proof(FILE *f)
{
    if (!m4_commits || m4_feedbacks != m4_commits) m4_die("not every commit was answered by the Metal 4 queue", nil);
    fprintf(f, "queue\tMTL4 class=%s commits=%lu feedback=%lu dispatches=%lu barriers=%lu timestamp_hz=%llu\n",
            NSStringFromClass([(id)queue class]).UTF8String, m4_commits, m4_feedbacks, m4_dispatches, m4_barriers, m4_hz);
}
