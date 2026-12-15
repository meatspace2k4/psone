"""Decision logic for live.py: what Crash does, and how it learns. Reloaded by the running player whenever this
file changes; everything learned (scores, visit counts) survives the reload and is saved to data/ on every update.

How a decision is made (decide):
  1. In the air: keep running forward (nothing else steers a jump).
  2. The rules give a first suggestion from RAM and Jev: spin enemies in reach, jump known pits, jump on crates,
     follow fruit Jev sees, jump when Jev says the path is blocked, otherwise run.
  3. The learned score picks the move: every move at every spot (a 120000-unit cell of x, y, z) has the mean reward
     it earned there (mechanics.reward: crates, fruit, lives, forward progress, death), minus a penalty when
     Crash is still in the same spot afterwards and a bigger one when he repeated the move that just failed. Moves
     never tried at a spot score 0, so once the suggestion's score goes negative the untried moves are tried next.
     At a pit or a step the moves to try are jump timings, never sideways.
  4. Dead end: every move tried at a spot and none earned anything -> the move that led there is punished, the
     spot is forgotten, and play rewinds to a checkpoint (live.py calls anomaly / handle_anomaly).
"""
import json
import os

import core
import mechanics

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
Q_PATH = os.path.join(DATA, 'q.json')
HAZARDS_PATH = os.path.join(DATA, 'hazards.json')

# ---- tuning ----------------------------------------------------------------------------------------------------
AHEAD, SIDE, CLOSE = 700000, 260000, 260000   # look-ahead depth, half-width, enemy spin range (world units)
CELL = 120000                                 # spot size for learning
CHECKPOINT_EVERY, KEEP_CHECKPOINTS = 3, 12    # decisions between checkpoints (on the ground); how many kept
REFLEX_COOLDOWN, REFLEX_FIELDS = 24, 20       # fields after a reflex before the next; how long it's held
AIR_LIMIT = 10                                # decisions airborne without landing: stuck/glitched
STAY_PENALTY, REPEAT_PENALTY = -2.0, -3.0     # still in the same spot after a move; and it repeated a failed one
DEAD_END_PENALTY = -30.0                      # the move that led into a dead end
JUMP_COST = -2.0                              # every jump is punished unless what it gained outweighs this
PRIOR_BONUS = 1.0                            # the rules' suggestion starts this far ahead of untried moves
CRATE_REACH, CRATE_SIDE, CRATE_ALIGN = 260000, 180000, 50000  # jump on a lined-up crate from this close
BREAKABLE = {'wumpa', '? (bonus)', 'aku aku', '1-up', 'checkpoint'}   # kinds worth jumping at to break
OFF_PATH = 340000                            # this far off the path line: steer back

# ---- moves -----------------------------------------------------------------------------------------------------
core.ACTIONS.update({
    'run':       [(0, 'up')],
    'jump':      [(0, 'up+cross'), (6, 'up')],
    'long_jump': [(0, 'up+cross')],
    'jump_up':   [(0, 'cross'), (10, 'none')],
    'run_spin':  [(0, 'up+square'), (8, 'up')],
    'spin':      [(0, 'up+square'), (6, 'up')],
})
for _w in (4, 8, 14, 20):            # stand still for w fields, then jump
    core.ACTIONS[f'wait{_w}_jump'] = [(0, 'none'), (_w, 'up+cross'), (_w + 14, 'up')]
for _r in (3, 6, 10, 14):            # run r fields, then jump
    core.ACTIONS[f'run{_r}_jump'] = [(0, 'up'), (_r, 'up+cross'), (_r + 14, 'up')]
for _n in range(1, 13):              # jump forward while steering for n fields: onto a step that's to the side
    core.ACTIONS[f'leap_left_{_n}'] = [(0, 'up+left+cross'), (_n, 'up+cross'), (16, 'up')]
    core.ACTIONS[f'leap_right_{_n}'] = [(0, 'up+right+cross'), (_n, 'up+cross'), (16, 'up')]
for _n in range(1, 13):              # steer for n fields while running, then straight
    core.ACTIONS[f'aim_left_{_n}'] = [(0, 'up+left'), (_n, 'up')]
    core.ACTIONS[f'aim_right_{_n}'] = [(0, 'up+right'), (_n, 'up')]
# what can be learned at a spot: when and how to jump, never sideways (pits and steps can't be walked around)
LEARN_MOVES = ['run', 'jump', 'long_jump', 'jump_up', 'wait4_jump', 'wait8_jump', 'wait14_jump', 'wait20_jump',
               'run3_jump', 'run6_jump', 'run10_jump', 'run14_jump', 'run_spin']

# ---- Jev: questions beyond core.QUESTIONS, and the game's rules as text -----------------------------------------
core.QUESTIONS.update({
    'fruit_visible': {'type': 'noul', 'instructions': 'Is there a wumpa fruit (a small red-orange round fruit) in `now.frame`?',
                      'criteria': {'true': 'At least one small red-orange round fruit is on screen.',
                                   'false': 'No small red-orange round fruit is on screen.'}},
    'fruit_box': {'type': 'box', 'instructions': 'Where is the wumpa fruit (small red-orange round fruit) nearest to Crash in `now.frame`?'},
    'next_step_box': {'type': 'box', 'instructions': 'Crash (the orange character in blue jeans) needs to climb or '
                      'jump onto the next higher ground to keep going along the path. Where is that next step, '
                      'ledge, crate or platform in `now.frame`? Do not mark the ground he is standing on.'},
})

# ---- learned state: survives a reload of this file -------------------------------------------------------------
if 'Q' not in globals():
    try:
        Q = json.load(open(Q_PATH))           # str(spot) -> move -> [total reward, tries]
    except (OSError, ValueError):
        Q = {}
_last = globals().get('_last', {})            # the previous decision: spot, move, state, and the move before it
_visits = globals().get('_visits', {})        # decisions per spot in a row
_path = globals().get('_path', {})            # the path line: smoothed x where Crash moved forward


def _save(path, obj):
    os.makedirs(DATA, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def spot(c):
    return str((c['x'] // CELL, c['y'] // CELL, c['z'] // CELL))


def mean(cell):
    return cell[0] / cell[1] if cell and cell[1] else 0.0


# ---- what is around Crash (RAM) --------------------------------------------------------------------------------
def nearby(st, kind):
    """objects of a kind ahead of Crash (forward is -z), nearest first, with their offsets"""
    c = st['crash']
    out = []
    for o in st.get(kind, []):
        dz, dx = c['z'] - o['z'], o['x'] - c['x']
        if 0 < dz < AHEAD and abs(dx) < SIDE:
            out.append(dict(o, ahead=dz, side=dx))
    return sorted(out, key=lambda o: o['ahead'])


def target_crate(st):
    c = st['crash']
    best = None
    for o in st.get('crates', []):
        dz, dx = c['z'] - o['z'], o['x'] - c['x']
        if (o.get('entity_id'), o['x'], o['z']) in _unreachable:
            continue
        if o.get('kind') not in BREAKABLE:
            continue
        if 0 < dz < 900000 and abs(dx) < CRATE_SIDE and o['y'] - c['y'] < 200000:
            if best is None or dz < best['ahead']:
                best = dict(o, ahead=dz, side=dx)
    return best


# ---- hazards: places where Crash died, with the take-off distance to try next ------------------------------------
def load_hazards():
    try:
        return json.load(open(HAZARDS_PATH))
    except (OSError, ValueError):
        return []


def learn_hazard(hazards, edge_z, cause):
    """a death at edge_z: remember it. On a repeat: if Crash jumped and still fell in, he took off too early (he
    was still in the air over the pit) -> take off later; if he never jumped -> take off earlier."""
    for h in hazards:
        if abs(h['z'] - edge_z) < 250000 and h['cause'] == cause:
            h['deaths'] += 1
            if h.get('jumped'):
                h['lead'] = max(20000, h['lead'] - 40000)
            else:
                h['lead'] = min(400000, h['lead'] + 60000)
            h['jumped'] = False
            break
    else:
        hazards.append({'z': edge_z, 'cause': cause, 'lead': 120000, 'deaths': 1})
    _save(HAZARDS_PATH, hazards)


# ---- reflexes: every 2 fields, a few bytes of RAM --------------------------------------------------------------
def reflex(crash, enemies, hazards):
    """spin an enemy coming into reach; jump at a known pit's current take-off distance. Else None."""
    if not crash['on_ground']:
        return None
    for e in enemies:
        dz, dx = crash['z'] - e['z'], e['x'] - crash['x']
        if -60000 < dz < CLOSE and abs(dx) < SIDE:
            return 'spin'
    for h in hazards:
        d = crash['z'] - h['z']
        if h['cause'] == 'pit' and h['lead'] - 50000 < d < h['lead']:
            h['jumped'] = True               # so a death here next tells take-off too early from never jumping
            return 'long_jump'
    return None


# ---- learning ----------------------------------------------------------------------------------------------------
def learn_from_last(st, key):
    """score the previous decision now that its result is known"""
    if not _last:
        return
    r = mechanics.reward(_last['st'], st)
    if any(w in _last['act'] for w in ('jump', 'leap')):
        r += JUMP_COST                    # a jump has to earn its keep (a crate, height, a cleared gap)
    if key == _last['key']:
        r += STAY_PENALTY
        if _last.get('prev_act') == _last['act']:
            r += REPEAT_PENALTY
    cell = Q.setdefault(_last['key'], {}).setdefault(_last['act'], [0.0, 0])
    cell[0] += r
    cell[1] += 1
    _last['prev_act'] = _last['act']
    _save(Q_PATH, Q)


CRATE_HEIGHT = 97000          # crate y is its base; its top is this much higher (floor_y on a crate, measured)
JUMP_HEIGHT = 210000          # Crash's highest jump, measured
# a crate counts as a step when its top is above Crash's feet but within one jump
STEP_UP = (40000 - CRATE_HEIGHT, JUMP_HEIGHT - 20000 - CRATE_HEIGHT)


def step_crate(st):
    """the crate to use as the next step when blocked: within one jump's height, nearest across the ground"""
    c = st['crash']
    best = None
    for o in st.get('crates', []):
        dz, dx, dy = c['z'] - o['z'], o['x'] - c['x'], o['y'] - c['y']
        if (o.get('entity_id'), o['x'], o['z']) in _unreachable:
            continue                       # tried and couldn't get onto it from here: the way is elsewhere
        if STEP_UP[0] < dy < STEP_UP[1] and -100000 < dz < 700000 and abs(dx) < 700000:
            d = (dz * dz + dx * dx) ** 0.5
            if best is None or d < best['dist']:
                best = dict(o, ahead=dz, side=dx, up=dy, dist=d)
    return best


def q_tries(st, act):
    return Q.get(spot(st['crash']), {}).get(act, [0, 0])[1]


def leap_to(t):
    """a forward jump steered toward a crate at (side, ahead): steer for n fields of the jump"""
    if abs(t['side']) < 50000:
        return 'long_jump'
    n = min(12, max(1, int(round(12 * abs(t['side']) / max(t['ahead'] + abs(t['side']), 1)))))
    return f'leap_{"right" if t["side"] > 0 else "left"}_{n}'


def rules(answers, st, hazards, blocked_here=False):
    """the first suggestion, from RAM and Jev"""
    c = st['crash']
    if blocked_here:
        s = step_crate(st)
        if s and set_goal(s, 'step'):
            return 'run', f'blocked: {s["kind"]} crate {s["up"]} up, {s["side"]} to the side, {s["ahead"]} ahead ' \
                          f'(RAM): going onto it (steered every 2 fields)'
        # where Jev sees the next step, relative to Crash on screen: leap that way
        gb, cb = (answers.get('next_step_box') or {}).get('box'), (answers.get('crash_box') or {}).get('box')
        if gb and cb:
            off = (gb['left'] + gb['right']) / 2 - (cb['left'] + cb['right']) / 2
            n = min(12, int(abs(off) * 30))
            act = 'long_jump' if n == 0 else f'leap_{"right" if off > 0 else "left"}_{n}'
            if q_tries(st, act) < 2:
                return act, f'blocked: Jev sees the next step {off:+.2f} screen widths to the side: {act} onto it'
        s = step_crate(st)
        if s:
            act = leap_to(s)
            return act, f'blocked: {s["kind"]} crate {s["up"]} up, {s["side"]} to the side, {s["ahead"]} ahead ' \
                        f'(RAM) is the next step: {act} onto it'
    enemies = nearby(st, 'enemies')
    pit, blocked = core.noul(answers, 'pit_ahead'), core.noul(answers, 'blocked_ahead')
    if enemies and enemies[0]['ahead'] < CLOSE:
        return 'spin', f'{enemies[0]["kind"]} {enemies[0]["ahead"]} ahead (RAM): spin'
    for h in hazards:
        d = c['z'] - h['z']
        if h['cause'] == 'pit' and h['lead'] - 60000 < d < h['lead']:
            h['jumped'] = True
            return 'long_jump', f'pit Crash died in before, {d} ahead: jump now (take-off {h["lead"]})'
        if h['cause'] == 'pit' and h['lead'] <= d < h['lead'] + 300000:
            return 'run', f'pit Crash died in before, {d} ahead: not yet, jump at {h["lead"]}'
    if pit >= core.YES:
        return 'long_jump', f'pit ahead (Jev {pit:.2f}): long jump'
    t = target_crate(st)
    if t and set_goal(t, 'break'):
        return 'run', f'{t["kind"]} crate {t["ahead"]} ahead, {t["side"]} to the side (RAM): jumping on it ' \
                      f'(steered every 2 fields)'
    if t:
        if abs(t['side']) <= CRATE_ALIGN and t['ahead'] < CRATE_REACH:
            return 'jump', f'{t["kind"]} crate {t["ahead"]} ahead, lined up (RAM): jump on it'
        if abs(t['side']) > CRATE_ALIGN:
            n = min(12, max(1, int(round(10 * abs(t['side']) / max(t['ahead'], 1)))))
            act = f'aim_{"right" if t["side"] > 0 else "left"}_{n}'
            return act, f'{t["kind"]} crate {t["ahead"]} ahead, {t["side"]} to the side (RAM): {act}'
    if blocked >= core.YES:
        return 'jump', f'path blocked (Jev {blocked:.2f}): jump'
    return 'run', 'clear: run'                 # no jumping on a maybe: a jump started early lands in the pit


def decide(answers, st, hazards=(), stalled=False):
    c = st['crash']
    if not c['on_ground']:
        return 'run', 'in the air: keep going'
    key = spot(c)
    goal_alive(st)
    learn_from_last(st, key)
    _visits[key] = _visits.get(key, 0) + 1 if _last.get('key') == key else 1
    # the path line, from where Crash makes forward progress
    if _path.get('z') is not None and _path['z'] - c['z'] > 50000:
        _path['x'] = c['x'] if _path.get('x') is None else 0.8 * _path['x'] + 0.2 * c['x']
    _path['z'] = c['z']
    off = c['x'] - _path['x'] if _path.get('x') is not None else 0
    if abs(off) > OFF_PATH:
        _goal.clear()                      # off the path: drop any crate goal, get back on the line first
        prior, why = f'aim_{"left" if off > 0 else "right"}_{min(12, int(abs(off) / 60000))}', \
            f'{off:+.0f} off the path line (RAM): steer back'
    else:
        prior, why = rules(answers, st, hazards, blocked_here=stalled or _visits[key] >= 3)
    # learned choice at this spot
    q = Q.get(key, {})

    def score(a):
        return mean(q.get(a)) + (PRIOR_BONUS if a == prior else 0.0)
    moves = LEARN_MOVES + ([prior] if prior not in LEARN_MOVES else [])
    act = max(moves, key=score) if q else prior
    if prior.startswith('leap_') and q.get(prior, [0, 0])[1] < 3:
        act = prior                      # a step to jump onto: try it before blind timing variants
    history_here = ', '.join(f'{m} {mean(v):+.1f}x{v[1]}' for m, v in sorted(q.items(), key=lambda kv: -mean(kv[1])))
    stuck = f'STUCK here {_visits[key]} decisions in a row. ' if _visits[key] >= 2 else ''
    if act == prior:
        why = f'{stuck}{why}'
    else:
        why = f'{stuck}trying {act} (not yet tried here); the rules\' {prior} scored {mean(q.get(prior)):+.1f}'
    if q:
        why += f' | tried here: {history_here}'
    _last.update(key=key, act=act, st=st)
    return act, why


# ---- goals: steer onto a crate with feedback every tick (breaking it, or climbing on it) ------------------------
# decide() sets a goal crate; live.py calls drive() every 2 fields with Crash's position from RAM. drive() holds
# the d-pad toward the crate (forward = up = -z, right = +x) and presses jump when Crash is close enough to land on
# it. The goal ends when the crate is broken (gone from RAM), Crash stands on top of it, or it times out.
GOAL_JUMP_DIST = 170000       # jump when the crate is this close across the ground
GOAL_DEAD_ZONE = 60000       # no sideways/forward correction inside this
GOAL_TIMEOUT = 5.0            # seconds before giving up on a goal
_goal = globals().get('_goal', {})
_unreachable = globals().get('_unreachable', set())


def set_goal(o, why):
    import time
    key = (o.get('entity_id'), o['x'], o['z'])
    if key in _unreachable:
        return False
    if _goal.get('key') != key:
        _goal.clear()
        _goal.update(key=key, x=o['x'], y=o['y'], z=o['z'], t0=time.time(), why=why)
    return True


def goal_alive(st):
    """drop the goal when its crate is gone (broken) from RAM"""
    if _goal and not any((o.get('entity_id'), o['x'], o['z']) == _goal['key'] for o in st.get('crates', [])):
        _goal.clear()


def drive(crash):
    """(buttons, fields) toward the goal crate, or None when there's no goal"""
    import time
    if not _goal:
        return None
    if time.time() - _goal['t0'] > GOAL_TIMEOUT:
        _unreachable.add(_goal['key'])
        _goal.clear()
        return None
    dx, ahead = _goal['x'] - crash['x'], crash['z'] - _goal['z']
    if crash['on_ground'] and crash['y'] > _goal['y'] + 60000 and abs(dx) < 120000 and abs(ahead) < 120000:
        _goal.clear()                         # standing on it
        return None
    if ahead < -GOAL_DEAD_ZONE:               # it's behind Crash now: forget it, keep going forward
        _goal.clear()
        return None
    b = ['up']                                # always keep moving forward
    if dx > GOAL_DEAD_ZONE:
        b.append('right')
    elif dx < -GOAL_DEAD_ZONE:
        b.append('left')
    if crash['on_ground'] and (dx * dx + ahead * ahead) ** 0.5 < GOAL_JUMP_DIST:
        b.append('cross')
        return '+'.join(b), 16                # hold the jump (and the steering) for a full jump
    if not crash['on_ground']:
        b.append('cross')                      # keep the jump held while steering in the air
    return '+'.join(b), 4


# ---- planning by simulation when stuck --------------------------------------------------------------------------
PLAN_AFTER = 3               # decisions stuck in one spot before planning
PLAN_FIELDS = 50             # how long each candidate is simulated


def plan_candidates():
    c = ['long_jump', 'jump', 'jump_up'] + [f'leap_{s}_{n}' for s in ('left', 'right') for n in (2, 4, 6, 8, 10, 12)]
    for b in (8, 16, 24):                      # back up, then run and jump
        for s, n in (('', 0), ('left', 6), ('right', 6)):
            name = f'backup{b}_{s or "straight"}_leap'
            first = 'up+cross' if not s else f'up+{s}+cross'
            core.ACTIONS[name] = [(0, 'down'), (b, 'up'), (b + 6, first), (b + 6 + max(n, 1), 'up+cross'), (b + 26, 'up')]
            c.append(name)
    return c


def should_plan(st):
    c = st.get('crash') or {}
    return c.get('on_ground') and _visits.get(spot(c), 0) >= PLAN_AFTER


def plan(emu, st, bus):
    """try every candidate from a snapshot at full speed; keep the one that reaches new ground (RAM). The machine is
    left at the snapshot, running in real time again; returns (move, why) for live.py to play."""
    import crash_memory as cm
    c0 = st['crash']
    sid = emu.save('plan')
    emu.req(cmd='realtime', on='false')
    results = {}
    for act in plan_candidates():
        emu.load(sid)
        emu.req(cmd='realtime', on='false')
        seq = core.ACTIONS[act]
        for i, (off, b) in enumerate(seq):
            end = seq[i + 1][0] if i + 1 < len(seq) else PLAN_FIELDS
            emu.pad(b)
            if end > off:
                emu.step(end - off)
        s1 = cm.read_state(emu.full_ram())
        c1 = s1.get('crash') or {}
        if c1.get('life') != 'alive' or s1.get('deaths', 0) > st.get('deaths', 0):
            results[act] = -1e9
            continue
        fwd, up = c0['z'] - c1['z'], c1['y'] - c0['y']
        new_spot = spot(c1) != spot(c0)
        results[act] = (fwd + 2 * max(up, 0)) * (1 if c1.get('on_ground') else 0.3) + (200000 if new_spot else 0)
    emu.load(sid)
    emu.drop(sid)
    best = max(results, key=results.get)
    bus.emit('note', 'planned from a snapshot: ' + ', '.join(f'{k} {v / 1000:.0f}k' for k, v in
                                                            sorted(results.items(), key=lambda kv: -kv[1])[:5]))
    _visits.clear()
    return best, f'STUCK: simulated {len(results)} moves from here; {best} reaches new ground ({results[best] / 1000:.0f}k)'


# ---- stuck states: live.py rewinds when anomaly() names one ------------------------------------------------------
def anomaly(history):
    if not history:
        return None
    last = history[-3:]
    pos = {(h['state']['crash']['x'], h['state']['crash']['y'], h['state']['crash']['z']) for h in last}
    if len(last) == 3 and len(pos) == 1 and all(not h['state']['crash']['on_ground'] for h in last):
        return 'frozen in the air (fell in a pit)'
    recent = history[-AIR_LIMIT:]
    if len(recent) == AIR_LIMIT and all(not h['state']['crash']['on_ground'] for h in recent):
        ys = [h['state']['crash']['y'] for h in recent]
        if max(ys) - min(ys) < 150000:
            return 'stuck in the air'
    c = history[-1]['state']['crash']
    key = spot(c)
    q = Q.get(key, {})
    if all(a in q for a in LEARN_MOVES) and all(mean(v) < 0 for v in q.values()):
        for h in reversed(history[:-1]):          # punish the move that brought Crash here
            k = spot(h['state']['crash'])
            if k != key:
                cell = Q.setdefault(k, {}).setdefault(h['action'], [0.0, 0])
                cell[0] += DEAD_END_PENALTY
                cell[1] += 1
                break
        Q.pop(key, None)
        _save(Q_PATH, Q)
        return f'dead end: all {len(LEARN_MOVES)} moves tried here, none got anywhere'
    return None


def handle_anomaly(what, ctx):
    """record what went wrong and learn from it; no rewind: the game respawns Crash itself and play goes on"""
    emu = ctx['emu']
    if _goal:                              # died or got stuck going for this crate: never go for it again
        _unreachable.add(_goal['key'])
        _goal.clear()
    if 'pit' in what and ctx['last_ground_z'] is not None:
        learn_hazard(ctx['hazards'], ctx['last_ground_z'], 'pit')
    ctx['bus'].emit('fail', f'{what} at field {emu.field}', field=emu.field)
    ctx['history'].clear()
    if _last:                              # the move that led here is scored with the death before it is forgotten
        cell = Q.setdefault(_last['key'], {}).setdefault(_last['act'], [0.0, 0])
        cell[0] += mechanics.REWARD['death']
        cell[1] += 1
        _save(Q_PATH, Q)
    _last.clear()
    _visits.clear()


# ---- what Jev is told --------------------------------------------------------------------------------------------
def recent_summary(history):
    out = []
    for a, b in zip(history[-4:-1], history[-3:]):
        ca, cb = a['state']['crash'], b['state']['crash']
        out.append(f'{a["action"]}: moved {ca["z"] - cb["z"]} forward, {"on the ground" if cb["on_ground"] else "in the air"}')
    return out


def jev_state(st, history=()):
    objs = [f'{o["kind"]} crate' for o in nearby(st, 'crates')] + [o['kind'] for o in nearby(st, 'enemies')]
    return {'game': core.STATE_GAME, 'how_the_game_works': mechanics.RULES_FOR_JEV,
            'now': {'frame': 'slot-now', 'ahead': 'slot-ahead',
                    'ahead_note': 'the ground just in front of Crash, cut from now.frame',
                    'on_ground': st['crash']['on_ground'], 'known_objects_ahead': objs[:4],
                    'recent_moves': recent_summary(list(history))}}
