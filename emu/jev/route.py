#!/usr/bin/env python3
"""The route through N. Sanity Beach, worked out before play from the level's terrain (terrain.py) and Crash's
measured movement: for every pit and every step along the path, where to take off and how long to hold jump.

Path: terrain.centerline(), a point every 10240 world units of z; s is the distance along it.
Walking it: Crash stays on the ground while the next floor is at most STEP_UP above him (slopes) or anywhere
below him (he drops down). Anything else is a hazard: a pit (no ground, or only the kill floor) or a step (ground
higher than STEP_UP).
For each hazard, every take-off point in the 700000 before it is simulated frame by frame with the measured jump
(SIM): blocked if his feet meet ground higher than them, failed if he comes down on the kill floor or nothing,
good if he lands on ground beyond the hazard. The take-off window is the run of good take-off points nearest the
hazard; the executor jumps at its middle.

Measured on the host (snapshot 1, one run, 2026-12-15; the game moves Crash once every 2 fields = 1 frame):
  run: speed +2048 per frame up to 18432 per frame
  jump: +35700 the first frame; then gravity 2976 per frame while jump is held, 4515 per frame once released;
        held from take-off: apex +241k on frame 13, back at take-off height after ~26 frames, ~480k forward;
        tapped (1 frame): apex +159k, lands after ~17 frames, ~313k forward.

usage: route.py            writes data/route.json and prints the table
"""
import json
import math
import os

import terrain

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTE_PATH = os.path.join(HERE, 'data', 'route.json')

RUN_MAX, RUN_ACCEL = 18432, 2048          # per frame
JUMP_V0, G_HELD, G_FREE = 35700, 2976, 4515
FALL_MAX = 60000                          # cap on falling speed per frame (not measured beyond 36550)
STEP_UP = 45000                           # highest rise walked without jumping (slopes rise <= 29000 per cell)
FEET_REACH = 20000                        # landing: ground this far above the feet still catches him
BODY = 30000                              # half his depth: ground this far ahead blocks him
HEIGHT = 170000                           # his height (crash_ram.json pos_y evidence)
LOOK_BACK = 700000                        # take-off points tried before a hazard
HOLDS = (99, 13, 8, 4, 1)                 # frames jump is held, tried in this order (99 = until he lands)
MAX_FRAMES = 70


class Path:
    def __init__(self, T):
        self.T = T
        self.pts = T.centerline()
        self.s = [0.0]
        for (x0, z0), (x1, z1) in zip(self.pts, self.pts[1:]):
            self.s.append(self.s[-1] + math.hypot(x1 - x0, z1 - z0))

    def at(self, s):
        """(x, z) on the line at distance s"""
        i = max(0, min(len(self.s) - 2, self._index(s)))
        f = (s - self.s[i]) / max(self.s[i + 1] - self.s[i], 1)
        (x0, z0), (x1, z1) = self.pts[i], self.pts[i + 1]
        return x0 + f * (x1 - x0), z0 + f * (z1 - z0)

    def _index(self, s):
        lo, hi = 0, len(self.s) - 1
        while lo < hi - 1:
            m = (lo + hi) // 2
            if self.s[m] <= s:
                lo = m
            else:
                hi = m
        return lo

    def project(self, x, z, near=None):
        """distance along the line of the point nearest (x, z); `near` (an s) limits the search to +-1.5M"""
        best, bs = None, 0.0
        for i, (px, pz) in enumerate(self.pts):
            if near is not None and abs(self.s[i] - near) > 1500000:
                continue
            d = (px - x) ** 2 + (pz - z) ** 2
            if best is None or d < best:
                best, bs = d, self.s[i]
        return bs

    def ground(self, s, y):
        """the floor on the line at s for someone at height y: (top, kind) or None"""
        x, z = self.at(s)
        return self.T.floor(x, y, z, reach=FEET_REACH)


def simulate(path, s0, y0, hold, v0=RUN_MAX):
    """a jump from s0 at feet height y0, holding jump for `hold` frames, running forward along the line.
    -> ('land', s, y, frames) | ('blocked', s, y, frames) | ('kill', s, y, frames) | ('none', ...)"""
    s, y, vy, v = s0, y0, JUMP_V0, v0
    for f in range(1, MAX_FRAMES):
        v = min(RUN_MAX, v + RUN_ACCEL)
        x, z = path.at(s + v + BODY)
        if path.T.blocks(x, z, y + 2000, y + HEIGHT) is not None:
            return 'blocked', s, y, f        # a riser or wall in front of him: he stops against it
        s += v
        y += vy
        vy = max(-FALL_MAX, vy - (G_HELD if f < hold else G_FREE))
        if vy < 0:
            g = path.ground(s, y - vy)
            if g is None:
                continue
            if y <= g[0]:
                return ('land' if g[1] == 'ground' else 'kill'), s, g[0], f
    return 'none', s, y, MAX_FRAMES


DIRS = {'up': (0, -1), 'down': (0, 1), 'left': (-1, 0), 'right': (1, 0),
        'up+left': (-0.7071, -0.7071), 'up+right': (0.7071, -0.7071)}


def simulate_xz(T, x, z, y, d, hold, v0=RUN_MAX):
    """a jump from (x, z) at feet height y, moving in d-pad direction `d` (DIRS) and holding jump `hold` frames.
    -> ('land' | 'kill' | 'blocked' | 'none', x, z, y, frames)"""
    ux, uz = DIRS[d]
    vy, v = JUMP_V0, v0
    for f in range(1, MAX_FRAMES):
        v = min(RUN_MAX, v + RUN_ACCEL)
        if T.blocks(x + ux * (v + BODY), z + uz * (v + BODY), y + 2000, y + HEIGHT) is not None:
            return 'blocked', x, z, y, f
        x, z, y = x + ux * v, z + uz * v, y + vy
        vy = max(-FALL_MAX, vy - (G_HELD if f < hold else G_FREE))
        if vy < 0:
            g = T.floor(x, y - vy, z, reach=FEET_REACH)
            if g is not None and y <= g[0]:
                return ('land' if g[1] == 'ground' else 'kill'), x, z, g[0], f
    return 'none', x, z, y, MAX_FRAMES


def run_up_speed(T, x, z, y, d, cell):
    """speed at take-off after running in direction d across the same floor behind (x, z): 2048 per frame
    per frame of run-up, at most RUN_MAX"""
    ux, uz = DIRS[d]
    dist = 0
    while dist < 400000:
        g = T.floor(x - ux * (dist + cell), y + STEP_UP, z - uz * (dist + cell), reach=0)
        if g is None or g[1] != 'ground' or abs(g[0] - y) > STEP_UP:
            break
        dist += cell
    v, travelled = 0, 0
    while travelled < dist and v < RUN_MAX:
        v += RUN_ACCEL
        travelled += v
    return min(RUN_MAX, max(v, RUN_ACCEL))


def plan_area(T, box, start, goal_z, cell=20480, robust=12000):
    """a way through a box (x0, x1, z_hi, z_lo) from start (x, z, y) to any ground with z <= goal_z, by walking
    between neighbouring cells (rise <= STEP_UP) and jumps in DIRS, each jump checked with simulate_xz from its
    take-off and from take-offs `robust` before and after it along its direction (all three must land on the
    same floor). Fewest jumps, then shortest. -> [step], each {'move': 'walk'|'jump', ...}"""
    import heapq
    x0, x1, zh, zl = box

    def key(x, z, y):
        return (int((x - x0) // cell), int((zh - z) // cell), int(y // 8192))

    def center(i, j):
        return x0 + (i + 0.5) * cell, zh - (j + 0.5) * cell

    def node_at(x, z, y):
        g = T.floor(x, y, z, reach=FEET_REACH)
        if g is None or g[1] != 'ground':
            return None
        return key(x, z, g[0]), g[0]

    s0 = node_at(start[0], start[1], start[2])
    dist, prev = {s0[0]: 0}, {}
    info = {s0[0]: (start[0], start[1], s0[1])}
    pq = [(0, s0[0])]
    goal = None
    while pq:
        c, k = heapq.heappop(pq)
        if c > dist.get(k, 1e18):
            continue
        x, z, y = info[k]
        if z <= goal_z:
            goal = k
            break
        i, j = k[0], k[1]
        edges = []
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                if di == dj == 0:
                    continue
                cx, cz = center(i + di, j + dj)
                if not (x0 <= cx < x1 and zl <= cz <= zh):
                    continue
                g = T.floor(cx, y + STEP_UP, cz, reach=0)
                if g and g[1] == 'ground' and T.blocks(cx, cz, y + STEP_UP, y + HEIGHT) is None:
                    edges.append((1, 'walk', None, (cx, cz, g[0])))
        for d in DIRS:
            ux, uz = DIRS[d]
            for v0 in sorted({run_up_speed(T, x, z, y, d, cell), 0}, reverse=True):
                for hold in (99, 8, 1):
                    r = simulate_xz(T, x, z, y, d, hold, v0)
                    if r[0] != 'land' or abs(r[3] - y) <= STEP_UP or not (x0 <= r[1] < x1 and zl <= r[2] <= zh):
                        continue              # only jumps that reach another floor inside the box
                    ok = all((lambda q: q[0] == 'land' and abs(q[3] - r[3]) < 2000)(
                        simulate_xz(T, x + ux * o, z + uz * o, y, d, hold, v0)) for o in (-robust, robust))
                    if ok:
                        edges.append((1000, 'jump', (d, v0, r[4], hold), (r[1], r[2], r[3])))
        for w, move, how, (nx, nz, ny) in edges:
            nk = key(nx, nz, ny)
            if c + w < dist.get(nk, 1e18):
                dist[nk] = c + w
                prev[nk] = (k, move, how, (x, z, y))
                info[nk] = (center(nk[0], nk[1])[0], center(nk[0], nk[1])[1], ny) if move == 'walk' else (nx, nz, ny)
                heapq.heappush(pq, (c + w, nk))
    plan_area.reached = info                  # every floor reached, for a report when there is no way
    if goal is None:
        return None
    steps, k = [], goal
    while k in prev:
        pk, move, how, frm = prev[k]
        steps.append({'move': move, 'from': [round(v) for v in frm], 'to': [round(v) for v in info[k]],
                      **({'dir': how[0], 'v0': how[1], 'frames': how[2], 'hold': how[3]} if how else {})})
        k = pk
    return steps[::-1]


def walk(path, ds=4096):
    """the hazards along the line: [{'s', 'kind', 'height', ...}], from the start to the end"""
    end = path.s[-1]
    x, z = path.at(0)
    g = path.T.floor(x, 10 ** 8, z)
    h = g[0]
    s, out = 0.0, []
    while s < end - ds:
        g = path.ground(s + ds, h + STEP_UP)
        if g and g[1] == 'ground':
            h = g[0]
            s += ds
            continue
        # a hazard starts at s + ds: find where ground continues
        hz = {'s': s, 'from_y': h}
        up = path.ground(s + ds, 10 ** 8)
        if up and up[1] == 'ground':
            hz.update(kind='step', to_y=up[0], rise=up[0] - h)
        else:
            e = s + ds
            while e < end and not ((lambda q: q and q[1] == 'ground')(path.ground(e, h + 400000))):
                e += ds
            hz.update(kind='pit', width=e - s, to_y=(path.ground(e, h + 400000) or (None,))[0])
        out.append(hz)
        # continue past it: plan the jump, then carry on from where it lands
        plan_jump(path, hz)
        if hz.get('land_s') is None:
            hz['note'] = 'no take-off clears it'
            # carry on along the line on top of whatever is there, to list what follows
            e = s + ds
            while e < end and not ((lambda q: q and q[1] == 'ground')(path.ground(e, 10 ** 8))):
                e += ds
            s, h = e, path.ground(e, 10 ** 8)[0] if e < end else h
            continue
        s, h = hz['land_s'], hz['land_y']
    return out


def plan_jump(path, hz):
    """the take-off window for a hazard: tries take-off points before it with each hold length"""
    for hold in HOLDS:
        good = []
        t = hz['s']
        while t > max(0.0, hz['s'] - LOOK_BACK):
            g = path.ground(t, hz['from_y'] + STEP_UP)
            if not g or g[1] != 'ground':
                break
            r = simulate(path, t, g[0], hold)
            if r[0] == 'land' and r[1] > hz['s'] + 4096:
                good.append((t, r))
            elif good:
                break                         # the run of good take-offs nearest the hazard has ended
            t -= 4096
        if good:
            a, b = good[-1][0], good[0][0]
            mid = min(good, key=lambda gr: abs(gr[0] - (a + b) / 2))
            hz.update(hold=hold, window=[a, b], takeoff=mid[0], land_s=mid[1][1], land_y=mid[1][2],
                      frames=mid[1][3])
            return hz
    return hz


def build():
    path = Path(terrain.get())
    items = walk(path)
    for i, hz in enumerate(items):
        hz['i'] = i
        if hz.get('takeoff') is not None:
            hz['takeoff_xz'] = [round(v) for v in path.at(hz['takeoff'])]
        hz['edge_xz'] = [round(v) for v in path.at(hz['s'])]
    return path, items


def main():
    path, items = build()
    os.makedirs(os.path.dirname(ROUTE_PATH), exist_ok=True)
    json.dump({'line': path.pts, 'items': items}, open(ROUTE_PATH, 'w'))
    print(f'line {len(path.pts)} points, {path.s[-1] / 1e6:.2f}M long; {len(items)} hazards')
    for hz in items:
        what = f'pit {hz["width"] / 1000:.0f}k wide' if hz['kind'] == 'pit' else f'step {hz["rise"] / 1000:+.0f}k'
        if hz.get('takeoff') is not None:
            how = (f'hold {hz["hold"]:2d}  take off s {hz["takeoff"] / 1000:7.0f}k (window {hz["window"][0] / 1000:.0f}k-'
                   f'{hz["window"][1] / 1000:.0f}k, {(hz["window"][1] - hz["window"][0]) / 1000:.0f}k wide)  lands '
                   f'{(hz["land_s"] - hz["s"]) / 1000:+.0f}k past the edge at y {hz["land_y"] / 1000:.0f}k')
        else:
            how = 'NO TAKE-OFF CLEARS IT'
        print(f'{hz["i"]:3d} s {hz["s"] / 1000:7.0f}k  z {hz["edge_xz"][1] / 1e6:6.3f}M  {what:16s} {how}')


if __name__ == '__main__':
    main()
