#!/usr/bin/env python3
"""agents-stale.py [--wait] [--json] [--min 12] [--idle 30] [--rest FILE] [--selftest] DIR: sub-agents that stand still, from their transcripts.

  STUCK  the last tool call has had no answer for --min minutes. A foreground call ends after 10 minutes at most, so an older open
         one hangs: most likely on a permission question that nobody sees.
  IDLE   nothing written for --idle minutes, ended or not: it needs a next step, a row in the rest file, or to be closed.
DIR holds the transcripts of one session (<id>.output, JSON lines). The rest file has rows `id<TAB>rests until (epoch)<TAB>why`.
--wait looks every minute and ends at the first find. Exit: 0 none | 1 found | 2 usage | 3 no such directory.
A session's project keeps its rest file and its list of agents; this file only reads transcripts. `runkit jobs --report` is the same
question for shell jobs."""
import json, os, sys, time
from datetime import datetime, timezone

def open_call(path):
    """-> (start time, text) of the oldest call without an answer in the last part of the file, or None."""
    with open(path, 'rb') as f:
        f.seek(0, 2); n = f.tell(); f.seek(max(0, n - 400000)); lines = f.read().decode('utf-8', 'replace').splitlines()
    calls, t, answered = {}, None, 0   # calls sent together run one after the other: a call's clock starts at the last answer
    for l in lines[1:] if n > 400000 else lines:
        try: d = json.loads(l)
        except ValueError: continue
        if not isinstance(d, dict): continue
        if d.get('timestamp'): t = datetime.fromisoformat(d['timestamp'].replace('Z', '+00:00')).timestamp()
        m = d.get('message'); c = m.get('content') if isinstance(m, dict) else None
        if isinstance(c, str) and m.get('role') == 'user': calls.clear()   # resumed with a new message: the old call is gone
        if isinstance(m, dict) and m.get('role') == 'assistant' and m.get('stop_reason') == 'end_turn': calls.clear()   # it gave its report: nothing is open
        for x in c if isinstance(c, list) else []:
            if not isinstance(x, dict): continue
            if x.get('type') == 'tool_use':
                # some lines carry no time (a copy of the one before): the last time seen, else the file's
                i = x.get('input') or {}; calls[x['id']] = calls.get(x['id']) or (t or os.stat(path).st_mtime, x['name'] + ' ' + str(i.get('description') or i.get('command') or '')[:110].replace('\n', ' '))
            elif x.get('type') == 'tool_result': calls.pop(x['tool_use_id'], None); answered = t or answered
            elif x.get('type') == 'text' and m.get('role') == 'user': calls.clear()
    if not calls: return None
    first = min(calls.values()); return max(first[0], answered), first[1]

def idle(d, minutes, rest=''):
    """Agents that have written nothing for MIN minutes and have no valid row in the rest file."""
    now, until, out = time.time(), {}, []
    if rest and os.path.exists(rest):
        for l in open(rest):
            c = l.rstrip('\n').split('\t')
            if len(c) > 1 and c[0][:1] == 'a': until[c[0]] = float(c[1])
    for f in sorted(os.listdir(d)):
        p = os.path.join(d, f)
        if not (f.startswith('a') and f.endswith('.output')) or not os.path.exists(p) or until.get(f[:-7], 0) > now: continue
        q = (now - os.stat(p).st_mtime) / 60
        if minutes <= q < 12 * 60: out.append('IDLE %s %d min' % (f[:-7], q))
    return out

def scan(d, minutes, skip=()):
    out = []
    for f in sorted(os.listdir(d)):
        p = os.path.join(d, f)
        if not (f.startswith('a') and f.endswith('.output')) or f[:-7] in skip or not os.path.exists(p): continue
        if time.time() - os.stat(p).st_mtime > 12 * 3600: continue
        c = open_call(p)
        if c and time.time() - c[0] > minutes * 60: out.append('STUCK %s %d min: %s' % (f[:-7], (time.time() - c[0]) / 60, c[1]))
    return out

def selftest():
    base = os.path.join(os.path.abspath(os.environ.get('MPK_TEST_DIR') or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'target', 'mpk-test')), 'agents-stale-%d' % os.getpid()); os.makedirs(base, exist_ok=True)
    ts = lambda ago: datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat().replace('+00:00', 'Z')
    use = lambda i, ago: {'timestamp': ts(ago), 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': i, 'name': 'Bash', 'input': {'command': 'x'}}]}}
    res = lambda i, ago=1: {'timestamp': ts(ago), 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': i}]}}
    new = {'timestamp': ts(1), 'message': {'role': 'user', 'content': 'go on'}}
    bare = use('1', 0); del bare['timestamp']
    cases = {'ainturn': [use('1', 1500), use('2', 1499), res('1')], 'acopy': [use('1', 3600), res('1'), {'timestamp': ts(1), 'type': 'x'}], 'anotime': [use('0', 3700), res('0', 3650), dict(new, timestamp=ts(3600)), bare],
             'aopenold': [use('1', 3600)], 'aopennew': [use('1', 60)], 'aanswered': [use('1', 3600), res('1')], 'aresumed': [use('1', 3600), new],
             'aended': [use('1', 3600), {'timestamp': ts(1), 'message': {'role': 'assistant', 'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'done'}]}}]}
    for k, v in cases.items(): open(os.path.join(base, k + '.output'), 'w').write('\n'.join(json.dumps(x) for x in v))
    got = [x.split()[1] for x in scan(base, 12)]
    r = os.path.join(base, 'rest.tsv'); old = time.time() - 2400
    for k in ('aended', 'aanswered', 'aresumed'): os.utime(os.path.join(base, k + '.output'), (old, old))
    open(r, 'w').write('aanswered\t%d\tclosed\naresumed\t%d\trest is over\n' % (time.time() + 999, time.time() - 5))
    i = [x.split()[1] for x in idle(base, 30, r)]; ok = got == ['anotime', 'aopenold'] and i == ['aended', 'aresumed']
    print('selftest', 'ok' if ok else 'FAIL %s %s' % (got, i)); return 0 if ok else 1

def main(a):
    if '--selftest' in a: return selftest()
    o, dirs, i = {'--min': 12.0, '--idle': 30.0, '--rest': ''}, [], 0
    while i < len(a):
        if a[i] in o and i + 1 < len(a): o[a[i]] = a[i + 1]; i += 1
        elif a[i] in ('--wait', '--json'): o[a[i]] = True
        elif a[i].startswith('-'): print(__doc__); return 0 if a[i] in ('-h', '--help') else 2
        else: dirs.append(a[i])
        i += 1
    if len(dirs) != 1: print(__doc__); return 2
    if not os.path.isdir(dirs[0]): print('agents-stale: no directory ' + dirs[0], file=sys.stderr); return 3
    while True:
        s = scan(dirs[0], float(o['--min'])) + idle(dirs[0], float(o['--idle']), o['--rest'])
        if s or not o.get('--wait'): break
        time.sleep(60)
    if o.get('--json'): print(json.dumps({'format': 'mpk.agents-stale', 'version': 1, 'verdict': 'STALE' if s else 'CLEAN', 'agents': s}))
    else: print('\n'.join(s) or 'no agent stuck')
    return 1 if s else 0


if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
