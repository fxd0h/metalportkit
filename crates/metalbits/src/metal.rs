//! Metal 4 bindings (objc2-metal): encoder and argument table wrappers around [`Filter`] and submission tracking for the
//! epoch clock. Needs macOS 26 at run time (`MTLGPUFamily::Metal4`). There is no Metal 3 path: a Metal 3 command buffer
//! does not fit these types.

use crate::clock::Sub;
use crate::encdedup::{Counts, Filter, Fixed};
use block2::RcBlock;
use objc2::runtime::ProtocolObject;
use objc2_metal::*;
use std::ptr::NonNull;
use std::sync::Mutex;

fn addr<T: ?Sized>(p: &T) -> u64 {
    p as *const T as *const u8 as u64
}

/// Ties the commit made with `options` to `sub`: the submission's number is held until its feedback arrives (the GPU is
/// done, or it failed). Call before `queue.commit:count:options:`. Then drop `sub` (or keep it while you encode more).
pub fn track(sub: &Sub, options: &MTL4CommitOptions) {
    let landing = Mutex::new(Some(sub.committed()));
    let block = RcBlock::new(move |_f: NonNull<ProtocolObject<dyn MTL4CommitFeedback>>| {
        if let Some(l) = landing.lock().unwrap().take() {
            l.land();
        }
    });
    // SAFETY: the block is copied by Metal and called once per commit; it only touches the clock.
    unsafe { options.addFeedbackHandler(RcBlock::as_ptr(&block)) };
}

/// Start and end GPU timestamps of a commit in nanoseconds, from its feedback, or `None` if the driver gave none. This
/// crate owns GPU timestamps; the host passes the values on (to `probejack`'s `pj_gpu_time!` or to a run writer) and
/// never judges them here.
pub fn gpu_time(feedback: &ProtocolObject<dyn MTL4CommitFeedback>) -> Option<(u64, u64)> {
    let (s, e) = (feedback.GPUStartTime(), feedback.GPUEndTime());
    (e > s && s > 0.0).then(|| ((s * 1.0e9) as u64, (e * 1.0e9) as u64))
}

/// GPU time of a commit in milliseconds (`end - start` of [`gpu_time`]).
pub fn gpu_ms(feedback: &ProtocolObject<dyn MTL4CommitFeedback>) -> Option<f64> {
    gpu_time(feedback).map(|(s, e)| (e - s) as f64 / 1.0e6)
}

/// A render encoder behind a [`Filter`]. Draws go to [`inner`](Self::inner) unfiltered.
/// Metal 4 binds resources through argument tables: filter those with [`ArgumentDedup`].
pub struct RenderDedup<'a> {
    enc: &'a ProtocolObject<dyn MTL4RenderCommandEncoder>,
    f: Filter,
}

impl<'a> RenderDedup<'a> {
    pub fn new(enc: &'a ProtocolObject<dyn MTL4RenderCommandEncoder>) -> Self {
        RenderDedup { enc, f: Filter::new() }
    }
    /// The real encoder, for draws, barriers, textures and everything not filtered.
    pub fn inner(&self) -> &ProtocolObject<dyn MTL4RenderCommandEncoder> {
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
}

/// A compute encoder behind a [`Filter`]. Dispatches go to [`inner`](Self::inner) unfiltered.
pub struct ComputeDedup<'a> {
    enc: &'a ProtocolObject<dyn MTL4ComputeCommandEncoder>,
    f: Filter,
}

impl<'a> ComputeDedup<'a> {
    pub fn new(enc: &'a ProtocolObject<dyn MTL4ComputeCommandEncoder>) -> Self {
        ComputeDedup { enc, f: Filter::new() }
    }
    pub fn inner(&self) -> &ProtocolObject<dyn MTL4ComputeCommandEncoder> {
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
}

/// An argument table behind a [`Filter`]: an address already at its index is not written again. The table keeps its
/// bindings across encoders, so keep one wrapper for as long as the table and write the table only through it.
pub struct ArgumentDedup<'a> {
    table: &'a ProtocolObject<dyn MTL4ArgumentTable>,
    f: Filter,
}

impl<'a> ArgumentDedup<'a> {
    pub fn new(table: &'a ProtocolObject<dyn MTL4ArgumentTable>) -> Self {
        ArgumentDedup { table, f: Filter::new() }
    }
    pub fn inner(&self) -> &ProtocolObject<dyn MTL4ArgumentTable> {
        self.table
    }
    pub fn counts(&self) -> Counts {
        self.f.counts()
    }
    /// # Safety
    /// As `setAddress:atIndex:`: the index is not bounds-checked and the memory must stay alive, resident and
    /// synchronised while the GPU uses it.
    pub unsafe fn set_address(&self, address: u64, index: usize) {
        if !self.f.buffer(0, index, address, 0) {
            unsafe { self.table.setAddress_atIndex(address, index) }
        }
    }
}
