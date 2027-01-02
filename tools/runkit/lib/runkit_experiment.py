"""The experiment engine: an arms table -> runs under one lock -> a verdict with provenance. Stdlib only, Python >= 3.9.

Everything project-specific comes from an ADAPTER file (JSON, format `runkit.experiment-adapter` 1): how to launch the
program, where its log is, which log lines are samples, which event means the world is ready, which sample fields
fingerprint the scene, how to flip a switch in a running program, how to stop it. The engine knows no program.

Per experiment: static switch check of every arm (lib/runkit_switchreg.py; a finding = the arm is VOID, nothing runs),
mode choice (in-run A/B through the control channel when every differing switch is live and not cache-affecting,
else ABAB across runs), one lock for the whole experiment, then per run: disk budget, quiet-machine gate, launch,
world-ready anchor, effect counters by a deadline (0 = VOID, the run is stopped early), scene fingerprint + label,
the window metric with its coverage, an evidence bundle; at the end the decision (lib/runkit_decide.py) inside one
label only, written as verdict.json. Formats: docs in tools/runkit/README.md ("runkit-experiment").
"""
import calendar
import fcntl
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import mpk_digest  # noqa: E402
import runkit_app as A  # noqa: E402
import runkit_clock as CK  # noqa: E402
import runkit_config  # noqa: E402
import runkit_crash as CR  # noqa: E402
import runkit_program as PG  # noqa: E402
import runkit_criteria as C  # noqa: E402
import runkit_decide as D  # noqa: E402
import runkit_disturb as DI  # noqa: E402
import runkit_judges as J  # noqa: E402
import runkit_left as L  # noqa: E402
import runkit_machine  # noqa: E402
import runkit_preflight as PF  # noqa: E402
import runkit_screen  # noqa: E402
import runkit_switchreg as R  # noqa: E402

ADAPTER_FORMAT = "runkit.experiment-adapter"
VERDICT_FORMAT = "runkit.experiment-verdict"
RUN_FORMAT = "runkit.experiment-run"
ARMS_MAGIC = "# runkit.arms 1"

DEFAULTS = {
    "context": "measure",
    "env_mode": "both",                 # file: only {env_file}; process: only the process environment; both
    "log": "{run_dir}/launcher.out",
    "samples": {"regex": r"\bt=([0-9.]+)\s+(.*)$", "kv": r"([A-Za-z_][A-Za-z0-9_]*)=([^\s]+)"},
    "strip_ansi": True,
    "metric": {"field": "frame_ms", "unit": "ms"},      # "by": "cycles" judges GPU ms x MHz; "clock": "machine" | {"log": REGEX}; "clock_max_diff_pct": 3 refuses ms across clocks (runkit_clock)
    "window": {"start_s": 20.0, "end_s": 80.0},
    "world_timeout_s": 300.0,
    "samples_grace_s": 60.0,            # a logged ready line (world_ready log:) and no line the samples regex matches this long after: the run ends
    "effect_deadline_s": 20.0,
    "fingerprint": [],
    "labels": [],
    "poll_s": 0.5,
    "max_run_s": 900.0,
    "stop_grace_s": 120.0,
    "stop_cmd_timeout_s": 60.0,         # bound of the adapter's stop command; a timeout makes the run void (see _stop)
    "stop_escalate_wait_s": 120.0,      # after a stop-command timeout: how long the app pid(s) get to exit on their own
    "min_coverage": 0.8,
    "lock": {"path": "", "wait_s": 3600.0},
    "app": {"exe": [], "pid_files": []},  # how to tell the application runs: process names (pgrep -x), pid files
    "quiet": {"window_s": 0.0, "interval_s": 5.0, "gpu_max": None, "cpu_max": None, "max_wait_s": 600.0,
              "probe_argv": None},
    "machine": None,                    # {"every_s", "own": [NAMES], "frames": FIELD that counts frames, for the energy of one}: runkit-machine records beside each run; "max_others_cpu_pct" (100 = one core), "max_others_gpu_pct": more load of other programs in the window drops the run
    "gpu_alone": None,                  # {"max_pct" (5), "ok": [NAMES], "tools": [NAMES]}: no launch and no run beside another program on the GPU; on with `machine`, false = off
    "criteria_may": None,               # {KEY: {"max"|"min": N}}: how much wider than this adapter a --criteria file may set a limit (runkit_criteria)
    "judges": None,                     # "time" | "picture" | "memory": what may run beside it (runkit_judges); None: the busy pattern decides
    "need_mb": None,                    # picture, memory: what one run needs, until the queue has measured it
    "screen": None,                     # "on": a lit, unlocked screen from start to end, else no start and VOID; "any" or left out: it runs and the verdict warns
    "held_back": None,                  # {"gpu_busy_pct" (60), "power_under_pct" (70), "clock_under_pct" (95), "usual": {"system_w","gpu_mhz"}, "min_earlier" (3)}: a run of a busy GPU in the fast mode far under the usual power and clock is VOID; on with `machine`, false = off
    "power_mode": None,                 # "high" | "low" | "automatic": the mode macOS APPLIES must be this one, else no start (78); a change during a run = VOID (runkit_app.PowerWatch)
    "turns": None,                      # {"files": GLOB, "mine": NAME}: a file of that kind with another name = somebody else has the machine, no start
    "disk": {"min_free_gb": 0.0, "max_total_gb": 0.0, "paths": []},
    "decision": {"min_n": 3, "equiv_pct": 1.0, "ci": 0.95},
    "inrun": {"warm_s": 10.0, "block_s": 10.0, "settle_s": 3.0, "pairs": 3},
    "control": None,                    # {"argv": [... "{assign}" ...], "ok_regex": "..."}
    "orders": None,                     # {"argv": [... "{file}" ...], "file": PATH, "arms": [LABELS] (all), "said": REGEX, "check": [... "{file}" ...], "check_timeout_s"}: a list of orders given to the ready program; the first one not answered ends the run, VOID. `check` reads the list before any launch: not 0 = the arm is VOID with its words
    "stop": None,                       # {"argv": [...]}; default SIGTERM to the launcher's process group
    "work": None,                       # {"field", "max_diff_pct" (5), "action": "void"|"warn"}: per-frame work counter of the arms
    "gpu_errors": None,                 # {"log": REGEX} and/or {"field": NAME > 0}: a run that shows one is dropped. The driver's own errors (GPU_ERROR) always drop it
    "require": [],                      # [{"name", "log": REGEX, "absent": bool, "where": "log"|"started"|"window"}]: what the log of EVERY run must (not) show, else VOID; a broken `absent` ends the run there
    "recordings": [],                   # [{"name", "argv": [...], "timeout_s"}]: run after every run, {run_dir} {log} {adapter_dir} filled in; not 0 = the recording beside the run is missing or cut: VOID
    "proofs": None,                     # TSV of logs whose answer is known: every guard must let its good ones through and refuse its bad ones, else nothing starts (runkit_proofs)
    "preflight": None,                  # {"argv": [...]}: per arm, with the arm's exact env file; non-zero = arm VOID
    "prebake": None,                    # {"argv": [...], "env": {NAME: template}, "timeout_s"}: run for an arm whose preflight failed, under the lock; then preflight again
    "picture": None,                    # {"shots": PATH, "against_base": bool, "differs": "warn"|"void", "set": [NAME=VALUE]}: a run whose pictures are broken is dropped
    "alike": [],                        # [{"name", "log": REGEX with one number | "field": NAME, "max_diff_pct": N, "steady_pct": N, "per": FIELD}]: state of the machine or program in the window; a run unlike the base's, or that changes on the way, is dropped
    "put_back": None,                   # {"paths": [...], "argv": [[...]], "may_stay": [names]}: what a run must leave as it was; else the series ends
    "stop_after_void": 2,               # the series ends after this many runs void for one same reason (0 = never)
    "extends": None,                    # (file level only) path of the adapter this one overlays
    "app_run_dir_regex": None,          # a group in the launcher output naming the program's own run directory
    "binary_names": None,               # {"prefixes": ["APP_"]}: names in the binary must all be in the registry
    "registry_source": None,            # the file a person edits for effects/overrides (when the registry is generated)
    "registry_hint": "add the switch to the registry (runkit-switches sync), then check again",
}
REGISTRY_KINDS = ("UNKNOWN", "UNREGISTERED", "UNDOCUMENTED")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class EngineError(Exception):
    def __init__(self, msg, code=2):
        Exception.__init__(self, msg)
        self.code = code


# ---------------------------------------------------------------------------------------------- inputs
def _merge(d, over):
    out = dict(d)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _read_adapter(path, chain):
    """One adapter file; 'extends' (path, relative to this file) names the adapter it overlays: dicts merge key by key, every
    other value (lists, scalars) of the overlay replaces the base. _dir is the directory of the file that defines 'launch'
    (so {adapter_dir} keeps meaning the launcher's own folder); 'registry' is made absolute at the level that sets it."""
    path = os.path.abspath(os.path.expanduser(path))
    if path in chain:
        raise EngineError("adapter %s: extends loop (%s)" % (path, " -> ".join(chain + [path])), 3)
    try:
        a = json.load(open(path))
    except (OSError, ValueError) as x:
        raise EngineError("adapter %s: %s" % (path, x), 3)
    if a.get("format") != ADAPTER_FORMAT or a.get("version") != 1:
        raise EngineError("adapter %s: want format %s version 1" % (path, ADAPTER_FORMAT), 3)
    here = os.path.dirname(path)
    if a.get("registry"):
        a["registry"] = os.path.join(here, os.path.expanduser(a["registry"]))
    if a.get("proofs"):
        a["proofs"] = os.path.join(here, os.path.expanduser(a["proofs"]))
    if a.get("launch"):
        a["_dir"] = here
    base = a.pop("extends", None)
    chain_paths = []
    if base:
        if not isinstance(base, str):
            raise EngineError("adapter %s: extends is one path" % path, 3)
        b = _read_adapter(os.path.join(here, os.path.expanduser(base)), chain + [path])
        chain_paths = [b["_path"]] + b.get("_extends", [])
        keep = {k: a[k] for k in ("_dir",) if k in a}
        a = _merge(b, a)
        a.update(keep)
    a["_path"] = path
    a["_extends"] = chain_paths
    return a


def load_adapter(path):
    a = _read_adapter(path, [])
    if not a.get("launch"):
        raise EngineError("adapter %s: no launch argv" % path, 2)
    if (a.get("lock") or {}).get("busy_regex"):
        raise EngineError("adapter %s: lock.busy_regex is retired (command-line matching finds its own waiters): "
                          "use \"app\": {\"exe\": [process names], \"pid_files\": [...]}" % path, 2)
    a = _merge(DEFAULTS, a)
    _check_guards(a, path)
    return a


ORDERS_SAID = r"sent=(\d+) answered=(\d+) of=(\d+)"      # the last line of `ringctl walk`


class Orders:
    """The adapter's `orders`: one process gives them all, its output beside the run (orders.tsv). It must end with 0 and say that
    every order was sent and answered; a list that says nothing of it was not given (a sender that never found the program)."""

    def __init__(self, spec, ctx, run_dir):
        self.spec, self.path = spec, os.path.join(run_dir, "orders.tsv")
        with open(self.path, "w") as f:
            try:
                self.p, self.why = subprocess.Popen(expand(spec["argv"], dict(ctx, file=spec["file"])), stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL), None
            except OSError as x:
                self.p, self.why = None, str(x)

    def look(self):
        """(done, None) or (True, why it failed); (False, None) while orders are still given."""
        if self.p is not None and self.p.poll() is None:
            return False, None
        with open(self.path, errors="replace") as f:
            text = f.read()
        m = list(re.finditer(self.spec.get("said") or ORDERS_SAID, text))
        n = [int(x) for x in m[-1].groups()] if m else []
        if self.p is not None and self.p.returncode == 0 and n and n[-1] > 0 and len(set(n)) == 1:
            with open(self.spec["file"], errors="replace") as f:
                want = sum(1 for l in f if l.split("#")[0].strip())
            if not self.spec.get("said") and n[-1] != want:         # a sender that read another list
                return True, "the list has %d orders and the sender speaks of %d" % (want, n[-1])
            return True, None
        # the order that failed stands on the line before the count
        last = [l for l in text.strip().splitlines() if not (m and m[-1].group(0) in l)]
        return True, "orders sent and answered are not the same: %s, exit %s: %s" % (
            m[-1].group(0) if m else "no count of them", "-" if self.p is None else self.p.returncode, (self.why or (last or ["it said nothing"])[-1])[:300])

    def progress(self):
        """(last line, orders answered as far as its numbered lines tell, orders in the file), while it still runs."""
        with open(self.path, errors="replace") as f:
            lines = [l for l in f.read().splitlines() if l.strip()]
        with open(self.spec["file"], errors="replace") as f:
            want = sum(1 for l in f if l.split("#")[0].strip())
        return (lines[-1][:200] if lines else ""), sum(1 for l in lines if re.match(r"\d+\t", l)), want

    def stop(self):
        if self.p is not None and self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(5)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()


def orders_cut(reasons, orders):
    """The run ended while its orders were still given. Cut by its own end (max_run_s, or the last block of the window) it says
    so first, with how far they were: else the verdict line says only that a time ran out, or nothing of the orders."""
    got, done, want = orders.progress()
    how = "%d of %d orders answered" % (done, want) if done else "the sender's last line: %s" % (got or "nothing")
    cap = next((i for i, x in enumerate(reasons) if x.startswith("max_run_s ")), None)
    if cap is not None:
        reasons[cap] = "cut by %s while orders were still being answered: %s" % (reasons[cap].replace(" reached", " s"), how)
    elif not reasons:
        reasons.append("cut by the window while orders were still being answered: %s; not all orders were given" % how)


def _check_guards(a, path):
    """The verdict guards, checked at load: a typo must not turn a guard off."""
    o = a.get("orders")
    if o is not None:
        if not isinstance(o, dict) or set(o) - {"argv", "file", "arms", "said", "waits", "order_s", "check", "check_timeout_s"} or not o.get("argv") or not o.get("file") or not any("{file}" in x for x in o["argv"]):
            raise EngineError('adapter %s: orders is {"argv": [... "{file}" ...], "file": PATH, "arms": [LABELS], "said": REGEX, "waits": REGEX with one group, the seconds, "order_s": N}' % path, 2)
        if o.get("order_s") is not None and (isinstance(o["order_s"], bool) or not isinstance(o["order_s"], (int, float)) or o["order_s"] <= 0):
            raise EngineError("adapter %s: orders.order_s is the seconds one order may take, a number > 0" % path, 2)
        c = o.get("check")
        if c is not None and (not isinstance(c, list) or not all(isinstance(x, str) for x in c) or not any("{file}" in x for x in c)):
            raise EngineError('adapter %s: orders.check is an argv with "{file}": it reads the list and ends with 0 or not' % path, 2)
        try:
            if o.get("waits") and re.compile(o["waits"]).groups != 1:
                raise EngineError("adapter %s: orders.waits needs one group, the seconds" % path, 2)
        except re.error as x:
            raise EngineError("adapter %s: orders.waits: %s" % (path, x), 2)
        o["file"] = os.path.join(a["_dir"], os.path.expanduser(o["file"]))
        if not os.path.isfile(o["file"]):
            raise EngineError("adapter %s: no orders file %s" % (path, o["file"]), 2)
    w, g = a.get("work"), a.get("gpu_errors")
    if w is not None:
        if not isinstance(w, dict) or set(w) - {"field", "max_diff_pct", "action"} or not w.get("field"):
            raise EngineError('adapter %s: work is {"field": NAME, "max_diff_pct": N, "action": "void"|"warn"}' % path, 2)
        w.setdefault("max_diff_pct", 5.0)
        w.setdefault("action", "void")
        if isinstance(w["max_diff_pct"], bool) or not isinstance(w["max_diff_pct"], (int, float)) or w["max_diff_pct"] < 0:
            raise EngineError("adapter %s: work.max_diff_pct is a number >= 0" % path, 2)
        if w["action"] not in ("void", "warn"):
            raise EngineError("adapter %s: work.action is void or warn" % path, 2)
    if g is not None:
        if not isinstance(g, dict) or set(g) - {"log", "field"} or not (g.get("log") or g.get("field")):
            raise EngineError('adapter %s: gpu_errors is {"log": REGEX} and/or {"field": NAME}' % path, 2)
        if g.get("log"):
            try:
                re.compile(g["log"])
            except re.error as x:
                raise EngineError("adapter %s: gpu_errors.log: %s" % (path, x), 2)
    bad = CK.spec_problem(a["metric"])
    if bad:
        raise EngineError("adapter %s: %s" % (path, bad), 2)
    al = a.get("alike") or []
    for c in al if isinstance(al, list) else [None]:
        if not isinstance(c, dict) or set(c) - {"name", "log", "field", "max_diff_pct", "steady_pct", "per"} or not c.get("name") or bool(c.get("log")) == bool(c.get("field")) \
                or any(isinstance(c.get(k, 0), bool) or not isinstance(c.get(k, 0), (int, float)) for k in ("max_diff_pct", "steady_pct")) \
                or not isinstance(c.get("per", ""), str) or (c.get("per") and c.get("field")):
            raise EngineError('adapter %s: alike is a list of {"name": TEXT, "log": REGEX or "field": NAME, "max_diff_pct": N, "steady_pct": N, "per": FIELD (with log: a running count, judged per unit of that field)}, got %r' % (path, c), 2)
        try:
            if c.get("log") and re.compile(c["log"]).groups != 1:
                raise EngineError("adapter %s: alike %s: log needs one group, the number" % (path, c["name"]), 2)
        except re.error as x:
            raise EngineError("adapter %s: alike %s: %s" % (path, c["name"], x), 2)
    pc = a.get("picture")
    if pc is not None and (not isinstance(pc, dict) or set(pc) - {"shots", "against_base", "differs", "set"} or not pc.get("shots") or pc.get("differs", "warn") not in ("warn", "void")
                           or not isinstance(pc.get("against_base", False), bool) or not isinstance(pc.get("set", []), list)):
        raise EngineError('adapter %s: picture is {"shots": PATH, "against_base": true|false, "differs": "warn"|"void", "set": ["NAME=VALUE"...]}' % path, 2)
    pb = a.get("put_back")
    if pb is not None:
        words = lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)
        if not isinstance(pb, dict) or set(pb) - {"paths", "argv", "may_stay"} or not words(pb.get("paths", [])) or not words(pb.get("may_stay", [])) \
                or not isinstance(pb.get("argv", []), list) or not all(words(x) and x for x in pb.get("argv", [])):
            raise EngineError('adapter %s: put_back is {"paths": [PATH...], "argv": [[COMMAND, ...]...], "may_stay": [PROCESS NAME...]}' % path, 2)
    ga = a.get("gpu_alone")
    names = lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)
    if ga is not None and ga is not False and (not isinstance(ga, dict) or set(ga) - set(runkit_machine.GPU_ALONE) or not names(ga.get("ok", [])) or not names(ga.get("tools", []))
                                               or isinstance(ga.get("max_pct", 5), bool) or not isinstance(ga.get("max_pct", 5), (int, float))):
        raise EngineError('adapter %s: gpu_alone is {"max_pct": N, "ok": [PROGRAM...], "tools": [PROGRAM...]}, or false' % path, 2)
    if ga and a.get("machine") is None:
        raise EngineError('adapter %s: gpu_alone needs the recorder (adapter key "machine")' % path, 2)
    if J.wrong(a):
        raise EngineError("adapter %s: %s" % (path, J.wrong(a)), 2)
    if a.get("screen") not in (None, "on", "any"):
        raise EngineError('adapter %s: screen is "on" or "any"' % path, 2)
    if a.get("power_mode") not in (None, "high", "low", "automatic"):
        raise EngineError('adapter %s: power_mode is "high", "low" or "automatic"' % path, 2)
    hb = a.get("held_back")
    if hb is not None and hb is not False and (not isinstance(hb, dict) or set(hb) - set(runkit_machine.HELD_BACK)
                                               or any(isinstance(v, bool) or not isinstance(v, (int, float)) for k, v in hb.items() if k != "usual")
                                               or not isinstance(hb.get("usual") or {}, dict) or set(hb.get("usual") or {}) - {"system_w", "gpu_w", "gpu_mhz"}):
        raise EngineError('adapter %s: held_back is {"gpu_busy_pct": N, "power_under_pct": N, "clock_under_pct": N, "usual": {"system_w": N, "gpu_mhz": N}, "min_earlier": N}, or false' % path, 2)
    cm = a.get("criteria_may")
    if cm is not None and (not isinstance(cm, dict) or set(cm) - set(C.SET) or not all(isinstance(v, dict) and len(v) == 1 and set(v) <= {"max", "min"} and isinstance(list(v.values())[0], (int, float)) for v in cm.values())):
        raise EngineError('adapter %s: criteria_may is {KEY: {"max": N} | {"min": N}} with the keys a criteria file may set (%s)' % (path, ", ".join(sorted(C.SET))), 2)
    n = a.get("stop_after_void")
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise EngineError("adapter %s: stop_after_void is a whole number, 0 = never" % path, 2)
    for c in a.get("recordings") or []:
        if not isinstance(c, dict) or set(c) - {"name", "argv", "timeout_s"} or not c.get("name") or not isinstance(c.get("argv"), list) or not c["argv"]:
            raise EngineError('adapter %s: recordings is a list of {"name": TEXT, "argv": [...], "timeout_s": N}, got %r' % (path, c), 2)
    q = a.get("require") or []
    if not isinstance(q, list):
        raise EngineError('adapter %s: require is a list of {"name": TEXT, "log": REGEX, "absent": true|false}' % path, 2)
    for c in q:
        if not isinstance(c, dict) or set(c) - {"name", "log", "absent", "where", "same"} or c.get("where", "log") not in WHERE or not c.get("name") or not c.get("log") \
                or not isinstance(c.get("absent", False), bool) or not isinstance(c.get("same", False), bool) or (c.get("same") and c.get("absent")):
            raise EngineError('adapter %s: require is a list of {"name": TEXT, "log": REGEX, "absent": true|false, "where": "log"|"started"|"window", "same": true|false}, got %r' % (path, c), 2)
        try:
            groups = re.compile(c["log"]).groups
        except re.error as x:
            raise EngineError("adapter %s: require %s: %s" % (path, c["name"], x), 2)
        if c.get("same") and not groups:
            raise EngineError("adapter %s: require %s: same needs a group in log, the value that every run must give" % (path, c["name"]), 2)


WHERE = ("log", "started", "window")     # the whole log | after the ready event | in the metric window
ARM_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ARM_COLUMNS = ("label", "env", "binary", "note", "expect")


def load_arms(path):
    """# runkit.arms 1, header 'label env [binary] [note]'; env = space-separated VAR=VAL ('-' = none). Row 1 = base.
    Rows are split on TAB only: an empty column stays empty (never collapsed). A row with more columns than the header,
    an unknown column, a label that is not a plain word, an env word that is not NAME=VALUE, or a binary column that holds
    an assignment is an error naming the line."""
    lines = open(path).read().splitlines()
    if not lines or lines[0].strip() != ARMS_MAGIC:
        raise EngineError("arms %s: first line must be '%s'" % (path, ARMS_MAGIC), 3)
    body = [(n + 2, l) for n, l in enumerate(lines[1:]) if l.strip() and not l.startswith("#")]
    if not body:
        raise EngineError("arms %s: no header" % path, 3)
    hdr = [h.strip() for h in body[0][1].split("\t")]
    if "label" not in hdr or "env" not in hdr or [h for h in hdr if h not in ARM_COLUMNS]:
        raise EngineError("arms %s line %d: header must hold label and env (optional binary, note), got %s"
                          % (path, body[0][0], hdr), 3)
    arms = []
    for n, l in body[1:]:
        cols = l.split("\t")
        if len(cols) > len(hdr):
            raise EngineError("arms %s line %d: %d columns, the header has %d (a TAB inside a value, or a column added by "
                              "hand): %r" % (path, n, len(cols), len(hdr), l[:120]), 3)
        r = dict(zip(hdr, cols + [""] * len(hdr)))
        label = r["label"].strip()
        if not ARM_LABEL.match(label):
            raise EngineError("arms %s line %d: label %r is not a plain word (letters, digits, . _ + -)" % (path, n, label), 3)
        env = {}
        for x in r["env"].split():
            if x == "-":
                continue
            k, eq, v = x.partition("=")
            if not eq or not ENV_NAME.match(k):
                raise EngineError("arms %s line %d: bad assignment %r (want NAME=VALUE or '-')" % (path, n, x), 3)
            if k in env:
                raise EngineError("arms %s line %d: %s is given twice in arm %s (%r, then %r): only one would count; keep one" % (path, n, k, label, env[k], v), 3)
            env[k] = v
        binary = r.get("binary", "").strip()
        if "=" in binary.split("/")[0]:
            raise EngineError("arms %s line %d: the binary column holds %r (a shifted column?)" % (path, n, binary), 3)
        arms.append({"label": label, "env": env, "binary": binary or None, "note": r.get("note", "").strip(), "expect": r.get("expect", "").strip()})
    if len(arms) < 2:
        raise EngineError("arms %s: need a base and at least one candidate" % path, 2)
    if len({a["label"] for a in arms}) != len(arms):
        raise EngineError("arms %s: labels must be unique" % path, 2)
    return arms


def sha16(path):
    if not path or not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()[:16]


def env_hash(env):
    return mpk_digest.digest128("".join("%s=%s\n" % kv for kv in sorted(env.items())).encode())[:16]


def expand(argv, ctx):
    """Template expansion: '{key}' from ctx; an element exactly '{overrides...}' becomes one argv item per VAR=VAL."""
    out = []
    for x in argv:
        if x == "{overrides...}":
            out.extend("%s=%s" % kv for kv in sorted(ctx.get("_overrides", {}).items()))
            continue
        out.append(re.sub(r"\{([a-z_]+)\}", lambda m: str(ctx.get(m.group(1), m.group(0))), x))
    return out


# ---------------------------------------------------------------------------------------------- samples
def program_time(x):
    """Seconds: a plain number, or a clock time such as 2026-01-31T12:00:05.25Z (seconds since 1970; no zone = UTC)."""
    try:
        return float(x)
    except ValueError:
        pass
    m = re.match(r"^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(?:[.,](\d+))?(?:Z|([+-])(\d\d):?(\d\d))?$", x)
    if not m:
        raise EngineError("samples.regex: group 1 is %r, neither seconds nor a clock time (2026-01-31T12:00:05.25Z)" % x, 2)
    t = calendar.timegm(time.strptime(m.group(1) + " " + m.group(2), "%Y-%m-%d %H:%M:%S"))
    off = (int(m.group(5)) * 3600 + int(m.group(6)) * 60) * (1 if m.group(4) == "+" else -1) if m.group(4) else 0
    return t - off + (float("0." + m.group(3)) if m.group(3) else 0.0)


class Tail:
    """Follows a growing log file; keeps every line with its arrival time (engine clock) and parses samples."""

    def __init__(self, path, adapter):
        self.path, self.a = path, adapter
        self.pos, self.buf = 0, ""
        self.lines = []          # (arrival, app_t_at_arrival, text)
        self.samples = []        # dicts: t, _arrival, fields
        self.rx = re.compile(adapter["samples"]["regex"])
        self.kv = re.compile(adapter["samples"]["kv"])

    def poll(self, now=None):
        now = time.time() if now is None else now
        if not os.path.isfile(self.path):
            return 0
        with open(self.path, "r", errors="replace") as f:
            f.seek(self.pos)
            data = f.read()
            self.pos = f.tell()
        if not data:
            return 0
        data = self.buf + data
        parts = data.split("\n")
        self.buf = parts.pop()
        for ln in parts:
            self.add(ln, now)
        return len(parts)

    def add(self, ln, now):
        if self.a.get("strip_ansi", True):
            ln = ANSI.sub("", ln)
        m = self.rx.search(ln)
        if m:
            s = {"t": program_time(m.group(1)), "_arrival": now}
            for k, v in self.kv.findall(m.group(2)):
                s[k] = v
            self.samples.append(s)
        self.lines.append((now, self.app_t(), ln))

    def flush(self, now=None):
        if self.buf:
            self.add(self.buf, time.time() if now is None else now)
            self.buf = ""

    def app_t(self, now=None):
        """The program's clock now: the last sample time plus the engine time since it arrived."""
        if not self.samples:
            return None
        s = self.samples[-1]
        return s["t"] + ((now - s["_arrival"]) if now is not None else 0.0)


def parse_log_file(path, adapter):
    """Offline: a finished log without arrival times (a line's app time = the last sample before it)."""
    t = Tail(path, adapter)
    t.poll(now=0.0)
    t.flush(now=0.0)
    return t


def world_t(tail, spec):
    """'stat:FIELD>N [xK]' (the first of K consecutive samples satisfying it, K default 1) or 'log:REGEX' (the app time
    of the first matching line)."""
    if not spec:
        return tail.samples[0]["t"] if tail.samples else None
    kind, _, rest = spec.partition(":")
    if kind == "stat":
        m = re.match(r"^([A-Za-z0-9_]+)\s*(>=|>|=)\s*(-?[0-9.]+)(?:\s+x([0-9]+))?$", rest)
        if not m:
            raise EngineError("bad world_ready %r (stat:FIELD>N [xK])" % spec)
        f, op, v, k = m.group(1), m.group(2), float(m.group(3)), int(m.group(4) or 1)
        run = []
        for s in tail.samples:
            x = R.num(s.get(f))
            if x is not None and ((op == ">" and x > v) or (op == ">=" and x >= v) or (op == "=" and x == v)):
                run.append(s["t"])
                if len(run) >= k:
                    return run[0]
            else:
                run = []
        return None
    if kind == "log":
        rx = re.compile(rest)
        for _, at, ln in tail.lines:
            if rx.search(ln):
                return at if at is not None else (tail.samples[0]["t"] if tail.samples else 0.0)
        return None
    raise EngineError("bad world_ready kind %r (stat:, log:)" % spec)


def ready_line(tail, spec):
    """The number of the first line that says the scene is ready, for a `log:` world_ready; 0 = none."""
    if not (spec or "").startswith("log:"):
        return 0
    rx = re.compile(spec[4:])
    return next((i + 1 for i, x in enumerate(tail.lines) if rx.search(x[2])), 0)


def samples_unfit(tail, a):
    return ("the scene was ready (log line %d) and no line matched samples.regex %r, so nothing could be judged: the adapter's sample "
            "lines are not ones this arm's program prints (a setting that makes it print them may be missing from the arm)"
            % (ready_line(tail, a.get("world_ready")), a["samples"]["regex"]))


def cut(samples, t0, t1):
    return [s for s in samples if t0 <= s["t"] < t1]


def sample_period(samples):
    ts = [s["t"] for s in samples]
    ds = sorted(b - a for a, b in zip(ts, ts[1:]) if b > a)
    return D.median(ds) if ds else None


def window_metric(samples, t0, t1, field, all_samples=None):
    w = [R.num(s.get(field)) for s in cut(samples, t0, t1)]
    w = [x for x in w if x is not None]
    per = sample_period(all_samples or samples)
    exp = ((t1 - t0) / per) if per else 0
    cov = min(1.0, len(w) / exp) if exp else 0.0
    return {"value": D.median(w) if w else None, "n": len(w), "coverage": round(cov, 3),
            "window": [round(t0, 3), round(t1, 3)]}


def _sides(blocks, i):
    return [blocks[j] for j in (i - 1, i + 1) if 0 <= j < len(blocks) and blocks[j]["arm"] == "base" and blocks[j]["value"] is not None]


def near_base(blocks, label):
    """The base blocks beside the blocks of candidate `label`, each once; None: all base blocks (one candidate)."""
    if label is None:
        return [b for b in blocks if b["arm"] == "base" and b["value"] is not None]
    keep = {id(b) for i, x in enumerate(blocks) if x["arm"] == "cand" and x["label"] == label for b in _sides(blocks, i)}
    return [b for b in blocks if id(b) in keep]


def block_pairs(blocks, label):
    """[(mean of the base at its sides, or None, value)] of the blocks of candidate `label` (None: of the only one)."""
    out = []
    for i, b in enumerate(blocks):
        if b["arm"] == "cand" and b["value"] is not None and (label is None or b["label"] == label):
            near = [x["value"] for x in _sides(blocks, i)]
            out.append((sum(near) / len(near) if near else None, b["value"]))
    return out


def work_value(samples, t0, t1, field):
    """Median of the work counter over [t0, t1), None when no sample there has it."""
    w = [R.num(s.get(field)) for s in cut(samples, t0, t1)]
    w = [x for x in w if x is not None]
    return D.median(w) if w else None


# The system's own names for a command buffer that ended in an error, whatever words the program puts around them. The buffer that is only
# the victim of a GPU restart counts too: its work is lost all the same, and the driver does not always name a guilty one.
GPU_ERROR = re.compile(r"kIOGPUCommandBufferCallbackError|MTL4CommandQueueErrorDomain|MTLCommandBufferErrorDomain|victim of GPU error|Caused GPU [A-Z]\w+ (Fault )?Error")


def gpu_errors(spec, samples, lines):
    """(count, first): log lines with an error of the GPU driver (GPU_ERROR, always) or matching spec["log"], plus samples whose
    spec["field"] counter is above 0. spec None: the driver's errors alone."""
    spec = spec or {}
    rx = re.compile(spec["log"]) if spec.get("log") else None
    hits = [l.strip() for l in lines if GPU_ERROR.search(l) or (rx and rx.search(l))]
    if spec.get("field"):
        for s in samples:
            x = R.num(s.get(spec["field"]))
            if x is not None and x > 0:
                hits.append("%s=%s at t=%.2f" % (spec["field"], s.get(spec["field"]), s["t"]))
    return len(hits), (hits[0][:200] if hits else None)


def require_missing(spec, lines):
    """The conditions of `require` that a run's log does not meet, as texts."""
    out = []
    for c in spec or []:
        rx = re.compile(c["log"])
        hit = next((l for l in lines if rx.search(l)), None)
        if c.get("absent"):
            if hit is not None:
                out.append("%s: the log has %r" % (c["name"], hit.strip()[:160]))
        elif hit is None:
            out.append("%s: no log line matches %s" % (c["name"], c["log"]))
    return out


def recordings_bad(spec, run_dir, log, adapter_dir):
    """What a run was started to record, judged by the adapter's own program: a log cannot say that a file beside it is empty."""
    out = []
    for c in spec or []:
        argv = [str(x).replace("{run_dir}", run_dir).replace("{log}", log or "").replace("{adapter_dir}", adapter_dir or "") for x in c["argv"]]
        try:
            p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=float(c.get("timeout_s", 120)))
            rc, said = p.returncode, p.stdout.decode(errors="replace").strip().split("\n")[-1][:300]
        except (OSError, subprocess.TimeoutExpired) as x:
            rc, said = "none", str(x)[:300]
        if rc != 0:
            out.append("recording not met: %s: exit %s: %s" % (c["name"], rc, said))
    return out


def alike_values(spec, tail, t0, t1):
    """{name: median of the number in the window, or None}. The lowest value counts too: cores that were taken for a part of the window were taken."""
    out = {}
    for c in spec:
        if c.get("field"):
            v = [R.num(s.get(c["field"])) for s in cut(tail.samples, t0, t1)]
        else:
            rx = re.compile(c["log"])
            v = [R.num(m.group(1)) for _, t, l in tail.lines if t is not None and t0 <= t < t1 for m in [rx.search(l)] if m]
            if c.get("per"):
                v = rates(rx, c["per"], tail, t0, t1)
        v = [x for x in v if x is not None]
        out[c["name"]] = {"median": D.median(v), "low": min(v), "high": max(v)} if v else None
    return out


def expected(a, label, mode, blocks):
    """The `alike` guards that are not asked of this run as a whole, because an arm in it is meant to change them."""
    arms = {b["label"] for b in blocks or [] if b["arm"] != "base"} if mode == "inrun" else {label}
    return {g for arm in arms for g in (a.get("_expect") or {}).get(arm, [])}


def per_block(c, tail, blocks, settle):
    """One `alike` number in every block: [value or None]. A running count needs two lines, so it is read over the whole block."""
    out = []
    for b in blocks:
        t0, t1 = b["window"]
        v = alike_values([c], tail, t0 - settle if c.get("per") else t0, t1)[c["name"]]
        out.append(v["median"] if v else None)
    return out


def alike_guard(a, tail, label, mode, blocks, whole):
    """(reasons, values that replace the whole run's). A guard that no arm is meant to change is judged over the run as ever. One that an arm
    changes is asked of the blocks of the base: steady among themselves, and back at the same value behind the changed arm."""
    spec = a.get("alike") or []
    skip = expected(a, label, mode, blocks)
    why, values = unsteady([c for c in spec if c["name"] not in skip], whole), {}
    if mode != "inrun":
        return why, values
    for c in spec:
        name = c["name"]
        if name not in skip:
            continue
        got = per_block(c, tail, blocks or [], float(a["inrun"]["settle_s"]))
        may = [b["arm"] != "base" and name in (a.get("_expect") or {}).get(b["label"], []) for b in blocks]
        base = [(i, v) for i, (b, v) in enumerate(zip(blocks, got)) if b["arm"] == "base" and v is not None]
        first, last = (may.index(True), len(may) - 1 - may[::-1].index(True)) if any(may) else (0, 0)
        values[name] = None
        if not any(i < first for i, _ in base) or not any(i > last for i, _ in base):
            why.append("%s could not be read in a block of the base before and after the arms that may change it" % name)
            continue
        vals = [v for _, v in base]
        # "back" is against the base as it stood before any of those arms ran, not against a middle that a second level would move
        med, lim = D.median([v for i, v in base if i < first]), float(c.get("steady_pct", c.get("max_diff_pct", 15)))
        values[name] = {"median": med, "low": min(vals), "high": max(vals)}
        off = next(((i, v) for i, v in base if abs(v - med) > abs(med) * lim / 100.0), None)
        if off:
            behind = next((x["label"] for x in reversed(blocks[:off[0]]) if x["arm"] != "base"), None)
            why.append("%s changed inside the window: the base did not come back, %g at block %d%s against %g" % (name, off[1], off[0] + 1, " behind arm %s" % behind if behind else "", med))
        for b, v, m in zip(blocks, got, may):
            if b["arm"] != "base" and not m and v is not None and abs(v - med) > abs(med) * lim / 100.0:
                why.append("%s changed inside the window: arm %s, which is not meant to change it, had %g against the base's %g" % (name, b["label"], v, med))
                break
    return why, values


def settled(a, tail, blocks):
    """({arm: seconds it took to settle}, reasons that drop the run) of an in-run series: the median over the arm's blocks, so that one hitch does not count."""
    settle, field = float(a["inrun"]["settle_s"]), a["metric"]["field"]
    tol = a["inrun"].get("settle_tol_pct", a["decision"]["equiv_pct"])
    points = [(s["t"], R.num(s.get(field))) for s in tail.samples if R.num(s.get(field)) is not None]
    took = {}
    for b in blocks:
        s = D.settling(points, b["window"][0] - settle, b["window"][1], float(tol))
        if s is not None:
            took.setdefault("base" if b["arm"] == "base" else b["label"], []).append(s)
    took = {k: D.median(v) for k, v in took.items()}
    return took, ["not settled: arm %s took %g s after the change to stay inside the noise of its block's end, settle_s is %g: give inrun.settle_s at least %g"
                  % (k, v, settle, v) for k, v in sorted(took.items()) if v > settle]


def reported(a, tail, res, mode):
    """{name: [[arm, value]...]}: the numbers the criteria ask to see, a block of an in-run series at a time, or the window of the run."""
    out, settle = {}, float(a["inrun"]["settle_s"])
    for c in a["_report"] + [x for x in a.get("alike") or [] if x["name"] in {g for gs in (a.get("_expect") or {}).values() for g in gs}]:
        if mode == "inrun":
            got = per_block(c, tail, res.get("blocks") or [], settle)
            out[c["name"]] = [[b["label"] if b["arm"] != "base" else "base", v] for b, v in zip(res.get("blocks") or [], got)]
        else:
            t0, t1 = res["world_t"] + float(a["window"]["start_s"]), res["world_t"] + float(a["window"]["end_s"])
            v = alike_values([c], tail, t0, t1)[c["name"]]
            out[c["name"]] = [[res["arm"], v["median"] if v else None]]
    return out


def energy_told(res, rows, tail, mode, a, at):
    """{"energy_w": [[side, watts]...], "energy_mj_frame": [...], "energy_minstr_frame": [...]} (millions of instructions a frame) of the watched program, a block of an in-run series at a time or the window of the
    run; a block's window starts after its settling. `rows`: runkit_machine.energy_rows; `at`: a time of the run's clock -> seconds since 1970. A frame: the adapter's `machine.frames`, the field
    of a sample that counts the frames so far."""
    if mode == "inrun":
        sides = [(b["label"] if b["arm"] != "base" else "base", b["window"]) for b in res.get("blocks") or []]
    else:
        sides = [(res["arm"], (res["world_t"] + float(a["window"]["start_s"]), res["world_t"] + float(a["window"]["end_s"])))]
    watts, frame, instr, field = [], [], [], a["machine"].get("frames")
    for side, (t0, t1) in sides:
        got = runkit_machine.power_between(rows, at(t0), at(t1))
        watts.append([side, got[0] if got else None])
        pts = [(s["t"], R.num(s.get(field))) for s in cut(tail.samples, t0, t1)] if field else []
        pts = [p for p in pts if p[1] is not None]
        rate = (pts[-1][1] - pts[0][1]) / (pts[-1][0] - pts[0][0]) if len(pts) > 1 and pts[-1][0] > pts[0][0] else 0
        frame.append([side, 1000.0 * got[0] / rate if got and rate > 0 else None])
        ran = runkit_machine.power_between(rows, at(t0), at(t1), what=3)
        instr.append([side, ran[0] / rate / 1e6 if ran and ran[0] > 0 and rate > 0 else None])
    out = {"energy_w": watts} if any(v is not None for _, v in watts) else {}
    if any(v is not None for _, v in frame):
        out["energy_mj_frame"] = frame
    if any(v is not None for _, v in instr):
        out["energy_minstr_frame"] = instr
    return out


def energy_judged(plan, runs, dec):
    """{name: {cand: decision}} for the energy figures, by the rule of the times: the candidate's blocks against the base blocks beside them
    (ABAB: the runs of each arm)."""
    base, many, out = plan["arms"][0]["label"], len(plan["arms"]) > 2, {}
    good = [r for r in runs if r["verdict"] == "PASS" and r.get("report")]
    for name in sorted({n for r in good for n in r["report"] if n.startswith("energy_")}):
        for c in plan["arms"][1:]:
            bu, cu = [], []
            for r in good:
                got = [v for _, v in r["report"].get(name) or []]
                if plan["mode"] == "inrun":
                    blocks = [dict(b, value=v) for b, v in zip(r.get("blocks") or [], got)]
                    who = c["label"] if many else None
                    bu += [b["value"] for b in near_base(blocks, who)]
                    cu += [p[1] for p in block_pairs(blocks, who)]
                elif r["arm"] in (base, c["label"]):
                    (bu if r["arm"] == base else cu).extend(v for v in got if v is not None)
            if bu and cu:
                out.setdefault(name, {})[c["label"]] = D.decide(bu, cu, min_n=dec["min_n"], equiv_pct=dec["equiv_pct"], ci=dec["ci"])
    return out


def rates(rx, per, tail, t0, t1):
    """A running count of the log (draws so far) as growth per unit of a sample's field (frames), between its lines inside the window."""
    pts = []
    for _, t, l in tail.lines:
        m = rx.search(l) if t is not None and t0 <= t < t1 else None
        if m:
            at = [R.num(s.get(per)) for s in tail.samples if s["t"] <= t and R.num(s.get(per)) is not None]
            if at and R.num(m.group(1)) is not None:
                pts.append((at[-1], R.num(m.group(1))))
    return [(b[1] - a[1]) / (b[0] - a[0]) for a, b in zip(pts, pts[1:]) if b[0] > a[0]]


def unsteady(spec, values):
    """Why a run by itself does not count: a state with `steady_pct` that moved inside the window, or could not be read twice."""
    out = []
    for c in spec or []:
        if "steady_pct" in c:
            v = values.get(c["name"])
            if not v:
                out.append("%s could not be read in the window" % c["name"])
            elif max(v["high"] - v["median"], v["median"] - v["low"]) > abs(v["median"]) * float(c["steady_pct"]) / 100.0:
                out.append("%s changed inside the window: %g to %g" % (c["name"], v["low"], v["high"]))
    return out


def crowded(spec, m):
    """Why a run beside other programs does not count: their part of the CPU or the GPU in the window. No recording = not known = does not count."""
    out = []
    for k, key, what in (("max_others_cpu_pct", "others_cpu_pct", "% of a core"), ("max_others_gpu_pct", "others_gpu_pct", "% of the GPU")):
        if spec.get(k) is None:
            continue
        v = m.get(key)
        if v is None:
            out.append("the load of other programs is not known (%s)" % (m.get("unknown") or (key == "others_cpu_pct" and m.get("cpu_unknown")) or "no recording"))
        elif v > float(spec[k]):
            out.append("other programs used %g %s, at most %g is allowed%s" % (v, what, float(spec[k]), "".join(": " + l for l in m.get("lines", []) if ("of a core" if key == "others_cpu_pct" else "of the GPU") in l)[:200]))
    return out


def drop_unlike(runs, spec, base, expect=None):
    """The runs, with those VOID that ran in another state than the good runs of the base (its median)."""
    runs = [dict(r, reasons=list(r["reasons"])) for r in runs]
    for c in spec or []:
        val = lambda r: (r.get("alike") or {}).get(c["name"])
        ref = [val(r)["median"] for r in runs if r["arm"] == base and r["verdict"] == "PASS" and val(r)]
        for r in runs:
            if r["verdict"] != "PASS" or c["name"] in (expect or {}).get(r["arm"], []):
                continue
            v, why = val(r), None
            if not v or not ref:
                why = "%s is not known for this run or for the base" % c["name"]
            else:
                m = D.median(ref)
                off = max(abs(x - m) for x in v.values())
                if off > abs(m) * float(c.get("max_diff_pct", 0)) / 100.0:
                    why = "%s was %g to %g, in the runs of the base %g" % (c["name"], v["low"], v["high"], m)
            if why:
                r["verdict"], r["unlike"] = "VOID", why
                r["reasons"].append("ran in another state: " + why)
    return runs
def started_at(tail, spec, world):
    """The index of the first line that belongs to the started scene: with log:REGEX the ready line itself, for a line has only the time of the sample before it."""
    if (spec or "").startswith("log:"):
        rx = re.compile(spec[4:])
        return next((i for i, x in enumerate(tail.lines) if rx.search(x[2])), len(tail.lines))
    return next((i for i, x in enumerate(tail.lines) if x[1] is not None and x[1] >= world), len(tail.lines))


def looked(where):
    return "" if where == "log" else " (looked %s)" % ("after the start of the scene" if where == "started" else "in the window")


def broken_now(spec, tail, world, a, seen):
    """While the program runs: the `absent` conditions that a line has just broken, as guard_require words them. Only the lines that came since the
    last call are read (`seen` keeps the place of each condition), and each only where it must hold."""
    out = []
    for i, c in enumerate(spec or []):
        where = c.get("where", "log")
        if not c.get("absent") or (where != "log" and world is None):
            continue
        if i not in seen:
            seen[i] = 0 if where == "log" else started_at(tail, a.get("world_ready"), world)
        lines = tail.lines[seen[i]:]
        seen[i] += len(lines)
        if where == "window":
            t0, t1 = world + float(a["window"]["start_s"]), world + float(a["window"]["end_s"])
            lines = [x for x in lines if x[1] is not None and t0 <= x[1] < t1]
        out += [x + looked(where) for x in require_missing([c], [l for _, _, l in lines])]
    return out


def guard_require(spec, tail, world, a):
    """The conditions of `require` that a log does not meet, each read where it must hold. For a run and for a proof."""
    out = []
    for c in spec or []:
        where = c.get("where", "log")
        if where != "log" and world is None:
            out.append("%s: the scene never started, so it cannot be read there" % c["name"])
            continue
        lines = where_lines(where, tail, world, a)
        if where == "window" and not lines:
            out.append("%s: the log has no line in the window" % c["name"])
            continue
        out += [x + looked(where) for x in require_missing([c], lines)]
    return out


def where_lines(where, tail, world, a):
    lines = tail.lines
    if where != "log":
        lines = lines[started_at(tail, a.get("world_ready"), world):]
    if where == "window":
        t0, t1 = world + float(a["window"]["start_s"]), world + float(a["window"]["end_s"])
        lines = [x for x in lines if x[1] is not None and t0 <= x[1] < t1]
    return [l for _, _, l in lines]


def same_values(spec, tail, world, a):
    """{name: captured groups of the last matching line, where the condition must hold} for the `same` conditions that have one."""
    out = {}
    for c in spec or []:
        if not c.get("same") or (c.get("where", "log") != "log" and world is None):
            continue
        lines, rx = where_lines(c.get("where", "log"), tail, world, a), re.compile(c["log"])
        for m in map(rx.search, lines):
            if m:
                out[c["name"]] = list(m.groups())
    return out


def not_the_same(values, first):
    """The `same` conditions of one run that do not give what the first good run of the series gave."""
    return ["condition not met: %s: this run says %s, run %s of the series said %s: not the same place or state, so its figures are not comparable"
            % (n, " ".join(map(str, v)), first[n][1], " ".join(map(str, first[n][0]))) for n, v in values.items() if n in first and first[n][0] != v]


def guard_effects(registry, pairs, tail, world, until):
    """The effect counters (switch, spec) from the ready event to `until`. For a run at its deadline and for a proof."""
    s, lines = cut(tail.samples, world, until + 1), [l for _, t, l in tail.lines if t is None or world <= t <= until + 1]
    out = []
    for n, spec in pairs:
        v, ok, how = R.eval_effect(spec, s, lines)
        shows = "arrived" if R.arrived_only(n, spec) else "acted"
        if not ok and how == "no log line matched":          # said once while loading, after the first sample: it is set up, not shown at work in the scene
            v2, ok2, how2 = R.eval_effect(spec, [], [l for _, t, l in tail.lines if t is not None and t < world])
            if ok2:
                v, ok, how, shows = v2, ok2, how2 + ", before the scene", "arrived"
        out.append({"switch": n, "effect": spec, "value": v, "ok": bool(ok), "how": how, "shows": shows})
    return out


def zero_effects(got, differ):
    """(void, warning) from effect counters. A counter at 0 drops a run only for a switch the arms differ in: there it is what
    is compared. For a switch that is the same in every arm it can be the scene that gives it nothing to do, so it is told."""
    zero = [e for e in got if not e["ok"]]
    text = lambda es: ", ".join("%s (%s)" % (e["switch"], e["effect"]) for e in es)
    mine = [e for e in zero if e["switch"] in differ]
    same = [e for e in zero if e["switch"] not in differ]
    return ("effect counter 0: " + text(mine)) if mine else "", \
        ("effect counter 0 of a switch that is the same in every arm: %s. The comparison stands; whether it acts at all is not shown" % text(same)) if same else ""


def switches_on(registry, env, tail, world):
    """What every switch that is on in this run showed of itself, also those on by default that no arm sets: {acted, arrived, zero, blind: [names]}.
    zero = it has a counter and the counter stood still all run; blind = nothing in the registry could show it."""
    out = {"acted": [], "arrived": [], "zero": [], "blind": []}
    for n in sorted(registry.by_name):
        s = registry.get(n)
        if not s.on(env):
            continue
        got = guard_effects(registry, [(n, e) for e in s.effects], tail, world, 1e18)
        ok = {e["shows"] for e in got if e["ok"]}
        out["blind" if not got else "acted" if "acted" in ok else "arrived" if ok else "zero"].append(n)
    return out


def at_value(samples, field, t):
    for s in samples:
        if s["t"] >= t and R.num(s.get(field)) is not None:
            return R.num(s.get(field))
    return None


def fingerprint(samples, world, adapter, at_override=None):
    metrics = {}
    for f in adapter.get("fingerprint", []):
        at = world + (f.get("at_s", 0.0) if at_override is None else at_override)
        metrics[f["name"]] = at_value(samples, f["field"], at)
    return metrics, label_of(metrics, adapter)


def label_of(metrics, adapter):
    if any(v is None for v in metrics.values()) or not adapter.get("labels"):
        return "unknown"
    reg = R.Registry([], 2)
    env = {k: repr(float(v)) for k, v in metrics.items()}
    for l in adapter["labels"]:
        if reg.holds(l["when"], env):
            return l["label"]
    return "unknown"


def effects(registry, names, env, samples, lines):
    out = []
    for n, spec in registry.effects_of(names, env):
        v, ok, how = R.eval_effect(spec, samples, lines)
        out.append({"switch": n, "effect": spec, "value": v, "ok": bool(ok), "how": how})
    return out


# ---------------------------------------------------------------------------------------------- machine gates
def app_of(a, ctx=None):
    """(exes, pid_files) of the application from the adapter's "app" table."""
    ap = a.get("app") or {}
    pf = [expand([x], ctx or {"adapter_dir": a["_dir"]})[0] for x in ap.get("pid_files", [])]
    return list(ap.get("exe", [])), pf


def quiet_gate(a, log):
    exes, pf = app_of(a)
    q = dict(a["quiet"])
    if q.get("probe_argv"):
        q["probe_argv"] = expand(q["probe_argv"], {"adapter_dir": a["_dir"]})
    try:
        return A.quiet(q, exes, pf, log)
    except A.Busy as x:
        raise EngineError(str(x), 75)


def gpu_alone(a):
    """The spec of the guard, or None where it is off."""
    v = a.get("gpu_alone")
    return None if v is False or a.get("machine") is None else (v or {})


def gpu_gate(a, log):
    """Wait while another program uses the GPU; 75 when it does not end. Asked for by name and not readable = 78."""
    spec = gpu_alone(a)
    if spec is None:
        return
    q, told = a["quiet"], False
    t_end = time.time() + float(q["max_wait_s"])
    while True:
        u, why = runkit_machine.users(2.0)
        if u is None:
            if a.get("gpu_alone"):
                raise EngineError("gpu_alone: who uses the GPU cannot be read (%s)" % why, 78)
            log("GPU-ALONE not checked: %s" % why)
            return
        got = runkit_machine.gpu_taken(u.get("gpu_users", []), spec, sample=True)
        if not got:
            return
        if time.time() >= t_end:
            raise EngineError("another program uses the GPU: %s. Nothing was launched: end it and start again (adapter key gpu_alone)" % ", ".join(got), 75)
        if not told:
            log("GPU not alone: %s; waiting up to %.0f s" % (", ".join(got), float(q["max_wait_s"])))
            told = True
        time.sleep(float(q["interval_s"]))


def beside_reason(got):
    return ["another program used the GPU between launch and end: %s" % ", ".join(got)] if got else []


def hushed(out, window_s):
    """78 when a runkit-hush watches this series with a limit shorter than the window: it would let the builds go on in the middle of it."""
    try:
        with open(os.path.join(out, "engine.log.hush")) as f:
            pid, limit = f.read().split()
        os.kill(int(pid), 0)
        limit = float(limit)
    except (OSError, ValueError):
        return
    if limit < window_s:
        raise EngineError("runkit-hush (pid %s) holds for at most %.0f s and this run is measured for %.0f: nothing was launched. Start it without --max "
                          "(it takes the window from the log) or with --max %.0f" % (pid, limit, window_s, window_s + 30), 78)


def du(path):
    tot = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                tot += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return tot


def disk_gate(a, out, app_dirs):
    d = a["disk"]
    GB = 1024.0 ** 3
    info = {}
    for p in [out] + [os.path.expanduser(x) for x in d.get("paths", [])]:
        if os.path.exists(p):
            free = shutil.disk_usage(p).free / GB
            info[p] = round(free, 1)
            if d.get("min_free_gb") and free < float(d["min_free_gb"]):
                raise EngineError("disk budget: %s has %.1f GB free < %s" % (p, free, d["min_free_gb"]), 78)
    used = (du(out) + sum(du(x) for x in app_dirs if x and os.path.isdir(x))) / GB
    info["experiment_gb"] = round(used, 3)
    if d.get("max_total_gb") and used > float(d["max_total_gb"]):
        raise EngineError("disk budget: the experiment holds %.2f GB > %s" % (used, d["max_total_gb"]), 78)
    return info


# ---------------------------------------------------------------------------------------------- the engine
class Engine:
    def __init__(self, adapter, arms, out, binary=None, base_env=None, mode="auto", repeats=None, echo=True, env_file=None):
        lost = sorted(set((adapter.get("orders") or {}).get("arms") or []) - {x["label"] for x in arms})
        if lost:
            raise EngineError("adapter: orders name arms that are not in the arms table (%s): nobody would get them" % ", ".join(lost), 2)
        self.a, self.arms, self.out = adapter, arms, os.path.abspath(out)
        self.binary, self.base_env = binary, dict(base_env or {})
        self.env_file = env_file                  # where base_env came from: a name given twice is told with both places
        self.mode_req, self.repeats, self.echo = mode, repeats, echo
        self.first_same = {}
        self.registry = R.load(adapter["registry"]) if adapter.get("registry") else R.Registry([], 2)
        os.makedirs(self.out, exist_ok=True)
        self.logf = open(os.path.join(self.out, "engine.log"), "a")
        self.app_dirs = []
        self.base_shots = []                     # the picture folders of the good runs of the base
        self.ran = None                          # when the program itself ran last: (from, to)
        self.before, self.last = None, None      # the state the runs must leave as it was; the last run's (tail, context)

    def log(self, msg):
        line = "%s %s" % (time.strftime("%T"), msg)
        self.logf.write(line + "\n")
        self.logf.flush()
        if self.echo:
            print(line, flush=True)

    def arm_env(self, arm):
        e = dict(self.base_env)
        e.update(arm["env"])
        return e

    @staticmethod
    def env_text(env):
        """THE env file text: one NAME=VALUE per line, sorted. Launch, preflight, prebake and `runkit-experiment env` all use it."""
        return "".join("%s=%s\n" % kv for kv in sorted(env.items()))

    def write_env_file(self, path, arm):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w") as f:
            f.write(self.env_text(self.arm_env(arm)))
        return path

    def arm_ctx(self, arm, env_file, **more):
        c = {"label": arm["label"], "binary": arm["binary"] or self.binary or "", "env_file": env_file,
             "adapter_dir": self.a["_dir"], "out": self.out, "_overrides": arm["env"]}
        c.update(more)
        return c

    def preflight_arm(self, arm, env_file=None):
        """Run the adapter's preflight for this arm with its exact env file. Returns (ok, text)."""
        env_file = self.write_env_file(env_file or os.path.join(self.out, "preflight-%s.env" % arm["label"]), arm)
        b = arm["binary"] or self.binary
        if not b or not os.path.isfile(b):
            return False, "binary %s does not exist (give --binary or a binary column)" % (b or "(none)")
        try:
            r = subprocess.run(expand(self.a["preflight"]["argv"], self.arm_ctx(arm, env_file)), capture_output=True,
                               text=True, timeout=float(self.a["preflight"].get("timeout_s", 300)))
        except (OSError, subprocess.TimeoutExpired) as x:
            return False, "preflight did not run: %s" % x
        return r.returncode == 0, (r.stdout + r.stderr).strip()[-300:]

    def orders_check(self, arm):
        """The adapter's orders.check for this arm, before any launch: a name that the program would refuse a minute into a run. -> faults."""
        o = self.a["orders"]
        env_file = self.write_env_file(os.path.join(self.out, "orders-%s.env" % arm["label"]), arm)
        try:
            r = subprocess.run(expand(o["check"], dict(self.arm_ctx(arm, env_file), file=o["file"])), capture_output=True, text=True,
                               errors="replace", timeout=float(o.get("check_timeout_s", 60)), stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as x:
            return ["the orders could not be checked (orders.check): %s" % x]
        if r.returncode == 0:
            return []
        return ["the orders were refused by orders.check (exit %d): %s" % (r.returncode, " | ".join((r.stdout + r.stderr).strip().splitlines()[-6:])[:600] or "it said nothing")]

    def prebake_arm(self, arm):
        """The adapter's prebake hook for one arm (exact env file); True when it exited 0."""
        pb = self.a["prebake"]
        env_file = self.write_env_file(os.path.join(self.out, "prebake-%s.env" % arm["label"]), arm)
        ctx = self.arm_ctx(arm, env_file)
        penv = dict(os.environ)
        for k, v in (pb.get("env") or {}).items():
            penv[k] = expand([v], ctx)[0]
        argv = expand(pb["argv"], ctx)
        self.log("PREBAKE %s: %s" % (arm["label"], " ".join(argv)))
        logp = os.path.join(self.out, "prebake-%s.out" % arm["label"])
        try:
            with open(logp, "w") as lf:
                r = subprocess.run(argv, env=penv, stdout=lf, stderr=subprocess.STDOUT, timeout=float(pb.get("timeout_s", 14400)))
            rc = r.returncode
        except (OSError, subprocess.TimeoutExpired) as x:
            self.log("PREBAKE %s did not finish: %s" % (arm["label"], x))
            return False
        self.log("PREBAKE %s rc=%d (log %s)" % (arm["label"], rc, logp))
        return rc == 0

    def prepare_arm(self, arm, when=""):
        """Preflight; when it fails and there is a prebake hook, prebake and preflight again. (ok, text)."""
        ok, txt = self.preflight_arm(arm)
        self.log("PREFLIGHT %s%s ok=%s %s" % (when, arm["label"], ok, txt[-200:]))
        if not ok and self.a.get("prebake") and not txt.startswith("binary ") and self.prebake_arm(arm):
            ok, txt = self.preflight_arm(arm)
            self.log("PREFLIGHT (after prebake) %s ok=%s %s" % (arm["label"], ok, txt[-200:]))
        return ok, txt

    def keep_state(self):
        """Write down what every run must leave as it was (state.json); `left` reads it again, also after the engine was killed."""
        pb, ctx = self.a.get("put_back") or {}, self.arm_ctx(self.arms[0], "")
        self.before = L.state([os.path.abspath(os.path.expanduser(x)) for x in expand(pb.get("paths", []), ctx)],
                              [expand(x, ctx) for x in pb.get("argv", [])])
        self.before["lock"] = os.path.abspath(os.path.expanduser(self.a["lock"].get("path") or os.path.join(self.out, "experiment.lock")))
        L.keep_copies(self.out, self.before)
        with open(os.path.join(self.out, "state.json"), "w") as f:
            json.dump(self.before, f, indent=1)

    def preflight_targets(self, mode):
        """Arms whose cache stamp matters: every arm in ABAB, only the base in-run (the candidate is a live flip)."""
        return self.arms if mode == "abab" else self.arms[:1]

    def differing(self):
        base = self.arms[0]
        names = set()
        for arm in self.arms[1:]:
            for n in set(arm["env"]) | set(base["env"]):
                if self.arm_env(arm).get(n) != self.arm_env(base).get(n):
                    names.add(n)
        return sorted(names)

    # -------------------------------------------------------------- static checks and mode
    def plan(self, probe=True):
        ctx = self.a["context"]
        hint = self.a.get("registry_hint")
        prefixes = tuple((self.a.get("binary_names") or {}).get("prefixes") or ())
        gaps = []
        for b in sorted({x["binary"] or self.binary for x in self.arms} - {None}):
            if prefixes and os.path.isfile(b):
                gaps += [(n, b) for n in R.binary_gaps(self.registry, b, prefixes)]
        arms, warnings = [], []
        for arm in self.arms:
            env = self.arm_env(arm)
            f = self.registry.check_arm(env, ctx, touched=list(arm["env"]))
            named = {n for _, n, _ in f}
            for n in sorted(env):
                if prefixes and n.startswith(prefixes) and n not in self.registry and n not in named:
                    f.append(("UNKNOWN", n, "set in the launch environment, not in the switch registry: " + hint))
                s = self.registry.get(n)
                if s is not None and s.status == "UNDOCUMENTED" and s.on(env):
                    f.append(("UNDOCUMENTED", n, "set, but the registry knows it only from the binary (no ledger row, no "
                                                 "effect counter): " + hint))
            if self.a.get("registry"):          # the common list's names too, not only the arm's
                for n in sorted(set(self.base_env) - set(arm["env"])):
                    if n not in self.registry and n not in {x for _, x, _ in f}:
                        f.append(("UNKNOWN", n, "set by %s, not in the switch registry: %s" % (self.env_file or "the common list", hint)))
            f += [("TWICE", n, why) for n, why in PF.given_twice(self.env_file, arm)]
            for n, b in gaps:
                f.append(("UNREGISTERED", n, "in the binary %s, not in the switch registry: %s" % (os.path.basename(b), hint)))
            for n in arm["env"]:
                s = self.registry.get(n)
                if s is not None and s.on(env) and not s.effects:
                    where = s.reader or s.source
                    warnings.append("%s %s: no effect counter (the arm cannot prove the switch acted): add a counter where it "
                                    "is read, %s, then its effects cell (stat:FIELD / delta:FIELD / log:REGEX) in %s"
                                    % (arm["label"], n, where or "reader unknown (runkit-switches inventory --src finds it)",
                                       self.a.get("registry_source") or self.a.get("registry") or "the registry"))
            arms.append({"label": arm["label"], "env": arm["env"], "env_hash": env_hash(env),
                         "binary": arm["binary"] or self.binary, "binary_sha": sha16(arm["binary"] or self.binary),
                         "findings": [{"kind": k, "switch": n, "why": m} for k, n, m in f],
                         "void": bool(f)})
        diff = self.differing()
        why_not = []
        if not self.a.get("control"):
            why_not.append("the adapter has no control channel")
        for n in diff:
            s = self.registry.get(n)
            if s is None:
                why_not.append("%s is not in the registry" % n)
            else:
                if not s.live:
                    why_not.append("%s is not live (no control-channel flip)" % n)
                if s.cache_affecting:
                    why_not.append("%s is cache-affecting (cache_class=%s)" % (n, s.cache_class))
        if len({a["binary_sha"] for a in arms}) > 1:
            why_not.append("the arms use different binaries")
        if len(self.arms) < 2:
            why_not.append("an in-run A/B takes a base and at least one candidate")
        mode = self.mode_req
        if mode == "auto":
            mode = "inrun" if not why_not else "abab"
        elif mode == "inrun" and why_not:
            raise EngineError("in-run A/B refused: " + "; ".join(why_not), 2)
        cache_diff = [n for n in diff if self.registry.get(n) is None or self.registry.get(n).cache_affecting]
        if mode == "abab" and cache_diff and not self.a.get("preflight"):
            for x in arms[1:]:
                x["findings"].append({"kind": "CACHE", "switch": ",".join(cache_diff),
                                      "why": "cache-affecting switch differs and the adapter has no preflight: "
                                             "the arm would compile live"})
                x["void"] = True
        notes = []
        o = self.a.get("orders")
        if o:
            cands = [(x["label"], {}) for x in self.arms[1:]]
            faults, said = PF.orders(o, self.window_s(mode, cands), self.a["max_run_s"])
            notes += said
            for x in arms:
                if x["label"] in o.get("arms", [x["label"]]) or mode == "inrun":
                    mine = list(faults)
                    if not mine and o.get("check") and probe:
                        mine = self.orders_check(next(a for a in self.arms if a["label"] == x["label"]))
                    x["findings"] += [{"kind": "ORDERS", "switch": "-", "why": why} for why in mine]
                    x["void"] = x["void"] or bool(mine)
        if self.a.get("preflight") and probe:
            for arm in self.preflight_targets(mode):
                x = next(p for p in arms if p["label"] == arm["label"])
                ok, txt = self.preflight_arm(arm)          # also for an arm already VOID: every problem is reported at once
                self.log("PREFLIGHT %s ok=%s %s" % (arm["label"], ok, txt[-200:]))
                if ok:
                    continue
                if self.a.get("prebake") and not txt.startswith("binary "):
                    notes.append("%s: preflight failed (%s); the prebake hook will run under the lock" % (arm["label"], txt[-160:]))
                else:
                    x["findings"].append({"kind": "PREFLIGHT", "switch": "-", "why": txt})
                    x["void"] = True
        return {"criteria": self.a.get("_criteria"), "mode": mode, "inrun_refused": why_not, "warnings": warnings, "notes": notes, "registry_hint": hint,
                "registry_findings": any(fi["kind"] in REGISTRY_KINDS for x in arms for fi in x["findings"]), "differing": diff, "cache_affecting_differing": cache_diff,
                "arms": arms, "context": ctx, "row": self.row_disk(mode, arms)}

    def row_disk(self, mode, arms):
        """Will the data disk last the planned runs (adapter disk.min_free_gb, max_total_gb)?"""
        live = sum(1 for x in arms if not x["void"])
        n = (self.repeats or 1) if mode == "inrun" else (self.repeats or int(self.a["decision"]["min_n"])) * live
        per = PF.wrote(runkit_config.home(), self.a.get("_path") or "")
        lines, refused = PF.row(self.a["disk"], [self.out] + list(self.a["disk"].get("paths", [])), n, per, du(self.out))
        return {"runs": n, "lines": lines, "refused": refused}

    # -------------------------------------------------------------- one launch
    def _launch(self, run_dir, arm, env):
        os.makedirs(run_dir, exist_ok=True)
        envf = os.path.join(run_dir, "arm.env")
        with open(envf, "w") as f:
            f.write(self.env_text(env))
        ctx = {"run_dir": run_dir, "label": arm["label"], "binary": arm["binary"] or self.binary or "",
               "env_file": envf, "adapter_dir": self.a["_dir"], "out": self.out, "_overrides": arm["env"]}
        argv = expand(self.a["launch"], ctx)
        penv = dict(os.environ)
        if self.a["env_mode"] in ("process", "both"):
            penv.update(env)
        with open(os.path.join(run_dir, "launch.json"), "w") as f:
            json.dump({"argv": argv, "env_file": envf, "env_mode": self.a["env_mode"], "cwd": run_dir}, f, indent=1)
        with open(os.path.join(run_dir, "reproduce.sh"), "w") as f:
            f.write("#!/bin/bash\n# one command: this arm's launch, same env file and argv (runkit-experiment)\n")
            f.write("cd %s && %s %s\n" % (sh(run_dir), "env $(grep -v '^#' %s | xargs)" % sh(envf)
                                          if self.a["env_mode"] != "file" else "", " ".join(sh(x) for x in argv)))
        out = open(os.path.join(run_dir, "launcher.out"), "w")
        p = subprocess.Popen(argv, env=penv, stdout=out, stderr=subprocess.STDOUT, cwd=run_dir, start_new_session=True)
        return p, ctx

    def _stop(self, p, ctx):
        """Stop one launch. Returns (exit code, notes); notes is non-empty when the stop needed escalation, and the run is then
        VOID. A stop command that exceeds its bound never raises: wait (longer) for the app pid(s) to exit, then SIGTERM, then
        SIGKILL them by pid (never by name pattern), then the launcher's process group; the series continues."""
        notes = []
        if p.poll() is not None:
            return p.returncode, notes
        timed_out = False
        if self.a.get("stop"):
            to = float(self.a.get("stop_cmd_timeout_s", 60))
            try:
                subprocess.run(expand(self.a["stop"]["argv"], ctx), capture_output=True, text=True, timeout=to)
            except subprocess.TimeoutExpired:
                timed_out = True
                notes.append("stop command exceeded %gs" % to)
            except OSError as e:
                timed_out = True
                notes.append("stop command failed: %s" % e)
        else:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except OSError:
                pass
        if timed_out:
            exes, pf = app_of(self.a)
            pids = [x[0] for x in A.running(exes, pf)] if (exes or pf) else []
            t_end = time.time() + float(self.a.get("stop_escalate_wait_s", 120))
            while pids and time.time() < t_end:
                time.sleep(min(1.0, float(self.a.get("poll_s", 0.5))))
                pids = [q for q in pids if A.alive(q)]
            for sig, wait_s in ((signal.SIGTERM, 15.0), (signal.SIGKILL, 5.0)):
                if not pids:
                    break
                for q in pids:
                    try:
                        os.kill(q, sig)
                    except OSError:
                        pass
                    notes.append("app pid %d got %s" % (q, signal.Signals(sig).name))
                t2 = time.time() + wait_s
                while pids and time.time() < t2:
                    time.sleep(0.5)
                    pids = [q for q in pids if A.alive(q)]
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except OSError:
                    pass
        try:
            return p.wait(timeout=float(self.a["stop_grace_s"])), notes
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            notes.append("launcher did not exit in stop_grace_s: process group killed")
            return p.wait(), notes

    def _log_path(self, ctx, run_dir):
        if "{app_run_dir}" in self.a["log"] and self.a.get("app_run_dir_regex"):
            try:
                txt = open(os.path.join(run_dir, "launcher.out"), errors="replace").read()
            except OSError:
                txt = ""
            m = re.search(self.a["app_run_dir_regex"], ANSI.sub("", txt), re.M)
            if not m:
                return None
            ctx["app_run_dir"] = m.group(1)
        return expand([self.a["log"]], ctx)[0]

    def control(self, ctx, assign):
        c = self.a["control"]
        argv = expand(c["argv"], dict(ctx, assign=" ".join("%s=%s" % kv for kv in sorted(assign.items()))))
        if "{assign...}" in c["argv"]:
            i = argv.index("{assign...}")
            argv = argv[:i] + ["%s=%s" % kv for kv in sorted(assign.items())] + argv[i + 1:]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        ok = r.returncode == 0 and (not c.get("ok_regex") or re.search(c["ok_regex"], r.stdout + r.stderr))
        said = (r.stdout + r.stderr).strip()
        if ok and c.get("frame_regex"):
            # the frame the change acts from, as the channel says it; a channel that does not say it did not confirm
            m = re.search(c["frame_regex"], said)
            self.flip_frame = int(m.group(1)) if m else None
            ok = m is not None
        return bool(ok), said[:300]

    def window_s(self, mode, cands):
        """How long one run is measured, from the ready scene to the end."""
        if mode != "inrun":
            return float(self.a["window"]["end_s"])
        i, n = self.a["inrun"], len(cands or [None])
        return float(i["warm_s"]) + float(i["block_s"]) * (2 * int(i["pairs"]) * n + (n > 1))

    def inrun_sides(self, env, cands):
        """{label: what the control channel is told}, "" = the base. Every side names every switch that any candidate sets, so
        nothing of the side before is left in the next one."""
        keys = sorted({k for _, e in cands for k in e})
        base = {k: env.get(k, self._unset(k)) for k in keys}
        return dict([("", base)] + [(l, dict(base, **e)) for l, e in cands])

    def inrun_schedule(self, start, cands):
        """[(t, label or "")]: each candidate block has a base block behind it; the order of the candidates turns round every other round.
        With several candidates a base block stands first, so that each of them has the base on both sides."""
        a, out, t = self.a["inrun"], [], start
        if len(cands) > 1:
            out.append((t, ""))
            t += float(a["block_s"])
        for k in range(int(a["pairs"])):
            for l, _ in cands if k % 2 == 0 else cands[::-1]:
                for side in (l, ""):
                    out.append((t, side))
                    t += float(a["block_s"])
        return out + [(t, None)]

    def run_one(self, idx, arm, mode, cand_env=None, cands=None):
        """One launch. ABAB: the arm for the whole run. In-run: launch as arm (the base), flip to each of `cands` [(label, env)]
        (`cand_env`: the only one) and back.
        The arm is prepared again first: a cache with one stamp holds the setting that was prepared last, not this one's."""
        a = self.a
        cands = cands or ([("cand", cand_env)] if cand_env is not None else [])
        run_dir = os.path.join(self.out, "runs", "%02d-%s" % (idx, arm["label"]))
        env = self.arm_env(arm)
        res = {"format": RUN_FORMAT, "version": 1, "idx": idx, "arm": arm["label"], "mode": mode,
               "env_hash": env_hash(env), "binary_sha": sha16(arm["binary"] or self.binary),
               "binary": arm["binary"] or self.binary, "metric_field": CK.name(a["metric"]), "reasons": [], "verdict": "PASS"}
        res["disk"] = disk_gate(a, self.out, self.app_dirs)
        self.last = None
        if a.get("preflight"):
            ok, txt = self.prepare_arm(arm, "run %d " % idx)
            if not ok:
                os.makedirs(run_dir, exist_ok=True)
                res.update(verdict="VOID", start=time.strftime("%FT%T"), reasons=["not ready before the launch: preflight: %s" % txt])
                self._write_bundle(run_dir, res, None, [])
                self.log("RUN %d %s verdict=VOID %s" % (idx, arm["label"], res["reasons"][0]))
                return res
        res["quiet"] = quiet_gate(a, self.log)
        if a.get("screen") == "on":
            now = runkit_screen.read()
            if not runkit_screen.lit(now):
                os.makedirs(run_dir, exist_ok=True)
                res.update(verdict="VOID", start=time.strftime("%FT%T"), screen={"start": now, "changes": [], "end": now})
                res["reasons"] = [runkit_screen.judged(res["screen"], "on")[0] + "; not launched"]
                self._write_bundle(run_dir, res, None, [])
                self.log("RUN %d %s verdict=VOID %s" % (idx, arm["label"], res["reasons"][0]))
                return res
        want = a.get("power_mode")
        if want:
            now = A.read_applied()
            if now != want:
                os.makedirs(run_dir, exist_ok=True)
                res.update(verdict="VOID", start=time.strftime("%FT%T"), power_applied={"start": now, "changes": [], "end": now, "record": []})
                res["reasons"] = [A.power_judged(res["power_applied"], want)[0] + "; not launched"]
                self._write_bundle(run_dir, res, None, [])
                self.log("RUN %d %s verdict=VOID %s" % (idx, arm["label"], res["reasons"][0]))
                return res
        exes, pf = app_of(a)
        other, t_end = A.running(exes, pf), time.time() + float(a.get("app_exit_wait_s", 120))
        while other and time.time() < t_end:          # the previous run may still be exiting
            time.sleep(min(2.0, float(a["poll_s"])))
            other = A.running(exes, pf)
        if other:
            raise EngineError("the application is already running (pid %d, %s): refusing to start a run beside it"
                              % (other[0][0], other[0][2]), 75)
        gpu_gate(a, self.log)
        hushed(self.out, self.window_s(mode, cands))
        self.log("HUSH-WINDOW %.0f" % self.window_s(mode, cands))
        res["start"] = time.strftime("%FT%T")
        res["before"] = CK.before(self.ran)
        screen = runkit_screen.Watch(self.log)
        power = A.PowerWatch(want, max(0.1, min(2.0, 10 * float(a["poll_s"]))), self.log) if want else None
        p, ctx = self._launch(run_dir, arm, env)
        self.log("RUN %d %s launched pid %d (%s)" % (idx, arm["label"], p.pid, run_dir))
        tail, world, t_wall0 = None, None, time.time()
        follow, gone = PG.Follow(p, exes, pf, t_wall0), None
        rec, rec_why, t_world = None, "", None
        if a.get("machine") is not None:
            # turns of some seconds need rows of one second, or a side holds few rows that lie whole inside it
            rec, rec_why = runkit_machine.record(os.path.join(run_dir, "machine.tsv"), p.pid, a["machine"].get("every_s") or (1 if mode == "inrun" else None))
        win = a["window"]
        touched = [n for n in arm["env"]]
        schedule, flips, effects_done, own = [], [], False, []
        seen, ready_wall, looked_at = {}, None, 0.0
        sides = self.inrun_sides(env, cands) if mode == "inrun" else {}
        orders, told = None, not a.get("orders") or arm["label"] not in a["orders"].get("arms", [arm["label"]])
        try:
            L.now_running(self.out, p.pid, expand(a["stop"]["argv"], ctx) if a.get("stop") else None, run_dir)
            while True:
                time.sleep(float(a["poll_s"]))
                now = time.time()
                if now - looked_at >= 5.0:
                    looked_at = now
                    for x in L.compilers(L.tree(p.pid, own)):
                        if x not in res.setdefault("compilers", []) and len(res["compilers"]) < 20:
                            res["compilers"].append(x)
                            self.log("COMPILER beside run %d: %s" % (idx, x))
                if tail is None:
                    lp = self._log_path(ctx, run_dir)
                    if lp:
                        tail = Tail(lp, a)
                        res["log"] = lp
                        if ctx.get("app_run_dir"):
                            res["app_run_dir"] = ctx["app_run_dir"]
                            self.app_dirs.append(ctx["app_run_dir"])
                if tail is not None:
                    tail.poll(now)
                exited = p.poll() is not None
                follow.find(tail.path if tail is not None and tail.lines else None)
                gone = follow.end()
                if gone and follow.found:       # the launcher may live on for long: the run is over
                    self.log("ENDED run %d: %s" % (idx, PG.words(gone)))
                    break
                broken = broken_now(a.get("require"), tail, world, a, seen) if tail is not None else []
                if broken:          # nothing that comes after can mend it: the rest of the run would be time thrown away
                    res["reasons"] += ["condition not met: " + x for x in broken]
                    self.log("ENDED run %d at its first broken condition: %s" % (idx, broken[0]))
                    break
                if now - t_wall0 > float(a["max_run_s"]):
                    res["reasons"].append("max_run_s %s reached" % a["max_run_s"])
                    break
                if tail is None or not tail.samples:
                    ready_wall = ready_wall or (now if tail is not None and ready_line(tail, a.get("world_ready")) else None)
                    if ready_wall and not exited and now - ready_wall >= float(a["samples_grace_s"]):
                        res["reasons"].append(samples_unfit(tail, a))
                        break
                    if exited:
                        res["reasons"].append("the launcher exited (code %s) before any sample: %s"
                                              % (p.returncode, last_line(os.path.join(run_dir, "launcher.out"))))
                        break
                    continue
                at = tail.app_t(now)
                if world is None:
                    world = world_t(tail, a.get("world_ready"))
                    if world is not None:
                        self.log("WORLD t=%.2f" % world)
                        res["world_wall_s"] = round(now - t_wall0, 2)
                        own = L.tree(p.pid, own)
                        t_world = now
                        if mode == "inrun":
                            schedule = self.inrun_schedule(world + float(a["inrun"]["warm_s"]), cands)
                    elif at - tail.samples[0]["t"] > float(a["world_timeout_s"]) or exited:
                        res["reasons"].append("no world-ready event (%s)" % a.get("world_ready"))
                        break
                    continue
                if not told:
                    if orders is None:
                        orders = Orders(a["orders"], ctx, run_dir)
                        self.log("ORDERS run %d %s" % (idx, a["orders"]["file"]))
                    told, why = orders.look()
                    if why:
                        res["reasons"].append(why)
                        self.log("ENDED run %d: %s" % (idx, why))
                        break
                    if told:
                        self.log("ORDERS run %d all answered" % idx)
                if mode == "abab" and not effects_done and at >= world + float(a["effect_deadline_s"]):
                    eff = guard_effects(self.registry, self.registry.effects_of(touched, env), tail, world, at)
                    res["effects"], effects_done = eff, True
                    for e in eff:
                        self.log("EFFECT %s %s value=%s %s" % (e["switch"], "ok" if e["ok"] else "ZERO", e["value"], e["effect"]))
                    if self._effects_said(res, eff):
                        break
                if mode == "inrun":
                    block = float(a["inrun"]["block_s"])
                    # a flip that came late (a slow control channel) keeps its whole block: the next one waits for it
                    while schedule and at >= max(schedule[0][0], flips[-1]["t"] + flips[-1].get("wait", block) if flips else 0.0):
                        t, side = schedule.pop(0)
                        if side is None:
                            schedule = None
                            break
                        assign, what = sides[side], side or "base"
                        # a line the program says once, as it takes the change, is older than the answer: the arm's lines start here
                        asked = tail.samples[-1]["t"] if tail.samples else tail.app_t(time.time())
                        ok, reply = self.control(ctx, assign)
                        flips.append({"t": tail.app_t(time.time()), "asked": asked, "to": "cand" if side else "base", "label": side or arm["label"], "assign": assign, "ok": ok, "reply": reply})
                        if ok and a["control"].get("frame_regex"):
                            flips[-1]["frame"] = self.flip_frame
                        self.log("FLIP t=%.2f -> %s ok=%s %s" % (flips[-1]["t"], what, ok, reply[:80]))
                        if not ok and side and len(cands) > 1:      # the others go on; the base block behind it puts everything back
                            res.setdefault("void_arms", {})[side] = "control channel did not confirm the flip: %s" % reply
                            schedule = [x for i, x in enumerate(schedule) if x[1] != side and not (i and schedule[i - 1][1] == side)]
                            flips[-1]["wait"] = 0.0                 # no block of its own: the base may follow at once
                            continue
                        if not ok:
                            res["reasons"].append("control channel did not confirm the flip to %s: %s" % (what, reply))
                            schedule = None
                            break
                    if schedule is None:
                        break
                if mode == "abab" and at >= world + float(win["end_s"]) and told:      # a list longer than the window is given to its end
                    break
                if exited:
                    res["reasons"].append("the program exited at t=%.1f before the window ended" % at)
                    break
        finally:
            if orders is not None:
                orders.stop()
                if not told:
                    orders_cut(res["reasons"], orders)
            own = L.tree(p.pid, own)
            gone = follow.end()                                                                     # before our own stop
            res["followed"] = follow.who()
            follow.close()
            ended_by_itself = bool(gone) or p.poll() is not None or bool(exes and not A.running(exes, pf))
            res["screen"] = screen.stop()
            if power:
                res["power_applied"] = power.stop()
            t_stop = time.time()
            rc, stop_notes = self._stop(p, ctx)
            self.ran = (t_wall0, time.time())
            if rec:
                rec_why = runkit_machine.stop(rec)
            res["stop_s"] = round(time.time() - t_stop, 2)
            left = L.wait_gone(own, (a.get("put_back") or {}).get("may_stay", []))
            if not left:
                L.none_running(self.out)
            with open(os.path.join(run_dir, "processes.json"), "w") as f:
                json.dump(own, f)
        if a.get("machine") is not None:            # beside the result, for the reader; what drops a run for it is said by the adapter (crowded, gpu_alone)
            res["machine"] = {"unknown": rec_why} if rec_why else runkit_machine.summary(
                os.path.join(run_dir, "machine.tsv"), t_world, t_stop, exes + list(a["machine"].get("own") or []))
            if mode == "abab" and t_world and not rec_why:
                res["machine"]["window"] = runkit_machine.summary(os.path.join(run_dir, "machine.tsv"), t_world + float(a["window"]["start_s"]),
                                                                  min(t_stop, t_world + float(a["window"]["end_s"])), exes + list(a["machine"].get("own") or []))
            if gpu_alone(a) is not None:       # from the launch on: what holds the GPU while the program loads changes the run too
                life = {"unknown": rec_why} if rec_why else runkit_machine.summary(os.path.join(run_dir, "machine.tsv"), None, t_stop, exes + list(a["machine"].get("own") or []))
                res["gpu_beside"] = runkit_machine.gpu_taken(life.get("gpu_others", []), gpu_alone(a))
                res["reasons"] += beside_reason(res["gpu_beside"])
                if "unknown" in life and a.get("gpu_alone"):
                    res["reasons"].append("whether another program used the GPU is not known (%s)" % life["unknown"])
            for l in res["machine"].get("lines", [])[:3] or (["not recorded: " + res["machine"]["unknown"]] if "unknown" in res["machine"] else []):
                self.log("MACHINE %s" % l)
        if tail is not None:
            tail.poll()
            tail.flush()
        self.last = (tail, ctx)
        res["exit"], res["stop_notes"], res["left"] = rc, stop_notes, left
        for x in left:
            self.log("LEFT run %d: process %d %s still lives after the stop" % (idx, x["pid"], x["name"]))
        res["not_put_back"] = L.moved(self.before) if self.before else []
        for x in res["not_put_back"]:
            self.log("NOT PUT BACK run %d: %s" % (idx, x))
        for n in stop_notes:
            res["reasons"].append("stop escalated: " + n)
        res["world_t"] = world
        res["wall_s"] = round(time.time() - t_wall0, 2)
        if tail is None or not tail.samples:
            res["reasons"].append("no samples (log %s)" % (res.get("log") or "not found: no launcher line matches app_run_dir_regex"))
            if tail is not None and ready_line(tail, a.get("world_ready")):
                res["reasons"] += [x for x in [samples_unfit(tail, a)] if x not in res["reasons"]]
            res["launcher_tail"] = last_lines(os.path.join(run_dir, "launcher.out"), 12)
            for x in res["launcher_tail"]:
                self.log("  | " + x)
        res = self._judge_run(res, tail, mode, env, flips, cands)
        why = CK.attach(res, a["metric"], tail, os.path.join(run_dir, "machine.tsv") if rec and not rec_why else None,
                        (lambda t: t_world + (t - world)) if t_world else None, exes + list((a.get("machine") or {}).get("own") or []))
        self._void(res, [why] if why else [])
        self._crash_guard(res, {p.pid} | {x["pid"] for x in own}, exes + [os.path.basename(res["binary"] or "")], t_wall0, ended_by_itself)
        if gone:                    # the first thing the verdict says: what follows from it is not a finding of its own
            res["program_end"] = gone
            res["verdict"] = "VOID"
            res["reasons"].insert(0, PG.words(gone))
        why, warning = runkit_screen.judged(res["screen"], a.get("screen"))
        self._void(res, [why] if why else [])
        if warning:
            res.setdefault("warnings", []).append(warning)
            self.log("WARNING run %s: %s" % (idx, warning))
        why, warning = A.power_judged(res.get("power_applied"), want)
        self._void(res, [why] if why else [])
        if warning:
            res.setdefault("warnings", []).append(warning)
            self.log("WARNING run %s: %s" % (idx, warning))
        self.log("STATE run %d %s" % (idx, CK.state(res)))
        self._gpu_guard(res, tail, run_dir)
        self._require_guard(res, tail)
        for x in recordings_bad(self.a.get("recordings"), run_dir, res.get("log"), self.a.get("_dir")):
            res["verdict"] = "VOID"
            res["reasons"].append(x)
        if tail is not None and res.get("world_t") is not None:
            res["switches_on"] = on = switches_on(self.registry, env, tail, res["world_t"])
            self.log("SWITCHES on in run %d: acted=%d arrived_only=%d zero=%d blind=%d%s" % (idx, *(len(on[k]) for k in ("acted", "arrived", "zero", "blind")), "; ON AND NEVER ACTED: " + " ".join(on["zero"]) if on["zero"] else ""))
            import runkit_proofs
            for n in runkit_proofs.made_up(self.a):
                if n in on["acted"] + on["arrived"] and n in arm["env"]:
                    self.log("PROOF of %s is made up, and this run shows it for real: runkit-experiment prove %s --good %s --adapter %s" % (n, run_dir, n, self.a.get("_path")))
        self._picture_guard(res, ctx)
        if a.get("alike") and tail is not None and res.get("world_t") is not None:
            t0, t1 = res["world_t"] + float(a["window"]["start_s"]), res["world_t"] + float(a["window"]["end_s"])
            res["alike"] = alike_values(a["alike"], tail, *((t0, t1) if mode == "abab" else (res["world_t"], 1e18)))
            why, values = alike_guard(a, tail, arm["label"], mode, res.get("blocks"), res["alike"])
            res["alike"].update(values)
            self._void(res, why)
        if mode == "inrun" and tail is not None and res.get("blocks"):
            res["settling"], why = settled(a, tail, res["blocks"])
            self.log("SETTLING run %d: %s" % (idx, " ".join("%s=%g s" % kv for kv in sorted(res["settling"].items())) or "blocks too short to tell"))
            self._void(res, why)
        if a.get("_report") and tail is not None and res.get("world_t") is not None:
            res["report"] = reported(a, tail, res, mode)
        if rec and not rec_why and tail is not None and t_world and res.get("world_t") is not None:
            got = energy_told(res, runkit_machine.energy_rows(os.path.join(run_dir, "machine.tsv")), tail, mode, a, lambda t: t_world + (t - world))
            if got:
                res.setdefault("report", {}).update(got)
                self.log("ENERGY run %d: %s" % (idx, "; ".join("%s %s" % (k, " ".join("%s=%.4g" % (s, v) for s, v in rows if v is not None)) for k, rows in got.items())))
        if a.get("machine") is not None and res.get("world_t") is not None:
            self._void(res, crowded(a["machine"], res["machine"].get("window") or res["machine"]))
        if a.get("machine") is not None and res.get("world_t") is not None:
            self._power_guard(res)
        self._write_bundle(run_dir, res, tail, flips)
        PF.record(runkit_config.home(), a.get("_path") or "", du(run_dir) + (du(res["app_run_dir"]) if os.path.isdir(res.get("app_run_dir") or "") else 0))
        self.log("RUN %d %s verdict=%s label=%s metric=%s %s" % (idx, arm["label"], res["verdict"], res.get("label"),
                                                                  (res.get("metric") or {}).get("value"),
                                                                  "; ".join(res["reasons"])))
        return res

    def _crash_guard(self, res, pids, names, since, ended_by_itself):
        """A run whose program crashed says so, with the system's own report, and ends the series."""
        wait = float(os.environ.get("MPK_RUNKIT_CRASH_WAIT", 20)) if ended_by_itself and res["reasons"] else 0.0
        got = CR.find(pids, [n for n in names if n], since, wait)
        if got:
            res["crash"] = got
            res["verdict"] = "VOID"
            res["reasons"].insert(0, CR.words(got))

    def _power_guard(self, res):
        """The power state goes on the run; a run of a machine that was held back does not count (adapter key held_back)."""
        spec = self.a.get("held_back")
        m = res["machine"].get("window") or res["machine"]
        if "unknown" in m:
            return
        res["power"] = pw = dict(runkit_machine.power_of(m), supplies_w=runkit_machine.supplies())
        self.log("POWER run %s mode=%s supplies=%s W system=%s W GPU=%s W %s MHz GPU busy=%s %%" % (res.get("idx"), pw["mode"], "+".join("%g" % x for x in pw["supplies_w"] or []) or "?",
                 *("?" if pw[k] is None else "%.0f" % pw[k] for k in ("system_w", "gpu_w", "gpu_mhz", "gpu_busy_pct"))))
        if spec is False:
            return
        path, key = os.path.join(runkit_config.home(), "power-usual.jsonl"), self.a.get("_path") or ""
        why = runkit_machine.held_back(pw, spec, runkit_machine.usual_rows(path, key))
        if why:
            self._void(res, [why])
        elif runkit_machine.busy_and_calm(pw, spec) and res["verdict"] == "PASS":
            runkit_machine.usual_add(path, key, pw)

    def _effects_said(self, res, got):
        """Put what the effect counters say on the run; true when it drops the run."""
        void, warning = zero_effects(got, set(self.differing()))
        if void:
            res["reasons"].append(void)
        if warning:
            res.setdefault("warnings", []).append(warning)
            self.log("WARNING run %s: %s" % (res.get("idx"), warning))
        return bool(void)

    @staticmethod
    def _void(res, why):
        if why:
            res["verdict"] = "VOID"
            res["reasons"] += why

    def _gpu_guard(self, res, tail, run_dir):
        """A run with GPU errors drew something else: it is dropped (VOID), and says so."""
        spec = self.a.get("gpu_errors")
        lines, out = [l for _, _, l in tail.lines] if tail is not None else [], os.path.join(run_dir, "launcher.out")
        if res.get("log") != out and os.path.isfile(out):
            lines += open(out, errors="replace").read().splitlines()
        n, first = gpu_errors(spec, tail.samples if tail is not None else [], lines)
        if spec or n:
            res["gpu_errors"] = {"n": n, "first": first}
        if n:
            res["verdict"] = "VOID"
            res["reasons"].append("dropped: %d GPU error(s), first: %s" % (n, first))

    def _require_guard(self, res, tail):
        """The conditions the comparison stands on, read back from what the program says it did, not from what it was given."""
        if tail is not None:
            res["disturbs"] = DI.key(DI.said(x[2] for x in tail.lines))
        if not self.a.get("require") or tail is None:
            return
        res["require_missing"] = guard_require(self.a["require"], tail, res.get("world_t"), self.a)
        for x in res["require_missing"]:
            res["verdict"] = "VOID"
            if not any(r.startswith("condition not met: %s:" % x.split(":")[0]) for r in res["reasons"]):
                res["reasons"].append("condition not met: " + x)
        values = same_values(self.a["require"], tail, res.get("world_t"), self.a)
        if values:
            res["same"] = values
            off = not_the_same(values, self.first_same)
            if off:
                self._void(res, off)
            elif res["verdict"] == "PASS":
                for n, v in values.items():
                    self.first_same.setdefault(n, (v, res.get("idx")))

    def _picture_guard(self, res, ctx):
        """`framediff sanity` on the pictures of the run: a speed without a sound picture is no result. What cannot be checked is not sound."""
        spec = self.a.get("picture")
        if not spec or self.last is None:
            return
        shots = expand([spec["shots"]], ctx)[0]
        tool = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "framediff", "bin", "framediff")
        base = self.base_shots if spec.get("against_base") and res["arm"] != self.arms[0]["label"] else []
        argv = [tool if os.path.isfile(tool) else "framediff", "sanity", "--json", shots] + [x for b in base for x in ("--base", b)] + [x for s in spec.get("set", []) for x in ("--set", s)]
        why = None
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=300) if "{" not in shots and os.path.exists(shots) else None
            if r is None:
                why = "there is no picture at %s" % shots
            elif r.returncode not in (0, 1):
                why = "framediff sanity ended with %d: %s" % (r.returncode, r.stderr.strip()[-200:])
            else:
                d = json.loads(r.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired) as x:
            why = "framediff did not run: %s" % x
        if why:
            res["picture"] = {"verdict": "NOT CHECKED", "why": why}
            res["verdict"] = "VOID"
            res["reasons"].append("picture not checked: " + why)
            return
        res["picture"] = {"verdict": d["run"], "shots": len(d["images"]), "against": len(base), "bad": [[i["name"], i["verdict"]] for i in d["images"] if i["verdict"] != "OK"][:8]}
        self.log("PICTURE run %d %s (%d pictures, %s)" % (res["idx"], d["run"], len(d["images"]), "against %d run(s) of the base" % len(base) if base else "each by itself"))
        if not d["run"].startswith("OK") and not (d["run"].startswith("DIFFERS") and spec.get("differs", "warn") == "warn"):
            res["verdict"] = "VOID"
            res["reasons"].append("the picture is broken: %s" % d["run"])
        elif res["arm"] == self.arms[0]["label"] and res["verdict"] == "PASS" and d["run"] == "OK":
            self.base_shots.append(shots)

    def _unset(self, k):
        s = self.registry.get(k)
        return (s.default if s is not None and s.default is not None else "0")

    def _judge_run(self, res, tail, mode, env, flips, cands):
        a = self.a
        f = a["metric"]["field"]
        world = res.get("world_t")
        if tail is None or world is None or not tail.samples:
            res["verdict"] = "VOID"
            return res
        res["fingerprint"], res["label"] = fingerprint(tail.samples, world, a)
        if mode == "abab":
            res["metric"] = window_metric(tail.samples, world + float(a["window"]["start_s"]),
                                          world + float(a["window"]["end_s"]), f)
            if a.get("work"):
                res["work"] = work_value(tail.samples, *res["metric"]["window"], field=a["work"]["field"])
            if "effects" not in res:
                res["effects"] = effects(self.registry, list(res_arm_env(res, self)), env,
                                         cut(tail.samples, world, 1e18), [l for _, t, l in tail.lines if t is None or t >= world])
                self._effects_said(res, res["effects"])
            if res["metric"]["coverage"] < float(a["min_coverage"]):
                res["reasons"].append("coverage %.2f < %s" % (res["metric"]["coverage"], a["min_coverage"]))
        else:
            blocks = []
            for i, fl in enumerate(flips):
                if not fl["ok"]:
                    continue
                t0 = fl["t"] + float(a["inrun"]["settle_s"])
                t1 = flips[i + 1]["t"] if i + 1 < len(flips) else fl["t"] + float(a["inrun"]["block_s"])
                m = window_metric(tail.samples, t0, t1, f, all_samples=tail.samples)
                m["arm"], m["label"] = fl["to"], fl["label"]
                m["asked"] = fl.get("asked")
                if a.get("work"):
                    m["work"] = work_value(tail.samples, t0, t1, a["work"]["field"])
                blocks.append(m)
            res["blocks"] = blocks
            short = [b for b in blocks if b["coverage"] < float(a["min_coverage"])]
            if short:
                res["reasons"].append("%d blocks below coverage %s" % (len(short), a["min_coverage"]))
            void_arms = res.setdefault("void_arms", {})
            exp_blocks = (2 * int(a["inrun"]["pairs"]) * len(cands) + (len(cands) > 1)) if not void_arms else 0
            if len(blocks) < exp_blocks:
                res["reasons"].append("%d of %d blocks ran" % (len(blocks), exp_blocks))
            # effects of each candidate's switches, inside its own blocks only
            res["effects"] = []
            for label, e_env in cands:
                mine = [b["window"] for b in blocks if b["arm"] == "cand" and b["label"] == label]
                cs = [s for w in mine for s in cut(tail.samples, w[0], w[1])]
                settle = float(a["inrun"]["settle_s"])          # a line has the time of the last sample before it: at the block's end it may be the next side's
                said = [(b["window"], b.get("asked")) for b in blocks if b["arm"] == "cand" and b["label"] == label]
                cl = [l for _, t, l in tail.lines if t is not None and any((w[0] - settle if q is None else min(q, w[0] - settle)) <= t < w[1] - min(settle, (w[1] - w[0]) / 2) for w, q in said)]
                got = effects(self.registry, list(e_env), dict(env, **e_env), cs, cl) if label not in void_arms else []
                for e in got:
                    e["arm"] = label
                    self.log("EFFECT %s%s %s value=%s %s" % ("%s: " % label if len(cands) > 1 else "", e["switch"], "ok" if e["ok"] else "ZERO", e["value"], e["effect"]))
                res["effects"] += got
                bad = "effect counter 0 in the candidate blocks: " + ", ".join(e["switch"] for e in got if not e["ok"])
                if any(not e["ok"] for e in got):
                    if len(cands) > 1:
                        void_arms[label] = bad
                    else:
                        res["reasons"].append(bad)
            # what all arms share must have acted too, at any time of the run
            keys = {k for _, e in cands for k in e}
            shared = [n for n in next(x for x in self.arms if x["label"] == res["arm"])["env"] if n not in keys]
            got = guard_effects(self.registry, self.registry.effects_of(shared, env), tail, world, 1e18)
            for e in got:
                self.log("EFFECT (all arms) %s %s value=%s %s" % (e["switch"], "ok" if e["ok"] else "ZERO", e["value"], e["effect"]))
            res["effects"] += got
            self._effects_said(res, got)
            for label, why in void_arms.items():
                self.log("ARM %s VOID in this run: %s" % (label, why))
            if void_arms and len(void_arms) == len(cands):
                res["reasons"].append("no candidate stands: " + "; ".join("%s: %s" % kv for kv in void_arms.items()))
            # the scene must not change during the A/B
            if blocks:
                end_metrics = {x["name"]: last_before(tail.samples, x["field"], blocks[-1]["window"][1])
                               for x in a.get("fingerprint", [])}
                end_label = label_of(end_metrics, a)
                res["fingerprint_end"], res["label_end"] = end_metrics, end_label
                if end_label != res["label"]:
                    res["reasons"].append("scene label changed during the in-run A/B: %s -> %s" % (res["label"], end_label))
        if res["reasons"]:
            res["verdict"] = "VOID"
        return res

    def _write_bundle(self, run_dir, res, tail, flips):
        with open(os.path.join(run_dir, "run.json"), "w") as f:
            json.dump(res, f, indent=1, default=str)
        if tail is not None:
            guards = {(self.a.get(k) or {}).get("field") for k in ("work", "gpu_errors")} - {None}
            fields = ["t"] + sorted({self.a["metric"]["field"]} | {x["field"] for x in self.a.get("fingerprint", [])} | guards)
            with open(os.path.join(run_dir, "samples.tsv"), "w") as f:
                f.write("# runkit.experiment-samples 1\n" + "\t".join(fields + ["arrival"]) + "\n")
                for s in tail.samples:
                    f.write("\t".join(str(s.get(k, "")) for k in fields) + "\t%.3f\n" % s["_arrival"])
        with open(os.path.join(run_dir, "flips.tsv"), "w") as f:
            framed = bool((self.a.get("control") or {}).get("frame_regex"))
            f.write("# runkit.experiment-flips 1\nt\tto\tok\tassign\treply%s\n" % ("\tframe" if framed else ""))
            for fl in flips:
                f.write("%s\t%s\t%s\t%s\t%s%s\n" % (fl["t"], fl["to"], fl["ok"], " ".join("%s=%s" % kv for kv in sorted(fl["assign"].items())),
                                                      fl["reply"].replace("\t", " ").replace("\n", " "), "\t%s" % fl.get("frame", "") if framed else ""))

    # -------------------------------------------------------------- the whole experiment
    def proofs(self):
        import runkit_proofs
        used = {n for arm in self.arms for n in arm["env"] if self.registry.get(n) is not None and self.registry.get(n).on(self.arm_env(arm))}
        return runkit_proofs.check(self.a, self.registry, used)

    def need_proofs(self):
        """No guard may judge that was not seen to judge right. Before the lock, before the plan: nothing starts."""
        bad = [p for p in self.proofs() if not p["ok"]]
        for p in bad:
            self.log("PROOF %s: %s" % (p["guard"], p["why"]))
        if bad:
            raise EngineError("nothing was started: %d guard(s) of the adapter are not proven: %s. Fix: mend the guard, or take a finished run as a proof: runkit-experiment prove RUN --good|--bad NAME --adapter %s"
                              % (len(bad), "; ".join("%s (%s)" % (p["guard"], p["why"]) for p in bad), self.a.get("_path")), 78)

    def run(self):
        with J.Told(self.a):
            return self.run_all()

    def run_all(self):
        self.need_proofs()
        turn = not_my_turn(self.a.get("turns"), os.path.dirname(self.a["_path"]))
        if turn:
            raise EngineError("nothing was started: " + turn, 75)
        if self.a.get("screen") == "on":
            now = runkit_screen.read()
            if not runkit_screen.lit(now):
                raise EngineError("nothing was started: the adapter asks for a lit, unlocked screen: %s" % runkit_screen.words(now), 75)
        want = self.a.get("power_mode")
        if want:
            now = A.read_applied()
            if now != want:
                raise EngineError("nothing was started: the adapter asks for the power mode %s and the applied one is %s (notifyutil -g com.apple.system.highpowermode, "
                                  "lowpowermode). This tool sets no mode" % (want, now), 78)
        plan = self.plan()
        json.dump(plan, open(os.path.join(self.out, "plan.json"), "w"), indent=1)
        for x in plan["arms"]:
            for fi in x["findings"]:
                self.log("ARM-CHECK %s %s %s: %s" % (x["label"], fi["kind"], fi["switch"], fi["why"]))
        for w in plan["warnings"]:
            self.log("WARN " + w)
        if plan["registry_findings"]:
            self.log("HINT " + plan["registry_hint"])
        self.log("MODE %s differing=%s%s" % (plan["mode"], ",".join(plan["differing"]),
                                            (" (in-run refused: %s)" % "; ".join(plan["inrun_refused"])) if plan["mode"] == "abab" and plan["inrun_refused"] else ""))
        for x in plan.get("notes", []):
            self.log("NOTE " + x)
        for x in plan["row"]["lines"]:
            self.log("ROW " + x)
        runs = []
        if plan["row"]["refused"]:
            raise EngineError("nothing was started: the data disk will not last the row: " + plan["row"]["refused"], 78)
        if plan["arms"][0]["void"] or all(x["void"] for x in plan["arms"][1:]):
            self.log("STATIC VOID: nothing runs")
            return self.finish(plan, runs)
        exes, pf = app_of(self.a)
        lk = self.a["lock"].get("path") or os.path.join(self.out, "experiment.lock")
        try:
            lock = A.AppLock(lk, exes, pf, wait_s=self.a["lock"].get("wait_s", 3600), poll_s=min(1.0, float(self.a["poll_s"])),
                             label="runkit-experiment %s" % self.out, log=self.log)
            lock.__enter__()
        except A.Busy as x:
            raise EngineError("lock: %s" % x, 75)
        ended = None
        try:
            self.keep_state()
            if self.a.get("preflight"):
                for arm in self.preflight_targets(plan["mode"]):
                    x = next(p for p in plan["arms"] if p["label"] == arm["label"])
                    if x["void"]:
                        continue
                    ok, txt = self.prepare_arm(arm)
                    if not ok:
                        x["findings"].append({"kind": "PREFLIGHT", "switch": "-", "why": txt})
                        x["void"] = True
            if plan["mode"] == "inrun":
                # only what differs is told to the running program: the settings all arms share were given at the start, and need not be live
                cands = [(x["label"], {k: v for k, v in x["env"].items() if k in plan["differing"]}) for x, p in zip(self.arms[1:], plan["arms"][1:]) if not p["void"]]
                todo = [(self.arms[0], "inrun", cands)] * (self.repeats or 1)
            else:
                void = {x["label"] for x in plan["arms"] if x["void"]}
                todo = []
                for k in range(self.repeats or int(self.a["decision"]["min_n"])):
                    order = self.arms if k % 2 == 0 else list(reversed(self.arms))   # ABBA..: no fixed position
                    todo += [(arm, "abab", None) for arm in order if arm["label"] not in void]
            out = set()                                   # arms that will not run again
            for arm, mode, cands in todo:
                if arm["label"] in out:
                    continue
                turn = not_my_turn(self.a.get("turns"), os.path.dirname(self.a["_path"]))
                if turn:
                    ended = "after run %d of %d: %s" % (len(runs), len(todo), turn)
                    self.log("SERIES ENDED " + ended)
                    break
                runs.append(self.run_one(len(runs), arm, mode, cands=cands))
                ended = self._go_on(runs, out, len(todo))
                if ended:
                    self.log("SERIES ENDED " + ended)
                    break
        finally:
            lock.__exit__()
        return self.finish(plan, runs, ended)

    def _go_on(self, runs, out, planned):
        """After a run: None = go on, else why the series ends. One arm that fails the same way again while another arm has
        passed is left out (`out`), and the others go on as long as there is a base and a candidate."""
        r = runs[-1]
        if r.get("not_put_back"):
            return "after run %d of %d: it did not put back what it changed, the next run would start from another state: %s" % (
                len(runs), planned, "; ".join(r["not_put_back"]))
        if r.get("crash"):
            return "after run %d of %d: %s" % (len(runs), planned, CR.words(r["crash"]))
        limit = int(self.a["stop_after_void"])
        if r["verdict"] == "PASS" or not limit:
            return None
        for why in r["reasons"]:
            same = [x for x in runs if x["verdict"] != "PASS" and reason_key(why) in map(reason_key, x["reasons"])]
            if len(same) < limit:
                continue
            arms = {x["arm"] for x in same}
            if len(arms) == 1 and any(x["verdict"] == "PASS" and x["arm"] != r["arm"] for x in runs):
                out.add(r["arm"])
                self.log("ARM %s LEFT OUT from here: void %d times for one reason: %s" % (r["arm"], len(same), why))
                if r["arm"] != self.arms[0]["label"] and any(x["label"] not in out for x in self.arms[1:]):
                    return None
            return "after run %d of %d: %d runs void for one same reason: %s" % (len(runs), planned, len(same), why)
        return None

    def finish(self, plan, runs, ended=None):
        v = judge(plan, runs, self.a)
        if ended:
            v["ended_early"] = ended
            v.setdefault("guards", []).append("series ended " + ended)
            v["unknowns"].append("series ended " + ended)
        v["experiment"]["out"] = self.out
        json.dump(v, open(os.path.join(self.out, "verdict.json"), "w"), indent=1, default=str)
        for g in v.get("guards", []):
            self.log("GUARD " + g)
        return v


def res_arm_env(res, eng):
    arm = next(a for a in eng.arms if a["label"] == res["arm"])
    return arm["env"]


def last_line(path):
    try:
        lines = [l.strip() for l in open(path, errors="replace").read().splitlines() if l.strip()]
    except OSError:
        return "(no output)"
    return lines[-1][:200] if lines else "(no output)"


def last_lines(path, n):
    try:
        with open(path, errors="replace") as f:
            return [ANSI.sub("", l.rstrip())[:200] for l in f if l.strip()][-n:]
    except OSError:
        return []


def reason_key(why):
    """One reason in two runs: without numbers, paths and what is quoted from the log."""
    return re.sub(r"0x[0-9a-fA-F]+|-?[0-9]+(\.[0-9]+)?", "#", re.sub(r"(?<![\w.])/[^\s:;,)]+", "PATH", why))


def last_before(samples, field, t):
    for s in reversed(samples):
        if s["t"] <= t and R.num(s.get(field)) is not None:
            return R.num(s.get(field))
    return None


def sh(x):
    return "'" + str(x).replace("'", "'\\''") + "'"


def not_my_turn(spec, base):
    """People and agents take turns by files (one each, the owner in its name). -> whose turn it is instead of mine, or ""."""
    if not spec:
        return ""
    if not isinstance(spec, dict) or not isinstance(spec.get("files"), str) or set(spec) - {"files", "mine"}:
        raise EngineError("adapter turns: wants {\"files\": GLOB, \"mine\": NAME}, got %r" % (spec,))
    mine = os.environ.get("MPK_RUNKIT_TURN") or spec.get("mine")
    other = []
    for p in sorted(glob.glob(os.path.join(base, os.path.expanduser(spec["files"])))):
        if os.path.basename(p) != mine:
            other.append("%s (%s)" % (p, last_line(p)))
    return "it is somebody else's turn: %s; wait until the file is gone, or say which one is yours with turns.mine or MPK_RUNKIT_TURN" % "; ".join(other) if other else ""


# ---------------------------------------------------------------------------------------------- the verdict
def _prov(arm_plan, runs, label, n, cov, unit, source):
    return {"binary_sha": arm_plan["binary_sha"], "env_hash": arm_plan["env_hash"], "label": label, "n": n,
            "coverage_min": cov, "unit": unit, "source": source,
            "runs": [r["idx"] for r in runs]}


def drop_disturbed(runs, base):
    """A run whose own measuring changed the order or the cost of the work (`disturbs=` in its log) is not compared with one measured in another way."""
    want = next((r["disturbs"] for r in runs if r["arm"] == base and r["verdict"] == "PASS" and "disturbs" in r), None)
    out = []
    for r in runs:
        if want is not None and r["verdict"] == "PASS" and r.get("disturbs", want) != want:
            r = dict(r, verdict="VOID", reasons=r["reasons"] + ["its measuring changed %s, that of the base %s: not comparable" % (r["disturbs"] or "nothing", want or "nothing")])
        out.append(r)
    return out


def judge(plan, runs, a):
    """Decision over the run results: per candidate arm against the base, inside one scene label only."""
    dec = a["decision"]
    unit = CK.unit(a["metric"])
    field = CK.name(a["metric"])
    base = plan["arms"][0]
    comps, unknowns, guards = [], [], []
    work = a.get("work")
    runs = drop_disturbed(runs, base["label"])
    if any(r.get("disturbs") and r["verdict"] == "PASS" for r in runs):
        guards.append("WARN the runs were measured in a way that changes %s: the arms compare with each other, no figure here is that of play" % ", ".join(sorted({r["disturbs"] for r in runs if r.get("disturbs")})))
    runs = drop_unlike(runs, a.get("alike"), base["label"], a.get("_expect"))
    for arm in plan["arms"]:
        mine = [r["switches_on"] for r in runs if r["arm"] == arm["label"] and r.get("switches_on")]
        for k, text in (("zero", "ON AND NEVER ACTED (its counter stood at 0 in every run)"), ("arrived", "arrived only: the log shows the setting, nothing shows that it acted")):
            names = [n for n in (mine[0][k] if mine else []) if all(n in m[k] for m in mine) and (k == "zero" or n in arm["env"])]
            if names:
                guards.append("WARN %s: %s: %s" % (arm["label"], " ".join(names), text))
    held = {}
    for r in runs:
        for x in (r.get("quiet") or {}).get("held_up_by") or []:
            k = (x["program"], x["folder"])
            held[k] = held.get(k, 0.0) + x["seconds"]
    if held:
        guards.append("WARN the runs waited %.0f s in all for a quiet machine; among those over the limit: %s" % (sum((r.get("quiet") or {}).get("waited_s") or 0 for r in runs), "; ".join(
            "%s%s %.0f s" % (k[0], " in " + k[1] if k[1] else "", s) for k, s in sorted(held.items(), key=lambda x: -x[1])[:4])))
    guards += runkit_screen.lines(runs, a.get("screen"))
    for r in runs:
        if r.get("unlike"):
            guards.append("run %s (%s) dropped, it ran in another state: %s" % (r["idx"], r["arm"], r["unlike"]))
    bad_gpu = [r for r in runs if (r.get("gpu_errors") or {}).get("n")]
    for r in bad_gpu:
        guards.append("run %s (%s) dropped: %d GPU error(s)" % (r["idx"], r["arm"], r["gpu_errors"]["n"]))
    for r in runs:
        for x in r.get("require_missing") or []:
            guards.append("run %s (%s) dropped, condition not met: %s" % (r["idx"], r["arm"], x))
        pic = (r.get("picture") or {}).get("verdict", "OK")
        if pic != "OK":
            guards.append("%s run %s (%s), picture: %s" % ("WARN" if r["verdict"] == "PASS" else "dropped", r["idx"], r["arm"], pic))
        for x in r.get("left") or []:
            guards.append("WARN run %s (%s) left a process: %d %s" % (r["idx"], r["arm"], x["pid"], x["name"]))
    dropped = " (%d run(s) dropped for GPU errors)" % len(bad_gpu) if bad_gpu else ""

    def guard_work(cand, where, bu, cu):
        """The work check of one comparison (inside one label): (info, refusal text or None)."""
        w = D.work_check(bu, cu, work["max_diff_pct"])
        w["field"] = work["field"]
        text = "%s%s: work counter %s, %s" % (cand, " label %s" % where if where else "", work["field"], w["why"])
        if not w["ok"]:
            if work["action"] == "warn":
                guards.append("WARN the arms did different work, %s" % text)
                return w, None
            guards.append("refused, the arms did different work: %s" % text)
            return w, "the arms did different work: %s" % text
        if w["spread_pct"] > work["max_diff_pct"]:
            guards.append("WARN %s: %s differs by %.1f %% between units of one arm" % (cand, work["field"], w["spread_pct"]))
        return w, None
    for c in plan["arms"][1:]:
        comp = {"base": base["label"], "cand": c["label"]}
        if base["void"] or c["void"]:
            comp.update(decision="VOID", verdict="VOID",
                        why="static check: " + "; ".join("%s %s %s" % (f["kind"], f["switch"], f["why"])
                                                       for f in base["findings"] + c["findings"]))
            comps.append(comp)
            continue
        if plan["mode"] == "inrun":
            good = [r for r in runs if r["verdict"] == "PASS"]
            many = len(plan["arms"]) > 2
            good = [r for r in good if c["label"] not in r.get("void_arms", {})]
            pairs = [p for r in good for p in block_pairs(r.get("blocks", []), c["label"] if many else None)]
            # several candidates: each against the base blocks at its own two sides, not against those of the whole run
            bu = [b["value"] for r in good for b in near_base(r.get("blocks", []), c["label"] if many else None)]
            cu = [p[1] for p in pairs]
            labels = sorted({r["label"] for r in good})
            if len(labels) > 1:
                comp.update(decision="VOID", verdict="VOID", why="in-run runs with different scene labels %s" % labels)
                comps.append(comp)
                continue
            lab = labels[0] if labels else None
            d = D.decide(bu, cu, min_n=dec["min_n"], equiv_pct=dec["equiv_pct"], ci=dec["ci"])
            if lab == "unknown" and d["verdict"] != "VOID":
                unknowns.append("scene label unknown (fingerprint metrics missing or no label matched); in-run A/B "
                                "is still same-scene")
            covs = [b["coverage"] for r in good for b in r.get("blocks", [])]
            src = "median of %s per in-run block (settle %ss, block %ss)" % (field, a["inrun"]["settle_s"], a["inrun"]["block_s"])
            comp.update(d, label=lab, unit="blocks",
                        provenance={"base": _prov(base, good, lab, len(bu), min(covs) if covs else None, unit, src),
                                    "cand": _prov(c, good, lab, len(cu), min(covs) if covs else None, unit, src)})
            if pairs:                                 # each block against the mean of the base at its sides: heat drifts slowly, so it falls out
                pct = sorted(100.0 * (x / b - 1.0) for b, x in pairs if b)
                if pct:
                    comp["beside_base"] = {"n": len(pct), "median_pct": round(D.median(pct), 3), "low_pct": round(pct[0], 3), "high_pct": round(pct[-1], 3)}
            comp["clock"], other_clock = CK.beside(a["metric"], [b for r in good for b in near_base(r.get("blocks", []), c["label"] if many else None)],
                                                   [b for r in good for b in r.get("blocks", []) if b["arm"] == "cand" and b["value"] is not None and (not many or b["label"] == c["label"])])
            if other_clock and d["decision"] != "VOID":
                for k in D.FIGURES:
                    comp.pop(k, None)
                comp.update(decision="VOID", verdict="VOID", why=other_clock)
                guards.append("refused, two clocks: %s: %s" % (c["label"], other_clock))
            if not good:
                comp["why"] = "no valid in-run: " + "; ".join([r2 for r in runs for r2 in r["reasons"]] + [r["void_arms"][c["label"]] for r in runs if c["label"] in r.get("void_arms", {})])
            if work and good:
                wb = [b.get("work") for r in good for b in near_base(r.get("blocks", []), c["label"] if many else None)]
                wc = [b.get("work") for r in good for b in r.get("blocks", []) if b["arm"] == "cand" and b["value"] is not None and (not many or b["label"] == c["label"])]
                comp["work"], refusal = guard_work(c["label"], lab, wb, wc)
                if refusal:
                    for k in D.FIGURES:
                        comp.pop(k, None)
                    comp.update(decision="VOID", verdict="VOID", why=refusal)
            comps.append(comp)
            continue
        br = [r for r in runs if r["arm"] == base["label"] and r["verdict"] == "PASS"]
        cr = [r for r in runs if r["arm"] == c["label"] and r["verdict"] == "PASS"]
        labels = sorted({r["label"] for r in br} | {r["label"] for r in cr})
        per = []
        for lab in labels:
            if lab == "unknown":
                continue
            bu = [r["metric"]["value"] for r in br if r["label"] == lab]
            cu = [r["metric"]["value"] for r in cr if r["label"] == lab]
            d = D.decide(bu, cu, min_n=dec["min_n"], equiv_pct=dec["equiv_pct"], ci=dec["ci"])
            src = "median of %s over world+%s..%ss per run" % (field, a["window"]["start_s"], a["window"]["end_s"])
            covb = [r["metric"]["coverage"] for r in br if r["label"] == lab]
            covc = [r["metric"]["coverage"] for r in cr if r["label"] == lab]
            d.update(label=lab, provenance={
                "base": _prov(base, [r for r in br if r["label"] == lab], lab, len(bu), min(covb) if covb else None, unit, src),
                "cand": _prov(c, [r for r in cr if r["label"] == lab], lab, len(cu), min(covc) if covc else None, unit, src)})
            d["clock"], other_clock = CK.beside(a["metric"], [r["metric"] for r in br if r["label"] == lab], [r["metric"] for r in cr if r["label"] == lab])
            if other_clock and d["decision"] != "VOID":
                d.update(decision="VOID", verdict="VOID", why=other_clock, refused="clock")
                guards.append("refused, two clocks: %s: %s" % (c["label"], other_clock))
            if work and bu and cu:
                d["work"], refusal = guard_work(c["label"], lab, [r.get("work") for r in br if r["label"] == lab],
                                                [r.get("work") for r in cr if r["label"] == lab])
                if refusal:
                    d.update(decision="VOID", verdict="VOID", why=refusal, refused="work")
            per.append(d)
        counts = {lab: [sum(1 for r in br if r["label"] == lab), sum(1 for r in cr if r["label"] == lab)] for lab in labels}
        judged = [d for d in per if d["decision"] != "VOID"]
        refused = [d for d in per if d.get("refused")]
        if refused:                                   # one label with different work refuses the whole comparison
            comp.update(decision="VOID", verdict="VOID", why="; ".join(d["why"] for d in refused) + dropped,
                        per_label=per, runs_per_label=counts)
        elif not judged:
            why = "no scene label with n >= %d on both arms (cross-label comparison refused); runs per label " \
                  "[base, cand]: %s" % (dec["min_n"], counts)
            if not br or not cr:
                why = "no valid runs on %s" % ("both arms" if not br and not cr else ("the base" if not br else "the candidate"))
            comp.update(decision="VOID", verdict="VOID", why=why + dropped, per_label=per, runs_per_label=counts)
            if len(per) == 1 and per[0].get("delta") is not None:      # the figures are shown, and they are no verdict
                comp.update({k: per[0].get(k) for k in D.FIGURES + ("n_base", "n_cand", "provenance", "clock")}, why=per[0]["why"] + dropped)
        else:
            words = [d["verdict"] for d in judged]
            decs = sorted({d["decision"] for d in judged})
            comp.update(decision=decs[0] if len(decs) == 1 else "MIXED:" + ",".join(decs),
                        verdict="VOID" if "VOID" in words or len(decs) > 1 else words[0],
                        per_label=per, runs_per_label=counts, label=",".join(d["label"] for d in judged))
            if len(judged) == 1:
                for k in D.FIGURES + ("risk", "n_base", "n_cand", "why", "provenance", "clock", "work"):
                    if k != "work" or work:
                        comp[k] = judged[0].get(k)
        if J.no_speed(a) and comp["decision"] != "VOID":
            comp = {k: v for k, v in comp.items() if k in ("base", "cand", "n_base", "n_cand", "label", "runs_per_label")}
            comp.update(decision="NOT JUDGED", verdict="PASS", why="the experiment judges the %s: other jobs ran beside it, its times say nothing" % a["judges"])
        comps.append(comp)
    many = sum(x["decision"] in ("FASTER", "SLOWER") or "sees" in x for x in comps)
    if many > 1:                                       # each comparison takes the risk by itself
        guards.append("WARN %d candidates, each judged at a risk of %g %%: the chance that at least one equal one is called faster or slower is up to %.0f %%" % (
            many, 100 * (1 - dec["ci"]), 100 * (1 - dec["ci"] ** many)))
    words = [x["verdict"] for x in comps]
    overall = "VOID" if not words or "VOID" in words else ("FAIL" if "FAIL" in words else "PASS")
    numbers = []
    for x in comps:
        for k in ("median_base", "median_cand", "delta", "ci_lo", "ci_hi"):
            if x.get(k) is not None:
                side = "base" if k == "median_base" else "cand"
                numbers.append({"name": "%s.%s" % (x["cand"], k), "value": round(x[k], 4), "unit": unit,
                                "provenance": x["provenance"][side]})
    runs_void = [r for r in runs if r["verdict"] != "PASS"]
    if runs_void:
        unknowns.append("%d of %d runs VOID (see runs[].reasons)" % (len(runs_void), len(runs)))
    unknowns.extend(guards)
    out = {"format": VERDICT_FORMAT, "version": 1,
            "experiment": {"adapter": a.get("name"), "adapter_path": a.get("_path"), "mode": plan["mode"],
                           "context": plan["context"], "differing": plan["differing"], "metric": a["metric"],
                           "inrun_refused": plan["inrun_refused"]},
            "arms": plan["arms"], "comparisons": comps, "numbers": numbers, "unknowns": unknowns,
            "runs": [{k: r.get(k) for k in ("idx", "arm", "verdict", "label", "metric", "reasons", "env_hash", "binary_sha",
                                            "world_t", "fingerprint", "effects", "exit", "app_run_dir", "blocks", "left", "not_put_back", "picture", "alike", "switches_on") + tuple(k for k in ("warnings", "machine", "power", "same", "compilers", "screen", "power_applied", "settling", "disturbs") if r.get(k))} for r in runs],
            "states": [{"run": r.get("idx"), "arm": r.get("arm"), "state": CK.state(r)} for r in runs],
            "verdict": overall, "n": sum(1 for r in runs if r["verdict"] == "PASS")}
    findings = []
    for r in runs:
        got = C.base_change(r.get("blocks") or [], dec["equiv_pct"]) if plan["mode"] == "inrun" else None
        if got:
            text = "the base changed at flip %d%s: %s went from %g to %g %s (%+.1f %%) and did not come back" % (
                got["flip"], ", after arm %s" % got["after"] if got["after"] else "", field, got["before"], got["now"], unit, got["pct"])
            findings.append(dict(got, run=r["idx"], text=text))
            guards.append("FINDING run %s: %s" % (r["idx"], text))
            unknowns.append(text)
    if findings:
        out["findings"] = findings
    seen = {}
    for r in runs:
        for name, rows in (r.get("report") or {}).items():
            for arm, v in rows:
                if v is not None:
                    seen.setdefault(name, {}).setdefault(arm, []).append(v)
    if seen:
        out["report"] = {name: {arm: round(D.median(v), 3) for arm, v in per.items()} for name, per in seen.items()}
    energy = energy_judged(plan, runs, dec)
    if energy:
        out["energy"] = energy
    if plan.get("criteria"):
        out["criteria"] = plan["criteria"]
    if guards:
        out["guards"] = guards
    return out


GUARD_REASONS = re.compile(r"^(condition not met: |effect counter 0|dropped: |other programs used |the load of other programs is not known)| changed inside the window: | could not be read in the window$")


def judge_again(out, adapter):
    """A series whose guards were wrong and whose data is sound, judged once more with a mended (and proven) adapter from the logs. A run that is VOID for
    another reason than a guard stays so. The first verdict and the first judgement of each run are kept as they are. -> the new verdict"""
    import runkit_proofs
    with open(os.path.join(out, "plan.json")) as f:
        plan = json.load(f)
    reg = R.load(adapter["registry"]) if adapter.get("registry") else R.Registry([], 2)
    bad = [p for p in runkit_proofs.check(adapter, reg, {n for x in plan["arms"] for n in x["env"] if reg.get(n) is not None and reg.get(n).on(x["env"])}) if not p["ok"]]
    if bad:
        raise EngineError("not judged again: guards without proof: " + "; ".join("%s (%s)" % (p["guard"], p["why"]) for p in bad), 78)
    n = 1
    while os.path.exists(os.path.join(out, "verdict-%d.json" % n)):
        n += 1
    runs, rows, rd, first_same = [], [], os.path.join(out, "runs"), {}
    for d in sorted(os.listdir(rd)) if os.path.isdir(rd) else []:
        p = os.path.join(rd, d, "run.json")
        if not os.path.isfile(p):
            continue
        with open(p) as f:
            old = json.load(f)
        new, note = dict(measured_again(old, adapter)), ""
        if not old.get("log") or not os.path.isfile(old["log"]):
            note = "its log is gone: the first judgement stands"
        elif old.get("world_t") is None:
            note = "the scene never started: the first judgement stands"
        else:
            t, w = parse_log_file(old["log"], adapter), old["world_t"]
            reasons = [x for x in old["reasons"] if not GUARD_REASONS.search(x)]
            env = R.env_file(os.path.join(rd, d, "arm.env")) if os.path.isfile(os.path.join(rd, d, "arm.env")) else {}
            arm = next((x for x in plan["arms"] if x["label"] == old["arm"]), {"env": {}})
            if old["mode"] == "abab":
                m = window_metric(t.samples, w + float(adapter["window"]["start_s"]), w + float(adapter["window"]["end_s"]), adapter["metric"]["field"])
                new["metric"] = m
                why = CK.attach(dict(new, blocks=None), adapter["metric"], t)
                reasons = [x for x in reasons if "clock is not known for" not in x] + ([why] if why else [])
                reasons = [x for x in reasons if not x.startswith("coverage ")] + (["coverage %.2f < %s" % (m["coverage"], adapter["min_coverage"])] if m["coverage"] < float(adapter["min_coverage"]) else [])
                if adapter.get("work"):
                    new["work"] = work_value(t.samples, *m["window"], field=adapter["work"]["field"])
                new["effects"] = guard_effects(reg, reg.effects_of(list(arm["env"]), env), t, w, w + float(adapter["effect_deadline_s"]))
                envs = [x.get("env", {}) for x in plan["arms"]]
                differ = {n for x in envs for n in set(x) | set(envs[0]) if x.get(n) != envs[0].get(n)}
                void, warning = zero_effects(new["effects"], differ)
                reasons += [void] if void else []
                new["warnings"] = [warning] if warning else []
            else:
                reasons += [x for x in old["reasons"] if x.startswith("effect counter 0")]          # read block by block in the run
            why_screen = runkit_screen.judged(old.get("screen"), adapter.get("screen"))[0]
            reasons = [x for x in reasons if not x.startswith(runkit_screen.NOT_READ)] + ([why_screen] if why_screen else [])
            why_power = A.power_judged(old.get("power_applied"), adapter.get("power_mode"))[0]
            reasons = [x for x in reasons if not x.startswith(A.POWER_ASKED)] + ([why_power] if why_power else [])
            new["require_missing"] = guard_require(adapter.get("require"), t, w, adapter)
            reasons += ["condition not met: " + x for x in new["require_missing"]]
            new["same"] = same_values(adapter.get("require"), t, w, adapter)
            off = not_the_same(new["same"], first_same)
            reasons += off
            if not off and not reasons:
                for n, v in new["same"].items():
                    first_same.setdefault(n, (v, old.get("idx")))
            # The driver's errors count without a guard in the adapter.
            lines, lo = [l for _, _, l in t.lines], os.path.join(rd, d, "launcher.out")
            if os.path.isfile(lo) and lo != old["log"]:
                with open(lo, errors="replace") as f:
                    lines += f.read().splitlines()
            k, first = gpu_errors(adapter.get("gpu_errors"), t.samples, lines)
            if adapter.get("gpu_errors") or k:
                new["gpu_errors"] = {"n": k, "first": first}
            if k:
                reasons.append("dropped: %d GPU error(s), first: %s" % (k, first))
            if adapter.get("alike") and (old["mode"] == "abab" or new.get("blocks")):
                new["alike"] = alike_values(adapter["alike"], t, *(new["metric"]["window"] if old["mode"] == "abab" else (w, 1e18)))
                why_alike, values = alike_guard(adapter, t, old["arm"], old["mode"], new.get("blocks"), new["alike"])
                new["alike"].update(values)
                reasons += why_alike
            if old["mode"] == "inrun" and new.get("blocks"):
                new["settling"], late = settled(adapter, t, new["blocks"])
                reasons = [x for x in reasons if not x.startswith("not settled: ")] + late
            if adapter.get("_report"):
                new["report"] = dict({k: v for k, v in (old.get("report") or {}).items() if k.startswith("energy_")}, **reported(adapter, t, new, old["mode"]))
            if adapter.get("machine") is not None:
                m = old.get("machine") or {"unknown": "no recording"}
                reasons += crowded(adapter["machine"], m.get("window") or m)
                if gpu_alone(adapter) is not None:
                    reasons += beside_reason(old.get("gpu_beside"))
            new["reasons"], new["verdict"] = reasons, "VOID" if reasons else "PASS"
            new["fingerprint"], new["label"] = fingerprint(t.samples, w, adapter)
        with open(os.path.join(rd, d, "run-again-%d.json" % n), "w") as f:
            json.dump(new, f, indent=1, default=str)
        runs.append(new)
        rows.append({"idx": old["idx"], "arm": old["arm"], "was": old["verdict"], "was_reasons": old["reasons"], "is": new["verdict"], "reasons": new["reasons"], "note": note})
    v = judge(plan, runs, adapter)
    v["experiment"]["out"] = os.path.abspath(out)
    first = os.path.join(out, "verdict.json")
    was = None
    if os.path.isfile(first):
        with open(first) as f:
            was = json.load(f)["verdict"]
        os.rename(first, os.path.join(out, "verdict-%d.json" % n))
    v["judged_again"] = {"time": time.strftime("%FT%T"), "adapter_sha": sha16(adapter["_path"]), "was": was, "was_file": "verdict-%d.json" % n, "runs": rows}
    v["unknowns"].append("judged again with a mended adapter, %d run(s) changed; the first verdict (%s) is in verdict-%d.json" % (sum(r["was"] != r["is"] for r in rows), was, n))
    return v


def measured_again(run, adapter):
    """The run's metric read once more from its log, when the adapter asks for another field than the one it was judged by: the windows stay."""
    field = adapter["metric"]["field"]
    name = CK.name(adapter["metric"])
    if run.get("metric_field") == name or run.get("world_t") is None or not (run.get("blocks") or run.get("metric")):
        return run
    if not run.get("log") or not os.path.isfile(run["log"]):        # its numbers are of another field, or of one that was never written down
        return dict(run, verdict="VOID", reasons=run["reasons"] + ["%s was never read from this run (its numbers are %s), and its log is gone" % (name, run.get("metric_field") or "of a field that is not written down")])
    t, run = parse_log_file(run["log"], adapter), dict(run, metric_field=name)
    keep = lambda m: {k: v for k, v in m.items() if k != "ms" and not (k == "mhz" and isinstance(adapter["metric"].get("clock"), dict))}
    again = lambda m: dict(keep(m), **window_metric(t.samples, m["window"][0], m["window"][1], field, all_samples=t.samples))
    if run.get("blocks"):
        run["blocks"] = [again(b) for b in run["blocks"]]
    if (run.get("metric") or {}).get("window"):
        run["metric"] = again(run["metric"])
    why = CK.attach(run, adapter["metric"], t)
    return dict(run, verdict="VOID", reasons=run["reasons"] + [why]) if why else run


def rejudge(out, adapter):
    plan = json.load(open(os.path.join(out, "plan.json")))
    runs = []
    rd = os.path.join(out, "runs")
    for d in sorted(os.listdir(rd)) if os.path.isdir(rd) else []:
        p = os.path.join(rd, d, "run.json")
        if os.path.isfile(p):
            runs.append(measured_again(json.load(open(p)), adapter))
    v = judge(plan, runs, adapter)
    v["experiment"]["out"] = os.path.abspath(out)
    return v
