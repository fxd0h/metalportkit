"""labfarm: branch-head CI with artefact rotation, coordination files (claims, batch queue, next tasks), idle detection."""
import fnmatch, os, shlex, shutil, subprocess, sys, time
import mpk_compat  # old variable names for user commands, ARCHITECTURE.md 3.2
import labfarm_cfg as cfg
from labfarm_core import *


# ------------------------------------------------------------------ CI
def free_gb(path):
    f = os.environ.get("MPK_LABFARM_TEST_DISK_GB")
    return float(f) if f else shutil.disk_usage(path).free / 2 ** 30


def ci_conf():
    c = dict(cfg.table("ci"))
    for k in ("repo", "artefacts"):
        if k not in c:
            die("[labfarm.ci] needs %s (see metalportkit.toml.example)" % k)
    c["repo"] = os.path.expanduser(c["repo"])
    c["artefacts"] = os.path.expanduser(c["artefacts"])
    c.setdefault("discard", os.path.join(c["artefacts"], ".discard"))
    c["discard"] = os.path.expanduser(c["discard"])
    c.setdefault("state", os.path.join(cfg.home(), "ci"))
    return c


def git(c, *args):
    r = subprocess.run(["git", "-C", c["repo"]] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    return r.returncode, r.stdout.strip()


def protected_keys(c):
    """Keys that must never be rotated out: first column of the protect file, below its header line. Unreadable or empty = None (move nothing)."""
    p = c.get("protect_file")
    if not p:
        return set()
    try:
        lines = open(os.path.expanduser(p)).read().splitlines()
        if not lines:               # not even its header: cut short while it was written
            return None
        return {l.split("\t")[0].split()[0] for l in lines[1:] if l.split("\t")[0].strip()}
    except IOError:
        return None


def ci_rotate(c, dry=False):
    """Newest `keep` keys and the protected keys stay; the rest is MOVED to the discard dir (mtime reset);
    discard entries older than discard_days are deleted (only direct children of the discard dir, by explicit name);
    below rotate_floor_gb the oldest discard entries go first. The artefact dir is never touched by name patterns."""
    A, D = c["artefacts"], c["discard"]
    os.makedirs(A, exist_ok=True)
    os.makedirs(D, exist_ok=True)
    prot = protected_keys(c)
    if prot is None:
        print("rotate: protect_file unreadable, nothing moved")
        return 0
    keys = sorted((e for e in os.listdir(A) if not e.startswith(".") and os.path.isdir(os.path.join(A, e))),
                  key=lambda e: -os.path.getmtime(os.path.join(A, e)))
    keep = set(keys[:int(c.get("keep", 3))]) | prot
    moved = 0
    for k in keys:
        if k in keep:
            continue
        print("rotate: %s %s -> discard" % ("would move" if dry else "move", k))
        if not dry:
            dst = os.path.join(D, k)
            if os.path.exists(dst):
                dst += ".%d" % now()
            os.rename(os.path.join(A, k), dst)
            os.utime(dst, None)
        moved += 1
    old = sorted((e for e in os.listdir(D) if os.path.isdir(os.path.join(D, e))), key=lambda e: os.path.getmtime(os.path.join(D, e)))
    limit = float(c.get("discard_days", 2)) * 86400
    for e in list(old):
        if time.time() - os.path.getmtime(os.path.join(D, e)) > limit:
            print("rotate: %s discard %s (older than %sd)" % ("would delete" if dry else "delete", e, c.get("discard_days", 2)))
            if not dry:
                shutil.rmtree(os.path.join(D, e))
            old.remove(e)
    for e in old:  # space pressure: oldest first
        if free_gb(A) >= float(c.get("rotate_floor_gb", 25)):
            break
        print("rotate: free below rotate_floor_gb, %s discard %s" % ("would delete" if dry else "delete", e))
        if not dry:
            shutil.rmtree(os.path.join(D, e))
    return 0


HCI = ["time", "sha", "ref", "key", "status", "seconds", "note"]


def ci_once(c):
    st = c["state"]
    os.makedirs(st, exist_ok=True)
    log = os.path.join(st, "ci.tsv")
    with dirlock(os.path.join(st, "run")):
        git(c, "fetch", "-q", c.get("remote", "origin"), "+refs/heads/*:refs/remotes/%s/*" % c.get("remote", "origin"))
        pats = c.get("branches", ["main"])
        rc, out = git(c, "for-each-ref", "--format=%(refname:short) %(objectname) %(committerdate:unix)", "refs/remotes/%s" % c.get("remote", "origin"))
        heads = []
        for l in out.splitlines():
            ref, sha, ts = l.split()
            short = ref.split("/", 1)[1] if "/" in ref else ref
            if any(fnmatch.fnmatch(short, p) for p in pats):
                heads.append((int(ts), short, sha))
        done = {r["sha"] for r in read_tsv(log, HCI) if r["status"] in ("ok", "fail", "skipped-disk")} if os.path.exists(log) else set()
        todo = sorted((h for h in heads if h[2] not in done), reverse=True)[:int(c.get("max_per_pass", 1))]  # newest commit first
        ci_rotate(c)
        for ts, ref, sha in todo:
            t0 = now()
            env = dict(os.environ, MPK_LABFARM_SHA=sha, MPK_LABFARM_REF=ref)
            key = sha[:12]
            rc, _ = git(c, "checkout", "-q", "--detach", sha)
            if rc or git(c, "rev-parse", "HEAD")[1] != sha:         # a changed tree refuses it: the old commit would be built under the new name
                append_tsv(log, HCI, magic="labfarm.ci-log", row=dict(time=stamp(), sha=sha, ref=ref, key=key, status="fail", seconds=0,
                                          note="git checkout failed (%d): nothing was built" % rc))
                print("ci: %s NOT built: git checkout failed (are there changes in %s?)" % (sha[:8], c["repo"]))
                continue
            if c.get("key_cmd"):
                r = subprocess.run(["sh", "-c", c["key_cmd"]], cwd=c["repo"], env=mpk_compat.with_legacy_aliases(env), stdout=subprocess.PIPE, universal_newlines=True)
                key = r.stdout.strip().split("\n")[0] if r.returncode == 0 and r.stdout.strip() else key
            art = os.path.join(c["artefacts"], key)
            if free_gb(c["artefacts"]) < float(c.get("fail_floor_gb", 20)):
                append_tsv(log, HCI, magic="labfarm.ci-log", row=dict(time=stamp(), sha=sha, ref=ref, key=key, status="skipped-disk", seconds=0,
                                          note="free %.0fGB < fail_floor_gb" % free_gb(c["artefacts"])))
                print("ci: %s skipped, disk below the floor" % sha[:8])
                continue
            if os.path.exists(os.path.join(art, ".ok")):
                append_tsv(log, HCI, magic="labfarm.ci-log", row=dict(time=stamp(), sha=sha, ref=ref, key=key, status="ok", seconds=0, note="artefact for this key already present"))
                continue
            os.makedirs(art, exist_ok=True)
            env["MPK_LABFARM_KEY"], env["MPK_LABFARM_ARTEFACT_DIR"] = key, art
            print("ci: building %s (%s) key=%s" % (sha[:8], ref, key), flush=True)
            rc = subprocess.run(["sh", "-c", c["build_cmd"]], cwd=c["repo"], env=mpk_compat.with_legacy_aliases(env)).returncode
            if rc == 0:
                open(os.path.join(art, ".ok"), "w").write("%s %s\n" % (sha, stamp()))
            append_tsv(log, HCI, magic="labfarm.ci-log", row=dict(time=stamp(), sha=sha, ref=ref, key=key, status="ok" if rc == 0 else "fail",
                                      seconds=now() - t0, note="" if rc == 0 else "build_cmd rc=%d" % rc))
        ci_rotate(c)
        return len(todo)


def cmd_ci(a):
    c = ci_conf()
    if a.action == "rotate":
        return ci_rotate(c, a.dry)
    if a.action == "status":
        for r in read_tsv(os.path.join(c["state"], "ci.tsv"), HCI)[-a.n:]:
            print("\t".join(r[h] for h in HCI))
        return 0
    if a.action == "once":
        ci_once(c)
        return 0
    while True:
        ci_once(c)
        time.sleep(int(c.get("interval", 120)))


# ------------------------------------------------------------------ claims
HC = ["id", "started", "role", "resource", "expires", "mode", "state", "note"]


def claims_path():
    return cfg.path("coord", "claims", os.path.join(cfg.home(), "claims.tsv"))


def active(r, t=None):
    return r["state"] == "active" and (not r["expires"] or int(r["expires"]) > (t or now()))


def cmd_claims(a):
    p = claims_path()
    with dirlock(p):
        rows = read_tsv(p, HC)
        t = now()
        if a.action == "list":
            for r in rows:
                if a.all or active(r, t):
                    if a.json:
                        print(json.dumps(dict(r, format="labfarm.claim", version=1, active=active(r, t))))
                        continue
                    e = ("in %dm" % ((int(r["expires"]) - t) // 60)) if r["expires"] and active(r, t) else r["state"]
                    print("%-14s %-10s %-24s %-8s %-9s %s" % (r["id"], r["role"], r["resource"], r["mode"], e, r["note"]))
            return 0
        if a.action == "who":
            h = [r for r in rows if r["resource"] == a.resource and active(r, t)]
            for r in h:
                print("%s\t%s\t%s" % (r["role"], r["mode"], r["note"]))
            return 0 if h else 1
        if a.action == "take":
            for r in rows:
                if r["resource"] == a.resource and active(r, t) and r["role"] != a.role and (r["mode"] == "exclusive" or not a.shared):
                    print("claim refused: %s holds %s (%s)" % (r["role"], a.resource, r["note"]), file=sys.stderr)
                    return 1
            ttl = parse_dur(a.for_) if a.for_ else int(cfg.get("coord", "default_ttl", 21600))
            cid = "c%d-%d" % (t, os.getpid())
            rows = [r for r in rows if not (r["role"] == a.role and r["resource"] == a.resource and active(r, t))]  # renew
            rows.append(dict(id=cid, started=t, role=a.role, resource=a.resource, expires=t + ttl, mode="shared" if a.shared else "exclusive", state="active", note=a.note or ""))
            write_tsv(p, HC, rows, "labfarm.claims")
            print(cid)
            return 0
        if a.action == "release":
            n = 0
            for r in rows:
                if active(r, t) and (r["id"] == a.target or (a.role and r["role"] == a.role and (not a.resource or r["resource"] == a.resource))):
                    r["state"] = "released"
                    n += 1
            write_tsv(p, HC, rows, "labfarm.claims")
            print("released %d" % n)
            return 0 if n else 1
        if a.action == "gc":  # marks expired rows; with --archive moves rows that are no longer active to claims.archive.tsv
            for r in rows:
                if r["state"] == "active" and not active(r, t):
                    r["state"] = "expired"
            if a.archive:
                for r in [r for r in rows if r["state"] != "active"]:
                    append_tsv(p + ".archive", HC, r, "labfarm.claims")
                rows = [r for r in rows if r["state"] == "active"]
            write_tsv(p, HC, rows, "labfarm.claims")
            return 0


# ------------------------------------------------------------------ batch queue (arms to run on the next build)
HB = ["label", "ref", "switches", "read", "status", "train", "added"]


def batch_path():
    return cfg.path("coord", "batch", os.path.join(cfg.home(), "batch-next.tsv"))


def cmd_batch(a):
    p = batch_path()
    with dirlock(p):
        rows = read_tsv(p, HB)
        if a.action == "add":
            if any(r["label"] == a.label and r["status"] in ("queued", "sealed") for r in rows):
                die("label %s is already queued" % a.label, 1)
            rows.append(dict(label=a.label, ref=a.ref or "", switches=a.switches or "", read=a.read or "", status="queued", train="", added=stamp()))
            write_tsv(p, HB, rows, "labfarm.batch")
            return 0
        if a.action == "list":
            for r in rows:
                if a.all or r["status"] in ("queued", "sealed"):
                    print("%-8s %-14s %-12s %s | %s" % (r["status"], r["label"], r["train"] or "-", r["ref"], r["switches"]))
            return 0
        if a.action == "seal":
            # One batch per train: sealing takes every queued arm into train T; a second seal for T is refused.
            if any(r["train"] == a.train and r["status"] in ("sealed", "done") for r in rows) and not a.force:
                print("train %s already has a sealed batch (rule: one batch per train); use --force to add to it" % a.train, file=sys.stderr)
                return 1
            q = [r for r in rows if r["status"] == "queued"]
            if not q:
                print("nothing queued", file=sys.stderr)
                return 1
            for r in q:
                r["status"], r["train"] = "sealed", a.train
            write_tsv(p, HB, rows, "labfarm.batch")
            for r in q:
                print("%s\t%s\t%s" % (r["label"], r["ref"], r["switches"]))
            return 0
        if a.action in ("done", "drop"):
            n = 0
            for r in rows:
                if r["label"] == a.label and r["status"] in ("queued", "sealed"):
                    r["status"] = "done" if a.action == "done" else "dropped"
                    n += 1
            write_tsv(p, HB, rows, "labfarm.batch")
            return 0 if n else 1
        if a.action == "switches":  # space-separated switches of the sealed arm: feed it to the runner
            for r in rows:
                if r["label"] == a.label:
                    print(r["switches"])
                    return 0
            return 1


# ------------------------------------------------------------------ pending jobs: runkit already has this; delegate
def cmd_pending(a):
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (shutil.which("runkit-pending"), os.path.join(here, "..", "..", "runkit", "bin", "runkit-pending")):
        if cand and os.path.exists(cand):
            env = dict(os.environ)
            env.setdefault("MPK_RUNKIT_PENDING_REGISTRY", cfg.path("coord", "pending", os.path.join(cfg.home(), "pending-jobs.tsv")))
            return subprocess.run([cand] + a.args, env=env).returncode
    die("runkit-pending not found; labfarm does not duplicate it (install metalportkit/tools/runkit)")


# ------------------------------------------------------------------ idle detection and next-task hook
HT = ["for", "command", "status", "added"]


def cmd_idle(a):
    ms = [m for m in all_machines() if not m.g("idle_exempt", False)]
    ip = state_file("idle.tsv")
    tp = a.tasks or cfg.path("coord", "tasks", os.path.join(cfg.home(), "next-tasks.tsv"))
    hook = a.hook or cfg.get("idle", "hook", "")
    min_s = parse_dur(a.min_idle if a.min_idle is not None else cfg.get("idle", "min_seconds", 60))
    max_load = float(cfg.get("idle", "max_load_per_core", 0.25))

    def cycle():
        t = now()
        rows = {r["machine"]: r for r in read_tsv(ip, ["machine", "since", "fired"])}
        cl = [r for r in read_tsv(claims_path(), HC) if active(r, t)]
        for m in ms:
            p = probe(m)
            claimed = any(r["resource"] == m.name or r["resource"].startswith(m.name + ":") or r["resource"].startswith(m.name + "/") for r in cl)
            is_idle = bool(p) and p["load"] / max(1, p["cores"]) <= max_load and p["busyslots"] == 0 and not p["timing"] and not claimed
            if not is_idle:
                rows.pop(m.name, None)
                continue
            r = rows.setdefault(m.name, dict(machine=m.name, since=t, fired=0))
            if t - int(r["since"]) >= min_s and str(r["fired"]) != "1":
                r["fired"] = 1
                task = take_task(tp, m)
                print("IDLE %s idle %ds next=%s" % (m.name, t - int(r["since"]), task or "-"), flush=True)
                if hook:
                    env = dict(os.environ, MPK_LABFARM_IDLE_HOST=m.name, MPK_LABFARM_IDLE_ROLES=",".join(m.g("roles", [])), MPK_LABFARM_NEXT_TASK=task or "")
                    subprocess.run(["sh", "-c", hook], env=mpk_compat.with_legacy_aliases(env))
        write_tsv(ip, ["machine", "since", "fired"], list(rows.values()), "labfarm.idle")

    if a.watch:
        while True:
            cycle()
            time.sleep(int(cfg.get("idle", "poll", 30)))
    cycle()
    return 0


def take_task(tp, m):
    """First queued line of the tasks file for this machine ('for' = machine name, 'role:<r>' or '*'); marked handed."""
    with dirlock(tp):
        rows = read_tsv(tp, HT)
        for r in rows:
            f = r["for"]
            if r["status"] == "queued" and (f in ("*", m.name) or (f.startswith("role:") and f[5:] in m.g("roles", []))):
                r["status"] = "handed:" + m.name
                write_tsv(tp, HT, rows, "labfarm.tasks")
                return r["command"]
    return ""


def cmd_tasks(a):
    tp = cfg.path("coord", "tasks", os.path.join(cfg.home(), "next-tasks.tsv"))
    with dirlock(tp):
        rows = read_tsv(tp, HT)
        if a.action == "add":
            rows.append(dict(**{"for": a.target, "command": a.command, "status": "queued", "added": stamp()}))
            write_tsv(tp, HT, rows, "labfarm.tasks")
        else:
            for r in rows:
                print("%-10s %-24s %s" % (r["status"], r["for"], r["command"]))
    return 0
