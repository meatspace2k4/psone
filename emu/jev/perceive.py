#!/usr/bin/env python3
"""Ask Jev about every collected frame: one bundled request per frame (Crash's box, whether he's visible, and
the hazard questions about the crop ahead of him). The crop uses the box from the previous frame, exactly as
play.py does live. Answers go to data/dataset/answers.jsonl, keyed by row index; rows already answered are
skipped, so it can be rerun.

usage: perceive.py [--data data/dataset]
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import core  # noqa: E402
from jev import Jev  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default=os.path.join(HERE, 'data', 'dataset'))
    a = ap.parse_args()
    rows = [json.loads(l) for l in open(os.path.join(a.data, 'rows.jsonl'))]
    ans_path = os.path.join(a.data, 'answers.jsonl')
    done = {}
    if os.path.exists(ans_path):
        for l in open(ans_path):
            j = json.loads(l)
            done[j['i']] = j
    jev = Jev(live=True, log_path=os.path.join(a.data, 'requests.jsonl'), save_image_mb=0)
    out = open(ans_path, 'a')
    box = None
    for r in rows:
        if r['i'] in done:
            box = done[r['i']].get('box', box)
            continue
        frame = core.load_png(os.path.join(a.data, 'frames', r['frame']))
        state = core.jev_state(r['state']['crash']['on_ground'])
        answers, _ = jev.request(state, core.QUESTIONS, {'slot-now': frame, 'slot-ahead': core.ahead_crop(frame, box)})
        box = core.crash_box(answers, box)
        out.write(json.dumps({'i': r['i'], 'answers': answers, 'box': box}) + '\n')
        out.flush()
        print(f'{r["i"]}: ' + ' '.join(f'{k[:-6]} {core.noul(answers, k):.2f}' for k in core.HAZARDS), flush=True)
    print(f'requests {jev.requests}, ~${jev.est_usd:.3f}')


if __name__ == '__main__':
    main()
