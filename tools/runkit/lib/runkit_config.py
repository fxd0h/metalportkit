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
import errno, fcntl, os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
import mpk_config as _c  # noqa: E402
from mpk_config import env  # noqa: E402,F401  (used by the tools)

COMP = "runkit"


def home():
    """The state directory of every runkit command, also of the shell ones (lib/runkit.sh asks `runkit_config.py --home`)."""
    h = os.environ.get("MPK_RUNKIT_HOME")
    if h:
        return os.path.expanduser(h)
    return _c.state_dir(COMP)


def _named_home():
    """Did somebody name the home? The default that a runkit command hands to its children does not count."""
    h = os.environ.get("MPK_RUNKIT_HOME")
    return bool(h) and h != os.environ.get("MPK_RUNKIT_HOME_AUTO")


def old_home():
    """~/.runkit when it stands BESIDE the home in use, else "". An older runkit may still hold a lock there (until 1.0)."""
    old = os.path.expanduser(_c.LEGACY_HOMES[COMP])
    if _named_home() or not os.path.isdir(old) or os.path.realpath(old) == os.path.realpath(home()):
        return ""
    return old


def lock_held(path):
    """Does somebody hold the lock file, shared or alone? Makes no file and removes none."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError as e:
        if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return True
        raise
    finally:
        os.close(fd)


def heavy_lock():
    return expand(get("heavy", "lock", os.path.join(home(), "heavy.lock")))


def old_heavy_lock():
    """The heavy lock in the old home, "" when there is none or [heavy] lock names one place for all versions."""
    if get("heavy", "lock") or not old_home():
        return ""
    return os.path.join(old_home(), "heavy.lock")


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
    if not os.environ.get("MPK_RUNKIT_HOME"):
        os.environ["MPK_RUNKIT_HOME"] = os.environ["MPK_RUNKIT_HOME_AUTO"] = home()
    return os.path.expandvars(os.path.expanduser(str(v)))


if __name__ == "__main__":
    # runkit_config.py section key [default]  -> prints the value (used by the shell tools)
    # runkit_config.py --home                 -> prints the state directory
    # runkit_config.py --heavy-held           -> prints the heavy lock that is held and exits 75; exits 0 when it is free
    if sys.argv[1:] == ["--home"]:
        print(home())
        sys.exit(0)
    if sys.argv[1:] == ["--heavy-held"]:
        for p in (heavy_lock(), old_heavy_lock()):
            if p and lock_held(p):
                print(p)
                sys.exit(75)
        sys.exit(0)
    v = get(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
    if isinstance(v, bool):
        v = "1" if v else "0"
    elif isinstance(v, list):
        v = " ".join(map(str, v))
    print(expand(v) if v is not None else "")
