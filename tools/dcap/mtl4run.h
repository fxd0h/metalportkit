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
//   timestamps       newCounterHeapWithDescriptor             MTLDevice.h:1519; writeTimestampIntoHeap: MTL4CommandBuffer.h:174;
//                    resolveCounterRange:                     MTL4Counters.h:92; queryTimestampFrequency MTLDevice.h:1543
#pragma once
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <objc/runtime.h>
#include <stdio.h>
#include <stdlib.h>

static id<MTLDevice> dev;
static id<MTL4CommandQueue> queue;
static id<MTL4CommandAllocator> m4_alloc;
static id<MTL4ArgumentTable> m4_table;
static id<MTL4CounterHeap> m4_stamps;
static uint64_t m4_hz;
static unsigned long m4_commits, m4_feedbacks, m4_dispatches, m4_barriers;
static double m4_feedback_us;   // the last run by the queue's own feedback: a cross-check of the timestamps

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
    hd.type = MTL4CounterHeapTypeTimestamp; hd.count = 2;
    m4_stamps = [dev newCounterHeapWithDescriptor:hd error:&e];
    if (!m4_stamps) m4_die("counter heap", e);
    m4_hz = [dev queryTimestampFrequency];
    if (!m4_hz) m4_die("timestamp frequency is 0", nil);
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
    [m4_stamps invalidateCounterRange:NSMakeRange(0, 2)];
    id<MTL4CommandBuffer> cb = [dev newCommandBuffer];
    [cb beginCommandBufferWithAllocator:m4_alloc];
    if (extra) [cb useResidencySet:extra];
    [cb writeTimestampIntoHeap:m4_stamps atIndex:0];
    id<MTL4ComputeCommandEncoder> c = [cb computeCommandEncoder];
    [c barrierAfterQueueStages:MTLStageDispatch | MTLStageBlit beforeStages:MTLStageDispatch | MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice];
    body(c);
    [c endEncoding];
    [cb writeTimestampIntoHeap:m4_stamps atIndex:1];
    [cb endCommandBuffer];
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block NSError *err = nil; __block double fb_us = 0;
    MTL4CommitOptions *o = [MTL4CommitOptions new];
    [o addFeedbackHandler:^(id<MTL4CommitFeedback> f) { err = f.error; fb_us = (f.GPUEndTime - f.GPUStartTime) * 1e6; dispatch_semaphore_signal(done); }];
    [queue commit:&cb count:1 options:o];
    m4_commits++;
    if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 60 * NSEC_PER_SEC))) m4_die("no feedback from the Metal 4 queue in 60 s", nil);
    m4_feedbacks++;
    if (err) m4_die("command buffer failed", err);
    m4_feedback_us = fb_us;
    NSData *d = [m4_stamps resolveCounterRange:NSMakeRange(0, 2)];
    if (d.length < 2 * sizeof(MTL4TimestampHeapEntry)) m4_die("timestamps not resolved", nil);
    const MTL4TimestampHeapEntry *t = d.bytes;
    if (!t[0].timestamp || t[1].timestamp <= t[0].timestamp) m4_die("timestamps are empty or not in order", nil);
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
