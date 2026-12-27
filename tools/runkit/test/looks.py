"""looks.sh for the Python tests: waiting for what must come, never for a time. NEVER is only against hanging: when it passes,
the state never came, it does not say that something was wrong with the time. The environment of the program needs MPK_RUNKIT_LOOKS=1."""
import glob
import json
import os
import time

NEVER = 600


def until(cond, what="it", limit=NEVER):
    end = time.monotonic() + limit
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("never came: " + what)
        time.sleep(0.1)


def records(home):
    """Every job record of this state, as {id: record}."""
    out = {}
    for f in glob.glob(os.path.join(home, "jobs", "*.json")):
        if "." in os.path.basename(f)[:-len(".json")]:
            continue                        # ID.env.json and its like are not records
        try:
            with open(f) as h:
                out[os.path.basename(f)[:-len(".json")]] = json.load(h)
        except (OSError, ValueError):
            pass
    return out


def looks(home, jid):
    try:
        return os.path.getsize(os.path.join(home, "jobs", jid + ".looks"))
    except OSError:
        return 0


def looked(home, *jids):
    """Each of these jobs has looked twice more (or ended; the first look may have begun before): "still queued" after this is
    what the program decided, knowing what the test did last."""
    marks = [looks(home, j) for j in jids]
    until(lambda: all(looks(home, j) >= m + 2 or records(home).get(j, {}).get("state") == "finished" for j, m in zip(jids, marks)),
          "two more looks of " + " ".join(jids))
