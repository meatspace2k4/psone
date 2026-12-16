"""How Crash Bandicoot works, as data: what each move does and what each thing in the level does to Crash.
Used for (1) the candidate moves in each situation, (2) the reward, (3) the rules text sent to Jev.
Distances are world units (Crash is about 170000 tall); fields are 1/60 s."""

MOVES = {
    'run':       {'does': 'run forward'},
    'run_spin':  {'does': 'run and spin: breaks every crate and kills every enemy Crash touches while spinning',
                  'reach': 160000},
    'spin':      {'does': 'spin in place: breaks crates and kills enemies within reach', 'reach': 120000},
    'jump':      {'does': 'jump forward: clears small gaps; landing on a crate breaks it, landing on an enemy kills it'},
    'long_jump': {'does': 'hold jump for a higher, longer jump: clears pits'},
    'left':      {'does': 'run forward and steer left'},
    'right':     {'does': 'run forward and steer right'},
    'side_left': {'does': 'step left without moving forward'},
    'side_right': {'does': 'step right without moving forward'},
    'wait':      {'does': 'stand still'},
}

THINGS = {
    'wumpa crate':  'breaks with a spin or a jump on top; gives wumpa fruit',
    '? (bonus)':    'breaks like a wumpa crate; gives fruit or an extra life',
    'aku aku':      'breaks like a wumpa crate; gives an Aku Aku mask that absorbs one hit',
    '1-up':         'breaks like a wumpa crate; gives an extra life',
    'checkpoint':   'breaks like a wumpa crate; Crash restarts here after dying',
    'crab':         'kills Crash on touch; dies if Crash spins into it or jumps on it',
    'wumpa fruit':  'collected by touching it; 100 fruit give an extra life',
    'pit':          'falling in kills Crash; jump across',
}

RULES_FOR_JEV = [
    'The level is a corridor: rock walls, cliffs and jungle close it in on both sides. The only way on is forward, '
    'away from the camera; there is no way around anything by going far left or right.',
    'Crash runs forward along it. A jump rises about 240000 above his feet (one crate is 102400 tall); a ledge higher '
    'than that cannot be jumped onto from the ground.',
    'Landing on a crate bounces Crash up again as high as a jump from the crate top, so a crate in front of a high '
    'ledge or stair is the way up it.',
    'Wumpa fruit are small red-orange round fruit floating along the path; touching one collects it.',
    'Wooden crates break when Crash spins into them or jumps on them.',
    'Crabs and other creatures kill Crash on touch unless he spins into them or jumps on them first.',
    'Gaps, pits and water kill Crash if he falls in; he must jump across.',
]

# reward for one decision, from RAM states before and after it
REWARD = {'crate': 8.0, 'crate_passed': -10.0, 'wumpa': 1.0, 'life': 10.0, 'progress_per_100k': 0.3,
          'death': -40.0, 'per_decision': -0.2}
PASS_SIDE = 400000            # a crate within this far to the side of Crash's line counts as one he should break


def passed_crates(before, after):
    """crates that were ahead of Crash and are now behind him, still unbroken (present in after's crate list)"""
    cb, ca = before['crash'], after['crash']
    still = {(o.get('entity_id'), o['x'], o['z']) for o in after.get('crates', [])}
    n = 0
    for o in before.get('crates', []):
        if abs(o['x'] - cb['x']) < PASS_SIDE and cb['z'] - o['z'] > 0 and ca['z'] - o['z'] < -60000 \
                and (o.get('entity_id'), o['x'], o['z']) in still:
            n += 1
    return n


def reward(before, after):
    """what a decision earned, from crash_memory states (forward is -z on N. Sanity Beach)"""
    if not before or not after or 'crash' not in before:
        return 0.0
    r = REWARD['per_decision']
    if after.get('deaths', 0) > before.get('deaths', 0) or (after.get('crash') or {}).get('life') == 'dying':
        return r + REWARD['death']
    r += REWARD['crate'] * max(0, after.get('crates_broken', 0) - before.get('crates_broken', 0))
    r += REWARD['wumpa'] * max(0, after.get('wumpa', 0) - before.get('wumpa', 0))
    r += REWARD['life'] * max(0, after.get('lives', 0) - before.get('lives', 0))
    if 'crash' in after:
        r += REWARD['progress_per_100k'] * (before['crash']['z'] - after['crash']['z']) / 100000
        r += REWARD['crate_passed'] * passed_crates(before, after)   # avoiding a crate is never worth it
    return r
