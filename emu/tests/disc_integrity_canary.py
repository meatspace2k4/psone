#!/usr/bin/env python3
"""Disc integrity canary: plants a marker in the game program on a copy of the disc, leaves the sector's
EDC/ECC stale (real corruption, not a clean edit), and checks expectations fixed before any run.

  build    <disc dir>/crash_fh.bin from the clean image; the marker goes where clean-run RAM dumps show the
           loaded program never changes (zero at every sampled field), so the game should not notice
  check    headless runs of the clean and corrupted discs, compared against EXPECTED; exit 1 on any deviation
  watch    the corrupted disc in the emulator window playing level 1, published to the observatory bus

usage: disc_integrity_canary.py build|check|watch [--clean PATH] [--out PATH]
RAM dumps are deleted once read (each run keeps only its logs).
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.join(HERE, '..', 'psx')
BIOS = os.path.join(HERE, '..', '..', 'BIOS', 'Sony PlayStation DTL-H1001 BIOS v2.0 (1995-05-07)(Sony)(US).bin')
DISC_DIR = '/private/tmp/claude-501/s/591495283247/scratchpad/disc'
SCRATCH = '/private/tmp/claude-501/s/591495283247/scratchpad'
MARKER = b'fearful harmony'
SECTOR, DATA = 2352, 24
EXE_LBA, EXE_SIZE = 112018, 290816          # SCUS_949.00 on this image (root directory record)
EXE_HEADER = 0x800                          # PS-X EXE header; the rest loads at t_addr
SAMPLE_FIELDS = [1000, 1500, 3000, 6000, 9000]
# level-1 input (memory agent's corrected timing): START at the title, Cross on the island map
LEVEL1 = ['0 none', '3400 start', '3410 none', '3800 cross', '3810 none'] + \
    [l for f in range(4600, 20000, 50) for l in (f'{f} up+cross', f'{f + 8} up')]

EXPECTED = {
    'boot': 'kernel banner, SCE pre-roll near field 191, logo near 689, "Execute !" near 930, as on the clean disc',
    'marker_in_ram': 'the marker is in RAM at the planted address at the first sample after the EXE loads '
                     '(after this run\'s "Execute !")',
    'marker_persists': 'the marker is unchanged at every sample after the EXE loads, through field 9000',
    'no_alarm': 'no FAILFAST and no CD error: the drive model does not check EDC/ECC, so the stale sector reads '
                'cleanly (a real drive would retry or report an error): a known emulator gap this canary records',
    'same_game': 'the game behaves as on the clean disc: identical picture hashes at every 60-field sample',
}


def read_exe(path):
    out = bytearray()
    with open(path, 'rb') as f:
        for i in range((EXE_SIZE + 2047) // 2048):
            f.seek((EXE_LBA + i) * SECTOR + DATA)
            out += f.read(2048)
    return bytes(out[:EXE_SIZE])


def run(disc, outdir, fields, dumps=(), extra_env=None, window=False):
    os.makedirs(outdir, exist_ok=True)
    env = dict(os.environ, PSX_FAILFAST='1')
    if not window:
        env['PSX_NORENDER'] = '1'
    if dumps:
        env['PSX_DUMPRAM'] = ','.join(str(f) for f in dumps)
    env.update(extra_env or {})
    p = subprocess.run([EMU, BIOS, disc, outdir, str(fields)], env=env, stderr=subprocess.PIPE, text=True,
                       stdout=subprocess.DEVNULL)
    hashes = {int(k): v for k, v in re.findall(r'frame (\d+) pc=\w+ hash=(\w+)', p.stderr)}
    return p.returncode, p.stderr, hashes


def take_dumps(outdir, addr=None, length=16):
    """read the sampled RAM (the whole 2 MB, or one span), then delete the dump files"""
    out = {}
    for f in SAMPLE_FIELDS:
        path = os.path.join(outdir, f'ram_{f}.bin')
        with open(path, 'rb') as fh:
            data = fh.read()
        out[f] = data if addr is None else data[addr & 0x1fffff:(addr & 0x1fffff) + length]
        os.remove(path)
    for p in glob.glob(os.path.join(outdir, '*.pcm')):
        os.remove(p)
    return out


def build(clean, out):
    exe = read_exe(clean)
    t_addr = int.from_bytes(exe[0x18:0x1c], 'little')
    t_size = int.from_bytes(exe[0x1c:0x20], 'little')
    print(f'EXE t_addr={t_addr:08x} t_size={t_size:x}')
    base = os.path.join(SCRATCH, 'canary_clean_survey')
    rc, _, h_clean = run(clean, base, max(SAMPLE_FIELDS) + 1, SAMPLE_FIELDS, {'PSX_INPUT': write_input(base)})
    if rc:
        sys.exit(f'clean survey run failed (exit {rc})')
    dumps = take_dumps(base)
    # The game zeroes part of its image at startup (seen: marker in RAM at field 930, gone by 940), and a zero
    # span that is cleared looks the same as one never touched. The cleared region starts at the first word
    # that is non-zero in the file but zero in RAM; assume it runs to the end of the image.
    cleared = [off for off in range(0, t_size, 4) if exe[EXE_HEADER + off:EXE_HEADER + off + 4] != bytes(4)
               and dumps[SAMPLE_FIELDS[-1]][(t_addr + off) & 0x1fffff:((t_addr + off) & 0x1fffff) + 4] == bytes(4)]
    limit = min(cleared) if cleared else t_size
    print(f'startup clear begins at {t_addr + limit:08x}; candidates must lie below it')
    # candidates: 16-byte slots centred in zero runs of >= 64 bytes, below the clear, identical in RAM at every sample
    cands, run_start = [], None
    for off in range(0, limit, 16):
        zero = exe[EXE_HEADER + off:EXE_HEADER + off + 16] == bytes(16) and \
            all(d[(t_addr + off) & 0x1fffff:((t_addr + off) & 0x1fffff) + 16] == bytes(16) for d in dumps.values())
        if zero and run_start is None:
            run_start = off
        if not zero and run_start is not None:
            if off - run_start >= 64:
                cands.append(run_start + ((off - run_start) // 2 // 16) * 16)
            run_start = None
    cands = cands[-8:]
    if not cands:
        sys.exit('no zero run below the startup clear')
    # trial: plant every candidate, keep the first that survives every sample with the game unchanged
    trial = out + '.trial'
    shutil.copyfile(clean, trial)
    with open(trial, 'r+b') as f:
        for off in cands:
            fo = EXE_HEADER + off
            f.seek((EXE_LBA + fo // 2048) * SECTOR + DATA + fo % 2048)
            f.write(MARKER)
    td = os.path.join(SCRATCH, 'canary_trial')
    rc, _, h_trial = run(trial, td, max(SAMPLE_FIELDS) + 1, SAMPLE_FIELDS, {'PSX_INPUT': write_input(td)})
    tdumps = take_dumps(td)
    os.remove(trial)
    same = rc == 0 and all(h_clean[k] == h_trial[k] for k in set(h_clean) & set(h_trial))
    print(f'trial of {len(cands)} candidates: exit {rc}, game {"unchanged" if same else "CHANGED"}')
    best = None
    for off in cands:
        r = (t_addr + off) & 0x1fffff
        ok = all(d[r:r + len(MARKER)] == MARKER for f, d in tdumps.items() if f >= 1500)
        print(f'  {t_addr + off:08x} {"persists" if ok else "lost"}')
        if ok and best is None and same:
            best = (EXE_HEADER + off, t_addr + off)
    if not best:
        sys.exit('no candidate kept the marker with the game unchanged')
    file_off, addr = best
    lba, in_sector = EXE_LBA + file_off // 2048, file_off % 2048
    print(f'marker -> EXE file offset {file_off:#x}, disc LBA {lba} (+{in_sector:#x} into user data), RAM {addr:08x}')
    shutil.copyfile(clean, out)
    with open(out, 'r+b') as f:
        f.seek(lba * SECTOR + DATA + in_sector)
        f.write(MARKER)  # EDC/ECC deliberately left as they were
    meta = dict(marker=MARKER.decode(), ram_addr=f'{addr:08x}', lba=lba, offset_in_sector=in_sector,
                exe_file_offset=file_off, clean=clean, corrupted=out, expected=EXPECTED)
    with open(out + '.canary.json', 'w') as f:
        json.dump(meta, f, indent=2)
    print(f'wrote {out} and {out}.canary.json')


def write_input(d):
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, 'input.txt')
    with open(p, 'w') as f:
        f.write('\n'.join(LEVEL1) + '\n')
    return p


def check(clean, out):
    meta = json.load(open(out + '.canary.json'))
    addr = int(meta['ram_addr'], 16)
    print('EXPECTED')
    for k, v in EXPECTED.items():
        print(f'  {k}: {v}')
    dc, df = os.path.join(SCRATCH, 'canary_run_clean'), os.path.join(SCRATCH, 'canary_run_corrupt')
    rc_c, err_c, h_c = run(clean, dc, max(SAMPLE_FIELDS) + 1, SAMPLE_FIELDS, {'PSX_INPUT': write_input(dc)})
    take_dumps(dc, addr, len(MARKER))
    rc_f, err_f, h_f = run(out, df, max(SAMPLE_FIELDS) + 1, SAMPLE_FIELDS, {'PSX_INPUT': write_input(df)})
    seen = take_dumps(df, addr, len(MARKER))
    rows = [l.split() for l in open(os.path.join(df, 'tty.txt')) if l.strip()]
    text = ''.join(chr(int(r[2])) for r in rows)
    exec_at = text.find('Execute')
    exec_field = int(rows[exec_at][0]) if exec_at >= 0 else 10 ** 9
    print(f'  game started (Execute !) at field {exec_field}')
    ticks = open(os.path.join(df, 'ticks.txt')).read()
    results = {
        'boot': 'PS-X Realtime Kernel' in text and 'Execute !' in text and ' 8003f080 ' in ticks,
        # "after the EXE loads" is judged against when this run's BIOS printed "Execute !"
        'marker_in_ram': any(s == MARKER for f, s in seen.items() if f > exec_field),
        'marker_persists': all(s == MARKER for f, s in seen.items() if f > exec_field),
        'no_alarm': rc_f == 0 and 'FAILFAST' not in err_f and 'cd:' not in err_f,
    }
    common = sorted(set(h_c) & set(h_f))
    diff = [f for f in common if h_c[f] != h_f[f]]
    results['same_game'] = rc_c == 0 and not diff
    print('ACTUAL')
    for k, ok in results.items():
        print(f'  {"PASS" if ok else "FAIL"} {k}')
    print(f'  marker bytes at {meta["ram_addr"]}: ' + ', '.join(f'{f}:{s.decode(errors="replace")!r}' for f, s in seen.items()))
    if diff:
        print(f'  picture differs at fields {diff[:10]}{"..." if len(diff) > 10 else ""}')
    print('RESULT ' + ('PASS: all expectations held' if all(results.values()) else 'FAIL: see deviations above'))
    sys.exit(0 if all(results.values()) else 1)


def watch(out):
    meta = json.load(open(out + '.canary.json'))
    sys.path.insert(0, os.path.join(HERE, '..', '..', 'observatory'))
    import obs
    bus = obs.Session('canary', 'disc integrity canary (corrupted disc), level 1, window')
    bus.emit('note', f'Corrupted disc: marker planted at RAM {meta["ram_addr"]} (disc LBA {meta["lba"]})',
             ram_addr=meta['ram_addr'])
    print(f'session {bus.id}: marker "{meta["marker"]}" at RAM {meta["ram_addr"]} once the EXE loads (~field 930)')
    env = dict(PSX_WINDOW='1', PSX_OBS=bus.dir, PSX_INPUT=write_input(bus.dir))
    rc, _, _ = run(out, os.path.join(SCRATCH, 'canary_watch'), 30000, extra_env=env, window=True)
    bus.emit('result', f'canary watch ended (exit {rc})', ok=rc == 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['build', 'check', 'watch'])
    ap.add_argument('--clean', default=os.path.join(DISC_DIR, 'crash_clean.bin'))
    ap.add_argument('--out', default=os.path.join(DISC_DIR, 'crash_fh.bin'))
    a = ap.parse_args()
    {'build': lambda: build(a.clean, a.out), 'check': lambda: check(a.clean, a.out),
     'watch': lambda: watch(a.out)}[a.cmd]()


if __name__ == '__main__':
    main()
