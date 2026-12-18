// Metal 4 example for probejack's hazard events, with real MTL4 objects: a command buffer on queue A fills a buffer, a
// command buffer on queue B copies from it. Queues are independent in Metal 4, so only an event orders them.
//
//   cc -fobjc-arc -Icrates/probejack/include crates/probejack/examples/metal4/hazards.m -Ltarget/release -lprobejack \
//      -framework Metal -framework Foundation -o hazards
//   MPK_PROBEJACK_LEVEL=hazards MPK_PROBEJACK_SHM=name ./hazards unordered   -> runkit-hazards: READ_BEFORE_WRITE_ORDERED 1
//   MPK_PROBEJACK_LEVEL=hazards MPK_PROBEJACK_SHM=name ./hazards ordered     -> runkit-hazards: READ_BEFORE_WRITE_ORDERED 0
//
// The PJ_HZ_* lines are the call sites a port places; everything else is plain Metal 4. Exit 77 when this machine has no
// Metal 4 device (the test script then skips).
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <string.h>
#include "probejack.h"

enum { QA = 1, QB = 2 };
static const uint64_t PROG_COPY = 0x70;

int main(int argc, char **argv) {
  @autoreleasepool {
    BOOL ordered = argc > 1 && strcmp(argv[1], "ordered") == 0;
    pj_init_from_env();
    id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
    if (!dev || ![dev respondsToSelector:@selector(newMTL4CommandQueue)]) { fprintf(stderr, "no Metal 4 device\n"); return 77; }
    id<MTL4CommandQueue> qa = [dev newMTL4CommandQueue], qb = [dev newMTL4CommandQueue];
    id<MTL4CommandAllocator> aa = [dev newCommandAllocator], ab = [dev newCommandAllocator];
    id<MTL4CommandBuffer> ca = [dev newCommandBuffer], cb = [dev newCommandBuffer];
    id<MTLSharedEvent> ev = [dev newSharedEvent];
    id<MTLBuffer> src = [dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];
    id<MTLBuffer> dst = [dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];
    uint64_t rSrc = (uint64_t)(uintptr_t)(__bridge void *)src, rDst = (uint64_t)(uintptr_t)(__bridge void *)dst;
    uint64_t evId = (uint64_t)(uintptr_t)(__bridge void *)ev;

    // residency: one set with both buffers, attached to both queues (the port places add / commit / attach)
    MTLResidencySetDescriptor *rd = [MTLResidencySetDescriptor new];
    NSError *err = nil;
    id<MTLResidencySet> set = [dev newResidencySetWithDescriptor:rd error:&err];
    uint64_t setId = (uint64_t)(uintptr_t)(__bridge void *)set;
    [set addAllocation:src]; PJ_HZ_RESIDENCY_ADD(setId, rSrc);
    [set addAllocation:dst]; PJ_HZ_RESIDENCY_ADD(setId, rDst);
    [set commit]; PJ_HZ_RESIDENCY_COMMIT(setId, PJ_NONE);
    [qa addResidencySet:set]; PJ_HZ_RESIDENCY_ATTACH(setId, QA);
    [qb addResidencySet:set]; PJ_HZ_RESIDENCY_ATTACH(setId, QB);
    PJ_HZ_RESOURCE_CREATE(rSrc, PJ_RES_BUFFER, 4096, 0, PJ_NONE);
    PJ_HZ_RESOURCE_CREATE(rDst, PJ_RES_BUFFER, 4096, 0, PJ_NONE);
    PJ_HZ_LABEL(rSrc, "src");
    PJ_HZ_LABEL(rDst, "dst");

    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    uint64_t subA = pj_hz_submission_id(), subB = pj_hz_submission_id();

    // queue A: fill src
    [ca beginCommandBufferWithAllocator:aa]; PJ_HZ_CB_ENCODE(subA, QA);
    id<MTL4ComputeCommandEncoder> ea = [ca computeCommandEncoder];
    [ea fillBuffer:src range:NSMakeRange(0, 4096) value:0x5a]; PJ_HZ_GPU_WRITE(rSrc, subA, PJ_W_COPY, 1);
    [ea endEncoding];
    [ca endCommandBuffer];
    MTL4CommitOptions *oa = [MTL4CommitOptions new];
    [oa addFeedbackHandler:^(id<MTL4CommitFeedback> f) { PJ_HZ_CB_COMPLETED(subA, QA); dispatch_semaphore_signal(done); }];
    PJ_HZ_CB_COMMIT(subA, QA);
    [qa commit:&ca count:1 options:oa];
    [qa signalEvent:ev value:1]; PJ_HZ_EVENT_SIGNAL(subA, evId, 1, QA);

    // queue B: copy src -> dst; waits for the event only in "ordered" mode
    if (ordered) { [qb waitForEvent:ev value:1]; PJ_HZ_EVENT_WAIT(subB, evId, 1, QB); }
    [cb beginCommandBufferWithAllocator:ab]; PJ_HZ_CB_ENCODE(subB, QB);
    id<MTL4ComputeCommandEncoder> eb = [cb computeCommandEncoder];
    [eb copyFromBuffer:src sourceOffset:0 toBuffer:dst destinationOffset:0 size:4096];
    PJ_HZ_READ(rSrc, subB, PROG_COPY, 1);
    PJ_HZ_GPU_WRITE(rDst, subB, PJ_W_COPY, 1);
    [eb endEncoding];
    [cb endCommandBuffer];
    MTL4CommitOptions *ob = [MTL4CommitOptions new];
    [ob addFeedbackHandler:^(id<MTL4CommitFeedback> f) { PJ_HZ_CB_COMPLETED(subB, QB); dispatch_semaphore_signal(done); }];
    PJ_HZ_CB_COMMIT(subB, QB);
    [qb commit:&cb count:1 options:ob];

    for (int i = 0; i < 2; i++)
      if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_SEC)) != 0) { fprintf(stderr, "timeout\n"); pj_shutdown(); return 3; }
    // a CPU-side read-back only after both completed (so this example itself has no hazard)
    printf("mode=%s dst[0]=0x%02x\n", ordered ? "ordered" : "unordered", ((uint8_t *)dst.contents)[0]);
    pj_shutdown();
  }
  return 0;
}
