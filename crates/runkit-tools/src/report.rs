//! `report`: a recording read back, for one stretch of time. It describes; it judges nothing (that is `runkit-contention`,
//! `runkit-thermal` and `runkit-experiment`).

use crate::record::FORMAT;
use crate::{fail, Args};
use mpk_base::exit;
use std::collections::BTreeMap;

pub fn json(s: &str) -> String {
    let mut o = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => o += "\\\"",
            '\\' => o += "\\\\",
            c if (c as u32) < 32 => o += &format!("\\u{:04x}", c as u32),
            c => o.push(c),
        }
    }
    o + "\""
}

/// `Safari (com.apple.WebKit.GPU)`: the program a person knows first, then the process.
pub fn called(name: &str, owner: &str) -> String {
    if owner.is_empty() || owner == name {
        name.to_string()
    } else {
        format!("{owner} ({name})")
    }
}

struct Column {
    key: String,
    unit: String,
    low: bool,
    note: String,
    why: String,
}

struct Sample {
    up: i64,
    utc: i64,
    slept: i64,
    cells: Vec<String>,
}

/// A program in one interval: the numbers are GPU %, or CPU %, MB/s read, MB/s written.
struct Use {
    up: i64,
    dt: i64,
    pid: i64,
    n: [f64; 3],
    /// Instructions, cycles, both on the fastest kind of core, nJ and fast nJ, in the whole interval; 0 nJ = not billed.
    counts: Option<[f64; 6]>,
    kind: String,
    role: String,
    name: String,
    owner: String,
}

#[derive(Default)]
struct File {
    about: BTreeMap<String, String>,
    cols: Vec<Column>,
    samples: Vec<Sample>,
    gpu: Vec<Use>,
    cpu: Vec<Use>,
    /// The run: n[0] is CPU time in ms, pid the number of processes.
    run: Vec<Use>,
    /// Its threads: n[0] is CPU time in ms, pid the thread.
    threads: Vec<Use>,
    end: Option<String>,
    broken_rows: usize,
}

fn read(text: &str) -> Result<File, String> {
    let first = text.lines().next().unwrap_or("");
    if first != FORMAT {
        return Err(if first.starts_with("# runkit.machine ") { format!("format {first:?} is not one this version reads") } else { "not a recording of runkit-machine".into() });
    }
    let mut f = File::default();
    for l in text.lines().skip(2) {
        let w: Vec<&str> = l.split('\t').collect();
        let int = |i: usize| w.get(i).and_then(|x| x.parse::<i64>().ok());
        let num = |i: usize| w.get(i).and_then(|x| x.parse::<f64>().ok());
        let s = |i: usize| w.get(i).unwrap_or(&"").to_string();
        // a recording made before energy was read has four fields
        let counts = |i: usize| Some([num(i)?, num(i + 1)?, num(i + 2)?, num(i + 3)?, num(i + 4).unwrap_or(0.0), num(i + 5).unwrap_or(0.0)]);
        let ok = match w[0] {
            "m" if w.len() >= 3 => {
                f.about.insert(s(1), s(2));
                true
            }
            "f" if w.len() >= 9 => {
                f.cols.push(Column { key: s(2), unit: s(3), low: w[6] == "low", note: s(7), why: s(8) });
                true
            }
            // the last line of a killed recorder may be cut: a row that is not whole is left out and counted
            "s" if w.len() == 4 + f.cols.len() => match (int(1), int(2), int(3)) {
                (Some(up), Some(utc), Some(slept)) => {
                    f.samples.push(Sample { up, utc, slept, cells: w[4..].iter().map(|x| x.to_string()).collect() });
                    true
                }
                _ => false,
            },
            "g" if w.len() == 8 => match (int(1), int(2), int(3), num(4)) {
                (Some(up), Some(dt), Some(pid), Some(p)) => {
                    f.gpu.push(Use { up, dt, pid, n: [p, 0.0, 0.0], counts: None, kind: "process".into(), role: s(5), name: s(6), owner: s(7) });
                    true
                }
                _ => false,
            },
            "c" if matches!(w.len(), 15 | 17) => match (int(1), int(2), int(3), num(4), num(5), num(6)) {
                (Some(up), Some(dt), Some(pid), Some(c), Some(r), Some(x)) => {
                    f.cpu.push(Use { up, dt, pid, n: [c, r, x], counts: counts(11), kind: s(7), role: s(8), name: s(9), owner: s(10) });
                    true
                }
                _ => false,
            },
            "r" if matches!(w.len(), 9 | 11) => match (int(1), int(2), int(3), num(4)) {
                (Some(up), Some(dt), Some(pid), Some(ms)) => {
                    f.run.push(Use { up, dt, pid, n: [ms, 0.0, 0.0], counts: counts(5), kind: s(0), role: "run".into(), name: String::new(), owner: String::new() });
                    true
                }
                _ => false,
            },
            "t" if matches!(w.len(), 11 | 13) => match (int(1), int(2), int(4), num(5)) {
                (Some(up), Some(dt), Some(pid), Some(ms)) => {
                    f.threads.push(Use { up, dt, pid, n: [ms, 0.0, 0.0], counts: counts(7), kind: s(0), role: "run".into(), name: s(6), owner: String::new() });
                    true
                }
                _ => false,
            },
            "e" => {
                f.end = Some(w[3.min(w.len())..].join(" "));
                true
            }
            _ => false,
        };
        f.broken_rows += !ok as usize;
    }
    if f.samples.is_empty() {
        return Err("the recording holds no sample".into());
    }
    Ok(f)
}

/// Milliseconds since 1970 of `2026-01-31T10:00:00[.5]Z`.
fn utc_ms(s: &str) -> Option<i64> {
    let (d, t) = s.strip_suffix('Z')?.split_once('T')?;
    let mut d = d.split('-').map(|x| x.parse::<i64>().ok());
    let (y, m, day) = (d.next()??, d.next()??, d.next()??);
    let mut t = t.split(':');
    let (h, min): (i64, i64) = (t.next()?.parse().ok()?, t.next()?.parse().ok()?);
    let sec: f64 = t.next()?.parse().ok()?;
    if !(1..=12).contains(&m) || !(1..=31).contains(&day) {
        return None;
    }
    // days since 1970, with the year counted from March
    let (yy, mm) = if m > 2 { (y, m - 3) } else { (y - 1, m + 9) };
    let days = 365 * yy + yy.div_euclid(4) - yy.div_euclid(100) + yy.div_euclid(400) + (153 * mm + 2) / 5 + day - 1 - 719_468;
    Some((days * 86_400 + h * 3600 + min * 60) * 1000 + (sec * 1000.0).round() as i64)
}

fn utc_text(ms: i64) -> String {
    let (days, rest) = (ms.div_euclid(86_400_000), ms.rem_euclid(86_400_000));
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + (m <= 2) as i64;
    format!("{y:04}-{m:02}-{:02}T{:02}:{:02}:{:02}.{:03}Z", doy - (153 * mp + 2) / 5 + 1, rest / 3_600_000, rest / 60_000 % 60, rest / 1000 % 60, rest % 1000)
}

/// A bound on the clock of time awake, in ms.
fn bound(s: &str, f: &File) -> Option<i64> {
    let ms = |x: &str| x.parse::<f64>().ok().filter(|x| x.is_finite()).map(|x| (x * 1000.0).round() as i64);
    if let Some(x) = s.strip_prefix("up:") {
        return ms(x);
    }
    if let Some(x) = s.strip_prefix('+') {
        return Some(start(f) + ms(x)?);
    }
    let utc = if s.ends_with('Z') { utc_ms(s)? } else { ms(s)? };
    let near = f.samples.iter().find(|x| x.utc >= utc).or(f.samples.last())?;
    Some(near.up - (near.utc - utc))
}

fn start(f: &File) -> i64 {
    f.about.get("start_up_ms").and_then(|x| x.parse().ok()).unwrap_or(f.samples[0].up)
}

struct Stat {
    n: usize,
    /// Over the time: each value counts for the time since the value before it.
    mean: f64,
    median: f64,
    p95: f64,
    worst: f64,
}

/// `low`: the bad end is the small one, so p95 is the value that 95 % of the samples are above.
fn stat(pairs: &[(f64, f64)], low: bool) -> Option<Stat> {
    let n = pairs.len();
    if n == 0 {
        return None;
    }
    let time: f64 = pairs.iter().map(|p| p.1).sum();
    let mean = pairs.iter().map(|p| p.0 * p.1).sum::<f64>() / time;
    let mut v: Vec<f64> = pairs.iter().map(|p| p.0).collect();
    v.sort_unstable_by(f64::total_cmp);
    let median = (v[(n - 1) / 2] + v[n / 2]) / 2.0;
    if low {
        v.reverse();
    }
    Some(Stat { n, mean, median, p95: v[(n * 95).div_ceil(100) - 1], worst: v[n - 1] })
}

struct User {
    who: String,
    name: String,
    owner: String,
    role: String,
    pids: Vec<i64>,
    /// Seconds with a row, and the mean of each number over those seconds.
    secs: f64,
    n: [f64; 3],
    counts: Option<[f64; 6]>,
}

fn add(to: &mut Option<[f64; 6]>, more: Option<[f64; 6]>, part: f64) {
    if let Some(m) = more {
        let t = to.get_or_insert([0.0; 6]);
        t.iter_mut().zip(m).for_each(|(a, b)| *a += b * part);
    }
}

/// CPU time in ms and the counts of rows in a window; a row that lies partly in it counts for that part.
fn total<'a>(rows: impl Iterator<Item = &'a Use>, from: i64, to: i64) -> (f64, Option<[f64; 6]>) {
    let (mut ms, mut c) = (0.0, None);
    for r in rows {
        let part = (r.up.min(to) - (r.up - r.dt).max(from)) as f64 / r.dt.max(1) as f64;
        if part > 0.0 {
            ms += r.n[0] * part;
            add(&mut c, r.counts, part);
        }
    }
    (ms, c)
}

fn ipc(c: &[f64; 6]) -> f64 {
    c[0] / c[1].max(1.0)
}

/// `,"joules":..,"fast_joules":..` of counts; null where no energy was billed.
fn energy_json(c: &[f64; 6]) -> String {
    if c[4] > 0.0 {
        format!(",\"joules\":{:.6},\"fast_joules\":{:.6}", c[4] / 1e9, c[5] / 1e9)
    } else {
        ",\"joules\":null,\"fast_joules\":null".into()
    }
}

/// 12.3 G, 45.6 M.
fn big(x: f64) -> String {
    match x {
        x if x >= 1e9 => format!("{} G", n(x / 1e9)),
        x if x >= 1e6 => format!("{} M", n(x / 1e6)),
        x => format!("{x:.0}"),
    }
}

fn users(rows: &[Use], from: i64, to: i64, own: &[String]) -> Vec<User> {
    let mut by: BTreeMap<(String, String), (User, i64)> = BTreeMap::new();
    for r in rows {
        let ms = r.up.min(to) - (r.up - r.dt).max(from);
        if ms <= 0 {
            continue;
        }
        let role = if own.iter().any(|o| *o == r.name || *o == r.owner) { "run".to_string() } else { r.role.clone() };
        let who = match r.kind.as_str() {
            "rest" => format!("short or unreadable processes of the family of {}", called(&r.name, &r.owner)),
            "family" => format!("{} and its family", called(&r.name, &r.owner)),
            _ => called(&r.name, &r.owner),
        };
        let (u, last) = by.entry((role.clone(), who.clone())).or_insert_with(|| (User { who, name: r.name.clone(), owner: r.owner.clone(), role, pids: vec![], secs: 0.0, n: [0.0; 3], counts: None }, i64::MIN));
        let s = ms as f64 / 1e3;
        // two processes of one program in the same interval are one stretch of time
        if *last != r.up {
            u.secs += s;
            *last = r.up;
        }
        if !u.pids.contains(&r.pid) {
            u.pids.push(r.pid);
        }
        add(&mut u.counts, r.counts, ms as f64 / r.dt as f64);
        for (a, b) in u.n.iter_mut().zip(r.n) {
            *a += b * s;
        }
    }
    by.into_values()
        .map(|(mut u, _)| {
            u.n.iter_mut().for_each(|x| *x /= u.secs);
            u
        })
        .collect()
}

fn n(x: f64) -> String {
    match x.abs() {
        a if a >= 100.0 => format!("{x:.0}"),
        a if a >= 10.0 => format!("{x:.1}"),
        _ => format!("{x:.2}"),
    }
}

/// Seconds without a needless fraction: 12, 1.5.
fn secs(x: f64) -> String {
    if x >= 10.0 || (x - x.round()).abs() < 0.05 {
        format!("{x:.0}")
    } else {
        format!("{x:.1}")
    }
}

pub fn report(a: &Args) -> i32 {
    let [path] = &a.rest[..] else { fail(exit::USAGE, "report needs one FILE") };
    let text = match std::fs::read(path) {
        Ok(t) => String::from_utf8_lossy(&t).into_owned(),
        Err(e) => fail(exit::INPUT, format!("cannot read {path}: {e}")),
    };
    let f = read(&text).unwrap_or_else(|e| fail(exit::INPUT, format!("{path}: {e}")));
    let edge = |k: &str, d: i64| match a.get(k) {
        None => d,
        Some(s) => bound(s, &f).unwrap_or_else(|| fail(exit::USAGE, format!("{k} {s:?} is no time: use +SECONDS, 2026-01-31T10:00:00Z, seconds since 1970, or up:SECONDS"))),
    };
    let (first, last) = (start(&f), f.samples.last().map_or(0, |s| s.up));
    let (from, to) = (edge("--from", first).max(first), edge("--to", last).min(last));
    let inside: Vec<&Sample> = f.samples.iter().filter(|s| s.up > from && s.up <= to).collect();
    if inside.is_empty() {
        eprintln!("runkit-machine: no sample between these times; the recording goes from {} for {:.1} s", utc_text(f.samples[0].utc), (last - first) as f64 / 1e3);
        return exit::NEGATIVE;
    }
    let long = (to - from) as f64 / 1e3;
    let slept: i64 = inside.iter().map(|s| s.slept).sum();
    // UTC at the edges, from the nearest sample
    let (s0, s1) = (inside[0], inside[inside.len() - 1]);
    let (utc0, utc1) = (s0.utc - (s0.up - from), s1.utc + (to - s1.up));

    let mut stats: BTreeMap<&str, Stat> = BTreeMap::new();
    let mut words: BTreeMap<&str, BTreeMap<&str, usize>> = BTreeMap::new();
    let mut none: BTreeMap<&str, &str> = BTreeMap::new();
    for (i, c) in f.cols.iter().enumerate() {
        let cells: Vec<&str> = inside.iter().map(|s| s.cells[i].as_str()).filter(|x| !x.is_empty()).collect();
        // a value covers the time since the last one of its column, also when that one is before the window
        let mut before = f.samples.iter().take_while(|s| s.up <= from).filter(|s| !s.cells[i].is_empty()).last().map_or(first, |s| s.up);
        let busy = c.key.strip_suffix(".mhz").and_then(|k| f.cols.iter().position(|x| x.key.strip_suffix(".active_pct") == Some(k)));
        let mut nums = Vec::new();
        for s in &inside {
            if let Ok(x) = s.cells[i].parse::<f64>() {
                // a clock counts for the time in which it ran
                let active = busy.map_or(1.0, |b| s.cells[b].parse::<f64>().unwrap_or(0.0).max(1e-6));
                nums.push((x, (s.up - before).max(1) as f64 * active));
                before = s.up;
            }
        }
        if !cells.is_empty() && nums.is_empty() {
            for w in cells {
                *words.entry(&c.key).or_default().entry(w).or_default() += 1;
            }
        } else if let Some(s) = stat(&nums, c.low) {
            stats.insert(&c.key, s);
        } else {
            let usual = if matches!(c.key.as_str(), "power.cpu_w" | "power.ane_w" | "power.dram_w") {
                "no value in this stretch: it is read over 10 s or more, or the counter of the power manager stood still, as on some chips and systems; run.energy_w is billed by the program"
            } else {
                "no value in this stretch: nothing ran, or it is read at a longer interval"
            };
            none.insert(&c.key, if c.why.is_empty() { usual } else { &c.why });
        }
    }

    let own = a.all("--own");
    let mut gpu = users(&f.gpu, from, to, &own);
    let mut cpu = users(&f.cpu, from, to, &own);
    let by = |x: &User, k: usize| x.n[k] * x.secs;
    gpu.sort_by(|a, b| by(b, 0).total_cmp(&by(a, 0)));
    cpu.sort_by(|a, b| by(b, 0).total_cmp(&by(a, 0)));
    let mut disk: Vec<&User> = cpu.iter().filter(|u| u.n[1] + u.n[2] >= 0.5).collect();
    disk.sort_by(|a, b| (by(b, 1) + by(b, 2)).total_cmp(&(by(a, 1) + by(a, 2))));

    let (run_ms, run_n) = total(f.run.iter(), from, to);
    let frames = match (a.num("--frames", 1.0), a.get("--frames-log"), a.get("--frames-re")) {
        (None, None, None) => None,
        (Some(n), None, None) => Some(n),
        (None, Some(log), Some(re)) => {
            if a.has("--from") || a.has("--to") || f.about.get("started").map(|s| s.as_str()) != Some("command") {
                fail(exit::USAGE, "a log counts the frames of the whole program: use --frames-log for a whole recording of a command, and --frames N otherwise");
            }
            let t = std::fs::read(log).unwrap_or_else(|e| fail(exit::INPUT, format!("cannot read {log}: {e}")));
            Some(crate::frames::count(&String::from_utf8_lossy(&t), re).unwrap_or_else(|e| fail(exit::INPUT, format!("{log}: {e}"))))
        }
        _ => fail(exit::USAGE, "give --frames N, or --frames-log FILE with --frames-re RE"),
    };
    if frames.is_some() && f.run.is_empty() {
        fail(exit::USAGE, "there is no run in this recording to count per frame: record a command or --pid");
    }
    // cycles of the GPU, as a sum over the stretch: every program's, not only the run's
    let gpu_cycles = stats.get("gpu.active_cycles_g_s").map(|s| s.mean * 1e9 * long);
    let mut threads: BTreeMap<i64, (String, Vec<&Use>)> = BTreeMap::new();
    for t in &f.threads {
        let e = threads.entry(t.pid).or_default();
        e.0.clone_from(&t.name);
        e.1.push(t);
    }
    let mut threads: Vec<(i64, String, f64, [f64; 6])> = threads.into_iter().filter_map(|(id, (name, rows))| {
        let (ms, c) = total(rows.into_iter(), from, to);
        Some((id, name, ms, c?))
    }).collect();
    threads.sort_by(|a, b| b.3[1].total_cmp(&a.3[1]));

    let of = |u: &User| format!("for {} of {} s", secs(u.secs.min(long)), secs(long));
    let who = |u: &User| if u.role == "run" { format!("the run itself, {},", u.who) } else { u.who.clone() };
    let mut lines = Vec::new();
    if let Some(c) = &run_n {
        lines.push(format!("the run itself executed {} instructions in {} cycles (IPC {:.2}), {} instructions a second, {:.0} % of them on the fastest kind of core", big(c[0]), big(c[1]), ipc(c), big(c[0] / long), 100.0 * c[2] / c[0].max(1.0)));
        if c[4] > 0.0 {
            let each = frames.map_or(String::new(), |k| format!(", {} mJ a frame", n(c[4] / 1e6 / k)));
            lines.push(format!("the run itself used {} J on the processor ({} W), {:.0} % of it on the fastest kind of core{each}", n(c[4] / 1e9), n(c[4] / 1e9 / long), 100.0 * c[5] / c[4]));
        }
        if let Some(k) = frames {
            lines.push(format!("the run itself, for each of {k:.0} frames: {} instructions, {} cycles, {} ms of CPU", big(c[0] / k), big(c[1] / k), n(run_ms / k)));
        }
    }
    if let (Some(k), Some(g)) = (frames, gpu_cycles) {
        lines.push(format!("the GPU, for each of {k:.0} frames of the run: {} active cycles, those of other programs included", big(g / k)));
    }
    for u in gpu.iter().filter(|u| u.role != "recorder").take(8) {
        lines.push(format!("{} used {} % of the GPU {}", who(u), n(u.n[0]), of(u)));
    }
    for u in cpu.iter().filter(|u| u.role != "recorder" && u.n[0] >= 2.0).take(8) {
        let c = u.counts.map_or(String::new(), |c| format!(" ({} instructions, IPC {:.2})", big(c[0]), ipc(&c)));
        lines.push(format!("{} used {} % of a core {}{c}", who(u), n(u.n[0]), of(u)));
    }
    for u in disk.iter().filter(|u| u.role != "recorder").take(5) {
        lines.push(format!("{} read {} and wrote {} MB/s {}", who(u), n(u.n[1]), n(u.n[2]), of(u)));
    }
    if slept > 0 {
        lines.push(format!("the machine slept {} s in this stretch", secs(slept as f64 / 1e3)));
    }
    if words.get("thermal.pressure").is_some_and(|w| w.keys().any(|k| *k != "nominal")) {
        lines.push(format!("thermal pressure was not always nominal: {}", count(&words["thermal.pressure"])));
    }
    if f.end.is_none() {
        lines.push("the recording has no end: the recorder was killed or still runs, and up to its last 30 s are missing".into());
    }

    let one_json = |c: &[f64; 6], ms: f64| format!("\"instructions\":{:.0},\"cycles\":{:.0},\"ipc\":{:.3},\"fast_instructions\":{:.0},\"fast_cycles\":{:.0},\"cpu_ms\":{ms:.3}{}", c[0], c[1], ipc(c), c[2], c[3], energy_json(c));
    let counted = format!(
        "\"run\":{},\"frames\":{},\"per_frame\":{},\"gpu_active_cycles\":{},\"threads\":[{}]",
        run_n.map_or("null".into(), |c| format!("{{{},\"instructions_g_s\":{:.4},\"cycles_g_s\":{:.4}}}", one_json(&c, run_ms), c[0] / long / 1e9, c[1] / long / 1e9)),
        frames.map_or("null".into(), |k| k.to_string()),
        frames.zip(run_n).map_or("null".into(), |(k, c)| format!("{{{},\"gpu_active_cycles\":{}}}", one_json(&c.map(|x| x / k), run_ms / k), gpu_cycles.map_or("null".into(), |g| format!("{:.0}", g / k)))),
        gpu_cycles.map_or("null".into(), |g| format!("{g:.0}")),
        threads.iter().map(|(id, name, ms, c)| format!("{{\"tid\":{id},\"name\":{},{}}}", json(name), one_json(c, *ms))).collect::<Vec<_>>().join(","),
    );
    if a.has("--json") {
        print_json(path, &f, (from, to, utc0, utc1, slept), &inside, &stats, &words, &none, &gpu, &cpu, &lines, &counted);
        return exit::OK;
    }
    println!("{} to {} ({} s, {} samples)  {}", utc_text(utc0), utc_text(utc1), secs(long), inside.len(), ["chip", "os"].iter().filter_map(|k| f.about.get(*k)).cloned().collect::<Vec<_>>().join(", "));
    let one = |k: &str| stats.get(k).map(|s| (n(s.mean), n(s.median), n(s.p95), n(s.worst)));
    println!("\n{:34} {:>10} {:>10} {:>10} {:>10}  unit", "", "mean", "median", "p95", "worst");
    let main_ones = |k: &str| {
        k.starts_with("gpu.") || k.starts_with("run.") || k.starts_with("power.") || k.ends_with(".mhz") || k == "cpu.busy_pct" || k == "cpu.no_name_pct" || k.ends_with(".rpm") || k.starts_with("temp.") || (k.starts_with("mem.") && (k.ends_with("free_mb") || k.contains("swap_")))
    };
    for c in &f.cols {
        if let Some((mean, m, p, w)) = one(&c.key).filter(|_| a.has("--all") || main_ones(&c.key)) {
            println!("{:34} {mean:>10} {m:>10} {p:>10} {w:>10}  {}", c.key, c.unit);
        } else if let Some(w) = words.get(c.key.as_str()) {
            println!("{:34} {}", c.key, count(w));
        } else if a.has("--all") {
            println!("{:34} not available: {}", c.key, none.get(c.key.as_str()).unwrap_or(&""));
        }
    }
    if !threads.is_empty() {
        println!("\n{:34} {:>12} {:>12} {:>6} {:>10} {:>10} {:>6}", "thread of the run", "instructions", "cycles", "IPC", "CPU ms", "joules", "fast %");
        for (id, name, ms, c) in threads.iter().take(if a.has("--all") { usize::MAX } else { 8 }) {
            let (j, fast) = if c[4] > 0.0 { (n(c[4] / 1e9), format!("{:.0}", 100.0 * c[5] / c[4])) } else { ("-".into(), "-".into()) };
            println!("{:34} {:>12} {:>12} {:>6.2} {:>10} {j:>10} {fast:>6}", if name.is_empty() { format!("thread {id}") } else { name.clone() }, big(c[0]), big(c[1]), ipc(c), n(*ms));
        }
    }
    println!();
    for l in &lines {
        println!("{l}");
    }
    if lines.is_empty() {
        println!("no program had a share worth a line ({})", f.about.get("least").map_or("", |x| x));
    }
    if let Some(e) = &f.end {
        println!("\nthe recorder itself: {e}");
    }
    exit::OK
}

fn count(w: &BTreeMap<&str, usize>) -> String {
    let all: usize = w.values().sum();
    w.iter().map(|(k, n)| if *n == all { k.to_string() } else { format!("{k} in {n} of {all}") }).collect::<Vec<_>>().join(", ")
}

#[allow(clippy::too_many_arguments)]
fn print_json(
    path: &str,
    f: &File,
    (from, to, utc0, utc1, slept): (i64, i64, i64, i64, i64),
    inside: &[&Sample],
    stats: &BTreeMap<&str, Stat>,
    words: &BTreeMap<&str, BTreeMap<&str, usize>>,
    none: &BTreeMap<&str, &str>,
    gpu: &[User],
    cpu: &[User],
    lines: &[String],
    counted: &str,
) {
    let long = (to - from) as f64 / 1e3;
    let join = |v: Vec<String>| v.join(",");
    let num = |x: f64| format!("{x:.3}");
    let col = |k: &str| f.cols.iter().find(|c| c.key == k);
    let user = |u: &User, body: String| {
        format!("{{\"who\":{},\"name\":{},\"owner\":{},\"role\":{},\"pids\":[{}],\"seconds\":{:.1},{body}}}", json(&u.who), json(&u.name), json(&u.owner), json(&u.role), join(u.pids.iter().map(|p| p.to_string()).collect()), u.secs)
    };
    println!(
        "{{\"format\":\"runkit.machine-report\",\"version\":1,\"file\":{},\"about\":{{{}}},\"window\":{{\"from_utc\":\"{}\",\"to_utc\":\"{}\",\"from_up_ms\":{from},\"to_up_ms\":{to},\"seconds\":{long:.3},\"samples\":{},\"slept_s\":{:.1}}},\"values\":{{{}}},\"words\":{{{}}},\"not_available\":{{{}}},\"gpu_users\":[{}],\"cpu_users\":[{}],{counted},\"lines\":[{}],\"recorder\":{},\"rows_not_read\":{}}}",
        json(path),
        join(f.about.iter().filter(|x| x.0 != "rows").map(|(k, v)| format!("{}:{}", json(k), json(v))).collect()),
        utc_text(utc0),
        utc_text(utc1),
        inside.len(),
        slept as f64 / 1e3,
        join(stats.iter().map(|(k, s)| format!("{}:{{\"n\":{},\"mean\":{},\"median\":{},\"p95\":{},\"worst\":{},\"unit\":{},\"note\":{}}}", json(k), s.n, num(s.mean), num(s.median), num(s.p95), num(s.worst), json(col(k).map_or("", |c| &c.unit)), json(col(k).map_or("", |c| &c.note)))).collect()),
        join(words.iter().map(|(k, w)| format!("{}:{{{}}}", json(k), join(w.iter().map(|(a, b)| format!("{}:{b}", json(a))).collect()))).collect()),
        join(none.iter().map(|(k, w)| format!("{}:{}", json(k), json(w))).collect()),
        join(gpu.iter().map(|u| user(u, format!("\"gpu_pct\":{:.1},\"gpu_pct_of_window\":{:.1}", u.n[0], u.n[0] * u.secs / long))).collect()),
        join(cpu.iter().map(|u| user(u, format!("\"cpu_pct\":{:.1},\"cpu_pct_of_window\":{:.1},\"read_mbs\":{:.2},\"write_mbs\":{:.2},\"counts\":{}", u.n[0], u.n[0] * u.secs / long, u.n[1], u.n[2], u.counts.map_or("null".into(), |c| format!("{{\"instructions\":{:.0},\"cycles\":{:.0},\"ipc\":{:.3},\"fast_instructions\":{:.0},\"fast_cycles\":{:.0}{}}}", c[0], c[1], ipc(&c), c[2], c[3], energy_json(&c)))))).collect()),
        join(lines.iter().map(|l| json(l)).collect()),
        f.end.as_deref().map_or("null".into(), json),
        f.broken_rows,
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    const HEAD: &str = "# runkit.machine 1\nrow\tup_ms\tfields\nm\tstart_up_ms\t0\nf\t0\tgpu.mhz\tMHz\tpower\t2\thigh\t\t\nf\t1\tmem.free_mb\tMB\tmem\t2\tlow\t\t\nf\t2\tfan.rpm\trpm\tfans\t2\thigh\t\tno fan\n";

    #[test]
    fn times_go_there_and_back() {
        for t in ["2026-02-28T23:59:59.250Z", "2024-02-29T00:00:00.000Z", "1970-01-01T00:00:00.000Z", "2026-12-31T12:30:05.007Z"] {
            assert_eq!(utc_text(utc_ms(t).unwrap()), t);
        }
        assert_eq!(utc_ms("2026-01-01T00:00:00Z"), Some(1_767_225_600_000));
        assert_eq!(utc_ms("2026-13-01T00:00:00Z"), None);
        assert_eq!(utc_ms("yesterday"), None);
    }

    #[test]
    fn the_worst_of_free_memory_is_the_least() {
        let v: Vec<(f64, f64)> = (1..=100).map(|x| (x as f64, 1.0)).collect();
        let s = stat(&v, false).unwrap();
        assert_eq!((s.median, s.p95, s.worst), (50.5, 95.0, 100.0));
        let s = stat(&v, true).unwrap();
        assert_eq!((s.median, s.p95, s.worst), (50.5, 6.0, 1.0));
        assert!(stat(&[], false).is_none());
        assert_eq!(stat(&[(10.0, 30.0), (40.0, 10.0)], false).unwrap().mean, 17.5, "a value counts for the time it covers");
    }

    #[test]
    fn a_cut_last_row_is_left_out_and_other_formats_are_refused() {
        let t = format!("{HEAD}s\t2000\t1002000\t0\t900\t5000\t\ns\t4000\t1004000\t0\t\t4000\t\ns\t6000\t1006");
        let f = read(&t).unwrap();
        assert_eq!((f.samples.len(), f.broken_rows, f.end.is_none()), (2, 1, true));
        assert_eq!(f.samples[1].cells[0], "", "a clock that was not there is not 0");
        assert!(read("# runkit.machine 2\n").is_err());
        assert!(read("hello").is_err());
    }

    #[test]
    fn a_time_on_each_clock_names_the_same_moment() {
        let t = format!("{HEAD}s\t2000\t1002000\t0\t\t\t\ns\t4000\t1004000\t0\t\t\t\n");
        let f = read(&t).unwrap();
        for s in ["+3", "up:3", "1003", "1970-01-01T00:16:43Z"] {
            assert_eq!(bound(s, &f), Some(3000), "{s}");
        }
        assert_eq!(bound("noon", &f), None);
    }

    fn row(up: i64, pid: i64, pct: f64, name: &str, owner: &str) -> Use {
        Use { up, dt: 2000, pid, n: [pct, 0.0, 0.0], counts: Some([pct * 10.0, pct, 0.0, 0.0, 0.0, 0.0]), kind: "process".into(), role: "other".into(), name: name.into(), owner: owner.into() }
    }

    #[test]
    fn a_program_with_two_processes_is_one_stretch_of_time() {
        let r = [row(2000, 1, 20.0, "gpu", "Browser"), row(2000, 2, 10.0, "gpu", "Browser"), row(4000, 1, 30.0, "gpu", "Browser"), row(9000, 1, 99.0, "gpu", "Browser")];
        let u = users(&r, 0, 4000, &[]);
        assert_eq!(u.len(), 1);
        assert_eq!((u[0].who.as_str(), u[0].secs, u[0].n[0], u[0].pids.len()), ("Browser (gpu)", 4.0, 30.0, 2));
        // only the part of an interval that lies in the window counts
        assert_eq!(users(&r, 3000, 4000, &[])[0].secs, 1.0);
        // and so do its sums: half of the third row
        assert_eq!(users(&r, 3000, 4000, &[])[0].counts, Some([150.0, 15.0, 0.0, 0.0, 0.0, 0.0]));
        assert_eq!(total(r.iter(), 0, 3000).1, Some([450.0, 45.0, 0.0, 0.0, 0.0, 0.0]));
        // a name the caller calls its own
        assert_eq!(users(&r, 0, 4000, &["Browser".into()])[0].role, "run");
    }

    #[test]
    fn json_text_is_escaped() {
        assert_eq!(json("a\"b\\c\n"), "\"a\\\"b\\\\c\\u000a\"");
    }
}
