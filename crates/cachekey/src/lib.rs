//! Cache keys without guessing (see README.md).
//!
//! This crate is the ONE key derivation: the program under test, the prebake that fills the cache and every checker
//! call [`classify`] with the same [`Rules`] (embedded with `include_str!` in the program, read from the same file by
//! the tools, see [`OwnedRules::parse`]). It also owns the completeness stamp format. It does not decide launches:
//! the launch decision ("complete or refuse") is the `cachekey-gate` tool (crate `cachekey-tools`, layer L4).

use std::path::{Path, PathBuf};

use mpk_base::digest::Hasher;

/// How a project's environment variables map onto its caches.
#[derive(Debug, Clone)]
pub struct Rules<'a> {
    /// Only variables with this prefix count (configured by the host project, e.g. `MYAPP_`).
    pub prefix: &'a str,
    /// Variables that are keyed per cache entry, by the entries that read them.
    pub switches: &'a [&'a str],
    /// Variables that set a folder-level parameter (the loop limit...): reported apart, part of the fingerprint.
    pub folder: &'a [&'a str],
    /// Whole names of places and probes.
    pub volatile_names: &'a [&'a str],
    /// Name suffixes of places and probes (`_DIR`, `_OUT`).
    pub volatile_suffixes: &'a [&'a str],
    /// Allow list: names known to change behaviour that a cache depends on (counted, reported as `other`).
    pub affecting: &'a [&'a str],
    /// Allow list: names known NOT to change any cache (per-run knobs): ignored like places and probes.
    pub not_affecting: &'a [&'a str],
}

impl Rules<'_> {
    /// Whether `name` names a place, a probe or a per-run knob: no cache depends on it.
    pub fn volatile(&self, name: &str) -> bool {
        self.not_affecting.contains(&name)
            || self.volatile_names.contains(&name)
            || self.volatile_suffixes.iter().any(|s| name.ends_with(s))
    }
}

/// [`Rules`] that own their strings: parsed from the project's rules file (format `# cachekey.rules 1`).
///
/// One `KIND<TAB>VALUE` per line: `prefix`, `switch`, `folder`, `volatile`, `volatile-suffix`, `affecting`,
/// `not-affecting`. `#` lines are comments. The program embeds the same file with `include_str!`, so the program and
/// the tools classify with byte-identical rules; [`OwnedRules::digest`] names that file.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct OwnedRules {
    pub prefix: String,
    pub switches: Vec<String>,
    pub folder: Vec<String>,
    pub volatile_names: Vec<String>,
    pub volatile_suffixes: Vec<String>,
    pub affecting: Vec<String>,
    pub not_affecting: Vec<String>,
    /// 16 hex digits of the rules text.
    pub digest: String,
}

impl OwnedRules {
    /// Parses a rules text. Errors name the line; an unknown kind or a missing header is an error (no guessing).
    pub fn parse(text: &str) -> Result<OwnedRules, String> {
        let mut lines = text.lines();
        let head = lines.next().unwrap_or("").trim();
        if head != "# cachekey.rules 1" {
            return Err(format!("not a cachekey.rules 1 file (first line {head:?})"));
        }
        let mut r = OwnedRules { digest: digest16(text.as_bytes()), ..Default::default() };
        for (i, l) in lines.enumerate() {
            let l = l.trim_end();
            if l.trim().is_empty() || l.trim_start().starts_with('#') {
                continue;
            }
            let (k, v) = l.split_once('\t').ok_or_else(|| format!("line {}: want KIND<TAB>VALUE", i + 2))?;
            let v = v.trim().to_string();
            match k.trim() {
                "prefix" => r.prefix = v,
                "switch" => r.switches.push(v),
                "folder" => r.folder.push(v),
                "volatile" => r.volatile_names.push(v),
                "volatile-suffix" => r.volatile_suffixes.push(v),
                "affecting" => r.affecting.push(v),
                "not-affecting" => r.not_affecting.push(v),
                other => return Err(format!("line {}: unknown kind {other:?}", i + 2)),
            }
        }
        if r.prefix.is_empty() {
            return Err("no prefix line".into());
        }
        Ok(r)
    }

    /// Borrowed view for [`classify`]. The vectors of `&str` are owned by the caller (`OwnedRules::views`).
    pub fn views(&self) -> RuleViews<'_> {
        fn v(x: &[String]) -> Vec<&str> {
            x.iter().map(String::as_str).collect()
        }
        RuleViews {
            prefix: &self.prefix,
            switches: v(&self.switches),
            folder: v(&self.folder),
            volatile_names: v(&self.volatile_names),
            volatile_suffixes: v(&self.volatile_suffixes),
            affecting: v(&self.affecting),
            not_affecting: v(&self.not_affecting),
        }
    }
}

/// Holder of the `&str` slices of an [`OwnedRules`]; `rules()` gives the [`Rules`].
pub struct RuleViews<'a> {
    prefix: &'a str,
    switches: Vec<&'a str>,
    folder: Vec<&'a str>,
    volatile_names: Vec<&'a str>,
    volatile_suffixes: Vec<&'a str>,
    affecting: Vec<&'a str>,
    not_affecting: Vec<&'a str>,
}

impl RuleViews<'_> {
    pub fn rules(&self) -> Rules<'_> {
        Rules {
            prefix: self.prefix,
            switches: &self.switches,
            folder: &self.folder,
            volatile_names: &self.volatile_names,
            volatile_suffixes: &self.volatile_suffixes,
            affecting: &self.affecting,
            not_affecting: &self.not_affecting,
        }
    }
}

fn digest16(b: &[u8]) -> String {
    let mut h = Hasher::new();
    h.update(b);
    h.finish().hex()[..16].to_string()
}

/// What an environment means for the caches.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Report {
    pub switches: Vec<(String, String)>,
    pub folder: Vec<(String, String)>,
    /// Names on the `affecting` allow list.
    pub other: Vec<(String, String)>,
    /// Names on no list: counted in the fingerprint (the safe side) and REPORTED, never silently hashed. A caller
    /// prints them; a new per-run variable shows up here until the project classifies it.
    pub unknown: Vec<(String, String)>,
    pub ignored: Vec<String>,
    /// 16 hex digits.
    pub fingerprint: String,
}

/// Sorts `env` by `rules`; `base` (the build's own key: translator, version) is part of the fingerprint.
pub fn classify(rules: &Rules, base: &str, env: impl IntoIterator<Item = (String, String)>) -> Report {
    let mut all: Vec<(String, String)> = env.into_iter().filter(|(k, _)| k.starts_with(rules.prefix)).collect();
    all.sort();
    all.dedup_by(|a, b| a.0 == b.0);
    let (mut switches, mut folder, mut other, mut unknown, mut ignored) = (Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new());
    for (k, v) in all {
        if rules.folder.contains(&k.as_str()) {
            folder.push((k, v));
        } else if rules.switches.contains(&k.as_str()) {
            switches.push((k, v));
        } else if rules.affecting.contains(&k.as_str()) {
            other.push((k, v));
        } else if rules.volatile(&k) {
            ignored.push(k);
        } else {
            unknown.push((k, v));
        }
    }
    // Same hash input as before the allow list existed: other and unknown are one sorted run, so adding a name to the
    // allow list does not change any fingerprint.
    let mut counted: Vec<&(String, String)> = other.iter().chain(&unknown).collect();
    counted.sort();
    let mut h = Hasher::new();
    h.update(base.as_bytes());
    for (k, v) in switches.iter().chain(counted.into_iter()).chain(&folder) {
        h.update(format!("\n{k}={v}").as_bytes());
    }
    let fingerprint = h.finish().hex()[..16].to_string();
    Report { switches, folder, other, unknown, ignored, fingerprint }
}

/// A completeness stamp: `have` of `need` things a run with this fingerprint makes were found ready, checked
/// against one list (`list` = digest of that list) in one resolved cache directory, on one host, for one build.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Stamp {
    pub have: u64,
    pub need: u64,
    pub how: String,
    /// Digest of the checked list (what `need` counts).
    pub list: String,
    /// Host the check ran on.
    pub host: String,
    /// The cache directory the check read, canonical (symlinks resolved).
    pub cache_path: String,
    /// The build id of the program the check was made for.
    pub build: String,
    /// Stamp format version read from the file (1 = old stamp without list/host/path/build).
    pub version: u32,
}

impl Stamp {
    /// Percent complete. Nothing needed is NOT complete: a check that counted nothing proved nothing (0 %).
    pub fn percent(&self) -> f64 {
        if self.need == 0 { 0.0 } else { 100.0 * self.have as f64 / self.need as f64 }
    }
}

/// `<dir>/stamps/<fingerprint>.<list>`.
pub fn stamp_path(dir: &Path, fingerprint: &str, list: &str) -> PathBuf {
    dir.join("stamps").join(format!("{fingerprint}.{list}"))
}

/// Writes the stamp of `list` (atomically, by rename), format `# cachekey.stamp 2`.
pub fn write_stamp(dir: &Path, fingerprint: &str, list: &str, stamp: &Stamp) -> std::io::Result<()> {
    let path = stamp_path(dir, fingerprint, list);
    std::fs::create_dir_all(path.parent().expect("a stamp has a folder"))?;
    let tmp = path.with_extension(format!("tmp{}", std::process::id()));
    let one = |s: &str| s.replace(['\n', '\r'], " ");
    std::fs::write(
        &tmp,
        format!(
            "# cachekey.stamp 2\nhave={}\nneed={}\nhow={}\nlist={}\nhost={}\ncache_path={}\nbuild={}\n",
            stamp.have, stamp.need, one(&stamp.how), one(&stamp.list), one(&stamp.host), one(&stamp.cache_path), one(&stamp.build)
        ),
    )?;
    std::fs::rename(tmp, path)
}

/// Parses one stamp file. Unreadable numbers are `None` (the caller refuses).
pub fn parse_stamp(text: &str) -> Option<Stamp> {
    let get = |k: &str| text.lines().find_map(|l| l.strip_prefix(k)?.strip_prefix('=')).map(str::to_string);
    let num = |k: &str| get(k).and_then(|v| v.trim().parse::<u64>().ok());
    let version = if text.lines().next().is_some_and(|l| l.trim() == "# cachekey.stamp 2") { 2 } else { 1 };
    Some(Stamp {
        have: num("have")?,
        need: num("need")?,
        how: get("how").unwrap_or_default(),
        list: get("list").unwrap_or_default(),
        host: get("host").unwrap_or_default(),
        cache_path: get("cache_path").unwrap_or_default(),
        build: get("build").unwrap_or_default(),
        version,
    })
}

/// Every stamp of `fingerprint`: `(list name, Ok(stamp) | Err(why unreadable))`, sorted by list name.
/// A missing `stamps` folder is an empty vector.
pub fn read_stamps(dir: &Path, fingerprint: &str) -> Vec<(String, Result<Stamp, String>)> {
    let prefix = format!("{fingerprint}.");
    let mut out = Vec::new();
    let Ok(rd) = std::fs::read_dir(dir.join("stamps")) else { return out };
    for e in rd.flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        let Some(list) = name.strip_prefix(&prefix) else { continue };
        if list.contains(".tmp") || list.starts_with("tmp") {
            continue;
        }
        let r = match std::fs::read_to_string(e.path()) {
            Ok(text) => parse_stamp(&text).ok_or_else(|| "unreadable have/need".to_string()),
            Err(err) => Err(err.to_string()),
        };
        out.push((list.to_string(), r));
    }
    out.sort_by(|a, b| a.0.cmp(&b.0));
    out
}

/// Stamp reuse between equivalent environments (prebake-fast).
///
/// A program names its stamps by the fingerprint ITS rules give (`program fp`). When the rules gain `not-affecting`
/// names later, or a program predates them, two environments that differ only by those names get two program
/// fingerprints but one fingerprint under the current rules (`allow fp`). The index `<dir>/stamps-allow.tsv`
/// (`program_fp<TAB>allow_fp<TAB>rules_digest<TAB>note`) records which program fingerprints share an allow fp; a
/// stamp of one is valid for the others, because the current rules say no cache entry depends on what differs.
/// [`alias_stamps`] copies the stamp files under the new name (provenance kept, `how` gains `alias-of=`). Nothing is
/// stamped that a check did not write for an equivalent environment.
pub fn equivalence_index(dir: &Path) -> PathBuf {
    dir.join("stamps-allow.tsv")
}

/// Records `program_fp` ~ `allow_fp` under the rules `rules_digest` (idempotent).
pub fn record_equivalence(dir: &Path, program_fp: &str, allow_fp: &str, rules_digest: &str, note: &str) -> std::io::Result<()> {
    use std::io::Write;
    let p = equivalence_index(dir);
    let text = std::fs::read_to_string(&p).unwrap_or_default();
    if text.lines().any(|l| {
        let f: Vec<&str> = l.split('\t').collect();
        f.len() >= 3 && f[0] == program_fp && f[1] == allow_fp && f[2] == rules_digest
    }) {
        return Ok(());
    }
    std::fs::create_dir_all(dir)?;
    let mut f = std::fs::OpenOptions::new().create(true).append(true).open(p)?;
    writeln!(f, "{program_fp}\t{allow_fp}\t{rules_digest}\t{}", note.replace(['\n', '\t'], " "))
}

/// Sum of the readable stamps of `fp` as a percent; `None` when there is none, one is unreadable, or need is 0.
pub fn stamps_percent(dir: &Path, fp: &str) -> Option<f64> {
    let all = read_stamps(dir, fp);
    if all.is_empty() {
        return None;
    }
    let (mut have, mut need) = (0u64, 0u64);
    for (_, s) in &all {
        let s = s.as_ref().ok()?;
        have += s.have;
        need += s.need;
    }
    (need > 0).then(|| 100.0 * have as f64 / need as f64)
}

/// Another program fingerprint with the same `allow_fp` and rules whose stamps reach `min` percent (the best one).
pub fn find_equivalent(dir: &Path, program_fp: &str, allow_fp: &str, rules_digest: &str, min: f64) -> Option<(String, f64)> {
    let text = std::fs::read_to_string(equivalence_index(dir)).ok()?;
    let mut best: Option<(String, f64)> = None;
    for l in text.lines() {
        let f: Vec<&str> = l.split('\t').collect();
        if f.len() < 3 || f[0] == program_fp || f[1] != allow_fp || f[2] != rules_digest {
            continue;
        }
        if let Some(p) = stamps_percent(dir, f[0]) {
            if p >= min && best.as_ref().is_none_or(|b| p > b.1) {
                best = Some((f[0].to_string(), p));
            }
        }
    }
    best
}

/// Copies every stamp of `from` as a stamp of `to` (same list, host, cache path, build; `how` += `; alias-of=<from> <note>`).
/// Returns the number of lists copied; an unreadable source stamp is an error (nothing is half-copied silently).
pub fn alias_stamps(dir: &Path, from: &str, to: &str, note: &str) -> std::io::Result<usize> {
    let all = read_stamps(dir, from);
    let mut n = 0;
    for (list, s) in all {
        let s = s.map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, format!("stamp {from}.{list}: {e}")))?;
        let how = format!("{}; alias-of={from} {note}", s.how);
        write_stamp(dir, to, &list, &Stamp { how, version: 2, ..s })?;
        n += 1;
    }
    Ok(n)
}

#[cfg(test)]
mod tests {
    use super::*;

    const R: Rules = Rules {
        prefix: "APP_",
        switches: &["APP_LEAN"],
        folder: &["APP_LIMIT"],
        volatile_names: &["APP_PROBES"],
        volatile_suffixes: &["_DIR", "_OUT"],
        affecting: &[],
        not_affecting: &[],
    };

    fn env(p: &[(&str, &str)]) -> Vec<(String, String)> {
        p.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect()
    }

    fn tdir(name: &str) -> PathBuf {
        let base = std::env::var_os("MPK_TEST_DIR").map(PathBuf::from).unwrap_or_else(|| {
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../target/mpk-test")
        });
        let d = base.join(format!("cachekey-{name}-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&d);
        d
    }

    #[test]
    fn the_fingerprint_follows_behaviour_not_places_or_probes() {
        let a = classify(&R, "b1", env(&[("HOME", "/x"), ("APP_LEAN", "1")]));
        assert_eq!(a.switches, [("APP_LEAN".to_string(), "1".to_string())]);
        let same = classify(&R, "b1", env(&[("APP_LEAN", "1"), ("APP_CACHE_DIR", "/c"), ("APP_PROBES", "1"), ("APP_RUN_OUT", "/o")]));
        assert_eq!(a.fingerprint, same.fingerprint);
        assert_eq!(same.ignored, ["APP_CACHE_DIR", "APP_PROBES", "APP_RUN_OUT"]);
        let fwd = classify(&R, "b1", env(&[("APP_LEAN", "1"), ("APP_M4", "1")]));
        let rev = classify(&R, "b1", env(&[("APP_M4", "1"), ("APP_LEAN", "1")]));
        assert_eq!(fwd.fingerprint, rev.fingerprint);
        assert_ne!(a.fingerprint, fwd.fingerprint, "APP_M4 is behaviour a script cannot classify");
        assert_eq!(fwd.unknown, [("APP_M4".to_string(), "1".to_string())], "an unclassified name is reported");
        assert_ne!(a.fingerprint, classify(&R, "b2", env(&[("APP_LEAN", "1")])).fingerprint);
        assert_ne!(a.fingerprint, classify(&R, "b1", env(&[("APP_LEAN", "0")])).fingerprint);
        let lim = classify(&R, "b1", env(&[("APP_LIMIT", "9")]));
        assert_eq!(lim.folder.len(), 1);
        assert_ne!(lim.fingerprint, classify(&R, "b1", env(&[])).fingerprint);
    }

    #[test]
    fn the_allow_list_moves_names_without_changing_fingerprints_and_drops_per_run_knobs() {
        let allow = Rules { affecting: &["APP_M4"], not_affecting: &["APP_WATCHDOG"], ..R.clone() };
        let e = env(&[("APP_LEAN", "1"), ("APP_M4", "1")]);
        let before = classify(&R, "b1", e.clone());
        let after = classify(&allow, "b1", e);
        assert_eq!(before.fingerprint, after.fingerprint, "classifying a name must not move a fingerprint");
        assert!(after.unknown.is_empty() && after.other.len() == 1);
        let knob = classify(&allow, "b1", env(&[("APP_LEAN", "1"), ("APP_M4", "1"), ("APP_WATCHDOG", "0")]));
        assert_eq!(knob.fingerprint, after.fingerprint, "a per-run knob never changes the fingerprint");
        assert_eq!(knob.ignored, ["APP_WATCHDOG"]);
    }

    #[test]
    fn rules_file_round_trip_and_refusals() {
        let text = "# cachekey.rules 1\nprefix\tAPP_\nswitch\tAPP_LEAN\nfolder\tAPP_LIMIT\nvolatile\tAPP_PROBES\nvolatile-suffix\t_DIR\nvolatile-suffix\t_OUT\n";
        let o = OwnedRules::parse(text).unwrap();
        let v = o.views();
        let env1 = env(&[("APP_LEAN", "1"), ("APP_M4", "1"), ("APP_X_DIR", "/d")]);
        assert_eq!(classify(&v.rules(), "b1", env1.clone()), classify(&R, "b1", env1), "file rules == built-in rules");
        assert_eq!(o.digest.len(), 16);
        assert!(OwnedRules::parse("prefix\tAPP_\n").is_err(), "no header");
        assert!(OwnedRules::parse("# cachekey.rules 1\nprefx\tAPP_\n").is_err(), "unknown kind");
        assert!(OwnedRules::parse("# cachekey.rules 1\nswitch\tAPP_A\n").is_err(), "no prefix");
    }

    #[test]
    fn equivalent_environments_share_one_stamp_and_a_cache_switch_does_not() {
        // the program's (older) rules know no per-run knob; the current rules mark APP_WATCHDOG not-affecting
        let current = Rules { not_affecting: &["APP_WATCHDOG"], ..R.clone() };
        let a = env(&[("APP_LEAN", "1")]);
        let a_knob = env(&[("APP_LEAN", "1"), ("APP_WATCHDOG", "0")]);
        let a_switch = env(&[("APP_LEAN", "0")]);
        let (pa, pk, ps) = (classify(&R, "b1", a.clone()), classify(&R, "b1", a_knob.clone()), classify(&R, "b1", a_switch.clone()));
        let (aa, ak, as_) = (classify(&current, "b1", a), classify(&current, "b1", a_knob), classify(&current, "b1", a_switch));
        assert_ne!(pa.fingerprint, pk.fingerprint, "the program's own rules count the knob");
        assert_eq!(aa.fingerprint, ak.fingerprint, "A vs A + non-cache knob: same allow fp");
        assert_ne!(aa.fingerprint, as_.fingerprint, "A vs A + cache switch: different allow fp");
        let dir = tdir("alias");
        let s = Stamp { have: 100, need: 100, how: "check".into(), list: "l1".into(), host: "h".into(), cache_path: "/c".into(), build: "b1".into(), version: 2 };
        write_stamp(&dir, &pa.fingerprint, "l1", &s).unwrap();
        record_equivalence(&dir, &pa.fingerprint, &aa.fingerprint, "r2", "A").unwrap();
        record_equivalence(&dir, &pa.fingerprint, &aa.fingerprint, "r2", "A").unwrap();
        assert_eq!(std::fs::read_to_string(equivalence_index(&dir)).unwrap().lines().count(), 1, "idempotent index");
        assert!(stamps_percent(&dir, &pk.fingerprint).is_none());
        let (src, p) = find_equivalent(&dir, &pk.fingerprint, &ak.fingerprint, "r2", 99.0).expect("an equivalent stamped env");
        assert_eq!((src.as_str(), p), (pa.fingerprint.as_str(), 100.0));
        assert!(find_equivalent(&dir, &pk.fingerprint, &ak.fingerprint, "r1", 99.0).is_none(), "other rules: no reuse");
        assert!(find_equivalent(&dir, &ps.fingerprint, &as_.fingerprint, "r2", 99.0).is_none(), "cache switch: no reuse");
        assert_eq!(alias_stamps(&dir, &src, &pk.fingerprint, "allow=x").unwrap(), 1);
        let got = read_stamps(&dir, &pk.fingerprint);
        let g = got[0].1.as_ref().unwrap();
        assert_eq!((g.have, g.need, g.list.as_str(), g.build.as_str()), (100, 100, "l1", "b1"));
        assert!(g.how.contains(&format!("alias-of={}", pa.fingerprint)));
        std::fs::write(dir.join("stamps").join(format!("{}.bad", pa.fingerprint)), "have=x\n").unwrap();
        assert!(alias_stamps(&dir, &pa.fingerprint, "zz", "").is_err(), "unreadable source refuses");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn stamps_carry_their_provenance_and_nothing_needed_is_zero_percent() {
        let dir = tdir("stamps");
        assert!(read_stamps(&dir, "abc").is_empty());
        let s = Stamp { have: 995, need: 1000, how: "check".into(), list: "l1".into(), host: "host-a".into(), cache_path: "/c".into(), build: "b1".into(), version: 2 };
        write_stamp(&dir, "abc", "a", &s).unwrap();
        write_stamp(&dir, "abc", "b", &Stamp { need: 0, ..s.clone() }).unwrap();
        std::fs::write(dir.join("stamps/abc.old"), "have=5\nneed=5\nhow=v1\n").unwrap();
        let all = read_stamps(&dir, "abc");
        assert_eq!(all.len(), 3);
        assert_eq!(all[0].1.as_ref().unwrap(), &s);
        assert_eq!(all[1].1.as_ref().unwrap().percent(), 0.0, "need==0 is not complete");
        assert_eq!(all[2].1.as_ref().unwrap().version, 1);
        assert!(read_stamps(&dir, "abd").is_empty());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
