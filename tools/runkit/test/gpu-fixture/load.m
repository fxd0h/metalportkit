// Three GPU programs with one known brake each, to test `runkit-gpubusy counters`. load <memory|arithmetic|launch> [seconds]
//   memory: threads read a 512 MB buffer at scattered places   arithmetic: long chains of float multiply-adds
//   launch: millions of groups of one thread that does almost nothing
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>

static NSString *const SOURCE = @"#include <metal_stdlib>\nusing namespace metal;\n"
    "kernel void memory(device const uint *a [[buffer(0)]], device uint *o [[buffer(1)]], uint i [[thread_position_in_grid]]) {\n"
    "  uint s = 0, p = i * 2654435761u; for (uint k = 0; k < 64; k++) { s += a[p & 0x7ffffff]; p = p * 1664525u + 1013904223u; } o[i & 0xfffff] = s; }\n"
    "kernel void arithmetic(device uint *o [[buffer(1)]], uint i [[thread_position_in_grid]]) {\n"
    "  float4 x = float4(i & 7, 1, 2, 3); float4 y = x.wzyx; for (uint k = 0; k < 250; k++) { x = fma(x, y, float4(0.5)); y = fma(y, x, float4(0.25)); x = fma(x, y, float4(0.5)); y = fma(y, x, float4(0.25)); x = fma(x, y, float4(0.5)); y = fma(y, x, float4(0.25)); x = fma(x, y, float4(0.5)); y = fma(y, x, float4(0.25)); } o[i & 0xfffff] = uint(x.x + y.y); }\n"
    "kernel void launch(device uint *o [[buffer(1)]], uint i [[thread_position_in_grid]]) { if (i == 4000000000u) o[0] = i; }\n";

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    @autoreleasepool {
        NSString *kind = @(argv[1]);
        double seconds = argc > 2 ? atof(argv[2]) : 10;
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        NSError *err = nil;
        id<MTLLibrary> lib = [dev newLibraryWithSource:SOURCE options:nil error:&err];
        id<MTLFunction> fn = [lib newFunctionWithName:kind];
        if (!fn) { fprintf(stderr, "%s\n", err.description.UTF8String); return 3; }
        id<MTLComputePipelineState> pipe = [dev newComputePipelineStateWithFunction:fn error:&err];
        id<MTL4CommandQueue> queue = [dev newMTL4CommandQueue];
        id<MTLBuffer> in = [dev newBufferWithLength:512u << 20 options:MTLResourceStorageModeShared];
        id<MTLBuffer> out = [dev newBufferWithLength:4u << 20 options:MTLResourceStorageModeShared];
        memset(in.contents, 1, in.length);
        MTLResidencySetDescriptor *rd = [MTLResidencySetDescriptor new];
        id<MTLResidencySet> set = [dev newResidencySetWithDescriptor:rd error:&err];
        [set addAllocation:in];
        [set addAllocation:out];
        [set commit];
        [queue addResidencySet:set];
        MTL4ArgumentTableDescriptor *td = [MTL4ArgumentTableDescriptor new];
        td.maxBufferBindCount = 2;
        id<MTL4ArgumentTable> table = [dev newArgumentTableWithDescriptor:td error:&err];
        [table setAddress:in.gpuAddress atIndex:0];
        [table setAddress:out.gpuAddress atIndex:1];
        id<MTL4CommandAllocator> memory = [dev newCommandAllocator];
        id<MTL4CommandBuffer> cb = [dev newCommandBuffer];
        id<MTLSharedEvent> done = [dev newSharedEvent];
        uint64_t turn = 0;
        if (!pipe || !queue || !set || !table || !memory || !cb || !done) { fprintf(stderr, "no Metal 4: %s\n", err.description.UTF8String); return 3; }
        NSDate *end = [NSDate dateWithTimeIntervalSinceNow:seconds];
        while (end.timeIntervalSinceNow > 0) {
            @autoreleasepool {
                [memory reset];
                [cb beginCommandBufferWithAllocator:memory];
                id<MTL4ComputeCommandEncoder> e = [cb computeCommandEncoder];
                e.label = [@"step-" stringByAppendingString:kind];
                [e setComputePipelineState:pipe];
                [e setArgumentTable:table];
                if ([kind isEqual:@"launch"])
                    [e dispatchThreadgroups:MTLSizeMake(1 << 22, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)];
                else
                    [e dispatchThreads:MTLSizeMake(1 << 18, 1, 1) threadsPerThreadgroup:MTLSizeMake(256, 1, 1)];
                [e endEncoding];
                [cb endCommandBuffer];
                [queue commit:&cb count:1];
                [queue signalEvent:done value:++turn];
                if (![done waitUntilSignaledValue:turn timeoutMS:10000]) { fprintf(stderr, "the GPU did not answer in 10 s\n"); return 4; }
                if (turn == 20) { puts("ready"); fflush(stdout); } // the load runs: the GPU has done twenty turns of it
            }
        }
    }
    return 0;
}
