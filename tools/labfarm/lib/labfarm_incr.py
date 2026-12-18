"""labfarm incremental: compile only what a cache does not hold yet (prebake-fast). No knowledge of any program: four adapter commands.

  --covered CMD        optional; exit 0 = the whole job is already proven (e.g. a completeness stamp exists): SKIP everything.
  --list-needed CMD    stdout: one key per line, every key the job needs (e.g. the pipelines of a manifest under this environment).
  --list-present CMD   stdout: the keys the cache already holds (must be fast: an archive-only lookup, nothing compiled).
  --compile CMD        compiles the keys of the file {missing} (one key per line); only called when some are missing.
  --check CMD          optional; the proof at the end (e.g. the check that writes the stamp). Its exit code is the result.
Commands run with sh -c; {missing} {needed} {present} {state} are replaced by file paths in --state DIR.
After --compile, --list-present runs again: a key still missing is reported (STILL-MISSING n) and the exit is 1 unless --check passes.
Every stage prints 'STAGE <name> <seconds> s <result>'; the summary line is 'INCREMENTAL verdict=SKIP|COMPILED|NOTHING-MISSING|FAILED ...'.
"""
import os, subprocess, sys, time


def _run(cmd, files, capture=True):
    c = cmd
    for k, v in files.items():
        c = c.replace("{%s}" % k, v)
    r = subprocess.run(["sh", "-c", c], capture_output=capture, text=True)
    return r.returncode, (r.stdout if capture else "")


def _keys(text):
    return [l.strip() for l in text.splitlines() if l.strip()]


def cmd_incremental(a):
    st = a.state
    os.makedirs(st, exist_ok=True)
    files = {k: os.path.join(st, k + ".txt") for k in ("missing", "needed", "present")}
    files["state"] = st
    t0 = [time.time()]

    def stage(name, msg):
        n = time.time()
        print("STAGE %s %.1f s %s" % (name, n - t0[0], msg), flush=True)
        t0[0] = n

    if a.covered:
        rc, _ = _run(a.covered, files, capture=False)
        stage("covered", "yes" if rc == 0 else "no")
        if rc == 0:
            print("INCREMENTAL verdict=SKIP reason=covered")
            return 0
    rc, out = _run(a.list_needed, files)
    if rc != 0:
        print("INCREMENTAL verdict=FAILED stage=list-needed rc=%d" % rc)
        return 1
    needed = list(dict.fromkeys(_keys(out)))
    open(files["needed"], "w").write("".join(k + "\n" for k in needed))
    stage("list-needed", "%d keys" % len(needed))

    def present():
        rc, out = _run(a.list_present, files)
        if rc != 0:
            return None
        p = set(_keys(out))
        open(files["present"], "w").write("".join(k + "\n" for k in sorted(p)))
        return p

    p = present()
    if p is None:
        print("INCREMENTAL verdict=FAILED stage=list-present")
        return 1
    missing = [k for k in needed if k not in p]
    open(files["missing"], "w").write("".join(k + "\n" for k in missing))
    stage("list-present", "%d present, %d missing" % (len(needed) - len(missing), len(missing)))
    verdict = "NOTHING-MISSING"
    if missing:
        rc, _ = _run(a.compile, files, capture=False)
        stage("compile", "%d keys, rc %d" % (len(missing), rc))
        p = present()
        still = [k for k in missing if p is None or k not in p]
        stage("re-list", "STILL-MISSING %d" % len(still))
        verdict = "COMPILED"
        if rc != 0 or still:
            verdict = "FAILED"
    else:
        print("SKIP compile (0 missing)")
    if a.check:
        rc, _ = _run(a.check, files, capture=False)
        stage("check", "rc %d" % rc)
        if rc != 0:
            verdict = "FAILED"
    print("INCREMENTAL verdict=%s needed=%d missing=%d" % (verdict, len(needed), len(missing)))
    return 0 if verdict != "FAILED" else 1


def add_parser(sp):
    s = sp.add_parser("incremental", help="compile only the keys a cache lacks: covered / list-needed / list-present / compile / check adapters")
    s.add_argument("--state", required=True, help="directory for needed/present/missing lists")
    s.add_argument("--covered"); s.add_argument("--list-needed", required=True); s.add_argument("--list-present", required=True)
    s.add_argument("--compile", required=True); s.add_argument("--check")
    s.set_defaults(f=cmd_incremental)
