//! A registered capture sink receives the frames, passes, GPU times and targets the program reports, with no ring.
use probejack::capture::{CaptureSink, Target};
use probejack::{pj_gpu_time, pj_pass_begin, pj_pass_end, pj_target};
use std::sync::{Arc, Mutex};

#[derive(Default)]
struct Log(Mutex<Vec<String>>);
struct S(Arc<Log>);

impl CaptureSink for S {
    fn frame_begin(&self, n: u64) {
        self.0 .0.lock().unwrap().push(format!("fb {n}"));
    }
    fn frame_end(&self, n: u64) {
        self.0 .0.lock().unwrap().push(format!("fe {n}"));
    }
    fn pass(&self, begin: bool, name: &str) {
        self.0 .0.lock().unwrap().push(format!("pass {} {name}", begin as u8));
    }
    fn gpu_time(&self, pass: &str, ns: u64) {
        self.0 .0.lock().unwrap().push(format!("gpu {pass} {ns}"));
    }
    fn target(&self, t: &Target<'_>) {
        self.0 .0.lock().unwrap().push(format!("target f{} {} {} {}x{} rb{} len{}", t.frame, t.name, t.format, t.width, t.height, t.row_bytes, t.data.len()));
    }
    fn finish(&self) {
        self.0 .0.lock().unwrap().push("finish".into());
    }
}

#[test]
fn sink_sees_what_the_call_sites_report() {
    assert_eq!(probejack::level(), 0);
    let log = Arc::new(Log::default());
    // Not registered yet: nothing is evaluated.
    let evaluated = std::cell::Cell::new(false);
    pj_target!("t", "rgba8", 2, 2, 8, { evaluated.set(true); &[0u8; 16][..] });
    assert!(!evaluated.get());
    probejack::capture::set_sink(Box::new(S(log.clone())));
    assert_eq!(probejack::level(), probejack::level::CAPTURE);
    probejack::frame_begin(7);
    pj_pass_begin!("shadow");
    pj_target!("depth", "r32f", 2, 2, 8, &[1u8; 16][..]);
    pj_pass_end!("shadow");
    pj_gpu_time!("shadow", 500);
    probejack::frame_end(7);
    probejack::shutdown();
    let got = log.0.lock().unwrap().clone();
    assert_eq!(
        got,
        vec!["fb 7", "pass 1 shadow", "target f7 depth r32f 2x2 rb8 len16", "pass 0 shadow", "gpu shadow 500", "fe 7", "finish"]
    );
}
