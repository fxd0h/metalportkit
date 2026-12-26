---
name: write-a-kernel-from-a-goal
description: Use before rewriting a GPU kernel or shader to be faster than the one you have (a port's translated program, a hot compute pass). Sends the work through `runkit-kernel`: price first, a goal instead of a method, a plain kernel before any writer, three quality forms, judged on recordings and in a live twin.
---

# Write a kernel from a goal

A writer who gets the original's method gives it back, a little changed. A writer who gets the goal can find another way. The tool
`runkit-kernel` holds the order; a stage that lacks the proof of the one before is refused (exit 78) and says why.

Ask first, every time: `runkit-kernel --config FILE status` and `next`. Formats of the report files: `docs/runkit/kernel-factory.md`.

1. **`price`**: hash, full name, ms as played in the scene that decides, and a frame without it. A row of a pass map that holds other
   programs is no price. Read the warning about like names: a cheap program may carry the name of a dear family.
2. **`record`**: inputs of one dispatch from the deciding scene and from another one (`tools/dcap`), today's form replayed on them.
3. **`goal`**: one page on what must come out. No steps, no sample counts, no constants of the original: those go to `judge/original.md`,
   which no writer sees. Every limit names the noise of the program's own frames.
4. **`plain`**: another agent, in `rooms/plain`, writes a slow kernel from the pages alone. Red means the pages are wrong: mend them.
5. **`write`**: today's form timed on the recordings is the budget. One room a writer, each with another first idea, each handing in
   Fast, Normal and High, or the reason why a form makes no sense. Give the writer the room's path and nothing else; hand in with the
   writer's session record.
6. **`judge`**: picture and cost in one table. One letter a round: send the writer that file and no more.
7. **`play`**: all forms switched live by the player's level key in one `runkit-experiment` run, pictures checked by block.

Rules for you, the one who runs it:
- Do not edit `state.json`, and do not make a report file by hand: it comes from the replayer or the judge that measured.
- Who has read the original writes no kernel and changes none.
- A refusal is the answer. Get the missing proof; do not look for a way round.
