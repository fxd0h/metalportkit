//! cachekey-gate end to end, with seeded failures that MUST refuse.
use std::path::PathBuf;
use std::process::Command;

fn dir(name: &str) -> PathBuf {
    let base = std::env::var_os("MPK_TEST_DIR").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../target/mpk-test"));
    let d = base.join(format!("cachekey-gate-{name}-{}", std::process::id()));
    std::fs::create_dir_all(&d).unwrap();
    d
}

fn gate(args: &[&str]) -> (i32, String) {
    let o = Command::new(env!("CARGO_BIN_EXE_cachekey-gate")).args(args).env_remove("APP_LEAN").env_remove("APP_M4").output().unwrap();
    (o.status.code().unwrap_or(-1), format!("{}{}", String::from_utf8_lossy(&o.stdout), String::from_utf8_lossy(&o.stderr)))
}

#[test]
fn stamp_then_check_and_seeded_failures() {
    let d = dir("e2e");
    let rules = d.join("rules.tsv");
    std::fs::write(&rules, "# cachekey.rules 1\nprefix\tAPP_\nswitch\tAPP_LEAN\nvolatile-suffix\t_DIR\n").unwrap();
    let env = d.join("run.env");
    std::fs::write(&env, "APP_LEAN=1\nAPP_M4=1\nAPP_OUT_DIR=/x\n").unwrap();
    let cache = d.join("cache");
    std::fs::create_dir_all(&cache).unwrap();
    let (r, e, c) = (rules.to_str().unwrap(), env.to_str().unwrap(), cache.to_str().unwrap());
    let base = ["--rules", r, "--base", "k1", "--env-file", e, "--no-process-env"];
    let with = |extra: &[&str]| -> Vec<String> { base.iter().chain(extra).map(|s| s.to_string()).collect() };
    let run = |cmd: &str, extra: &[&str]| { let mut v = vec![cmd.to_string()]; v.extend(with(extra)); let v: Vec<&str> = v.iter().map(|s| s.as_str()).collect(); gate(&v) };

    let (code, out) = run("fingerprint", &[]);
    assert_eq!(code, 0, "{out}");
    assert!(out.contains("unknown=1") && out.contains("APP_M4"), "unknown names are reported: {out}");

    // seeded: no stamp yet
    let (code, out) = run("check", &["--dir", c, "--build", "b1", "--host", "host-a"]);
    assert_eq!(code, 78, "no stamp must refuse: {out}");
    // seeded: need=0 cannot be stamped
    let (code, _) = run("stamp", &["--dir", c, "--build", "b1", "--host", "host-a", "--list", "main", "--list-digest", "d1", "--have", "0", "--need", "0"]);
    assert_eq!(code, 2);
    let (code, out) = run("stamp", &["--dir", c, "--build", "b1", "--host", "host-a", "--list", "main", "--list-digest", "d1", "--have", "10", "--need", "10"]);
    assert_eq!(code, 0, "{out}");
    let (code, out) = run("check", &["--dir", c, "--build", "b1", "--host", "host-a", "--list", "main=d1"]);
    assert_eq!(code, 0, "complete: {out}");
    // seeded mismatches
    for (what, extra) in [
        ("build", vec!["--dir", c, "--build", "b2", "--host", "host-a"]),
        ("host", vec!["--dir", c, "--build", "b1", "--host", "host-b"]),
        ("list digest", vec!["--dir", c, "--build", "b1", "--host", "host-a", "--list", "main=d9"]),
        ("missing list", vec!["--dir", c, "--build", "b1", "--host", "host-a", "--list", "other=d1"]),
        ("missing dir", vec!["--dir", "/nonexistent/cachekey", "--build", "b1", "--host", "host-a"]),
    ] {
        let (code, out) = run("check", &extra);
        assert_eq!(code, 78, "seeded {what} must refuse: {out}");
    }
    // seeded: a different environment has another fingerprint and so no stamp
    std::fs::write(&env, "APP_LEAN=0\n").unwrap();
    let (code, out) = run("check", &["--dir", c, "--build", "b1", "--host", "host-a"]);
    assert_eq!(code, 78, "other env: {out}");
    // dry reports and says so
    let (code, out) = run("check", &["--dir", c, "--build", "b1", "--host", "host-a", "--dry"]);
    assert!(code == 0 && out.contains("REPORT-ONLY") && out.contains("report only"), "{out}");
    // seeded: rules file missing / bad
    let (code, _) = gate(&["check", "--rules", "/nonexistent/rules", "--base", "k", "--dir", c, "--build", "b"]);
    assert_eq!(code, 3);
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn reuse_covers_aliases_equivalent_envs_and_needs_a_check_for_a_cache_switch() {
    let d = dir("reuse");
    let old = d.join("old.tsv"); // the rules the program was built with: no per-run knob known
    std::fs::write(&old, "# cachekey.rules 1\nprefix\tAPP_\nswitch\tAPP_LEAN\nvolatile-suffix\t_DIR\n").unwrap();
    let cur = d.join("cur.tsv"); // current rules: APP_WATCHDOG never reaches a cache
    std::fs::write(&cur, "# cachekey.rules 1\nprefix\tAPP_\nswitch\tAPP_LEAN\nvolatile-suffix\t_DIR\nnot-affecting\tAPP_WATCHDOG\n").unwrap();
    let cache = d.join("cache");
    std::fs::create_dir_all(&cache).unwrap();
    let (o, cu, c) = (old.to_str().unwrap().to_string(), cur.to_str().unwrap().to_string(), cache.to_str().unwrap().to_string());
    let envf = |n: &str, t: &str| { let p = d.join(n); std::fs::write(&p, t).unwrap(); p.to_str().unwrap().to_string() };
    let (a, ak, asw) = (envf("a.env", "APP_LEAN=1\n"), envf("ak.env", "APP_LEAN=1\nAPP_WATCHDOG=0\n"), envf("as.env", "APP_LEAN=0\n"));
    let fp = |rules: &str, e: &str| { let (c, out) = gate(&["fingerprint", "--rules", rules, "--base", "k1", "--env-file", e, "--no-process-env"]); assert_eq!(c, 0); out.lines().next().unwrap().to_string() };
    let (pa, pk, ps) = (fp(&o, &a), fp(&o, &ak), fp(&o, &asw));
    assert_ne!(pa, pk, "the program's rules count the knob");
    assert_eq!(fp(&cu, &a), fp(&cu, &ak), "same allow fp");
    let reuse = |e: &str, pfp: &str| gate(&["reuse", "--rules", &cu, "--base", "k1", "--env-file", e, "--no-process-env", "--dir", &c, "--program-fp", pfp]);
    let (code, out) = reuse(&a, &pa);
    assert_eq!(code, 78, "nothing stamped yet: {out}");
    assert!(out.contains("verdict=NEED"));
    let (code, out) = gate(&["stamp", "--rules", &o, "--base", "k1", "--env-file", &a, "--no-process-env", "--dir", &c, "--build", "b1", "--host", "h", "--list", "main", "--list-digest", "d1", "--have", "10", "--need", "10"]);
    assert_eq!(code, 0, "{out}");
    let (code, out) = reuse(&a, &pa);
    assert!(code == 0 && out.contains("verdict=COVERED"), "{out}");
    let (code, out) = reuse(&ak, &pk);
    assert!(code == 0 && out.contains("verdict=ALIASED") && out.contains(&format!("from={pa}")), "A + knob reuses A: {out}");
    let (code, out) = gate(&["check", "--rules", &o, "--base", "k1", "--env-file", &ak, "--no-process-env", "--dir", &c, "--build", "b1", "--host", "h", "--list", "main=d1"]);
    assert_eq!(code, 0, "the gate accepts the alias (same build, host, dir, list): {out}");
    let (code, out) = reuse(&asw, &ps);
    assert!(code == 78 && out.contains("verdict=NEED"), "a cache switch needs its own check: {out}");
    let (code, out) = gate(&["reuse", "--rules", &o, "--base", "k1", "--env-file", &ak, "--no-process-env", "--dir", &c, "--program-fp", &ps]);
    assert_eq!(code, 78, "another rules digest never reuses: {out}");
}
