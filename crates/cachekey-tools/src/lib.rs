//! The launch decision over `cachekey` stamps (layer L4, see README.md). Fail closed: anything not proven is refused.

use cachekey::Stamp;

/// What the stamps must match for the run that is about to start.
#[derive(Debug, Clone, Default)]
pub struct Expect {
    /// Build id of the program that will run.
    pub build: String,
    /// Host the stamps must come from (normally this host).
    pub host: String,
    /// Canonical path of the cache directory the run will use.
    pub cache_path: String,
    /// Required `(list name, list digest)` pairs: each must have a stamp with that digest. Empty: any list counts.
    pub lists: Vec<(String, String)>,
    /// Percent asked (100 = complete).
    pub require: f64,
}

/// The verdict and its one-line reason.
#[derive(Debug, Clone, PartialEq)]
pub struct Verdict {
    pub ok: bool,
    pub have: u64,
    pub need: u64,
    pub line: String,
    /// One entry per reason the run was refused.
    pub reasons: Vec<String>,
}

/// Judges the stamps of one fingerprint. Refuses on: no stamp, an unreadable stamp, an old stamp (no provenance),
/// need == 0 in any stamp, a stamp whose build / host / cache path / list digest differs from `want`, a required list
/// without a stamp, or a total below `want.require`. There is no report-only mode here: a caller that only reports
/// prints `line` and ignores `ok` itself, and says so.
pub fn judge(fingerprint: &str, stamps: &[(String, Result<Stamp, String>)], want: &Expect) -> Verdict {
    let mut reasons = Vec::new();
    let (mut have, mut need) = (0u64, 0u64);
    if stamps.is_empty() {
        reasons.push("no completeness stamp for this fingerprint".to_string());
    }
    for (list, r) in stamps {
        let s = match r {
            Ok(s) => s,
            Err(e) => {
                reasons.push(format!("stamp {list}: {e}"));
                continue;
            }
        };
        if s.version < 2 {
            reasons.push(format!("stamp {list}: old format without list/host/path/build (re-stamp it)"));
            continue;
        }
        if s.need == 0 {
            reasons.push(format!("stamp {list}: need=0 (a check that counted nothing proves nothing)"));
        }
        for (what, got, exp) in [("build", &s.build, &want.build), ("host", &s.host, &want.host), ("cache path", &s.cache_path, &want.cache_path)] {
            if got != exp {
                reasons.push(format!("stamp {list}: {what} {got:?} != expected {exp:?}"));
            }
        }
        if let Some((_, d)) = want.lists.iter().find(|(n, _)| n == list) {
            if &s.list != d {
                reasons.push(format!("stamp {list}: list digest {} != expected {d}", s.list));
            }
        }
        have += s.have;
        need += s.need;
    }
    for (n, _) in &want.lists {
        if !stamps.iter().any(|(l, _)| l == n) {
            reasons.push(format!("required list {n} has no stamp"));
        }
    }
    let pct = if need == 0 { 0.0 } else { 100.0 * have as f64 / need as f64 };
    if reasons.is_empty() && pct < want.require {
        reasons.push(format!("{have}/{need} ({pct:.1} %) below the required {:.1} %", want.require));
    }
    let ok = reasons.is_empty();
    let line = if ok {
        format!("cache key {fingerprint} complete {have}/{need} ({pct:.1} %) build {} lists {}", want.build, stamps.len())
    } else {
        format!("cache key {fingerprint} REFUSED: {}", reasons.join("; "))
    };
    Verdict { ok, have, need, line, reasons }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn st(have: u64, need: u64) -> Stamp {
        Stamp { have, need, how: "t".into(), list: "d1".into(), host: "host-a".into(), cache_path: "/c".into(), build: "b1".into(), version: 2 }
    }
    fn want() -> Expect {
        Expect { build: "b1".into(), host: "host-a".into(), cache_path: "/c".into(), lists: vec![], require: 100.0 }
    }

    #[test]
    fn complete_passes() {
        let v = judge("fp", &[("a".into(), Ok(st(10, 10)))], &want());
        assert!(v.ok, "{}", v.line);
    }

    // Seeded failures: each MUST refuse.
    #[test]
    fn seeded_failures_refuse() {
        let w = want();
        let cases: Vec<(&str, Vec<(String, Result<Stamp, String>)>, Expect)> = vec![
            ("no stamp", vec![], w.clone()),
            ("need zero", vec![("a".into(), Ok(st(0, 0)))], w.clone()),
            ("below", vec![("a".into(), Ok(st(9, 10)))], w.clone()),
            ("build", vec![("a".into(), Ok(Stamp { build: "b0".into(), ..st(10, 10) }))], w.clone()),
            ("host", vec![("a".into(), Ok(Stamp { host: "host-b".into(), ..st(10, 10) }))], w.clone()),
            ("path", vec![("a".into(), Ok(Stamp { cache_path: "/other".into(), ..st(10, 10) }))], w.clone()),
            ("old", vec![("a".into(), Ok(Stamp { version: 1, ..st(10, 10) }))], w.clone()),
            ("unreadable", vec![("a".into(), Err("bad".into()))], w.clone()),
            ("list digest", vec![("a".into(), Ok(st(10, 10)))], Expect { lists: vec![("a".into(), "d2".into())], ..w.clone() }),
            ("list missing", vec![("a".into(), Ok(st(10, 10)))], Expect { lists: vec![("b".into(), "d1".into())], ..w.clone() }),
            ("zero require still needs need>0", vec![("a".into(), Ok(st(0, 0)))], Expect { require: 0.0, ..w.clone() }),
        ];
        for (name, s, e) in cases {
            let v = judge("fp", &s, &e);
            assert!(!v.ok, "seeded failure '{name}' passed: {}", v.line);
            assert!(v.line.contains("REFUSED"), "{name}: {}", v.line);
        }
    }
}
