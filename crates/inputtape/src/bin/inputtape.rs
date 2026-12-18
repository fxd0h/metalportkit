//! `inputtape`: look at, cut and trim input tapes.
//!
//! ```text
//! inputtape info  FILE
//! inputtape cut   FILE --from N [--to N] [--wall] [--phase NAME] [-o OUT]
//! inputtape trim  FILE [--margin FRAMES] [-o OUT]
//! inputtape walk  FILE [--step N] [--wall] [--phase NAME]
//! ```
use inputtape::{cut, info, trim, Align, CutSpec, Tape};
use std::process::exit;

fn die(msg: &str) -> ! {
    eprintln!("inputtape: {msg}");
    exit(2)
}

fn usage() -> ! {
    eprintln!("usage: inputtape info FILE | cut FILE --from N [--to N] [--wall] [--phase NAME] [-o OUT] | trim FILE [--margin N] [-o OUT] | walk FILE [--step N] [--wall] [--phase NAME]");
    exit(2)
}

fn load(path: &str) -> Tape {
    let text = std::fs::read_to_string(path).unwrap_or_else(|e| die(&format!("{path}: {e}")));
    Tape::parse(&text).unwrap_or_else(|e| die(&format!("{path}: {e}")))
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (Some(cmd), Some(file)) = (args.first(), args.get(1)) else { usage() };
    let mut from = 0u64;
    let mut to = None;
    let mut step = 60u64;
    let mut margin = 0u64;
    let mut align = Align::Frame;
    let mut phase = None;
    let mut out = None;
    let mut i = 2;
    let val = |i: usize| args.get(i + 1).unwrap_or_else(|| die("missing value"));
    let num = |s: &str| s.parse::<u64>().unwrap_or_else(|_| die(&format!("not a number: {s}")));
    while i < args.len() {
        match args[i].as_str() {
            "--from" => { from = num(val(i)); i += 1 }
            "--to" => { to = Some(num(val(i))); i += 1 }
            "--step" => { step = num(val(i)).max(1); i += 1 }
            "--margin" => { margin = num(val(i)); i += 1 }
            "--phase" => { phase = Some(val(i).clone()); i += 1 }
            "-o" => { out = Some(val(i).clone()); i += 1 }
            "--wall" => align = Align::Wall,
            other => die(&format!("unknown option {other}")),
        }
        i += 1;
    }
    let tape = load(file);
    let emit = |t: Tape| match &out {
        Some(p) => std::fs::write(p, t.to_text()).unwrap_or_else(|e| die(&format!("{p}: {e}"))),
        None => print!("{}", t.to_text()),
    };
    match cmd.as_str() {
        "info" => print!("{}", info(&tape)),
        "cut" => emit(cut(&tape, &CutSpec { align, phase, from, to }).unwrap_or_else(|e| die(&e.to_string()))),
        "trim" => emit(trim(&tape, margin)),
        "walk" => {
            // One block per phase: the cursor is (phase, frames or microseconds since the phase began).
            let step = if align == Align::Wall { step * 1000 } else { step };
            for (id, name) in tape.phase_names() {
                if phase.as_deref().is_some_and(|p| p != name) {
                    continue;
                }
                let end = tape.lines.iter().filter(|l| l.stamp().phase == id).map(|l| match align {
                    Align::Frame => l.stamp().phase_frame,
                    Align::Wall => l.stamp().phase_wall_us,
                }).max();
                let Some(end) = end else { continue };
                println!("# phase {id} {name}");
                let mut n = 0;
                while n <= end {
                    let s = tape.at(align, (id, n));
                    let pads: Vec<String> = s.pads.iter().map(|(i, p)| format!("pad{i}:{:x}", p.buttons)).collect();
                    println!("{n:>8}  {}  keys:{}  mouse:{}", pads.join(" "), s.keys.len(), s.mouse.map_or("-".into(), |m| format!("{:x}", m.buttons)));
                    n += step;
                }
            }
        }
        _ => usage(),
    }
}
