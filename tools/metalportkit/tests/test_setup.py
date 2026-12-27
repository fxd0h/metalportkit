#!/usr/bin/env python3
"""metalportkit setup, doctor --client and the dispatch hook, for each client, in a HOME of the test. Run: python3 test_setup.py
The clients are stand-ins (fake_client.py); docs/install.md says how the real ones were checked."""
import json, os, re, shutil, subprocess, sys, unittest
HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.realpath(os.path.join(HERE, "..", "..", ".."))
MPK = os.path.join(ROOT, "tools", "metalportkit", "bin", "metalportkit")
DISPATCH = os.path.join(ROOT, "agent", "hooks", "dispatch.py")
BASE = os.path.join(os.environ.get("MPK_TEST_DIR") or os.path.join(ROOT, "target", "mpk-test"), "setup-%d" % os.getpid())
CLIENTS = ("claude", "codex", "agy", "opencode")
SKILLS = {"claude": ".claude/skills", "codex": ".agents/skills", "agy": ".gemini/config/skills", "opencode": ".config/opencode/skills"}
HOOKS = {"claude": ".claude/settings.json", "codex": ".codex/hooks.json", "agy": ".gemini/config/hooks.json", "opencode": ".config/opencode/plugins/metalportkit.js"}
FOREIGN = {
    ".claude/settings.json": '{\n    "theme": "dark",\n    "hooks": {\n        "PreToolUse": [\n            {"matcher": "Bash", "hooks": [{"type": "command", "command": "mine.sh"}]}\n        ]\n    },\n    "last": [1, 2]\n}\n',
    ".claude.json": '{\n  "numStartups": 3,\n  "mcpServers": {\n    "zeta": {\n      "command": "z"\n    }\n  }\n}',
    ".codex/config.toml": '# mine\nmodel = "x"\n\n[mcp_servers.other] # keep\ncommand = "o"\n',
    ".codex/hooks.json": '{"description":"d","hooks":{"Stop":[{"hooks":[{"type":"command","command":"s"}]}]}}',
    ".gemini/config/mcp_config.json": '{\n\t"mcpServers": {\n\t\t"zz": {"command": "z", "args": []},\n\t\t"aa": {"command": "a"}\n\t}\n}\n',
    ".gemini/config/hooks.json": '{\n  "lint": {"PostToolUse": []}\n}\n',
    ".config/opencode/opencode.jsonc": '// my settings\n{\n  "model": "m", // the big one\n  "mcp": {\n    "servers": {\n      "zz": { "type": "local", "command": ["z"] }, // keep\n    },\n  },\n}\n'}


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin, cls.prefix = os.path.join(BASE, "bin"), os.path.join(BASE, "prefix with space")
        os.makedirs(cls.bin)
        for c in CLIENTS:
            os.symlink(os.path.join(HERE, "fake_client.py"), os.path.join(cls.bin, c))
        os.symlink(sys.executable, os.path.join(cls.bin, "python3"))
        os.symlink("/usr/bin/false", os.path.join(cls.bin, "xcrun"))      # the Metal compiler is not the question here
        share = os.path.join(cls.prefix, "share", "metalportkit")
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", os.path.join(share, "venv")], check=True)
        with open(os.path.join(share, "install.env"), "w") as f:
            f.write("prefix=%s\npath_last=/mpk/zstd\n" % cls.prefix)
        cls.python = os.path.join(share, "venv", "bin", "python")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(BASE)

    def setUp(self):
        self.home = os.path.join(BASE, "home-" + self._testMethodName)
        os.makedirs(self.home)

    def env(self, **more):
        e = {k: v for k, v in os.environ.items() if not k.startswith("MPK_") and k not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_CONFIG_HOME")}
        return dict(e, HOME=self.home, PYTHONDONTWRITEBYTECODE="1", PATH=self.bin + ":/usr/bin:/bin:/usr/sbin:/sbin", **more)

    def mpk(self, *args, rc=0, cwd=None, **more):
        p = subprocess.run([sys.executable, MPK] + list(args) + ["--prefix", self.prefix], capture_output=True, text=True, env=self.env(**more), cwd=cwd or self.home, stdin=subprocess.DEVNULL)
        out = p.stdout + p.stderr
        self.assertNotIn("Traceback", out)
        if rc is not None:
            self.assertEqual(p.returncode, rc, out)
        return out

    def doctor(self, client, rc, cwd=None):
        """The rows of one client; the machine's own rows (zstd, Rust) do not count here."""
        out = self.mpk("doctor", "--json", "--client", client, rc=None, cwd=cwd)
        rows = {r["check"][len("client " + client):].strip(): r for r in map(json.loads, (l for l in out.splitlines() if l.startswith("{"))) if r["check"].startswith("client " + client)}
        self.assertEqual("fail" in [r["status"] for r in rows.values()], bool(rc), rows)
        return rows

    def path(self, p):
        return os.path.join(self.home, p)

    def write(self, p, text):
        os.makedirs(os.path.dirname(self.path(p)), exist_ok=True)
        with open(self.path(p), "w", newline="") as f:
            f.write(text)

    def tree(self):
        out = {}
        for d, ds, fs in os.walk(self.home):
            if ".metalportkit" in ds:
                ds.remove(".metalportkit")
            for n in fs + [x for x in ds if os.path.islink(os.path.join(d, x))]:
                p = os.path.join(d, n)
                out[os.path.relpath(p, self.home)] = os.readlink(p) if os.path.islink(p) else open(p, "rb").read()
        return out

    def test_fresh(self):
        for c in CLIENTS:
            before = self.tree()
            self.assertIn("would do", self.mpk("setup", "--client", c, "--dry-run"))
            self.assertEqual(self.tree(), before, "dry run changed something")
            self.doctor(c, 1)
            out = self.mpk("setup", "--client", c, "--yes")
            self.assertRegex(out, r"%s: ok server: .*lists \d+ tools" % c)
            self.assertTrue(os.path.isfile(self.path(SKILLS[c] + "/measure-honestly/SKILL.md")))
            rows = self.doctor(c, 1 if c == "codex" else 0)
            if c == "codex":                                      # not ready until the user trusts the hooks
                self.assertIn("/hooks", rows["hooks"]["fix"])
                self.write("trusted", "")
                self.doctor(c, 0)
            once = self.tree()
            self.assertIn("nothing to change", self.mpk("setup", "--client", c, "--yes"))
            self.assertEqual(self.tree(), once, "the second run changed something")
        self.assertIn(self.python, open(self.path(".claude.json")).read())
        self.mpk("setup", "--remove", "--yes")
        left = {k: v for k, v in self.tree().items() if k not in ("trusted",)}
        self.assertEqual({k: v for k, v in left.items() if k != ".claude.json"}, {})
        self.assertEqual(json.loads(left.get(".claude.json", "{}")).get("mcpServers", {}), {})
        self.assertIn("nothing of ours", self.mpk("setup", "--remove", "--yes"))

    def test_foreign_entries_and_bytes_back(self):
        for p, t in FOREIGN.items():
            self.write(p, t)
        self.write(".claude/skills/measure-honestly/SKILL.md", "my own")
        os.chmod(self.path(".claude/settings.json"), 0o640)
        before = self.tree()
        out = self.mpk("setup", "--yes")                           # all that are found
        self.assertIn("measure-honestly is there and is not from metalportkit", out)
        now = self.tree()
        for p in (".claude/settings.json", ".gemini/config/mcp_config.json", ".gemini/config/hooks.json", ".config/opencode/opencode.jsonc", ".codex/config.toml"):
            self.assertNotEqual(now[p], before[p])
            rest = now[p].decode()
            for line in FOREIGN[p].splitlines():                  # old lines in their order, at most with a comma more
                at = max(rest.find(line), rest.find(re.sub(r"(\S)$", r"\1,", line)))
                self.assertGreaterEqual(at, 0, (p, line))
                rest = rest[at:]
        self.assertEqual(os.stat(self.path(".claude/settings.json")).st_mode & 0o777, 0o640)
        copies = [os.path.join(d, f) for d, _, fs in os.walk(self.path(".metalportkit/setup/backups")) for f in fs]
        self.assertIn(FOREIGN[".claude/settings.json"].encode(), [open(f, "rb").read() for f in copies])
        self.assertTrue(all(os.stat(f).st_mode & 0o077 == 0 for f in copies), "a copy can be read by others")
        self.assertEqual(self.mpk("setup", "--yes").count("nothing to change"), 4)
        self.mpk("setup", "--remove", "--yes")
        self.assertEqual(self.tree(), before)

    def test_remove_after_others_changed_the_files(self):
        for p, t in FOREIGN.items():
            self.write(p, t)
        self.mpk("setup", "--yes")
        for p in (".claude/settings.json", ".gemini/config/hooks.json", ".gemini/config/mcp_config.json", ".codex/hooks.json"):
            d = json.load(open(self.path(p)))
            d["added later"] = 1
            json.dump(d, open(self.path(p), "w"), indent=2)
        self.mpk("setup", "--remove", "--yes")
        for p in (".claude/settings.json", ".gemini/config/hooks.json", ".gemini/config/mcp_config.json", ".codex/hooks.json"):
            self.assertEqual(json.load(open(self.path(p))), dict(json.loads(FOREIGN[p]), **{"added later": 1}))

    def test_existing_registration(self):
        """An older entry keeps the user's environment; --remove puts it back. A server of another program with this name is not touched."""
        old = {"command": "python3", "args": ["/old/agent/mcp/metalportkit_mcp.py"], "env": {"MPK_ALLOW_QUEUE": "1"}}
        self.write(".claude.json", json.dumps({"mcpServers": {"metalportkit": old}}))
        self.write(".gemini/config/mcp_config.json", json.dumps({"mcpServers": {"metalportkit": old}}))
        os.makedirs(self.path(".claude/skills"))
        os.symlink("/gone/metalportkit/agent/skills/agent-briefs", self.path(".claude/skills/agent-briefs"))
        self.assertIn("links to nothing", self.doctor("claude", 1)["skills"]["detail"])
        self.assertIn("not an absolute path", self.doctor("claude", 1)["server"]["detail"])
        self.mpk("setup", "--yes", "--client", "claude", "--client", "agy")
        for p in (".claude.json", ".gemini/config/mcp_config.json"):
            e = json.load(open(self.path(p)))["mcpServers"]["metalportkit"]
            self.assertEqual((e["command"], e["env"]), (self.python, {"MPK_ALLOW_QUEUE": "1"}))
        self.doctor("claude", 0)
        self.mpk("setup", "--remove", "--yes")
        for p in (".claude.json", ".gemini/config/mcp_config.json"):
            back = json.load(open(self.path(p)))["mcpServers"]["metalportkit"]
            self.assertEqual(back.pop("type", "stdio"), "stdio")       # `claude mcp add` writes the default out
            self.assertEqual(back, old)
        self.assertEqual(os.readlink(self.path(".claude/skills/agent-briefs")), "/gone/metalportkit/agent/skills/agent-briefs")
        self.write(".gemini/config/mcp_config.json", json.dumps({"mcpServers": {"metalportkit": {"command": "other"}}}))
        was = self.tree()
        self.assertIn("runs something else", self.mpk("setup", "--yes", "--client", "agy", rc=1))
        self.assertEqual(self.tree(), was)

    def test_broken_file_is_left_alone(self):
        for c, p in (("claude", ".claude/settings.json"), ("claude", ".claude.json"), ("codex", ".codex/hooks.json"), ("codex", ".codex/config.toml"),
                     ("agy", ".gemini/config/hooks.json"), ("agy", ".gemini/config/mcp_config.json"), ("opencode", ".config/opencode/opencode.json")):
            shutil.rmtree(self.home)
            os.makedirs(self.home)
            self.write(p, '{"hooks": BROKEN')
            was = self.tree()
            self.assertIn("left alone", self.mpk("setup", "--yes", "--client", c, rc=1), p)
            self.assertEqual(self.tree(), was, p)
            self.assertIn("fail", [r["status"] for r in self.doctor(c, 1).values()])
        self.write(".config/opencode/opencode.json", "{}")
        self.assertIn("OpenCode 2 or newer", self.mpk("setup", "--yes", "--client", "opencode", rc=1, MPK_FAKE_OPENCODE="1.3.0"))
        self.write(".config/opencode/plugins/metalportkit.js", "mine")
        self.assertIn("not ours", self.mpk("setup", "--yes", "--client", "opencode", rc=1))

    def test_nobody_to_ask(self):
        p = subprocess.run([sys.executable, "-c", "import os,sys;os.setsid();os.execv(sys.argv[1],sys.argv[1:])", sys.executable, MPK, "setup", "--client", "agy", "--prefix", self.prefix],
                           capture_output=True, text=True, env=self.env(), stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 1)
        self.assertIn("--yes", p.stderr)
        self.assertEqual(self.tree(), {})
        self.mpk("setup", "--client", "vim", rc=2)
        os.rename(os.path.join(self.bin, "agy"), os.path.join(self.bin, "agy-off"))
        try:
            if not any(os.path.exists(d + "/agy") for d in ("/opt/homebrew/bin", "/usr/local/bin")):
                self.assertIn("not found", self.mpk("setup", "--client", "agy", "--yes", rc=1))
        finally:
            os.rename(os.path.join(self.bin, "agy-off"), os.path.join(self.bin, "agy"))

    def test_doctor_sees_planted_faults(self):
        self.mpk("setup", "--yes")
        self.write("trusted", "")
        for c in CLIENTS:
            self.doctor(c, 0)
            link = self.path(SKILLS[c] + "/add-a-probe")
            to = os.readlink(link)
            os.unlink(link)
            self.assertIn("add-a-probe", self.doctor(c, 1)["skills"]["detail"])
            os.symlink("/nowhere/add-a-probe", link)
            self.assertIn("links to nothing", self.doctor(c, 1)["skills"]["detail"])
            os.unlink(link)
            os.symlink(to, link)
            hooks = open(self.path(HOOKS[c])).read()
            self.write(HOOKS[c], hooks.replace("dispatch.py", "dispatch.py-gone/agent/hooks/dispatch.py"))
            self.assertIn("does not run", self.doctor(c, 1)["hooks"]["detail"])
            self.write(HOOKS[c], hooks)
        self.write(".metalportkit-agent/hooks.json", "{bad")         # it stops the shell commands of every client: doctor is red
        self.assertIn("is not JSON", self.doctor("agy", 1)["hooks"]["detail"])
        d = json.load(open(self.path(".gemini/config/mcp_config.json")))
        d["mcpServers"]["metalportkit"]["args"] = ["/gone/metalportkit_mcp.py"]
        self.write(".gemini/config/mcp_config.json", json.dumps(d))
        self.assertIn("does not answer initialize", self.doctor("agy", 1)["server"]["detail"])
        d["mcpServers"]["metalportkit"]["disabled"] = True
        self.write(".gemini/config/mcp_config.json", json.dumps(d))
        self.assertIn("switched off", self.doctor("agy", 1)["server"]["detail"])

    def test_enabled_and_disabled_in_a_project(self):
        """The fault this check was written for: a project's server in both lists. Disabled wins and Claude Code says nothing."""
        server = {"mcpServers": {"metalportkit": {"command": sys.executable, "args": [os.path.join(ROOT, "agent/mcp/metalportkit_mcp.py")]}}}
        self.write("proj/.mcp.json", json.dumps(server))
        os.makedirs(self.path("proj/.git"))
        os.makedirs(self.path("proj/sub"))
        self.write(".claude.json", json.dumps({"projects": {os.path.realpath(self.path("proj")): {}}}))
        local = "proj/.claude/settings.local.json"
        self.assertIn("waits for your approval", self.doctor("claude", 1, self.path("proj"))["server"]["detail"])
        self.write(local, '{"enabledMcpjsonServers": ["metalportkit"]}')
        self.assertEqual(self.doctor("claude", 1, self.path("proj"))["server"]["status"], "ok")
        self.write(local, '{"enabledMcpjsonServers": ["metalportkit"], "disabledMcpjsonServers": ["metalportkit"]}')
        for d in ("proj", "proj/sub"):
            r = self.doctor("claude", 1, self.path(d))["server"]
            self.assertEqual(r["status"], "fail")
            for word in ("settings.local.json", "disabledMcpjsonServers", "enabledMcpjsonServers", "disabled wins"):
                self.assertIn(word, r["detail"])
        self.assertIn("proj (in enabledMcpjsonServers and in disabledMcpjsonServers: disabled wins)", self.doctor("claude", 1)["projects"]["detail"])   # seen from elsewhere
        p = subprocess.run([self.python, DISPATCH, "claude", "session-start"], input=json.dumps({"cwd": self.path("proj")}), capture_output=True, text=True, env=self.env())
        self.assertIn("NOT connected here", p.stdout)
        self.assertIn("disabled wins", p.stdout)
        self.mpk("setup", "--yes", "--client", "claude")          # a server for all projects mends it
        self.assertEqual(self.doctor("claude", 0, self.path("proj"))["server"]["status"], "ok")

    def hook(self, client, event, d, **more):
        p = subprocess.run([self.python, DISPATCH, client, event], input=json.dumps(d), capture_output=True, text=True, env=self.env(**more))
        return p.returncode, p.stdout, p.stderr

    def test_dispatch(self):
        send = {"claude": lambda c: {"tool_name": "Bash", "tool_input": {"command": c}}, "agy": lambda c: {"toolCall": {"name": "run_command", "args": {"CommandLine": c}}},
                "opencode": lambda c: {"command": c}}
        send["codex"] = send["claude"]
        for c in CLIENTS:                                         # nothing is on by default
            for cmd in ("rm -rf x", "./bench.sh", "cargo build"):
                self.assertEqual(self.hook(c, "pre-tool", send[c](cmd)), (0, "", ""), (c, cmd))
        self.write(".metalportkit-agent/hooks.json", json.dumps({"block_deletes": True, "local_roles": ["timing"]}))
        for c in CLIENTS:
            self.assertEqual(self.hook(c, "pre-tool", send[c]("ls")), (0, "", ""))
            rc, out, err = self.hook(c, "pre-tool", send[c]("rm -rf x"))
            if c == "agy":
                self.assertEqual((rc, json.loads(out)["decision"]), (0, "deny"))
            else:
                self.assertEqual(rc, 2)
                self.assertIn("never deletes", err)
            rc, out, err = self.hook(c, "pre-tool", send[c]("cargo build"))
            if c == "agy":
                self.assertEqual(json.loads(out)["decision"], "ask")
            elif c == "claude":
                self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "ask")
            else:                                                 # these two cannot ask: refuse, with the way on
                self.assertEqual(rc, 2)
                self.assertIn("MPK_ASKED=1", err)
                self.assertEqual(self.hook(c, "pre-tool", send[c]("MPK_ASKED=1 cargo build")), (0, "", ""))
                self.assertEqual(self.hook(c, "pre-tool", send[c]("MPK_ASKED=1 rm x"))[0], 2)
        self.assertEqual(self.hook("claude", "pre-tool", {"tool_name": "Read", "tool_input": {}}), (0, "", ""))
        self.write(".metalportkit-agent/hooks.json", json.dumps({"run_pattern": "^measure", "gate_cmd": "/gone/gate --"}))
        self.assertEqual(self.hook("codex", "pre-tool", send["codex"]("measure it"))[0], 2)
        self.write(".metalportkit-agent/hooks.json", '{"block_deletes": true,}')      # a broken file turns no guard off in silence
        for c in CLIENTS:
            rc, out, err = self.hook(c, "pre-tool", send[c]("ls"))
            self.assertEqual((rc, json.loads(out)["decision"]) if c == "agy" else rc, (0, "deny") if c == "agy" else 2, c)
            self.assertIn("hooks.json", out + err)
            self.assertEqual(self.hook(c, "pre-tool", send[c]("MPK_ASKED=1 ls")), (0, "", ""), c)      # the way to mend it with a shell
            self.assertIn("hooks.json", self.hook(c, "session-start", {})[1])
        self.write(".metalportkit-agent/hooks.json", "{}")
        for c in CLIENTS:
            self.assertIn("NOT connected", self.hook(c, "session-start", {})[1])
        self.mpk("setup", "--yes", "--client", "agy")
        step = json.loads(self.hook("agy", "session-start", {})[1])["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("is_machine_quiet", step)


if __name__ == "__main__":
    unittest.main(verbosity=1, warnings="ignore")
