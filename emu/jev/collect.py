#!/usr/bin/env python3
"""Collect training data: play through N. Sanity Beach and, at every decision point, roll out every action
from a snapshot and record what it led to, from RAM. Labels come only from RAM (crash_memory.read_state).

Each row of data/dataset/rows.jsonl: decision index, field, RAM state, per-action outcome, labels for Jev's
questions, the frame (frames/<i>.png), and the action taken to advance (the best rollout, so the run covers
the level). Headless, one emulator under nice, no pacing.

usage: collect.py [--decisions 300] [--out data/dataset]
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'tests', 'crash_memory'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'observatory'))
import obs  # noqa: E402
import core  # noqa: E402
from crash_memory import read_state  # noqa: E402
from dbg_emu import Crashed, DebugEmu  # noqa: E402

PSX = os.path.join(HERE, '..', 'psx')
WORK = '/private/tmp/claude-501/s/591495283247/scratchpad/jevcollect'
BOOT = ['0 none', '3400 start', '3410 none', '3800 cross', '3810 none']


def rollout(emu, sid, act, s0):
    emu.load(sid)
    try:
        core.play_action(emu, act, core.HORIZON)
        s1 = read_state(emu.ram())
    except Crashed:
        s1 = {'mode': 'crashed'}
    return core.outcome(s0, s1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--decisions', type=int, default=300)
    ap.add_argument('--out', default=os.path.join(HERE, 'data', 'dataset'))
    a = ap.parse_args()
    frames_dir = os.path.join(a.out, 'frames')
    os.makedirs(frames_dir, exist_ok=True)
    os.makedirs(WORK, exist_ok=True)
    boot = os.path.join(WORK, 'boot.txt')
    with open(boot, 'w') as f:
        f.write('\n'.join(BOOT) + '\n')
    bus = obs.Session('collect', 'Jev training data: rollouts of every action at each decision point')
    emu = DebugEmu(bus.dir, os.path.join(WORK, 'run'), boot, PSX)
    rows = open(os.path.join(a.out, 'rows.jsonl'), 'a')
    try:
        emu.run_to(4500)
        while read_state(emu.ram()).get('crash', {}).get('life') != 'alive':
            emu.step(10)
        spawn_z = read_state(emu.ram())['crash']['z']
        for i in range(a.decisions):
            s0 = read_state(emu.ram())
            if s0.get('mode') != 'gameplay' or s0['crash']['life'] != 'alive':
                emu.pad('up')
                emu.step(10)
                continue
            frame = emu.frame()
            sid = emu.save(f'collect {i}')
            outs = {act: rollout(emu, sid, act, s0) for act in core.ACTIONS}
            best = max(outs, key=lambda k: core.value(outs[k]))
            lab = core.labels(outs)
            name = f'{i:05d}.png'
            core.save_png(frame, os.path.join(frames_dir, name))
            rows.write(json.dumps({'i': i, 'field': emu.field, 'state': s0, 'outcomes': outs, 'labels': lab,
                                   'advance': best, 'frame': name, 'progress': spawn_z - s0['crash']['z']}) + '\n')
            rows.flush()
            bus.emit('decision', f'#{i}: ' + ', '.join(f'{k} {"DIES" if o["died"] else round(core.value(o), 1)}'
                                                     for k, o in outs.items()) + f' -> advance with {best}',
                     field=emu.field, buttons_held={best: 1})
            bus.emit('jev', f'labels at #{i}: ' + ', '.join(k for k, v in lab.items() if v), chosen=best,
                     scores={k: max(0.0, min(1.0, (core.value(o) + 2) / 8)) for k, o in outs.items()},
                     answers={k: {'noul': 1.0 if v else 0.0} for k, v in lab.items()}, field=emu.field)
            emu.load(sid)
            emu.drop(sid)
            try:
                core.play_action(emu, best, core.ACT_FIELDS)
            except Crashed:
                bus.emit('fail', f'CPU crash while advancing at #{i}', field=emu.field)
                break
        bus.emit('result', f'collected {a.decisions} decision points', ok=True)
    finally:
        emu.close()


if __name__ == '__main__':
    main()
