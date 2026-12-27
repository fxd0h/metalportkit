#!/usr/bin/env python3
"""PreToolUse hook (Bash): run the freshness gate before a measured run.
A command is a measured run when it matches `run_pattern` (regex, default: bench / run-bench / measured-run).
The gate is `gate_cmd` (default `runkit-fresh-gate --wrap --`) followed by the command's words, plus `--bin B` for each
entry of `gate_bins`, with the variables the command line sets for the run. Exit 78 or any failure blocks the command and shows the gate's output. If the gate is not
installed the run is blocked too (a silent skip would defeat the purpose). Config keys: run_pattern, gate_cmd, gate_bins."""
import os, re, shlex, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import hooklib as h

DEFAULT = r"(^|[\s/])(bench|run-bench|measured-run)(\.sh)?(\s|$)"


def main():
    cmd = h.read_command()
    h.config()
    pat = re.compile(h.cfg("run_pattern", DEFAULT))
    for words in h.segments(cmd):
        w = h.effective(words)
        line = " ".join(w)
        if not w or not pat.search(line):
            continue
        gate = h.cfg("gate_cmd", "runkit-fresh-gate --wrap --")
        gate = shlex.split(gate) if isinstance(gate, str) else list(gate)
        # --bin options must come before the `--` that separates the wrapped command
        pre = gate[:-1] if gate and gate[-1] == "--" else gate
        post = ["--"] if gate and gate[-1] == "--" else []
        bins = h.cfg("gate_bins", []) or []
        for b in bins:
            pre += ["--bin", b]
        try:
            env = dict(os.environ)                      # as the run would get it: A=1 cmd, env A=1 cmd, export A=1; cmd
            for k, v in words.env.items():
                if v is None:
                    env.pop(k, None)
                elif k != "PATH":                       # the gate itself is found by this one
                    env[k] = v
            p = subprocess.run(pre + post + w, capture_output=True, text=True, timeout=60, env=env)
        except (OSError, subprocess.TimeoutExpired) as ex:
            h.block("Freshness gate could not run (%s). Install runkit or set gate_cmd; a measured run must not start unchecked." % ex)
        if p.returncode != 0:
            h.block("Freshness gate refused this run (exit %d):\n%s\nFix the cause (rebuild, warm the cache for this binary, drop the unknown variable); do not bypass." %
                    (p.returncode, (p.stdout + p.stderr).strip()))
    sys.exit(0)


if __name__ == "__main__":
    main()
