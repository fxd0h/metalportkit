"""The switch registry (format `runkit.switches 2`) and its checker. Stdlib only, Python >= 3.9.

One TSV file per project describes every environment switch: what value means off, whether it changes the translation
cache, whether it can be flipped in a running program, which counter proves it did something, what it needs, what it
conflicts with, which other switch it silently replaces, which code path it turns on, and which combinations a context
(play, measure) forbids. The tools read it to judge an arm BEFORE a run (static check, gate) and DURING a run (effects).

File: first line `# runkit.switches 2`, then a header line, then one row per switch. Columns (order free, extra ok):
  name         the variable name
  default      the value the program uses when the variable is unset ('unset' = no value)
  off          comma list of values that mean off; 'unset' in the list = an unset variable is off even when the default
               is on. Empty column = the built-in list '0,off,false,no' plus the empty string
  cache_class  yes | no | unknown: does the switch change a translation, a pipeline or a precooked artefact.
               unknown is treated as yes (fail closed)
  live         yes | no: can be flipped in a running program through its control channel
  effects      ';;' list of counters that prove the switch acted when it is on:
                 stat:FIELD[>N]   a sample field must exceed N (default 0) in at least one sample of the window
                 delta:FIELD[>N]  the increase of a sample field over the window must be > N
                 log:REGEX        a log line must match; with a group, its last captured number must be > 0
  depends      ';;' list of conditions that must hold when the switch is on (else the switch is inert: VOID)
  conflicts    ';;' list of conditions that must not hold when the switch is on (refused)
  overrides    ';;' list 'TARGET' or 'TARGET if COND': when this switch is on (and COND), TARGET does nothing
  consequences ';;' list 'COND => PATH': the code path the condition turns on (silent path changes made explicit)
  forbid       ';;' list 'CONTEXT: COND # reason': a combination refused in CONTEXT (play, measure, any)
  values       what a value may be, checked before a run: bool | int | num | size (N or NxN) | list (a,b,c) | path | re:REGEX |
               word|word|word. The off values and 'unset' always pass. Empty: only a number with a path glued to it is refused
  reader       the code location that reads the switch (file:line or file:function): where an effect counter goes
  status, source, note   free text (source = where the fact was read or measured)

Conditions: terms joined by '&'. A term is NAME (switch on), !NAME (switch off), NAME=V, NAME!=V, NAME>N, NAME<N,
NAME>=N, NAME<=N, NAME=* (set to anything), path:P (path P on via a consequence), !path:P. The value of an unset NAME
is its registry default. Numbers compare as floats.

The version-1 ledger (`name status conflict_rules`, no magic line) is read too: its conflict_rules become conflicts.
"""
import os
import re

MAGIC = "# runkit.switches 2"
DEFAULT_OFF = ("0", "off", "false", "no", "")
SEP = ";;"
COLUMNS = ("name", "default", "off", "cache_class", "live", "effects", "depends", "conflicts", "overrides",
           "consequences", "forbid", "status", "source", "reader", "note", "values")
_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_TERM = re.compile(r"^(!)?(path:[A-Za-z0-9_.\-]+|" + _NAME + r")(?:(=|!=|>=|<=|>|<)(.*))?$")


_NUM = r"-?(?:0x[0-9A-Fa-f]+|\d+(?:\.\d+)?)"
_VALUES = {"bool": "0|1|on|off|true|false|yes|no", "int": r"-?(?:0x[0-9A-Fa-f]+|\d+)", "num": _NUM, "size": r"\d+(?:x\d+)?",
           "list": r"[^,\s]+(?:,[^,\s]+)*", "path": r"\S+"}
_GLUED = re.compile(r"^" + _NUM + r"/[A-Za-z_.~]")


class RegistryError(Exception):
    pass


def _split(cell):
    cell = (cell or "").strip()
    if cell in ("", "-"):
        return []
    return [x.strip() for x in cell.split(SEP) if x.strip()]


class Switch:
    def __init__(self, row):
        self.row = row
        self.name = row["name"].strip()
        d = row.get("default", "").strip()
        self.default = None if d in ("", "unset", "-") else d
        off = row.get("off", "").strip()
        if off in ("", "-"):
            self.off = set(DEFAULT_OFF)
            self.unset_off = True
        else:
            vals = [v.strip() for v in off.split(",")]
            self.unset_off = "unset" in vals
            self.off = set(v for v in vals if v != "unset")
        cc = row.get("cache_class", "").strip().lower() or "unknown"
        self.cache_class = cc if cc in ("yes", "no") else "unknown"
        self.live = row.get("live", "").strip().lower() == "yes"
        self.effects = _split(row.get("effects"))
        self.depends = _split(row.get("depends"))
        self.conflicts = _split(row.get("conflicts"))
        self.overrides = []
        for x in _split(row.get("overrides")):
            t, _, c = x.partition(" if ")
            self.overrides.append((t.strip(), c.strip()))
        self.consequences = []
        for x in _split(row.get("consequences")):
            if "=>" not in x:
                raise RegistryError("%s: consequence without '=>': %r" % (self.name, x))
            c, p = x.split("=>", 1)
            self.consequences.append((c.strip(), p.strip()))
        self.forbid = []
        for x in _split(row.get("forbid")):
            ctx, _, rest = x.partition(":")
            cond, _, why = rest.partition("#")
            self.forbid.append((ctx.strip(), cond.strip(), why.strip()))
        self.status = row.get("status", "").strip()
        self.source = row.get("source", "").strip()
        self.note = row.get("note", "").strip()
        self.reader = (row.get("reader") or "").strip()
        self.values = (row.get("values") or "").strip()
        if self.values == "-":
            self.values = ""

    def refused(self, v):
        """Why the program cannot mean anything by the value v, or ''. A program reads a value it does not know as unset or 0
        without a word, and the arm then runs as something else."""
        if v in self.off or v == "unset":
            return ""
        t = self.values
        if not t:
            return "a path is glued to a number" if _GLUED.match(v) else ""
        if t.startswith("re:"):
            ok = re.fullmatch(t[3:], v) is not None
        elif t in _VALUES:
            ok = re.fullmatch(_VALUES[t], v) is not None
        else:
            ok = v in [x.strip() for x in t.split("|")]
        return "" if ok else "the row allows %s" % t

    def value(self, env):
        v = env.get(self.name)
        return self.default if v is None else v

    def on(self, env):
        if self.name not in env:
            if self.unset_off:
                return False
            return self.default is not None and self.default not in self.off
        return env[self.name] not in self.off

    @property
    def cache_affecting(self):
        return self.cache_class != "no"


class Registry:
    def __init__(self, switches, version, path=""):
        self.by_name = {}
        for s in switches:
            self.by_name[s.name] = s
        self.version = version
        self.path = path

    def __contains__(self, name):
        return name in self.by_name

    def get(self, name):
        return self.by_name.get(name)

    # ------------------------------------------------------------------ conditions
    def _on(self, name, env):
        s = self.by_name.get(name)
        if s is not None:
            return s.on(env)
        v = env.get(name)
        return v is not None and v not in DEFAULT_OFF

    def _value(self, name, env):
        s = self.by_name.get(name)
        return s.value(env) if s is not None else env.get(name)

    def holds(self, cond, env, paths=None):
        """True when every '&' term of cond holds for env (a dict NAME -> value). paths: the set of active paths."""
        cond = cond.strip()
        if not cond:
            return True
        for term in cond.split("&"):
            if not self._term(term.strip(), env, paths):
                return False
        return True

    def _term(self, term, env, paths):
        m = _TERM.match(term)
        if not m:
            raise RegistryError("bad condition term %r" % term)
        neg, name, op, val = m.groups()
        if name.startswith("path:"):
            if op:
                raise RegistryError("path terms take no operator: %r" % term)
            if paths is None:
                paths = self.paths(env)
            r = name[5:] in paths
        elif op is None:
            r = self._on(name, env)
        else:
            r = compare(self._value(name, env), op, val.strip())
        return (not r) if neg else r

    def paths(self, env):
        """Active code paths: every consequence whose condition holds (consequences may not name paths)."""
        out = set()
        for s in self.by_name.values():
            for c, p in s.consequences:
                if self.holds(c, env, paths=set()):
                    out.add(p)
        return out

    # ------------------------------------------------------------------ the checks
    def check_arm(self, env, context="any", touched=None):
        """Static check of one arm before a run. env: the full launch environment (dict). touched: the names the arm
        sets on purpose (default: every registry name in env). Returns a list of findings
        (kind, name, message) with kind in UNKNOWN, CONFLICT, FORBIDDEN, DEPENDS, OVERRIDDEN."""
        touched = list(touched) if touched is not None else [n for n in env if n in self.by_name]
        out = []
        for n in touched:
            if n not in self.by_name:
                out.append(("UNKNOWN", n, "not in the switch registry: its effect cannot be checked"))
        for n in touched:
            s = self.by_name.get(n)
            why = s.refused(env[n]) if s is not None and n in env else ""
            if why:
                out.append(("VALUE", n, "%r is not a value of this switch: %s" % (env[n], why)))
        paths = self.paths(env)
        for s in self.by_name.values():
            v1 = self.version == 1           # v1 pair rules hold whatever the switch's own value
            if not v1 and not s.on(env):
                continue
            for c in s.conflicts:
                if self.holds(c, env, paths):
                    out.append(("CONFLICT", s.name, (c if v1 else "%s is on and %s holds" % (s.name, c))))
            if v1 and not s.on(env):
                continue
            if s.name in touched:
                for c in s.depends:
                    if not self.holds(c, env, paths):
                        out.append(("DEPENDS", s.name, "%s is on but needs %s (inert without it)" % (s.name, c)))
            for t, c in s.overrides:
                if t in touched and self._on(t, env) and self.holds(c, env, paths):
                    out.append(("OVERRIDDEN", t, "%s is on but %s overrides it%s" % (t, s.name, (" (" + c + ")") if c else "")))
        for s in self.by_name.values():
            for ctx, c, why in s.forbid:
                if ctx in (context, "any") and self.holds(c, env, paths):
                    out.append(("FORBIDDEN", s.name, "forbidden in %s: %s%s" % (ctx, c, (" - " + why) if why else "")))
        return dedupe(out)

    def effects_of(self, names, env):
        """(name, spec) for every effect counter of the switches in names that are on in env."""
        return [(n, e) for n in names if n in self.by_name and self.by_name[n].on(env) for e in self.by_name[n].effects]

    def lint(self):
        """Problems in the registry itself: bad conditions, unknown targets, consequence/path loops."""
        out = []
        known_paths = {p for s in self.by_name.values() for _, p in s.consequences}
        for s in self.by_name.values():
            conds = list(s.depends) + list(s.conflicts) + [c for _, c in s.overrides] + [c for c, _ in s.consequences] + \
                [c for _, c, _ in s.forbid]
            for c in conds:
                for term in [t.strip() for t in c.split("&") if t.strip()]:
                    m = _TERM.match(term)
                    if not m:
                        out.append("%s: bad condition term %r" % (s.name, term))
                        continue
                    nm = m.group(2)
                    if nm.startswith("path:") and nm[5:] not in known_paths:
                        out.append("%s: path %r is not produced by any consequence" % (s.name, nm[5:]))
            for c, _ in s.consequences:
                if "path:" in c:
                    out.append("%s: a consequence condition may not name a path: %r" % (s.name, c))
            for t, _ in s.overrides:
                if t not in self.by_name:
                    out.append("%s: overrides unknown switch %s" % (s.name, t))
            for ctx, _, _ in s.forbid:
                if not re.match(r"^[a-z][a-z0-9_-]*$", ctx):
                    out.append("%s: bad forbid context %r" % (s.name, ctx))
            if s.values.startswith("re:"):
                try:
                    re.compile(s.values[3:])
                except re.error as x:
                    out.append("%s: bad values regex: %s" % (s.name, x))
            elif s.values and s.values not in _VALUES and "|" not in s.values:
                out.append("%s: bad values %r" % (s.name, s.values))
            for e in s.effects:
                try:
                    parse_effect(e)
                except RegistryError as x:
                    out.append("%s: %s" % (s.name, x))
            if self.version >= 2 and s.cache_class == "unknown":
                out.append("%s: cache_class is not yes/no (treated as yes)" % s.name)
        return out


def compare(have, op, want):
    if op == "=" and want == "*":
        return have is not None and have != ""
    if have is None:
        return op == "!=" and want not in ("", "unset")
    if op in ("=", "!="):
        r = have == want
        return r if op == "=" else not r
    try:
        a, b = float(have), float(want)
    except ValueError:
        return False
    return {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]


def dedupe(xs):
    seen, out = set(), []
    for x in xs:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def arrived_only(name, spec):
    """Does this effect only read the setting back ("... NAME=1")? Then it proves that the value arrived, never that the switch acted."""
    kind, _, rest = spec.partition(":")
    return kind == "log" and re.search(r"(?<![A-Za-z0-9_])%s\\?=" % re.escape(name), rest) is not None


def parse_effect(spec):
    """'stat:F>N' / 'delta:F>N' / 'log:REGEX' -> (kind, field_or_regex, threshold)."""
    kind, _, rest = spec.partition(":")
    if kind in ("stat", "delta"):
        m = re.match(r"^([A-Za-z0-9_.]+)\s*(?:>\s*(-?[0-9.]+))?$", rest.strip())
        if not m:
            raise RegistryError("bad effect %r" % spec)
        return kind, m.group(1), float(m.group(2) or 0)
    if kind == "log":
        try:
            re.compile(rest)
        except re.error as x:
            raise RegistryError("bad effect regex %r: %s" % (spec, x))
        return kind, rest, 0.0
    raise RegistryError("bad effect kind %r (stat:, delta:, log:)" % spec)


def eval_effect(spec, samples, log_lines):
    """Evaluate one effect counter. samples: list of dicts (t + fields, in time order, already cut to the window);
    log_lines: the log lines to search. Returns (value or None, ok bool, how)."""
    kind, what, thr = parse_effect(spec)
    if kind in ("stat", "delta"):
        vals = [num(s.get(what)) for s in samples if num(s.get(what)) is not None]
        if not vals:
            return None, False, "field %s absent from the samples" % what
        v = max(vals) if kind == "stat" else vals[-1] - vals[0]
        return v, v > thr, "%s %s=%g" % (kind, what, v)
    rx = re.compile(what)
    count, last = 0, None
    for ln in log_lines:
        m = rx.search(ln)
        if m:
            count += 1
            if m.groups():
                last = num(m.group(1))
    if count == 0:
        return 0, False, "no log line matched"
    if last is not None:
        return last, last > 0, "last captured value %g (%d lines)" % (last, count)
    return count, True, "%d lines matched" % count


def num(x):
    if x is None:
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def load(path):
    if not os.path.isfile(path):
        raise RegistryError("no switch registry at %s" % path)
    lines = open(path, encoding="utf-8").read().splitlines()
    if not lines:
        raise RegistryError("empty switch registry %s" % path)
    version = 1
    if lines[0].startswith("# runkit.switches"):
        try:
            version = int(lines[0].split()[2])
        except (IndexError, ValueError):
            raise RegistryError("bad magic line in %s" % path)
        if version != 2:
            raise RegistryError("unsupported registry version %d in %s" % (version, path))
        lines = lines[1:]
    lines = [l for l in lines if l.strip() and not l.startswith("#")]
    if not lines:
        raise RegistryError("registry %s has no header" % path)
    hdr = lines[0].split("\t")
    if "name" not in hdr:
        raise RegistryError("registry %s has no 'name' column" % path)
    rows = [dict(zip(hdr, l.split("\t") + [""] * len(hdr))) for l in lines[1:]]
    if version == 1:
        rows = [_from_v1(r) for r in rows]
    return Registry([Switch(r) for r in rows if r["name"].strip()], version, path)


def _from_v1(r):
    """v1 'A=v|B=v;C>0|D=1' pair rules: each pair becomes a conflict on both names' rows as a conjunction."""
    out = dict(r)
    out.setdefault("default", "unset")
    out["off"] = "0,off,false,no,unset"
    pairs = [x.split("|", 1) for x in (r.get("conflict_rules") or "").split(";") if "|" in x]
    out["conflicts"] = SEP.join("%s & %s" % (a, b) for a, b in pairs)
    return out


def env_file(path):
    """KEY=VALUE lines (# comments, blank lines skipped; a leading 'export ' is ignored)."""
    env = {}
    for ln in open(path, encoding="utf-8", errors="replace").read().splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        if ln.startswith("export "):
            ln = ln[7:]
        if "=" in ln:
            k, v = ln.split("=", 1)
            env[k.strip()] = v
    return env


# ---------------------------------------------------------------------------------------------- sync: merge + binary
LIST_COLS = ("depends", "conflicts", "overrides", "consequences", "forbid")


def merge_rows(base, parts, override=False):
    """Merge registry rows (dicts) by name, in order. Scalars: a later non-empty cell wins (cache_class: a later
    'unknown' never replaces yes/no); list columns: union in order. override=True (hand rules): scalars always win
    when non-empty, lists are appended."""
    for rows in parts:
        for r in rows:
            n = (r.get("name") or "").strip()
            if not n:
                continue
            cur = base.setdefault(n, {"name": n})
            for c, v in r.items():
                v = (v or "").strip()
                if c == "name" or v in ("", "-"):
                    continue
                if c in LIST_COLS:
                    have = _split(cur.get(c))
                    for x in _split(v):
                        if x not in have:
                            have.append(x)
                    cur[c] = SEP.join(have)
                elif c == "cache_class" and v.lower() not in ("yes", "no") and not override:
                    cur.setdefault(c, v)
                else:
                    cur[c] = v
    return base


def write(rows, path, comments=()):
    cols = list(COLUMNS) + sorted({c for r in rows.values() for c in r} - set(COLUMNS))
    with open(path, "w", encoding="utf-8") as f:
        f.write(MAGIC + "\n")
        for c in comments:
            f.write("# " + c.replace("\n", " ") + "\n")
        f.write("\t".join(cols) + "\n")
        for n in sorted(rows):
            f.write("\t".join((rows[n].get(c) or "").replace("\t", " ").replace("\n", " ") for c in cols) + "\n")


def binary_names(path, prefixes):
    """Names with one of the prefixes found in a binary's bytes. Literals are packed without separators, so a run is
    cut where the next prefix starts; the caller removes the packing artefacts against the registry."""
    data = open(path, "rb").read()
    alt = b"|".join(re.escape(p.encode()) for p in prefixes)
    rx = re.compile(b"(?<![A-Za-z0-9])((?:" + alt + b")(?:(?!" + alt + b")[A-Z0-9_])*[A-Z0-9])")
    return {m.decode() for m in rx.findall(data)}


def binary_gaps(registry, path, prefixes):
    """Names in the binary that are not in the registry. Packing artefacts are dropped: a candidate that is the start
    of a registered name (cut literal), or a registered name followed by characters that do not start with '_'
    (the next literal glued on). A registered name + '_...' is a real new name and is reported."""
    names = sorted(registry.by_name)
    out = []
    for c in sorted(binary_names(path, prefixes)):
        if c in registry.by_name:
            continue
        if any(n.startswith(c) for n in names):
            continue
        if any(c.startswith(n) and not c[len(n):].startswith("_") for n in names):
            continue
        out.append(c)
    return out
