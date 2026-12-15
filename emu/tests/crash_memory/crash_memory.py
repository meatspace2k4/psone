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
    # player / object / entry / spawn: an offset from the base the caller passes
    (off,) = w.values()
    return base + int(off, 16)


def get(ram, name, base=None):
    """read one confirmed field as the registry describes it"""
    f = FIELDS[name]
    a = _addr(name, base) & 0x1FFFFF
    if f.get('deref'):
        a = struct.unpack_from('<I', ram, a)[0] & 0x1FFFFF
    kind = f['read']
    if kind == 'u8':
        v = ram[a]
    elif kind == 'u16':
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


_EID_CHARS = '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_!'


def _eid_name(e):
    return ''.join(_EID_CHARS[(e >> s) & 63] for s in (25, 19, 13, 7, 1))


def _is_ptr(p):
    return 0x80000000 <= p < 0x80200000


def objects(ram):
    """every live GOOL object: walk the object lists (each a tree of siblings and children)"""
    lists = FIELDS['object_lists']
    head = _addr('object_lists')
    out, seen = [], set()

    def visit(o, lst, parent):
        while _is_ptr(o) and o not in seen:
            seen.add(o)
            code = get(ram, 'obj_code', o)
            name = _eid_name(get(ram, 'entry_name', code)) if _is_ptr(code) else None
            ob = {'addr': o, 'list': lst, 'name': name,
                  'gool_type': get(ram, 'entry_gool_type', code) if _is_ptr(code) else None,
                  'x': get(ram, 'obj_pos_x', o), 'y': get(ram, 'obj_pos_y', o), 'z': get(ram, 'obj_pos_z', o)}
            if parent:
                ob['parent'] = parent
            sp = get(ram, 'obj_spawn', o)
            if _is_ptr(sp):
                ob['entity_id'] = get(ram, 'spawn_entity_id', sp)
                ob['subtype'] = get(ram, 'spawn_subtype', sp)
            out.append(ob)
            visit(get(ram, 'obj_child', o), lst, o)
            o = get(ram, 'obj_next', o)

    for i in range(lists['count']):
        h = head + i * lists['stride']
        if struct.unpack_from('<I', ram, h & 0x1FFFFF)[0] == lists['tag']:
            visit(struct.unpack_from('<I', ram, (h + lists['first_offset']) & 0x1FFFFF)[0], i, None)
    return out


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
    floor = get(ram, 'floor_y', p)
    if life == 'alive' and str(floor) in FIELDS['floor_y']['values']:
        st['crash']['height_above_floor'] = None
        st['crash']['over_pit'] = True
    elif life == 'alive':
        st['crash']['over_pit'] = False
    if life == 'dying':
        cause = FIELDS['death_state']['values'].get(str(get(ram, 'death_state', p)), 'unknown')
        st['crash']['death_cause'] = cause
        k = get(ram, 'last_contact', p)
        if cause == 'enemy' and _is_ptr(k):
            code = get(ram, 'obj_code', k)
            name = _eid_name(get(ram, 'entry_name', code)) if _is_ptr(code) else None
            st['crash']['killed_by'] = FIELDS['enemy_kind']['values'].get(name, name)
    objs = objects(ram)
    st['objects'] = [{k: v for k, v in o.items() if k not in ('addr', 'parent')} for o in objs if 'parent' not in o]
    ck = FIELDS['crate_kind']
    st['crates'] = [{'entity_id': o.get('entity_id'), 'kind': ck['values'].get(str(o.get('subtype')), 'unknown'),
                     'subtype': o.get('subtype'), 'x': o['x'], 'y': o['y'], 'z': o['z']}
                    for o in objs if o['name'] == ck['gool_entry']]
    ek = FIELDS['enemy_kind']['values']
    st['enemies'] = [{'kind': ek[o['name']], 'entity_id': o.get('entity_id'), 'x': o['x'], 'y': o['y'], 'z': o['z'],
                      'alive': True}                  # a defeated enemy's object leaves the lists
                     for o in objs if o['name'] in ek]
    return st


if __name__ == '__main__':
    import sys
    for fn in sys.argv[1:]:
        print(fn, json.dumps(read_state(open(fn, 'rb').read())))
