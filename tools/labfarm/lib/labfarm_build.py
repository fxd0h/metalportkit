"""labfarm build: send a build to the first host whose build queue is short enough, then bring its artefacts back
VERIFIED. (Moved from `runkit build`, which now only forwards here: placing work on machines is labfarm's job,
ARCHITECTURE.md section 2.)

  labfarm build --hosts a,b,c --max-queue N [--cwd DIR] [--priority P] [--no-wait] [--timeout S] [--probe-timeout S]
                [--artefact REL]... [--dest DIR] [--build-id ID] -- CMD...
  labfarm verify MANIFEST [--root DIR]

Routing. For each host in order: ask it for its jobs (`runkit jobs --json`) and count the class-build jobs queued or
running. A listing that is not all JSON lines is unreadable: the host is skipped (never counted as an empty queue).
The first host with a queue shorter than N gets the build (`runkit start --class build` there). Nothing eligible:
exit 75, nothing started.

Hosts. `local` is this machine. Another name is, in order: a machine of the labfarm inventory
([labfarm.machines.NAME]: transport local, or its `host` over its ssh command), MPK_LABFARM_HOSTS_<NAME> (legacy
MPK_RUNKIT_HOSTS_<NAME>), else the name itself as an ssh target. MPK_LABFARM_SSH (legacy MPK_RUNKIT_SSH) is the ssh
command for non-inventory hosts; MPK_LABFARM_REMOTE_RUNKIT (legacy MPK_RUNKIT_REMOTE_RUNKIT) the runkit command there.

Artefacts (--artefact, needs --cwd and --dest, implies waiting). After the build succeeds: the build host hashes each
artefact (files, or every file under a directory; sha256 and size) -> a labfarm.manifest (build id, host, job);
the files are copied to DEST/.incoming-<job>/, RE-HASHED here and compared; only a full match moves them into DEST
and writes DEST/labfarm.manifest.json (verified: this host, time). Any difference: exit 1, nothing moved, the
incoming copy stays for inspection. A launch is then gated on that manifest: `labfarm verify DEST/labfarm.manifest.json`
or `runkit-fresh-gate --manifest` (re-hash again, refuse 78 until the local files match).

Record: one JSON line per routed build in $MPK_HOME/labfarm/builds.jsonl, and `BUILD host=H job=ID ...` on stdout;
`ARTEFACTS verdict=VERIFIED|MISMATCH build=.. files=N dest=..` after a copy. Exit: the wait's code (0 built, 1 failed,
70 lost, 124 cap), 1 artefact mismatch, 6/7 as `runkit start`, 75 no host eligible, 78 verify refused, 2 usage.
"""
import json, os, shlex, socket, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
import labfarm_cfg as cfg  # noqa: E402
import mpk_manifest  # noqa: E402
import mpk_secrets as secrets  # noqa: E402

USAGE = __doc__


def _env(name, default=None):
    v = os.environ.get("MPK_LABFARM_" + name)
    if v is None:
        v = os.environ.get("MPK_RUNKIT_" + name)
    return default if v is None else v


def _machine(host):
    try:
        return cfg.machines().get(host)
    except Exception:
        return None


def target(host):
    v = _env("HOSTS_" + host.upper())
    return str(v) if v else host


def shell_argv(host, script):
    """argv that runs a shell line on host."""
    if host == "local":
        return ["sh", "-c", script]
    m = _machine(host)
    if m is not None:
        if m.get("transport", "ssh" if m.get("host") else "local") == "local":
            return ["sh", "-c", script]
        ssh = shlex.split(str(cfg.get("", "ssh_bin", "ssh"))) + list(m.get("ssh_opts", ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]))
        return ssh + [m["host"], script]
    return shlex.split(_env("SSH", "ssh")) + [target(host), script]


def runkit_cmd(host):
    v = _env("REMOTE_RUNKIT")
    if v:
        return v
    if host == "local":
        sib = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "runkit", "bin", "runkit"))
        return sib if os.path.exists(sib) else "runkit"
    return "runkit"


def _run(argv, timeout):
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 255, "", str(e)
    return r.returncode, r.stdout, r.stderr


def run_on(host, argv, timeout, cwd=None):
    line = " ".join(shlex.quote(x) for x in [runkit_cmd(host)] + argv)
    if cwd:
        line = "cd %s && %s" % (shlex.quote(cwd), line)
    return _run(shell_argv(host, line), timeout)


def queue_len(host, probe_timeout):
    """-> (n, why): builds queued or running on host; n is None when the host cannot tell."""
    rc, out, err = run_on(host, ["jobs", "--json"], probe_timeout)
    if rc not in (0, 1):       # 1 = an unacknowledged lost job exists: the listing is still valid
        return None, "cannot list jobs (exit %d: %s)" % (rc, err.strip()[:80])
    if rc == 1 and not out.strip():     # a lost job would stand in the listing: this is a tool that failed
        return None, "cannot list jobs (exit 1 and no listing: %s)" % (err.strip().splitlines() or ["no words"])[-1][:80]
    n = 0
    for l in out.splitlines():
        if not l.strip():
            continue
        try:
            d = json.loads(l)
        except ValueError:
            return None, "unreadable job listing (not JSON lines: %r)" % l[:40]
        if not isinstance(d, dict):
            return None, "unreadable job listing (not an object)"
        if d.get("class") == "build" and d.get("state") in ("queued", "running"):
            n += 1
    return n, ""


HASH_SH = r'''cd %(cwd)s || exit 3
for a in %(arts)s; do
  if [ -d "$a" ]; then n=$(find "$a" -type f) || echo "MISSING part of $a (cannot be read)" >&2; [ -n "$n" ] && printf '%%s\n' "$n" || echo "MISSING files in $a" >&2; elif [ -f "$a" ]; then echo "$a"; else echo "MISSING $a" >&2; fi
done | while IFS= read -r f; do
  s=$(wc -c < "$f" | tr -d ' ')
  h=$( (shasum -a 256 "$f" 2>/dev/null || sha256sum "$f") | cut -d' ' -f1)
  [ -n "$h" ] || echo "MISSING hash of $f (cannot be read)" >&2
  x=-; [ -x "$f" ] && x=x
  echo "$h $s $x $f"
done'''


def fetch_artefacts(host, cwd, arts, dest, build, job):
    """-> exit code. Remote manifest, copy, local re-hash, move into dest only on a full match."""
    script = HASH_SH % {"cwd": shlex.quote(cwd), "arts": " ".join(shlex.quote(a) for a in arts)}
    rc, out, err = _run(shell_argv(host, script), 600)
    if rc != 0 or "MISSING" in err:
        print("ARTEFACTS verdict=MISMATCH build=%s reason=%s" % (build, ("missing on %s: " % host + err.strip()[:120]) if "MISSING" in err else "hash on %s exited %d" % (host, rc)))
        return 1
    execs, lines = set(), []
    for l in out.splitlines():
        p = l.split(None, 3)
        if len(p) == 4:
            if p[2] == "x":
                execs.add(p[3])
            lines.append("%s %s %s" % (p[0], p[1], p[3]))
    try:
        m = mpk_manifest.from_lines("\n".join(lines), build, job, host, cwd)
    except ValueError as e:
        print("ARTEFACTS verdict=MISMATCH build=%s reason=%s" % (build, e))
        return 1
    inc = os.path.join(dest, ".incoming-%s" % (job or build))
    for e in m["files"]:
        p = os.path.join(inc, e["path"])
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".part", "wb") as f:
            r = subprocess.run(shell_argv(host, "cd %s && cat %s" % (shlex.quote(cwd), shlex.quote(e["path"]))),
                               stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.PIPE)
        if r.returncode:
            print("ARTEFACTS verdict=MISMATCH build=%s reason=copy of %s failed (%d)" % (build, e["path"], r.returncode))
            return 1
        os.replace(p + ".part", p)
        try:
            os.chmod(p, 0o755 if e["path"] in execs else 0o644)
        except OSError:
            pass
    bad = mpk_manifest.verify(m, inc)
    mpk_manifest.save(os.path.join(inc, "labfarm.manifest.json"), m)
    if bad:
        print("ARTEFACTS verdict=MISMATCH build=%s files=%d incoming=%s first=%s" % (build, len(m["files"]), inc, bad[0]))
        return 1
    for e in m["files"]:
        src, dst = os.path.join(inc, e["path"]), os.path.join(dest, e["path"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.replace(src, dst)
    m["root"] = os.path.abspath(dest)
    bad = mpk_manifest.verify(m, dest)
    if bad:
        print("ARTEFACTS verdict=MISMATCH build=%s dest=%s first=%s" % (build, dest, bad[0]))
        return 1
    m["verified"] = {"host": socket.gethostname(), "time": int(time.time()), "root": os.path.abspath(dest)}
    mpk_manifest.save(os.path.join(dest, "labfarm.manifest.json"), m)
    os.replace(os.path.join(inc, "labfarm.manifest.json"), os.path.join(inc, "remote.manifest.json"))
    print("ARTEFACTS verdict=VERIFIED build=%s host=%s files=%d dest=%s" % (build, host, len(m["files"]), dest))
    return 0


def main(argv):
    hosts, maxq, cwd, prio, wait, tmo, ptmo, cmd = None, None, None, 0, True, None, 20.0, None
    arts, dest, build_id = [], None, None
    i = 0
    try:
        while i < len(argv):
            x = argv[i]
            if x == "--":
                cmd = argv[i + 1:]
                break
            if x in ("-h", "--help"):
                sys.stdout.write(USAGE)
                return 0
            if x == "--no-wait":
                wait = False
            elif x == "--hosts":
                hosts = [h for h in argv[i + 1].split(",") if h]
                i += 1
            elif x == "--max-queue":
                maxq = int(argv[i + 1]); i += 1
            elif x == "--cwd":
                cwd = argv[i + 1]; i += 1
            elif x == "--priority":
                prio = int(argv[i + 1]); i += 1
            elif x == "--timeout":
                tmo = argv[i + 1]; int(tmo); i += 1
            elif x == "--probe-timeout":
                ptmo = float(argv[i + 1]); i += 1
            elif x == "--artefact":
                arts.append(argv[i + 1]); i += 1
            elif x == "--dest":
                dest = argv[i + 1]; i += 1
            elif x == "--build-id":
                build_id = argv[i + 1]; i += 1
            else:
                raise ValueError(x)
            i += 1
    except (IndexError, ValueError):
        sys.stderr.write(USAGE)
        return 2
    if not hosts or maxq is None or not cmd:
        sys.stderr.write(USAGE)
        return 2
    if arts and (not cwd or not dest or not wait):
        sys.stderr.write("labfarm build: --artefact needs --cwd (where the build runs) and --dest, and cannot use --no-wait\n")
        return 2
    seen, chosen = [], None
    for h in hosts:
        n, why = queue_len(h, ptmo)
        if n is None:
            print("HOST %s skipped: %s" % (h, why))
            seen.append({"host": h, "queue": None, "skipped": why})
            continue
        seen.append({"host": h, "queue": n})
        if n < maxq:
            chosen = h
            break
        print("HOST %s busy: build queue %d >= %d" % (h, n, maxq))
    if not chosen:
        print("BUILD host= state=none-eligible max_queue=%d tried=%s" % (maxq, ",".join(hosts)))
        return 75
    rargs = ["start", "--class", "build", "--priority", str(prio)]
    if tmo is not None:
        rargs += ["--timeout", tmo]
    rargs += ["--"] + cmd
    rc, out, err = run_on(chosen, rargs, 120, cwd)
    jid = ""
    for l in out.splitlines():
        if l.startswith("JOB "):
            jid = l.split()[1]
    rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "host": chosen, "job": jid, "start_exit": rc,
           "queues": seen, "max_queue": maxq, "cmd": secrets.redact_argv(cmd), "artefacts": arts, "build": build_id or jid}
    os.makedirs(cfg.home(), exist_ok=True)
    with open(os.path.join(cfg.home(), "builds.jsonl"), "a") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")
    print("BUILD host=%s job=%s queue=%s/%d start_exit=%d" % (chosen, jid, seen[-1]["queue"], maxq, rc))
    if rc != 0 or not jid:
        sys.stderr.write(err)
        return rc or 6
    if not wait:
        return 0
    rc, out, err = run_on(chosen, ["wait", "--job", jid], None)
    sys.stdout.write(out)
    if rc != 0 or not arts:
        return rc
    return fetch_artefacts(chosen, cwd, arts, dest, build_id or jid, jid)


def verify_main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        sys.stdout.write("labfarm verify MANIFEST [--root DIR]: re-hash every file; exit 0 match, 78 refuse, 3 unreadable\n")
        return 0 if argv else 2
    mf, root = argv[0], None
    if len(argv) >= 3 and argv[1] == "--root":
        root = argv[2]
    try:
        m = mpk_manifest.load(mf)
    except (OSError, ValueError) as e:
        print("VERIFY verdict=REFUSED reason=%s" % e)
        return 3
    root = root or os.path.dirname(os.path.abspath(mf))
    bad = mpk_manifest.verify(m, root)
    for b in bad:
        print("labfarm verify: " + b, file=sys.stderr)
    print("VERIFY verdict=%s build=%s host=%s files=%d problems=%d root=%s" % ("MATCH" if not bad else "REFUSED", m.get("build"), m.get("host"), len(m["files"]), len(bad), root))
    return 0 if not bad else 78
