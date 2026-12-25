"""The one configuration module of the tools (ARCHITECTURE.md 3.2). Stdlib only, Python >= 3.9.

Lookup of `comp.section.key` (the `section` part may be empty or dotted), first hit wins:
  1. the command-line flag (passed by the caller as `flag=`);
  2. environment `MPK_<COMP>_<SECTION>_<KEY>` (upper case, dots become underscores);
  3. the file `$MPK_CONFIG`, else `./metalportkit.toml`, else `$MPK_HOME/metalportkit.toml`, table `[comp.section]`;
  4. the built-in default (the caller's `default=`).
State lives in `$MPK_HOME/<comp>/` (`MPK_HOME` defaults to `~/.metalportkit`). Legacy names are handled here only:
`runkit.toml` / `labfarm.toml` (their tables are read as `[runkit.*]` / `[labfarm.*]`) and the old state directories
`~/.runkit`, `~/.labfarm`, each with one warning on stderr.

    from mpk_config import get, table, state_dir
    lock = get("runkit", "heavy.lock", default="heavy.lock")
"""
import ast
import os
import re
import sys

LEGACY_FILES = {"runkit": "runkit.toml", "labfarm": "labfarm.toml"}
LEGACY_HOMES = {"runkit": "~/.runkit", "labfarm": "~/.labfarm"}
_warned = set()
_cache = {}


def _warn(msg):
    if msg not in _warned:
        _warned.add(msg)
        prog = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else "metalportkit"
        print("%s: %s" % (prog, msg), file=sys.stderr)


def home():
    return os.path.expanduser(os.environ.get("MPK_HOME", "~/.metalportkit"))


def state_dir(comp, create=False):
    """`$MPK_HOME/<comp>`; the pre-1.0 directory (`~/.runkit`, `~/.labfarm`) is used when only it exists."""
    new = os.path.join(home(), comp)
    old = os.path.expanduser(LEGACY_HOMES.get(comp, ""))
    if not os.path.isdir(new) and old and os.path.isdir(old):
        _warn("state directory %s is deprecated, move it to %s" % (old, new))
        return old
    if create:
        os.makedirs(new, exist_ok=True)
    return new


def config_path():
    for p in (os.environ.get("MPK_CONFIG"), "metalportkit.toml", os.path.join(home(), "metalportkit.toml")):
        if p and os.path.isfile(p):
            return p
    return None


# ---- TOML -------------------------------------------------------------------------------------------------------

def _strip_comment(line):
    out, q = [], None
    for ch in line:
        if q:
            out.append(ch)
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).strip()


class TomlSubsetError(ValueError):
    """A TOML construct the Python < 3.11 subset parser does not read."""


def _inline_table(t):
    """`{ A = "x", b = 1 }` on one line; a value may be an array or another inline table."""
    if not t.endswith("}"):
        raise TomlSubsetError("an inline table must end on its line: %r" % t)
    parts, depth, q, cur = [], 0, None, ""
    for ch in t[1:-1]:
        if q:
            q = None if ch == q else q
        elif ch in "\"'":
            q = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        if ch == "," and not depth and not q:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    out = {}
    for p in parts + ([cur] if cur.strip() else []):
        k, eq, v = p.partition("=")
        if not eq or not k.strip() or not v.strip():
            raise TomlSubsetError("cannot read %r in the inline table %r" % (p.strip(), t))
        out[k.strip().strip('"')] = _value(v)
    return out


def _value(text):
    t = text.strip()
    if t.startswith('"""') or t.startswith("'''"):
        raise TomlSubsetError("multi-line strings need Python >= 3.11 (tomllib) or a one-line string")
    if t.startswith("{"):
        return _inline_table(t)
    if len(t) >= 2 and t[0] == "'" and t[-1] == "'" and "'" not in t[1:-1]:
        return t[1:-1]                      # TOML literal string: no escapes
    t = re.sub(r"\btrue\b", "True", re.sub(r"\bfalse\b", "False", t))
    try:
        return ast.literal_eval(t)
    except (ValueError, SyntaxError) as e:
        raise TomlSubsetError("cannot read value %r without tomllib (Python >= 3.11): %s" % (text.strip(), e))


def parse_toml_subset(text):
    """[tables], [a.b], strings, integers, floats, booleans, arrays (also over several lines), inline tables, # comments."""
    root = cur = {}
    pending = ""
    for raw in text.splitlines():
        line = _strip_comment(raw)
        if pending:
            line = pending + " " + line
            pending = ""
        if not line:
            continue
        if line.count("[") != line.count("]") and not line.startswith("["):
            pending = line
            continue
        m = re.match(r"^\[([A-Za-z0-9_.\-]+)\]$", line)
        if m:
            cur = root
            for part in m.group(1).split("."):
                cur = cur.setdefault(part, {})
            continue
        k, _, v = line.partition("=")
        cur[k.strip().strip('"')] = _value(v)
    return root


def parse(text):
    """TOML text to a dict: `tomllib` when present (3.11+), else `tomli` when installed, else the subset parser
    (raises TomlSubsetError with the construct it cannot read; the caller says which file)."""
    try:
        import tomllib
        return tomllib.loads(text)
    except ImportError:
        pass
    try:
        import tomli
        return tomli.loads(text)
    except ImportError:
        return parse_toml_subset(text)


def parse_file(path):
    """parse() of a file; a construct the subset parser cannot read names the file and how to fix it."""
    with open(path, "rb") as f:
        text = f.read().decode()
    try:
        return parse(text)
    except TomlSubsetError as e:
        raise SystemExit("%s: %s: %s (Python %d.%d; install tomli or use Python >= 3.11)"
                         % (os.path.basename(sys.argv[0] or "metalportkit"), path, e, sys.version_info[0], sys.version_info[1]))


def load(force=False):
    """The whole configuration as a dict (empty when there is no file)."""
    if "t" in _cache and not force:
        return _cache["t"]
    t = {}
    p = config_path()
    if p:
        t = parse_file(p)
    for comp, name in LEGACY_FILES.items():
        for lp in (name, os.path.join(os.path.expanduser(LEGACY_HOMES[comp]), name), os.path.join(home(), comp, name)):
            if os.path.isfile(lp):
                _warn("%s is deprecated, move its tables to [%s.*] in metalportkit.toml" % (lp, comp))
                old = parse_file(lp)
                merged = dict(old)
                merged.update(t.get(comp, {}))
                t.setdefault(comp, {}).update(merged)
                break
    _cache["t"] = t
    return t


def table(comp, section=""):
    """The dict at `[comp.section]` ({} when absent)."""
    t = load().get(comp, {})
    for part in [p for p in section.split(".") if p]:
        t = t.get(part, {}) if isinstance(t, dict) else {}
    return t if isinstance(t, dict) else {}


def env(name, default=None):
    """The environment value of an MPK_* name, else of the name it had before the prefix (MPK_RUNKIT_X was RUNKIT_X)."""
    v = os.environ.get(name)
    if v is None and name.startswith("MPK_"):
        v = os.environ.get(name[4:])
    return default if v is None else v


def env_name(comp, key):
    return "MPK_%s_%s" % (comp.upper().replace("-", ""), key.upper().replace(".", "_").replace("-", "_"))


def get(comp, key, default=None, flag=None):
    """`key` is `section.key` or just `key`. See the module docstring for the order."""
    if flag is not None:
        return flag
    v = os.environ.get(env_name(comp, key))
    if v is not None:
        return v
    section, _, leaf = key.rpartition(".")
    v = table(comp, section).get(leaf)
    return default if v is None else v


def get_bool(comp, key, default=False, flag=None):
    v = get(comp, key, None, flag)
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def get_int(comp, key, default=None, flag=None):
    v = get(comp, key, None, flag)
    return default if v is None else int(v)


def get_path(comp, key, default=None, flag=None):
    v = get(comp, key, default, flag)
    return None if v is None else os.path.expandvars(os.path.expanduser(str(v)))
