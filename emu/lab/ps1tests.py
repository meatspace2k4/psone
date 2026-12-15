#!/usr/bin/env python3
"""Run JaCzekanski/ps1-tests executables through the BIOS (PSX_EXE sideload, no disc) and compare with the
hardware references shipped with them: psx.log (kernel tty text) and/or vram.png (VRAM, 15-bit).

usage: ps1tests.py [--fields N] [--out DIR] [filter...]
Prints one line per test: PASS/FAIL/DIFF/CRASH name detail."""
import argparse, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.join(HERE, '..', 'psx')
BIOS = os.path.join(HERE, '..', '..', 'BIOS', 'Sony PlayStation DTL-H1001 BIOS v2.0 (1995-05-07)(Sony)(US).bin')
TESTS = '/private/tmp/claude-501/s/591495283247/scratchpad/dl/ps1tests'


def tty(path):
    try:
        return ''.join(chr(int(l.split()[2])) for l in open(path))
    except OSError:
        return ''


def norm(s):
    return [l.rstrip() for l in s.replace('\r', '').split('\n') if l.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fields', type=int, default=900)
    ap.add_argument('--out', default='/private/tmp/claude-501/s/591495283247/scratchpad/pt')
    ap.add_argument('--disc', default='-', help='disc image for the cdrom tests (default: none)')
    ap.add_argument('filter', nargs='*')
    a = ap.parse_args()
    import numpy as np
    from PIL import Image
    for root, _, files in sorted(os.walk(TESTS)):
        for exe in sorted(f for f in files if f.endswith('.exe')):
            name = os.path.relpath(os.path.join(root, exe), TESTS)
            if 'tools' in name or (a.filter and not any(f in name for f in a.filter)):
                continue
            out = os.path.join(a.out, name.replace('/', '_'))
            os.makedirs(out, exist_ok=True)
            env = dict(os.environ, PSX_NORENDER='1', PSX_FAILFAST='1', PSX_EXE=os.path.join(root, exe),
                       PSX_VRAMDUMP=os.path.join(out, 'vram.bin'))
            if name.startswith('cpu/'):  # these provoke exceptions and odd accesses on purpose
                del env['PSX_FAILFAST']
            try:
                p = subprocess.run(['nice', '-n', '15', EMU, BIOS, a.disc, out, str(a.fields)], env=env, capture_output=True, text=True,
                                   timeout=600)
                rc, err = p.returncode, p.stderr
            except subprocess.TimeoutExpired:
                rc, err = -1, 'timeout'
            ff = [l for l in err.split('\n') if l.startswith('FAILFAST')]
            res = []
            if rc != 0:
                res.append(f'CRASH rc={rc} {ff[0] if ff else ""}')
            text = tty(os.path.join(out, 'tty.txt'))
            open(os.path.join(out, 'tty_text.txt'), 'w').write(text)
            ref_log = os.path.join(root, 'psx.log')
            if os.path.exists(ref_log) and not exe.startswith(('movie', 'frame')):
                ref = norm(open(ref_log, errors='replace').read())
                got = norm(text)
                # the reference log starts with the test's own output; align on its first line
                if ref and ref[0] in got:
                    got = got[got.index(ref[0]):]
                bad = [i for i in range(len(ref)) if i >= len(got) or got[i] != ref[i]]
                res.append(f'log {len(ref) - len(bad)}/{len(ref)} lines' + (
                    f' first diff line {bad[0]}: want {ref[bad[0]]!r} got {got[bad[0]] if bad[0] < len(got) else None!r}'
                    if bad else ''))
                ok_log = not bad
            else:
                ok_log = True
            ref_png = os.path.join(root, 'vram.png')
            ok_vram = True
            if os.path.exists(ref_png) and os.path.exists(os.path.join(out, 'vram.bin')):
                v = np.fromfile(os.path.join(out, 'vram.bin'), dtype='<u2').reshape(512, 1024)
                rgb = np.stack([(v & 31), (v >> 5) & 31, (v >> 10) & 31], -1).astype(np.int32)
                ref = (np.asarray(Image.open(ref_png).convert('RGB')).astype(np.int32) >> 3)
                diff = np.any(rgb != ref, -1)
                n = int(diff.sum())
                ok_vram = n == 0
                img = np.zeros((512, 1024, 3), np.uint8)
                img[..., 0] = diff * 255
                img[..., 1] = (rgb.sum(-1) * 255 // 93).astype(np.uint8) // 2
                Image.fromarray(img).save(os.path.join(out, 'diff.png'))
                Image.fromarray((rgb * 8).astype(np.uint8)).save(os.path.join(out, 'got.png'))
                if n:
                    ys, xs = np.nonzero(diff)
                    res.append(f'vram {n} px differ in x {xs.min()}-{xs.max()} y {ys.min()}-{ys.max()}')
                else:
                    res.append('vram exact')
            for junk in ('vram.bin', 'audio.pcm'):  # disk budget: dumps are read once, then dropped
                try:
                    os.remove(os.path.join(out, junk))
                except OSError:
                    pass
            status = 'PASS' if rc == 0 and ok_log and ok_vram else ('CRASH' if rc != 0 else 'DIFF')
            print(f'{status} {name} ' + '; '.join(res), flush=True)


if __name__ == '__main__':
    main()
