#!/usr/bin/env python3
"""PreToolUse hook (Agent, Task): refuse the brief of a sub-agent that does not say what was tried before.
Agents were sent to try ideas that had been tried and closed, because nobody had looked. A brief of brief_min_chars (1500) or more needs a line
`Tried before:` with what `revfacts tried` (MCP: find_fact) answered: the verdicts with their ids or dates, or `nothing found for WORDS`.
Config keys: brief_min_chars (0 turns it off), brief_line (the expression of that line)."""
import json, os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import hooklib as h


def main():
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return
    if d.get("tool_name") not in ("Agent", "Task"):
        return
    text = (d.get("tool_input") or {}).get("prompt") or ""
    least = int(h.cfg("brief_min_chars", 1500))
    if not least or len(text) < least or re.search(h.cfg("brief_line", r"(?im)^\W*tried before\W*:\s*\S.{9,}"), text):
        return
    h.block("Refused: the brief does not say what was tried before. Ask first: revfacts tried WORDS (MCP: find_fact), then add one line to the brief:\n"
            "  Tried before: <what it answered, with verdict and date or id> | nothing found for <WORDS>")


if __name__ == "__main__":
    main()
