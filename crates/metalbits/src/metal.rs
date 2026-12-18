//! Real Metal bindings (objc2-metal): encoder wrappers around [`Filter`] and command-buffer tracking for the epoch clock.

use crate::clock::Sub;
use crate::encdedup::{Counts, Filter, Fixed};
use block2::RcBlock;
use objc2::runtime::ProtocolObject;
use objc2_metal::*;
use std::ptr::NonNull;
use std::sync::Mutex;

type Buf = ProtocolObject<dyn MTLBuffer>;

fn addr<T: ?Sized>(p: &T) -> u64 {
    p as *const T as *const u8 as u64
}

/// Ties `cb` to `sub`: the submission's number is held until `cb` completes (or fails). Call before `cb.commit()`.
/// Then drop `sub` (or keep it while you encode more command buffers of the same submission).
pub fn track(sub: &Sub, cb: &ProtocolObject<dyn MTLCommandBuffer>) {
    let landing = Mutex::new(Some(sub.committed()));
    let block = RcBlock::new(move |_cb: NonNull<ProtocolObject<dyn MTLCommandBuffer>>| {
        if let Some(l) = landing.lock().unwrap().take() {
            l.land();
        }
    });
    // SAFETY: the block is copied by Metal and called once on completion; it only touches the clock.
    unsafe { cb.addCompletedHandler(RcBlock::as_ptr(&block)) };
}

/// Start and end GPU timestamps of a completed command buffer in nanoseconds (`GPUStartTime`, `GPUEndTime`), or `None`
/// if the driver gave none. This crate owns GPU timestamps; the host passes the values on (to `probejack`'s
/// `pj_gpu_time!` or to a run writer) and never judges them here.
pub fn gpu_time(cb: &ProtocolObject<dyn MTLCommandBuffer>) -> Option<(u64, u64)> {
    let (s, e) = (cb.GPUStartTime(), cb.GPUEndTime());
    (e > s && s > 0.0).then(|| ((s * 1.0e9) as u64, (e * 1.0e9) as u64))
}

/// GPU time of a completed command buffer in milliseconds (`end - start` of [`gpu_time`]).
pub fn gpu_ms(cb: &ProtocolObject<dyn MTLCommandBuffer>) -> Option<f64> {
    gpu_time(cb).map(|(s, e)| (e - s) as f64 / 1.0e6)
}

/// A render encoder behind a [`Filter`]. Draws go to [`inner`](Self::inner) unfiltered.
///
/// The buffer and bytes calls are `unsafe` for the reasons the underlying Metal calls are: indices and offsets are not
/// bounds-checked and the buffer must stay alive and synchronised while in use.
pub struct RenderDedup<'a> {
    enc: &'a ProtocolObject<dyn MTLRenderCommandEncoder>,
    f: Filter,
}

const VERTEX: usize = 0;
const FRAGMENT: usize = 1;

impl<'a> RenderDedup<'a> {
    pub fn new(enc: &'a ProtocolObject<dyn MTLRenderCommandEncoder>) -> Self {
        RenderDedup { enc, f: Filter::new() }
    }
    /// The real encoder, for draws, barriers, textures and everything not filtered.
    pub fn inner(&self) -> &ProtocolObject<dyn MTLRenderCommandEncoder> {
        self.enc
    }
    pub fn counts(&self) -> Counts {
        self.f.counts()
    }
    pub fn set_pipeline(&self, p: &ProtocolObject<dyn MTLRenderPipelineState>) {
        if !self.f.pipeline(addr(p)) {
            self.enc.setRenderPipelineState(p)
        }
    }
    pub fn set_cull_mode(&self, m: MTLCullMode) {
        if !self.f.fixed(Fixed::Cull, [m.0 as u64, 0, 0, 0, 0, 0]) {
            self.enc.setCullMode(m)
        }
    }
    pub fn set_front_facing_winding(&self, w: MTLWinding) {
        if !self.f.fixed(Fixed::Winding, [w.0 as u64, 0, 0, 0, 0, 0]) {
            self.enc.setFrontFacingWinding(w)
        }
    }
    pub fn set_triangle_fill_mode(&self, m: MTLTriangleFillMode) {
        if !self.f.fixed(Fixed::FillMode, [m.0 as u64, 0, 0, 0, 0, 0]) {
            self.enc.setTriangleFillMode(m)
        }
    }
    pub fn set_depth_clip_mode(&self, m: MTLDepthClipMode) {
        if !self.f.fixed(Fixed::DepthClip, [m.0 as u64, 0, 0, 0, 0, 0]) {
            self.enc.setDepthClipMode(m)
        }
    }
    pub fn set_depth_bias(&self, bias: f32, slope: f32, clamp: f32) {
        if !self.f.fixed(Fixed::DepthBias, [bias.to_bits() as u64, slope.to_bits() as u64, clamp.to_bits() as u64, 0, 0, 0]) {
            self.enc.setDepthBias_slopeScale_clamp(bias, slope, clamp)
        }
    }
    pub fn set_depth_stencil_state(&self, s: Option<&ProtocolObject<dyn MTLDepthStencilState>>) {
        if !self.f.fixed(Fixed::DepthStencil, [s.map_or(0, addr), 0, 0, 0, 0, 0]) {
            self.enc.setDepthStencilState(s)
        }
    }
    pub fn set_stencil_reference(&self, v: u32) {
        if !self.f.fixed(Fixed::StencilRef, [v as u64, 0, 0, 0, 0, 0]) {
            self.enc.setStencilReferenceValue(v)
        }
    }
    pub fn set_blend_color(&self, r: f32, g: f32, b: f32, a: f32) {
        let w = [r.to_bits() as u64, g.to_bits() as u64, b.to_bits() as u64, a.to_bits() as u64, 0, 0];
        if !self.f.fixed(Fixed::BlendColor, w) {
            self.enc.setBlendColorRed_green_blue_alpha(r, g, b, a)
        }
    }
    pub fn set_viewport(&self, v: MTLViewport) {
        let w = [v.originX.to_bits(), v.originY.to_bits(), v.width.to_bits(), v.height.to_bits(), v.znear.to_bits(), v.zfar.to_bits()];
        if !self.f.fixed(Fixed::Viewport, w) {
            self.enc.setViewport(v)
        }
    }
    pub fn set_scissor(&self, r: MTLScissorRect) {
        if !self.f.fixed(Fixed::Scissor, [r.x as u64, r.y as u64, r.width as u64, r.height as u64, 0, 0]) {
            self.enc.setScissorRect(r)
        }
    }
    /// # Safety
    /// As `setVertexBuffer:offset:atIndex:`.
    pub unsafe fn set_vertex_buffer(&self, b: Option<&Buf>, offset: usize, index: usize) {
        if !self.f.buffer(VERTEX, index, b.map_or(0, addr), offset as u64) {
            unsafe { self.enc.setVertexBuffer_offset_atIndex(b, offset, index) }
        }
    }
    /// # Safety
    /// As `setFragmentBuffer:offset:atIndex:`.
    pub unsafe fn set_fragment_buffer(&self, b: Option<&Buf>, offset: usize, index: usize) {
        if !self.f.buffer(FRAGMENT, index, b.map_or(0, addr), offset as u64) {
            unsafe { self.enc.setFragmentBuffer_offset_atIndex(b, offset, index) }
        }
    }
    pub fn set_vertex_bytes(&self, bytes: &[u8], index: usize) {
        if !self.f.bytes(VERTEX, index, bytes) {
            // SAFETY: `bytes` is a live slice; Metal copies it.
            unsafe { self.enc.setVertexBytes_length_atIndex(NonNull::new(bytes.as_ptr() as *mut _).unwrap(), bytes.len(), index) }
        }
    }
    pub fn set_fragment_bytes(&self, bytes: &[u8], index: usize) {
        if !self.f.bytes(FRAGMENT, index, bytes) {
            // SAFETY: as above.
            unsafe { self.enc.setFragmentBytes_length_atIndex(NonNull::new(bytes.as_ptr() as *mut _).unwrap(), bytes.len(), index) }
        }
    }
}

/// A compute encoder behind a [`Filter`]. Dispatches go to [`inner`](Self::inner) unfiltered.
pub struct ComputeDedup<'a> {
    enc: &'a ProtocolObject<dyn MTLComputeCommandEncoder>,
    f: Filter,
}

impl<'a> ComputeDedup<'a> {
    pub fn new(enc: &'a ProtocolObject<dyn MTLComputeCommandEncoder>) -> Self {
        ComputeDedup { enc, f: Filter::new() }
    }
    pub fn inner(&self) -> &ProtocolObject<dyn MTLComputeCommandEncoder> {
        self.enc
    }
    pub fn counts(&self) -> Counts {
        self.f.counts()
    }
    pub fn set_pipeline(&self, p: &ProtocolObject<dyn MTLComputePipelineState>) {
        if !self.f.pipeline(addr(p)) {
            self.enc.setComputePipelineState(p)
        }
    }
    /// # Safety
    /// As `setBuffer:offset:atIndex:`.
    pub unsafe fn set_buffer(&self, b: Option<&Buf>, offset: usize, index: usize) {
        if !self.f.buffer(0, index, b.map_or(0, addr), offset as u64) {
            unsafe { self.enc.setBuffer_offset_atIndex(b, offset, index) }
        }
    }
    pub fn set_bytes(&self, bytes: &[u8], index: usize) {
        if !self.f.bytes(0, index, bytes) {
            // SAFETY: `bytes` is a live slice; Metal copies it.
            unsafe { self.enc.setBytes_length_atIndex(NonNull::new(bytes.as_ptr() as *mut _).unwrap(), bytes.len(), index) }
        }
    }
}
