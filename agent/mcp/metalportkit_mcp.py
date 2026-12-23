#!/usr/bin/env python3
"""metalportkit MCP server: a small stdio server (JSON-RPC 2.0, newline-delimited) with read-mostly tools.

No dependencies beyond the Python 3 standard library. Tools:
  revfacts.query, revfacts.add            findings (positive and negative) through the `revfacts` CLI
  framediff.summary                       compare two framediff run directories through the `framediff` CLI
  runkit.pending, runkit.status, runkit.is_quiet, runkit.gate
  runkit.queue_heavy                      the one action; dry run unless dry_run=false AND MPK_ALLOW_QUEUE=1
  farm.machines, farm.claims
  ringtrace.summary, ringtrace.query      counts per id; typed events (ringtrace::event! / pj_record!) filtered and grouped by field

Environment:
  MPK_ROOT         metalportkit checkout (default: two levels above this file's directory)
  MPK_TOOLS_DIR    directory holding runkit-*, labfarm and ringtrace-read.py (default: $MPK_ROOT/tools/*/bin and friends);
                   when set, every tool is looked up there first (used by the tests)
  MPK_AGENT_HOME   state of this server (default ~/.metalportkit-agent): agent.revfacts.sqlite (a revfacts store), queue-logs/
  MPK_ALLOW_QUEUE  1 to let runkit.queue_heavy start a job
Nothing here names a project; project-specific names live in the config files of the tools it calls.
"""
import json, os, re, shlex, subprocess, sys, time

SERVER = {"name": "metalportkit", "version": "0.1.0"}
PROTOCOL = "2024-11-05"
MAX_OUT = 20000
DENY_ARGV0 = {"rm", "rmdir", "unlink", "shred", "srm"}


def root():
    return os.environ.get("MPK_ROOT") or os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))


def home():
    h = os.path.expanduser(os.environ.get("MPK_AGENT_HOME", "~/.metalportkit-agent"))
    os.makedirs(h, exist_ok=True)
    return h


def find_tool(name):
    cands = []
    td = os.environ.get("MPK_TOOLS_DIR")
    if td:
        cands.append(os.path.join(td, name))
    r = root()
    for sub in ("tools/runkit/bin", "tools/labfarm/bin", "tools/framediff/bin", "tools/revfacts/bin", "tools/ringtrace", "tools/ringtrace/bin"):
        cands.append(os.path.join(r, sub, name))
    for c in cands:
        if os.path.isfile(c) and os.access(c, os.X_OK) or (os.path.isfile(c) and c.endswith(".py")):
            return c
    return None


def run(argv, timeout=60, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=e)
    except subprocess.TimeoutExpired:
        return {"exit": 124, "output": "timeout after %ds" % timeout}
    except OSError as ex:
        return {"exit": 127, "output": "cannot run %s: %s" % (argv[0], ex)}
    out = (p.stdout or "") + (("\n" + p.stderr) if p.stderr.strip() else "")
    if len(out) > MAX_OUT:
        out = out[:MAX_OUT] + "\n[truncated at %d chars]" % MAX_OUT
    return {"exit": p.returncode, "output": out.strip()}


def tool_run(name, args, **kw):
    t = find_tool(name)
    if not t:
        return {"exit": 127, "output": "tool not found: %s (set MPK_ROOT or MPK_TOOLS_DIR)" % name}
    argv = ([sys.executable, t] if t.endswith(".py") else [t]) + args
    return run(argv, **kw)


# ---- revfacts (the `revfacts` CLI owns the store; this server keeps no schema of its own) --------------------------
def revfacts_db():
    """The agent's own findings store, created through `revfacts init` on first use. Returns its path."""
    path = os.path.join(home(), "agent.revfacts.sqlite")
    if not os.path.exists(path):
        r = tool_run("revfacts", ["init", path, "--name", "agent-kit", "--sha256", "0" * 64])
        if r["exit"] != 0:
            raise ValueError("revfacts init failed: %s" % r["output"])
    return path


def revfacts_json(args):
    r = tool_run("revfacts", ["--db", revfacts_db()] + args)
    if r["exit"] != 0:
        raise ValueError("revfacts failed (exit %d): %s" % (r["exit"], r["output"]))
    for line in reversed(r["output"].splitlines()):
        if line.startswith("{"):
            return json.loads(line)
    raise ValueError("revfacts gave no JSON: %s" % r["output"][:200])


def revfacts_query(a):
    status = a.get("status")
    if status and status not in ("F", "H", "N"):
        raise ValueError("status must be F, H or N")
    res = revfacts_json(["q", "--json"] + ([a["text"].strip()] if (a.get("text") or "").strip() else []))
    out = []
    for r in res["facts"]:
        out.append({"kind": "fact", "id": r["id"], "subject": r["scope"], "claim": r["statement"], "status": r["status"]})
    for r in res["negatives"]:
        out.append({"kind": "negative", "id": r["id"], "subject": r["scope"], "claim": r["searched"], "status": "N", "limit": r.get("coverage", "")})
    if status:
        out = [x for x in out if x["status"] == status]
    out = out[:int(a.get("limit", 20))]
    return {"count": len(out), "facts": out,
            "hint": "status F = read or measured, H = hypothesis, N = searched and not found (scope in subject)"}


def revfacts_add(a):
    for k in ("subject", "claim", "status"):
        if not a.get(k):
            raise ValueError("%s is required" % k)
    if a["status"] not in ("F", "H", "N"):
        raise ValueError("status must be F, H or N")
    if a["status"] == "F" and not a.get("source"):
        raise ValueError("an F fact needs a source (where to look again)")
    call = a.get("source") or "agent note"
    if a["status"] == "N":
        r = revfacts_json(["add", "negative", "--json", a["claim"], "--scope", a["subject"], "--tool", "agent-kit", "--call", call, "--coverage", a.get("note", "")])
        return {"stored": True, **r}
    r = revfacts_json(["add", "fact", "--json", a["claim"], "--scope", a["subject"], "--tool", "agent-kit", "--call", call, "--confidence", a["status"]])
    return {"stored": True, **r}


# ---- framediff (the `framediff` CLI compares; this server only calls it) -------------------------------------------
def framediff_summary(a):
    """Compare two framediff run directories: buffer range digests, and with pictures=true the target signatures."""
    res = {}
    r = tool_run("framediff", ["ranges", a["ref"], a["cand"], "--json"], timeout=120)
    if r["exit"] not in (0, 1):
        raise ValueError("framediff ranges failed (exit %d): %s" % (r["exit"], r["output"]))
    d = json.loads(r["output"].splitlines()[0])
    res["ranges"] = {"compared": d["total"], "different": len(d["differing"]), "only_in_ref": len(d["missing"]), "only_in_cand": len(d["new"]),
                     "differing_sample": d["differing"][:20]}
    if a.get("pictures"):
        r = tool_run("framediff", ["compare", a["ref"], a["cand"], "--json"], timeout=300)
        if r["exit"] not in (0, 1):
            raise ValueError("framediff compare failed (exit %d): %s" % (r["exit"], r["output"]))
        c = json.loads(r["output"].splitlines()[0])
        res["pictures"] = {k: c[k] for k in ("targets", "changed", "missing", "new", "floor")}
        res["pictures"]["changed_sample"] = [x for x in c["rows"] if x["result"] == "changed"][:20]
    return res


# ---- runkit ---------------------------------------------------------------------------------------------------
def rk_home():
    return os.path.expanduser(os.environ.get("MPK_RUNKIT_HOME", "~/.runkit"))


def runkit_pending(a):
    return tool_run("runkit-pending", ["check"])


def lock_free():
    r = tool_run("runkit-heavy-wait", [], timeout=30, env={"MPK_RUNKIT_HEAVY_WAIT_MAX": "0", "MPK_RUNKIT_TOOL_PREFIX": ""})
    return r["exit"] == 0 if r["exit"] != 127 else None, r


def hold_state():
    hf = os.environ.get("MPK_RUNKIT_HEAVY_HOLD_FILE") or os.path.join(rk_home(), "batch-hold")
    try:
        pid = int(open(hf).read().split()[0])
        os.kill(pid, 0)
        return {"file": hf, "held": True, "pid": pid}
    except (OSError, ValueError, IndexError):
        return {"file": hf, "held": False}


def timing_free():
    r = tool_run("labfarm", ["timing", "status"], timeout=30)
    if r["exit"] == 127:
        return None, r
    if r["exit"] == 0 and "free" in r["output"]:
        return True, r
    if r["exit"] == 1 and "held by" in r["output"]:
        return False, r
    return None, r  # the tool could not tell (no config, error): unknown, not held


def queue_report():
    """(reports, error) from `runkit jobs --report --json` on this machine."""
    r = tool_run("runkit", ["jobs", "--report", "--json"])
    if r["exit"] != 0:
        return None, r["output"][:300]
    try:
        return [json.loads(l) for l in r["output"].splitlines() if l.startswith("{")], None
    except ValueError as ex:
        return None, "unreadable report: %s" % ex


def runkit_status(a):
    free, r = lock_free()
    reports, err = queue_report()
    out = {"heavy_lock_free": free, "heavy_lock_detail": r["output"], "batch_hold": hold_state(), "queue_report": reports}
    if err:
        out["queue_report_error"] = err       # null is "not known", never "nothing to report"
    return out


def runkit_is_quiet(a):
    free, _ = lock_free()
    hold = hold_state()
    tfree, tr = timing_free()
    reasons = []
    if free is False:
        reasons.append("a heavy job holds the lock")
    if hold["held"]:
        reasons.append("batch hold held by pid %d" % hold["pid"])
    if tfree is False:
        reasons.append("timing lock held: " + tr["output"])
    return {"quiet": not reasons, "reasons": reasons,
            "unknown": [n for n, v in (("heavy lock", free), ("timing lock", tfree)) if v is None]}


def runkit_gate(a):
    args = ["--dry"]
    for b in a.get("bins", []):
        args += ["--bin", b]
    for k, flag in (("cache", "--cache"), ("env", "--env"), ("config", "--config")):
        if a.get(k):
            args += [flag, a[k]]
    if not a.get("bins") and not a.get("env") and not a.get("config"):
        raise ValueError("give at least one of bins, env, config")
    r = tool_run("runkit-fresh-gate", args)
    r["verdict"] = "OK" if r["exit"] == 0 else ("REFUSE" if r["exit"] == 78 else "ERROR")
    return r


def runkit_queue_heavy(a):
    cmd = a.get("command")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
        raise ValueError("command must be a non-empty list of strings (argv)")
    if os.path.basename(cmd[0]) in DENY_ARGV0:
        raise ValueError("refused: %s deletes; move files to a discard folder instead" % cmd[0])
    dry = a.get("dry_run", True)
    timeout = int(a.get("timeout", 3600))
    plan = {"would_run": ["runkit-heavy", "--timeout", str(timeout), "--"] + cmd, "quiet_now": runkit_is_quiet({})}
    if dry is not False:
        plan["dry_run"] = True
        plan["note"] = "nothing started; pass dry_run=false and set MPK_ALLOW_QUEUE=1 to queue it"
        return plan
    if os.environ.get("MPK_ALLOW_QUEUE") != "1":
        raise PermissionError("queueing is disabled: set MPK_ALLOW_QUEUE=1 in the server environment")
    t = find_tool("runkit-heavy")
    if not t:
        raise FileNotFoundError("runkit-heavy not found")
    logdir = os.path.join(home(), "queue-logs")
    os.makedirs(logdir, exist_ok=True)
    log = os.path.join(logdir, "%s-%d.log" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid()))
    with open(log, "w") as lf:
        p = subprocess.Popen([t, "--timeout", str(timeout), "--"] + cmd, stdout=lf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
    plan.update({"dry_run": False, "pid": p.pid, "log": log})
    return plan


# ---- farm / ringtrace -----------------------------------------------------------------------------------------
def farm_machines(a):
    return tool_run("labfarm", ["status"], timeout=90)


def farm_claims(a):
    return tool_run("labfarm", ["claims", "list"])


def ringtrace_summary(a):
    f = a.get("file")
    if not f or not os.path.isfile(f):
        raise ValueError("file not found: %r" % f)
    args = [f, "--stats"] + (["--frames"] if a.get("frames") else [])
    return tool_run("ringtrace-read.py", args, timeout=120)


def ringtrace_query(a):
    f = a.get("file")
    if not f or not os.path.isfile(f):
        raise ValueError("file not found: %r" % f)
    args = [f]
    if a.get("describe") or not a.get("event") and not a.get("where") and not a.get("group"):
        args.append("--describe")
    else:
        if a.get("event"):
            args += ["-e", str(a["event"])]
        for w in a.get("where") or []:
            args += ["-w", w]
        for k in ("box", "group", "agg", "fields", "sort"):
            if a.get(k):
                args += ["--" + k, str(a[k])]
        if a.get("box_fields"):
            args += ["--box-fields", a["box_fields"]]
        if a.get("after"):
            args += ["--after", str(a["after"])]
        if a.get("window_s") is not None:
            args += ["--window-s", str(float(a["window_s"]))]
        args += ["--limit", str(int(a.get("limit") or 200))]
    return tool_run("ringtrace-query.py", args, timeout=180)


S = lambda **p: {"type": "object", "properties": p, "additionalProperties": False}
TOOLS = {
    "revfacts.query": (revfacts_query, "Search the reverse-engineering facts store (positive and negative findings). Query it before asking a new question.",
        dict(S(text={"type": "string", "description": "words, an address or a hash; all must match"},
               status={"type": "string", "enum": ["F", "H", "N"]}, limit={"type": "integer"}))),
    "revfacts.add": (revfacts_add, "Store one finding. status F (read or measured, needs source), H (hypothesis) or N (searched and not found: say where and how).",
        dict(S(subject={"type": "string"}, claim={"type": "string"}, status={"type": "string", "enum": ["F", "H", "N"]},
               source={"type": "string"}, note={"type": "string"}), required=["subject", "claim", "status"])),
    "framediff.summary": (framediff_summary, "Compare two framediff run directories (`framediff ranges --json`; with pictures=true also `framediff compare --json`, which needs numpy).",
        dict(S(ref={"type": "string"}, cand={"type": "string"}, pictures={"type": "boolean"}), required=["ref", "cand"])),
    "runkit.pending": (runkit_pending, "Queued jobs whose result nobody has read: DONE, QUEUED/RUNNING or LOST.", S()),
    "runkit.status": (runkit_status, "State of the heavy-job lock and the batch hold file, and queue_report: each job that has held a slot too long while others wait (minutes, cores used, last output, who waits). Stops nothing.", S()),
    "runkit.is_quiet": (runkit_is_quiet, "Is the machine quiet for a measured run: no heavy job, no batch hold, no timing lock.", S()),
    "runkit.gate": (runkit_gate, "Dry-run the freshness gate: binary has the required fixes, cache has the key, variables are known. Never starts anything.",
        dict(S(bins={"type": "array", "items": {"type": "string"}}, cache={"type": "string"}, env={"type": "string"}, config={"type": "string"}))),
    "runkit.queue_heavy": (runkit_queue_heavy, "Queue a heavy job (build, test) behind measured runs. Dry run by default; starting needs dry_run=false and MPK_ALLOW_QUEUE=1. Never accepts rm.",
        dict(S(command={"type": "array", "items": {"type": "string"}}, timeout={"type": "integer"}, dry_run={"type": "boolean"}), required=["command"])),
    "farm.machines": (farm_machines, "Machines: reachable, memory, load, disk floor, slots, timing lock.", S()),
    "farm.claims": (farm_claims, "Who owns which machine or lock right now.", S()),
    "ringtrace.summary": (ringtrace_summary, "Per-ring and per-id counts of a ringtrace file, optionally events per frame.",
        dict(S(file={"type": "string"}, frames={"type": "boolean"}), required=["file"])),
    "ringtrace.query": (ringtrace_query, "Typed probe events in a ringtrace file (written with ringtrace::event! / pj_record! / PJ_RECORD), by field name. "
        "With only `file`: list the events, their fields and counts. Otherwise rows or groups: where ['ret==0','z==nan'], box 'x0,y0,z0:x1,y1,z1', group 'caller', agg 'min:z,max:z'. "
        "Window: after 'EVENT[:K]' keeps rows from the K-th record of EVENT (exit 4 = window never started: void), window_s caps it. "
        "Implicit columns _frame, _t_ns, _ring. How to add a probe: docs/add-a-probe.md.",
        dict(S(file={"type": "string"}, describe={"type": "boolean"}, event={"type": "string"},
               where={"type": "array", "items": {"type": "string"}}, box={"type": "string"}, box_fields={"type": "string"},
               group={"type": "string"}, agg={"type": "string"}, fields={"type": "string"}, sort={"type": "string"},
               after={"type": "string"}, window_s={"type": "number"}, limit={"type": "integer"}), required=["file"])),
}


def tool_list():
    return [{"name": n, "description": d, "inputSchema": s} for n, (_, d, s) in TOOLS.items()]


def call(name, args):
    if name not in TOOLS:
        raise KeyError("unknown tool %s" % name)
    return TOOLS[name][0](args or {})


def handle(msg):
    """Return a response dict, or None for a notification."""
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        return None
    def ok(r):
        return {"jsonrpc": "2.0", "id": mid, "result": r}
    if method == "initialize":
        return ok({"protocolVersion": PROTOCOL, "capabilities": {"tools": {}}, "serverInfo": SERVER})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": tool_list()})
    if method == "tools/call":
        p = msg.get("params") or {}
        try:
            res = call(p.get("name"), p.get("arguments"))
            return ok({"content": [{"type": "text", "text": json.dumps(res, indent=1)}], "isError": False})
        except Exception as ex:  # tool errors are results, not protocol errors
            return ok({"content": [{"type": "text", "text": "%s: %s" % (type(ex).__name__, ex)}], "isError": True})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: %s" % method}}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            sys.stdout.flush()
            continue
        r = handle(msg)
        if r is not None:
            sys.stdout.write(json.dumps(r) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
