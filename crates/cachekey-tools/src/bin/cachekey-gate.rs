//! cachekey-gate: the launch decision over cachekey stamps, and the one fingerprint for scripts. See README.md.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use cachekey::{alias_stamps, classify, find_equivalent, read_stamps, record_equivalence, stamps_percent, write_stamp, OwnedRules, Report, Stamp};
use cachekey_tools::{judge, Expect};
use mpk_base::exit;

const USAGE: &str = "cachekey-gate check --rules F --base KEY --dir DIR --build ID [--host H] [--require PCT] [--list NAME=DIGEST]...
                     [--env-file F]... [--no-process-env] [--dry]
    refuse (exit 78) unless the stamps of this environment's fingerprint in DIR prove the cache complete for this build,
    host, resolved DIR and lists (need=0, old stamps, any mismatch, no stamp: refused). --dry reports only (exit 0).
cachekey-gate fingerprint --rules F --base KEY [--env-file F]... [--no-process-env]
    print the fingerprint (the same function the program and the prebake use) and the names on no list.
cachekey-gate stamp --rules F --base KEY --dir DIR --build ID --list NAME --list-digest D --have N --need N [--how T] [--host H]
    write the stamp of one checked list (records host, canonical DIR, build, list digest). need=0 is refused (exit 2).
cachekey-gate reuse --rules F --base KEY --dir DIR [--program-fp FP] [--require PCT] [--env-file F]... [--no-process-env]
    stamp reuse between equivalent environments: FP = the fingerprint the program itself computes (default: the one of
    these rules). Covered (FP's stamps >= PCT, default 99): exit 0, recorded in DIR/stamps-allow.tsv. Else another FP
    with the same fingerprint under these rules (same rules digest) and stamps >= PCT: its stamps are copied under FP
    (how += alias-of=), exit 0. Else exit 78 (NEED: run the check). Never writes a stamp no check wrote for an equivalent env.
The environment is the process environment (only names with the rules' prefix) plus --env-file lines (later wins).
Summary line: CACHEKEY verdict=COMPLETE|REFUSED|REPORT-ONLY|STAMPED|FINGERPRINT|COVERED|ALIASED|NEED fingerprint=.. have=.. need=.. unknown=..
Exit: 0 ok, 78 refused, 2 usage, 3 input (rules file), 4 environment (dir unreadable).
";

struct Args {
    cmd: String,
    kv: BTreeMap<String, Vec<String>>,
    flags: Vec<String>,
}

fn parse(argv: Vec<String>) -> Result<Args, String> {
    let mut it = argv.into_iter();
    let cmd = it.next().ok_or("no command")?;
    let (mut kv, mut flags): (BTreeMap<String, Vec<String>>, Vec<String>) = (BTreeMap::new(), vec![]);
    while let Some(a) = it.next() {
        match a.as_str() {
            "--dry" | "--no-process-env" => flags.push(a),
            "-h" | "--help" => return Err(String::new()),
            k if k.starts_with("--") => {
                let v = it.next().ok_or(format!("{k} needs a value"))?;
                kv.entry(k[2..].to_string()).or_default().push(v);
            }
            other => return Err(format!("unexpected argument {other}")),
        }
    }
    Ok(Args { cmd, kv, flags })
}

impl Args {
    fn one(&self, k: &str) -> Result<String, String> {
        self.kv.get(k).and_then(|v| v.last().cloned()).ok_or(format!("--{k} is required"))
    }
    fn opt(&self, k: &str) -> Option<String> {
        self.kv.get(k).and_then(|v| v.last().cloned())
    }
    fn all(&self, k: &str) -> Vec<String> {
        self.kv.get(k).cloned().unwrap_or_default()
    }
    fn flag(&self, f: &str) -> bool {
        self.flags.iter().any(|x| x == f)
    }
}

fn host() -> String {
    std::process::Command::new("uname")
        .arg("-n")
        .output()
        .ok()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "unknown-host".into())
}

fn canonical(dir: &str) -> Result<PathBuf, String> {
    std::fs::canonicalize(dir).map_err(|e| format!("cache dir {dir}: {e}"))
}

fn report(a: &Args) -> Result<(OwnedRules, Report), (i32, String)> {
    let rf = a.one("rules").map_err(|e| (exit::USAGE, e))?;
    let text = std::fs::read_to_string(&rf).map_err(|e| (exit::INPUT, format!("rules {rf}: {e}")))?;
    let rules = OwnedRules::parse(&text).map_err(|e| (exit::INPUT, format!("rules {rf}: {e}")))?;
    let base = a.one("base").map_err(|e| (exit::USAGE, e))?;
    let mut env: BTreeMap<String, String> = BTreeMap::new();
    if !a.flag("--no-process-env") {
        env.extend(std::env::vars().filter(|(k, _)| k.starts_with(&rules.prefix)));
    }
    for f in a.all("env-file") {
        let t = std::fs::read_to_string(&f).map_err(|e| (exit::INPUT, format!("env file {f}: {e}")))?;
        env.extend(mpk_base::env::parse_env_file(&t));
    }
    let v = rules.views();
    let r = classify(&v.rules(), &base, env);
    drop(v);
    Ok((rules, r))
}

fn unknown_line(r: &Report) {
    if !r.unknown.is_empty() {
        let names: Vec<&str> = r.unknown.iter().map(|(k, _)| k.as_str()).collect();
        eprintln!("cachekey-gate: unknown to the rules (counted in the fingerprint, classify them): {}", names.join(" "));
    }
}

fn run(a: Args) -> Result<i32, (i32, String)> {
    let u = |e: String| (exit::USAGE, e);
    match a.cmd.as_str() {
        "fingerprint" => {
            let (rules, r) = report(&a)?;
            unknown_line(&r);
            println!("{}", r.fingerprint);
            println!("CACHEKEY verdict=FINGERPRINT fingerprint={} rules={} unknown={}", r.fingerprint, rules.digest, r.unknown.len());
            Ok(exit::OK)
        }
        "stamp" => {
            let (_, r) = report(&a)?;
            let dir = a.one("dir").map_err(u)?;
            let have: u64 = a.one("have").map_err(u)?.parse().map_err(|_| u("--have N".into()))?;
            let need: u64 = a.one("need").map_err(u)?.parse().map_err(|_| u("--need N".into()))?;
            if need == 0 {
                return Err(u("--need 0: a check that counted nothing is not a stamp".into()));
            }
            let cdir = canonical(&dir).map_err(|e| (exit::ENVIRONMENT, e))?;
            let list = a.one("list").map_err(u)?;
            let s = Stamp {
                have,
                need,
                how: a.opt("how").unwrap_or_default(),
                list: a.one("list-digest").map_err(u)?,
                host: a.opt("host").unwrap_or_else(host),
                cache_path: cdir.to_string_lossy().into_owned(),
                build: a.one("build").map_err(u)?,
                version: 2,
            };
            write_stamp(&cdir, &r.fingerprint, &list, &s).map_err(|e| (exit::ENVIRONMENT, format!("write stamp: {e}")))?;
            unknown_line(&r);
            println!("CACHEKEY verdict=STAMPED fingerprint={} list={list} have={have} need={need} unknown={}", r.fingerprint, r.unknown.len());
            Ok(exit::OK)
        }
        "check" => {
            let (_, r) = report(&a)?;
            let dir = a.one("dir").map_err(u)?;
            let dry = a.flag("--dry");
            let mut lists = vec![];
            for l in a.all("list") {
                let (n, d) = l.split_once('=').ok_or_else(|| u(format!("--list {l}: want NAME=DIGEST")))?;
                lists.push((n.to_string(), d.to_string()));
            }
            let require = match a.opt("require") {
                Some(p) => p.parse::<f64>().map_err(|_| u(format!("--require {p}")))?,
                None => 100.0,
            };
            let build = a.one("build").map_err(u)?;
            unknown_line(&r);
            let (verdict_line, ok, have, need) = match canonical(&dir) {
                Err(e) => (format!("cache key {} REFUSED: {e}", r.fingerprint), false, 0, 0),
                Ok(cdir) => {
                    let want = Expect { build, host: a.opt("host").unwrap_or_else(host), cache_path: cdir.to_string_lossy().into_owned(), lists, require };
                    let v = judge(&r.fingerprint, &read_stamps(Path::new(&cdir), &r.fingerprint), &want);
                    (v.line, v.ok, v.have, v.need)
                }
            };
            println!("{verdict_line}");
            let word = if dry { "REPORT-ONLY" } else if ok { "COMPLETE" } else { "REFUSED" };
            if dry {
                eprintln!("cachekey-gate: --dry: report only, this run decides nothing (the verdict would be {})", if ok { "COMPLETE" } else { "REFUSED" });
            }
            println!("CACHEKEY verdict={word} fingerprint={} have={have} need={need} unknown={}", r.fingerprint, r.unknown.len());
            Ok(if dry || ok { exit::OK } else { exit::REFUSED })
        }
        "reuse" => {
            let (rules, r) = report(&a)?;
            let dir = canonical(&a.one("dir").map_err(u)?).map_err(|e| (exit::ENVIRONMENT, e))?;
            let pfp = a.opt("program-fp").unwrap_or_else(|| r.fingerprint.clone());
            let require = match a.opt("require") {
                Some(p) => p.parse::<f64>().map_err(|_| u(format!("--require {p}")))?,
                None => 99.0,
            };
            unknown_line(&r);
            let rec = |note: &str| record_equivalence(&dir, &pfp, &r.fingerprint, &rules.digest, note).map_err(|e| (exit::ENVIRONMENT, format!("index: {e}")));
            if let Some(p) = stamps_percent(&dir, &pfp).filter(|p| *p >= require) {
                rec("covered")?;
                println!("CACHEKEY verdict=COVERED fingerprint={pfp} allow={} percent={p:.1} unknown={}", r.fingerprint, r.unknown.len());
                return Ok(exit::OK);
            }
            match find_equivalent(&dir, &pfp, &r.fingerprint, &rules.digest, require) {
                Some((src, p)) => {
                    let n = alias_stamps(&dir, &src, &pfp, &format!("allow={} rules={}", r.fingerprint, rules.digest)).map_err(|e| (exit::ENVIRONMENT, format!("alias: {e}")))?;
                    rec("alias")?;
                    println!("CACHEKEY verdict=ALIASED fingerprint={pfp} from={src} allow={} percent={p:.1} lists={n} unknown={}", r.fingerprint, r.unknown.len());
                    Ok(exit::OK)
                }
                None => {
                    println!("CACHEKEY verdict=NEED fingerprint={pfp} allow={} unknown={}", r.fingerprint, r.unknown.len());
                    Ok(exit::REFUSED)
                }
            }
        }
        other => Err(u(format!("unknown command {other}"))),
    }
}

fn main() -> ExitCode {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    if argv.is_empty() || argv[0] == "-h" || argv[0] == "--help" {
        print!("{USAGE}");
        return ExitCode::from(if argv.is_empty() { 2 } else { 0 });
    }
    if argv[0] == "--version" {
        println!("cachekey-gate {}", env!("CARGO_PKG_VERSION"));
        return ExitCode::SUCCESS;
    }
    let code = match parse(argv) {
        Err(e) => {
            if e.is_empty() {
                print!("{USAGE}");
                0
            } else {
                eprintln!("cachekey-gate: {e}");
                exit::USAGE
            }
        }
        Ok(a) => match run(a) {
            Ok(c) => c,
            Err((c, e)) => {
                eprintln!("cachekey-gate: {e}");
                if c == exit::REFUSED || c == exit::INPUT || c == exit::ENVIRONMENT {
                    println!("CACHEKEY verdict=REFUSED reason={}", e.replace(' ', "_"));
                }
                c
            }
        },
    };
    ExitCode::from(code as u8)
}
