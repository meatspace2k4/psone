"""Play Crash Bandicoot level 1 (N. Sanity Beach) by branching the emulator and asking Jev for what needs eyes.

    python3 emu/jev/play.py                 # dry run: no requests; payloads logged, RAM heuristics answer
    python3 emu/jev/play.py --live          # one bundled TypeSafe request per hard decision point

Each decision point (every COMMIT fields of play):
  1. fork one child per candidate move (CANDIDATES); each plays it for HORIZON fields, snapshots, then
     holds no buttons for TAIL fields so a move that ends falling into a pit shows up as a death;
  2. code reads every child's RAM: death, forward progress (z decreases going forward), crates broken;
  3. if the decision is hard (stuck, or moves of different kinds score alike), ONE request to Jev carries
     the picture now, each contender's picture after its move, and their RAM numbers (questions.py);
  4. decide() (the truth table) maps RAM outcomes plus Jev's answers to the chosen move;
  5. the parent replays the chosen move's first COMMIT fields (deterministic, checked by RAM hash).
Publishes to the observatory bus: game_state, decision and jev events, and frame.ppm.
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), 'observatory'))
import obs  # noqa: E402
import questions as Q  # noqa: E402
from emu_ctl import Emulator  # noqa: E402
from jev import Jev, SpendCap  # noqa: E402
from state import read_state, ram_hash  # noqa: E402

SCRATCH = '/private/tmp/claude-501/s/591495283247/scratchpad/jev'
BOOT = [(3400, 'start'), (3410, 'none'), (3800, 'cross'), (3810, 'none')]
GAMEPLAY_FROM = 4500
LEVEL1 = 9

HORIZON, TAIL, COMMIT = 60, 40, 30
# name: (kind, spec over the horizon, how the move reads in the state sent to Jev).
# Jumps and spins release the button for 2 fields first, so a button held from the last commit re-presses.
CANDIDATES = {
    'run':        ('run',  '0:up', 'Crash ran forward.'),
    'run_left':   ('run',  '0:up+left', 'Crash ran forward and to the left.'),
    'run_right':  ('run',  '0:up+right', 'Crash ran forward and to the right.'),
    'jump_now':   ('jump', '0:up,2:up+cross,20:up', 'Crash jumped forward straight away.'),
    'jump_late':  ('jump', '0:up,24:up+cross,42:up', 'Crash ran forward a few steps, then jumped.'),
    'spin':       ('spin', '0:up,2:up+square,8:up', 'Crash spun while running forward.'),
    'back_jump':  ('jump', '0:down,14:up,16:up+cross,34:up', 'Crash backed up, then jumped forward.'),
    'wait':       ('wait', '0:none', 'Crash stood still.'),
}
TURN_KIND = {'left': ('run_left',), 'right': ('run_right',), 'straight': ('run', 'jump_now', 'jump_late', 'spin')}
STUCK = 60000          # forward progress (game units) over the horizon below which the best move counts as stuck
CONTENDER = 0.6        # RAM score at or above which a move goes to Jev
MAX_CONTENDERS = 4


def outcome(s0, sh, se):
    """RAM facts about one branch: s0 before, sh at the horizon, se after the tail."""
    if se.get('level_id') != LEVEL1 and s0.get('level_id') == LEVEL1 and se.get('deaths', 0) == s0['deaths']:
        return dict(finished=True, dead=False, progress=10 ** 9, crates=0, fell=False, alive_at_horizon=True)
    dead = (not se.get('alive', False) or se.get('deaths', 0) > s0['deaths'] or se.get('lives', 0) < s0['lives']
            or se.get('mode') != 'gameplay')
    fell = dead and 'y' in se and se['y'] < s0['y'] - 150000
    prog = s0['z'] - sh['z'] if 'z' in sh else 0
    return dict(finished=False, dead=dead, fell=fell, progress=prog, alive_at_horizon=sh.get('alive', False),
                crates=sh.get('crates_broken', 0) - s0.get('crates_broken', 0), z_end=sh.get('z'),
                dy=(sh['y'] - s0['y']) if 'y' in sh else None)


def ram_scores(outs):
    """0..1 per candidate from RAM alone: dead 0, otherwise forward progress relative to the best."""
    alive = {k: o for k, o in outs.items() if not o['dead']}
    if not alive:
        return {k: 0.0 for k in outs}
    best = max(o['progress'] for o in alive.values())
    worst = min(o['progress'] for o in alive.values())
    out = {}
    for k, o in outs.items():
        if o['dead']:
            out[k] = 0.0
        elif best >= STUCK:
            out[k] = max(0.0, o['progress'] / best)
        else:  # nobody gets anywhere: rank the living by progress
            out[k] = (o['progress'] - worst) / (best - worst) if best > worst else 1.0
    return out


def is_hard(outs, scores):
    alive = [k for k, o in outs.items() if not o['dead']]
    if any(o['finished'] for o in outs.values()) or not alive:
        return False, 'finished' if alive else 'all moves die'
    best = max(outs[k]['progress'] for k in alive)
    if best < STUCK:
        return True, 'stuck'
    kinds = {CANDIDATES[k][0] for k in alive if scores[k] >= CONTENDER}
    return (len(kinds) >= 2, 'moves of different kinds score alike' if len(kinds) >= 2 else 'one kind of move leads')


def contenders(outs, scores, stuck):
    alive = [k for k in outs if not outs[k]['dead']]
    pool = alive if stuck else [k for k in alive if scores[k] >= CONTENDER]
    return sorted(pool, key=lambda k: -scores[k])[:MAX_CONTENDERS]


def band(p):
    return 'yes' if p >= Q.YES else 'no' if p <= Q.NO else 'unsettled'


def decide(outs, scores, answers, stuck):
    """The truth table. answers is None when Jev was not asked. Returns (chosen, final scores, reasons)."""
    final = dict(scores)
    why = []
    if any(o['finished'] for o in outs.values()):
        k = next(k for k, o in outs.items() if o['finished'])
        return k, {c: (1.0 if c == k else final[c]) for c in final}, ['this move finishes the level']
    if answers:
        hz = {h: band(answers[h]['noul']) for h in ('pit_ahead', 'enemy_ahead', 'crate_ahead', 'blocked_ahead')}
        bonus = {  # hazard row (only a settled yes moves anything) -> kinds it favours
            'pit_ahead': {'jump': 0.15, 'run': -0.15},
            'enemy_ahead': {'spin': 0.15, 'jump': 0.10},
            'crate_ahead': {'spin': 0.10, 'jump': 0.10},
            'blocked_ahead': {'jump': 0.20},
        }
        for h, b in bonus.items():
            if hz[h] == 'yes':
                why.append(f'{h} yes')
                for k in final:
                    if final[k] > 0:
                        final[k] += b.get(CANDIDATES[k][0], 0.0)
        for k in final:
            e = answers.get(Q.candidate_key(k))
            if e and final[k] > 0:
                eb = band(e['noul'])
                if eb != 'no':
                    final[k] *= 0.6 if eb == 'yes' else 0.85
                    why.append(f'{k} ends near an edge ({eb})')
        if stuck and answers['path_visible']['noul'] >= Q.YES:
            turn = answers['path_turn']['choice']
            why.append(f'stuck; path turns {turn}')
            for k in TURN_KIND[turn]:
                if final[k] > 0:
                    final[k] += 0.3
    final = {k: round(min(1.0, max(0.0, v)), 3) for k, v in final.items()}
    alive = [k for k in final if not outs[k]['dead']]
    order = list(CANDIDATES)
    pool = alive or order
    chosen = max(pool, key=lambda k: (final[k], outs[k]['progress'], -order.index(k)))
    if not alive:
        why.append('every move dies; taking the one that gets furthest')
    return chosen, final, why


def heuristic_answers(outs, cons, stuck):
    """Dry-run stand-in for Jev, from the branches' RAM outcomes (what eyes would have seen, guessed)."""
    def noul(p):
        return {'type': 'noul', 'noul': p}
    run, jumps = outs['run'], [outs[k] for k in CANDIDATES if CANDIDATES[k][0] == 'jump']
    best = max((o['progress'] for o in outs.values() if not o['dead']), default=0)
    a = {
        'pit_ahead': noul(0.9 if run['dead'] and run['fell'] and any(not j['dead'] for j in jumps)
                          else 0.1 if not run['dead'] else 0.5),
        'enemy_ahead': noul(0.8 if run['dead'] and not run['fell'] else 0.2),
        'crate_ahead': noul(0.9 if outs['spin']['crates'] > 0 or run['crates'] > 0 else 0.15),
        'blocked_ahead': noul(0.9 if (not run['dead'] and best > 0 and run['progress'] < 0.3 * best
                                      and any(not j['dead'] and j['progress'] == best for j in jumps)) else 0.1),
        'path_visible': noul(0.9),
    }
    side = {t: max(outs[k]['progress'] if not outs[k]['dead'] else -10 ** 9 for k in ks)
            for t, ks in (('straight', ('run',)), ('left', ('run_left',)), ('right', ('run_right',)))}
    top = max(side, key=side.get)
    probs = {t: (0.8 if t == top else 0.1) for t in side}
    a['path_turn'] = {'type': 'choice', 'choice': top, 'confidence': 0.8, 'probabilities': probs}
    for k in cons:
        a[Q.candidate_key(k)] = noul(0.5)
    return a


def jev_payload(s0, outs, cons, now_frame, frames):
    state = {
        'game': Q.STATE_NOTES['game'],
        'now': {'frame': 'slot-now', 'lives': s0['lives'], 'crates_broken': s0['crates_broken']},
        'candidates_note': Q.STATE_NOTES['candidates'],
        'candidates': {k: {'move': CANDIDATES[k][2], 'frame': f'slot-{k}',
                           'forward_progress': outs[k]['progress'], 'height_change': outs[k]['dy'],
                           'crates_broken_during_move': outs[k]['crates']} for k in cons},
    }
    qs = dict(Q.NOW)
    for k in cons:
        qs[Q.candidate_key(k)] = Q.candidate_question(k)
    imgs = {'slot-now': now_frame}
    imgs.update({f'slot-{k}': frames[k] for k in cons})
    return state, qs, imgs


def buttons_held(spec_prefix):
    names = ['up', 'down', 'left', 'right', 'cross', 'square']
    last = spec_prefix.split(',')[-1].split(':')[1]
    return {n: (1 if n in last.split('+') else 0) for n in names}


def prefix(spec, n):
    return ','.join(s for s in spec.split(',') if int(s.split(':')[0]) < n and not s.endswith(':snap'))


def publish_frame(sess, frame):
    w, h, rgb = frame
    p = os.path.join(sess.dir, 'frame.ppm')
    with open(p + '.tmp', 'wb') as f:
        f.write(b'P6\n%d %d\n255\n' % (w, h) + rgb)
    os.replace(p + '.tmp', p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--live', action='store_true', help='send requests to TypeSafe (default: dry run)')
    ap.add_argument('--cap-usd', type=float, default=None, help='stop before estimated spend passes this')
    ap.add_argument('--max-fields', type=int, default=12000, help='gameplay fields to play before stopping')
    ap.add_argument('--stall', type=int, default=40, help='stop after this many decisions without new ground')
    ap.add_argument('--out', default=os.path.join(SCRATCH, 'play'))
    ap.add_argument('--psx', default=os.path.join(SCRATCH, 'psx_jev'))
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    mode = 'live' if args.live else 'dry-run'
    sess = obs.Session('jev', f'Jev plays N. Sanity Beach ({mode})', mode=mode)
    log_path = os.path.join(args.out, f'jev_requests_{sess.id}.jsonl')
    jev = Jev(args.live, log_path, cap_usd=args.cap_usd)
    sess.emit('note', f'Requests are logged to {log_path}')
    emu = Emulator(args.out, psx=args.psx)
    sess.set_child(emu.p.pid)
    emu.play(GAMEPLAY_FROM - emu.field, '0:none,' + ','.join(f'{f - emu.field}:{b}' for f, b in BOOT))
    s0 = read_state(emu.dump())
    if s0.get('mode') != 'gameplay' or s0.get('level_id') != LEVEL1:
        raise RuntimeError(f'not in level 1 gameplay at field {emu.field}: {s0}')
    start_z = s0['z']
    best_z, stall, result = s0['z'], 0, None
    sess.emit('checkpoint', f'In N. Sanity Beach at field {emu.field}', name='gameplay', ok=True, field=emu.field)
    decisions = 0
    t_start = time.time()
    try:
        while emu.field - GAMEPLAY_FROM < args.max_fields:
            now_frame = emu.frame()
            publish_frame(sess, now_frame)
            sess.emit('game_state', f'Field {emu.field}: lives {s0.get("lives")}, deaths {s0.get("deaths")}, '
                      f'z {s0.get("z")}', field=emu.field, state=s0,
                      forward=start_z - s0.get('z', start_z), furthest=start_z - best_z)
            for k, (_, spec, _) in CANDIDATES.items():
                emu.fork(k, HORIZON + TAIL, f'{spec},{COMMIT}:snap,{HORIZON}:snap,{HORIZON}:none')
            res = emu.join()
            bad = [k for k, b in res.items() if b.status != 0]
            if bad:
                raise RuntimeError(f'branches failed: {bad}')
            outs, frames = {}, {}
            for k, b in res.items():
                sh = read_state(b.snaps[HORIZON][1])
                outs[k] = outcome(s0, sh, read_state(b.ram))
                frames[k] = b.snaps[HORIZON][0]
            scores = ram_scores(outs)
            hard, reason = is_hard(outs, scores)
            stuck = reason == 'stuck'
            answers = None
            if hard:
                cons = contenders(outs, scores, stuck)
                state, qs, imgs = jev_payload(s0, outs, cons, now_frame, frames)
                answers, rec = jev.request(state, qs, imgs, heuristic=lambda: heuristic_answers(outs, cons, stuck))
            chosen, final, why = decide(outs, scores, answers, stuck)
            decisions += 1
            o = outs[chosen]
            text = (f'Field {emu.field}: {chosen} ({reason}' + (f'; {", ".join(why)}' if why else '') +
                    f'), forward {o["progress"]}' + (' [asked Jev]' if answers else ''))
            sess.emit('decision', text, field=emu.field, chosen=chosen, scores=final, reason=reason,
                      buttons_held=buttons_held(prefix(CANDIDATES[chosen][1], COMMIT)),
                      outcomes={k: {kk: v for kk, v in oo.items() if kk != 'z_end'} for k, oo in outs.items()})
            if answers:
                sess.emit('jev', f'Jev asked at field {emu.field} ({reason}); chose {chosen}', field=emu.field,
                          mode=mode, chosen=chosen, scores=final, ram_scores=scores, answers=answers,
                          candidates=list(state['candidates']), requests=jev.requests, usd=round(jev.est_usd, 5))
            print(text, flush=True)
            if o['finished']:
                emu.play(HORIZON, prefix(CANDIDATES[chosen][1], HORIZON))
                result = 'finished'
                break
            emu.play(COMMIT, prefix(CANDIDATES[chosen][1], COMMIT))
            ram = emu.dump()
            if ram_hash(ram) != ram_hash(res[chosen].snaps[COMMIT][1]):
                raise RuntimeError(f'replay of {chosen} diverged from its branch at field {emu.field}')
            s0 = read_state(ram)
            if s0.get('mode') == 'gameplay' and s0.get('level_id') != LEVEL1:
                result = 'finished'
                break
            if s0.get('lives', 1) == 0 and not s0.get('alive', True):
                result = 'game over'
                break
            if 'z' in s0 and s0['z'] < best_z - 20000:
                best_z, stall = s0['z'], 0
            else:
                stall += 1
                if stall >= args.stall:
                    result = f'stuck: no new ground in {stall} decisions'
                    break
        else:
            result = f'field limit ({args.max_fields} gameplay fields)'
    except SpendCap as e:
        result = f'spend cap: {e}'
    finally:
        summary = dict(result=result, field=emu.field, decisions=decisions, requests=jev.requests,
                       input_tokens=jev.input_tokens, est_usd=round(jev.est_usd, 5),
                       furthest_forward=start_z - best_z, furthest_z=best_z, start_z=start_z,
                       deaths=s0.get('deaths'), lives=s0.get('lives'), last_state=s0,
                       minutes=round((time.time() - t_start) / 60, 1), log=log_path, mode=mode)
        sess.emit('result', f'{result}: furthest forward {start_z - best_z} (z {best_z}), deaths {s0.get("deaths")}, '
                  f'{jev.requests} Jev requests ({mode})', **summary)
        emu.close()
        print(json.dumps(summary, indent=1))


if __name__ == '__main__':
    main()
