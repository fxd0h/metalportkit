#!/usr/bin/env python3
"""score.py ROUND [--old]: right tool at the first call and number of calls, from the logs. Answers are judged by a person:
write ROUND/judged.json {"T01": true, ...} and they are counted too."""
import json, os, sys
w = os.path.abspath(sys.argv[1])
ans = json.load(open(os.path.join(w, "answers.json")))
jp = os.path.join(w, "judged.json")
judged = json.load(open(jp)) if os.path.exists(jp) else {}
tot = {False: [0, 0, 0, 0], True: [0, 0, 0, 0]}
for t, a in sorted(ans.items()):
    p = os.path.join(w, "log", t + ".jsonl")
    calls = [json.loads(l) for l in open(p)] if os.path.exists(p) else []
    want = a["old_tool"] if "--old" in sys.argv else a["tool"]
    first = bool(calls) and calls[0]["tool"] in want and not calls[0]["error"]
    print("%s%s first=%-3s answer=%-5s calls=%d %s" % (t, " held" if a["held"] else "     ", "ok" if first else "NO", judged.get(t, "?"), len(calls),
                                                   " ".join(c["tool"] + ("!" if c["error"] else "") for c in calls)))
    x = tot[a["held"]]
    x[0] += 1; x[1] += first; x[2] += bool(judged.get(t)); x[3] += len(calls)
for h, n in ((False, "tuned"), (True, "kept aside")):
    print("%s: tasks=%d first call right=%d answer right=%d calls=%d" % ((n,) + tuple(tot[h])))
