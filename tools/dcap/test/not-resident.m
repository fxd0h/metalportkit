// A real GPU fault, the smallest one known: a buffer copied into a Depth32Float_Stencil8 texture that is in no residency set.
//   not-resident          exit 4 when the restart is seen (kernel log), 0 when it is not
//   not-resident sound    the same copy with the texture resident: exit 0
// The queue's feedback carries no error and the end mark is written, so only the kernel log tells. An unmapped read or write from
// a kernel, and colour textures that are not resident, did not restart an M5 Max. ALONE: it restarts the GPU of the whole machine.
#import <Metal/Metal.h>
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <unistd.h>
#include "../mtl4run.h"
int main(int argc, char **argv)
{
    @autoreleasepool {
        int sound = argc > 1 && !strcmp(argv[1], "sound");
        m4_open();
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatDepth32Float_Stencil8 width:560 height:312 mipmapped:NO];
        d.storageMode = MTLStorageModePrivate; d.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
        id<MTLTexture> t = [dev newTextureWithDescriptor:d];
        id<MTLBuffer> b = [dev newBufferWithLength:560 * 312 options:MTLResourceStorageModeShared];
        if (!t || !b) m4_die("texture or buffer", nil);
        m4_what = "copy to the stencil plane";
        m4_run(m4_resident(sound ? @[b, t] : @[b]), ^(id<MTL4ComputeCommandEncoder> c) {
            [c copyFromBuffer:b sourceOffset:0 sourceBytesPerRow:560 sourceBytesPerImage:560 * 312 sourceSize:MTLSizeMake(560, 312, 1)
                    toTexture:t destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0) options:MTLBlitOptionStencilFromDepthStencil];
        });
        m4_ran_through();
    }
    return 0;
}
