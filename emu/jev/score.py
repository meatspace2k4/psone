#!/usr/bin/env python3
"""Score Jev's answers from a live playthrough against RAM ground truth.

Labels per decision, from RAM only:
  crate_ahead / enemy_ahead: a crate / enemy object within the look-ahead window in front of Crash (live.nearby)
  pit_ahead: Crash's later path in this playthrough crosses a pit (over_pit, or a fall death) within the window
  blocked_ahead: Crash held forward for the next 3 decisions without moving forward and without dying
Prints, per question: how often Jev says yes / no / unsure when the label is true and when it's false.

usage: score.py [data/play/<session>]   (default: the newest playthrough)
"""
import collections
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import core  # noqa: E402
from live import AHEAD, nearby  # noqa: E402


def main():
    d = sys.argv[1] if len(sys.argv) > 1 else max(glob.glob(os.path.join(HERE, 'data', 'play', '*')), key=os.path.getmtime)
    rows = [json.loads(l) for l in open(os.path.join(d, 'decisions.jsonl'))]
    pit_z = [r['state']['crash']['z'] for r in rows if r['state']['crash'].get('over_pit')]
    for i, r in enumerate(rows):
        c = r['state']['crash']
        nxt = rows[i + 1:i + 4]
        r['labels'] = {
            'crate_ahead': bool(nearby(r['state'], 'crates')),
            'enemy_ahead': bool(nearby(r['state'], 'enemies')),
            'pit_ahead': any(0 < c['z'] - z < AHEAD for z in pit_z),
            'blocked_ahead': bool(nxt) and all(n['action'] in ('run', 'jump') for n in nxt[:-1])
                             and abs(nxt[-1]['state']['crash']['z'] - c['z']) < 20000,
        }
    print(f'{d}: {len(rows)} decisions')
    for h in core.HAZARDS:
        t = collections.Counter()
        for r in rows:
            t[(r['labels'][h], core.band(core.noul(r['answers'], h)))] += 1
        pos, neg = sum(v for (l, _), v in t.items() if l), sum(v for (l, _), v in t.items() if not l)
        print(f'  {h:14s} true {pos:4d}: yes {t[(True, "yes")]:4d} unsure {t[(True, "unsure")]:4d} no {t[(True, "no")]:4d}'
              f'   |  false {neg:4d}: yes {t[(False, "yes")]:4d} unsure {t[(False, "unsure")]:4d} no {t[(False, "no")]:4d}')


if __name__ == '__main__':
    main()
