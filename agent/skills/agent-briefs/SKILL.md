---
name: agent-briefs
description: Use when writing the prompt for a sub-agent or when handing work to another session. A brief states the goal, done-when, numbers known, caps, the never-rm rule and the exact report format, so the agent finishes the goal in one pass and reports in a form that can be read in seconds.
---

# Agent briefs

An agent starts with only the brief. The brief is the only lever; make each line earn its place.

## Template
```
ROLE: <one layer or one question, not a symptom list>
GOAL: <one sentence>
DONE WHEN: <observable conditions; the agent ends when all are true>
FACTS: <numbers with source and n; what is already ruled out; paths to read, not text to retype>
QUESTION: <one>
CAPS: <time, tokens, machines allowed, disk floor, model>
RULES: never rm (move to a discard folder); no push; no merge; no writes outside <own dir>;
       no runs on the timing machine unless the brief says LANE; read rules file <path> once
OUTPUT: <the exact format>
REPORT: one compact JSON object, no prose:
  {"result":"READY|PARTIAL|BLOCKED|PENDING","commit":"","micro_test":"","micro_bench":"","numbers":{},"not_proven":[],"files":[]}
```

## Rules for good briefs
1. One question per agent. Several questions get shallow answers to all.
2. Point at files; do not paste them. Say which lines to read.
3. State what is proven and what is a hypothesis, with labels. An agent given your hypothesis tends to return it
   confirmed: give the data, and the question, not the answer you expect.
4. Done-when is a condition, not an activity. "Investigate" has no end; "the biggest term is named with its counter"
   does.
5. Every change comes with its own micro test and micro bench on real objects (seconds), passing before the report.
   No micro test means not done.
6. Caps: a time or token cap and a model: a cheap model for lookups and runs, a stronger one only for a cause with
   no design. Restart a long-running agent with a fresh brief instead of resuming it past a size you set.
7. Tell the agent which resources it may touch and which it may not. Claims are written before work.
8. The agent finishes its whole goal. "More things remain" is a result only if a stated blocker exists.
9. When all that is left is waiting for a queued job, end with result PENDING plus the job id, where the output
   lands and how to read it.
10. Report numbers with source and n; hypotheses marked H. Prose is not needed.

## Reviewer model
When a decision needs an independent read, give a stronger model the facts inline, no tools, closed questions, one
round, capped JSON answer. Triage its answer: accept what matches the facts, reject what contradicts them, and write
down both with the reason. Do not let the reviewer's framing replace a measured number.

## Mistakes and the rule each left
- Mistake: a brief with a symptom list sent an agent chasing each symptom. Rule: own one layer; the integrator does
  not debug.
- Mistake: an agent removed files it considered junk. Rule: never rm; move to a discard folder, a human decides.
- Mistake: agents wrote into each other's directories and shared caches. Rule: outputs only under the agent's own
  directory; shared caches only through the cache tool.
- Mistake: three agents after the same two-error pattern. Rule: after two or three errors in one layer, look for the
  common cause and build an auditor with counters; pause the agents chasing symptoms.
- Mistake: the agent's report narrated its search. Rule: fixed report format, short.
- Mistake: an agent waited a long time for a queued job. Rule: end with PENDING and the notes to read the result.
11. Agents with the metalportkit MCP server need no list of commands: state the question ("run X and say which tests fail",
    "did the output change"). Forbid plain `ssh`, `nohup`, `pgrep` and sleep loops for jobs: `run_job` and `check_job` do that.
