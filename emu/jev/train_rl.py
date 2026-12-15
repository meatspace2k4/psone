#!/usr/bin/env python3
"""Train Crash's moves on N. Sanity Beach by reinforcement learning, headless at full emulator speed.

State: Crash's spot (x, y, z in 120000-unit cells) and whether he's on the ground (from RAM).
Moves: every move in MOVES (run, spins, jumps with every timing, leaps left/right with every steering amount).
Reward: mechanics.reward (crates broken, crates passed unbroken, fruit, lives, forward progress, death).
Update: Q(s,a) += ALPHA * (r + GAMMA * max_a' Q(s',a') - Q(s,a)), epsilon-greedy exploration.
Episodes: play until death or MAX_STEPS; a death rewinds to the last checkpoint (saved every CHECKPOINT_EVERY
steps on the ground), so practice concentrates where Crash fails. Progress goes to the observatory bus.
The table is data/q_rl.json; live.py can play it greedily.

usage: train_rl.py [--minutes 60]
"""
import argparse
import json
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'tests', 'crash_memory'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'observatory'))
import obs  # noqa: E402
import core  # noqa: E402
import brain  # noqa: E402  (defines all the moves in core.ACTIONS)
import mechanics  # noqa: E402
from crash_memory import read_state  # noqa: E402
from dbg_emu import Crashed, DebugEmu  # noqa: E402

Q_PATH = os.path.join(HERE, 'data', 'q_rl.json')
MOVES = (['run', 'run_spin', 'jump', 'long_jump', 'jump_up', 'back_off'] +
         [f'wait{w}_jump' for w in (4, 8, 14, 20)] + [f'run{r}_jump' for r in (3, 6, 10, 14)] +
         [f'leap_{s}_{n}' for s in ('left', 'right') for n in (2, 4, 6, 9, 12)] +
         [f'aim_{s}_{n}' for s in ('left', 'right') for n in (3, 6, 10)])
core.ACTIONS.setdefault('back_off', [(0, 'down')])
ALPHA, GAMMA = 0.3, 0.9
EPS_START, EPS_END, EPS_DECAY = 0.4, 0.08, 0.9995
STEP_FIELDS = 14
MAX_STEPS = 400
CHECKPOINT_EVERY = 6


def state_key(st):
    c = st.get('crash') or {}
    if st.get('mode') != 'gameplay' or not c:
        return None
    return f'{c["x"] // brain.CELL},{c["y"] // brain.CELL},{c["z"] // brain.CELL},{int(bool(c.get("on_ground")))}'


def play(emu, act):
    seq = core.ACTIONS[act]
    for i, (off, b) in enumerate(seq):
        end = seq[i + 1][0] if i + 1 < len(seq) else max(STEP_FIELDS, off + 1)
        emu.pad(b)
        if end > off:
            emu.step(end - off)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--minutes', type=float, default=60)
    a = ap.parse_args()
    import host
    h = host.running()
    if not h:
        host.main()
        h = host.running()
    bus = obs.Session.existing(h['session'])
    try:
        Q = json.load(open(Q_PATH))
    except (OSError, ValueError):
        Q = {}
    emu = DebugEmu.attach(bus.dir)
    for s in emu.req(cmd='snapshot_list')['snapshots']:
        if s['id'] != h['snapshot']:
            emu.drop(s['id'])
    emu.req(cmd='realtime', on='false')
    emu.load(h['snapshot'])
    emu.req(cmd='realtime', on='false')
    spawn_z = None
    eps, steps, episodes, best, crates_best = EPS_START, 0, 0, 0, 0
    checkpoints = [h['snapshot']]
    st = read_state(emu.full_ram())
    t_end, t_report = time.time() + a.minutes * 60, 0
    bus.emit('note', f'RL training started: {len(MOVES)} moves, headless at full speed')
    try:
        while time.time() < t_end:
            s = state_key(st)
            if s is None or st['crash'].get('life') != 'alive':
                emu.pad('none')
                emu.step(10)
                st = read_state(emu.full_ram())
                continue
            if spawn_z is None:
                spawn_z = st['crash']['z']
            q = Q.setdefault(s, {})
            act = random.choice(MOVES) if random.random() < eps else max(MOVES, key=lambda m: q.get(m, 0.0))
            try:
                play(emu, act)
                st2 = read_state(emu.full_ram())
            except Crashed:
                st2 = {'mode': 'crashed'}
            r = mechanics.reward(st, st2)
            dead = (st2.get('crash') or {}).get('life') == 'dying' or st2.get('deaths', 0) > st.get('deaths', 0) \
                or st2.get('mode') == 'crashed'
            s2 = state_key(st2)
            nxt = 0.0 if dead or s2 is None else max(Q.get(s2, {}).get(m, 0.0) for m in MOVES)
            q[act] = q.get(act, 0.0) + ALPHA * (r + GAMMA * nxt - q.get(act, 0.0))
            steps += 1
            eps = max(EPS_END, eps * EPS_DECAY)
            if dead:                                 # only a death restarts: being stuck is learned from, not reset
                episodes += 1
                # practise from a checkpoint a few saves back: the latest can be right at the pit edge, too late
                emu.load(checkpoints[max(0, len(checkpoints) - 3)])
                emu.req(cmd='realtime', on='false')
                st = read_state(emu.full_ram())
                continue
            st = st2
            c = st['crash']
            best = max(best, spawn_z - c['z'])
            crates_best = max(crates_best, st.get('crates_broken', 0))
            if c.get('on_ground') and steps % CHECKPOINT_EVERY == 0 and spawn_z - c['z'] >= best - 100000:
                checkpoints.append(emu.save(f'rl checkpoint z{c["z"]}'))
                while len(checkpoints) > 20:
                    sid = checkpoints.pop(1)       # keep the level start, drop the oldest after it
                    emu.drop(sid)
            if time.time() - t_report > 5:
                t_report = time.time()
                json.dump(Q, open(Q_PATH + '.tmp', 'w'))
                os.replace(Q_PATH + '.tmp', Q_PATH)
                bus.emit('fps', f'RL: {steps} steps, {episodes} episodes, furthest {best}, crates {crates_best}, '
                                f'explore {eps:.2f}, states {len(Q)}', field=emu.field, fps=best / 1e6)
                print(f'steps {steps} episodes {episodes} furthest {best} crates {crates_best} eps {eps:.2f} '
                      f'states {len(Q)}', flush=True)
    finally:
        json.dump(Q, open(Q_PATH + '.tmp', 'w'))
        os.replace(Q_PATH + '.tmp', Q_PATH)
        try:
            emu.pad('none')
            emu.req(cmd='pause')
        except Exception:
            pass
        emu.close()


if __name__ == '__main__':
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    main()
