"""runkit_hazards: per-resource GPU hazard analysis of an event trace (generic; no application names).

A trace adapter turns an application's own trace into the events below; `analyse` replays them in time order and
reports, per resource, the situations in which a GPU read can see wrong content (Metal 4 has no automatic hazard
tracking: ordering needs barriers, fences, events or queue order; residency sets must hold the resource at commit).

EVENT SCHEMA (one Event class; `kind` selects which fields matter; t is CPU ns on one clock; gpu_t optional GPU ns)

  resource_create   res [size] [resident=True: heap resident, no residency set needed] [extra.replaces=<res>]
  resource_destroy  res [reason]     reason 'kept' (evicted, pooled, recycled: the id stays valid) is not a destroy; anything else is
  write             res wkind gen [off size] [cb]
                      wkind: cpu_replace | upload  (CPU writes the bytes, no GPU ordering: unsafe while a CB that reads
                                                    the resource has not completed)
                             gpu_copy | gpu_detile | gpu_compute | gpu_render (a GPU command in `cb` writes it; readers need ordering)
                      gen: integer content generation after the write (higher = newer)
  read              res cb [enc pass draw program gen table bad]
                      gen: generation the reader was bound to / expects at encode (None = unknown)
                      bad: label when the producer's own probe already judged the read (stale, blank, null, ...)
  cb_encode         cb [queue]       first command recorded (CPU)
  cb_commit         cb [queue]       committed to the queue (commit order = event order per queue)
  cb_scheduled      cb [gpu_t]
  cb_completed      cb [gpu_t]       completion seen (CPU t) / GPU end time
  barrier           cb [scope res]   scope free text; res = optional list of resources covered (None = all)
  fence_signal / fence_wait   cb obj [value]   fence / event objects: a wait on value v is met by a signal >= v
  event_signal / event_wait   cb obj [value]
  residency_add     obj res [queue]  obj = residency set; takes effect at residency_commit
  residency_remove  obj res
  residency_commit  obj [queue]      set becomes (stays) visible to `queue` (None = every queue)
  residency_attach  obj queue        set attached to a queue (every CB committed to it sees the set)
  residency_use     obj cb           set used by one CB only
                      A set that has any attach/use event is "scoped": it counts only for the queues it is attached to and the CBs
                      that use it. A set with none keeps the old rule (visible to the queue named at commit, or to every queue).
  table_bind        table cb         an argument table is used by a CB (a read with table= does the same)
  table_update      table [slot res] CPU rewrites a table entry
  upload_decided    res gen decision  (a resource_create of res forgets the notices and decisions of its earlier life)
                      the producer noticed a write to the SOURCE memory of res (the cpu_replace write with this gen, or any
                      earlier one) and decided what to do about its GPU copy. decision: uploaded | skipped_unchanged (the copy needs no refresh: content equal,
                      or the change is the producer's own write; skipping is correct) | kept_old_copy | deferred (the GPU keeps reading the old copy). Emit it at EVERY exit of the decision.
  marker            [obj]            frame / pass boundary, informational

resource_create also takes  backing: shared | copied   shared = the GPU reads the memory the CPU writes; copied = the producer copies the
                      source into its own GPU object, so a cpu_replace of the source is not a write to what the GPU reads. Absent = treated
                      as shared (and the coverage line says so).

PROBEJACK TRACES need no adapter: `runkit-hazards probejack <trace.rtr.zst>` (or `auto`) reads the events a port places with
the `probejack` hazard API (lib/runkit_probejack.py) and adds the producer's own per-kind drop counts to the coverage line.

COVERAGE (every class): "checked, N inputs (read=.. write_cpu=..)" or "NOT CHECKABLE (reason)" or "n/a (reads=N ...)"; a count is never
printed without the inputs it was computed from.

HAZARDS (what each means and what it needs; a hazard whose input events are absent is reported NOT CHECKABLE, never 0)
  WRITE_WHILE_IN_FLIGHT    CPU write of a resource while a CB that reads it has not completed.  needs write(cpu), read, cb_completed
                           cpu_replace of a backing=copied resource is not counted (info: source_write_during_use); `upload` always is.
  READ_BEFORE_WRITE_ORDERED read in a CB that is not ordered after the GPU write it depends on.  needs write(gpu), read, and a
                           barrier / fence / event / completion / queue order (--queue-order serial|none)
  STALE_READ               read gen < latest GPU/upload write gen known at encode, or a read of a resource that has a write notice (cpu_replace)
                           whose decision is kept_old_copy / deferred and not repaired since (or the producer's probe said stale).
                           A notice decided uploaded / skipped_unchanged is NOT stale. Traces with no upload_decided event at all fall back
                           to the old generation model for notices (coverage says so).  needs read.gen or bad
  NO_UPLOAD_DECISION       read of a resource whose write notice (cpu_replace) has no upload_decided yet: a missing emitter, or a notice the
                           producer has not reconciled.  needs upload_decided events (else NOT CHECKABLE: the emitter is missing)
  GPU_OVERWRITE_IN_FLIGHT  gpu_copy / gpu_detile write of a resource in a CB on queue Q2 that starts while a CB on another queue that read the
                           resource has not completed, with no fence/event wait in between (Q2 does not wait for the reader's signal).
                           needs write(gpu copy), read, cb_commit/cb_completed and queue ids on the CBs
  NOT_RESIDENT             resource not in a committed residency set at commit (or removed while in flight).  needs residency_*
  TABLE_UPDATED_IN_FLIGHT  table entry rewritten while a CB using the table has not completed.  needs table_update, cb_completed
  READ_UNWRITTEN           read of a created resource that nothing wrote yet (or the probe said blank)
  READ_AFTER_DESTROY       read of a resource that was destroyed (and not created again) before the read.  needs resource_destroy, read
  PROBE_BAD_READ           the producer's probe flagged the read with another label (null, unmapped, ...)
"""
import json
import os
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field, asdict
from typing import Any, Optional

KINDS = {
    "resource_create": ("res",), "resource_destroy": ("res",), "write": ("res", "wkind", "gen"),
    "read": ("res", "cb"), "cb_encode": ("cb",), "cb_commit": ("cb",), "cb_scheduled": ("cb",), "cb_completed": ("cb",),
    "barrier": ("cb",), "fence_signal": ("cb", "obj"), "fence_wait": ("cb", "obj"), "event_signal": ("cb", "obj"),
    "event_wait": ("cb", "obj"), "residency_add": ("obj", "res"), "residency_remove": ("obj", "res"),
    "residency_commit": ("obj",), "residency_attach": ("obj", "queue"), "residency_use": ("obj", "cb"), "table_bind": ("table", "cb"), "table_update": ("table",), "marker": (),
    "upload_decided": ("res", "decision"),
}
CPU_WRITES = ("cpu_replace", "upload")
GPU_WRITES = ("gpu_copy", "gpu_detile", "gpu_compute", "gpu_render")
KEPT_REASONS = ("kept", "evict", "evicted", "pooled", "recycled", "keep")
DECISIONS = ("uploaded", "skipped_unchanged", "kept_old_copy", "deferred")
STALE_DECISIONS = ("kept_old_copy", "deferred")   # the GPU keeps reading an old copy
BACKINGS = ("shared", "copied")
GPU_OVERWRITES = ("gpu_copy", "gpu_detile")       # upload / copy writes: the ones a producer issues on its own queue
HAZARDS = ("WRITE_WHILE_IN_FLIGHT", "READ_BEFORE_WRITE_ORDERED", "STALE_READ", "NOT_RESIDENT", "TABLE_UPDATED_IN_FLIGHT",
           "READ_UNWRITTEN", "READ_AFTER_DESTROY", "PROBE_BAD_READ", "NO_UPLOAD_DECISION", "GPU_OVERWRITE_IN_FLIGHT")
NEEDS = {  # hazard -> groups of event kinds; every group needs at least one kind present in the trace
    "WRITE_WHILE_IN_FLIGHT": [("write",), ("read",), ("cb_completed",)],
    "READ_BEFORE_WRITE_ORDERED": [("write",), ("read",), ("cb_commit", "cb_completed", "barrier", "fence_signal", "event_signal")],
    "STALE_READ": [("write", "read")],
    "NOT_RESIDENT": [("residency_commit", "resource_create"), ("read",)],
    "TABLE_UPDATED_IN_FLIGHT": [("table_update",), ("table_bind", "read"), ("cb_completed",)],
    "READ_UNWRITTEN": [("resource_create",), ("read",)],
    "READ_AFTER_DESTROY": [("resource_destroy",), ("read",)],
    "PROBE_BAD_READ": [("read",)],
    "NO_UPLOAD_DECISION": [("write",), ("read",), ("upload_decided",)],
    "GPU_OVERWRITE_IN_FLIGHT": [("write",), ("read",), ("cb_commit", "cb_completed")],
}


@dataclass
class Event:
    kind: str
    t: float = 0.0
    res: Any = None
    cb: Any = None
    queue: Any = None
    enc: Any = None
    pass_: Any = None
    draw: Any = None
    program: Any = None
    gen: Optional[int] = None
    wkind: Optional[str] = None
    off: Optional[int] = None
    size: Optional[int] = None
    scope: Optional[str] = None
    obj: Any = None
    value: Optional[int] = None
    slot: Any = None
    table: Any = None
    gpu_t: Optional[float] = None
    resident: bool = False
    reason: Optional[str] = None
    bad: Optional[str] = None
    decision: Optional[str] = None
    backing: Optional[str] = None
    extra: dict = field(default_factory=dict)

    def validate(self):
        if self.kind not in KINDS:
            raise ValueError("unknown kind %r" % self.kind)
        for f in KINDS[self.kind]:
            if getattr(self, f) is None:
                raise ValueError("%s needs %s" % (self.kind, f))
        if self.kind == "write" and self.wkind not in CPU_WRITES + GPU_WRITES:
            raise ValueError("write wkind %r not in %s" % (self.wkind, CPU_WRITES + GPU_WRITES))
        if self.kind == "upload_decided" and self.decision not in DECISIONS:
            raise ValueError("upload_decided decision %r not in %s" % (self.decision, DECISIONS))
        if self.backing is not None and self.backing not in BACKINGS:
            raise ValueError("backing %r not in %s" % (self.backing, BACKINGS))
        if self.kind == "write" and self.wkind in GPU_WRITES and self.cb is None:
            raise ValueError("gpu write needs cb")


def event_from_dict(d):
    d = dict(d)
    if "pass" in d:
        d["pass_"] = d.pop("pass")
    known = set(Event.__dataclass_fields__)
    extra = {k: d.pop(k) for k in list(d) if k not in known}
    e = Event(extra=extra, **d)
    e.validate()
    return e


def jsonl_events(path, opts=None):
    """Built-in adapter: one JSON object per line using the field names above ('pass' for pass_)."""
    if os.path.isdir(path):
        path = os.path.join(path, "events.jsonl")
    with open(path) as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if line and not line.startswith("#"):
                try:
                    yield event_from_dict(json.loads(line))
                except Exception as ex:  # surfaced in coverage, not fatal
                    yield ("error", "line %d: %s" % (n, ex))


def load_adapter(spec):
    """'jsonl', 'probejack' (the events a program wrote with probejack's hazard API, read from a ringtrace file; no adapter),
    'auto' (jsonl if the run holds events.jsonl, else probejack) or a path to a python file defining events(run, opts) -> iterable of Event; optional NOTES (list of str) and
    LIMITS ({hazard: reason}: hazards the adapter's trace cannot support even though their event kinds appear) and CAVEATS
    ({hazard: text}: checked, but the count may include a known artefact of the trace)."""
    if spec == "jsonl":
        return jsonl_events, [], {}, {}
    if spec in ("probejack", "auto"):
        import runkit_probejack as P
        P.H = sys.modules[__name__]
        if spec == "auto":
            def ev(run, opts=None):
                if os.path.isdir(run) and os.path.exists(os.path.join(run, "events.jsonl")) or run.endswith((".jsonl", ".json")):
                    return jsonl_events(run, opts)
                return P.events(run, opts)
            return ev, P.NOTES, P.LIMITS, P.CAVEATS
        return P.events, P.NOTES, P.LIMITS, P.CAVEATS   # the live lists: events() fills them while the analysis reads the trace
    import importlib.util
    s = importlib.util.spec_from_file_location("hazard_adapter", spec)
    m = importlib.util.module_from_spec(s)
    sys.modules["runkit_hazards"] = sys.modules.get("runkit_hazards") or sys.modules[__name__]
    s.loader.exec_module(m)
    return m.events, getattr(m, "NOTES", []), dict(getattr(m, "LIMITS", {})), dict(getattr(m, "CAVEATS", {}))


class Rep:
    def __init__(self, examples):
        self.n = Counter()
        self.by_res = defaultdict(Counter)
        self.by_prog = defaultdict(Counter)
        self.first = defaultdict(list)
        self.examples = examples

    def add(self, h, t, res, cb=None, program=None, detail="", **kw):
        self.n[h] += 1
        self.by_res[h][res] += 1
        if program is not None:
            self.by_prog[h][program] += 1
        if len(self.first[h]) < self.examples:
            self.first[h].append(dict(t_ns=t, res=res, cb=cb, program=program, detail=detail, **kw))


class CB:
    __slots__ = ("id", "queue", "t_encode", "t_commit", "t_sched", "t_done", "seq", "reads", "tables", "checked", "deferred")

    def __init__(self, i):
        self.id, self.queue, self.t_encode, self.t_commit, self.t_sched, self.t_done = i, None, None, None, None, None
        self.seq, self.reads, self.tables, self.checked, self.deferred = None, {}, set(), False, []


def _state(cb):
    if cb.t_done is not None:
        return "completed"
    if cb.t_sched is not None:
        return "scheduled"
    if cb.t_commit is not None:
        return "committed"
    return "encoding"


# Hazards whose count is only meaningful when the trace holds enough reads: with a handful of reads a bare 0 (or a small count)
# says nothing. They are reported "n/a (reads=N)" below MIN_READS reads (generic coverage rule; --min-reads).
READ_BASED = ("WRITE_WHILE_IN_FLIGHT", "READ_BEFORE_WRITE_ORDERED", "STALE_READ", "NOT_RESIDENT", "READ_UNWRITTEN", "READ_AFTER_DESTROY", "PROBE_BAD_READ", "NO_UPLOAD_DECISION", "GPU_OVERWRITE_IN_FLIGHT")
MIN_READS = 1000   # the command line's default; analyse() itself defaults to 0 (a library call decides for itself)


# What each class is computed from, for the coverage line: names are event kinds, or write_cpu / write_gpu / sync (barrier, fence and event).
INPUTS = {
    "WRITE_WHILE_IN_FLIGHT": ("read", "write_cpu", "cb_completed"),
    "READ_BEFORE_WRITE_ORDERED": ("read", "write_gpu", "cb_commit", "sync"),
    "STALE_READ": ("read", "write_cpu", "write_gpu"),
    "NOT_RESIDENT": ("read", "residency_commit", "resource_create"),
    "TABLE_UPDATED_IN_FLIGHT": ("table_update", "table_bind", "cb_completed"),
    "READ_UNWRITTEN": ("read", "resource_create"),
    "READ_AFTER_DESTROY": ("read", "resource_destroy"),
    "PROBE_BAD_READ": ("read",),
    "NO_UPLOAD_DECISION": ("read", "write_cpu", "upload_decided"),
    "GPU_OVERWRITE_IN_FLIGHT": ("read", "write_gpu_copy", "cb_commit", "sync"),
}
SYNC_KINDS = ("barrier", "fence_signal", "fence_wait", "event_signal", "event_wait")


def analyse(events, queue_order="serial", examples=5, top=10, notes=(), source="", limits=None, caveats=None, min_reads=0):
    rep = Rep(examples)
    kinds = Counter()
    errors = []
    evs = []
    for i, e in enumerate(events):
        if isinstance(e, tuple):
            errors.append(e[1])
            continue
        kinds[e.kind] += 1
        evs.append((e.t, i, e))
    evs.sort(key=lambda x: (x[0], x[1]))
    cbs = {}
    seq = Counter()  # per-queue commit counter
    gen_latest, gen_t = {}, {}
    created, destroyed, resident_flag = set(), {}, set()
    last_gpu_write = {}  # res -> (cb id, t, gen)
    inflight = defaultdict(set)  # res -> cb ids with an uncompleted read
    table_users = defaultdict(set)
    syncs = defaultdict(list)  # cb -> [(t, kind, obj, value, scope, res)]
    signals = defaultdict(list)  # obj -> [(cb, t, value)]
    rsets = {}  # obj -> dict(queue, members set, pending list)
    any_res_commit = False
    has_dec = kinds.get("upload_decided", 0) > 0
    backing = {}                      # res -> "shared" | "copied" (from resource_create)
    notices = defaultdict(list)       # res -> undecided cpu_replace notices [gen, ...] (a decision resolves those with gen <= its gen)
    stale_dec = defaultdict(list)     # res -> [(gen, decision, t)] kept_old_copy / deferred not repaired since
    gen_nn = {}                       # res -> latest gen of a write that is not a cpu_replace notice (gpu write, upload)
    info = Counter()
    ow_cands = []                     # (t, res, writer cb, reader cb): GPU overwrite candidates, judged at the end (syncs arrive late)

    def cbo(i):
        c = cbs.get(i)
        if c is None:
            c = cbs[i] = CB(i)
        return c

    def resident_ok(res, queue, cb=None):
        if res in resident_flag:
            return True
        for s in rsets.values():
            if not (s["committed"] and res in s["members"]):
                continue
            if "scoped_queues" in s or "scoped_cbs" in s:   # attached / used explicitly: only those queues and CBs see it
                if (queue is not None and queue in s.get("scoped_queues", ())) or (cb is not None and cb in s.get("scoped_cbs", ())):
                    return True
                continue
            if s["queue"] is None or queue is None or s["queue"] == queue:
                return True
        return False

    def check_cb_residency(c, t):
        if c.checked or not (any_res_commit or resident_flag):
            return
        c.checked = True
        for res, (rt, prog) in c.reads.items():
            if not resident_ok(res, c.queue, c.id):
                rep.add("NOT_RESIDENT", rt, res, c.id, prog, "not in a committed residency set at commit (queue %s)" % (c.queue,))

    def ordered(w, rc, rt, res):
        """Is the GPU write w=(cb id, t, gen) ordered before a read in cb rc at time rt?  -> (bool, why)"""
        wcb = cbs.get(w[0])
        if wcb is None:
            return False, "write cb unknown"
        if wcb.id != rc.id:
            if wcb.t_done is not None and rc.t_commit is not None and wcb.t_done <= rc.t_commit:
                return True, "writer completed before reader commit"
            if wcb.t_done is not None and rc.t_commit is None and wcb.t_done <= rt:
                return True, "writer completed before the read"
        for (bt, bk, bres) in [(x[0], x[1], x[5]) for x in syncs.get(wcb.id, ()) if x[1] == "barrier"]:
            if wcb.id == rc.id and w[1] <= bt <= rt and (bres is None or res in bres):
                return True, "barrier in the same CB"
        # fence/event: signal in the writer CB at/after the write, wait in the reader CB. Events are monotonic: a wait for w is met
        # by any signal s <= w. A wait is recorded when its CB is committed, after reads prepared earlier in the same submission, and
        # it still orders them (the CB is judged as a whole), so no timestamp test against the read.
        for (wt, wk, wobj, wval, _, _) in syncs.get(rc.id, ()):
            if wk not in ("fence_wait", "event_wait"):
                continue
            for (scb, st, sval) in signals.get(wobj, ()):
                if scb == wcb.id and st >= w[1] and (wval is None or sval is None or sval <= wval):
                    return True, "%s on %s" % (wk, wobj)
        if wcb.id != rc.id and queue_order == "serial" and wcb.queue is not None and wcb.queue == rc.queue \
                and wcb.seq is not None and rc.seq is not None and wcb.seq < rc.seq:
            return True, "same queue, commit order"
        return False, "no barrier/fence/event/completion/queue order"

    def judge(c, res, w, rt, prog):
        ok, why = ordered(w, c, rt, res)
        if not ok:
            rep.add("READ_BEFORE_WRITE_ORDERED", rt, res, c.id, prog,
                    "gpu write (CB %s, gen %s) not ordered before this read: %s" % (w[0], w[2], why))

    for t, _, e in evs:
        k = e.kind
        if k == "resource_create":
            created.add(e.res)
            destroyed.pop(e.res, None)
            if e.backing is not None:
                backing[e.res] = e.backing
            notices.pop(e.res, None)      # a (re)created resource is a new GPU object: notices of the old one do not apply to it
            stale_dec.pop(e.res, None)
            if e.resident:
                resident_flag.add(e.res)
        elif k == "resource_destroy":
            if e.reason is not None and str(e.reason).lower() in KEPT_REASONS:
                continue   # the resource id lives on (evicted / pooled): its content and generation stay, a later read is no hazard
            destroyed[e.res] = t
            resident_flag.discard(e.res)
            gen_latest.pop(e.res, None)
            last_gpu_write.pop(e.res, None)
            notices.pop(e.res, None)
            stale_dec.pop(e.res, None)
            gen_nn.pop(e.res, None)
        elif k == "upload_decided":
            res, g = e.res, e.gen
            info["decisions_" + e.decision] += 1
            left = []
            for n in notices.get(res, ()):
                if g is None or n is None or n <= g:
                    info["notices_decided"] += 1
                else:
                    left.append(n)
            if res in notices:
                notices[res] = left
            if e.decision in STALE_DECISIONS:
                stale_dec[res].append((g, e.decision, t))
            else:   # the copy now equals the source as of gen g: older kept / deferred notices are repaired
                stale_dec[res] = [x for x in stale_dec.get(res, ()) if g is not None and x[0] is not None and x[0] > g]
        elif k == "cb_encode":
            c = cbo(e.cb)
            c.t_encode = c.t_encode if c.t_encode is not None else t
            c.queue = e.queue if e.queue is not None else c.queue
        elif k == "cb_commit":
            c = cbo(e.cb)
            c.t_commit = t
            c.queue = e.queue if e.queue is not None else c.queue
            c.seq = seq[c.queue]
            seq[c.queue] += 1
            check_cb_residency(c, t)
            for (res, w, rt, prog) in c.deferred:
                judge(c, res, w, rt, prog)
            c.deferred = []
        elif k == "cb_scheduled":
            cbo(e.cb).t_sched = t
        elif k == "cb_completed":
            c = cbo(e.cb)
            c.t_done = t
            for res in c.reads:
                inflight[res].discard(c.id)
            for tb in c.tables:
                table_users[tb].discard(c.id)
        elif k == "barrier":
            syncs[e.cb].append((t, "barrier", None, None, e.scope, set(e.res) if isinstance(e.res, (list, tuple, set)) else None))
        elif k in ("fence_signal", "event_signal"):
            syncs[e.cb].append((t, k, e.obj, e.value, e.scope, None))
            signals[e.obj].append((e.cb, t, e.value))
        elif k in ("fence_wait", "event_wait"):
            syncs[e.cb].append((t, k, e.obj, e.value, e.scope, None))
        elif k == "residency_add":
            s = rsets.setdefault(e.obj, dict(queue=e.queue, members=set(), pending=[], committed=False))
            s["pending"].append(("add", e.res))
        elif k == "residency_remove":
            s = rsets.setdefault(e.obj, dict(queue=e.queue, members=set(), pending=[], committed=False))
            s["pending"].append(("rm", e.res))
        elif k == "residency_commit":
            any_res_commit = True
            s = rsets.setdefault(e.obj, dict(queue=e.queue, members=set(), pending=[], committed=False))
            if e.queue is not None:
                s["queue"] = e.queue
            s["committed"] = True
            for op, res in s["pending"]:
                if op == "add":
                    s["members"].add(res)
                else:
                    s["members"].discard(res)
                    for cid in inflight.get(res, ()):
                        rep.add("NOT_RESIDENT", t, res, cid, None, "removed from residency set %s while a CB that reads it is in flight" % (e.obj,))
            s["pending"] = []
        elif k == "residency_attach":
            s = rsets.setdefault(e.obj, dict(queue=e.queue, members=set(), pending=[], committed=False))
            s.setdefault("scoped_queues", set()).add(e.queue)
        elif k == "residency_use":
            s = rsets.setdefault(e.obj, dict(queue=None, members=set(), pending=[], committed=False))
            s.setdefault("scoped_cbs", set()).add(e.cb)
        elif k == "table_bind":
            c = cbo(e.cb)
            c.tables.add(e.table)
            table_users[e.table].add(c.id)
        elif k == "table_update":
            res = e.res if e.res is not None else "table:%s[%s]" % (e.table, e.slot)
            for cid in sorted(table_users.get(e.table, ()), key=str):
                if cbs[cid].t_done is not None:
                    continue   # completed before this rewrite: not in flight (13 Dec: the old code reported every CB that ever bound the table)
                rep.add("TABLE_UPDATED_IN_FLIGHT", t, res, cid, None, "table %s slot %s rewritten, CB %s is %s" % (e.table, e.slot, cid, _state(cbs[cid])))
        elif k == "write":
            res = e.res
            if e.wkind == "cpu_replace":
                info["write_notices"] += 1
                if has_dec:
                    notices[res].append(e.gen if e.gen is not None else -1)
            elif e.wkind in CPU_WRITES or e.wkind in GPU_WRITES:   # a real write of the resource's content: it repairs older kept notices
                gen_nn[res] = max(gen_nn.get(res, e.gen), e.gen) if e.gen is not None else gen_nn.get(res, 0)
                if e.gen is not None and res in stale_dec:
                    stale_dec[res] = [x for x in stale_dec[res] if x[0] is not None and x[0] > e.gen]
            if e.wkind in CPU_WRITES:
                for cid in sorted(inflight.get(res, ()), key=str):
                    c = cbs[cid]
                    if e.wkind == "cpu_replace" and backing.get(res) == "copied":
                        info["source_write_during_use"] += 1   # the GPU reads our copy, not the memory that was written
                        continue
                    rep.add("WRITE_WHILE_IN_FLIGHT", t, res, cid, c.reads[res][1],
                            "%s gen %s while CB %s is %s" % (e.wkind, e.gen, cid, _state(c)), wkind=e.wkind, gen=e.gen)
            else:
                last_gpu_write[res] = (e.cb, t, e.gen)
                cbo(e.cb)
                if e.wkind in GPU_OVERWRITES:
                    info["gpu_copy_writes"] += 1
                    for cid in sorted(inflight.get(res, ()), key=str):
                        if cid != e.cb:
                            ow_cands.append((t, res, e.cb, cid))
            if e.gen is not None:
                gen_latest[res] = max(gen_latest.get(res, e.gen), e.gen)
            else:
                gen_latest.setdefault(res, 0)
            gen_t[res] = t
        elif k == "read":
            res = e.res
            c = cbo(e.cb)
            if e.queue is not None and c.queue is None:
                c.queue = e.queue
            if res not in c.reads:
                c.reads[res] = (t, e.program)
            if c.t_done is None:
                inflight[res].add(c.id)
            if e.table is not None:
                c.tables.add(e.table)
                table_users[e.table].add(c.id)
            if e.bad:
                b = e.bad
                if b == "stale":
                    rep.add("STALE_READ", t, res, e.cb, e.program, "producer probe: stale", source="probe")
                elif b == "blank":
                    rep.add("READ_UNWRITTEN", t, res, e.cb, e.program, "producer probe: blank", source="probe")
                else:
                    rep.add("PROBE_BAD_READ", t, res, e.cb, e.program, "producer probe: %s" % b, source="probe", label=b)
            else:
                if res in destroyed:
                    rep.add("READ_AFTER_DESTROY", t, res, e.cb, e.program, "destroyed %.0f ns before this read" % (t - destroyed[res]), source="gen")
                latest = gen_nn.get(res) if has_dec else gen_latest.get(res)   # with decisions, a notice is judged by its decision, not by its gen
                if e.gen is not None and latest is not None and e.gen < latest:
                    rep.add("STALE_READ", t, res, e.cb, e.program, "read gen %s < latest write gen %s (written %.0f ns earlier)" % (e.gen, latest, t - gen_t[res]), source="gen")
                elif has_dec and stale_dec.get(res):
                    g, d, dt = stale_dec[res][-1]
                    rep.add("STALE_READ", t, res, e.cb, e.program, "write notice gen %s was decided %s %.0f ns earlier and not repaired since: the GPU copy is old" % (g, d, t - dt), source="decision")
                elif has_dec and notices.get(res) and (e.gen is None or any(n > e.gen for n in notices[res])):
                    rep.add("NO_UPLOAD_DECISION", t, res, e.cb, e.program, "%d write notice(s) of this resource have no upload_decided (oldest gen %s)" % (len(notices[res]), min(notices[res])), source="decision")
                if res in created and res not in gen_latest and res not in resident_flag:
                    rep.add("READ_UNWRITTEN", t, res, e.cb, e.program, "no write seen since create", source="gen")
                w = last_gpu_write.get(res)
                if w is not None:
                    if ordered(w, c, t, res)[0]:
                        pass
                    elif c.t_commit is None:
                        c.deferred.append((res, w, t, e.program))   # queue order is only known at commit
                    else:
                        judge(c, res, w, t, e.program)
            if c.t_commit is not None and c.checked and (any_res_commit or resident_flag):
                # a read added after the commit (unusual): check immediately
                if not resident_ok(res, c.queue, c.id):
                    rep.add("NOT_RESIDENT", t, res, e.cb, e.program, "read after commit, not resident")
    for c in cbs.values():
        for (res, w, rt, prog) in c.deferred:   # reader never committed: judged on what is known
            judge(c, res, w, rt, prog)
    # CBs never committed: residency checked against the final state
    for c in cbs.values():
        if not c.checked and c.reads and c.t_commit is None and (any_res_commit or resident_flag):
            check_cb_residency(c, None)

    # GPU overwrite: a copy/upload write that starts while a reader on ANOTHER queue has not completed and nothing orders them
    waits_q = defaultdict(list)   # queue -> [(seq, obj, value)] of fence/event waits (a wait orders every later CB of its queue)
    for c in cbs.values():
        if c.queue is not None and c.seq is not None:
            for (_, wk, wobj, wval, _, _) in syncs.get(c.id, ()):
                if wk in ("fence_wait", "event_wait"):
                    waits_q[c.queue].append((c.seq, wobj, wval))
    for (t, res, wid, rid) in ow_cands:
        W, R = cbs[wid], cbs[rid]
        if W.queue is None or R.queue is None:
            info["gpu_overwrite_queue_unknown"] += 1
            continue
        if W.queue == R.queue:
            info["gpu_overwrite_same_queue"] += 1
            continue
        wstart = W.t_sched if W.t_sched is not None else (W.t_commit if W.t_commit is not None else t)
        if R.t_commit is None or R.t_commit > wstart:
            info["gpu_overwrite_reader_not_started"] += 1   # the reader commits after the write started: that is a read-after-write, not this hazard
            continue
        info["gpu_overwrite_pairs_checked"] += 1
        if R.t_done is not None and R.t_done <= wstart:
            continue
        waits = [(x[2], x[3]) for x in syncs.get(W.id, ()) if x[1] in ("fence_wait", "event_wait")]
        if queue_order == "serial" and W.seq is not None:
            waits += [(o, v) for (sq, o, v) in waits_q.get(W.queue, ()) if sq < W.seq]
        ordered_by = None
        for (wobj, wval) in waits:
            for (scb, st, sval) in signals.get(wobj, ()):
                if wval is not None and sval is not None and sval > wval:
                    continue   # same value rule as ordered(): a signal above the waited value does not satisfy the wait
                sc = cbs.get(scb)
                if scb == R.id or (queue_order == "serial" and sc is not None and sc.queue == R.queue and sc.seq is not None
                                   and R.seq is not None and sc.seq >= R.seq):
                    ordered_by = wobj
                    break
            if ordered_by is not None:
                break
        if ordered_by is not None:
            continue
        rep.add("GPU_OVERWRITE_IN_FLIGHT", t, res, rid, None,
                "%s write in CB %s (queue %s) starts while CB %s (queue %s) that reads it is %s, no fence/event wait orders them" % (
                    "gpu copy", wid, W.queue, rid, R.queue, _state(R)), writer_cb=wid)

    present = set(kinds)
    cover = {}
    for h in HAZARDS:
        missing = [g for g in NEEDS[h] if not (set(g) & present)]
        cover[h] = "checked" if not missing else "NOT CHECKABLE (no %s events)" % " / ".join("|".join(g) for g in missing)
    if "read" in present and not any(e.gen is not None or e.bad for _, _, e in evs if e.kind == "read"):
        cover["STALE_READ"] = "NOT CHECKABLE (no read carries gen or bad)"
    if "write" in present and not any(e.wkind in GPU_WRITES for _, _, e in evs if e.kind == "write"):
        cover["READ_BEFORE_WRITE_ORDERED"] = "NOT CHECKABLE (no gpu write events)"
    if "write" in present and not any(e.wkind in CPU_WRITES for _, _, e in evs if e.kind == "write"):
        cover["WRITE_WHILE_IN_FLIGHT"] = "NOT CHECKABLE (no cpu write events)"
    if cover["NO_UPLOAD_DECISION"] == "checked" and not any(e.wkind == "cpu_replace" for _, _, e in evs if e.kind == "write"):
        cover["NO_UPLOAD_DECISION"] = "NOT CHECKABLE (no cpu_replace write notices)"
    if "upload_decided" not in present and any(e.wkind == "cpu_replace" for _, _, e in evs if e.kind == "write"):
        cover["NO_UPLOAD_DECISION"] = "NOT CHECKABLE (no upload_decided events: the producer's emitter is missing)"
        if cover["STALE_READ"] == "checked":
            cover["STALE_READ"] = ("checked, caveat: no upload_decided events, write notices are judged by generation: a notice the producer skipped on purpose "
                                   "(content unchanged) counts as stale")
    if "write" in present and not any(e.wkind in GPU_OVERWRITES for _, _, e in evs if e.kind == "write"):
        cover["GPU_OVERWRITE_IN_FLIGHT"] = "NOT CHECKABLE (no gpu_copy / gpu_detile write events)"
    elif cover["GPU_OVERWRITE_IN_FLIGHT"] == "checked" and not any(c.queue is not None for c in cbs.values()):
        cover["GPU_OVERWRITE_IN_FLIGHT"] = "NOT CHECKABLE (no command buffer carries a queue id)"
    if cover["WRITE_WHILE_IN_FLIGHT"] == "checked" and not backing and any(e.wkind == "cpu_replace" for _, _, e in evs if e.kind == "write"):
        cover["WRITE_WHILE_IN_FLIGHT"] = "checked, caveat: no resource_create carries a backing attribute: every resource is treated as shared (cpu_replace of a copied source is a false positive)"
    n_reads = kinds.get("read", 0)
    if "read" in present and n_reads < min_reads:
        for h in READ_BASED:
            if not cover[h].startswith("NOT CHECKABLE"):
                cover[h] = "n/a (reads=%d < %d: too few reads for a count to mean anything)" % (n_reads, min_reads)
    open_cbs = sum(1 for c in cbs.values() if c.reads and c.t_done is None)
    for h, why in (limits or {}).items():   # what the adapter knows its trace cannot support (e.g. reads carry no CB)
        cover[h] = "NOT CHECKABLE (adapter: %s)" % why
    for h, why in (caveats or {}).items():   # checked, but the adapter's trace is known to be incomplete in a way that matters
        if cover[h] == "checked":
            cover[h] = "checked, caveat: %s" % why
        elif cover[h].startswith("checked, caveat: ") and h in ("STALE_READ", "WRITE_WHILE_IN_FLIGHT"):
            cover[h] += "; " + why
    nk = Counter(kinds)
    for _, _, e in evs:
        if e.kind == "write":
            nk["write_cpu" if e.wkind in CPU_WRITES else "write_gpu"] += 1
            if e.wkind in GPU_OVERWRITES:
                nk["write_gpu_copy"] += 1
    nk["sync"] = sum(kinds.get(x, 0) for x in SYNC_KINDS)
    out = dict(source=source, events=sum(kinds.values()), schema_errors=len(errors), kinds=dict(kinds),
               queue_order=queue_order, command_buffers=len(cbs), cbs_never_completed=open_cbs,
               resources_read=len({r for c in cbs.values() for r in c.reads}), notes=list(notes), hazards={})
    for h in HAZARDS:
        out["hazards"][h] = dict(
            coverage=cover[h], inputs={x: nk[x] for x in INPUTS[h]}, count=rep.n[h], resources=len(rep.by_res[h]),
            top_resources=[dict(res=r, n=n) for r, n in rep.by_res[h].most_common(top)],
            top_programs=[dict(program=p, n=n) for p, n in rep.by_prog[h].most_common(top)],
            first=rep.first[h])
    info["notices_undecided"] = sum(len(v) for v in notices.values())
    out["info"] = dict(sorted(info.items()))
    out["error_samples"] = errors[:5]
    return out


def to_text(r, ns_to_ms=True):
    L = []
    L.append("runkit-hazards: %s" % r["source"])
    L.append("events=%d schema_errors=%d command_buffers=%d (never completed: %d) resources_read=%d queue_order=%s"
             % (r["events"], r["schema_errors"], r["command_buffers"], r["cbs_never_completed"], r["resources_read"], r["queue_order"]))
    L.append("kinds: " + " ".join("%s=%d" % kv for kv in sorted(r["kinds"].items())))
    for n in r["notes"]:
        L.append("note: " + n)
    L.append("")
    for h, d in r["hazards"].items():
        if d["coverage"].startswith("n/a"):
            L.append("%-26s %s" % (h, d["coverage"].split(":")[0] + ")"))
            continue
        if d["coverage"].startswith("NOT CHECKABLE"):
            L.append("%-26s %s" % (h, d["coverage"]))
            continue
        inp = d.get("inputs") or {}
        line = "checked with %d inputs (%s)" % (sum(inp.values()), " ".join("%s=%d" % kv for kv in inp.items()))
        if d["coverage"] != "checked":
            line = d["coverage"].replace("checked", line, 1) if d["coverage"].startswith("checked") else "%s [%s]" % (line, d["coverage"])
        L.append("%-26s count=%d resources=%d  %s" % (h, d["count"], d["resources"], line))
        if d["count"]:
            L.append("  top resources: " + ", ".join("%s:%d" % (x["res"], x["n"]) for x in d["top_resources"]))
            if d["top_programs"]:
                L.append("  top programs:  " + ", ".join("%s:%d" % (x["program"], x["n"]) for x in d["top_programs"]))
            for ex in d["first"]:
                L.append("  e.g. t=%.3f ms res=%s cb=%s prog=%s  %s" % (ex["t_ns"] / 1e6, ex["res"], ex["cb"], ex["program"], ex["detail"]))
    if r.get("info"):
        L.append("")
        L.append("info (counted, not hazards): " + " ".join("%s=%d" % kv for kv in r["info"].items()))
    for s in r["error_samples"]:
        L.append("schema error: " + s)
    return "\n".join(L) + "\n"
