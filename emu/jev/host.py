#!/usr/bin/env python3
"""Start ONE emulator that stays running: boot, get to N. Sanity Beach, wait until Crash can move, save a
snapshot there ("level start"), and leave it paused. Players (live.py) attach to it and load that snapshot,
so no run has to boot the BIOS or go through the menus again. Writes data/host.json.

usage: host.py            (if a host is already running, it says so and exits)
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'tests', 'crash_memory'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'observatory'))
import obs  # noqa: E402
from crash_memory import read_state  # noqa: E402
from dbg_emu import DebugEmu  # noqa: E402

PSX = os.path.join(HERE, '..', 'psx')
WORK = '/private/tmp/claude-501/s/591495283247/scratchpad/jevhost'
HOST = os.path.join(HERE, 'data', 'host.json')
BOOT = ['0 none', '3400 start', '3410 none', '3800 cross', '3810 none']


def running():
    if not os.path.exists(HOST):
        return None
    h = json.load(open(HOST))
    if subprocess.run(['pgrep', '-f', f'{h["outdir"]} 100000000'], capture_output=True).returncode == 0:
        return h
    return None


def main():
    h = running()
    if h:
        print(f'host already running: session {os.path.basename(h["session"])}, level-start snapshot {h["snapshot"]}')
        return
    os.makedirs(WORK, exist_ok=True)
    boot = os.path.join(WORK, 'boot.txt')
    with open(boot, 'w') as f:
        f.write('\n'.join(BOOT) + '\n')
    bus = obs.Session('jev', 'Jev plays N. Sanity Beach')
    outdir = os.path.join(WORK, 'run')
    emu = DebugEmu(bus.dir, outdir, boot, PSX)
    emu.run_to(4500)
    while read_state(emu.ram()).get('crash', {}).get('life') != 'alive':
        emu.step(10)
    emu.pad('none')
    sid = emu.save('level start')
    json.dump({'session': bus.dir, 'outdir': emu.outdir, 'snapshot': sid, 'field': emu.field}, open(HOST, 'w'))
    bus.emit('checkpoint', f'Level start saved at field {emu.field} (snapshot {sid})', name='level start', ok=True)
    emu.s.close()                    # leave the emulator running, paused at the level start
    print(f'host ready: session {bus.id}, snapshot {sid} at field {emu.field}')


if __name__ == '__main__':
    main()
