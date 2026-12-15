#!/usr/bin/env python3
"""Accelerated headless integration test for the emulator (no picture, fail-fast, faster than real time).

Boots the BIOS with a disc and checks, as the run streams, that the machine reaches each checkpoint of a
correct boot; any FAILFAST fault, missed checkpoint or stall fails the run immediately (process killed).
Prints one line per checkpoint or failure (meant for the Monitor tool) and exits 0 on PASS, 1 on FAIL.

usage: integration.py [--fields N] [--outdir DIR] [--bios PATH] [--disc PATH]

Checkpoints (field numbers measured on this BIOS + disc; windows leave room for timing-model changes):
  kernel       tty shows "PS-X Realtime Kernel"                 by field 20
  shell        tty shows "System ROM Version"                   by field 300
  sce_preroll  SCE sound pre-roll step (0x8003f080) runs        fields 100-400
  sce_loop     >=170 SCE loop steps (0x8003f19c), one per field
  logo         PlayStation-logo steps (0x8003f34c) run          by field 1200
  exec         tty shows "Execute !" (BIOS starts the game EXE) by field 1500
  audio        SPU output non-silent after the pre-roll
  no_stall     after the game starts, the sampled PC (every 60 fields) never stays inside one
               512-byte window for 1200 fields while the kernel prints nothing new, the display is not
               flipped and the picture does not change (a game idling in its VSync wait is not a stall)
  live_screen  after the game starts, the displayed picture (hashed every 60 fields) neither stays
               identical nor stays black for more than --frozen fields (default 900, 15 s)
  survive      reaches --fields without a FAILFAST fault or crash
"""
import argparse
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.join(HERE, '..', 'psx')
DEF_BIOS = os.path.join(HERE, '..', '..', 'BIOS', 'Sony PlayStation DTL-H1001 BIOS v2.0 (1995-05-07)(Sony)(US).bin')
DEF_DISC = '/private/tmp/claude-501/s/591495283247/scratchpad/disc/crash_pvd.bin'


def say(msg):
    print(msg, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fields', type=int, default=6000)
    ap.add_argument('--outdir', default=None)
    ap.add_argument('--bios', default=DEF_BIOS)
    ap.add_argument('--disc', default=DEF_DISC)
    ap.add_argument('--frozen', type=int, default=900)
    ap.add_argument('--render', action='store_true',
                    help='headless render: run the full picture pipeline (capture, encode, boot console), no window')
    a = ap.parse_args()
    out = a.outdir or f'/private/tmp/claude-501/s/591495283247/scratchpad/it_{int(time.time())}'
    os.makedirs(out, exist_ok=True)
    env = dict(os.environ, PSX_FAILFAST='1')
    env.pop('PSX_WINDOW', None)
    if a.render:
        env.pop('PSX_NORENDER', None)
    else:
        env['PSX_NORENDER'] = '1'
    say(f'MODE {"render" if a.render else "norender"} fields={a.fields}')
    t0 = time.time()
    p = subprocess.Popen([EMU, a.bios, a.disc, out, str(a.fields)], stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         env=env, text=True)
    tty_path, ticks_path = os.path.join(out, 'tty.txt'), os.path.join(out, 'ticks.txt')
    done = set()
    samples = []
    tty_len_at = {}
    failed = None

    def fail(why):
        nonlocal failed
        failed = why
        say(f'FAIL {why}')
        p.kill()

    def tty_text():
        try:
            return ''.join(chr(int(l.split()[2])) for l in open(tty_path))
        except (OSError, ValueError, IndexError):
            return ''

    def ticks():
        try:
            return [(int(f), pc) for f, pc, *_ in (l.split() for l in open(ticks_path))]
        except (OSError, ValueError):
            return []

    def check(field):
        txt = tty_text()
        tk = ticks()
        for name, ok, deadline in (
            ('kernel', 'PS-X Realtime Kernel' in txt, 20),
            ('shell', 'System ROM Version' in txt, 300),
            ('sce_preroll', any(pc == '8003f080' and 100 <= f <= 400 for f, pc in tk), 400),
            ('logo', any(pc == '8003f34c' for f, pc in tk), 1200),
            ('exec', 'Execute !' in txt, 1500),
        ):
            if name in done:
                continue
            if ok:
                done.add(name)
                say(f'PASS {name} (by field {field})')
            elif field > deadline:
                fail(f'{name}: not reached by field {deadline}')
                return
        if 'sce_loop' not in done and 'logo' in done:
            loop = sorted(f for f, pc in tk if pc == '8003f19c')
            run = best = 1
            for x, y in zip(loop, loop[1:]):
                run = run + 1 if y - x == 1 else 1
                best = max(best, run)
            if len(loop) and best >= 170:
                done.add('sce_loop')
                say(f'PASS sce_loop ({best} consecutive steps)')
            else:
                fail(f'sce_loop: longest run of consecutive SCE steps {best if loop else 0} < 170')
                return
        if 'audio' not in done and 'sce_preroll' in done:
            try:
                import numpy as np
                pre = next(f for f, pc in tk if pc == '8003f080')
                pcm = np.fromfile(os.path.join(out, 'audio.pcm'), dtype=np.int16)
                start = int(pre / 59.94 * 44100) * 2
                seg = pcm[start:start + 44100 * 2]
                if len(seg) >= 44100 * 2:
                    if np.abs(seg.astype(np.int32)).max() > 1000:
                        done.add('audio')
                        say('PASS audio (SCE chime present)')
                    else:
                        fail('audio: SPU silent during the SCE chime')
            except StopIteration:
                pass
        tty_len_at[field] = len(txt)

    screen = []  # (field, hash, black) after the game starts
    for line in p.stderr:
        m = re.match(r'frame (\d+) pc=([0-9a-f]+)(?: hash=([0-9a-f]+) black=(\d))?(?: flips=(\d+))?', line)
        if m and m.group(3) and 'exec' in done:
            field = int(m.group(1))
            screen.append((field, m.group(3), m.group(4) == '1'))
            span = [s for s in screen if s[0] > field - a.frozen]
            if field - screen[0][0] >= a.frozen and len(span) > 1:
                if all(s[2] for s in span):
                    fail(f'live_screen: picture black for {a.frozen} fields (fields {span[0][0]}-{field})')
                    break
                if len({s[1] for s in span}) == 1:
                    fail(f'live_screen: picture frozen for {a.frozen} fields (fields {span[0][0]}-{field}, '
                         f'hash {span[0][1]})')
                    break
        if line.startswith('FAILFAST'):
            fail(line.strip())
            break
        if m:
            field, pc = int(m.group(1)), int(m.group(2), 16)
            check(field)
            if failed:
                break
            if 'exec' in done:
                # a stall is the PC parked in one window AND no display flips AND an unchanged picture AND
                # no kernel output; a game idling in its VSync wait keeps flipping and drawing
                samples.append((field, pc, tty_len_at.get(field, 0), m.group(5), m.group(3)))
                last = samples[-21:]  # 20 intervals of 60 fields = 1200 fields
                if len(last) == 21 and max(s[1] for s in last) - min(s[1] for s in last) < 512 \
                        and last[0][2] == last[-1][2] and last[0][3] == last[-1][3] \
                        and len({s[4] for s in last}) == 1:
                    fail(f'no_stall: PC stuck near {last[-1][1]:08x} from field {last[0][0]} to {last[-1][0]}')
                    break
    rc = p.wait()
    if not failed:
        if rc != 0:
            fail(f'survive: emulator exited with code {rc}')
        else:
            check(a.fields + 10**9)  # anything unmet is now late
            if not failed:
                say(f'PASS survive ({a.fields} fields, {time.time() - t0:.1f}s wall, '
                    f'{a.fields / 59.94 / max(time.time() - t0, 1e-6):.1f}x real time)')
    say(f'RESULT {"FAIL" if failed else "PASS"} outdir={out}')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
