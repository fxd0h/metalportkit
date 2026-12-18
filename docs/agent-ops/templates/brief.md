GOAL: <one line>
DONE WHEN: <measurable gate>
QUESTION: <the one question this agent answers>
SMALLEST TEST: <the smallest check that answers it>
CONTEXT: <2-5 facts, numbers only>
READ: <1-3 exact files or sections>   (standing rules: <path to the short rules file>)
WHERE: worktree <path>, branch <name>, build on <machine>
DO NOT: run the application | launch agents | touch <files> | widen scope | push | delete
STOP AND REPORT IF: you need something outside scope, the gate fails, or a run takes longer than <N> minutes
TIME CAP: <hours>   WORK CAP: <runs>
DESIGN NOTE: required before code if the change is risky (paths, locks, ordering, why it works, expected gain)
REPORT: JSON per templates/report.json, <= <N> words of values
