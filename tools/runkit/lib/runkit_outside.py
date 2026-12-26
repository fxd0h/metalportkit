"""runkit outside: start a program of somebody else where it can see and send nothing of ours. Stdlib only."""
import os, re, shutil, subprocess, sys

import runkit_config as cfg
import runkit_jobs as J
import runkit_secrets as secrets

USAGE = """runkit outside [--give FILE ...] [--word TEXT ...] [--keep-env NAME ...] -- COMMAND...
  Run COMMAND in a new empty folder outside every repository. Some programs pack the folder they are started in, or the repository around it,
  and send it. Refused (78) before anything starts when
    - an argument is a path inside a git repository (give a copy instead: --give FILE puts one into the folder; name it by its file name)
    - an argument, or a file that is given, holds a private word: --word, or [outside] words = ["..."] in the settings
    - the folder would lie inside a repository
  Variables that look like a secret, and every one that names a private word or a path inside a repository, are left out; --keep-env NAME keeps one.
  This is no sandbox: the program can still open any file of yours by its full path. Its folder stays ($MPK_RUNKIT_HOME/outside/ID); its exit code is returned."""


def repo_of(p):
    """The git repository a path lies in, or None."""
    p = os.path.realpath(p)
    while True:
        if os.path.exists(os.path.join(p, ".git")):
            return p
        if os.path.dirname(p) == p:
            return None
        p = os.path.dirname(p)


def paths_in(arg):
    """The parts of an argument that are existing paths: itself, or behind `=`, `@` or `:`."""
    out = []
    for x in [arg] + re.split(r"[=@,:]", arg) + re.findall(r"~?/[\w./+@%-]+", arg):          # the last: a path inside the text of `sh -c`
        x = os.path.expanduser(x)
        if x and os.path.exists(x) and ("/" in x or x in (".", "..") or os.path.isfile(x)):
            out.append(x)
    return out


def refuse(why):
    sys.stderr.write("runkit outside: refused: %s\n" % why)
    return 78


def main(argv):
    o, i = {"--give": [], "--word": [], "--keep-env": []}, 0
    while i < len(argv) and argv[i] != "--":
        if argv[i] in o and i + 1 < len(argv):
            o[argv[i]].append(argv[i + 1])
            i += 2
            continue
        sys.stderr.write(USAGE + "\n")
        return 0 if argv[i] in ("-h", "--help") else 2
    cmd = argv[i + 1:]
    if not cmd:
        sys.stderr.write(USAGE + "\n")
        return 2
    words = cfg.get("outside", "words", []) or []
    words = [w for w in ([x.strip() for x in words.split(",")] if isinstance(words, str) else list(words)) + o["--word"] if w]
    has = lambda text: next((w for w in words if w.lower() in text.lower()), None)
    for a in cmd[1:]:
        w = has(a)
        if w:
            return refuse("the argument %r holds the private word %r. Say it without the name" % (a[:80], w))
        for p in paths_in(a):
            if repo_of(p):
                return refuse("the argument %r is inside the repository %s. Give a copy: --give %s, and name it %s" % (a[:120], repo_of(p), p, os.path.basename(os.path.abspath(p))))
    for g in o["--give"]:
        if not os.path.isfile(g):
            return refuse("--give takes one file, %s is none" % g)
        with open(g, "rb") as f:
            w = has(f.read().decode("utf-8", "replace") + " " + os.path.basename(g))
        if w:
            return refuse("%s holds the private word %r" % (g, w))
    d = os.path.join(cfg.home(), "outside", J.new_id())
    os.makedirs(d)
    if repo_of(d):
        return refuse("%s lies inside the repository %s: set MPK_RUNKIT_HOME to a folder outside" % (d, repo_of(d)))
    for g in o["--give"]:
        shutil.copy(g, d)
    env, out = {}, []
    for k, v in os.environ.items():
        bad = secrets.is_secret(k) or has(k + "=" + v) or k.startswith("GIT_") or k == "OLDPWD" or (k != "PATH" and any(os.path.isabs(x) and os.path.exists(x) and repo_of(x) for x in v.split(":")))
        if bad and k not in o["--keep-env"]:
            out.append(k)
        else:
            env[k] = v
    env["PWD"] = d
    sys.stderr.write("runkit outside: in %s%s\n" % (d, "; left out of its environment: " + ", ".join(sorted(out)) if out else ""))
    try:
        return subprocess.call(cmd, cwd=d, env=env)
    except OSError as x:
        sys.stderr.write("runkit outside: cannot start %s: %s\n" % (cmd[0], x))
        return 127
