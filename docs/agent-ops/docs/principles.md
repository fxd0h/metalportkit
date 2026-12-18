# Principles

## 1. Micro proof first (observed)

Every change comes with a small test and a small bench on **real objects**, running in seconds, that fails without the change and passes with it. The agent runs them before reporting. "No micro proof, not done."

Why: the full application was the bottleneck (minutes per run, one machine). Anything that could be shown in a unit test, a replay of a recorded input, or a bench on one component was shown there, and the full run only confirmed.

Real objects matter. A fix that depends on how the application sees objects your code made (lists, tables, handles) must be tested with objects built by the same path the application uses. A stand-in object hid the bug in one case and cost two full runs of about five minutes each (observed, n=1 incident).

## 2. Evidence before claims (observed)

- A cause is written down only with a pointer: file and line, disassembly address, a measured counter, a run id. Without one, it is a hypothesis and the report says "H".
- Before a fix, three things are visible in the brief: what the original program does on that path (read, not guessed), what our code does today (file:line), and a cheap live counter that will show whether the fix took effect. Working blind cost days of fixes that did not touch the cause.
- "Not the cause" is a claim too. State the criterion and the scene it was tested in. An agent's "not the cause" was once taken as a result without its criterion or scene being stated (observed, n=1); the coordinator now states both with every verdict.
- Check present-state claims live. Whether something is on, merged, or fast today is read from the config or the binary, not remembered.

## 3. Numbers carry provenance (observed)

Every number in a report says: how it was measured (live, bench, replay, estimate), the sample size n, the machine, the binary, the scene, and whether anything else was running (contended: yes or no). Numbers come from tools, not from hand-reading logs.

Live measurements of an uncontrolled scene vary a lot: two identical runs of the same open scene gave 17.6 and 12.4 frames per second (observed, one project, n=2). So speed levers are measured on a fixed input first (a recorded replay, per-section times), and live runs only confirm.

## 4. Hypotheses are labelled (observed)

`F` = proven (two independent reads, or a tool observed it), `H` = hypothesis. Both are stored, with their source. An `H` that someone built on without saying so is the most expensive kind of error we had.

## 5. Look at the original and at neighbours first (opinion)

Before designing, read how the reference implementation does it and how two or three related projects solved the same problem. We saw the same fix reinvented several times that a neighbour project already had. This is cheap and, in our experience, it pays back; we have not measured it.

## 6. Do not guess, ask the right tool (observed)

Questions about a binary go to the reverse-engineering database first, then to a reverse-engineering agent in batches. Questions about our own notes go to a local search over the notes. Guessing is slower than both once the notes exist.

## 7. Build to be measured (opinion)

When you add a feature, add a counter for it, a switch to turn it off, and a path a bench can call. Retrofitting measurement after the fact cost more than building it in.

## 8. Probes must not slow what they measure (observed)

A probe that costs more than a few percent of the frame makes its own measurement meaningless. Every probe has a measured cost; a run with a probe more than 5 % slower than without is void. Counters in memory (an atomic add) on the hot path, everything else on worker threads or another process.
