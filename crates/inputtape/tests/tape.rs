use inputtape::*;

fn ck(frame: u64, wall_us: u64) -> Clock { Clock { frame, wall_us } }

struct Lcg(u64);
impl Lcg {
    fn next(&mut self) -> u64 { self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407); self.0 >> 33 }
    fn f(&mut self) -> f32 { (self.next() % 2001) as f32 / 1000.0 - 1.0 }
}

fn record(seed: u64, frames: u64) -> String {
    let mut r = Lcg(seed);
    let mut rec = Recorder::new(Vec::new(), ck(0, 0)).unwrap();
    for f in 1..=frames {
        let now = ck(f, f * 16_667 + r.next() % 50);
        if f == 40 { rec.phase(now, "level one").unwrap(); }
        if f == 90 { rec.phase(now, "boss").unwrap(); }
        if r.next() % 5 == 0 {
            let p = PadState { buttons: (r.next() % 16) as u32, left_trigger: 0.0, right_trigger: (r.next() % 2) as f32, left_x: r.f(), left_y: r.f(), right_x: 0.0, right_y: 0.0 };
            rec.pad(now, (r.next() % 2) as u8, &p).unwrap();
        }
        if r.next() % 9 == 0 {
            let k: Vec<KeyState> = (0..(r.next() % 3)).map(|i| KeyState { code: 65 + i as u32, scan: i as u32, ch: 97, dead: false }).collect();
            rec.keys(now, &k).unwrap();
        }
        if r.next() % 7 == 0 {
            rec.mouse(now, &MouseState { buttons: (r.next() % 3) as u32, x: r.f() * 100.0, y: r.f() * 100.0, wheel_x: 0.0, wheel_y: (r.next() % 4) as f32 }).unwrap();
        }
    }
    String::from_utf8(rec.into_inner()).unwrap()
}

#[test]
fn text_round_trip_is_exact() {
    let text = record(1, 150);
    let tape = Tape::parse(&text).unwrap();
    assert_eq!(tape.to_text(), text);
    assert_eq!(Tape::parse(&tape.to_text()).unwrap(), tape);
}

#[test]
fn unchanged_state_writes_nothing() {
    let mut rec = Recorder::new(Vec::new(), ck(0, 0)).unwrap();
    let p = PadState { buttons: 1, ..Default::default() };
    assert!(rec.pad(ck(1, 10), 0, &p).unwrap());
    assert!(!rec.pad(ck(2, 20), 0, &p).unwrap());
    assert!(!rec.keys(ck(2, 20), &[]).unwrap());
    assert!(rec.pad(ck(3, 30), 1, &p).unwrap());
}

#[test]
fn replay_aligns_by_frame_across_different_start_times() {
    let tape = Tape::parse(&record(2, 150)).unwrap();
    // Reference answers straight from the tape.
    let want = tape.at(Align::Frame, (2, 7));
    // A replay whose host reached the "boss" phase at frame 5000 and runs at another speed.
    let mut r = Replayer::new(tape, Align::Frame, ck(0, 0));
    assert!(r.begin_phase("level_one", ck(1000, 0)));
    assert!(r.begin_phase("boss", ck(5000, 123)));
    assert!(!r.begin_phase("nope", ck(5001, 0)));
    assert_eq!(r.step(ck(5007, 999_999_999)), &want);
}

#[test]
fn replay_by_wall_time_ignores_frame_count() {
    let tape = Tape::parse(&record(3, 150)).unwrap();
    let want = tape.at(Align::Wall, (1, 300_000));
    let mut r = Replayer::new(tape, Align::Wall, ck(0, 0));
    r.begin_phase("level_one", ck(77, 1_000_000));
    assert_eq!(r.step(ck(1, 1_300_000)), &want);
}

#[test]
fn replayer_forward_matches_random_access() {
    let tape = Tape::parse(&record(4, 150)).unwrap();
    let mut r = Replayer::new(tape.clone(), Align::Frame, ck(0, 0));
    for f in 0..39 {
        assert_eq!(r.step(ck(f, 0)), &tape.at(Align::Frame, (0, f)));
    }
    // going back restarts
    assert_eq!(r.step(ck(3, 0)), &tape.at(Align::Frame, (0, 3)));
}

fn neutral_eq(a: &Snapshot, b: &Snapshot) -> bool {
    let pads = |s: &Snapshot, i: u8| s.pads.get(&i).copied().unwrap_or_default();
    (0..2).all(|i| pads(a, i) == pads(b, i)) && a.keys == b.keys && a.mouse.map(|m| (m.buttons, m.x, m.y)) == b.mouse.map(|m| (m.buttons, m.x, m.y))
}

#[test]
fn cut_then_replay_equals_original_span() {
    for seed in 0..20 {
        let tape = Tape::parse(&record(seed, 150)).unwrap();
        for (from, to) in [(10u64, 60u64), (45, 120), (0, 30), (100, 150)] {
            let spec = CutSpec { align: Align::Frame, phase: None, from, to: Some(to) };
            let cutt = cut(&tape, &spec).unwrap();
            assert_eq!(Tape::parse(&cutt.to_text()).unwrap(), cutt);
            // The cut tape's phase 0 is the phase active at `from`: compare on absolute frames
            // by replaying with the right phase and offset.
            let active = tape.at(Align::Frame, (0, 0)); let _ = active;
            for f in from..to {
                let abs_phase = if f >= 90 { 2 } else if f >= 40 { 1 } else { 0 };
                let from_phase = if from >= 90 { 2 } else if from >= 40 { 1 } else { 0 };
                let phase_start = [0u64, 40, 90][abs_phase];
                let original = tape.at(Align::Frame, (abs_phase as u32, f - phase_start));
                // In the cut tape the starting phase restarts at the cut, later phases keep their own clocks.
                let cursor = if abs_phase == from_phase { (from_phase as u32, f - from) } else { (abs_phase as u32, f - phase_start) };
                let got = cutt.at(Align::Frame, cursor);
                assert!(neutral_eq(&original, &got), "seed {seed} cut {from}..{to} frame {f}: {original:?} vs {got:?}");
            }
        }
    }
}

#[test]
fn cut_by_phase_keeps_only_that_phase() {
    let tape = Tape::parse(&record(5, 150)).unwrap();
    let spec = CutSpec { align: Align::Frame, phase: Some("boss".into()), from: 5, to: Some(30) };
    let c = cut(&tape, &spec).unwrap();
    assert_eq!(c.phase_names().len(), 2);
    for f in 5..30 {
        let a = tape.at(Align::Frame, (2, f));
        let b = c.at(Align::Frame, (2, f - 5));
        assert!(neutral_eq(&a, &b), "frame {f}");
    }
    assert!(c.lines.iter().all(|l| l.stamp().phase == 2));
    assert_eq!(cut(&tape, &CutSpec { phase: Some("x".into()), ..spec.clone() }), Err(CutError::UnknownPhase("x".into())));
    assert_eq!(cut(&tape, &CutSpec { from: 9, to: Some(9), ..spec }), Err(CutError::EmptyRange));
}

#[test]
fn trim_drops_idle_start() {
    let mut rec = Recorder::new(Vec::new(), ck(0, 0)).unwrap();
    rec.pad(ck(0, 0), 0, &PadState::default()).unwrap();
    rec.event(ck(5, 50), "loaded", 1).unwrap();
    rec.pad(ck(100, 1000), 0, &PadState { buttons: 1, ..Default::default() }).unwrap();
    rec.pad(ck(130, 1300), 0, &PadState::default()).unwrap();
    let tape = Tape::parse(&String::from_utf8(rec.into_inner()).unwrap()).unwrap();
    let t = trim(&tape, 10);
    assert_eq!(info(&t).last_frame, 40);
    assert_eq!(t.at(Align::Frame, (0, 10)).pads[&0].buttons, 1);
    assert_eq!(t.at(Align::Frame, (0, 0)).pads[&0].buttons, 0);
}

#[test]
fn config_prefix_is_the_hosts() {
    let c = Config::from_lookup("MYAPP_INPUT", |k| match k {
        "MYAPP_INPUT_REPLAY" => Some("a.tape".into()),
        "MYAPP_INPUT_ALIGN" => Some("wall".into()),
        _ => None,
    });
    assert_eq!(c, Config { record: None, replay: Some("a.tape".into()), align: Align::Wall });
}

#[test]
fn bad_line_reports_its_number() {
    let e = Tape::parse("# inputtape 2\nP 1 0 1 1 1 0 zz 0 0 0 0 0 0\n").unwrap_err();
    assert_eq!(e.line, 2);
}
