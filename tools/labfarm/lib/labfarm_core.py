"""labfarm core: transports, machine inventory, probes, remote run, TSV helpers. No dependencies beyond the standard library."""
import json, os, re, shlex, subprocess, sys, time, shutil
import labfarm_cfg as cfg
from labfarm_cfg import exit_codes as xc


def die(msg, code=xc.USAGE):
    sys.stderr.write("labfarm: %s\n" % msg)
    sys.exit(code)


def now():
    return int(time.time())


def stamp(t=None):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t or now()))


def parse_dur(s):
    """'90' -> 90 s, '40m', '2h', '1d'."""
    m = re.match(r"^(\d+)([smhd]?)$", str(s))
    if not m:
        die("bad duration %r" % s)
    return int(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


# ------------------------------------------------------------------ TSV with a directory lock
class dirlock(object):
    def __init__(self, p, wait=15):
        self.p, self.wait = p + ".lk", wait

    def __enter__(self):
        t0 = time.time()
        while True:
            try:
                os.mkdir(self.p)
                return self
            except OSError:
                try:
                    if time.time() - os.path.getmtime(self.p) > 60:  # stale: holder died
                        os.rmdir(self.p)
                        continue
                except OSError:
                    pass
                if time.time() - t0 > self.wait:
                    die("could not lock %s" % self.p, xc.BUSY)
                time.sleep(0.05)

    def __exit__(self, *a):
        try:
            os.rmdir(self.p)
        except OSError:
            pass


def read_tsv(path, hdr):
    try:
        lines = [l for l in open(path).read().splitlines() if not l.startswith("#")]
    except IOError:
        return []
    n = len(hdr)
    return [dict(zip(hdr, (l.split("\t") + [""] * n)[:n])) for l in lines[1:] if l.strip()]


def write_tsv(path, hdr, rows, magic="labfarm.table"):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = "%s.new.%d" % (path, os.getpid())
    with open(tmp, "w") as f:
        f.write("# %s 1\n" % magic + "\t".join(hdr) + "\n")
        for r in rows:
            f.write("\t".join(str(r.get(h, "")).replace("\t", " ").replace("\n", " ") for h in hdr) + "\n")
    os.replace(tmp, path)


def append_tsv(path, hdr, row, magic="labfarm.table"):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a") as f:
        if new:
            f.write("# %s 1\n" % magic + "\t".join(hdr) + "\n")
        f.write("\t".join(str(row.get(h, "")).replace("\t", " ").replace("\n", " ") for h in hdr) + "\n")


def state_file(name):
    return os.path.join(cfg.home(), name)


# ------------------------------------------------------------------ machines
class Machine(object):
    def __init__(self, name, d):
        self.name, self.d = name, d

    def g(self, k, default=None):
        return self.d.get(k, default)

    @property
    def transport(self):
        return self.g("transport", "ssh" if self.g("host") else "local")

    @property
    def root(self):
        return os.path.expanduser(self.g("root", "~/labfarm-work")) if self.transport == "local" else self.g("root", "~/labfarm-work")

    @property
    def state(self):
        return self.root.rstrip("/") + "/.labfarm"

    @property
    def rk(self):
        """Command prefix that runs a runkit tool on this machine (config `runkit_bin` = path of runkit-timing)."""
        e = "MPK_RUNKIT_TIMING_DIR=%s " % shlex.quote(self.g("timing_dir")) if self.g("timing_dir") else ""
        return e + shlex.quote(os.path.expanduser(self.g("runkit_bin", "runkit-timing")) if self.transport == "local" else self.g("runkit_bin", "runkit-timing"))

    def allows(self, kind):
        deny = self.g("deny", [])
        allow = self.g("allow", ["*"])
        return kind not in deny and ("*" in allow or kind in allow)

    def ssh_cmd(self):
        b = cfg.get("", "ssh_bin", "ssh")
        return shlex.split(b) + list(self.g("ssh_opts", ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]))

    def argv(self, script):
        if self.transport == "local":
            return ["sh", "-c", script]
        return self.ssh_cmd() + [self.g("host"), script]

    def exec(self, script, capture=True, timeout=None):
        try:
            return subprocess.run(self.argv(script), stdout=subprocess.PIPE if capture else None,
                                  stderr=subprocess.PIPE if capture else None, universal_newlines=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess([], 255, "", "timeout")

    def rsync_dest(self, path):
        return path if self.transport == "local" else "%s:%s" % (self.g("host"), path)


def all_machines():
    ms = cfg.machines()
    if not ms:
        die("no [labfarm.machines.*] in the config (see metalportkit.toml.example); config=%s" % cfg.config_path())
    return [Machine(n, d) for n, d in ms.items()]


def machine(name):
    for m in all_machines():
        if m.name == name:
            return m
    die("unknown machine %r (known: %s)" % (name, ", ".join(m.name for m in all_machines())))


# A slot belongs to the wrapper that took it and to the job below it: a wrapper that was killed leaves the job running, and the slot with it.
TAKEN = r'''
alive() { [ -s "$1" ] && { kill -0 "$(cat "$1")" 2>/dev/null || kill -0 -- "-$(cat "$1")" 2>/dev/null; }; }
works() { alive "$1/runner" || alive "$1/job"; }
taken() { alive "$1/pid" || works "$1"; }
'''

PROBE = r'''
R=%(root)s; [ -d "$R" ] || R=$(dirname "$R"); [ -d "$R" ] || R=/
os=$(uname -s)
if [ -n "$MPK_LABFARM_TEST_FREEPCT" ]; then f=$MPK_LABFARM_TEST_FREEPCT
elif [ "$os" = Darwin ]; then f=$(memory_pressure 2>/dev/null | awk -F': ' '/free percentage/{gsub("%%","",$2);print $2+0}'); cores=$(sysctl -n hw.ncpu); load=$(sysctl -n vm.loadavg | awk '{print $2}')
else f=$(awk '/MemAvailable/{a=$2}/MemTotal/{t=$2}END{printf "%%d",100*a/t}' /proc/meminfo); fi
if [ "$os" = Darwin ]; then cores=$(sysctl -n hw.ncpu); load=$(sysctl -n vm.loadavg | awk '{print $2}'); else cores=$(nproc); load=$(cut -d' ' -f1 /proc/loadavg); fi
disk=$(df -Pk "$R" | awk 'NR==2{printf "%%d",$4/1048576}')
[ -n "$MPK_LABFARM_TEST_DISK_GB" ] && disk=$MPK_LABFARM_TEST_DISK_GB
[ -n "$MPK_LABFARM_TEST_LOAD" ] && load=$MPK_LABFARM_TEST_LOAD
S=%(state)s; slots=0; ''' + TAKEN + r'''for d in "$S"/locks/slot[0-9]*; do case $d in *.stale.*) continue;; esac; taken "$d" && slots=$((slots+1)); done
tl=0; %(rk)s status --quiet >/dev/null 2>&1; [ $? -eq 1 ] && tl=1
echo "freepct=${f:-0} cores=${cores:-1} load=${load:-0} diskgb=${disk:-0} busyslots=$slots timing=$tl"
'''


def probe(m):
    r = m.exec(PROBE % {"root": shlex.quote(m.root), "state": shlex.quote(m.state), "rk": m.rk}, timeout=20)
    if r.returncode != 0:
        return None
    try:
        return {k: float(v) for k, v in (kv.split("=") for kv in r.stdout.split())}
    except ValueError:
        return None


def jobs_for(m, freepct):
    """Job count from free memory: tiers [[min_free_pct, jobs], ...], highest first; capped by max_jobs and by cores."""
    tiers = sorted(m.g("jobs_by_free_mem", [[0, int(m.g("max_jobs", 4))]]), key=lambda t: -t[0])
    n = tiers[-1][1]
    for pct, j in tiers:
        if freepct >= pct:
            n = j
            break
    n = min(n, int(m.g("max_jobs", n)))
    return max(1, n)


def cmd_hosts(a):
    if a.json:
        for m in all_machines():
            print(json.dumps(dict(format="labfarm.host", version=1, name=m.name, transport=m.transport, roles=m.g("roles", []),
                                  allow=m.g("allow", ["*"]), deny=m.g("deny", []), cores=m.g("cores"), ram_gb=m.g("ram_gb"))))
        return 0
    for m in all_machines():
        print("%-10s %-6s %-22s roles=%s allow=%s cores=%s ram=%sGB gpu=%s floor=%sGB" % (
            m.name, m.transport, m.g("host", "-"), ",".join(m.g("roles", [])), ",".join(m.g("allow", ["*"])),
            m.g("cores", "?"), m.g("ram_gb", "?"), m.g("gpu", "-"), m.g("disk_floor_gb", "-")))


def cmd_status(a):
    down = flagged = n = 0
    for m in all_machines():
        n += 1
        p = probe(m)
        if not p:
            down += 1
            print(json.dumps(dict(format="labfarm.status", version=1, name=m.name, up=False)) if a.json else "%-10s DOWN" % m.name)
            continue
        floor = float(m.g("disk_floor_gb", 0))
        flags = []
        if p["diskgb"] < floor:
            flags.append("BELOW-DISK-FLOOR(%g)" % floor)
        if p["timing"]:
            flags.append("TIMING-RUN")
        flagged += 1 if flags else 0
        if a.json:
            print(json.dumps(dict(format="labfarm.status", version=1, name=m.name, up=True, free_mem_pct=p["freepct"], load=p["load"],
                                  cores=p["cores"], disk_gb=p["diskgb"], busy_slots=p["busyslots"], timing=bool(p["timing"]), flags=flags)))
        else:
            print("%-10s up free_mem=%d%% load=%.2f/%d disk=%dGB jobs_would_be=%d slots_busy=%d/%d %s" % (
                m.name, p["freepct"], p["load"], p["cores"], p["diskgb"], jobs_for(m, p["freepct"]), p["busyslots"],
                int(m.g("slots", 1)), " ".join(flags)))
    verdict = "DOWN" if down else ("FLAGGED" if flagged else "OK")
    print("LABFARM verdict=%s machines=%d down=%d flagged=%d" % (verdict, n, down, flagged))
    return xc.NEGATIVE if (down and a.strict) else 0


def cmd_pause(a):
    """Pause or resume a timing run's neighbours on other machines: runs `runkit-timing pause|resume` on each target."""
    names = a.machines or [m.name for m in all_machines()]
    bad = 0
    for n in names:
        m = machine(n)
        if m.g("pausable", True) is False and not a.force:
            print("%s: pausable=false, skipped" % m.name)
            continue
        r = m.exec("%s %s" % (m.rk, a.c))
        out = (r.stdout or "").strip()
        print("%s: %s %s" % (m.name, a.c, "ok" if r.returncode == 0 else "FAILED rc=%d %s" % (r.returncode, (r.stderr or "").strip()[:80])))
        if out:
            print("  " + out.replace("\n", "\n  "))
        bad += r.returncode != 0
    return xc.ENVIRONMENT if bad else 0


def cmd_runkit(a):
    """`runkit ARGS` on a configured machine: its queue, one job, a new job. Only `runkit` runs; ssh is never open to a free command."""
    m = machine(a.host)
    if not a.cmd:
        die("usage: labfarm runkit HOST -- ARGS of runkit (quiet, plan, queue, job, start, running ...)")
    if a.cmd[0] not in ("quiet", "plan", "queue", "job", "jobs", "start", "running"):
        die("labfarm runkit: %r is not one of quiet plan queue job jobs start running" % a.cmd[0], xc.REFUSED)
    if a.cmd[0] == "start" and not (m.allows(a.kind) and "*" in m.g("allow", ["*"]) or a.kind in m.g("allow", []) and m.allows(a.kind)):
        die("machine %s does not allow kind %r (allow=%s deny=%s)" % (m.name, a.kind, m.g("allow", ["*"]), m.g("deny", [])), xc.REFUSED)
    rk = os.path.join(os.path.dirname(m.g("runkit_bin", "runkit-timing")), "runkit")
    if m.transport == "local":
        rk = os.path.expanduser(rk)
    env = "".join("%s=%s " % (k, shlex.quote(str(v))) for k, v in sorted(m.g("runkit_env", {}).items()))
    cwd = "cd %s && " % shlex.quote(a.cwd) if a.cwd else ""
    r = m.exec(cwd + env + (rk if rk.startswith("~") else shlex.quote(rk)) + " " + " ".join(shlex.quote(x) for x in a.cmd), timeout=a.timeout)
    sys.stdout.write(r.stdout or "")
    if r.returncode == 255 and m.transport != "local":
        die("machine %s did not answer: %s" % (m.name, (r.stderr or "").strip()[-200:]), xc.ENVIRONMENT)
    if r.returncode == 127:
        die("runkit is not installed on %s, or [labfarm.machines.%s] runkit_bin is wrong: %s" % (m.name, m.name, (r.stderr or "").strip()[-200:]), xc.ENVIRONMENT)
    sys.stderr.write(r.stderr or "")
    return r.returncode


def cmd_can(a):
    m = machine(a.host)
    ok = m.allows(a.kind)
    print("%s %s %s" % (a.host, a.kind, "yes" if ok else "no"))
    return 0 if ok else xc.NEGATIVE


def cmd_pick(a):
    for m in all_machines():
        if not m.allows(a.kind) or (a.role and a.role not in m.g("roles", [])):
            continue
        p = probe(m)
        if not p or p["diskgb"] < float(m.g("disk_floor_gb", 0)):
            continue
        if a.kind != "timing" and p["timing"]:
            continue
        if p["busyslots"] >= int(m.g("slots", 1)):
            continue
        print(m.name)
        return 0
    return 1


# ------------------------------------------------------------------ remote run
RUN = TAKEN + r'''
S=%(state)s; mkdir -p "$S/locks"; S=$(cd "$S" && pwd)
w=0
got=
while [ -z "$got" ]; do
  i=0
  while [ "$i" -lt %(slots)d ]; do
    L=$S/locks/slot$i
    if mkdir "$L" 2>/dev/null; then echo $$ > "$L/pid"; got=$L; break; fi
    if [ -s "$L/pid" ] && ! taken "$L"; then mv "$L" "$L.stale.$$" 2>/dev/null && { rm -f "$L.stale.$$/pid" "$L.stale.$$/runner" "$L.stale.$$/job"; rmdir "$L.stale.$$"; }; fi
    i=$((i+1))
  done
  [ -n "$got" ] && break
  [ "$w" -eq 0 ] && echo "labfarm: all %(slots)d slot(s) on %(name)s busy; waiting" >&2
  [ "$w" -ge %(wait)d ] && { echo "labfarm: gave up waiting for a slot" >&2; exit 75; }
  sleep %(poll)d; w=$((w+%(poll)d))
done
pid=
cleanup() { rm -f "$got/pid" "$got/runner" "$got/job"; rmdir "$got" 2>/dev/null; }
trap 'cleanup' EXIT
# told to end: the job is told too. One that does not listen keeps the slot, the next caller takes it when that job has ended.
trap '[ -n "$pid" ] && { kill -TERM $pid 2>/dev/null; kill -TERM -- -$pid 2>/dev/null; sleep 0.2; works "$got" && trap - EXIT; }; exit 143' HUP INT TERM
%(freeblock)s
cd %(cwd)s || exit 4
export MPK_LABFARM_MACHINE=%(name)s MPK_LABFARM_JOBS=$J
%(jobsenv)s
RKB=%(rkbin)s
if [ -x "$RKB" ] || command -v "$RKB" >/dev/null 2>&1; then
  # runkit-timing waits while a timing run holds the machine (exit 75) and registers the job's process group for pausing
  %(rk)s job --wait %(wait)d --poll %(poll)d %(nopause)s -- nice -n %(nice)d sh -c 'echo $$ > "$0/job"; exec sh -c "$1"' "$got" %(cmd)s &
else
  echo "labfarm: runkit-timing not found on %(name)s: this job cannot wait for or be paused by a timing run" >&2
  perl -e 'setpgrp(0,0); exec @ARGV or die "exec: $!"' nice -n %(nice)d sh -c 'echo $$ > "$0/job"; exec sh -c "$1"' "$got" %(cmd)s &
fi
pid=$!; echo $pid > "$got/runner"
wait $pid; rc=$?
exit $rc
'''


def cmd_run(a):
    m = machine(a.host)
    if not a.cmd:
        die("usage: labfarm run HOST [--src DIR] -- COMMAND ...")
    if not m.allows(a.kind):
        die("machine %s does not allow kind %r (allow=%s deny=%s)" % (m.name, a.kind, m.g("allow", ["*"]), m.g("deny", [])), xc.REFUSED)
    p = probe(m)
    if not p:
        die("machine %s is not reachable" % m.name, xc.ENVIRONMENT)
    floor = float(m.g("disk_floor_gb", 0))
    if p["diskgb"] < floor:
        die("machine %s is below its disk floor (%dGB free < %gGB)" % (m.name, p["diskgb"], floor), xc.REFUSED)
    cwd = m.root
    if a.src:
        src = os.path.abspath(a.src)
        if not os.path.isdir(src):
            die("--src %s is not a directory" % src)
        cwd = "%s/src/%s" % (m.root.rstrip("/"), a.name or os.path.basename(src))
        m.exec("mkdir -p %s" % shlex.quote(cwd))
        ex = []
        for pat in cfg.table("sync").get("exclude", [".git/", "target/", "*.o"]):
            ex += ["--exclude", pat]
        # Changed files get a fresh mtime (no -t): a build tool then always sees them as changed.
        cmd = ["rsync", "-rl", "--checksum"] + (["--delete"] if cfg.table("sync").get("delete", True) else []) + ex
        if m.transport == "ssh":
            cmd += ["-e", " ".join(shlex.quote(x) for x in m.ssh_cmd())]
        cmd += [src + "/", m.rsync_dest(cwd) + "/"]
        r = subprocess.run(cmd)
        if r.returncode:
            die("rsync failed (%d)" % r.returncode, xc.ENVIRONMENT)
        sys.stderr.write("labfarm: synced %s -> %s:%s\n" % (src, m.name, cwd))
    jobs_env = "".join("export %s=$J; " % v for v in m.g("jobs_env", []))
    freeblock = "J=%d" % jobs_for(m, p["freepct"])
    if a.jobs:
        freeblock = "J=%d" % a.jobs
    sys.stderr.write("labfarm: %s free_mem=%d%% -> %s jobs\n" % (m.name, p["freepct"], freeblock[2:]))
    script = RUN % dict(state=shlex.quote(m.state), name=shlex.quote(m.name), wait=a.wait, poll=a.poll,
                        slots=int(m.g("slots", 1)), freeblock=freeblock, cwd=shlex.quote(cwd), jobsenv=jobs_env,
                        nice=int(m.g("nice", 10)), cmd=shlex.quote(" ".join(shlex.quote(c) for c in a.cmd)),
                        rk=m.rk, rkbin=shlex.quote(m.g("runkit_bin", "runkit-timing")), nopause="" if m.g("pausable", True) else "--no-pause")
    r = subprocess.run(m.argv(script))
    if r.returncode == 0 and a.pull:
        for spec in a.pull:
            rel, _, dst = spec.partition(":")
            dst = dst or "."
            os.makedirs(dst, exist_ok=True)
            c = ["rsync", "-a"]
            if m.transport == "ssh":
                c += ["-e", " ".join(shlex.quote(x) for x in m.ssh_cmd())]
            c += [m.rsync_dest(cwd.rstrip("/") + "/" + rel), dst + "/"]
            if subprocess.run(c).returncode:
                die("pull of %s failed" % rel, xc.ENVIRONMENT)
    return r.returncode
