#!/usr/bin/env python3
"""Tests for the hooks. Run: python3 tests/test_hooks.py   Uses a scratch dir under tests/ (git-ignored), stub gate and timing commands."""
import json, os, stat, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(HERE, "..")
WS = os.path.join(HERE, "scratch", "ws-%d" % os.getpid())


def stub(name, body):
    p = os.path.join(WS, name)
    with open(p, "w") as f:
        f.write(body)
    os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
    return p


def hook(script, command, cfg=None, env=None):
    cp = os.path.join(WS, "hooks.json")
    with open(cp, "w") as f:
        json.dump(cfg or {}, f)
    e = dict(os.environ, **dict({"MPK_HOOKS_CONFIG": cp, "MPK_RUNKIT_HOME": os.path.join(WS, "rk")}, **(env or {})))
    p = subprocess.run([sys.executable, os.path.join(HOOKS, script)], input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
                       capture_output=True, text=True, env=e)
    return p.returncode, p.stdout, p.stderr


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(WS)
        cls.gate = stub("gate", '#!/bin/sh\n[ -f "%s/refuse" ] && { echo "stale cache"; exit 78; }\nexit 0\n' % WS)
        cls.timing = stub("timing", '#!/bin/sh\n[ -f "%s/held" ] && { echo "timing lock held by pid 9"; exit 1; }\nexit 0\n' % WS)

    def flag(self, n, on):
        p = os.path.join(WS, n)
        if on:
            open(p, "w").close()
        elif os.path.exists(p):
            os.rename(p, p + ".off.%d" % len(os.listdir(WS)))

    def test_block_rm(self):
        for c in ["rm -rf build", "sudo bash -lc 'rm x'", "sudo rm x", "cd a && rm -f b", "nice -n 19 rm x", "find . -name '*.o' -delete", "find . -exec rm {} +",
                  "bash -c 'cd a; rm x'", "ls | xargs rm", "git clean -fd", "FOO=1 rm x", "/bin/rm x",
                  # where a shell puts a command that is not the first word
                  "if [ -d x ]; then rm -rf x; fi", "for f in *; do rm $f; done", "while read f; do rm $f; done < l", "{ rm x; }", "! rm x", "test -f x || { rm x; }",
                  "if rm x; then echo; fi", "timeout 5 rm -rf x", "timeout -k 5 5 rm x", "stdbuf -oL rm x", "nice -n 5 timeout 5 rm x", "case a in a) rm x;; esac", "f() { rm x; }; f",
                  "ls | xargs -n 1 rm", "ls | xargs -I{} rm {}", "find . -exec sh -c 'rm x' \\;", "eval 'rm x'", "eval rm x",
                  "echo \"a <<n\"\nrm -rf b", "bash <<EOF\nrm -rf b\nEOF", "cat <<'EOF' | sh\nrm -rf b\nEOF", "echo $(rm x)", "echo \"$(rm x)\"", "\\rm x", "ls \\\n && rm x"]:
            rc, _, err = hook("block-rm.py", c)
            self.assertEqual(rc, 2, c)
            self.assertIn("discard", err)
        for c in ["ls -la", 'git commit -m "fix; rm stuff"', "echo rm x", "cat <<'EOF'\nrm -rf /\nEOF", "mv a ~/discard/", "grep -rn 'rm ' src", "python3 -c 'import os'",
                  "echo done; echo then rm", "timeout 5 ls rm", "echo 'if x; then rm y; fi'", "cat > f <<EOF\nif x; then rm y; fi\nEOF", "echo '$(rm x)'"]:
            self.assertEqual(hook("block-rm.py", c)[0], 0, c)

    def test_gate(self):
        cfg = {"gate_cmd": self.gate + " --wrap --", "run_pattern": r"^(\./)?bench\.sh"}
        self.flag("refuse", False)
        self.assertEqual(hook("fresh-gate-before-run.py", "./bench.sh -s scene", cfg)[0], 0)
        self.flag("refuse", True)
        rc, _, err = hook("fresh-gate-before-run.py", "./bench.sh -s scene", cfg)
        self.assertEqual(rc, 2); self.assertIn("stale cache", err)
        self.assertEqual(hook("fresh-gate-before-run.py", "ls", cfg)[0], 0)  # not a run
        self.flag("refuse", False)
        rc, _, err = hook("fresh-gate-before-run.py", "./bench.sh", {"gate_cmd": "/nonexistent/gate --", "run_pattern": r"bench"})
        self.assertEqual(rc, 2); self.assertIn("could not run", err)

    def test_gate_sees_the_settings_of_the_command(self):
        """A setting written before the command reaches the gate as the run would get it."""
        gate = stub("gate-env", '#!/bin/sh\n[ -z "${APP_BAD-}" ] || { echo "unknown variable APP_BAD=$APP_BAD"; exit 78; }\nexit 0\n')
        cfg = {"gate_cmd": gate + " --wrap --", "run_pattern": r"^(\./)?bench\.sh"}
        f = "fresh-gate-before-run.py"
        for bad in ("APP_BAD=1 ./bench.sh", "env APP_BAD=1 ./bench.sh", "A=1 APP_BAD=1 nice -n 5 ./bench.sh", "export APP_BAD=1; ./bench.sh", "export APP_BAD=1\n./bench.sh",
                    "APP_BAD=1 bash -c './bench.sh -s x'", "bash -c 'APP_BAD=1 ./bench.sh'", "APP_BAD=1; export APP_BAD; ./bench.sh", "set -a; APP_BAD=1; ./bench.sh"):
            rc, _, err = hook(f, bad, cfg)
            self.assertEqual(rc, 2, bad); self.assertIn("unknown variable APP_BAD=1", err, bad)
        for good in ("./bench.sh", "GOOD=1 ./bench.sh", "APP_BAD=1 ls; ./bench.sh", "APP_BAD=1; ./bench.sh", "export APP_BAD=1; unset APP_BAD; ./bench.sh", "APP_BAD=1 env -u APP_BAD ./bench.sh"):
            self.assertEqual(hook(f, good, cfg)[0], 0, good)
        self.assertEqual(hook(f, "./bench.sh", cfg, {"APP_BAD": "1"})[0], 2)          # and what the session has set, as before
        self.assertEqual(hook(f, "APP_BAD= ./bench.sh", cfg, {"APP_BAD": "1"})[0], 0)

    def test_a_broken_settings_file_stops(self):
        """A guard whose settings cannot be read is not off: it refuses and names the file."""
        cp = os.path.join(WS, "broken.json")
        for text in ('{"block_deletes": true,}', "[]", ""):
            with open(cp, "w") as f:
                f.write(text)
            for script in ("fresh-gate-before-run.py", "refuse-heavy-while-timing.py", "warn-machine-role.py", "refuse-wide-search.py", "refuse-waiting-loops.py", "block-rm.py"):
                rc, _, err = hook(script, "rm -rf x; ./bench.sh; cargo build; find / -name x; while pgrep x; do sleep 1; done", {}, {"MPK_HOOKS_CONFIG": cp})
                self.assertEqual(rc, 2, (script, text)); self.assertIn("broken.json", err, script)
        self.assertEqual(hook("warn-machine-role.py", "ls", {}, {"MPK_HOOKS_CONFIG": os.path.join(WS, "none.json")}), (0, "", ""))     # no file = no settings

    def test_timing(self):
        cfg = {"timing_check_cmd": self.timing}
        self.flag("held", False)
        self.assertEqual(hook("refuse-heavy-while-timing.py", "cargo build --release", cfg)[0], 0)
        self.flag("held", True)
        rc, _, err = hook("refuse-heavy-while-timing.py", "cargo build --release", cfg)
        self.assertEqual(rc, 2); self.assertIn("runkit-heavy", err)
        self.assertEqual(hook("refuse-heavy-while-timing.py", "runkit-heavy -- cargo build", cfg)[0], 0)
        self.assertEqual(hook("refuse-heavy-while-timing.py", "ls", cfg)[0], 0)
        self.assertEqual(hook("refuse-heavy-while-timing.py", "nice -n 19 make -j8", cfg)[0], 2)
        self.flag("held", False)

    def test_example_config_and_default(self):
        """The shipped example, and no key at all, ask a command that exists: free = allowed, held = blocked."""
        with open(os.path.join(HOOKS, "hooks.example.json")) as f:
            example = json.load(f)
        lock = os.path.join(WS, "timing-lock")
        env = {"PATH": os.path.join(HOOKS, "..", "..", "tools", "runkit", "bin") + os.pathsep + os.environ["PATH"], "MPK_RUNKIT_TIMING_DIR": lock}
        for cfg in (example, {}):
            rc, _, err = hook("refuse-heavy-while-timing.py", "cargo build", cfg, env)
            self.assertEqual(rc, 0, err)
        holder = subprocess.Popen(["runkit-timing", "hold", "--label", "t", "--", "sh", "-c", "echo up; read x"], env=dict(os.environ, **env),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertIn("up", holder.stdout.readline())
            for cfg in (example, {}):
                self.assertEqual(hook("refuse-heavy-while-timing.py", "cargo build", cfg, env)[0], 2)
        finally:
            holder.communicate("\n", timeout=30)

    def test_batch_hold_home(self):
        cfg = {"timing_check_cmd": self.timing}
        for sub in (".metalportkit/runkit", ".runkit"):     # the home of today, and the old one
            home = os.path.join(WS, "home" + sub.replace("/", "-"))
            os.makedirs(os.path.join(home, sub))
            env = {"HOME": home, "MPK_RUNKIT_HOME": "", "MPK_HOME": ""}
            self.assertEqual(hook("refuse-heavy-while-timing.py", "cargo build", cfg, env)[0], 0)
            with open(os.path.join(home, sub, "batch-hold"), "w") as f:
                f.write("%d\n" % os.getpid())
            rc, _, err = hook("refuse-heavy-while-timing.py", "cargo build", cfg, env)
            self.assertEqual(rc, 2, sub); self.assertIn("batch hold", err)

    def test_role(self):
        cfg = {"local_roles": ["timing"], "hosts": {"buildbox": ["build"], "lab": ["analysis"]}}
        rc, out, _ = hook("warn-machine-role.py", "cargo build", cfg)  # build job on the timing machine
        self.assertEqual(rc, 0); self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "ask")
        self.assertEqual(hook("warn-machine-role.py", "ssh buildbox cargo build", cfg), (0, "", ""))
        self.assertEqual(hook("warn-machine-role.py", "ssh buildbox ./bench.sh", cfg)[1] != "", True)  # timing job on a build box
        rc, _, err = hook("warn-machine-role.py", "python3 ringtrace-read.py x --stats", dict(cfg, role_mode="block"))
        self.assertEqual(rc, 2)
        self.assertEqual(hook("warn-machine-role.py", "ls", cfg), (0, "", ""))

    def test_role_finds_the_host_behind_options(self):
        cfg = {"local_roles": [], "hosts": {"timebox": ["timing"]}, "role_mode": "block"}
        for bad in ("ssh timebox cargo build", "ssh -p 22 timebox cargo build", "ssh -p22 timebox cargo build", "ssh -o BatchMode=yes -i ~/.ssh/k me@timebox 'cargo build'", "ssh -tt -l me timebox make -j8",
                    "ssh -vp 22 timebox cargo build", "ssh -J jump:22 timebox cargo build", "ssh ssh://me@timebox:22 cargo build", "ssh timebox -p 22 cargo build", "ssh timebox -- cargo build", "mosh -p 60001 timebox cargo build",
                    "ssh timebox 'cd app && nice make'", "labfarm run --src wt timebox -- cargo build", "labfarm run --src=wt timebox -- cargo build"):
            self.assertEqual(hook("warn-machine-role.py", bad, cfg)[0], 2, bad)
        for good in ("ssh -p 22 other cargo build", "ssh -l timebox other cargo build", "ssh -p 22 timebox uptime", "ssh -p 22 timebox"):
            self.assertEqual(hook("warn-machine-role.py", good, cfg)[0], 0, good)

    def test_waiting_loops(self):
        f = "refuse-waiting-loops.py"
        for bad in ("while pgrep -f prebake.sh; do sleep 5; done; ./series.sh", "until ! ps ax | grep -q '[p]rebake'; do sleep 3; done", "for i in 1 2 3; do pgrep -x app || break; sleep 2; done"):
            rc, _, err = hook(f, bad, {})
            self.assertEqual(rc, 2, bad)
            self.assertIn("--after-ok", err)
        for good in ("runkit start --after-ok 12-3 -- ./series.sh", "for f in *.log; do grep x $f; done", "pgrep -x app", "until [ -e done ]; do sleep 1; done", "cat > a.sh <<'E'\nwhile pgrep x; do sleep 1; done\nE"):
            self.assertEqual(hook(f, good, {})[0], 0, good)
        self.assertEqual(hook(f, "while pgrep x; do sleep 1; done", {"allow_waiting_loops": True})[0], 0)

    def test_a_search_of_a_whole_disk(self):
        f, home = "refuse-wide-search.py", os.path.expanduser("~")
        cfg = {"search_roots": ["~/work/app", "~/work/notes"]}
        for bad in ("find / -name x", "find /Users -iname '*.log'", "find ~ -name x 2>/dev/null", 'find "$HOME" -type f', "find %s/ -name x" % home, "find /Volumes -name x",
                    "sudo nice -n 10 find -L / -name x", "timeout 60 find ~/* -name x", "ls; x=$(find / -name y | head -1)", 'echo "$(find / -name y)"', "cd ~ && find . -name x",
                    "cd / ; find -name x", "bash -c 'find /home/NAME -name x'", "find ./src / -name x", "find / -maxdepth 6 -name x"):
            rc, _, err = hook(f, bad, cfg)
            self.assertEqual(rc, 2, bad)
            self.assertIn("find ~/work/app ~/work/notes -name NAME", err)
        for good in ("find ~/work/app -name x", "find . -name x", "find /usr/local/lib -name x", "find / -maxdepth 1", "find /Volumes/Data/project -name x",
                     "grep -rn find / /dev/null", "echo 'find / is slow'", "cd /tmp && find . -name x", "cat > a.sh <<'E'\nfind / -name x\nE", "git log --grep 'find /'"):
            self.assertEqual(hook(f, good, cfg)[0], 0, good)
        self.assertEqual(hook(f, "find / -name x", {"allow_wide_search": True})[0], 0)
        # a home that lies elsewhere is a home too
        for cmd, rc in (("find ~ -name x", 2), ("cd && find . -name x", 2), ("find ~/work/app -name x", 0)):
            self.assertEqual(hook(f, cmd, cfg, {"HOME": "/srv/homes/a/b"})[0], rc, cmd)

    def test_a_brief_without_what_was_tried(self):
        def brief(prompt, tool="Agent"):
            r = subprocess.run([sys.executable, os.path.join(HERE, "..", "refuse-untried-brief.py")], input=json.dumps({"tool_name": tool, "tool_input": {"prompt": prompt}}), capture_output=True, text=True,
                               env=dict(os.environ, MPK_HOOKS_CONFIG="/nonexistent"))
            return r.returncode
        long = "Make the shadow pass faster. " * 80
        self.assertEqual(brief(long), 2)
        self.assertEqual(brief(long + "\nTried before:"), 2, "an empty line says nothing")
        self.assertEqual(brief(long + "\n**Tried before:** half size, dropped 3 May, fact 12ab34"), 0)
        self.assertEqual(brief("List the files."), 0)
        self.assertEqual(brief(long, "Bash"), 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
