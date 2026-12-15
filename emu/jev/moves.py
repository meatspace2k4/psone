"""The candidate moves, as pad specs for emu/fork.c ("<offset>:<buttons>" steps, offsets in fields).

Jumps and spins release the button for 2 fields first, so a button still held from the previous move
is pressed again.
"""
JUMP_AFTER = 24  # "jump after N fields"

MOVES = {
    'run':       '0:up',
    'jump_now':  '0:none,2:cross,20:none',
    'run_jump':  '0:up,2:up+cross,20:up',
    'jump_late': f'0:up,{JUMP_AFTER}:up+cross,{JUMP_AFTER + 18}:up',
    'spin':      '0:up,2:up+square,8:up',
    'wait':      '0:none',
    'back_jump': '0:down,14:up,16:up+cross,34:up',
}
ORDER = list(MOVES)

BUTTONS = ['up', 'down', 'left', 'right', 'cross', 'square']


def steps(spec):
    return [(int(s.split(':')[0]), s.split(':')[1]) for s in spec.split(',')]


def prefix(spec, n):
    """the steps of spec that start before field n"""
    return ','.join(f'{o}:{b}' for o, b in steps(spec) if o < n)


def then(first, n, second):
    """first for n fields, then second (its offsets shifted by n)"""
    return ','.join([prefix(first, n)] + [f'{o + n}:{b}' for o, b in steps(second)])


def suffix(spec, n):
    """spec from field n on, offsets shifted to start at 0 (the step held at n becomes step 0)"""
    st = steps(spec)
    held = [b for o, b in st if o <= n][-1]
    return ','.join([f'0:{held}'] + [f'{o - n}:{b}' for o, b in st if o > n])


def merge(spec, *extra):
    """spec with extra "<offset>:<buttons>" steps added in offset order (extras after spec steps at a tie)"""
    all_steps = steps(spec) + [(int(e.split(':')[0]), e.split(':')[1]) for e in extra]
    return ','.join(f'{o}:{b}' for o, b in sorted(all_steps, key=lambda s: s[0]))


def held_at(spec, n):
    """buttons held at field n of spec, as {button: 0/1}"""
    cur = 'none'
    for o, b in steps(spec):
        if o <= n:
            cur = b
    return {k: int(k in cur.split('+')) for k in BUTTONS}
