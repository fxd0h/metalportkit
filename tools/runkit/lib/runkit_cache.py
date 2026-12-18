"""Canonical cache directories, one per key set (used by runkit-cache and runkit-fresh-gate).

A program that builds a derived cache (compiled shaders, indexes, model files) is keyed by something that
changes when the cache becomes invalid. The registry TSV (key, dir, warm, prepped, note) says where the one
canonical cache for a key lives; a key is never in two canonical dirs. Config [cache]:
  registry   TSV path (default $MPK_RUNKIT_HOME/cache-registry.tsv)
  canon      parent of canonical dirs (default $MPK_RUNKIT_HOME/caches); a new key's dir is canon/<primary key>
  key_cmd    command template printing the binary's keys, one per line, primary last-resort first; {bin} is replaced
             (default: none: then only 'key arguments' work)
  key_regex  what a key looks like (default ^[0-9a-f]{16}$); an argument matching it is taken as a key itself
  subdir     directory inside a cache dir that holds one entry per key (default "keys"); a cache dir is "warm"
             for a key when <dir>/<subdir>/<key> exists
"""
import os, re, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import runkit_config as cfg

HDR = "key\tdir\twarm\tprepped\tnote"

def registry():
    return cfg.expand(cfg.get("cache", "registry", os.path.join(cfg.home(), "cache-registry.tsv")))
def canon():
    return cfg.expand(cfg.get("cache", "canon", os.path.join(cfg.home(), "caches")))
def subdir():
    return cfg.get("cache", "subdir", "keys")
def key_re():
    return re.compile(cfg.get("cache", "key_regex", r"^[0-9a-f]{16}$"))

class KeyError_(RuntimeError):
    """The binary's keys cannot be derived: a gate refuses, never guesses."""


def keys_of(arg):
    """Keys of a binary (or the argument itself when it looks like a key). The ONE derivation: `[cache] key_cmd`.
    Fail closed: no key_cmd, a failing key_cmd or a key_cmd that prints no key raises KeyError_ (callers refuse).
    MPK_RUNKIT_CACHE_KEY is no longer read (an environment variable must not replace the derivation)."""
    if key_re().match(arg):
        return [arg]
    if not os.path.isfile(arg):
        raise FileNotFoundError("no such binary: " + arg)
    if os.environ.get("MPK_RUNKIT_CACHE_KEY"):
        sys.stderr.write("runkit: MPK_RUNKIT_CACHE_KEY is ignored (keys come only from [cache] key_cmd)\n")
    cmd = cfg.get("cache", "key_cmd")
    if not cmd:
        raise KeyError_("no [cache] key_cmd: the keys of %s cannot be derived" % arg)
    try:
        r = subprocess.run(cmd.replace("{bin}", arg), shell=True, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=float(cfg.get("cache", "key_timeout", 60)))
    except subprocess.TimeoutExpired:
        raise KeyError_("key_cmd timed out for %s" % arg)
    if r.returncode != 0:
        raise KeyError_("key_cmd exited %d for %s: %s" % (r.returncode, arg, (r.stderr.strip().splitlines() or [""])[-1][:160]))
    out = [l.strip() for l in r.stdout.splitlines() if l.strip()]
    bad = [k for k in out if not key_re().match(k)]
    if bad:
        raise KeyError_("key_cmd printed something that is not a key (key_regex): %r" % bad[0][:40])
    if not out:
        raise KeyError_("key_cmd printed no key for %s" % arg)
    seen = []
    for k in out:
        if k not in seen:
            seen.append(k)
    return seen


def rows():
    try:
        return [l.split("\t") + [""] * 5 for l in open(registry()).read().splitlines()[1:] if l.strip()]
    except FileNotFoundError:
        return []

def register(key, d, warm, note=""):
    import time
    rs = [r for r in rows() if r[0] != key]
    rs.append([key, d, warm, time.strftime("%F"), note])
    os.makedirs(os.path.dirname(registry()), exist_ok=True)
    tmp = registry() + ".new.%d" % os.getpid()
    with open(tmp, "w") as f:
        f.write(HDR + "\n" + "".join("\t".join(r[:5]) + "\n" for r in rs))
    os.replace(tmp, registry())

def lookup(arg):
    """-> (exit_code, dir, message). 0 registered and present; 3 not registered (dir = where it would live); 4 row but dir gone."""
    ks = keys_of(arg)
    reg = {r[0]: r[1] for r in rows()}
    for k in ks:
        if k in reg:
            d = reg[k]
            if os.path.isdir(os.path.join(d, subdir())):
                return 0, d, ""
            return 4, d, "registered dir %s is missing (row for key %s)" % (d, k)
    return 3, os.path.join(canon(), ks[0]), "key(s) %s not in %s" % (" ".join(ks), registry())
