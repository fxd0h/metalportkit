# Briefs and reports

## A brief an agent can finish (observed)

Keep it under about 3,000 characters and point to files instead of pasting them. Fields (template: [../templates/brief.md](../templates/brief.md)):

- **GOAL**: one line.
- **DONE WHEN**: a measurable gate.
- **CONTEXT**: two to five facts, numbers only.
- **READ**: one to three exact files or sections.
- **DO NOT**: run the application, launch agents, touch these files, widen scope, push, delete.
- **STOP IF**: you need something outside scope, the gate fails, a run takes longer than N minutes.
- **REPORT**: the format and the length.
- **QUESTION**: the one question this agent answers; **SMALLEST TEST** that answers it; **TIME CAP and WORK CAP**.
- **DESIGN NOTE** before code for anything risky: paths, locks, ordering, why it works, expected gain, reviewed against the code. Risky changes get an independent diff review before any run.

A short file of standing rules (about thirty lines) is referenced by every brief and read once, instead of copying the rules into each brief.

## Reports (observed)

One compact JSON object, no prose: `result` (READY, PARTIAL, BLOCKED or PENDING), `commit`, `micro_test`, `micro_bench`, `numbers` (each with source and n), `not_proven`, `files`. Marking unproven items is part of the format. Template: [../templates/report.json](../templates/report.json).

Reports state the **coverage** of every measurement: what fraction of the total it measured. Claims point to a log line or a run id and a commit. A commit body has four lines: Problem (as seen), Cause (with pointer), Fix, Proof (test, n, machine).

## Waiting (observed)

An agent that stays awake waiting for a queued job burns tokens. If all that is left is a queued job, the agent writes the job id, where its output lands, and how to read it, then **ends** with result PENDING. The coordinator reads the output when the job ends. Where a short wait is needed, it is capped (a few minutes) and the final message is one line.

## Agents do not message each other (observed)

Messaging another agent re-parented it and the coordinator lost its reports. Data moves through files in a notes directory, named in the report; the coordinator relays.

## Questions about something you cannot read yourself (observed)

When a fact about the target program is missing, the agent does not guess and does not open the analysis tool. It appends one line to a question queue (time, role, question, why needed), checks the findings database, and continues with other work. The coordinator sends the queue to the reverse-engineering agent **in one batch** (three or four questions per agent), and the answers land in the findings database and a dated note.
