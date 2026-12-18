# Cost and models

## Model per task (opinion, from cost pressure)

Cheapest model that can do the task: a small model for reading, listing and mechanical edits; a mid model for designed work; the largest only for a cause with no design yet. We did not run a controlled comparison. Restart an agent with a fresh brief once it passes roughly 150,000 tokens of context instead of resuming it; kill finished agents and their stale waiters.

## What burned tokens (observed)

- Agents reading whole large files instead of the lines they needed (grep, `sed -n`).
- Narration and progress messages. Reports are one JSON object.
- Looking at images to judge a picture. Pictures are judged by scripts with metrics (colour flips, luma, crop comparisons). A picture question without a metric gets a metric first, validated on old runs.
- Waiting agents (see the briefs page).
- Repeating a question the notes already answered. Search the notes and the findings database first; there is a local search over the notes.
- Several agents each opening the same big analysis target. Batch the questions.
- Runs that could not verify anything.

## Saving is efficiency, not stopping (opinion)

"Save tokens" does not mean "do less". Idle machines get their next task. Known work is launched now, in parallel if needed, not deferred.

## Compaction and resuming (observed)

After a context compaction or a new session, a resume step reloads the working method, the current state page, and the list of skills and docs to read. Work lost quality after compaction until this was made mandatory and short (a hook payload under about 9 KB).
