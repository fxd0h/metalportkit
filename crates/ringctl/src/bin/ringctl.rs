//! ringctl [-r RING|RUNDIR] [-t SECONDS] list | walk FILE | <command words>
//! The ring also from MPK_RINGCTL_RING; a folder means its ctl.ring. Exit 0 taken, 1 refused, 2 no answer.
//! walk: a line of the file is a command, `list`, or `wait frames N`, or `wait seconds S`; `#` comments. The first line not taken ends it.

use ringctl::{Client, Outcome};
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::{Duration, Instant};

fn wait(c: &Client, words: &[&str], limit: Duration) -> Outcome {
    let bad = || Outcome::Refused("{\"status\":\"refused\",\"why\":\"wait frames N | wait seconds S\"}".into());
    let n: f64 = match words.get(1).and_then(|v| v.parse().ok()) {
        Some(n) if (0.0..=1e6).contains(&n) && words.len() == 2 => n,
        _ => return bad(),
    };
    let (t0, f0) = (Instant::now(), c.frame());
    match words[0] {
        "seconds" => std::thread::sleep(Duration::from_secs_f64(n.min(3600.0))),
        "frames" => {
            let mut moved = Instant::now();
            let mut last = f0;
            while c.frame() < f0 + n as u64 {
                if c.frame() != last {
                    (last, moved) = (c.frame(), Instant::now());
                }
                if !c.alive() || moved.elapsed() > limit {
                    return Outcome::NoAnswer(format!("no frame for {} s at frame {last}", limit.as_secs()));
                }
                std::thread::sleep(Duration::from_millis(5));
            }
        }
        _ => return bad(),
    }
    Outcome::Taken(format!("{{\"status\":\"taken\",\"frame\":{f0},\"to_frame\":{},\"seconds\":{:.2}}}", c.frame(), t0.elapsed().as_secs_f64()))
}

fn walk(c: &Client, text: &str, limit: Duration) -> u8 {
    println!("step\tcommand\tanswer");
    let lines: Vec<&str> = text.lines().map(|l| l.split('#').next().unwrap_or("").trim()).filter(|l| !l.is_empty()).collect();
    // The last line, whatever happened: a list is done when the three are the same.
    let count = |sent: usize, answered: usize| println!("walk sent={sent} answered={answered} of={}", lines.len());
    for (i, line) in lines.iter().enumerate() {
        let w: Vec<&str> = line.split_whitespace().collect();
        // `list` is the tool's own, as on the command line: the program knows no such command.
        let o = match w[0] {
            "wait" => wait(c, &w[1..], limit),
            "list" if w.len() == 1 && c.alive() => {
                print!("{}", c.table());
                Outcome::Taken("{\"status\":\"taken\"}".into())
            }
            "list" if w.len() == 1 => Outcome::NoAnswer("the program is gone".into()),
            _ => c.send(line, limit),
        };
        println!("{}\t{line}\t{}", i + 1, o.line());
        if o.code() != 0 {
            // Refused is an answer, but the order was not done: it does not count as answered.
            count(i + 1, i);
            return o.code();
        }
    }
    count(lines.len(), lines.len());
    // A list without an order proves nothing.
    u8::from(lines.is_empty())
}

/// Variables that look as if they name a ring but are not the one read (an old name, a wrapper's own): said aloud, or the caller
/// takes the usage for an answer.
fn other_names(vars: impl Iterator<Item = (String, String)>) -> Vec<String> {
    let mut v: Vec<String> = vars.filter(|(k, v)| k != "MPK_RINGCTL_RING" && k.ends_with("RING") && !v.is_empty()).map(|(k, _)| k).collect();
    v.sort();
    v
}

fn main() -> ExitCode {
    let mut a: Vec<String> = std::env::args().skip(1).collect();
    let (mut ring, mut limit) = (std::env::var("MPK_RINGCTL_RING").ok(), 30.0);
    while a.len() > 1 && (a[0] == "-r" || a[0] == "-t") {
        if a[0] == "-r" {
            ring = Some(a[1].clone());
        } else {
            limit = a[1].parse().ok().filter(|t: &f64| (0.0..=3600.0).contains(t)).unwrap_or(limit);
        }
        a.drain(..2);
    }
    let Some(ring) = ring.filter(|_| !a.is_empty()) else {
        eprintln!("ringctl [-r RING|RUNDIR] [-t SECONDS] list | walk FILE | <command words>   (MPK_RINGCTL_RING)");
        if std::env::var_os("MPK_RINGCTL_RING").is_none() {
            for k in other_names(std::env::vars_os().filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?)))) {
                eprintln!("ringctl: {k} is set but not read: the ring's variable is MPK_RINGCTL_RING");
            }
        }
        return ExitCode::from(1);
    };
    let mut ring = PathBuf::from(ring);
    if ring.is_dir() {
        ring.push("ctl.ring");
    }
    let c = match Client::open(&ring) {
        Ok(c) => c,
        Err(why) => {
            println!("{}", Outcome::NoAnswer(why).line());
            return ExitCode::from(2);
        }
    };
    let limit = Duration::from_secs_f64(limit);
    let code = match a[0].as_str() {
        "list" => {
            print!("{}", c.table());
            u8::from(!c.alive()) * 2
        }
        "walk" => match a.get(1).map(std::fs::read_to_string) {
            Some(Ok(text)) => walk(&c, &text, limit),
            _ => {
                eprintln!("walk FILE: cannot read it");
                1
            }
        },
        _ => {
            let o = c.send(&a.join(" "), limit);
            println!("{}", o.line());
            o.code()
        }
    };
    ExitCode::from(code)
}
