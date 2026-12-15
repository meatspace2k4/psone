"""The teacher: label every decision point by forking every move and scoring the branches from RAM.

    python3 emu/jev/teacher.py [--ply 2] [--max-fields 15000]

At each decision point (every COMMIT fields):
  ply 1: fork every move in moves.MOVES; each child plays it for HORIZON fields, snapshots, then holds
         no buttons for TAIL fields (a move that ends falling into a pit dies inside the tail);
  ply 2: for the TOP_K best living first moves, fork <first move for COMMIT fields, then each move for
         HORIZON fields, then the tail>. A first move's score is its best continuation's.
The best first move is the label. The parent replays its first COMMIT fields (checked against the
branch's RAM hash: the emulator is deterministic) and goes on.

Branch score (crash_memory.read_state only): progress (spawn-relative -dz: start z - z at the horizon)
+ CRATE_W per crate broken + WUMPA_W per wumpa - STALL_PEN if |dz| < STALL over the horizon, and
- DEATH_PEN if Crash died (life == dying, deaths rose or lives fell) anywhere in the branch.

Writes one line per decision point to emu/jev/data/decisions.jsonl (state, best move, every branch's
score and facts), the decision-point picture to emu/jev/data/frames/<run>_<field>.png, and one line per
run to emu/jev/data/runs.jsonl. Raw RAM dumps and pictures from the emulator are deleted once read.
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), 'observatory'))
from PIL import Image  # noqa: E402

import obs  # noqa: E402
from emu_ctl import Emulator  # noqa: E402
from moves import MOVES, ORDER, held_at, merge, prefix, then  # noqa: E402
from state import read_state, ram_hash  # noqa: E402

SCRATCH = '/private/tmp/claude-501/s/591495283247/scratchpad/jev'
DATA = os.path.join(HERE, 'data')
BOOT = [(3400, 'start'), (3410, 'none'), (3800, 'cross'), (3810, 'none')]
GAMEPLAY_FROM = 4500
LEVEL1 = 9

HORIZON, TAIL, COMMIT = 60, 40, 30
TOP_K = 3
DEATH_PEN = 10 ** 8
STALL, STALL_PEN = 30000, 200000   # running covers ~550000 units in HORIZON fields
CRATE_W, WUMPA_W = 50000, 10000
SECTION = 1000000                  # checkpoint events every SECTION units of forward progress


def facts(s0, sh, se, spawn_z):
    """What one branch did. s0 at the decision point, sh at the end of its moves, se after the tail."""
    finished = (s0.get('level_id') == LEVEL1 and any(s.get('level_id') != LEVEL1 for s in (sh, se))
                and se.get('deaths', s0['deaths']) == s0['deaths'])
    died = not finished and any(
        s.get('life') == 'dying' or s.get('deaths', 0) > s0['deaths'] or s.get('lives', 99) < s0['lives']
        or s.get('mode') not in ('gameplay', 'paused') for s in (sh, se))
    dz = s0['z'] - sh['z'] if 'z' in sh else 0
    crates = max(0, sh.get('crates_broken', 0) - s0['crates_broken'])
    wumpa = sh.get('wumpa', 0) - s0['wumpa']
    if wumpa < 0:          # 100 wumpa roll over into a life
        wumpa += 100
    stalled = abs(dz) < STALL
    score = (spawn_z - sh['z'] if 'z' in sh else 0) + CRATE_W * crates + WUMPA_W * wumpa
    score -= STALL_PEN if stalled else 0
    score -= DEATH_PEN if died else 0
    if finished:
        score = DEATH_PEN
    return dict(score=score, dz=dz, died=died, finished=finished, broke_crate=crates > 0, crates=crates,
                wumpa=wumpa, stalled=stalled, life_end=se.get('life'), mode_end=se.get('mode'))


def branch(emu, s0, spawn_z, jobs):
    """jobs {id: (spec, moves_fields)}: fork each, join, return {id: (facts, snaps)}"""
    for id, (spec, n) in jobs.items():
        extra = [f'{COMMIT}:snap'] if n == HORIZON else []  # first-ply branches: the state the parent replays to
        emu.fork(id, n + TAIL, merge(prefix(spec, n), *extra, f'{n}:snap', f'{n}:none'))
    res = emu.join()
    out = {}
    for id, b in res.items():
        if b.status != 0:
            raise RuntimeError(f'branch {id} exited with status {b.status}')
        n = jobs[id][1]
        out[id] = (facts(s0, read_state(b.snaps[n][1]), read_state(b.ram), spawn_z), b.snaps)
    return out


def save_png(frame, path):
    w, h, rgb = frame
    Image.frombytes('RGB', (w, h), rgb).save(path, optimize=True)


def publish_frame(sess, frame):
    w, h, rgb = frame
    p = os.path.join(sess.dir, 'frame.ppm')
    with open(p + '.tmp', 'wb') as f:
        f.write(b'P6\n%d %d\n255\n' % (w, h) + rgb)
    os.replace(p + '.tmp', p)


def boot(emu):
    emu.play(GAMEPLAY_FROM - emu.field, '0:none,' + ','.join(f'{f - emu.field}:{b}' for f, b in BOOT))
    s = read_state(emu.dump())
    if s.get('mode') != 'gameplay' or s.get('level_id') != LEVEL1:
        raise RuntimeError(f'not in level 1 gameplay at field {emu.field}: {s}')
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--ply', type=int, default=2, choices=(1, 2))
    ap.add_argument('--max-fields', type=int, default=15000, help='gameplay fields before stopping')
    ap.add_argument('--stall', type=int, default=40, help='stop after this many decisions without new ground')
    ap.add_argument('--out', default=os.path.join(SCRATCH, 'teacher'))
    ap.add_argument('--psx', default=os.path.join(SCRATCH, 'psx_jev'))
    ap.add_argument('--data', default=os.path.join(HERE, 'data'), help='dataset directory')
    args = ap.parse_args()
    global DATA
    DATA = args.data
    os.makedirs(os.path.join(DATA, 'frames'), exist_ok=True)
    sess = obs.Session('teacher', f'Fork teacher labels N. Sanity Beach (ply {args.ply})')
    run = sess.id
    emu = Emulator(args.out, psx=args.psx)
    sess.set_child(emu.p.pid)
    s0 = boot(emu)
    spawn_z = s0['z']
    best_z, stall, decisions, result, prev_z = s0['z'], 0, 0, None, s0['z']
    sess.emit('checkpoint', f'In N. Sanity Beach at field {emu.field}', name='gameplay', ok=True, field=emu.field)
    t0 = time.time()
    try:
        while emu.field - GAMEPLAY_FROM < args.max_fields:
            frame = emu.frame()
            publish_frame(sess, frame)
            png = os.path.join(DATA, 'frames', f'{run}_{emu.field}.png')
            save_png(frame, png)
            sess.emit('game_state', f'Field {emu.field}: lives {s0["lives"]}, deaths {s0["deaths"]}, '
                      f'crates {s0["crates_broken"]}, wumpa {s0["wumpa"]}, forward {spawn_z - s0["z"]}',
                      field=emu.field, state=s0, forward=spawn_z - s0['z'], furthest=spawn_z - best_z)
            ply1 = branch(emu, s0, spawn_z, {m: (MOVES[m], HORIZON) for m in ORDER})
            scores = {m: ply1[m][0]['score'] for m in ORDER}
            ply2 = {}
            if args.ply == 2:
                living = [m for m in sorted(ORDER, key=lambda m: -scores[m]) if not ply1[m][0]['died']][:TOP_K]
                jobs = {f'{a}__{b}': (then(MOVES[a], COMMIT, MOVES[b]), COMMIT + HORIZON) for a in living for b in ORDER}
                if jobs:
                    res2 = branch(emu, s0, spawn_z, jobs)
                    for a in living:
                        ply2[a] = {b: res2[f'{a}__{b}'][0] for b in ORDER}
                        scores[a] = max(f['score'] for f in ply2[a].values())
            best = max(ORDER, key=lambda m: (scores[m], -ORDER.index(m)))
            decisions += 1
            lo, hi = min(scores.values()), max(scores.values())
            norm = {m: round((scores[m] - lo) / (hi - lo), 3) if hi > lo else 1.0 for m in ORDER}
            f1 = ply1[best][0]
            rec = dict(run=run, field=emu.field, frame=os.path.relpath(png, DATA), state=s0,
                       recent_dz=prev_z - s0['z'], spawn_z=spawn_z, best=best, scores=scores,
                       ply1={m: ply1[m][0] for m in ORDER},
                       ply2={a: {b: dict(score=f['score'], died=f['died'], stalled=f['stalled'],
                                         broke_crate=f['broke_crate'], dz=f['dz']) for b, f in row.items()}
                             for a, row in ply2.items()},
                       params=dict(horizon=HORIZON, tail=TAIL, commit=COMMIT, ply=args.ply, top_k=TOP_K))
            with open(os.path.join(DATA, 'decisions.jsonl'), 'a') as f:
                f.write(json.dumps(rec) + '\n')
            died = [m for m in ORDER if ply1[m][0]['died']]
            text = (f'Field {emu.field}: teacher picks {best}' + (f'; {", ".join(died)} die' if died else '') +
                    (f'; {best} breaks a crate' if f1['broke_crate'] else ''))
            sess.emit('teacher', text, field=emu.field, chosen=best, scores=norm, raw_scores=scores,
                      died={m: ply1[m][0]['died'] for m in ORDER}, stalled={m: ply1[m][0]['stalled'] for m in ORDER},
                      broke_crate={m: ply1[m][0]['broke_crate'] for m in ORDER})
            sess.emit('decision', text, field=emu.field, chosen=best, buttons_held=held_at(MOVES[best], COMMIT - 1))
            print(text, flush=True)
            if ply1[best][0]['finished']:
                result = 'finished'
                break
            emu.play(COMMIT, prefix(MOVES[best], COMMIT))
            ram = emu.dump()
            if ram_hash(ram) != ram_hash(ply1[best][1][COMMIT][1]):
                raise RuntimeError(f'replay of {best} diverged from its branch at field {emu.field}')
            prev_z, s1 = s0['z'], read_state(ram)
            if s1.get('level_id') != LEVEL1 and s1.get('deaths') == s0['deaths']:
                result = 'finished'
                s0 = s1
                break
            s0 = s1
            if s0.get('lives', 1) == 0 and s0.get('life') == 'dying':
                result = 'game over'
                break
            if 'z' in s0 and s0['z'] < best_z - 20000:
                if (spawn_z - s0['z']) // SECTION > (spawn_z - best_z) // SECTION:
                    sec = (spawn_z - s0['z']) // SECTION
                    sess.emit('checkpoint', f'Section {sec} reached (forward {spawn_z - s0["z"]})',
                              name=f'section {sec}', ok=True, field=emu.field)
                best_z, stall = s0['z'], 0
            else:
                stall += 1
                if stall >= args.stall:
                    result = f'stalled: no new ground in {stall} decisions'
                    break
        else:
            result = f'field limit ({args.max_fields} gameplay fields)'
    finally:
        summary = dict(run=run, kind='teacher', ply=args.ply, result=result, field=emu.field, decisions=decisions,
                       furthest_z=best_z, furthest_forward=spawn_z - best_z, spawn_z=spawn_z,
                       deaths=s0.get('deaths'), lives=s0.get('lives'), crates_broken=s0.get('crates_broken'),
                       wumpa=s0.get('wumpa'), last_z=s0.get('z'), minutes=round((time.time() - t0) / 60, 1))
        with open(os.path.join(DATA, 'runs.jsonl'), 'a') as f:
            f.write(json.dumps(summary) + '\n')
        sess.emit('result', f'Teacher {result}: furthest z {best_z} (forward {spawn_z - best_z}), deaths '
                  f'{s0.get("deaths")}, crates {s0.get("crates_broken")}', **summary)
        emu.close()
        print(json.dumps(summary, indent=1))


if __name__ == '__main__':
    main()
