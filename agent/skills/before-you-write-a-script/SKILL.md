---
name: before-you-write-a-script
description: Use BEFORE writing any throw-away script or shell loop around runs, logs, pictures, traces, jobs, branches or pull requests - inline Python for medians, grep and awk over logs, ps or pgrep, sleep loops, kill, PIL on screenshots, xctrace XML by hand, git loops over branches, gh by hand. Names the metalportkit tool that already answers the question.
---

# Before you write a script

A script written for one question has no test, is thrown away, and is written again the next day a little differently. Each row is a script that was written by
hand many times. Ask the tool of the MCP server; the command behind it is the same without the server.

| you are about to | ask | command |
|---|---|---|
| grep numbers out of logs and take medians, compare groups | `what_do_logs_say` | `runkit-compare fields` |
| see why one start died and another lived | `find_command` "logs" | `runkit-compare logs` |
| start a series of runs | `check_experiment`, first with `tried_on` a log you have | `runkit-experiment rehearse`, then `run` |
| look whether screenshots are black, magenta or unlike the base | `is_picture_sound` | `framediff sanity --base A --base B` |
| know what a running program's CPU cycles wait for (cache misses, stalls, branches), by thread and function | `what_holds_it_back` `side=cpu` | `runkit-critpath bottlenecks` |
| know what holds its GPU: busiest unit, empty cores, by labelled step | `what_holds_it_back` `side=gpu` | `runkit-gpubusy counters` |
| read an Instruments recording of the GPU | `where_gpu_time_goes` | `runkit-gpubusy` |
| find what a GPU pass costs, how many instructions it ran, what limits it | `where_gpu_time_goes` with `profile` | `runkit-gpucap capture`, `profile`, `compare` |
| look for finished work that is in no build | `what_is_not_merged` | `runkit-loose` |
| read the checks of a pull request, start them again, merge | `are_pull_requests_ready` | `runkit-prs`, `again`, `merge --tested SHA` |
| see whether an agent hangs | `are_agents_stuck` | `agent/bin/agents-stale.py` |
| wait for, find or kill a process | `check_job`, `is_program_running`, `cancel_job` | `runkit wait`, `running`, `cancel` |
| clean up after a stopped series | `read_experiment` on its folder | `runkit-experiment left` |

## When no row fits
1. `find_command` with two or three words of what you want to know. It searches the whole help of every command.
2. A tool that answers nearly: extend it, with a test that plants the fault it must see. A new command only for a new question.
3. What knows one program (its log lines, its folders, its start script) stays in that project, in the adapter or a small config, not here.

## Reading an answer
`answer` first, then `coverage` and `limits`. NOT CHECKED, NO-RUNNER, "not known" and an empty list are not "fine". A number from one log or one replay has no spread.
