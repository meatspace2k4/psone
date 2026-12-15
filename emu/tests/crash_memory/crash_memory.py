"""Crash Bandicoot (USA, SCUS-94900) live game state from a PlayStation main-RAM snapshot.

read_state(ram) -> dict. `ram` is the 2 MB main RAM image (file offset = address - 0x80000000).

Every address comes from docs/crash_ram.json, the single record of what is known about Crash's RAM. This
module holds no addresses of its own, reads only fields marked confirmed there, and refuses to import unless
docs/crash_ram.validation.json shows that validate.py passed every check the registry names for those fields,
after the last change to the registry, this module or validate.py.
"""
import json
import os
import struct

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
REGISTRY = os.path.join(ROOT, 'docs', 'crash_ram.json')
RECORD = os.path.join(ROOT, 'docs', 'crash_ram.validation.json')
_HERE = os.path.dirname(os.path.abspath(__file__))
_GUARDED = [REGISTRY, os.path.abspath(__file__), os.path.join(_HERE, 'validate.py')]


class UnvalidatedRegistry(RuntimeError):
    pass


def _load():
    with open(REGISTRY) as f:
        return json.load(f)['fields']


FIELDS = _load()


def required_checks():
    """check ids every confirmed field depends on"""
    out = {}
    for name, f in FIELDS.items():
        if f.get('status') == 'confirmed':
            if not f.get('checks'):
                raise UnvalidatedRegistry(f'{name} is confirmed in crash_ram.json but names no validation checks')
            for c in f['checks']:
                out.setdefault(c, []).append(name)
    return out


def _enforce():
    if os.environ.get('CRASH_MEMORY_VALIDATING') == '1':   # set only by validate.py while it runs
        return
    need = required_checks()
    if not os.path.exists(RECORD):
        raise UnvalidatedRegistry('no validation record: run emu/tests/crash_memory/validate.py')
    with open(RECORD) as f:
        rec = json.load(f)
    newest = max(os.path.getmtime(p) for p in _GUARDED)
    if rec.get('time', 0) < newest:
        raise UnvalidatedRegistry('crash_ram.json, crash_memory.py or validate.py changed after the last '
                                  'validation: run emu/tests/crash_memory/validate.py')
    results = rec.get('checks', {})
    missing = [c for c in need if c not in results]
    failed = [c for c in need if results.get(c) is False]
    if missing or failed:
        raise UnvalidatedRegistry(f'validation does not cover confirmed fields: missing {missing}, failed {failed} '
                                  f'(fields: {sorted({n for c in missing + failed for n in need[c]})})')


_enforce()


def _addr(name, base=None):
    f = FIELDS[name]
    if f.get('status') != 'confirmed':
        raise UnvalidatedRegistry(f'{name} is {f.get("status")} in crash_ram.json, not confirmed')
    w = f['where']
    if 'global' in w:
        return int(w['global'], 16)
    return base + int(w['player'], 16)


def get(ram, name, base=None):
    """read one confirmed field as the registry describes it"""
    f = FIELDS[name]
    a = _addr(name, base) & 0x1FFFFF
    kind = f['read']
    if kind == 'u16':
        v = struct.unpack_from('<H', ram, a)[0]
    elif kind == 'i32':
        v = struct.unpack_from('<i', ram, a)[0]
    else:
        v = struct.unpack_from('<I', ram, a)[0]
    if 'mask' in f:
        v &= int(f['mask'], 16)
    if 'shift' in f:
        v >>= f['shift']
    return v


def _level_name(lid):
    v = FIELDS['level_id'].get('values', {}).get(str(lid))
    return v if v and '/' not in v and 'cutscene' not in v else None


def read_state(ram):
    if len(ram) < 0x200000:
        raise ValueError('expected the 2 MB main RAM image')
    lid = get(ram, 'level_id')
    ptr = get(ram, 'player_ptr')
    st = {'level_id': lid}
    if _level_name(lid):
        st['level'] = _level_name(lid)

    if ptr == 0:
        st['mode'] = 'loading'
        return st
    if get(ram, 'title_flag') == 1:
        st['mode'] = 'title'
        return st
    if get(ram, 'menu_flag') == 1:
        st['mode'] = 'cutscene' if FIELDS['level_id']['values'].get(str(lid), '').startswith('intro') else 'map'
        return st
    if not (0x80000000 <= ptr < 0x80200000):
        st['mode'] = 'unknown'
        return st

    st['mode'] = 'paused' if get(ram, 'paused') == 1 else 'gameplay'
    p = ptr
    dying = get(ram, 'dying', p) != 0xFFFF
    entering = bool(get(ram, 'entering', p))
    life = 'dying' if dying else 'entering' if entering else 'alive'
    yaw = get(ram, 'yaw', p)
    y = get(ram, 'pos_y', p)
    st['lives'] = get(ram, 'lives', p)
    st['wumpa'] = get(ram, 'wumpa', p)
    st['crates_broken'] = get(ram, 'crates_broken')
    st['deaths'] = get(ram, 'deaths')
    st['crash'] = {
        'x': get(ram, 'pos_x', p), 'y': y, 'z': get(ram, 'pos_z', p),
        'yaw': yaw,                      # 0..4095; 2048 = into the screen, 1024 = right (+x), 3072 = left (-x)
        'facing_deg': round(yaw * 360 / 4096, 1),
        'vx': get(ram, 'vel_x', p), 'vy': get(ram, 'vel_y', p), 'vz': get(ram, 'vel_z', p),
        'on_ground': bool(get(ram, 'on_ground', p)) and life == 'alive',
        'height_above_floor': y - get(ram, 'floor_y', p) if life == 'alive' else None,
        'life': life,
        'alive': life == 'alive',
    }
    return st


if __name__ == '__main__':
    import sys
    for fn in sys.argv[1:]:
        print(fn, json.dumps(read_state(open(fn, 'rb').read())))
