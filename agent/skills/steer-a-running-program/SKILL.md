---
name: steer-a-running-program
description: Use when a setting, a place or a measurement of a RUNNING program has to change or be asked during a test - instead of restarting it, editing files it reads, or parsing its log for the effect.
---

# Steer a running program

The program opens a ring (crate `ringctl`); you send it commands. Tool: `steer_program`, or `ringctl -r RUNDIR ...`.

1. `list` first: the program's keys, their types and ranges, its verbs.
2. `set A=1 B=2`: all or none, at one frame border. Read the answer: `taken` + `acts_from`, `refused` + `why`, `no answer` + `why`.
   "No answer" is not "taken": ask `get` before you go on.
3. A series of steps: a file, `ringctl -r RUNDIR walk steps.txt` (commands, `wait frames N`, `wait seconds S`); it stops at the first
   line that was not taken and prints one table.
4. An A/B inside one run: give `runkit-experiment` the ring as its `control` (ringctl's README has the three fields).

A new program: `ringctl::Server::create(path, keys)`, then `for (seq, request) in ring.frame(n)` once a frame and `ring.answer(...)`
for each. Off unless its user asks for it.
