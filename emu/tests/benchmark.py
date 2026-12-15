#!/usr/bin/env python3
"""Game benchmark: boots the BIOS + disc headless (accelerated, fail-fast), plays a scripted controller
input, and measures how the emulated game runs. Crash Bandicoot ships no benchmark or dev tools on this
disc, so the scenarios here are our own:

  attract   no input: title screen idles into the attract-mode cutscene/demo
  level1    START at the title, then into N. Sanity Beach, run forward (Up) with periodic jumps

Per 60-field window it reports the game's frame rate (display-buffer flips per second, from GP1(05)),
whether the picture is live, and fails fast on: FAILFAST faults, emulator exit != 0, picture black or
frozen for --frozen fields after the game starts. Prints FPS/PASS/FAIL/RESULT lines for the Monitor tool.

usage: benchmark.py [attract|level1] [--fields N] [--render] [--frozen F] [--outdir DIR]
"""
import argparse
import os
import re
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'observatory'))
import obs  # noqa: E402  observatory bus: text/data for agents, dashboard for humans
EMU = os.path.join(HERE, '..', 'psx')
BIOS = os.path.join(HERE, '..', '..', 'BIOS', 'Sony PlayStation DTL-H1001 BIOS v2.0 (1995-05-07)(Sony)(US).bin')
DISC = '/private/tmp/claude-501/s/591495283247/scratchpad/disc/crash_pvd.bin'

# field -> buttons. The title menu appears around field 3150 on this emulation; START is pressed
# after it is up, then right is held with a jump every ~50 fields once the level has loaded.
SCRIPTS = {
    'attract': ['0 none'],
    # Crash runs into the screen with Up; jump (cross) every ~50 fields to clear crates and gaps
    'level1': ['0 none', '3400 start', '3410 none', '3500 start', '3510 none'] +
              [line for f in range(4200, 20000, 50) for line in (f'{f} up+cross', f'{f + 8} up')],
}


def say(m):
    print(m, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('scenario', nargs='?', default='level1', choices=sorted(SCRIPTS))
    ap.add_argument('--fields', type=int, default=9000)
    ap.add_argument('--render', action='store_true')
    ap.add_argument('--frozen', type=int, default=900)
    ap.add_argument('--outdir')
    a = ap.parse_args()
    out = a.outdir or f'/private/tmp/claude-501/s/591495283247/scratchpad/bench_{a.scenario}_{int(time.time())}'
    os.makedirs(out, exist_ok=True)
    inp = os.path.join(out, 'input.txt')
    with open(inp, 'w') as f:
        f.write('\n'.join(SCRIPTS[a.scenario]) + '\n')
    env = dict(os.environ, PSX_FAILFAST='1', PSX_INPUT=inp)
    env.pop('PSX_WINDOW', None)
    if a.render:
        env.pop('PSX_NORENDER', None)
    else:
        env['PSX_NORENDER'] = '1'
    say(f'MODE {a.scenario} {"render" if a.render else "norender"} fields={a.fields} out={out}')
    bus = obs.Session('benchmark', f'{a.scenario}, {a.fields} fields, {"render" if a.render else "norender"}')
    env['PSX_OBS'] = bus.dir
    say(f'OBS session {bus.id}')
    t0 = time.time()
    p = subprocess.Popen([EMU, BIOS, DISC, out, str(a.fields)], stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         env=env, text=True)
    bus.set_child(p.pid)
    for line in SCRIPTS[a.scenario][:6]:
        f, b = line.split()
        if b != 'none':
            bus.emit('decision', f'Scripted input: hold {b.replace("+", " and ")} from field {f}', field=int(f),
                     buttons_held={k: 1 for k in b.split('+')})
    tty = os.path.join(out, 'tty.txt')
    started = None
    prev = None
    fps = []
    screen = []
    failed = None

    def game_started():
        try:
            return 'Execute !' in ''.join(chr(int(l.split()[2])) for l in open(tty))
        except (OSError, ValueError, IndexError):
            return False

    for line in p.stderr:
        if line.startswith('FAILFAST'):
            failed = line.strip()
            break
        m = re.match(r'frame (\d+) pc=([0-9a-f]+) hash=([0-9a-f]+) black=(\d) flips=(\d+)', line)
        if not m:
            continue
        field, h, black, flips = int(m.group(1)), m.group(3), m.group(4) == '1', int(m.group(5))
        if prev:
            rate = (flips - prev[1]) / ((field - prev[0]) / 59.94)
            if started is not None:
                fps.append((field, rate))
                say(f'FPS field {field} {rate:5.1f} fps{" black" if black else ""}')
                bus.emit('fps', f'Game running at {rate:.1f} fps at field {field}', field=field, fps=round(rate, 2),
                         black=black)
        prev = (field, flips)
        if started is None and game_started():
            started = field
            say(f'PASS game started (by field {field})')
            bus.emit('checkpoint', f'The BIOS started the game (by field {field})', name='game started', ok=True,
                     field=field)
        if started is not None:
            screen.append((field, h, black))
            span = [s for s in screen if s[0] > field - a.frozen]
            if field - started >= a.frozen and len(span) > 1:
                if all(s[2] for s in span):
                    failed = f'picture black for {a.frozen} fields ({span[0][0]}-{field})'
                    break
                if len({s[1] for s in span}) == 1:
                    failed = f'picture frozen for {a.frozen} fields ({span[0][0]}-{field})'
                    break
    if failed:
        p.kill()
    rc = p.wait()
    if not failed and rc != 0:
        failed = f'emulator exited with code {rc}'
    if not failed and started is None:
        failed = 'game never started'
    live = [r for f, r in fps if r > 0]
    wall = time.time() - t0
    if live:
        say(f'STATS fps median {statistics.median(live):.1f} min {min(live):.1f} max {max(live):.1f} '
            f'over {len(live)} windows; {a.fields} fields in {wall:.1f}s wall ({a.fields / 59.94 / wall:.1f}x real time)')
    say(f'FAIL {failed}' if failed else f'PASS {a.scenario} ran {a.fields} fields without a crash')
    say(f'RESULT {"FAIL" if failed else "PASS"} out={out}')
    if failed:
        bus.emit('fail', f'Benchmark failed: {failed}', reason=failed)
    bus.emit('checkpoint', f'{a.scenario}: {"failed: " + failed if failed else f"ran {a.fields} fields without a crash"}',
             name='survive', ok=not failed)
    bus.emit('result', f'{a.scenario} {"FAIL" if failed else "PASS"}'
             + (f'; median {statistics.median(live):.1f} fps' if live else ''), ok=not failed,
             fps_median=statistics.median(live) if live else None)
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
