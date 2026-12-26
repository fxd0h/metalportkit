"""runkit-kernel: the stages of a kernel rewrite, each of which refuses to start without the proof of the one before.

State: one folder per program under [root], with state.json. A stage holds the hashes of the files it was decided on; a file that
changed later makes that stage and every stage after it not done again. Nothing here runs the GPU: the numbers come from report
files of the project's own replayer and judge (formats in docs/runkit/kernel-factory.md), and each report names the program, the
recording and the kernel file it was made with.
"""
import fcntl, hashlib, json, os, re, shutil, statistics, sys, time

FORMAT = "runkit.kernel"
STAGES = ("price", "record", "goal", "plain", "write", "judge", "play")
FORMS = ("fast", "normal", "high")   # quality levels: every kernel is delivered in these, the player picks
PAGES = ("What must come out", "Formats", "What may differ", "What the next pass needs")
DEFAULTS = {"floor_ms": 1.0, "bench_to_play": 0.65, "writers": 2, "letters": 5, "fast_max": 0.8, "level_key": None, "rooms": None, "room_files": [], "min_n": 3, "clock_pct": 5.0,
            "method_words": [], "room_allow": ["/usr/", "/bin/", "/System/", "/Applications/Xcode", "/Library/Developer/", "/dev/null"]}
# words that tell HOW the original works; a goal page says what must come out
METHOD = [r"for each", r"loops?", r"iterat\w+", r"step \d", r"first[,]? (?:compute|sample|read|fetch|take)", r"then (?:compute|sample|read|fetch|take)",
          r"\d+ (?:samples|taps)", r"samples? per", r"sample count", r"algorithm", r"early[- ]out", r"ray[- ]?march\w*", r"binary search",
          r"poisson", r"dither\w*", r"rotat\w+ (?:disk|disc|kernel)", r"the original (?:does|reads|samples|takes|computes|uses)"]


class Refused(Exception):
    """A gate says no. why: list of lines."""

    def __init__(self, why):
        self.why = [why] if isinstance(why, str) else why
        Exception.__init__(self, "; ".join(self.why))


class Usage(Exception):
    pass


# ---------------------------------------------------------------------------------------------- files
def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for part in iter(lambda: f.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


def sha_tree(path):
    """A recording: names and sizes of all files, content of each (of a file over 64 MB: its first and last MB)."""
    if os.path.isfile(path):
        return sha(path)
    h, seen = hashlib.sha256(), 0
    for d, dirs, files in os.walk(path):
        dirs.sort()
        for n in sorted(files):
            p = os.path.join(d, n)
            size = os.path.getsize(p)
            h.update(("%s\0%d\0" % (os.path.relpath(p, path), size)).encode())
            with open(p, "rb") as f:
                if size <= 64 << 20:
                    h.update(f.read())
                else:
                    h.update(f.read(1 << 20))
                    f.seek(-(1 << 20), 2)
                    h.update(f.read())
            seen += 1
    if not seen:
        raise Refused("%s holds no file" % path)
    return h.hexdigest()


def load(path, what):
    if not os.path.isfile(path):
        raise Refused("%s: no such file: %s" % (what, path))
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except ValueError as e:
        raise Refused("%s %s is not JSON: %s" % (what, path, e))
    if not isinstance(d, dict):
        raise Refused("%s %s: want a JSON object" % (what, path))
    return d


def text(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(data if isinstance(data, str) else json.dumps(data, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


def number(d, key, what, least=None):
    v = d.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or (least is not None and v < least):
        raise Refused("%s: '%s' must be a number%s, got %r" % (what, key, "" if least is None else " >= %g" % least, v))
    return v


# ---------------------------------------------------------------------------------------------- configuration and state
class Project:
    def __init__(self, path):
        d = load(path, "config")
        if d.get("format") != "runkit.kernel-config":
            raise Refused("config %s: 'format' must be runkit.kernel-config" % path)
        self.path, self.dir = os.path.abspath(path), os.path.dirname(os.path.abspath(path))
        self.d = dict(DEFAULTS, **d)
        for k in ("root", "scene"):
            if not d.get(k):
                raise Refused("config %s: '%s' is missing" % (path, k))
        self.root = self.where(d["root"])

    def where(self, p):
        p = os.path.expanduser(os.path.expandvars(p))
        return p if os.path.isabs(p) else os.path.normpath(os.path.join(self.dir, p))

    def table(self, key):
        """A TSV of the project, rows as lists; [] when not configured."""
        p = self.d.get(key)
        if not p:
            return []
        p = self.where(p)
        if not os.path.isfile(p):
            raise Refused("config: %s = %s: no such file" % (key, p))
        return [l.split("\t") for l in text(p).splitlines() if l.strip() and not l.startswith("#")]

    def kernels(self):
        if not os.path.isdir(self.root):
            return []
        return sorted(n for n in os.listdir(self.root) if os.path.isfile(os.path.join(self.root, n, "state.json")))


class Kernel:
    def __init__(self, project, program):
        if not re.fullmatch(r"[A-Za-z0-9_.-]{4,64}", program):
            raise Usage("program: its hash or short id (4 to 64 letters, digits, _ . -), got %r" % program)
        self.p, self.program = project, program
        self.dir = os.path.join(project.root, program)
        self.file = os.path.join(self.dir, "state.json")
        self.s = load(self.file, "state") if os.path.isfile(self.file) else {"format": FORMAT, "version": 1, "program": program, "history": []}

    def lock(self):
        os.makedirs(self.dir, exist_ok=True)
        self._lock = open(os.path.join(self.dir, ".lock"), "a")
        fcntl.flock(self._lock, fcntl.LOCK_EX)
        if os.path.isfile(self.file):
            self.s = load(self.file, "state")

    def path(self, *names):
        return os.path.join(self.dir, *names)

    def room(self, name, *more):
        """A writer's folder: under the config's 'rooms' when it names one, else beside the state."""
        base = self.p.d.get("rooms")
        if not base:
            return self.path("rooms", name, *more)
        folder = "%s-plain" % self.program if name == "plain" else name
        return os.path.join(self.p.where(base), folder, *more)

    def note(self, stage, line):
        self.s["history"].append({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "stage": stage, "line": line})

    def save(self):
        write(self.file, self.s)

    # ---- what is done, computed from the files, never from a flag alone
    def missing(self, stage):
        """[] when the stage stands, else why it does not."""
        d = self.s.get(stage)
        if self.s.get("adopted"):
            return []
        if stage == "price":
            if not d:
                return ["no price: `runkit-kernel price %s --from price.json`" % self.program]
            if d.get("refused"):
                return ["refused at the price: " + "; ".join(d["refused"])]
            return changed(d["files"])
        if not d:
            return ["stage %s not begun" % stage]
        if stage == "record":
            why = changed(d.get("files", {}))
            real = [r for r in d["sets"].values() if not r["made_up"]]
            if not any(r["scene"] == self.p.d["scene"] for r in real):
                why.append("no real recording of the scene that decides (%s)" % self.p.d["scene"])
            if not any(r["scene"] != self.p.d["scene"] for r in real):
                why.append("no real recording of another scene")
            for n, r in sorted(d["sets"].items()):
                if not r["made_up"] and sha_tree_safe(r["dir"]) != r["sha"]:
                    why.append("recording %s changed or is gone" % n)
            return why
        if stage == "goal":
            why = changed(d["files"])
            now = sorted(pages(self))
            if now != d["pages"]:
                why.append("the goal pages are not the ones that passed the lint: run `goal` again")
            return why
        if stage == "plain":
            why = changed(d["files"])
            if d.get("goal") != self.s.get("goal", {}).get("id"):
                why.append("the goal pages were mended after the plain kernel ran: run `plain` again")
            if d.get("record") != record_id(self):
                why.append("the recordings changed after the plain kernel ran: run `plain` again")
            if d.get("red"):
                why.append("plain kernel RED (mend the pages): " + "; ".join(d["red"][:6]))
            return why
        if stage == "write":
            why = changed(d.get("files", {}))
            if not d.get("budget"):
                why.append("no budget: `write %s --budget today.json ...`" % self.program)
            if d.get("plain") != self.s.get("plain", {}).get("id"):
                why.append("the plain kernel ran again after the budget: give the budget again")
            done = [n for n, r in d.get("rooms", {}).items() if handed_in(r)]
            if len(done) < self.p.d["writers"]:
                why.append("%d of %d writers have handed in all three forms (or why one makes no sense) with a clean session record"
                           % (len(done), self.p.d["writers"]))
            return why
        if stage == "judge":
            rooms = self.s.get("write", {}).get("rooms", {})
            judged = [n for n in rooms if live_entry(self, n + "/normal")]
            why = []
            if len(judged) < self.p.d["writers"]:
                why.append("%d of %d writers' Normal kernels judged" % (len(judged), self.p.d["writers"]))
            win = winners(self)
            if not win["normal"]:
                why.append("no kernel passes the Normal limits and is cheaper than today's form")
            for f in ("fast", "high"):
                if not win[f] and not waived(self, f):
                    why.append("no %s form: judge one that passes, or `judge %s --no-form %s --why TEXT`" % (f.capitalize(), self.program, f))
            return why
        if stage == "play":
            win = winners(self)
            now = {f: win[f][1]["kernel_sha"] for f in FORMS if win[f]}
            if d.get("forms") != now:
                return ["the forms played are not the judge's winners any more"]
            return changed(d["files"])
        return []

    def require(self, before):
        """Every stage before `before` must stand."""
        if self.s.get("adopted"):
            raise Refused("%s is a record of work done before the tool: nothing can be added to it" % self.program)
        for st in STAGES[:STAGES.index(before)]:
            why = self.missing(st)
            if why:
                raise Refused(["`%s` needs stage %s first" % (before, st)] + why)


def sha_tree_safe(path):
    try:
        return sha_tree(path) if os.path.exists(path) else None
    except (OSError, Refused):
        return None


def changed(files):
    return ["%s changed or is gone since this stage passed" % p for p, h in sorted(files.items())
            if not os.path.isfile(p) or sha(p) != h]


def real_sets(k):
    return {n: r for n, r in k.s.get("record", {}).get("sets", {}).items() if not r["made_up"]}


def record_id(k):
    return hashlib.sha256(json.dumps(sorted((n, r["sha"]) for n, r in real_sets(k).items())).encode()).hexdigest()


def words(name):
    base = name.split(":")[-1]
    w = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", base)
    return {x.lower() for x in w if len(x) > 2}


def stem(name):
    return re.sub(r"[_ ]?\d+$", "", name)


def like_names(project, program, name):
    """Other programs whose names are like this one, by family: [(stem, programs, highest ms or None)]."""
    mine, fam = words(name), {}
    prices = {}
    for r in project.table("prices"):
        if len(r) >= 2:
            try:
                prices[r[0]] = max(float(r[1]), prices.get(r[0], 0.0))
            except ValueError:
                pass
    for r in project.table("names"):
        if len(r) < 3 or r[0] == program:
            continue
        other = words(r[2])
        common = len(mine & other)
        if stem(r[2]) == stem(name) or (common >= 2 and common * 3 >= 2 * min(len(mine), len(other))):
            f = fam.setdefault(stem(r[2]), [0, None])
            f[0] += 1
            if r[0] in prices:
                f[1] = max(prices[r[0]], f[1] or 0.0)
    return sorted(((s, n, ms) for s, (n, ms) in fam.items()), key=lambda x: (-(x[2] or -1), x[0]))


# ---------------------------------------------------------------------------------------------- 1 price
def price(k, src):
    if k.s.get("adopted"):
        k.require("price")
    d = load(src, "price report")
    if d.get("format") != "runkit.kernel-price":
        raise Refused("%s: 'format' must be runkit.kernel-price" % src)
    if d.get("program") != k.program:
        raise Refused("the price report is of program %r, not of %s" % (d.get("program"), k.program))
    name = d.get("name") or ""
    if len(name) < 4:
        raise Refused("price report: 'name' must be the program's full name")
    floor, why, files = k.p.d["floor_ms"], [], {os.path.abspath(src): sha(src)}
    ms = number(d, "ms", "price report", 0)
    if d.get("scene") != k.p.d["scene"]:
        why.append("timed in scene %r; the scene that decides is %r" % (d.get("scene"), k.p.d["scene"]))
    if d.get("timed") != "as-played":
        why.append("'timed' must be as-played (the game's own settings), got %r" % d.get("timed"))
    span, others = d.get("programs_in_timed_span"), d.get("others_ms") or {}
    members = d.get("members")            # a chain of dispatches handed on to each other is one entry: these are its programs
    if members is not None and not (isinstance(members, list) and len(members) >= 2 and all(isinstance(x, str) and x for x in members)
                                    and len(set(members)) == len(members) and k.program not in members):
        raise Refused("price report: 'members' of a chain are two or more different programs, none of them the entry's own name, got %r" % (members,))
    whole = members or [k.program]
    if not (isinstance(span, list) and sorted(span) == sorted(whole)):
        rest = [x for x in span or [] if x not in whole]
        if isinstance(span, list) and set(whole) <= set(span) and rest and all(isinstance(others.get(x), (int, float)) and others[x] >= 0 for x in rest):
            ms -= sum(others[x] for x in rest)          # the row's other work, each with its own measured time, counted off
        else:
            why.append("the timed span does not hold this program alone ('programs_in_timed_span' = %r): a row of a map with other work in it is no price "
                       "unless 'others_ms' gives every other program its own time" % span)

    def evidence(holder, what):
        p = holder.get("log")
        p = p if p is None or os.path.isabs(p) else os.path.join(os.path.dirname(os.path.abspath(src)), p)
        if not p or not os.path.isfile(p):
            why.append("%s: 'log' must name the file the figure was read from, got %r" % (what, holder.get("log")))
        else:
            files[os.path.abspath(p)] = sha(p)

    evidence(d, "price")
    out = d.get("leave_out")
    saved, owed = None, None
    if isinstance(out, dict) and "owed" in out:
        plan = out.get("owed")
        plan = plan if not isinstance(plan, str) or os.path.isabs(plan) else os.path.join(os.path.dirname(os.path.abspath(src)), plan)
        if not isinstance(plan, str) or not os.path.isfile(plan):
            why.append("leave_out: 'owed' must name the arms file of the run that is still to be done, got %r" % out.get("owed"))
        else:
            owed = os.path.abspath(plan)
    elif not isinstance(out, dict):
        why.append("no run that leaves the program out ('leave_out': frame_ms_with, frame_ms_without, log)")
    else:
        saved = number(out, "frame_ms_with", "leave_out", 0) - number(out, "frame_ms_without", "leave_out", 0)
        evidence(out, "leave_out")
        if saved < floor:
            why.append("a frame without it is %.2f ms shorter, under the floor of %g ms" % (saved, floor))
    if ms < floor:
        why.insert(0, "it costs %.2f ms as played, under the floor of %g ms: no contract" % (ms, floor))
    like = like_names(k.p, k.program, name)
    k.s["name"] = name
    k.s["members"] = members
    k.s["price"] = {"ms": ms, "scene": d.get("scene"), "leave_out_ms": saved, "files": files, "refused": why, "owed": owed}
    k.note("price", "REFUSED: " + "; ".join(why) if why else "%.2f ms in %s" % (ms, d.get("scene")))
    k.save()
    out_lines = []
    if like:
        out_lines.append("WARN %d name families are like this one: check that the price is of THIS program" % len(like))
        out_lines += ["  like: %s (%d program(s), %s)" % (s, n, "%.2f ms" % m if m is not None else "not priced") for s, n, m in like[:8]]
    if why:
        raise Refused(why + out_lines)
    if owed:
        return ["price: %.2f ms as played; the run without it is OWED (%s): record, goal, plain and budget go on, no writer's room before it"
                % (ms, owed)] + out_lines
    return ["price: %.2f ms as played, %.2f ms without it" % (ms, saved)] + out_lines


# ---------------------------------------------------------------------------------------------- 2 record
def record(k, name, scene, folder, replay, made_up, told):
    k.require("record")
    if not os.path.exists(folder):
        raise Refused("recording %s: nothing at %s" % (name, folder))
    r = {"scene": scene, "dir": os.path.abspath(folder), "sha": sha_tree(folder), "made_up": bool(made_up)}
    st = k.s.get("record") or {"sets": {}, "files": {}}
    if not made_up:
        if not replay:
            raise Refused("a real recording needs --replay: today's form replayed on it")
        d = load(replay, "replay report")
        of = d.get("program") or d.get("source")
        if of != k.program:
            raise Refused("the replay report is of program %r, not of %s (dcap: dcap_note_source, or source.txt in the bundle)" % (of, k.program))
        which = d.get("set") or os.path.basename(str(d.get("bundle", "")).rstrip("/"))
        if which not in (name, os.path.basename(r["dir"])):
            raise Refused("the replay report is of recording %r, not of %s" % (which, name))
        if d.get("format") == "runkit.kernel-replay":
            equal = d.get("equal") is True
        else:
            equal = d.get("result") in ("MATCH", "EQUAL") and (d.get("match") or {}).get("equal") in (True, 1)
        if not equal and not told:
            raise Refused("today's form does not give the recorded output on %s: find out why, or tell the difference with --told TEXT" % name)
        r["replay"] = "equal" if equal else "differs: " + told
        st["files"][os.path.abspath(replay)] = sha(replay)
    st["sets"][name] = r
    k.s["record"] = st
    k.note("record", "%s scene=%s %s" % (name, scene, "MADE UP" if made_up else r["replay"]))
    k.save()
    why = k.missing("record")
    return ["recorded %s (%s)%s" % (name, scene, ", MADE UP: never the only kind" if made_up else "")] + (["still owed: " + w for w in why] or ["stage record stands"])


# ---------------------------------------------------------------------------------------------- 3 goal
def pages(k):
    d = k.path("goal")
    return [n for n in os.listdir(d) if not n.startswith(".")] if os.path.isdir(d) else []


def template(k):
    k.require("goal")
    page = k.path("goal", "goal.md")
    if os.path.exists(page):
        raise Refused("%s exists: edit it" % page)
    p = k.s["price"]
    without = "not yet measured" if p["leave_out_ms"] is None else "%.2f ms shorter" % p["leave_out_ms"]
    write(page, "%s | %s | %.2f ms as played in %s | a frame without it: %s\n\n" % (k.program, k.s["name"], p["ms"], p["scene"], without)
          + "# Goal\n<what the pass is for in the picture, in two lines>\n\n"
          + "".join("## %s\n<%s>\n\n" % (h, t) for h, t in zip(PAGES, (
              "the result the eye and the next pass need; a formula only where the formula IS the result",
              "every input and output: format, size, meaning of each field",
              "each measure of limits.json in words, and the title's own noise it is drawn from",
              "what is read afterwards, and what nobody reads"))))
    write(k.path("goal", "limits.json"), {"noise_frames": 0, "normal": {"mean": {"noise": None, "limit": None}}, "fast": {"mean": {"noise": None, "limit": None, "why": ""}},
                                          "high": {"mean": {"noise": None, "limit": None}}, "better": {"measure": "", "less_is_better": True, "min_gain": 0}})
    if not os.path.exists(k.path("judge", "original.md")):
        write(k.path("judge", "original.md"), "<how the original does it, with its constants: for the judge only, never in a writer's room>\n")
    return ["written: %s, goal/limits.json and judge/original.md; fill them, then `goal %s --by WHO`" % (page, k.program)]


def constants(s):
    """Numbers of a text that tell something of a method: not small powers of two, not 0, 1, 2."""
    out = set()
    for m in re.findall(r"(?<![\w.])(\d+\.\d+|\d+)(?:[eE]-?\d+)?[fuh]?(?!\w|\.\d)", s):
        v = float(m)
        if v in (0, 0.5, 1, 2, 3, 4, 8, 16, 32, 64, 128, 256, 100, 255):
            continue
        out.add(m.rstrip("0").rstrip(".") if "." in m else m)
    return out


def limits(k, path):
    d = load(path, "limits.json")
    why = []
    if not isinstance(d.get("noise_frames"), int) or d["noise_frames"] < 2:
        why.append("limits.json: 'noise_frames' must say from how many of the title's own frames the noise was taken (2 or more)")
    if not d.get("normal"):
        why.append("limits.json: no 'normal' limits")
    for tier in ("normal", "fast", "high"):
        for m, v in (d.get(tier) or {}).items():
            if not isinstance(v, dict) or not all(isinstance(v.get(x), (int, float)) for x in ("noise", "limit")):
                why.append("limits.json: %s.%s needs numbers 'noise' and 'limit'" % (tier, m))
            elif v["limit"] > v["noise"] and not v.get("why"):
                why.append("limits.json: %s.%s allows %g, the title's own noise is %g: a limit above the noise needs 'why'" % (tier, m, v["limit"], v["noise"]))
    b = d.get("better")
    if not isinstance(b, dict) or not b.get("measure") or not isinstance(b.get("min_gain"), (int, float)) or b["min_gain"] <= 0:
        why.append("limits.json: 'better' must say what High does better than Normal: {\"measure\", \"less_is_better\", \"min_gain\" > 0}")
    for tier in ("fast", "high"):
        if not d.get(tier):
            why.append("limits.json: no '%s' limits (the three forms are judged)" % tier)
    return d, why


def goal(k, by, given_path=None):
    k.require("goal")
    names = sorted(pages(k))
    if "goal.md" not in names or "limits.json" not in names:
        raise Refused("no goal pages yet: `goal %s --init`" % k.program)
    body = text(k.path("goal", "goal.md"))
    why = []
    first = body.split("\n", 1)[0]
    if k.program not in first or k.s["name"] not in first or "ms" not in first:
        why.append("first line of goal.md: hash, full name and ms as played")
    for h in PAGES:
        m = re.search(r"^##\s+%s\s*$(.*?)(?=^##\s|\Z)" % re.escape(h), body, re.M | re.S)
        if not m or not m.group(1).strip():
            why.append("goal.md: section '## %s' is missing or empty" % h)
    orig = k.path("judge", "original.md")
    if not os.path.isfile(orig) or len(text(orig).strip()) < 40 or "for the judge only, never" in text(orig):
        why.append("judge/original.md: the original's way goes there, for the judge only")
    _, w = limits(k, k.path("goal", "limits.json"))
    why += w
    given = load(given_path, "given constants") if given_path else {}
    secret = constants(text(orig)) if os.path.isfile(orig) else set()
    for n in names:
        if n == "limits.json":
            continue
        s = text(k.path("goal", n))
        if n == "goal.md":
            s = s.split("\n", 1)[1] if "\n" in s else ""
        for i, line in enumerate(s.splitlines(), 2 if n == "goal.md" else 1):
            if re.match(r"\s*<.*>\s*$", line):
                why.append("%s:%d: the template's placeholder is still there" % (n, i))
                continue
            for pat in METHOD + [re.escape(x) for x in k.p.d["method_words"]]:
                m = re.search(r"\b(?:%s)\b" % pat, line, re.I)
                if m:
                    why.append("%s:%d: '%s' tells a method; say what must come out" % (n, i, m.group(0)))
            for c in sorted(constants(line) & secret):
                if not str(given.get(c, "")).strip():
                    why.append("%s:%d: the constant %s stands in the original's page (a size or a formula that IS the result: name it in --given with why)" % (n, i, c))
    if why:
        k.note("goal", "REFUSED: %d findings" % len(why))
        k.save()
        raise Refused(why)
    files = {k.path("goal", n): sha(k.path("goal", n)) for n in names}
    files[orig] = sha(orig)
    ident = hashlib.sha256("".join(sorted(files.values())).encode()).hexdigest()
    k.s["goal"] = {"pages": names, "files": files, "by": by, "id": ident}
    k.note("goal", "lint clean, %d page(s), by %s" % (len(names), by))
    k.save()
    return ["goal: %d page(s) pass the lint; next: a plain kernel by another hand than %s" % (len(names), by)]


# ---------------------------------------------------------------------------------------------- results
def results(k, paths, kernel_sha, timed):
    """One runkit.kernel-result per real recording, made with this kernel file."""
    sets, got = real_sets(k), {}
    for p in paths:
        d = load(p, "result")
        if d.get("format") != "runkit.kernel-result":
            raise Refused("%s: 'format' must be runkit.kernel-result" % p)
        if d.get("program") != k.program:
            raise Refused("%s is of program %r, not of %s" % (p, d.get("program"), k.program))
        if d.get("set") not in sets:
            raise Refused("%s is of recording %r: not a real recording of this kernel (%s)" % (p, d.get("set"), ", ".join(sorted(sets))))
        if d.get("kernel_sha") != kernel_sha:
            raise Refused("%s was made with another kernel file (kernel_sha differs): run the judge on the file as it is now" % p)
        if timed:
            number(d, "us", p, 0.001)
            number(d, "n", p, k.p.d["min_n"])
            if d.get("mhz") is None and d.get("clock_not_measured"):
                number(d, "today_us", p, 0.001)         # today's form timed in the same run, the two taking turns
            else:
                number(d, "mhz", p, 1)
            number(d, "spread_us", p, 0)
            for key in ("limiter", "throughput_pct"):
                if d.get(key) is None and not d.get("not_measured"):
                    raise Refused("%s: '%s' is missing (give it, or 'not_measured': why)" % (p, key))
        got[d["set"]] = dict(d, file=os.path.abspath(p))
    lack = sorted(set(sets) - set(got))
    if lack:
        raise Refused("no result for recording(s) %s: every real recording, not the easy ones" % ", ".join(lack))
    return got


def over(measures, lim):
    """Which measures of a result are over (or lack) the limits of a tier."""
    out = []
    for m, v in sorted(lim.items()):
        x = (measures or {}).get(m)
        if not isinstance(x, (int, float)) or x != x:
            out.append("%s not measured" % m)
        elif abs(x) > v["limit"]:
            out.append("%s %g (limit %g)" % (m, x, v["limit"]))
    return out


# ---------------------------------------------------------------------------------------------- the wall
PATHISH = re.compile(r"(?<![\w./~-])((?:~|\.\.)?/[^\s\"'`;|&<>()$*:,=]+|\.\.(?![\w./]))")


def tool_uses(value):
    if isinstance(value, dict):
        if value.get("type") == "tool_use":
            yield value.get("name", "?"), value.get("input") or {}
        for v in value.values():
            yield from tool_uses(v)
    elif isinstance(value, list):
        for v in value:
            yield from tool_uses(v)


def wall(k, session, room):
    """Paths a session opened or named outside its room. Returns (tool calls, findings)."""
    if not os.path.isfile(session):
        raise Refused("no session record at %s" % session)
    calls, findings, inside = 0, [], 0
    room = os.path.realpath(room)
    allow = [os.path.realpath(k.p.where(a)) + ("/" if a.endswith("/") else "") for a in k.p.d["room_allow"]]
    for line in text(session).splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        for tool, args in tool_uses(d):
            calls += 1
            named = []
            for key, v in args.items() if isinstance(args, dict) else []:
                if not isinstance(v, str):
                    continue
                if key in ("file_path", "path", "notebook_path"):
                    named.append(v)
                elif key == "command":
                    named += PATHISH.findall(v)
            for p in named:
                q = os.path.expanduser(p)
                q = os.path.realpath(q if os.path.isabs(q) else os.path.join(room, q))
                if q == room or q.startswith(room + os.sep):
                    inside += 1
                elif not any(q == a.rstrip("/") or q.startswith(a) for a in allow):
                    findings.append("%s: %s" % (tool, p))
    if not calls or not inside:
        raise Refused("%s holds no tool call that touches the room: not the record of this room's writer" % session)
    return calls, sorted(set(findings))


# ---------------------------------------------------------------------------------------------- 4 plain
def plain(k, kernel, by, reports, session):
    k.require("plain")
    g = k.s["goal"]
    if by.strip().lower() == g["by"].strip().lower():
        raise Refused("the plain kernel is by %s, who wrote the goal pages: another hand, from the pages alone" % by)
    if os.path.dirname(os.path.realpath(kernel)) != os.path.realpath(k.room("plain")):
        raise Refused("the plain kernel lives in its own room: %s" % k.room("plain"))
    calls, found = wall(k, session, k.room("plain"))
    if found:
        raise Refused(["the plain kernel's writer left the room: it proves nothing about the pages"] + found[:12])
    ks = sha(kernel)
    got = results(k, reports, ks, False)
    lim, _ = limits(k, k.path("goal", "limits.json"))
    red = ["%s: %s" % (n, "; ".join(o)) for n, d in sorted(got.items()) for o in [over(d.get("measures"), lim["normal"])] if o]
    files = {d["file"]: sha(d["file"]) for d in got.values()}
    files[os.path.abspath(kernel)] = ks
    ident = hashlib.sha256(("%s %s %s" % (ks, g["id"], record_id(k))).encode()).hexdigest()
    k.s["plain"] = {"by": by, "files": files, "goal": g["id"], "record": record_id(k), "red": red, "id": ident}
    k.note("plain", "RED: " + "; ".join(red) if red else "green on %d recording(s)" % len(got))
    k.save()
    if red:
        raise Refused(["the plain kernel does not agree: mend the pages (`goal`), then run it again. No writer before green."] + red)
    return ["plain: green on %d recording(s); next: `write %s --budget ...`" % (len(got), k.program)]


def rooms_init(k):
    """The plain writer's room: the pages, nothing else."""
    k.require("plain")
    fill_room(k, k.room("plain"), "Write a plain, slow, obviously right kernel from these pages alone. No cleverness.")
    return ["room: %s" % k.room("plain")]


def fill_room(k, room, brief):
    real = os.path.realpath(room) + os.sep
    if real.startswith(os.path.realpath(k.path("judge")) + os.sep):
        raise Refused("a room is never in the judge's folder")
    if (os.path.realpath(k.dir) + os.sep).startswith(real):
        raise Refused("room %s holds the kernel's state and the judge's pages: a writer must not reach them" % room)
    mark = os.path.join(room, ".kernel")
    if os.path.isfile(mark) and text(mark).strip() != k.program:
        raise Refused("room %s is that of kernel %s" % (room, text(mark).strip()))
    os.makedirs(room, exist_ok=True)
    write(mark, k.program + "\n")
    for n in pages(k):
        shutil.copyfile(k.path("goal", n), os.path.join(room, n))
    for f in k.p.d["room_files"]:        # what every writer of this project needs: the bindings, the submit command, the rules
        src = k.p.where(f)
        if not os.path.isfile(src):
            raise Refused("config: room_files: no file %s" % src)
        shutil.copy(src, os.path.join(room, os.path.basename(src)))
    write(os.path.join(room, "brief.md"), "# Brief\n%s\n\nRead only this folder. The original is closed to you in every form; your session record is checked.\n" % brief)


# ---------------------------------------------------------------------------------------------- 5 write
def budget(k, reports):
    k.require("write")
    got = results_today(k, reports)
    st = k.s.get("write") or {"rooms": {}}
    st.update(budget={n: {x: d.get(x) for x in ("us", "n", "mhz", "spread_us", "limiter", "throughput_pct", "not_measured", "clock_not_measured")} for n, d in got.items()},
              files={d["file"]: sha(d["file"]) for d in got.values()}, plain=k.s["plain"]["id"])
    k.s["write"] = st
    k.note("write", "budget: " + ", ".join("%s %.0f us at %.0f MHz" % (n, d["us"], d.get("mhz") or 0) for n, d in sorted(got.items())))
    k.save()
    return ["budget set from today's form on the recordings; next: `write %s --room NAME --idea TEXT`" % k.program]


def results_today(k, reports):
    for p in reports:
        if load(p, "result").get("kernel_sha") != "today":
            raise Refused("%s: the budget is today's form ('kernel_sha': \"today\") timed on the recordings, never a row of a map" % p)
    return results(k, reports, "today", True)


def self_judge(k, reports):
    """The judge is judged first: today's program against itself, frame to frame, in every recording. A judge that refuses it refuses every kernel too."""
    k.require("write")
    got = results(k, reports, "today", False)
    lim, _ = limits(k, k.path("goal", "limits.json"))
    for d in got.values():
        number(d, "frames", d["file"], 2)
    red = ["%s, %s: %s" % (n, t, "; ".join(o)) for n, d in sorted(got.items()) for t in FORMS for o in [over(d.get("measures"), lim[t])] if o]
    k.s["self"] = {"goal": k.s["goal"]["id"], "record": record_id(k), "red": red, "files": {d["file"]: sha(d["file"]) for d in got.values()}}
    k.note("judge", "today against itself: " + ("RED: " + "; ".join(red) if red else "green on %d recording(s)" % len(got)))
    k.save()
    if red:
        raise Refused(["the judge refuses today's own program against itself: mend the judge or the limits (`goal`) before any room opens"] + red)
    return ["the judge passes today's program against itself on %d recording(s); next: `write %s --room NAME --idea TEXT`" % (len(got), k.program)]


def self_owed(k):
    """Why the judge is not proven on today's program, or ""."""
    s = k.s.get("self")
    if not s:
        return "it was never run"
    if changed(s["files"]):
        return "its reports changed or are gone"
    if s["goal"] != k.s.get("goal", {}).get("id") or s["record"] != record_id(k):
        return "the goal pages or the recordings changed since"
    return "it was red" if s["red"] else ""


def room(k, name, idea):
    k.require("write")
    if k.s["price"].get("owed"):
        raise Refused("the price owes the run that leaves the program out (%s): `price` again with its figures before a writer starts" % k.s["price"]["owed"])
    st = k.s.get("write")
    if not st or not st.get("budget") or st.get("plain") != k.s["plain"]["id"]:
        raise Refused("first the budget: `write %s --budget today.json ...` (after the last plain run)" % k.program)
    if self_owed(k):
        raise Refused("first the judge is judged (%s): `judge %s --self --result R...`, today's program against itself, frame to frame" % (self_owed(k), k.program))
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name) or name == "plain":
        raise Usage("room name: letters, digits, _ -; not 'plain'")
    if name in st["rooms"]:
        raise Refused("room %s exists" % name)
    mine = set(re.findall(r"[a-z]{3,}", idea.lower()))
    if len(mine) < 4:
        raise Refused("the first idea in a line: what is shared, what is done per thread")
    for n, r in st["rooms"].items():
        other = set(re.findall(r"[a-z]{3,}", r["idea"].lower()))
        if len(mine & other) > 0.6 * len(mine | other):
            raise Refused("the idea is that of room %s: each writer begins from a different one" % n)
    lines = ", ".join("%s: %.0f us %s, limited by %s, throughput %s %%" % (
        n, b["us"], "at %.0f MHz" % b["mhz"] if b.get("mhz") else "(clock not measured)", b["limiter"] or "not measured", b["throughput_pct"] if b["throughput_pct"] is not None else "not measured")
        for n, b in sorted(st["budget"].items()))
    fill_room(k, k.room(name), "Make the goal cheaper than today's form, by any means that keeps the result.\nYour first idea: %s\nToday's cost, to beat: %s.\nHand in three forms, a kernel file each: Fast (at least %d %% cheaper than Normal; say in numbers what is lost), Normal (looks the same as today's), High (better in what is judged: say its cost). Where one makes no sense for this pass, write why." % (idea, lines, round(100 * (1 - k.p.d["fast_max"]))))
    st["rooms"][name] = {"idea": idea}
    k.note("write", "room %s: %s" % (name, idea))
    k.save()
    return ["room: %s (brief.md inside)" % k.room(name)]


def hand_in(k, name, form, kernel, session, no_form=None, reason=None):
    k.require("write")
    r = k.s.get("write", {}).get("rooms", {}).get(name)
    if r is None:
        raise Refused("no room %s" % name)
    if r.get("breach"):
        raise Refused(["room %s is void: its writer left it; open another room with another writer" % name] + r["breach"][:12])
    r.setdefault("forms", {})
    if no_form:
        if no_form not in ("fast", "high"):
            raise Refused("Normal is the default the player gets: it cannot be left out")
        if len((reason or "").split()) < 5:
            raise Refused("--why: a written reason why a %s form makes no sense for this pass (a sentence)" % no_form)
        r["forms"][no_form] = {"why": reason}
        k.note("write", "room %s: no %s form: %s" % (name, no_form, reason))
        done = ["room %s: no %s form, reason written" % (name, no_form)]
    else:
        if form not in FORMS:
            raise Usage("--form fast|normal|high")
        d = k.room(name)
        if not os.path.realpath(kernel).startswith(os.path.realpath(d) + os.sep):
            raise Refused("the kernel of room %s lies in %s" % (name, d))
        calls, found = wall(k, session, d)
        if found:
            r["breach"] = found
            k.note("write", "room %s VOID: %d paths outside" % (name, len(found)))
            k.save()
            raise Refused(["room %s is VOID: %d paths outside the room" % (name, len(found))] + found[:12])
        ks = sha(kernel)
        if any(f != form and x.get("kernel_sha") == ks for f, x in r["forms"].items()):
            raise Refused("that file is handed in as another form already")
        r["forms"][form] = {"kernel": os.path.abspath(kernel), "kernel_sha": ks}
        k.note("write", "room %s handed in %s as %s (%d tool calls, none outside)" % (name, os.path.basename(kernel), form, calls))
        done = ["handed in as %s: %s, %d tool calls, none outside the room" % (form, os.path.basename(kernel), calls)]
    k.save()
    owed = [f for f in FORMS if f not in r["forms"]]
    return done + (["still owed by this room: %s (a kernel, or --no-form with --why)" % ", ".join(owed)] if owed else
                   ["next: `judge %s --room %s --form normal --result ...`" % (k.program, name)])


# ---------------------------------------------------------------------------------------------- 6 judge
def ratio_to_play(project):
    seen = []
    for n in project.kernels():
        s = load(os.path.join(project.root, n, "state.json"), "state")
        v = (s.get("play") or {}).get("play_share")
        if v is not None:
            seen.append(v)
    return (statistics.median(seen), len(seen)) if seen else (project.d["bench_to_play"], 0)


def expect(k, bench):
    share, n = ratio_to_play(k.p)
    return "expect in play about %.1f ms saved: bench promises %.1f ms, kernels reached %.2f of it (%s)" % (
        (1 - bench) * k.s["price"]["ms"] * share, (1 - bench) * k.s["price"]["ms"], share,
        "%d closed" % n if n else "first value, none closed yet")


def handed_in(room):
    return not room.get("breach") and all(f in room.get("forms", {}) for f in FORMS)


def live_entry(k, key):
    """The judge's entry, when its kernel is still the one the room's clean hand-in holds."""
    name, form = key.split("/")
    e = k.s.get("judge", {}).get("entries", {}).get(key)
    r = k.s.get("write", {}).get("rooms", {}).get(name)
    if e and r and not r.get("breach") and r.get("forms", {}).get(form, {}).get("kernel_sha") == e["kernel_sha"]:
        return e
    return None


def waived(k, form):
    """Why this form is not delivered, or None."""
    why = k.s.get("judge", {}).get("waived", {}).get(form)
    if why:
        return why
    rooms = [r for r in k.s.get("write", {}).get("rooms", {}).values() if handed_in(r)]
    if rooms and all("why" in r["forms"][form] for r in rooms):
        return "; ".join(r["forms"][form]["why"] for r in rooms)
    return None


def better(high, normal, rule):
    a, b = high["measures"].get(rule["measure"]), normal["measures"].get(rule["measure"])
    if a is None or b is None:
        return False
    return (b - a if rule.get("less_is_better", True) else a - b) >= rule["min_gain"]


def winners(k):
    """{form: (room/form, entry) or None}. Computed from all live entries: a kernel that failed as Normal and is cheap and near stands as Fast."""
    all_ = [(key, live_entry(k, key)) for key in sorted(k.s.get("judge", {}).get("entries", {}))]
    all_ = [(key, e) for key, e in all_ if e]
    cheap = [x for x in all_ if not x[0].endswith("/high")]           # a High form is judged as High, nothing else
    normal = min((x for x in cheap if x[1]["normal"] and x[1]["bench"] < 1), key=lambda x: x[1]["bench"], default=None)
    against = normal[1]["bench"] if normal else 1.0
    fast = min((x for x in cheap if x[1]["fast"] and x[1]["bench"] <= k.p.d["fast_max"] * against and x != normal),
               key=lambda x: x[1]["bench"], default=None)
    rule = k.s.get("judge", {}).get("better")
    high = [x for x in all_ if x[0].endswith("/high") and x[1]["high"] and normal and rule and better(x[1], normal[1], rule)]
    high.sort(key=lambda x: x[1]["measures"][rule["measure"]] * (1 if rule.get("less_is_better", True) else -1))
    return {"normal": normal, "fast": fast, "high": high[0] if high else None}


def waive(k, form, reason):
    k.require("write")
    if form not in ("fast", "high"):
        raise Refused("Normal cannot be left out")
    if len((reason or "").split()) < 5:
        raise Refused("--why: a written reason (a sentence)")
    if not k.s.get("judge", {}).get("entries"):
        raise Refused("judge the kernels first: a form is given up after it was tried")
    k.s["judge"].setdefault("waived", {})[form] = reason
    k.note("judge", "no %s form: %s" % (form, reason))
    k.save()
    return ["no %s form: reason written" % form]


def judge(k, name, form, reports):
    k.require("write")
    if form not in FORMS:
        raise Usage("--form fast|normal|high")
    st = k.s.get("write", {})
    r = st.get("rooms", {}).get(name)
    f = (r or {}).get("forms", {}).get(form, {})
    if not r or not f.get("kernel_sha") or r.get("breach"):
        raise Refused("room %s has no %s kernel with a clean session record: `write %s --room %s --form %s --kernel F --session S`"
                      % (name, form, k.program, name, form))
    if not st.get("budget") or st.get("plain") != k.s["plain"]["id"]:
        raise Refused("the budget is older than the last plain run: give it again")
    if sha_tree_safe(f["kernel"]) != f["kernel_sha"]:
        raise Refused("%s changed after it was handed in: hand it in again" % f["kernel"])
    j = k.s.get("judge") or {"entries": {}, "letters": {}}
    key = name + "/" + form
    letters = j["letters"].setdefault(key, [])
    if f["kernel_sha"] in letters:
        raise Refused("this %s kernel of room %s was judged already: one letter a round" % (form, name))
    if len(letters) >= k.p.d["letters"]:
        raise Refused("room %s had its %d letters for the %s form" % (name, k.p.d["letters"], form))
    got = results(k, reports, f["kernel_sha"], True)
    lim, _ = limits(k, k.path("goal", "limits.json"))
    rows, ratios, fails = [], [], {t: [] for t in FORMS}
    measures = {}
    for n, d in sorted(got.items()):
        b = st["budget"][n]
        paired = not d.get("mhz") or not b.get("mhz")
        if paired and not d.get("today_us"):
            raise Refused("%s: no clock here or in the budget: the report needs 'today_us' from the same run" % d["file"])
        cycles = not paired and abs(d["mhz"] - b["mhz"]) * 100 > k.p.d["clock_pct"] * b["mhz"]
        if paired:
            ratio = d["us"] / d["today_us"]
        else:
            ratio = (d["us"] * d["mhz"]) / (b["us"] * b["mhz"]) if cycles else d["us"] / b["us"]
        ratios.append(ratio)
        for tier in FORMS:
            fails[tier] += ["%s: %s" % (n, x) for x in over(d.get("measures"), lim[tier])]
        for m, v in (d.get("measures") or {}).items():
            if isinstance(v, (int, float)):
                measures.setdefault(m, []).append(v)
        rows.append("| %s | %.0f | %.0f | %.0f | %d | %.0f / %.0f | %.3f%s | %s | %s |" % (
            n, b["us"], d["us"], d["spread_us"], d["n"], b["mhz"] or 0, d.get("mhz") or 0, ratio, " by cycles" if cycles else " paired" if paired else "",
            d.get("throughput_pct"), d.get("limiter")))
    bench = statistics.median(ratios)
    letters.append(f["kernel_sha"])
    j["better"] = lim["better"]
    j["entries"][key] = {"kernel_sha": f["kernel_sha"], "bench": bench, "us": statistics.median(d["us"] for d in got.values()),
                         "measures": {m: statistics.median(v) for m, v in measures.items()},
                         "normal": not fails["normal"], "fast": not fails["fast"], "high": not fails["high"]}
    k.s["judge"] = j
    win = winners(k)
    stands = [t for t in FORMS if win[t] and win[t][0] == key]
    if stands:
        verdict = "stands as " + " and ".join(x.capitalize() for x in stands)
        if form == "normal" and "fast" in stands:
            verdict += " (failed as Normal, cheap and near: offered as Fast)"
    elif fails[form]:
        verdict = "refused as %s: over its limits" % form.capitalize()
    elif form == "fast":
        nb = win["normal"][1]["bench"] if win["normal"] else 1.0
        verdict = ("refused as Fast: %.3f of today is not at least %d %% cheaper than %.3f" % (bench, round(100 * (1 - k.p.d["fast_max"])), nb)
                   if bench > k.p.d["fast_max"] * nb else "passes as Fast, another is cheaper")
    elif form == "high":
        if not win["normal"]:
            verdict = "not yet High: there is no Normal winner to be better than"
        elif not better(j["entries"][key], win["normal"][1], lim["better"]):
            verdict = "refused as High: not better than Normal in %s by %g" % (lim["better"]["measure"], lim["better"]["min_gain"])
        else:
            verdict = "passes as High, another is better"
    else:
        verdict = "not cheaper than today's form" if bench >= 1 else "passes as Normal, another is cheaper"
    table = ("| recording | today us | yours us | spread us | n | MHz today / yours | yours / today | throughput %% | limiter |\n|%s\n%s\n" % ("---|" * 9, "\n".join(rows)))
    letter = ("# Round %d, room %s, %s form\n%s. Cost against today's form (median of recordings): %.3f\n\n%s\n## Over the %s limits\n%s\n"
              % (len(letters), name, form, verdict, bench, table, form.capitalize(), "\n".join("- " + x for x in fails[form]) or "- nothing"))
    out = k.room(name, "letter-%s-%d.md" % (form, len(letters)))
    write(out, letter)
    k.note("judge", "%s round %d: %s, %.3f of today" % (key, len(letters), verdict, bench))
    k.save()
    return [table.rstrip(), "%s: %s, %.3f of today; letter: %s" % (key, verdict, bench, out), expect(k, bench)]


# ---------------------------------------------------------------------------------------------- 7 play
def play(k, kernels, verdict, saved_ms):
    k.require("play")
    key = k.p.d["level_key"]
    if not key:
        raise Refused("config: 'level_key' is not named: the player must be able to switch the forms while playing")
    win = winners(k)
    have = {f: win[f][1] for f in FORMS if win[f]}
    files = {}
    for x in kernels:
        form, eq, p = x.partition("=")
        if not eq or form not in have or not os.path.isfile(p):
            raise Usage("--kernel FORM=FILE for each delivered form (%s), got %r" % (", ".join(have), x))
        if sha(p) != have[form]["kernel_sha"]:
            raise Refused("%s is not the file the judge passed as %s: what runs in the program must be the file that was judged" % (p, form))
        files[os.path.abspath(p)] = have[form]["kernel_sha"]
    lack = sorted(set(have) - {x.split("=")[0] for x in kernels})
    if lack:
        raise Refused("all forms are compared live in one run: no --kernel for %s" % ", ".join(lack))
    v = load(verdict, "verdict")
    why = []
    if v.get("format") != "runkit.experiment-verdict":
        why.append("not a verdict.json of runkit-experiment (format %r)" % v.get("format"))
    if v.get("verdict") != "PASS":
        why.append("the experiment's verdict is %r, not PASS" % v.get("verdict"))
    exp = v.get("experiment") or {}
    if exp.get("mode") != "inrun":
        why.append("not a live twin: the forms switched in one run (mode inrun)")
    if key not in (exp.get("differing") or []):
        why.append("the arms do not differ in the level key %s: the player's switch was not what flipped" % key)
    arms = {a.get("label"): a.get("env") or {} for a in v.get("arms") or []}
    if not any(k.program in str(x) for env in arms.values() for x in env.values()):
        why.append("no arm names program %s in its settings: this verdict is of something else" % k.program)
    lack = [f for f in have if key not in arms.get(f, {})]
    if lack:
        why.append("no arm labelled %s that sets %s (arms are labelled by the form)" % (", ".join(lack), key))
    elif len({arms[f][key] for f in have}) != len(have):
        why.append("two forms have the same value of %s" % key)
    runs = [r for r in v.get("runs") or [] if r.get("verdict") == "PASS"]
    if not runs or any((r.get("picture") or {}).get("verdict") != "OK" for r in runs):
        why.append("the picture was not checked by block in every run (runs[].picture)")
    comps = {c.get("cand"): c for c in v.get("comparisons") or []}
    for f in have:
        d = comps.get(f, {}).get("decision")
        if f == "high" and d in ("FASTER", "SLOWER", "SAME"):
            continue
        if d != "FASTER":
            why.append("%s is not FASTER in play (%s)" % (f.capitalize(), d) if f != "high" else "High has no decided cost in play (%s)" % d)
    ms = {}
    if {n.get("unit") for n in v.get("numbers") or []} == {"ms"}:
        ms = {f: c.get("median_base", 0) - c.get("median_cand", 0) for f, c in comps.items() if f in have}
    if saved_ms is not None:
        ms["normal"] = saved_ms
    if ms.get("normal", 0) <= 0:
        why.append("the metric is not in ms: give --saved-ms, the ms of a frame that Normal saves in play")
    if why:
        k.note("play", "REFUSED: " + "; ".join(why))
        k.save()
        raise Refused(why)
    bench = have["normal"]["bench"]
    share = ms["normal"] / ((1 - bench) * k.s["price"]["ms"])
    files[os.path.abspath(verdict)] = sha(verdict)
    k.s["play"] = {"forms": {f: e["kernel_sha"] for f, e in have.items()}, "saved_ms": ms["normal"], "saved_by_form": ms,
                   "bench": bench, "play_share": share, "files": files}
    k.note("play", "PASS: %.2f ms saved by Normal, %.2f of what the bench promised" % (ms["normal"], share))
    k.save()
    return ["CLOSED: %s, switched live by %s; Normal saves %.2f ms in play = %.2f of the bench's promise" % (
        ", ".join(have), key, ms["normal"], share)]


# ---------------------------------------------------------------------------------------------- history from before the tool
def adopt(k, src):
    """A record of work closed before the tool existed. It opens no gate: nothing can follow a closed record."""
    if os.path.isfile(k.file):
        raise Refused("%s has a state already" % k.program)
    d = load(src, "history")
    if d.get("format") != "runkit.kernel-history" or d.get("program") != k.program:
        raise Refused("%s: want format runkit.kernel-history for program %s" % (src, k.program))
    ms, bench, saved = (number(d, x, src, 0) for x in ("price_ms", "bench", "saved_ms"))
    ev = d.get("evidence")
    if not d.get("name") or not isinstance(ev, list) or not ev:
        raise Refused("%s: 'name' and 'evidence' (files that hold the figures) are needed" % src)
    files = {}
    for p in ev:
        p = p if os.path.isabs(p) else os.path.join(os.path.dirname(os.path.abspath(src)), p)
        if not os.path.isfile(p):
            raise Refused("evidence: no file %s" % p)
        files[p] = sha(p)
    if not 0 <= bench < 1 or ms <= 0 or saved <= 0:
        raise Refused("%s: price_ms > 0, 0 <= bench < 1, saved_ms > 0" % src)
    k.s.update(name=d["name"], adopted={"from": os.path.abspath(src), "files": files, "not_proven": d.get("not_proven", [])},
               price={"ms": ms, "scene": d.get("scene")},
               play={"saved_ms": saved, "bench": bench, "play_share": saved / ((1 - bench) * ms)})
    k.note("play", "adopted: closed before the tool, gates not run by it")
    k.save()
    return ["adopted as closed (gates not run by the tool): %.2f of the bench's promise reached in play" % k.s["play"]["play_share"]]


# ---------------------------------------------------------------------------------------------- status, next
def forms_of(k):
    """The three forms as status shows them: cost on the recordings, ms saved in play, picture measures, or why there is none."""
    out, price_ms = {}, (k.s.get("price") or {}).get("ms")
    if k.s.get("adopted"):
        p = k.s["play"]
        return {"normal": {"of_today": p["bench"], "saved_ms": p["saved_ms"], "picture": None},
                "fast": {"none": "closed before the three forms"}, "high": {"none": "closed before the three forms"}}
    win = winners(k)
    ms = (k.s.get("play") or {}).get("saved_by_form", {})
    for f in FORMS:
        if win[f]:
            e = win[f][1]
            out[f] = {"entry": win[f][0], "of_today": e["bench"], "us": e["us"], "ms_as_played": e["bench"] * price_ms,
                      "saved_ms": ms.get(f), "picture": e["measures"]}
        else:
            out[f] = {"none": waived(k, f) or "not judged"}
    return out


def summary(k):
    out = {"program": k.program, "name": k.s.get("name"), "price_ms": (k.s.get("price") or {}).get("ms")}
    out["forms"] = forms_of(k) if k.s.get("judge") or k.s.get("adopted") else {}
    if k.s.get("adopted"):
        return dict(out, stage="closed", closed=True, adopted=True, stands=[], why=[],
                    next="nothing: closed before the tool", play_share=k.s["play"]["play_share"])
    stands = []
    for st in STAGES:
        why = k.missing(st)
        if why:
            break
        stands.append(st)
    else:
        return dict(out, stage="closed", closed=True, adopted=False, stands=stands, why=[], next="nothing: closed",
                    play_share=k.s["play"]["play_share"])
    refused = st == "price" and bool((k.s.get("price") or {}).get("refused"))
    return dict(out, stage=st, closed=False, adopted=False, refused=refused, stands=stands, why=why, next=next_step(k, st, refused))


def next_step(k, st, refused):
    h, c = k.program, "runkit-kernel"
    if refused:
        return "leave this program: find one whose price is over the floor"
    if st == "price":
        return "%s price %s --from price.json" % (c, h)
    if st == "record":
        return "%s record %s --set NAME --scene S --dir D --replay report.json" % (c, h)
    if st == "goal":
        return "%s goal %s %s" % (c, h, "--by WHO" if pages(k) else "--init")
    if st == "plain":
        if not os.path.isdir(k.room("plain")):
            return "%s plain %s --open" % (c, h)
        return "mend the goal pages, then `goal` and `plain` again" if (k.s.get("plain") or {}).get("red") else \
            "%s plain %s --kernel F --by WHO --session S --result R..." % (c, h)
    w = k.s.get("write") or {}
    if st == "write":
        if not w.get("budget") or w.get("plain") != k.s["plain"]["id"]:
            return "%s write %s --budget today.json..." % (c, h)
        if self_owed(k):
            return "%s judge %s --self --result R... (today's program against itself, before a room opens)" % (c, h)
        for n, r in w["rooms"].items():
            owed = [f for f in FORMS if f not in r.get("forms", {})]
            if owed and not r.get("breach"):
                return "%s write %s --room %s --form %s --kernel F --session S" % (c, h, n, owed[0])
        return "%s write %s --room NAME --idea TEXT" % (c, h)
    if st == "judge":
        judged = (k.s.get("judge") or {}).get("entries", {})
        for form in ("normal", "fast", "high"):
            for n, r in sorted(w["rooms"].items()):
                sha_ = r.get("forms", {}).get(form, {}).get("kernel_sha")
                if sha_ and not r.get("breach") and judged.get(n + "/" + form, {}).get("kernel_sha") != sha_:
                    return "%s judge %s --room %s --form %s --result R..." % (c, h, n, form)
        return "send each writer the letters (new file: `write` and `judge` again), or give a form up: `judge %s --no-form F --why TEXT`" % h
    return "all forms live in one run of runkit-experiment (mode inrun, arms labelled by form), then `%s play %s --kernel normal=F ... --verdict verdict.json`" % (c, h)
