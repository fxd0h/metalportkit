"""Configuration for runkit tools: a thin layer over the shared tools/lib/mpk_config.py (ARCHITECTURE.md 3.2).

Lookup of `section.key`, first hit wins:
  1. environment MPK_RUNKIT_<SECTION>_<KEY> (upper case);
  2. the file named by $MPK_RUNKIT_CONFIG (a runkit-only file whose tables are `[section]`; when it is set it is the
     ONLY file read, as before metalportkit.toml), and the deprecated $MPK_RUNKIT_HOME/runkit.toml;
  3. table [runkit.<section>] of the installed metalportkit.toml ($MPK_CONFIG, else ./metalportkit.toml, else
     $MPK_HOME/metalportkit.toml; ./runkit.toml and ~/.runkit/runkit.toml are merged there with a warning);
  4. the default.
MPK_RUNKIT_HOME is the state directory (locks, registries, logs); default $MPK_HOME/runkit (~/.metalportkit/runkit), or
~/.runkit when only that one exists. TOML: `tomllib` on Python 3.11+, else the shared subset parser (Python 3.9+).
"""
import os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
import mpk_config as _c  # noqa: E402
from mpk_config import env  # noqa: E402,F401  (used by the tools)

COMP = "runkit"


def home():
    h = os.environ.get("MPK_RUNKIT_HOME")
    if h:
        return os.path.expanduser(h)
    return _c.state_dir(COMP)


def _legacy_files():
    out = []
    p = os.environ.get("MPK_RUNKIT_CONFIG")
    if p:
        if not os.path.isfile(p):
            _c._warn("MPK_RUNKIT_CONFIG=%s: no such file" % p)
        else:
            out.append(p)
    hp = os.path.join(home(), "runkit.toml")
    if os.path.isfile(hp) and hp not in out:
        out.append(hp)
    return out


_cache = {}


def _legacy():
    if "t" not in _cache:
        t = {}
        for p in reversed(_legacy_files()):          # the first file wins: read it last
            t.update(_c.parse_file(p))
        _cache["t"] = t
    return _cache["t"]


def config_path():
    fs = _legacy_files()
    return fs[0] if fs else _c.config_path()


def _explicit():
    """MPK_RUNKIT_CONFIG names the one file (the pre-metalportkit.toml behaviour, kept exactly for existing setups)."""
    return bool(os.environ.get("MPK_RUNKIT_CONFIG"))


def _toml():
    """The merged runkit tables: [runkit.*] of metalportkit.toml overlaid by the legacy runkit-only files."""
    t = {} if _explicit() else {k: dict(v) if isinstance(v, dict) else v for k, v in _c.table(COMP).items()}
    for k, v in _legacy().items():
        if isinstance(v, dict):
            t.setdefault(k, {})
            if isinstance(t[k], dict):
                t[k].update(v)
        else:
            t[k] = v
    return t


def get(section, key, default=None):
    v = os.environ.get("MPK_RUNKIT_%s_%s" % (section.upper(), key.upper()))
    if v is not None:
        return v
    v = _legacy().get(section, {}).get(key)
    if v is None and not _explicit():
        v = _c.table(COMP, section).get(key)
    return default if v is None else v


def expand(v):
    """Expand ~ and $HOME-style variables in a path value; `$MPK_RUNKIT_HOME` is available."""
    if v is None:
        return None
    os.environ.setdefault("MPK_RUNKIT_HOME", home())
    return os.path.expandvars(os.path.expanduser(str(v)))


if __name__ == "__main__":
    # runkit_config.py section key [default]  -> prints the value (used by the shell tools)
    v = get(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
    if isinstance(v, bool):
        v = "1" if v else "0"
    elif isinstance(v, list):
        v = " ".join(map(str, v))
    print(expand(v) if v is not None else "")
