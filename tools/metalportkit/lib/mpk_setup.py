"""metalportkit setup and the client part of metalportkit doctor. The work is in mpk_clients.py."""
import json
import os
import sys

import mpk_exit
from mpk_clients import ALL, NAME, State, Trouble, expand

HELP = """metalportkit setup: connect the agent kit (skills, MCP server, hooks) to your coding agents.

  metalportkit setup [--client claude|codex|agy|opencode]... [--all-detected] [--yes] [--dry-run] [--allow-jobs] [--prefix DIR]
  metalportkit setup --remove [--client ...]... [--yes] [--dry-run]

  --client X       this client; repeat for more. It has to be there, or setup fails
  --all-detected   every client found on this machine (what happens without --client)
  --yes            do not ask before each change
  --dry-run        print the changes, make none
  --allow-jobs     let the server's run_job start jobs (MPK_ALLOW_QUEUE=1); without it run_job only says what it would do
  --remove         take out exactly what setup put in, and put back what it replaced
  --prefix DIR     where install.sh put the commands (default ~/.local)

A second run changes nothing. Each file is copied to ~/.metalportkit/setup/backups/DATE before it is changed. A file that cannot be read
is left alone and setup fails. Restart the client afterwards. Exit: 0 done, 1 something was not done, 2 usage."""


def arguments(argv, flags, usage):
    """(clients, {flag: bool}, prefix) or None after a message."""
    clients, on, prefix, i = [], {f: False for f in flags}, "~/.local", 0
    while i < len(argv):
        a = argv[i]
        if a in ("--client", "--prefix") and i + 1 < len(argv):
            i += 1
            if a == "--prefix":
                prefix = argv[i]
            elif argv[i] not in ALL:
                sys.stderr.write("metalportkit: unknown client %s (%s)\n" % (argv[i], ", ".join(ALL)))
                return None
            elif argv[i] not in clients:
                clients.append(argv[i])
        elif a in on:
            on[a] = True
        else:
            sys.stderr.write("metalportkit: unknown argument %s\n%s\n" % (a, usage))
            return None
        i += 1
    return clients, on, expand(prefix)


def ask(question):
    """yes, no, or None when there is nobody to ask."""
    try:
        with open("/dev/tty", "r+b", buffering=0) as t:
            t.write(("%s [y/N] " % question).encode())
            return t.readline().strip().lower() in (b"y", b"yes")
    except OSError:
        return None


def setup(argv):
    if "-h" in argv or "--help" in argv:
        print(HELP)
        return mpk_exit.OK
    got = arguments(argv, ("--all-detected", "--yes", "--dry-run", "--remove", "--allow-jobs"), "try: metalportkit setup --help")
    if got is None:
        return mpk_exit.USAGE
    names, on, prefix = got
    if names and on["--all-detected"]:
        sys.stderr.write("metalportkit: --client and --all-detected do not go together\n")
        return mpk_exit.USAGE
    try:
        st = State()
    except Trouble as e:
        sys.stderr.write("metalportkit setup: %s\n" % e)
        return mpk_exit.NEGATIVE
    if on["--remove"]:
        return remove(st, names, on, prefix)
    clients = [ALL[n](prefix, on["--allow-jobs"]) for n in names or ALL]
    if not names:
        clients = [c for c in clients if c.exe]
        if not clients:
            print("setup: no coding agent found on this machine (%s); nothing to connect" % ", ".join(ALL))
            return mpk_exit.OK
    python = clients[0].python
    if not os.access(python, os.X_OK):
        sys.stderr.write("metalportkit setup: %s is not there: run install.sh%s first (the clients start the server with it)\n" % (
            python, "" if prefix == expand("~/.local") else " --prefix " + prefix))
        return mpk_exit.NEGATIVE
    bad, todo = 0, 0
    for c in clients:
        print("%s (%s)" % (c.title, c.exe or "not found"))
        try:
            steps = c.plan(st)
            if not steps:
                print("  %s: all there, nothing to change" % c.name)
                left = c.left_for_user()
                if left:
                    print("  %s: LEFT FOR YOU: %s: %s" % (c.name, left[0], left[1]))
                continue
            for group in ("skill", "server", "hooks"):
                part = [s for s in steps if s[0].startswith(group)]
                if not part:
                    continue
                for text, _ in part:
                    print("  %s: %s%s" % (c.name, "would do: " if on["--dry-run"] else "", text))
                if on["--dry-run"]:
                    continue
                yes = on["--yes"] or ask("  do this?")
                if yes is None:
                    sys.stderr.write("metalportkit setup: nobody to ask (no terminal): nothing changed; run  metalportkit setup --yes\n")
                    return mpk_exit.NEGATIVE
                if not yes:
                    print("  %s: not done, as you said" % c.name)
                    todo += 1
                    continue
                for _, do in part:
                    do()
            if not on["--dry-run"]:
                for status, what, detail, fix in c.look(os.getcwd()):
                    if status == "ok":
                        print("  %s: ok %s: %s" % (c.name, what, detail))
                    elif c.left_for_user() and what == "hooks" and status == "absent":
                        print("  %s: LEFT FOR YOU: hooks %s: %s" % (c.name, detail, fix))
                    elif status == "broken" and not todo:
                        bad += 1
                        sys.stderr.write("  %s: FAIL %s: %s\n" % (c.name, what, detail))
        except (Trouble, OSError) as e:
            bad += 1
            sys.stderr.write("  %s: FAIL %s\n" % (c.name, e))
    if on["--dry-run"]:
        print("setup: DRY RUN, nothing was changed")
    elif not bad:
        print("setup: done%s. Restart the clients: they read these files when they start" % ("; %d part(s) not done, as you said" % todo if todo else ""))
    return mpk_exit.NEGATIVE if bad else mpk_exit.OK


def remove(st, names, on, prefix):
    bad = 0
    there = [n for n in st.d["clients"] if n in ALL and (not names or n in names)]
    if not there:
        print("setup: nothing of ours is recorded in %s" % st.path)
        return mpk_exit.OK
    for n in there:
        c, rec = ALL[n](prefix), st.d["clients"][n]
        print(c.title)
        what = "%d skill links, %s%d file(s): %s" % (len(rec["links"]), "the server, " if rec["server"] else "", len(rec["files"]), " ".join(rec["files"]))
        if on["--dry-run"]:
            print("  %s: would take out %s" % (n, what))
            continue
        yes = on["--yes"] or ask("  take out %s?" % what)
        if yes is None:
            sys.stderr.write("metalportkit setup: nobody to ask (no terminal): nothing changed; run  metalportkit setup --remove --yes\n")
            return mpk_exit.NEGATIVE
        if yes:
            try:
                c.remove(st)
            except (Trouble, OSError) as e:
                bad += 1
                sys.stderr.write("  %s: FAIL %s\n" % (n, e))
    return mpk_exit.NEGATIVE if bad else mpk_exit.OK


def doctor_rows(add, prefix, required):
    """One row for each part of each client. A client named with --client has to be ready; of the others only a broken part fails."""
    clients = [k(prefix) for k in ALL.values()]
    found = [c for c in clients if c.exe]
    add("ok", "clients", "found: " + (", ".join("%s (%s)" % (c.name, c.exe) for c in found) or "none"))
    for c in clients:
        need = c.name in required
        if not c.exe:
            if need:
                add("fail", "client " + c.name, "the program `%s` was not found" % c.binary, "install %s, then: metalportkit setup --client %s" % (c.title, c.name))
            continue
        for status, what, detail, fix in c.look(os.getcwd()):
            add({"ok": "ok", "warn": "warn", "broken": "fail"}.get(status, "fail" if need else "warn"), "client %s %s" % (c.name, what), detail, fix)


def client_state(argv):
    """For the session notice: one JSON line, nothing is started but `codex mcp list` for Codex."""
    cwd = os.getcwd()
    if "--cwd" in argv[:-1]:
        i = argv.index("--cwd")
        cwd, argv = argv[i + 1], argv[:i] + argv[i + 2:]
    got = arguments(argv, (), "metalportkit client-state --client X [--cwd DIR]")
    if got is None or len(got[0]) != 1:
        return mpk_exit.USAGE
    c = ALL[got[0][0]](got[2])
    try:
        ok, why, _ = c.server_state(cwd)
    except Trouble as e:
        ok, why = False, str(e)
    print(json.dumps({"format": "mpk.client-state", "version": 1, "client": c.name, "server": NAME, "connected": ok, "why": why,
                      "fix": "" if ok else getattr(c, "state_fix", None) or "metalportkit setup --client " + c.name}))
    return mpk_exit.OK if ok else mpk_exit.NEGATIVE
