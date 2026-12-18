// Minimal reproducer for saving a Metal 4 pipeline archive with MTL4PipelineDataSetSerializer.
//
//   clang -fobjc-arc -framework Metal -framework Foundation repro.m -o repro
//   ./repro sync                       compile one at a time on this thread, then save      -> save=1
//   ./repro threads 8                  compile on 8 threads (blocking calls), then save     -> save=1
//   ./repro sync 4 descriptors         serializer configured with CaptureDescriptors only   -> save=0, no error
//   ./repro sync 4 both                CaptureDescriptors | CaptureBinaries                 -> save=0, no error
//   ./repro async 4                    completion-handler compiles with CaptureBinaries     -> may crash (SIGSEGV)
//   TWICE=1 ./repro sync 4            a second flush straight after the first                -> "Nothing to serialize"
//   ./repro sync 4 nocompiler          pipelines made without the serializer's compiler     -> "Nothing to serialize"
//
// Output: one line `mode N config save=<0|1> err=<...> size=<bytes>`. The archive is written to ./out/.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv) {
  @autoreleasepool {
    NSString *mode = argc > 1 ? @(argv[1]) : @"sync";
    int n = argc > 2 ? atoi(argv[2]) : 4;
    NSString *config = argc > 3 ? @(argv[3]) : @"binaries";
    id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
    if (!dev) { fprintf(stderr, "no Metal device\n"); return 2; }

    // N small kernels with distinct bodies, so each is a distinct pipeline.
    NSMutableString *src = [NSMutableString stringWithString:@"#include <metal_stdlib>\nusing namespace metal;\n"];
    for (int i = 0; i < n; i++)
      [src appendFormat:@"kernel void k%d(device uint *o [[buffer(0)]], uint i [[thread_position_in_grid]]) { o[i] = %uu + uint(%uul & 0u); }\n", i, i, arc4random()];
    NSError *err = nil;
    id<MTLLibrary> lib = [dev newLibraryWithSource:src options:nil error:&err];
    if (!lib) { fprintf(stderr, "library: %s\n", err.description.UTF8String); return 3; }

    MTL4PipelineDataSetSerializerDescriptor *sd = [MTL4PipelineDataSetSerializerDescriptor new];
    if ([config isEqual:@"descriptors"]) sd.configuration = MTL4PipelineDataSetSerializerConfigurationCaptureDescriptors;
    else if ([config isEqual:@"both"]) sd.configuration = MTL4PipelineDataSetSerializerConfigurationCaptureDescriptors | MTL4PipelineDataSetSerializerConfigurationCaptureBinaries;
    else sd.configuration = MTL4PipelineDataSetSerializerConfigurationCaptureBinaries;
    id<MTL4PipelineDataSetSerializer> ser = [dev newPipelineDataSetSerializerWithDescriptor:sd];

    MTL4CompilerDescriptor *cd = [MTL4CompilerDescriptor new];
    if (![config isEqual:@"nocompiler"]) cd.pipelineDataSetSerializer = ser;
    id<MTL4Compiler> comp = [dev newCompilerWithDescriptor:cd error:&err];
    if (!comp) { fprintf(stderr, "compiler: %s\n", err.description.UTF8String); return 4; }

    NSMutableArray *keep = [NSMutableArray array];   // descriptors and pipelines stay alive until the save
    dispatch_group_t g = dispatch_group_create();
    for (int i = 0; i < n; i++) {
      MTL4LibraryFunctionDescriptor *f = [MTL4LibraryFunctionDescriptor new];
      f.name = [NSString stringWithFormat:@"k%d", i];
      f.library = lib;
      MTL4ComputePipelineDescriptor *d = [MTL4ComputePipelineDescriptor new];
      d.computeFunctionDescriptor = f;
      [keep addObject:d];
      if ([mode isEqual:@"async"]) {
        dispatch_group_enter(g);
        [comp newComputePipelineStateWithDescriptor:d compilerTaskOptions:nil
                                  completionHandler:^(id<MTLComputePipelineState> p, NSError *e) {
          if (p) @synchronized(keep) { [keep addObject:p]; }
          dispatch_group_leave(g);
        }];
      } else if ([mode isEqual:@"threads"]) {
        dispatch_group_async(g, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
          NSError *e = nil;
          id<MTLComputePipelineState> p = [comp newComputePipelineStateWithDescriptor:d compilerTaskOptions:nil error:&e];
          if (p) @synchronized(keep) { [keep addObject:p]; }
        });
      } else {
        NSError *e = nil;
        id<MTLComputePipelineState> p = [comp newComputePipelineStateWithDescriptor:d compilerTaskOptions:nil error:&e];
        if (p) [keep addObject:p];
      }
    }
    dispatch_group_wait(g, DISPATCH_TIME_FOREVER);

    [[NSFileManager defaultManager] createDirectoryAtPath:@"out" withIntermediateDirectories:YES attributes:nil error:nil];
    NSURL *url = [NSURL fileURLWithPath:[NSString stringWithFormat:@"out/%@-%@-%d.mtl4archive", mode, config, getpid()]];
    err = nil;
    BOOL ok = [ser serializeAsArchiveAndFlushToURL:url error:&err];
    unsigned long long size = [[[NSFileManager defaultManager] attributesOfItemAtPath:url.path error:nil] fileSize];
    if (getenv("TWICE")) {   // a second flush right after the first, with nothing new compiled
      NSError *e2 = nil;
      BOOL ok2 = [ser serializeAsArchiveAndFlushToURL:[NSURL fileURLWithPath:@"out/second.mtl4archive"] error:&e2];
      printf("second flush: save=%d err=%s\n", ok2, e2 ? e2.localizedDescription.UTF8String : "-");
    }
    printf("%s %d %s save=%d err=%s size=%llu\n", mode.UTF8String, n, config.UTF8String, ok, err ? err.description.UTF8String : "-", size);
    return ok ? 0 : 1;
  }
}
