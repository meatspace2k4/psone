"""N. Sanity Beach's ground, read from the level file: every zone's collision octree, queried in world units.

Zone entries (type 7) in the NSF. Item 1 of a zone is its layout:
  0x00  i32 x, y, z, w, h, d     the zone's box, in world units >> 8 (+y is up)
  0x1C  u16 root node
  0x1E  u16 depth x, y, z        how many times each axis is halved
  nodes u16: 0 = empty; odd = a leaf; even = offset (from the item start) of the children: one per half of every
        axis still being split at that level, index bits x, y, z (most significant first), 1 = upper half.
Leaf kinds by the low nibble (checked against the floor height the game computes for Crash, see check()):
  3 = solid ground (the higher bits vary: material/sound), 7 = the kill floor at the bottom of a pit,
  1 and 5 = not ground (Crash passes through them).

Measured on 1139 recorded on-ground states: the top of the solid cell under Crash equals the game's floor height
for 920 exactly; the rest stand on crates (not terrain) or slopes (within one cell).
"""
import os
import struct

import nsf

HERE = os.path.dirname(os.path.abspath(__file__))
DISC = '/private/tmp/claude-501/s/591495283247/scratchpad/disc/crash_pvd.bin'
LEVEL_FILE = r'\S0\S0000009.NSF'
SHIFT = 8                                  # zone units -> world units


def kind(v):
    if not v & 1:
        return None
    return {3: 'ground', 7: 'kill'}.get(v & 0xF)


class Zone:
    def __init__(self, name, layout):
        self.name, self.L = name, layout
        self.x, self.y, self.z, self.w, self.h, self.d = struct.unpack_from('<6i', layout, 0)
        self.root = struct.unpack_from('<H', layout, 0x1C)[0]
        self.depth = struct.unpack_from('<3H', layout, 0x1E)

    def contains_xz(self, x, z):
        return self.x <= x < self.x + self.w and self.z <= z < self.z + self.d

    def node(self, x, y, z):
        """leaf value at a point (zone units; 0 = empty) and its cell (x0, y0, z0, w, h, d)"""
        v = self.root
        b = [self.x, self.y, self.z, self.w, self.h, self.d]
        p = (x, y, z)
        level = 0
        while v and not v & 1:
            i = 0
            for a in range(3):
                if level < self.depth[a]:
                    half = b[3 + a] / 2
                    hi = p[a] >= b[a] + half
                    i = i * 2 + hi
                    b[3 + a] = half
                    if hi:
                        b[a] += half
            v = struct.unpack_from('<H', self.L, v + 2 * i)[0]
            level += 1
        return v, b

    def leaves(self):
        """every non-empty leaf: (value, [x0, y0, z0, w, h, d])"""
        stack = [(self.root, [self.x, self.y, self.z, self.w, self.h, self.d], 0)]
        while stack:
            v, b, level = stack.pop()
            if not v:
                continue
            if v & 1:
                yield v, b
                continue
            split = [a for a in range(3) if level < self.depth[a]]
            for i in range(1 << len(split)):
                c = list(b)
                for k, a in enumerate(split):
                    c[3 + a] = b[3 + a] / 2
                    if (i >> (len(split) - 1 - k)) & 1:
                        c[a] += c[3 + a]
                stack.append((struct.unpack_from('<H', self.L, v + 2 * i)[0], c, level + 1))

    def runs(self, x, z):
        """the column at (x, z), top to bottom: [[top y, bottom y, kind]] for every solid run"""
        out, prev = [], None
        y = self.y + self.h - 1e-3
        while y >= self.y:
            v, b = self.node(x, y, z)
            k = kind(v)
            if k and k == prev:
                out[-1][1] = b[1]
            elif k:
                out.append([b[1] + b[4], b[1], k])
            prev = k
            y = b[1] - 1e-3
        return out

    def surfaces(self, x, z):
        """the column at (x, z), top to bottom: [(top y, kind)] for every solid run with open space above it"""
        out, last_bottom = [], None
        for top, bottom, k in self.runs(x, z):
            if last_bottom is None or top < last_bottom:
                out.append((top, k))
            last_bottom = bottom
        return out


class Terrain:
    def __init__(self, disc=DISC):
        ents = nsf.entries(nsf.disc_file(disc, LEVEL_FILE))
        self.zones = [Zone(k, items[1]) for k, (t, items) in ents.items() if t == 7]

    def surfaces(self, x, z):
        """world units: [(top y, kind)] top to bottom at (x, z), from every zone covering that column"""
        zx, zz = x / (1 << SHIFT), z / (1 << SHIFT)
        out = []
        for zn in self.zones:
            if zn.contains_xz(zx, zz):
                out += [(int(t * (1 << SHIFT)), k) for t, k in zn.surfaces(zx, zz)]
        return sorted(out, reverse=True)

    def floor(self, x, y, z, reach=40000):
        """the surface Crash would stand on at (x, z) coming from height y: the highest one no more than `reach`
        above y. (top y, kind), or None when there is nothing at all below (outside every zone)."""
        for t, k in self.surfaces(x, z):
            if t <= y + reach:
                return t, k
        return None

    def blocks(self, x, z, y0, y1):
        """the top of the highest ground run at (x, z) that overlaps heights y0..y1 (a wall or riser), or None"""
        zx, zz = x / (1 << SHIFT), z / (1 << SHIFT)
        best = None
        for zn in self.zones:
            if zn.contains_xz(zx, zz):
                for top, bottom, k in zn.runs(zx, zz):
                    t, b = top * (1 << SHIFT), bottom * (1 << SHIFT)
                    if k == 'ground' and t > y0 and b < y1 and (best is None or t > best):
                        best = int(t)
        return best

    def solid(self, x, y, z):
        zx, zy, zz = x / (1 << SHIFT), y / (1 << SHIFT), z / (1 << SHIFT)
        for zn in self.zones:
            if zn.contains_xz(zx, zz) and zn.y <= zy < zn.y + zn.h:
                return kind(zn.node(zx, zy, zz)[0]) == 'ground'
        return False


    def raster(self, res=40):
        """top-down grid, `res` zone units per cell: (x0, z1, highest ground top per cell [z1 downward rows, x
        columns] in zone units or nan, kill floor present per cell). Row 0 is the level start (largest z)."""
        import numpy as np
        x0 = min(z.x for z in self.zones)
        x1 = max(z.x + z.w for z in self.zones)
        z0 = min(z.z for z in self.zones)
        z1 = max(z.z + z.d for z in self.zones)
        W, H = int((x1 - x0) / res) + 1, int((z1 - z0) / res) + 1
        top = np.full((H, W), np.nan)
        kill = np.zeros((H, W), bool)
        for zn in self.zones:
            for v, b in zn.leaves():
                k = kind(v)
                if not k:
                    continue
                ia = int((b[0] - x0) / res)
                ib = max(int((b[0] + b[3] - x0) / res), ia + 1)
                ja = int((z1 - (b[2] + b[5])) / res)
                jb = max(int((z1 - b[2]) / res), ja + 1)
                if k == 'kill':
                    kill[ja:jb, ia:ib] = True
                else:
                    top[ja:jb, ia:ib] = np.fmax(top[ja:jb, ia:ib], b[1] + b[4])
        return x0, z1, top, kill

    def centerline(self, res=40):
        """the path through the level: [(x, z)] in world units, one point per `res` zone units of z from the
        start, at the middle of the walkable span (ground or pit) that continues the previous one. Where the
        path forks, it keeps to the span nearest the line so far."""
        import numpy as np
        x0, z1, top, kill = self.raster(res)
        walk = ~np.isnan(top) | kill
        out, prev = [], None
        for j in range(walk.shape[0]):
            cols = np.flatnonzero(walk[j])
            if not len(cols):
                continue
            spans = np.split(cols, np.flatnonzero(np.diff(cols) > 2) + 1)
            spans = [s for s in spans if len(s) >= 3] or spans
            mids = [(s[0] + s[-1]) / 2 for s in spans]
            m = mids[0] if prev is None else min(mids, key=lambda c: abs(c - prev))
            prev = m
            out.append((int((x0 + (m + 0.5) * res) * (1 << SHIFT)), int((z1 - (j + 0.5) * res) * (1 << SHIFT))))
        return out


_T = None


def get():
    """the level's terrain, parsed once per process"""
    global _T
    if _T is None:
        _T = Terrain()
    return _T


# ---- check: the terrain against what the game itself computed (RAM), offline ------------------------------------
# (x, y, z, the game's floor_y +0x184, where it was read). Pit facts are columns with no ground at all.
RAM_FLOORS = [
    (2073344, 1387511, 34188544, 1387520, 'level start, sand (crash_ram.json floor_y evidence; snapshot 1)'),
    (2036480, 1377328, 32804096, 1377336, 'snapshot 20, field 4774'),
    (2028288, 998931, 30864640, 998944, 'snapshot 23, field 4996'),
]
RAM_PITS = [
    (2089728, 31323392, 'floor_y read 0x80000001 (no floor) here while falling (crash_ram.json floor_y evidence)'),
    (2089728, 31513856, 'pit death, last ground z 31513856 (hazards.json): pit must start just ahead'),
    (2089728, 27620000, 'pit deaths around z 27.6M (run 20261215-002913)'),
]


def check(samples=()):
    """-> (ok, lines). samples: (x, y, z, on_ground, floor_y) from recorded game states, compared the same way"""
    T, out, ok = get(), [], True
    for x, y, z, f, where in RAM_FLOORS:
        got = T.floor(x, y, z)
        good = got is not None and got[1] == 'ground' and abs(got[0] - f) <= 256
        ok &= good
        out.append(f'{"ok  " if good else "FAIL"} floor at ({x}, {z}): terrain {got}, game {f}  [{where}]')
    for x, z, where in RAM_PITS:
        if 'start just ahead' in where:      # a kill-only column within 300000 ahead (-z)
            hit = next((z - d for d in range(0, 300000, 4096)
                        if not any(k == 'ground' for _, k in T.surfaces(x, z - d))), None)
            s = f'pit starts at z {hit}' if hit else T.surfaces(x, z)
            good = hit is not None
        else:
            s = T.surfaces(x, z)
            good = not any(k == 'ground' for _, k in s)
        ok &= good
        out.append(f'{"ok  " if good else "FAIL"} pit at ({x}, {z}): terrain surfaces {s}  [{where}]')
    n = exact = within = 0
    for x, y, z, g, f in samples:
        if not g or f is None or f < -10 ** 9:
            continue
        got = T.floor(x, y, z)
        n += 1
        d = abs(got[0] - f) if got else None
        exact += d is not None and d <= 256
        within += d is not None and d <= 41000
    if n:
        good = within == n
        ok &= good
        out.append(f'{"ok  " if good else "FAIL"} recorded on-ground states: terrain floor equals the game floor_y '
                   f'(within 1 zone unit) in {exact}/{n}, within 41000 (one cell; the game interpolates on '
                   f'slopes) in {within}/{n}')
    return ok, out


if __name__ == '__main__':
    import glob
    import json
    S = []
    for fn in glob.glob(os.path.join(HERE, '..', '..', 'observatory', 'bus', '*', 'events.jsonl')):
        for line in open(fn):
            try:
                st = json.loads(line).get('state')
            except ValueError:
                continue
            c = isinstance(st, dict) and st.get('level_id') == 9 and st.get('crash')
            if c and c.get('life') == 'alive' and c.get('height_above_floor') is not None:
                S.append((c['x'], c['y'], c['z'], c['on_ground'], c['y'] - c['height_above_floor']))
    good, lines = check(sorted(set(S)))
    print('\n'.join(lines))
    print('PASS' if good else 'FAIL')
