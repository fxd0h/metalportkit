// cargo run --example record_replay
use inputtape::*;
fn main() {
    let ck = |f| Clock { frame: f, wall_us: f * 16_667 };
    let mut rec = Recorder::new(Vec::new(), ck(0)).unwrap();
    rec.phase(ck(30), "gameplay").unwrap();                       // the host says where it is
    rec.pad(ck(45), 0, &PadState { buttons: 1, left_x: 1.0, ..Default::default() }).unwrap();
    rec.pad(ck(80), 0, &PadState::default()).unwrap();
    let text = String::from_utf8(rec.into_inner()).unwrap();
    print!("{text}");

    // Later run: the host reached "gameplay" at frame 500 instead of 30.
    let mut rp = Replayer::new(Tape::parse(&text).unwrap(), Align::Frame, ck(0));
    rp.begin_phase("gameplay", ck(500));
    for f in [500, 514, 515, 549, 550] {
        println!("frame {f}: pad0 buttons = {:?}", rp.step(ck(f)).pads.get(&0).map(|p| p.buttons));
    }
}
