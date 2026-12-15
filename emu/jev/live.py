#!/usr/bin/env python3
"""Jev plays N. Sanity Beach live, with the game running freely at console speed.

The emulator is never stepped or stopped by the player: it runs in real time ("realtime" debug command), and the
player only reads memory and sets the pad while it runs, like a person holding a controller. The machine stops
only for a rewind (loading a checkpoint) or when someone debugs it in PSone Studio.

Loop, every ~33 ms of wall time:
  - due pad changes of the current move are applied (moves are timelines of button changes, in fields)
  - reflex: a few bytes of RAM (Crash's and the enemies' positions) go to brain.reflex(); it may start a move now
  - when Jev's answer for the last request arrives: full RAM -> crash_memory.read_state, brain.decide() picks the
    next move, and the next Jev request goes out with the current picture
Decision logic is in brain.py and reloads when it changes; deaths and stuck states rewind to a checkpoint.

usage: live.py [--minutes 600]      headless; published to the bus for PSone Studio
"""
import argparse
import concurrent.futures as cf
import importlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'tests', 'crash_memory'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'observatory'))
import obs  # noqa: E402
import core  # noqa: E402
import brain  # noqa: E402
import crash_memory as cm  # noqa: E402
from crash_memory import read_state  # noqa: E402
from dbg_emu import DebugEmu  # noqa: E402
from jev import Jev  # noqa: E402
from brain import AHEAD, CLOSE, SIDE, nearby  # noqa: E402,F401  (score.py imports these from here)

TICK = 2 * core.FIELD_S
_brain_mtime = [os.path.getmtime(brain.__file__)]


def reload_brain(bus):
    m = os.path.getmtime(brain.__file__)
    if m != _brain_mtime[0]:
        _brain_mtime[0] = m
        try:
            importlib.reload(brain)
            bus.emit('note', 'decision logic reloaded (brain.py changed); no restart')
        except Exception as e:
            bus.emit('note', f'brain.py did not load ({e}); keeping the previous logic')


def publish(d, name, frame):
    w, h, rgb = frame
    p = os.path.join(d, name)
    with open(p + '.tmp', 'wb') as f:
        f.write(b'P6\n%d %d\n255\n' % (w, h) + rgb)
    os.replace(p + '.tmp', p)


class Pad:
    """the move being played: a timeline of button changes in fields, applied by wall-clock time"""

    def __init__(self, emu):
        self.emu, self.plan, self.held = emu, [], None

    def start(self, act, fields=None):
        seq = core.ACTIONS[act]
        t0 = time.time()
        self.plan = [(t0 + off * core.FIELD_S, b) for off, b in seq]
        end = fields if fields is not None else core.ACT_FIELDS
        self.until = t0 + max(end, seq[-1][0] + 1) * core.FIELD_S
        self.tick()

    def busy(self):
        return time.time() < getattr(self, 'until', 0)

    def tick(self):
        now = time.time()
        while self.plan and self.plan[0][0] <= now:
            _, b = self.plan.pop(0)
            if b != self.held:
                self.emu.pad(b)
                self.held = b
        # a finished move never leaves a direction held: back to plain forward
        if not self.plan and not self.busy() and self.held not in ('up', None):
            self.emu.pad('up')
            self.held = 'up'


class Reflex:
    """a few bytes of RAM per tick: Crash's and the enemies' positions, for brain.reflex()"""

    def __init__(self, emu):
        self.emu, self.enemies, self.cooldown = emu, [], 0.0
        self.ptr_addr = cm._addr('player_ptr')
        self.o_pos = int(cm.FIELDS['obj_pos_x']['where']['object'], 16)
        self.o_ground = int(cm.FIELDS['on_ground']['where']['player'], 16)
        self.ground_mask = int(cm.FIELDS['on_ground']['mask'], 16)

    def refresh(self, ram):
        ek = cm.FIELDS['enemy_kind']['values']
        self.enemies = [o['addr'] for o in cm.objects(ram) if o['name'] in ek]

    def _pos(self, addr):
        b = self.emu.mem(addr + self.o_pos, 12)
        return [int.from_bytes(b[i:i + 4], 'little', signed=True) for i in (0, 4, 8)]

    def check(self, hazards):
        if time.time() < self.cooldown:
            return None
        p = int.from_bytes(self.emu.mem(self.ptr_addr, 4), 'little')
        if not 0x80000000 <= p < 0x80200000:
            return None
        crash = dict(zip('xyz', self._pos(p)))
        crash['on_ground'] = bool(int.from_bytes(self.emu.mem(p + self.o_ground, 4), 'little') & self.ground_mask)
        act = brain.reflex(crash, [dict(zip('xyz', self._pos(e))) for e in self.enemies], hazards)
        if act:
            self.cooldown = time.time() + brain.REFLEX_COOLDOWN * core.FIELD_S
        return act


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--minutes', type=float, default=600)
    a = ap.parse_args()
    import host
    h = host.running()
    if not h:
        host.main()
        h = host.running()
    bus = obs.Session.existing(h['session'])
    logdir = os.path.join(HERE, 'data', 'play', time.strftime('%Y%m%d-%H%M%S'))
    os.makedirs(os.path.join(logdir, 'frames'), exist_ok=True)
    log = open(os.path.join(logdir, 'decisions.jsonl'), 'w')
    jev = Jev(live=True, log_path=os.path.join(logdir, 'requests.jsonl'), save_image_mb=0)
    emu = DebugEmu.attach(bus.dir)
    for s in emu.req(cmd='snapshot_list')['snapshots']:
        if s['id'] != h['snapshot']:
            emu.drop(s['id'])
    pool = cf.ThreadPoolExecutor(1)
    pad, reflex = Pad(emu), Reflex(emu)

    def resume():
        """after a load the machine is stopped at the snapshot: run it again at console speed"""
        emu.req(cmd='realtime', on='true')
        emu.req(cmd='continue')
        pad.held = None
        pad.plan = []

    emu.load(h['snapshot'])
    resume()
    bus.emit('note', f'run starts from the level-start snapshot (field {h["field"]}), game running in real time')

    hazards = brain.load_hazards()
    history, checkpoints = [], []
    last_ground_z, was_dying, box = None, False, None
    recent_z, n, fut, sent = [], 0, None, None
    spawn_z, best = None, 0
    t_end = time.time() + a.minutes * 60
    try:
        while time.time() < t_end:
            t_tick = time.time()
            pad.tick()
            # a goal crate: steer onto it with feedback every tick (brain.drive), until it's broken or reached
            if not pad.busy() and getattr(brain, '_goal', None):
                p = int.from_bytes(emu.mem(reflex.ptr_addr, 4), 'little')
                if 0x80000000 <= p < 0x80200000:
                    crash = dict(zip('xyz', reflex._pos(p)))
                    crash['on_ground'] = bool(int.from_bytes(emu.mem(p + reflex.o_ground, 4), 'little')
                                              & reflex.ground_mask)
                    d = brain.drive(crash)
                    if d:
                        b, f = d
                        emu.pad(b)
                        pad.held, pad.plan = b, []
                        pad.until = time.time() + f * core.FIELD_S
            if not pad.busy():
                act = reflex.check(hazards)
                if act:
                    bus.emit('decision', f'Field {emu.field}: reflex: {act}', field=emu.field, buttons_held={act: 1})
                    pad.start(act, brain.REFLEX_FIELDS)
            if fut is None or fut.done():
                answers = {}
                if fut is not None:
                    try:
                        answers, _ = fut.result()
                    except Exception as e:
                        bus.emit('note', f'Jev request failed ({str(e)[:160]}); deciding from RAM only', field=emu.field)
                ram = emu.full_ram()
                reflex.refresh(ram)
                st = read_state(ram)
                emu.field = emu.req(cmd='hello')['field']
                c = st.get('crash', {})
                reload_brain(bus)
                ctx = {'emu': emu, 'bus': bus, 'checkpoints': checkpoints, 'hazards': hazards, 'history': history,
                       'last_ground_z': last_ground_z, 'level_start': h['snapshot']}
                # death: rewind to the checkpoint before it, keeping the progress
                if c.get('life') == 'dying' and not was_dying:
                    cause = 'enemy' if c.get('killed_by') else 'pit'
                    if cause == 'enemy' and last_ground_z is not None:
                        brain.learn_hazard(hazards, last_ground_z, cause)
                    brain.handle_anomaly(f'died ({cause})' + (' in a pit' if cause == 'pit' else ''), ctx)
                    resume()
                    fut, was_dying = None, False
                    continue
                was_dying = c.get('life') == 'dying'
                if st.get('mode') != 'gameplay' or c.get('life') != 'alive':
                    fut = None
                    time.sleep(TICK)
                    continue
                if spawn_z is None:
                    spawn_z = c['z']
                best = max(best, spawn_z - c['z'])
                box = core.crash_box(answers, box)
                if answers and not pad.busy():
                    recent_z.append(c['z'])
                    stalled = len(recent_z) >= 4 and max(recent_z[-4:]) - min(recent_z[-4:]) < 40000
                    act, why = brain.decide(answers, st, hazards, stalled)
                    if hasattr(brain, 'should_plan') and brain.should_plan(st):
                        try:
                            act, why = brain.plan(emu, st, bus)
                        except Exception as e:
                            bus.emit('note', f'planning failed ({str(e)[:120]}); playing {act}', field=emu.field)
                        emu.req(cmd='realtime', on='true')
                        emu.req(cmd='continue')
                        pad.held, pad.plan = None, []
                        checkpoints[:] = [cp for cp in checkpoints if cp[0] in
                                          {s['id'] for s in emu.req(cmd='snapshot_list')['snapshots']}]
                    if stalled:
                        recent_z.clear()
                    pad.start(act)
                    history.append({'state': st, 'action': act})
                    del history[:-30]
                    log.write(json.dumps({'n': n, 'field': emu.field, 'state': st, 'answers': answers, 'action': act,
                                          'why': why}) + '\n')
                    log.flush()
                    nouls = {k: round(core.noul(answers, k), 2) for k in core.HAZARDS}
                    bus.emit('jev', f'Field {emu.field}: {why} -> {act}', field=emu.field, chosen=act,
                             scores={act: 1.0}, answers={k: {'noul': p} for k, p in nouls.items()},
                             requests=jev.requests, ram_crates_ahead=[f'{o["kind"]} {o["ahead"]}' for o in nearby(st, 'crates')][:3],
                             ram_enemies_ahead=[f'{o["kind"]} {o["ahead"]}' for o in nearby(st, 'enemies')][:3])
                    bus.emit('game_state', f'z {c["z"]}, lives {st.get("lives")}, deaths {st.get("deaths")}, '
                                           f'crates {st.get("crates_broken")}, wumpa {st.get("wumpa")}, furthest {best}',
                             state=st, field=emu.field)
                    n += 1
                if c['on_ground']:
                    last_ground_z = c['z']
                    if n % brain.CHECKPOINT_EVERY == 0 and (not checkpoints or checkpoints[-1][1] != emu.field):
                        checkpoints.append((emu.save(f'checkpoint f{emu.field}'), emu.field))
                        while len(checkpoints) > brain.KEEP_CHECKPOINTS:
                            emu.drop(checkpoints.pop(0)[0])
                what = brain.anomaly(history)
                if what:
                    brain.handle_anomaly(what, ctx)
                    resume()
                    recent_z.clear()
                    fut = None
                    continue
                # next Jev request, with the picture as it is now
                frame = emu.frame()
                crop = core.ahead_crop(frame, box)
                publish(bus.dir, 'jev_now.ppm', frame)
                publish(bus.dir, 'jev_ahead.ppm', crop)
                fut = pool.submit(jev.request, brain.jev_state(st, history), core.QUESTIONS,
                                  {'slot-now': frame, 'slot-ahead': crop})
            time.sleep(max(0.0, TICK - (time.time() - t_tick)))
        bus.emit('result', f'{n} decisions, {jev.requests} Jev requests, furthest {best}', ok=True)
    finally:
        pool.shutdown(wait=False)
        try:                              # leave the game paused with nothing held
            emu.pad('none')
            emu.req(cmd='realtime', on='false')
            emu.req(cmd='pause')
        except Exception:
            pass
        emu.close()


if __name__ == '__main__':
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))   # pkill runs the cleanup: pad released, game paused
    main()
