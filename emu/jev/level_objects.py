#!/usr/bin/env python3
"""N. Sanity Beach's objects as placed in the level file: every zone's entities (crates, enemies, ...).

A zone entry's items are [header, layout, cameras..., entities...]; header +0x208 u32 camera count, +0x20C u32
entity count. An entity item: +0x08 u16 entity id (the id the spawned object's spawn record carries, crash_ram.json
spawn_entity_id), +0x0A u16 point count, +0x12 u8 type (0x22 crate, 0x1F crab), +0x13 u8 subtype (crash_ram.json
crate_kind), then i16 x, y, z per point from +0x14 (one point = fixed, more = a path it moves along).
World position of a point (checked against 10 crates' RAM positions, exact):
    x = (zone x + 4 * px + 200) << 8,  y = (zone y + 4 * py) << 8,  z = (zone z + 4 * pz + 200) << 8
y is the crate's base, as in RAM; its top is CRATE_HEIGHT higher.

usage: level_objects.py [--check]
"""
import json
import os
import struct
import sys

import nsf
import terrain

HERE = os.path.dirname(os.path.abspath(__file__))
CRATE_HEIGHT = 102400                      # crate top above its base: floor_y on crate 7 read 1484288 = its
                                           # base 1381888 + 102400 (crash_ram.json floor_y evidence); stacked
                                           # crates sit 102400 apart (28/29, 17/18)
CRATE_HALF = 51200                         # half its width in x and z (the +200 zone-unit offset above)
TYPES = {0x22: 'crate', 0x1F: 'crab'}


def _kinds():
    with open(os.path.join(HERE, '..', '..', 'docs', 'crash_ram.json')) as f:
        return json.load(f)['fields']['crate_kind']['values']


def load(disc=terrain.DISC):
    """[{'id', 'zone', 'type', 'subtype', 'kind', 'points': [(x, y, z) world]}]"""
    ck = _kinds()
    out = []
    for name, (t, items) in nsf.entries(nsf.disc_file(disc, terrain.LEVEL_FILE)).items():
        if t != 7:
            continue
        nc, ne = struct.unpack_from('<II', items[0], 0x208)
        zx, zy, zz = struct.unpack_from('<3i', items[1], 0)
        for it in items[2 + nc:2 + nc + ne]:
            eid, npts = struct.unpack_from('<HH', it, 8)
            typ, sub = it[0x12], it[0x13]
            pts = []
            for i in range(npts):
                px, py, pz = struct.unpack_from('<3h', it, 0x14 + 6 * i)
                pts.append(((zx + 4 * px + 200) << 8, (zy + 4 * py) << 8, (zz + 4 * pz + 200) << 8))
            typename = TYPES.get(typ, f'type {typ:#x}')
            out.append({'id': eid, 'zone': name, 'type': typename, 'subtype': sub,
                        'kind': ck.get(str(sub), f'subtype {sub}') if typename == 'crate' else typename,
                        'points': pts})
    return out


def check(objs, samples):
    """samples: {entity id: (x, y, z)} from RAM. -> (exact, compared, mismatches)"""
    by = {o['id']: o for o in objs}
    exact, n, bad = 0, 0, []
    for eid, (x, y, z) in samples.items():
        o = by.get(eid)
        if not o or o['type'] != 'crate':
            continue
        n += 1
        if o['points'][0] == (x, y, z):
            exact += 1
        else:
            bad.append((eid, o['points'][0], (x, y, z)))
    return exact, n, bad


if __name__ == '__main__':
    objs = load()
    if '--check' in sys.argv:
        import glob
        ram = {}
        for fn in glob.glob(os.path.join(HERE, '..', '..', 'observatory', 'bus', '*', 'events.jsonl')):
            for line in open(fn):
                try:
                    st = json.loads(line).get('state')
                except ValueError:
                    continue
                if isinstance(st, dict):
                    for c in st.get('crates', []):
                        if c.get('entity_id') is not None:
                            ram.setdefault(c['entity_id'], (c['x'], c['y'], c['z']))
        exact, n, bad = check(objs, ram)
        print(f'crates: level-file position equals RAM position for {exact}/{n}', bad[:5])
        sys.exit(0 if exact == n and n else 1)
    for o in sorted(objs, key=lambda o: -o['points'][0][2]):
        x, y, z = o['points'][0]
        print(f'{o["id"]:4d} {o["zone"]} {o["kind"]:12s} x {x:8d} y {y:8d} z {z:9d}'
              + (f'  path of {len(o["points"])} points' if len(o['points']) > 1 else ''))
