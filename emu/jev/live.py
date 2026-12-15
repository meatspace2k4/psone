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
Decision logic is in brain.py, loaded once at start (never reloaded mid-run). A death is logged and the game's own
respawn carries on (no rewind). A stuck state (brain's STUCK: same spot two decisions in a row) or an anomaly ends
the run: the game is paused and nothing is retried.

usage: live.py [--minutes 600]      headless; published to the bus for PSone Studio
"""
import argparse
import concurrent.futures as cf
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
import mechanics  # noqa: E402
import terrain  # noqa: E402
import crash_memory as cm  # noqa: E402
from crash_memory import read_state  # noqa: E402
from dbg_emu import DebugEmu  # noqa: E402
from jev import Jev  # noqa: E402
from brain import AHEAD, CLOSE, SIDE, nearby  # noqa: E402,F401  (score.py imports these from here)

TICK = 2 * core.FIELD_S
# Measured (level start, up held): the crab knocks Crash back at 137k (x and z) and he dies; the spin has to be out
# before that. 3 fields of closing (~9.2k each) cover the controller's pass and the pad read.
SPIN_REACH = 165000          # enemy this close across the ground (x and z): spin now, and again while it stays close
SPIN_FIELDS = 12             # a spin, then free to spin again
# Jev's control, pressed the moment the answer arrives. Every request carries the screen, Crash's motion, all that is
# coming up (with fields counted from when the answer takes effect) and the deaths recorded near here before, with
# the control chosen before each: an outcome changes the next state Jev is given, and with it its next choice.
CONTROL = {
    'type': 'choice',
    'instructions': 'Which button should Crash press now, given `now.coming_up`, `now.deaths_near_here_before` and '
                    'the pictures?',
    'criteria': {
        'run': 'Keep running: nothing in `now.coming_up` needs a jump or a spin at this moment.',
        'jump': 'Jump: the next thing he reaches is a pit or a step up; the jump is pressed at its take-off spot.',
        'spin': 'Spin: the next thing he reaches is an enemy or a crate in the way; the spin is pressed when it '
                'comes within reach.',
    },
}
JUDGMENTS = {
    'gap': {'type': 'noul', 'instructions': 'Is there a gap, pit or step up in the path in front of Crash, in `now.ahead` '
                                            'and `now.ground_ahead`?',
            'criteria': {'true': 'The ground in front of Crash breaks off into a hole or water, or rises in a ledge '
                                 'or step he would have to jump onto.',
                         'false': 'The ground in front of Crash continues flat or gently sloped.'}},
    'crab': {'type': 'noul', 'instructions': 'Is there a crab on the path in front of Crash in `now.ahead`?',
             'criteria': {'true': 'A crab (a small red-orange creature with claws) is on the path ahead of Crash.',
                          'false': 'The path ahead of Crash has no crab on it.'}},
    'crate': {'type': 'noul', 'instructions': 'Is there a wooden crate on the path in front of Crash in `now.ahead`?',
              'criteria': {'true': 'A wooden crate sits on the path ahead of Crash, where he would run into it.',
                           'false': 'No wooden crate is on the path ahead of Crash.'}},
}
STEP_SIDE_Q = {
    'type': 'choice',
    'instructions': 'Where is the ledge in front of Crash lowest: straight ahead of him, to his left or to his right? '
                    'Use `now.ground_ahead`, `now.ground_ahead_left`, `now.ground_ahead_right` and the pictures.',
    'criteria': {
        'straight_ahead': 'The ground straight ahead of Crash (`now.ground_ahead`) rises least, or no side is lower.',
        'left': 'The ground ahead on his left (`now.ground_ahead_left`) rises less than straight ahead.',
        'right': 'The ground ahead on his right (`now.ground_ahead_right`) rises less than straight ahead.',
    },
}
SIDE_DX = 160000             # the left/right lines Jev is shown: this far across in x (left = -x, route.DIRS)
STEP_CLEAR = 220000          # measured: a held jump from standing rises 241k (stair foot, snapshot 2); 20k margin
STEP_LOOK = (40000, 130000)  # a ledge this far ahead on Crash's own line is jumped from where he stands
JUMP_HOLD_FIELDS = 40        # measured: the held jump onto a stair lands at field 38
STUCK_FIELDS = 12            # on the ground, up held, z unchanged this long: blocked
SEEN_FIELDS = 120            # a yes from Jev counts for this long (its picture's field to now)
DIRECTIONS = {'forward': ['up'], 'forward_left': ['up', 'left'], 'forward_right': ['up', 'right'],
              'left': ['left'], 'right': ['right'], 'back': ['down'], 'no_direction': []}
BUTTONS = {'no_button': None, 'jump': 'cross', 'spin': 'square'}
DIRECTION_Q = {
    'type': 'choice',
    'instructions': 'Which way should Crash be steered on the d-pad now?',
    'criteria': {
        'forward': 'Up on the d-pad: run straight along the path, away from the camera.',
        'forward_left': 'Up and left: run forward while moving toward the left side of the picture.',
        'forward_right': 'Up and right: run forward while moving toward the right side of the picture.',
        'left': 'Left only: move toward the left side of the picture without going forward.',
        'right': 'Right only: move toward the right side of the picture without going forward.',
        'back': 'Down: move back toward the camera.',
        'no_direction': 'Let go of the d-pad: Crash stops moving.',
    },
}
BUTTON_Q = {
    'type': 'choice',
    'instructions': 'Which action button should Crash hold now?',
    'criteria': {
        'no_button': 'No action button.',
        'jump': 'The jump button (X). Pressing it on the ground starts a jump; holding it makes the jump higher '
                'and longer; releasing it cuts the jump short.',
        'spin': 'The spin button (square): Crash spins, breaking crates and knocking away enemies he touches.',
    },
}
CONTROLS_FOR_JEV = ('Your answer is pressed on the controller `now.answer_lands_after_fields` fields (1/60 s each) '
                    'after the pictures and numbers were taken, and held until your next answer. Distances are in '
                    'game units; Crash runs about 9200 per field and a held jump rises about 240000 and carries him '
                    'about 480000 forward.')
DEATHS_PATH = os.path.join(HERE, 'data', 'deaths.json')
RUN_PER_FIELD = 9216         # measured: 18432 per frame, the game moves Crash every 2 fields
LOOK_AHEAD = 1500000
JUMP_APEX = 241000           # measured: held jump rises this far
NO_PROGRESS_S = 20           # seconds alive without 100k of progress before the run stops (no more requests)
SEND_EVERY = 4               # fields between Jev requests
IN_FLIGHT = 4                # Jev requests outstanding at once
REFRESH_FIELDS = 30          # fields between full RAM reads (object list, lives, deaths)
LEARNED_PATH =os.path.join(HERE, 'data', 'learned.json')
LEARN_STEP = 30000           # how far one death moves a take-off or a spin reach
GUARD = 400000               # stretch before a missed take-off window kept free of other moves
SPIN_LATE = 15               # a spin this many fields before an enemy death counts as too early
O_DYING, O_STATE = 0x1b0, 0x120   # crash_ram.json: dying (0xffff = alive), death_state (0x22 enemy, 0x4029 fall)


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
        self.emu, self.enemies, self.crates, self.cooldown = emu, [], [], 0.0
        self.ptr_addr = cm._addr('player_ptr')
        self.o_pos = int(cm.FIELDS['obj_pos_x']['where']['object'], 16)
        self.o_ground = int(cm.FIELDS['on_ground']['where']['player'], 16)
        self.ground_mask = int(cm.FIELDS['on_ground']['mask'], 16)

    def refresh(self, ram):
        ek = cm.FIELDS['enemy_kind']['values']
        objs = cm.objects(ram)
        self.enemies = [o['addr'] for o in objs if o['name'] in ek]
        self.crates = [o['addr'] for o in objs if o['name'] == 'BoxsC']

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

    hazards = []                          # pits and steps come from the route (terrain), not from deaths
    import route
    path, items = route.build()           # before the game starts: it takes seconds
    jumps = [hz for hz in items if hz.get('takeoff') is not None]
    # everything in z, the direction the level runs (forward = decreasing z): the distance along the path line
    # jumps where the line moves sideways, and Crash's own speed is read in z
    for hz in items:
        hz['z_edge'] = path.at(hz['s'])[1]
        if hz.get('takeoff') is not None:
            hz['zwin'] = (path.at(hz['window'][0])[1], path.at(hz['window'][1])[1])   # (start, end), start > end
    bus.emit('note', f'route: {len(items)} hazards, {len(jumps)} with a take-off window, '
                     f'{len(items) - len(jumps)} without (' + ', '.join(str(hz['i']) for hz in items
                                                                   if hz.get('takeoff') is None) + ')')
    emu.load(h['snapshot'])
    resume()
    bus.emit('note', f'run starts from the level-start snapshot (field {h["field"]}), game running in real time')
    # The controller: its own thread and debugger connection, every field, never waiting on Jev, RAM reads or
    # decisions. It owns the pad while a route jump or a spin is in progress (ctl['until']); the decision loop
    # leaves the pad alone until then.
    import threading
    emu2 = DebugEmu.attach(bus.dir)
    ctl = {'until': 0.0, 'stop': False, 'jump_armed': set(), 'spin_armed': False}

    def hold(buttons, fields, release='up'):
        t_end_ = time.time() + fields * core.FIELD_S
        ctl['until'] = t_end_ + 2 * core.FIELD_S
        emu2.pad(buttons)
        ctl['release'] = (t_end_, release)

    # Deaths, kept across runs in data/deaths.json and shown to Jev when Crash is near the same place again:
    # where, what killed him, and the last control Jev chose before it with how many fields before the death.
    try:
        deaths = json.load(open(DEATHS_PATH))
    except (OSError, ValueError):
        deaths = []

    trace, passed, attempts = [], set(), deaths     # deaths and passes share one record of attempts

    def controller():
        """every field: read Crash and the objects around him from RAM (positions, speeds), record deaths, and press
        the control Jev chose the moment it arrives"""
        prev, dying = {}, False
        while not ctl['stop']:
            t0 = time.time()
            try:
                rel = ctl.get('release')
                if rel and t0 >= rel[0]:
                    emu2.pad(rel[1])
                    ctl['release'] = None
                field = emu2.req(cmd='hello')['field']
                ctl['field'] = field
                fpp = ctl.setdefault('fpp', [])          # fields between this pass and the previous one
                if 'last_pass' in ctl:
                    fpp.append(field - ctl['last_pass'])
                ctl['last_pass'] = field
                if len(fpp) >= 200:
                    bus.emit('note', f'controller: {len(fpp)} passes, fields per pass mean '
                                     f'{sum(fpp) / len(fpp):.2f}, max {max(fpp)}')
                    fpp.clear()
                p = int.from_bytes(emu2.mem(reflex.ptr_addr, 4), 'little')
                if 0x80000000 <= p < 0x80200000:
                    x, y, z = struct_pos(emu2, p)
                    on_ground = bool(int.from_bytes(emu2.mem(p + reflex.o_ground, 4), 'little') & reflex.ground_mask)
                    pr = ctl.get('pressed') or ''
                    ctl['ground_with_x'] = ctl.get('ground_with_x', 0) + 1 if (on_ground and 'cross' in pr) else 0
                    now_dying = int.from_bytes(emu2.mem(p + O_DYING, 2), 'little') != 0xffff
                    if now_dying and not dying and ctl.get('snap'):
                        cause = 'enemy' if int.from_bytes(emu2.mem(p + O_STATE, 4), 'little') == 0x22 else 'pit'
                        lc = ctl.get('last_control') or {}
                        d = {'z': z, 's': ctl['snap']['s'], 'cause': cause, 'last_control': lc.get('control'),
                             'fields_before_death': field - lc['field'] if lc else None,
                             'trace': trace[-40:]}
                        deaths.append(d)
                        brain._save(DEATHS_PATH, deaths)
                        trace.clear()
                    # what was held where, this attempt: [z, buttons] whenever the buttons change
                    if not now_dying and (not trace or trace[-1][1] != (ctl.get('pressed') or 'none')):
                        trace.append([z, ctl.get('pressed') or 'none'])
                    # passing a pit or step alive: record the attempt as one that worked
                    for hz in items:
                        if not now_dying and hz['i'] not in passed and z < hz['z_edge'] - 150000 < z + 400000:
                            passed.add(hz['i'])
                            attempts.append({'z': hz['z_edge'], 'cause': None, 'trace': [
                                t for t in trace if hz['z_edge'] - 200000 < t[0] < hz['z_edge'] + 700000]})
                            brain._save(DEATHS_PATH, deaths)
                    dying = now_dying
                    if not dying:
                        act_on(field, x, y, z, on_ground, t0)
                        # speeds per field: position change divided by the fields since the last reading (one pass
                        # of this loop takes several fields)
                        df = max(1, field - prev.get('field', field - 1))
                        prev['field'] = field
                        objs = []
                        for kind, addrs in (('enemy', reflex.enemies), ('crate', reflex.crates)):
                            for e in list(addrs):
                                ex, ey, ez = struct_pos(emu2, e)
                                pe = prev.get(e)
                                objs.append({'kind': kind, 'x': ex, 'y': ey, 'z': ez,
                                             'vx': (ex - pe[0]) // df if pe else 0,
                                             'vz': (ez - pe[2]) // df if pe else 0})
                                prev[e] = (ex, ey, ez)
                        s_here = path.project(x, z)
                        pc = prev.get('crash')
                        if pc:
                            pc = (x - (x - pc[0]) // df, y - (y - pc[1]) // df, z - (z - pc[2]) // df)
                        prev['crash'] = (x, y, z)
                        ctl['snap'] = {'field': field, 'x': x, 'y': y, 'z': z, 'on_ground': on_ground,
                                       'vx': x - pc[0] if pc else 0, 'vy': y - pc[1] if pc else 0,
                                       'vz': z - pc[2] if pc else 0, 's': s_here, 'objects': objs,
                                       'coming_up': ctl.get('snap', {}).get('coming_up', [])}
            except Exception as e:
                bus.emit('note', f'controller: {str(e)[:160]}')
            time.sleep(max(0.0, core.FIELD_S - (time.time() - t0)))

    # The decision table. Jev judges the picture; code acts on those judgments at the spot measured from RAM.
    #   Jev saw a gap or step ahead (yes within SEEN_FIELDS) + Crash on the ground inside that pit's or step's
    #       take-off window (level data)                                          -> jump, held for the planned time
    #   Jev saw a crab in the path (yes within SEEN_FIELDS) + a crab within SPIN_REACH (RAM)      -> spin
    #   Jev saw a crate in the way (yes within SEEN_FIELDS) + a crate at his height within reach  -> spin
    #   otherwise                                                                                 -> run forward
    act_state = {'done': set(), 'last_z': None}

    def seen(key, field):
        return field - ctl.get('seen_' + key, -10 ** 9) <= SEEN_FIELDS

    def act_on(field, x, y, z, on_ground, t0):
        st_ = act_state
        if st_['last_z'] is not None and z > st_['last_z'] + 300000:
            st_['done'].clear()                       # respawned behind: every take-off ahead is armed again
        st_['last_z'] = z
        if t0 < ctl['until']:
            return                                    # a jump or spin in progress
        for hz in items:
            if hz.get('zwin') is None or hz['i'] in st_['done']:
                continue
            z0, z1 = hz['zwin']
            if hz['kind'] == 'step':
                # a step can be jumped from anywhere short of its edge (rise < the 241k jump apex): against the wall
                # Crash runs in place, and a window that had closed there left him stuck (item 5, z 25957632)
                z1 = min(z1, hz['z_edge'])
            if z < z1 - 50000:
                st_['done'].add(hz['i'])
                continue
            if z > z0 + RUN_PER_FIELD:
                break                                 # not there yet
            if on_ground and seen('gap', field):
                st_['done'].add(hz['i'])
                fields = 2 * (hz['frames'] if hz['hold'] == 99 else hz['hold'])
                hold('up+cross', fields)
                ctl['pressed'] = 'up+cross'
                ctl['last_control'] = {'control': 'jump', 'field': field}
                bus.emit('decision', f'jump: Jev saw a {hz["kind"]} ahead, at the take-off spot',
                         buttons_held={'up+cross': fields})
                return
            break
        # A ledge just ahead on the line Crash actually runs (level data at his own x), low enough for a jump from
        # where he stands, and Jev saw a step: jump. The route's windows are along the path centre line, which he
        # does not follow (stairs: 85k there, 199k under him).
        if on_ground and seen('gap', field):
            for d in range(STEP_LOOK[0], STEP_LOOK[1] + 1, 10000):
                tops = [t for t, k in T.surfaces(x, z - d) if k == 'ground']
                if tops and min(tops) - y > 45000:
                    if min(tops) - y <= STEP_CLEAR:
                        hold('up+cross', JUMP_HOLD_FIELDS)
                        ctl['pressed'] = 'up+cross'
                        ctl['last_control'] = {'control': 'jump', 'field': field}
                        bus.emit('decision', f'jump: Jev saw a step ahead, ledge {min(tops) - y} above his feet '
                                             f'{d} ahead', buttons_held={'up+cross': JUMP_HOLD_FIELDS})
                        return
                    break
        # Blocked (on the ground, z unchanged): move to the side Jev judged the ledge lowest on, then on.
        if on_ground and st_.get('still_z') is not None and abs(z - st_['still_z']) < 1000:
            st_['still'] = st_.get('still', 0) + 1
        else:
            st_['still'], st_['still_z'] = 0, z
        side = ctl.get('side')
        if st_['still'] >= STUCK_FIELDS and side and field - side[1] <= SEEN_FIELDS and side[0] in ('left', 'right'):
            st_['still'] = 0
            hold(side[0], 16)
            ctl['pressed'] = side[0]
            ctl['last_control'] = {'control': side[0], 'field': field}
            bus.emit('decision', f'move {side[0]}: blocked, Jev judged the ledge lowest on the {side[0]}',
                     buttons_held={side[0]: 16})
            return
        # no on-ground test for a spin: running down the beach slope Crash is off the ground 2 fields in 3 (measured),
        # and a spin works in the air
        for o in ctl.get('snap', {}).get('objects', []):
            d = ((o['x'] - x) ** 2 + (o['z'] - z) ** 2) ** 0.5
            if d >= SPIN_REACH or z - o['z'] < -60000:
                continue
            if (o['kind'] == 'enemy' and seen('crab', field)) or \
                    (o['kind'] == 'crate' and abs(o['y'] - y) < 60000 and seen('crate', field)):
                hold('up+square', 4)
                ctl['until'] = time.time() + SPIN_FIELDS * core.FIELD_S
                ctl['pressed'] = 'up+square'
                ctl['last_control'] = {'control': 'spin', 'field': field}
                bus.emit('decision', f'spin: Jev saw a {"crab" if o["kind"] == "enemy" else "crate"} ahead, '
                                     f'{d:.0f} away', buttons_held={'spin': 1})
                return
        if ctl.get('pressed') != 'up':
            emu2.pad('up')
            ctl['pressed'] = 'up'

    def struct_pos(e2, addr):
        b = e2.mem(addr + reflex.o_pos, 12)
        return [int.from_bytes(b[i:i + 4], 'little', signed=True) for i in (0, 4, 8)]

    T = terrain.get()                     # before the controller starts: act_on reads it
    threading.Thread(target=controller, daemon=True).start()

    def side_ground(snap, dx):
        """the level's ground on a line SIDE_DX to one side of Crash, every 100k ahead, vs his feet"""
        x, y, z = snap['x'] + dx, snap['y'], snap['z']
        out = []
        for d in range(0, 500001, 100000):
            g = [t for t, k in T.surfaces(x, z - d) if k == 'ground']
            out.append({'ahead': d, 'ground_height_vs_crash_feet': (min(g) - y) if g else None})
        return out

    def jev_state(snap, latency):
        """raw observations only: the pictures, Crash's motion, the ground ahead from the level data, the objects
        around him from RAM, how late its answers land, and what killed Crash near here before. No advice."""
        x, y, z = snap['x'], snap['y'], snap['z']
        ground = []
        for d in range(0, LOOK_AHEAD + 1, 100000):
            surf = T.surfaces(x, z - d)
            g = [t for t, k in surf if k == 'ground']
            ground.append({'ahead': d, 'ground_height_vs_crash_feet': (g[0] - y) if g else None,
                           'pit_floor_only': bool(surf) and not g})
        objs = [{'kind': 'crab' if o['kind'] == 'enemy' else 'crate', 'ahead': z - o['z'], 'to_the_right': o['x'] - x,
                 'above_crash_feet': o['y'] - y, 'moving_right_per_field': o['vx'],
                 'moving_toward_crash_per_field': o['vz']}
                for o in snap['objects'] if -150000 < z - o['z'] < LOOK_AHEAD and abs(o['x'] - x) < 600000]
        # earlier attempts at the stretch just ahead: the buttons held at each point (distance ahead of Crash now)
        # and how it ended there
        here = [d for d in attempts if -100000 < z - d['z'] < LOOK_AHEAD][-6:]
        return {'game': core.STATE_GAME, 'how_the_game_works': mechanics.RULES_FOR_JEV,
                'controls': CONTROLS_FOR_JEV,
                'now': {'frame': 'slot-now', 'ahead': 'slot-ahead',
                        'crash': {'on_ground': snap['on_ground'], 'speed_forward_per_field': -snap['vz'],
                                  'speed_right_per_field': snap['vx'], 'rising_per_field': snap['vy']},
                        'buttons_held_now': ctl.get('pressed') or 'none',
                        'answer_lands_after_fields': latency,
                        'ground_ahead': ground,
                        'objects': sorted(objs, key=lambda o: o['ahead']),
                        'earlier_attempts_ahead': [
                            {'outcome': ('got past' if not d['cause'] else
                                         'fell in a pit' if d['cause'] == 'pit' else 'killed by a crab'),
                             'where_ahead_of_crash_now': z - d['z'],
                             'buttons_held': [{'from_ahead_of_crash_now': z - t[0], 'buttons': t[1]}
                                              for t in d.get('trace', [])
                                              if -200000 < z - t[0] < LOOK_AHEAD]}
                            for d in here]}}

    # Requests go out every SEND_EVERY fields with several in flight (Jev answers in ~100 ms); the newest answer
    # wins and its button is pressed at once. Object addresses (a full RAM read) refresh every REFRESH_FIELDS.
    pool = cf.ThreadPoolExecutor(IN_FLIGHT)
    n, best, spawn_z, box, latency, was_dying = 0, 0, None, None, 6, False
    pending, newest_sent_used, last_send, last_refresh = [], -1, -999, -999
    s_hist, t_hist = [], time.time()
    t_end = time.time() + a.minutes * 60
    try:
        while time.time() < t_end:
            t_tick = time.time()
            snap = ctl.get('snap')
            # answers that came back: use the newest one only
            for item in [p for p in pending if p[1].done()]:
                pending.remove(item)
                sent_at, f = item
                try:
                    answers, _ = f.result()
                except Exception as e:
                    bus.emit('note', f'Jev request failed ({str(e)[:160]})')
                    continue
                if sent_at <= newest_sent_used or not snap:
                    continue
                newest_sent_used = sent_at
                latency = max(1, snap['field'] - sent_at)
                box = core.crash_box(answers, box)
                # Jev's judgments: a yes (>= core.YES) is remembered with the field its picture was taken
                said = {}
                for key in ('gap', 'crab', 'crate'):
                    p_ = core.noul(answers, key)
                    said[key] = round(p_, 2)
                    if p_ >= core.YES:
                        ctl['seen_' + key] = sent_at
                sd = (answers.get('step_side') or {}).get('choice')
                if sd:
                    ctl['side'] = (sd, sent_at)
                ch = ', '.join(f'{k} {v:.2f}' for k, v in said.items()) + f', step_side {sd}'
                bus.emit('jev', f'Jev: {ch}', field=snap['field'], answers={k: {'noul': v} for k, v in said.items()})
                log.write(json.dumps({'n': n, 'sent_at': sent_at, 'latency': latency, 'answers': answers}) + '\n')
                log.flush()
                n += 1
            if not snap:
                time.sleep(TICK)
                continue
            if snap['field'] - last_refresh >= REFRESH_FIELDS:
                last_refresh = snap['field']
                ram = emu.full_ram()              # one 2 MB read: each one holds the emulator for its reply
                st = read_state(ram)
                reflex.refresh(ram)
                c = st.get('crash', {})
                if c.get('life') == 'dying' and not was_dying:
                    bus.emit('fail', f'died ({"enemy" if c.get("killed_by") else "pit"}), z {c.get("z")}')
                was_dying = c.get('life') == 'dying'
                alive = st.get('mode') == 'gameplay' and c.get('life') == 'alive'
                ctl['alive'] = alive
                if alive:
                    if spawn_z is None:
                        spawn_z = c['z']
                    best = max(best, spawn_z - c['z'])
                    bus.emit('game_state', f'z {c["z"]}, lives {st.get("lives")}, deaths {st.get("deaths")}, '
                                           f'crates {st.get("crates_broken")}, furthest {best}',
                             state=st, field=snap['field'])
                    # no progress for NO_PROGRESS_S seconds while alive: stop, nothing more is sent to Jev
                    s_hist.append((time.time(), snap['z']))
                    s_hist[:] = [h for h in s_hist if time.time() - h[0] <= NO_PROGRESS_S]
                    if time.time() - t_hist > NO_PROGRESS_S and \
                            max(h[1] for h in s_hist) - min(h[1] for h in s_hist) < 100000:
                        bus.emit('fail', f'no progress in {NO_PROGRESS_S} s at z {c["z"]}: run stopped')
                        break
                else:
                    t_hist = time.time()
            if ctl.get('alive') and snap['field'] - last_send >= SEND_EVERY and len(pending) < IN_FLIGHT:
                last_send = snap['field']
                frame = emu.frame()
                crop = core.ahead_crop(frame, box)
                publish(bus.dir, 'jev_now.ppm', frame)
                publish(bus.dir, 'jev_ahead.ppm', crop)
                pending.append((snap['field'], pool.submit(
                    # ground_ahead: the level file's ground in front of Crash (pit_floor_only = a pit). The pits on
                    # this beach are dark bands Jev can't tell from shadow in the picture alone (gap 0.47 at the
                    # first pit's edge from the picture; 0.81 with this added)
                    jev.request, {'game': core.STATE_GAME, 'how_the_game_works': mechanics.RULES_FOR_JEV,
                                  'now': {'frame': 'slot-now', 'ahead': 'slot-ahead',
                                          'ground_ahead': jev_state(snap, latency)['now']['ground_ahead'],
                                          'ground_ahead_left': side_ground(snap, -SIDE_DX),
                                          'ground_ahead_right': side_ground(snap, SIDE_DX)}},
                    # crash_visible: core.crash_box() keeps Jev's box only with this yes; without it the ahead
                    # crop fell back to the middle of the screen, Crash's own body, and never showed the ground ahead
                    dict(JUDGMENTS, crash_box=core.QUESTIONS['crash_box'],
                         crash_visible=core.QUESTIONS['crash_visible'], step_side=STEP_SIDE_Q),
                    {'slot-now': frame, 'slot-ahead': crop})))
            time.sleep(max(0.0, core.FIELD_S - (time.time() - t_tick)))
        bus.emit('result', f'{n} controls from Jev, {jev.requests} Jev requests, furthest {best}', ok=True)
    finally:
        ctl['stop'] = True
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
