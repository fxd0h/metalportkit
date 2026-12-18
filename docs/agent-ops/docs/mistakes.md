# Mistakes and the rule each left

Examples are from one project; "n" is the number of times we saw it. They are why the rules exist, not proof the rules are optimal.

| Mistake we made | Cost | Rule it left |
|---|---|---|
| Reported a cause from reading logs or guessing | Fixes that did not touch the cause | Cause only with a pointer (code, disassembly, counter). Otherwise label it H. |
| Sent runs to the timing machine on stale binaries or old flags | Whole batches void | Freshness gate before any run; one batch per train on the newest binary |
| Each agent queued its own runs | Out-of-date tests, a cold cache after every translator change | One batch per train; agents file a request and end PENDING |
| A flag set but the feature stayed off | A run measured nothing | Effect check in the first seconds; validity script after every arm; void runs are not reported |
| A probe slowed what it measured | Two worthless runs | Every probe has a measured cost; more than 5 % slower is void |
| Symptom agents (one per visible bug) | Overlapping partial fixes | Agents own a layer; after 2 or 3 errors in a layer, build an auditor with counters |
| Two investigations shared one analysis server | The important one stopped | One open target per server; one server per investigation |
| Whole-binary name listings on a huge program | Server died above its memory limit | Search by pattern or address; never list everything |
| Agents waited awake for queued jobs | Tokens spent on nothing | Write the job id and end PENDING |
| Synthetic stand-ins in unit tests | Bug hidden twice | Micro tests use objects from the real path |
| Switches that interacted | Results not attributable | Independence rule, ledger, tests all off / each / all on |
| A proven switch left off for days | Work not landed | Daily diff of ledger against config; land the same day |
| A changed value turned on after a check on an older build | Regression in real use | Nothing enters config without the whole pipeline on the final binary |
| Live speed numbers compared across runs | Differences of 25 % between identical runs | Measure levers on a fixed input first; live runs confirm |
| Opened pictures to judge them | Tokens | Scripts with metrics; a picture question without a metric gets a metric first |
| Copying a cache between disks by hand | Gigabytes and a stale key | One canonical cache per key; copy-on-write clones per job |
| Deleting with wildcards | Risk of removing the wrong things | Delete by explicit lists with validated prefixes; agents move to a discard directory instead |
| Writing temporary files to volatile folders | Work lost at reboot | Permanent scratch folders, git-ignored |
| Findings kept in chat | The same search repeated | Findings database: every finding including empty searches, with provenance |
