//! Metal adapter for framediff.
//!
//! - [`format_of`] maps a Metal pixel format to a framediff [`Format`].
//! - [`read_texture`] copies a texture (any storage mode) into CPU memory, blocking until the GPU has finished.
//! - [`record_texture`] does that and records the result in a pass.
//!
//! Reading back stalls the GPU: it is a tool for test and regression runs, not for a frame you are timing. GPU times
//! of command buffers are taken with `metalbits::metal::gpu_time` (that crate owns GPU timestamps); read the targets
//! in a separate step.

#![cfg(target_os = "macos")]

use framediff::{Format, PassWriter};
use objc2::rc::Retained;
use objc2::runtime::ProtocolObject;
use objc2_metal::*;
use std::io;

/// Pixels read back from a texture.
pub struct Image {
    pub format: Format,
    pub width: u32,
    pub height: u32,
    pub row_bytes: usize,
    pub data: Vec<u8>,
}

pub fn format_of(pf: MTLPixelFormat) -> Option<Format> {
    Some(match pf {
        MTLPixelFormat::R8Unorm => Format::R8,
        MTLPixelFormat::RG8Unorm => Format::Rg8,
        MTLPixelFormat::RGBA8Unorm => Format::Rgba8,
        MTLPixelFormat::BGRA8Unorm => Format::Bgra8,
        MTLPixelFormat::R16Float => Format::R16F,
        MTLPixelFormat::RGBA16Float => Format::Rgba16F,
        MTLPixelFormat::R32Float => Format::R32F,
        MTLPixelFormat::RGBA32Float => Format::Rgba32F,
        _ => return None,
    })
}

/// Copies mip 0, slice 0 of `tex` into CPU memory. Blocks until done.
pub fn read_texture(queue: &ProtocolObject<dyn MTLCommandQueue>, tex: &ProtocolObject<dyn MTLTexture>) -> io::Result<Image> {
    let format = format_of(tex.pixelFormat()).ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, format!("pixel format {:?} is not supported", tex.pixelFormat())))?;
    let (w, h) = (tex.width(), tex.height());
    let row_bytes = (w * format.bytes_per_pixel()).div_ceil(16) * 16;
    let dev = queue.device();
    let buf: Retained<ProtocolObject<dyn MTLBuffer>> = dev
        .newBufferWithLength_options(row_bytes * h, MTLResourceOptions::StorageModeShared)
        .ok_or_else(|| io::Error::new(io::ErrorKind::OutOfMemory, "newBuffer failed"))?;
    let cb = queue.commandBuffer().ok_or_else(|| io::Error::other("no command buffer"))?;
    let blit = cb.blitCommandEncoder().ok_or_else(|| io::Error::other("no blit encoder"))?;
    unsafe {
        blit.copyFromTexture_sourceSlice_sourceLevel_sourceOrigin_sourceSize_toBuffer_destinationOffset_destinationBytesPerRow_destinationBytesPerImage(
            tex,
            0,
            0,
            MTLOrigin { x: 0, y: 0, z: 0 },
            MTLSize { width: w, height: h, depth: 1 },
            &buf,
            0,
            row_bytes,
            row_bytes * h,
        );
    }
    blit.endEncoding();
    cb.commit();
    cb.waitUntilCompleted();
    if cb.status() != MTLCommandBufferStatus::Completed {
        return Err(io::Error::other("readback command buffer failed"));
    }
    // SAFETY: the buffer is shared storage of `row_bytes * h` bytes and the GPU is done with it.
    let data = unsafe { std::slice::from_raw_parts(buf.contents().as_ptr() as *const u8, row_bytes * h) }.to_vec();
    Ok(Image { format, width: w as u32, height: h as u32, row_bytes, data })
}

/// Reads `tex` back and records it as target `name` of `pass`.
pub fn record_texture(pass: &mut PassWriter<'_, '_>, name: &str, queue: &ProtocolObject<dyn MTLCommandQueue>, tex: &ProtocolObject<dyn MTLTexture>) -> io::Result<()> {
    let img = read_texture(queue, tex)?;
    pass.target(name, img.format, img.width, img.height, img.row_bytes, &img.data)
}
