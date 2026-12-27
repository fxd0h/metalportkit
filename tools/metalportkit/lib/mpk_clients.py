"""Connect the agent kit (skills, MCP server, hooks) to the coding agents on this machine, look at it, and take it out again.
Used by `metalportkit setup`, `metalportkit doctor` and `metalportkit client-state`. Stdlib only, Python >= 3.9.

What was put in is written to $MPK_HOME/setup/state.json, with a dated copy of every file as it was before
($MPK_HOME/setup/backups/DATE/, readable by the user only: these files can hold keys). `remove` puts the old bytes back when nobody
changed the file since, and else takes out exactly the entries of the state file."""
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from mpk_jsonedit import Doc

NAME = "metalportkit"
ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
SKILLS = os.path.join(ROOT, "agent", "skills")
SERVER = os.path.join(ROOT, "agent", "mcp", "metalportkit_mcp.py")
DISPATCH = os.path.join(ROOT, "agent", "hooks", "dispatch.py")
PLUGIN = os.path.join(ROOT, "agent", "hooks", "opencode-plugin.js")
PASS_ON = ("MPK_HOME", "MPK_CONFIG", "MPK_RUNKIT_HOME", "MPK_RUNKIT_CONFIG", "MPK_AGENT_HOME", "MPK_REVFACTS_DB", "MPK_HOOKS_CONFIG")
TIMEOUT = 90          # seconds a guard may take: the freshness gate has 60


class Trouble(Exception):
    """A step that cannot be done; the text says what to do."""


def expand(p):
    return os.path.abspath(os.path.expanduser(p))


def mpk_home():
    return expand(os.environ.get("MPK_HOME") or "~/.metalportkit")


def run(cmd, stdin="", timeout=60, cwd=None, env=None):
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, errors="replace", timeout=timeout, cwd=cwd, env=env)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", str(e)


def read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def sha(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def write(path, data, mode=None):
    """Whole or not at all, through a link to the file it names, with the permissions the file had."""
    path = os.path.realpath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if mode is None:
        mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o600
    fd, tmp = tempfile.mkstemp(prefix=".mpk-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


# ---- what was put in -------------------------------------------------------------------------------------------------
class State:
    def __init__(self):
        self.dir = os.path.join(mpk_home(), "setup")
        self.path = os.path.join(self.dir, "state.json")
        raw = read(self.path)
        try:
            self.d = json.loads(raw) if raw else {"format": "mpk.setup", "version": 1, "clients": {}}
        except ValueError as e:
            raise Trouble("%s cannot be read (%s): it says what setup put in; mend it or move it away" % (self.path, e))
        self.stamp = time.strftime("%Y%m%d-%H%M%S")

    def client(self, name):
        return self.d["clients"].setdefault(name, {"files": {}, "links": {}, "server": None})

    def save(self):
        self.d["clients"] = {k: v for k, v in self.d["clients"].items() if v["files"] or v["links"] or v["server"]}
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        write(self.path, (json.dumps(self.d, indent=2) + "\n").encode(), 0o600)

    def backup(self, client, path):
        """A dated copy; returns its path, or None when there is no file yet."""
        data = read(path)
        if data is None:
            return None
        d = os.path.join(self.dir, "backups", self.stamp)
        os.makedirs(d, mode=0o700, exist_ok=True)
        n, base = 0, "%s-%s" % (client, os.path.basename(path).lstrip("."))
        while os.path.exists(os.path.join(d, base + (".%d" % n if n else ""))):
            n += 1
        to = os.path.join(d, base + (".%d" % n if n else ""))
        write(to, data, 0o600)
        return to


class Client:
    """One coding agent. The subclasses say where it keeps things; the steps are here."""
    name = title = binary = ""
    places = ()                       # where the program can be besides PATH
    comments = False                  # its settings files may have comments
    ask_ok = True                     # a hook can ask the user

    def __init__(self, prefix, allow_jobs=False):
        self.prefix, self.allow_jobs = prefix, allow_jobs
        self.python = os.path.join(prefix, "share", "metalportkit", "venv", "bin", "python")
        self.exe = shutil.which(self.binary) or next((expand(p) for p in self.places if os.access(expand(p), os.X_OK)), None)

    # ---- where (subclasses)
    def skills_dir(self): raise NotImplementedError
    def hooks_file(self): raise NotImplementedError
    def hook_items(self): raise NotImplementedError        # [(path of the list or key, value)]
    def server_now(self): raise NotImplementedError        # the entry registered for all projects: {"command": [...], "env": {}, "raw": ...}, or None
    def server_put(self, st, entry, old): raise NotImplementedError
    def server_take(self, st, rec): raise NotImplementedError

    def server_state(self, cwd):
        """(ok, reason, entry) for a session in this directory, without starting anything."""
        e = self.server_now()
        if e is None:
            return False, "no server `%s` is registered" % NAME, None
        if e.get("off"):
            return False, "the server is registered but switched off (%s)" % e["off"], e
        return True, "registered for all projects", e

    def left_for_user(self):
        """What only the user can do in this client, or None."""
        return None

    # ---- the wanted state
    def hook_command(self, event):
        return " ".join(shlex.quote(x) for x in self.hook_argv(event))

    def hook_argv(self, event):
        return [self.python, DISPATCH, self.name, event]

    def wanted_server(self, old):
        env = {k: os.environ[k] for k in PASS_ON if os.environ.get(k)}
        env.update((old or {}).get("env") or {})                 # what the user set stays
        if self.allow_jobs:
            env["MPK_ALLOW_QUEUE"] = "1"
        return {"command": [self.python, SERVER], "env": env}

    @staticmethod
    def is_ours(entry):
        return any(os.path.basename(str(x)) == os.path.basename(SERVER) for x in entry["command"])

    # ---- the plan: [(text, function)], nothing when all is there
    def plan(self, st):
        if not self.exe:
            raise Trouble("%s: the program `%s` was not found" % (self.title, self.binary))
        self.supported()
        steps = []
        d = self.skills_dir()
        for s in sorted(os.listdir(SKILLS)):
            if not os.path.isfile(os.path.join(SKILLS, s, "SKILL.md")):
                continue
            link, to = os.path.join(d, s), os.path.join(SKILLS, s)
            kind = self.link_kind(link, to)
            if kind == "ours":
                continue
            if kind == "foreign":
                print("  %s: %s is there and is not from metalportkit: left alone" % (self.name, link))
                continue
            steps.append(("skill  %s -> %s" % (link, to), lambda l=link, t=to: self.put_link(st, l, t)))
        old = self.server_now()
        if old and not self.is_ours(old):
            raise Trouble("%s: a server named `%s` is registered that runs something else (%s): left alone; rename or remove it" % (
                self.title, NAME, " ".join(old["command"])[:200]))
        want = self.wanted_server(old)
        if not old or old["command"] != want["command"] or (old.get("env") or {}) != want["env"]:
            steps.append(("server %s: %s" % ("change" if old else "register", " ".join(want["command"])), lambda: self.put_server(st, want, old)))
        new = self.hooks_text()
        if new is not None:
            steps.append(("hooks  %s" % self.hooks_file(), lambda: self.put_file(st, self.hooks_file(), self.hooks_text())))
        return steps

    def supported(self):
        pass

    # ---- links
    @staticmethod
    def link_kind(link, to):
        """ours, old (a link to a metalportkit elsewhere, or to one that is gone), foreign, none"""
        if not os.path.lexists(link):
            return "none"
        if os.path.realpath(link) == os.path.realpath(to):
            return "ours"
        if os.path.islink(link):
            t = os.path.join(os.path.dirname(link), os.readlink(link))
            if os.path.normpath(t).endswith(os.path.join("agent", "skills", os.path.basename(to))):
                if not os.path.exists(link) or os.path.isfile(os.path.join(t, "..", "..", "mcp", os.path.basename(SERVER))):
                    return "old"
        return "foreign"

    def put_link(self, st, link, to):
        rec = st.client(self.name)["links"]
        old = os.readlink(link) if os.path.islink(link) else None
        if link not in rec:
            rec[link] = {"to": to, "before": old, "made_dirs": self.missing_dirs(os.path.dirname(link))}
        rec[link]["to"] = to
        st.save()                                                 # first the record, then the change: a break leaves nothing unknown
        os.makedirs(os.path.dirname(link), exist_ok=True)
        self.swap_link(link, to)

    @staticmethod
    def swap_link(link, to):
        tmp = link + ".mpk-new"
        if os.path.lexists(tmp):
            os.unlink(tmp)
        os.symlink(to, tmp)
        os.replace(tmp, link)

    @staticmethod
    def missing_dirs(d):
        out = []
        while not os.path.isdir(d):
            out.append(d)
            d = os.path.dirname(d)
        return out                                                # the deepest first

    # ---- files
    def load(self, path):
        raw = read(path)
        try:
            return raw, Doc((raw or b"").decode("utf-8"), self.comments)
        except ValueError as e:
            raise Trouble("%s: %s cannot be read as %s (%s): left alone; mend it and run setup again" % (
                self.title, path, "JSON with comments" if self.comments else "JSON", e))

    def hooks_text(self):
        """The hooks file with our entries, or None when they are there already."""
        path = self.hooks_file()
        raw, d = self.load(path)
        was = d.text if raw is not None else None
        try:
            for where, value in self.hook_items():
                self.put_item(d, where, value)
        except ValueError as e:
            raise Trouble("%s: %s has a shape I do not know (%s): left alone" % (self.title, path, e))
        return None if d.text == was else d.text

    @staticmethod
    def ours_in(items):
        return [i for i, g in enumerate(items or []) if "agent/hooks/dispatch.py" in json.dumps(g)]

    def put_item(self, d, where, value):
        at = self.ours_in(d.get(where)) if isinstance(d.get(where), list) else []
        if not at:
            d.append(where, value)
        elif len(d.get(where)[at[0]].get("hooks", [])) <= 1:       # a group of ours alone: replace it when it differs
            d.set(where + [at[0]], value)
        else:                                                     # somebody put more into the group: only our command
            for i, h in enumerate(d.get(where + [at[0], "hooks"])):
                if "agent/hooks/dispatch.py" in json.dumps(h):
                    d.set(where + [at[0], "hooks", i], value["hooks"][0])

    def take_items(self, d):
        for where, _ in self.hook_items():
            for i in reversed(self.ours_in(d.get(where)) if isinstance(d.get(where), list) else []):
                hs = d.get(where + [i, "hooks"], [])
                if len(hs) <= 1:
                    d.remove(where + [i])
                else:
                    for k in reversed(range(len(hs))):
                        if "agent/hooks/dispatch.py" in json.dumps(hs[k]):
                            d.remove(where + [i, "hooks", k])

    def put_file(self, st, path, text):
        """Write a settings file: dated copy first; the record knows the bytes before the first change and after the last."""
        if text is None:
            return
        before = read(path)
        files = st.client(self.name)["files"]
        data = text.encode("utf-8")
        copy = st.backup(self.name, path)
        rec = files.get(path)
        if rec is None:
            rec = files[path] = {"backup": copy, "existed": before is not None, "whole": True, "new_keys": self.new_keys(before, text),
                                 "made_dirs": self.missing_dirs(os.path.dirname(path))}
        elif rec["after"] != sha(before):
            rec["whole"] = False                                  # somebody else changed it in between: the first copy is too old to put back
        rec["after"] = sha(data)
        st.save()
        if read(path) != before:
            raise Trouble("%s: %s changed while I worked; run setup again" % (self.title, path))
        write(path, data)

    def new_keys(self, before, text):
        """Objects and lists that our change made, so that remove does not leave them empty."""
        try:
            old = Doc((before or b"").decode("utf-8"), self.comments)
            new = Doc(text, self.comments)
        except ValueError:
            return []
        out = []

        def walk(p, v):
            if isinstance(v, dict) and len(p) < 4:
                for k, x in v.items():
                    if isinstance(x, (dict, list)) and not old.has(p + [k]):
                        out.append(p + [k])
                    walk(p + [k], x)
        walk([], new.get([]))
        return sorted(out, key=len, reverse=True)

    def take_file(self, st, path, rec, take):
        now = read(path)
        if now is not None:
            if rec["whole"] and sha(now) == rec["after"]:
                if rec["existed"]:
                    old = read(rec["backup"])
                    if old is None:
                        raise Trouble("%s: the copy %s is gone; %s is left as it is" % (self.title, rec["backup"], path))
                    write(path, old)
                else:
                    os.unlink(os.path.realpath(path))
            else:
                _, d = self.load(path)
                was = d.text
                take(d)
                for k in rec["new_keys"]:
                    if d.has(k) and not d.get(k):
                        d.remove(k)
                if d.text != was:
                    st.backup(self.name, path)
                    write(path, d.text.encode("utf-8"))
        self.drop_dirs(rec.get("made_dirs"))
        del st.client(self.name)["files"][path]
        st.save()

    @staticmethod
    def drop_dirs(dirs):
        for d in dirs or []:
            try:
                os.rmdir(d)                                       # only when empty
            except OSError:
                break

    # ---- server
    def put_server(self, st, want, old):
        c = st.client(self.name)
        if not c["server"]:
            c["server"] = {"before": old["raw"] if old else None}
        st.save()
        self.server_put(st, want, old)
        now = self.server_now()
        if not now or now["command"] != want["command"] or (now.get("env") or {}) != want["env"]:
            raise Trouble("%s: the server was registered but reading it back gives something else: %s" % (self.title, now and now["command"]))

    # ---- take it out
    def remove(self, st):
        c = st.client(self.name)
        for link, rec in list(c["links"].items()):
            if os.path.islink(link) and os.readlink(link) == rec["to"]:
                if rec["before"]:
                    self.swap_link(link, rec["before"])
                else:
                    os.unlink(link)
                print("  %s: skill link %s %s" % (self.name, link, "put back" if rec["before"] else "taken out"))
            elif os.path.lexists(link):
                print("  %s: %s was changed since: left alone" % (self.name, link))
            self.drop_dirs(rec["made_dirs"])
            del c["links"][link]
            st.save()
        if c["server"]:
            self.server_take(st, c["server"])
            print("  %s: server %s" % (self.name, "entry put back as it was" if c["server"]["before"] else "taken out"))
            c["server"] = None
            st.save()
        for path in list(c["files"]):
            self.take_file(st, path, c["files"][path], self.take_items)
            print("  %s: %s without our entries" % (self.name, path))
        st.save()

    # ---- look: [(status, what, detail, fix)]; status ok, absent (not set up), broken
    def look(self, cwd):
        fix = "metalportkit setup --client %s" % self.name
        out, n, missing, dangling, foreign, other = [], 0, [], [], [], []
        for s in sorted(os.listdir(SKILLS)):
            if os.path.isfile(os.path.join(SKILLS, s, "SKILL.md")):
                n += 1
                link = os.path.join(self.skills_dir(), s)
                if not os.path.lexists(link):
                    missing.append(s)
                elif not os.path.isfile(os.path.join(link, "SKILL.md")):
                    dangling.append(s)
                elif self.link_kind(link, os.path.join(SKILLS, s)) == "foreign":
                    foreign.append(s)
                elif self.link_kind(link, os.path.join(SKILLS, s)) == "old":
                    other.append(s)
        if dangling:
            out.append(("broken", "skills", "links to nothing in %s: %s" % (self.skills_dir(), " ".join(dangling)), fix))
        elif missing:
            out.append(("absent" if len(missing) == n else "broken", "skills", "%d of %d not in %s: %s" % (len(missing), n, self.skills_dir(), " ".join(missing)), fix))
        else:
            more = "; of another metalportkit: " + " ".join(other) if other else ""
            more += "; yours, not ours: " + " ".join(foreign) if foreign else ""
            out.append(("ok", "skills", "%d in %s%s" % (n, self.skills_dir(), more), ""))
        try:
            good, why, e = self.server_state(cwd)
            if not good:
                out.append(("broken" if e else "absent", "server", why, getattr(self, "state_fix", None) or fix))
            else:
                ok, what = ask_server(e["command"], e.get("env"), cwd)
                out.append(("ok" if ok else "broken", "server", "%s; %s" % (why, what), "" if ok else fix))
        except Trouble as x:
            out.append(("broken", "server", str(x), "mend the file, then: " + fix))
        try:
            out.append(self.look_hooks(fix))
        except Trouble as x:
            out.append(("broken", "hooks", str(x), "mend the file, then: " + fix))
        return out

    def hook_commands(self):
        """{event: shell command} as they stand in the client's file."""
        _, d = self.load(self.hooks_file())
        got = {}
        for (where, _), event in zip(self.hook_items(), ("session-start", "pre-tool")):
            for i in self.ours_in(d.get(where)) if isinstance(d.get(where), list) else []:
                g = d.get(where)[i]
                for h in g.get("hooks", [g]):
                    if "agent/hooks/dispatch.py" in h.get("command", ""):
                        got[event] = h["command"]
        return got

    def sample(self, event):
        """What this client sends to a hook."""
        d = {"session_id": "mpk-doctor", "cwd": os.getcwd()}
        if event == "session-start":
            return dict(d, hook_event_name="SessionStart", source="startup")
        return dict(d, hook_event_name="PreToolUse", tool_name="Bash", tool_input={"command": "true"})

    def look_hooks(self, fix):
        got = self.hook_commands()
        if not got:
            return ("absent", "hooks", "none of ours in %s" % self.hooks_file(), fix)
        on, broken = guards()
        if broken:                                               # said first: with it the hook of pre-tool refuses everything
            return ("broken", "hooks", broken, "mend that file (JSON)")
        for event in ("session-start", "pre-tool"):
            if event not in got:
                return ("broken", "hooks", "the %s hook is missing in %s" % (event, self.hooks_file()), fix)
            cmd = got[event] if isinstance(got[event], list) else ["/bin/sh", "-c", got[event]]
            rc, out, err = run(cmd, json.dumps(self.sample(event)), timeout=30)
            if rc != 0 or (event == "session-start" and NAME not in out):
                return ("broken", "hooks", "the %s hook does not run (exit %d): %s" % (event, rc, (err or out).strip()[-200:]), fix)
        left = self.left_for_user()
        if left:
            return ("absent", "hooks", "in place and running by hand, but " + left[0], left[1])
        return ("ok", "hooks", "in %s, both run; guards on: %s" % (self.hooks_file(), on), "")


def guards():
    rc, out, err = run([sys.executable, DISPATCH, "--guards"], timeout=20)
    return out.strip(), "" if rc == 0 else err.strip()[-300:] or "which guards are on cannot be told"


def ask_server(command, env, cwd):
    """Start the registered program as the client does and ask it: initialize, tools/list. (ok, text)"""
    if not os.path.isabs(command[0]):
        return False, "`%s` is not an absolute path: which program runs depends on how the client was started" % command[0]
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "metalportkit doctor", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    rc, out, err = run(command, "".join(json.dumps(m) + "\n" for m in msgs), timeout=30, cwd=cwd, env=dict(os.environ, **(env or {})))
    got = {}
    for line in out.splitlines():
        with contextlib.suppress(ValueError, AttributeError):
            m = json.loads(line)
            got[m.get("id")] = m.get("result") or {}
    tools = got.get(2, {}).get("tools") or []
    if 1 not in got or not tools:
        return False, "it does not answer %s (exit %d): %s" % ("initialize" if 1 not in got else "tools/list with a tool", rc, err.strip()[-200:] or "no message")
    return True, "answers initialize and lists %d tools" % len(tools)


# ---- Claude Code -----------------------------------------------------------------------------------------------------
class Claude(Client):
    name, title, binary = "claude", "Claude Code", "claude"
    places = ("~/.local/bin/claude", "~/.claude/local/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude")

    def home(self): return expand(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")

    def main_file(self):              # Claude Code writes this one while it runs: only its own command changes it
        return os.path.join(expand(os.environ["CLAUDE_CONFIG_DIR"]) if os.environ.get("CLAUDE_CONFIG_DIR") else expand("~"), ".claude.json")

    def skills_dir(self): return os.path.join(self.home(), "skills")
    def hooks_file(self): return os.path.join(self.home(), "settings.json")

    def hook_items(self):
        h = lambda e, t: [{"type": "command", "command": self.hook_command(e), "timeout": t}]
        return [(["hooks", "SessionStart"], {"hooks": h("session-start", 20)}), (["hooks", "PreToolUse"], {"matcher": "Bash", "hooks": h("pre-tool", TIMEOUT)})]

    @staticmethod
    def entry(raw):
        return {"command": [raw.get("command", "")] + list(raw.get("args") or []), "env": raw.get("env") or {}, "raw": raw}

    def main(self):
        _, d = self.load(self.main_file())
        return d.get([])

    def server_now(self):
        raw = (self.main().get("mcpServers") or {}).get(NAME)
        return self.entry(raw) if raw else None

    def add_raw(self, raw):
        if set(raw) <= {"type", "command", "args", "env"} and raw.get("type", "stdio") == "stdio":
            env = [x for k, v in sorted((raw.get("env") or {}).items()) for x in ("-e", "%s=%s" % (k, v))]
            how = ["add", "--scope", "user", NAME] + env + ["--", raw["command"]] + list(raw.get("args") or [])
        else:                                                     # an entry of the user's with more settings: all of them stay
            how = ["add-json", "--scope", "user", NAME, json.dumps(raw)]
        rc, out, err = run([self.exe, "mcp"] + how)
        if rc != 0:
            raise Trouble("Claude Code did not take the server: %s" % (err or out).strip()[-300:])

    def drop(self):
        rc, out, err = run([self.exe, "mcp", "remove", "--scope", "user", NAME])
        if rc != 0:
            raise Trouble("`claude mcp remove` failed: %s" % (err or out).strip()[-300:])

    def server_put(self, st, want, old):
        st.backup(self.name, self.main_file())
        raw = dict(old["raw"] if old else {"type": "stdio"}, command=want["command"][0], args=want["command"][1:], env=want["env"])
        if old:
            self.drop()
        try:
            self.add_raw(raw)
        except Trouble:
            if old:
                self.add_raw(old["raw"])
            raise

    def server_take(self, st, rec):
        now = self.server_now()
        if now and self.is_ours(now):
            st.backup(self.name, self.main_file())
            self.drop()
            if rec["before"]:
                self.add_raw(rec["before"])

    def lists(self, project):
        """(enabled, disabled) names of .mcp.json servers for a project, with the file that says so."""
        on, off = {}, {}
        p = (self.main().get("projects") or {}).get(project) or {}
        files = [(self.main_file(), p)]
        for f in (os.path.join(project, ".claude", "settings.local.json"), os.path.join(project, ".claude", "settings.json"), self.hooks_file()):
            with contextlib.suppress(ValueError):
                files.append((f, Doc((read(f) or b"").decode("utf-8", "replace"), True).get([])))
        for f, d in files:
            if isinstance(d, dict):
                for key, to in (("enabledMcpjsonServers", on), ("disabledMcpjsonServers", off)):
                    if NAME in (d.get(key) or []):
                        to.setdefault(f, key)
                if d.get("enableAllProjectMcpServers"):
                    on.setdefault(f, "enableAllProjectMcpServers")
        return on, off, NAME in (p.get("disabledMcpServers") or [])

    def project_entry(self, cwd):
        """The server of the nearest .mcp.json at or above cwd: (directory, entry)."""
        d = cwd
        while True:
            with contextlib.suppress(ValueError, AttributeError):
                raw = (Doc((read(os.path.join(d, ".mcp.json")) or b"").decode("utf-8", "replace"), True).get(["mcpServers"]) or {}).get(NAME)
                if raw:
                    return d, self.entry(raw)
            if os.path.dirname(d) == d:
                return None, None
            d = os.path.dirname(d)

    def project_of(self, cwd):
        """The project Claude Code files this directory under: the git top, or the directory."""
        d = cwd
        while os.path.dirname(d) != d:
            if os.path.exists(os.path.join(d, ".git")):
                return d
            d = os.path.dirname(d)
        return cwd

    def server_state(self, cwd):
        """Claude Code takes the entry of the project's own (local) settings, then .mcp.json, then the user's; a `disabled` list wins over `enabled`."""
        self.state_fix = None
        cwd = os.path.realpath(cwd)
        top, entry = self.project_entry(cwd)
        project = self.project_of(cwd)
        on, off, all_off = self.lists(project)
        if all_off:
            self.state_fix = "in Claude Code, in that project: /mcp, then enable %s" % NAME
            return False, "the server is switched off for the project %s (disabledMcpServers in %s)" % (project, self.main_file()), self.server_now() or entry or {}
        raw = (((self.main().get("projects") or {}).get(project) or {}).get("mcpServers") or {}).get(NAME)
        if raw:
            return True, "registered for the project %s" % project, self.entry(raw)
        if entry and not off and on:
            return True, "registered in %s" % os.path.join(top, ".mcp.json"), entry
        user = self.server_now()
        if user:
            return True, "registered for all projects", user
        if entry and off:
            f, both = next(iter(off)), " and in enabledMcpjsonServers of %s: disabled wins" % next(iter(on)) if on else ""
            self.state_fix = "take `%s` out of disabledMcpjsonServers in %s, or: metalportkit setup --client claude" % (NAME, f)
            return False, "%s has the server, but it is in disabledMcpjsonServers of %s%s, so its tools are not there and Claude Code says nothing" % (
                os.path.join(top, ".mcp.json"), f, both), entry
        if entry:
            self.state_fix = "start `claude` in %s and approve the server, or: metalportkit setup --client claude" % top
            return False, "%s has the server, but it waits for your approval" % os.path.join(top, ".mcp.json"), entry
        return False, "no server `%s` is registered" % NAME, None

    def look(self, cwd):
        out = Client.look(self, cwd)
        with contextlib.suppress(Trouble):                        # the same fault in the other projects Claude Code knows
            here, bad = self.project_of(os.path.realpath(cwd)), []
            for p in sorted(self.main().get("projects") or {}):
                if p != here and os.path.isdir(p):
                    good, _, e = self.server_state(p)
                    if not good and e is not None:
                        on, off, all_off = self.lists(p)
                        bad.append("%s (%s)" % (p, "in enabledMcpjsonServers and in disabledMcpjsonServers: disabled wins" if on and off else
                                                "in disabledMcpServers" if all_off else "in disabledMcpjsonServers" if off else "not approved yet"))
            if bad:
                out.append(("warn", "projects", "the server is registered but off in: " + "; ".join(bad[:8]) + (" and %d more" % (len(bad) - 8) if len(bad) > 8 else ""),
                            "run `metalportkit doctor --client claude` in that project for the exact place"))
        return out


# ---- the clients whose server lives in a JSON file ---------------------------------------------------------------------
class JsonServer(Client):
    server_key = ()

    def server_file(self): raise NotImplementedError
    def server_files(self): return [self.server_file()]
    def to_entry(self, raw): raise NotImplementedError
    def from_entry(self, want, old): raise NotImplementedError

    def server_now(self):
        _, d = self.load(self.server_file())
        raw = d.get(list(self.server_key) + [NAME])
        return self.to_entry(raw) if isinstance(raw, dict) else None

    def server_put(self, st, want, old):
        _, d = self.load(self.server_file())
        try:
            d.set(list(self.server_key) + [NAME], self.from_entry(want, old))
        except ValueError as e:
            raise Trouble("%s: %s has a shape I do not know (%s): left alone" % (self.title, self.server_file(), e))
        self.put_file(st, self.server_file(), d.text)

    def server_take(self, st, rec):
        path = next((p for p in self.server_files() if p in st.client(self.name)["files"]), None)
        f = st.client(self.name)["files"].get(path)

        def take(d):
            k = list(self.server_key) + [NAME]
            raw = d.get(k)
            if isinstance(raw, dict) and self.is_ours(self.to_entry(raw)):
                d.set(k, rec["before"]) if rec["before"] else d.remove(k)
        if f:
            self.take_file(st, path, f, take)


class Agy(JsonServer):
    name, title, binary = "agy", "Antigravity CLI", "agy"
    places = ("~/.local/bin/agy", "/opt/homebrew/bin/agy", "/usr/local/bin/agy")
    server_key = ("mcpServers",)

    def base(self): return expand("~/.gemini/config")
    def skills_dir(self): return os.path.join(self.base(), "skills")
    def server_file(self): return os.path.join(self.base(), "mcp_config.json")
    def hooks_file(self): return os.path.join(self.base(), "hooks.json")

    def hook_items(self):
        h = lambda e, t: {"type": "command", "command": self.hook_command(e), "timeout": t}
        return [([NAME, "SessionStart"], h("session-start", 20)), ([NAME, "PreToolUse"], {"matcher": "run_command", "hooks": [h("pre-tool", TIMEOUT)]})]

    def to_entry(self, raw):
        return {"command": [raw.get("command", "")] + list(raw.get("args") or []), "env": raw.get("env") or {}, "raw": raw,
                "off": "`disabled` in %s" % self.server_file() if raw.get("disabled") else None}

    def from_entry(self, want, old):
        return dict(old["raw"] if old else {}, command=want["command"][0], args=want["command"][1:], env=want["env"])

    def sample(self, event):
        d = {"conversationId": "mpk-doctor", "cwd": os.getcwd(), "workspacePaths": [os.getcwd()]}
        if event == "session-start":
            return dict(d, hookEventName="SessionStart")
        return dict(d, hookEventName="PreToolUse", stepIdx=1, toolCall={"id": "1", "name": "run_command", "args": {"CommandLine": "true"}})


class OpenCode(JsonServer):
    name, title, binary = "opencode", "OpenCode", "opencode"
    places = ("~/.opencode/bin/opencode", "~/.local/bin/opencode", "/opt/homebrew/bin/opencode", "/usr/local/bin/opencode")
    server_key = ("mcp", "servers")
    comments, ask_ok = True, False

    def base(self): return os.path.join(expand(os.environ.get("XDG_CONFIG_HOME") or "~/.config"), "opencode")
    def skills_dir(self): return os.path.join(self.base(), "skills")
    def hooks_file(self): return os.path.join(self.base(), "plugins", NAME + ".js")
    def server_files(self): return [os.path.join(self.base(), n) for n in ("opencode.jsonc", "opencode.json")]

    def server_file(self):
        """The file that has the entry already, else the one that is there."""
        there = [f for f in self.server_files() if os.path.exists(f)]
        for f in there:
            if self.load(f)[1].has(list(self.server_key) + [NAME]):
                return f
        return there[0] if there else self.server_files()[1]

    def supported(self):
        rc, out, err = run([self.exe, "--version"])
        m = re.search(r"(\d+)\.\d+", out + err)
        if not m or int(m.group(1)) < 2:
            raise Trouble("OpenCode 2 or newer is needed (its settings and plugins changed), this is `%s`: run  opencode upgrade" % (out + err).strip()[:80])

    def to_entry(self, raw):
        c = raw.get("command")
        return {"command": list(c) if isinstance(c, list) else [str(c or "")], "env": raw.get("environment") or {}, "raw": raw,
                "off": "`disabled` in the settings" if raw.get("disabled") else None}

    def from_entry(self, want, old):
        return dict(old["raw"] if old else {"type": "local"}, command=want["command"], environment=want["env"])

    # the hooks are a plugin: one file, all of it ours
    def plugin_text(self):
        return read(PLUGIN).decode("utf-8").replace("@COMMAND@", json.dumps([self.python, DISPATCH, self.name]))

    def hooks_text(self):
        now, want = read(self.hooks_file()), self.plugin_text()
        if now is not None and b"agent/hooks/opencode-plugin.js" not in now:
            raise Trouble("%s: %s is there and is not ours: left alone" % (self.title, self.hooks_file()))
        return None if now == want.encode() else want

    def new_keys(self, before, text):
        return [] if text.startswith("//") else Client.new_keys(self, before, text)

    def take_file(self, st, path, rec, take):
        if path == self.hooks_file():
            now = read(path)
            if now is not None and sha(now) != rec["after"]:
                raise Trouble("%s: %s was changed since setup wrote it: remove it by hand" % (self.title, path))
        Client.take_file(self, st, path, rec, take)

    def hook_commands(self):
        m = re.search(r"^const COMMAND = (\[.*\])$", (read(self.hooks_file()) or b"").decode("utf-8", "replace"), re.M)
        if not m:
            return {}
        return {e: json.loads(m.group(1)) + [e] for e in ("session-start", "pre-tool")}

    def sample(self, event):
        return {"cwd": os.getcwd(), "command": "true"}


# ---- Codex -------------------------------------------------------------------------------------------------------------
class Codex(Client):
    name, title, binary = "codex", "Codex", "codex"
    places = ("~/.local/bin/codex", "/opt/homebrew/bin/codex", "/usr/local/bin/codex")
    ask_ok = False

    def home(self): return expand(os.environ.get("CODEX_HOME") or "~/.codex")
    def skills_dir(self): return expand("~/.agents/skills")
    def hooks_file(self): return os.path.join(self.home(), "hooks.json")
    def main_file(self): return os.path.join(self.home(), "config.toml")
    hook_items = Claude.hook_items

    # config.toml is TOML: `codex mcp` changes it, and keeps comments and order
    def server_now(self):
        if not self.exe:
            return None
        rc, out, err = run([self.exe, "mcp", "list", "--json"])
        if rc != 0:
            raise Trouble("Codex cannot read its settings (%s): left alone; mend %s and run setup again" % ((err or out).strip()[-300:], self.main_file()))
        for s in json.loads(out[out.index("["):]):
            if s.get("name") == NAME:
                t = s.get("transport") or {}
                raw = {"command": t.get("command") or t.get("url") or "", "args": t.get("args") or [], "env": t.get("env") or {}}
                return {"command": [raw["command"]] + raw["args"], "env": raw["env"], "raw": raw,
                        "off": None if s.get("enabled", True) else "enabled = false in %s" % self.main_file()}
        return None

    def add_raw(self, raw):
        env = [x for k, v in sorted(raw["env"].items()) for x in ("--env", "%s=%s" % (k, v))]
        rc, out, err = run([self.exe, "mcp", "add", NAME] + env + ["--", raw["command"]] + raw["args"])
        if rc != 0:
            raise Trouble("Codex did not take the server: %s" % (err or out).strip()[-300:])

    def server_put(self, st, want, old):
        path = self.main_file()
        before, files = read(path), st.client(self.name)["files"]
        rec = files.get(path) or {"backup": st.backup(self.name, path), "existed": before is not None, "whole": True, "new_keys": [],
                                  "made_dirs": self.missing_dirs(self.home()), "after": sha(before)}
        rec["whole"] = rec["whole"] and rec["after"] == sha(before)
        files[path] = rec
        st.save()
        os.makedirs(self.home(), exist_ok=True)
        self.add_raw({"command": want["command"][0], "args": want["command"][1:], "env": want["env"]})
        rec["after"] = sha(read(path))
        st.save()

    def server_take(self, st, rec):
        path = self.main_file()
        f = st.client(self.name)["files"].get(path)
        if f and f["whole"] and sha(read(path)) == f["after"]:
            return self.take_file(st, path, f, None)
        now = self.server_now()
        if now and self.is_ours(now):
            st.backup(self.name, path)
            rc, out, err = run([self.exe, "mcp", "remove", NAME])
            if rc != 0:
                raise Trouble("`codex mcp remove` failed: %s" % (err or out).strip()[-300:])
            if rec["before"]:
                self.add_raw(rec["before"])
        st.client(self.name)["files"].pop(path, None)
        st.save()

    def left_for_user(self):
        """Codex runs a new hook only after the user looked at it (/hooks); its app server says which are trusted."""
        ask = [{"id": 1, "method": "initialize", "params": {"clientInfo": {"name": NAME, "version": "1"}}}, {"method": "initialized"},
               {"id": 2, "method": "hooks/list", "params": {"cwds": [os.getcwd()]}}]
        got = None
        try:
            p = subprocess.Popen([self.exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            p = None
        if p:
            import threading
            t = threading.Timer(20, p.kill)
            t.start()
            with contextlib.suppress(OSError, ValueError):
                p.stdin.write("".join(json.dumps(a) + "\n" for a in ask))
                p.stdin.flush()
                for line in p.stdout:
                    d = json.loads(line)
                    if d.get("id") == 2:
                        got = d.get("result")
                        break
            t.cancel()
            p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()
        fix = "start `codex`, type /hooks, look at the two metalportkit hooks and trust them"
        if not got:
            return "Codex did not say whether you trusted them", fix
        ours = [h for x in got.get("data", []) for h in x.get("hooks", []) if "agent/hooks/dispatch.py" in (h.get("command") or "")]
        bad = [h for h in ours if h.get("trustStatus") not in ("trusted", "managed") or not h.get("enabled", True)]
        return ("Codex skips them until you trust them (%s)" % ", ".join(sorted({str(h.get("trustStatus")) for h in bad})), fix) if bad or not ours else None


ALL = {c.name: c for c in (Claude, Codex, Agy, OpenCode)}
