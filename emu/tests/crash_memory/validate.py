#!/usr/bin/env python3
"""Validate crash_memory.read_state against known situations in Crash Bandicoot (USA).

Runs the emulator headless (PSX_NORENDER=1) on five scripted pad inputs, dumps main RAM at chosen fields,
reads each dump into memory and deletes it at once, then checks read_state against what the run is known
to show at that field (established from rendered contact sheets of the same inputs; see NOTES.md).

usage: validate.py [--emu PATH] [--bios PATH] [--disc PATH] [--work DIR] [--show]
Exit 0 when every check passes. --show prints every state read.
"""
import argparse
import concurrent.futures as cf
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ['CRASH_MEMORY_VALIDATING'] = '1'   # lets crash_memory import before a validation record exists
import crash_memory  # noqa: E402
from crash_memory import read_state  # noqa: E402

EMU = os.path.join(HERE, '..', '..', 'psx')
BIOS = os.path.join(HERE, '..', '..', '..', 'BIOS', 'Sony PlayStation DTL-H1001 BIOS v2.0 (1995-05-07)(Sony)(US).bin')
DISC = '/private/tmp/claude-501/s/591495283247/scratchpad/disc/crash_pvd.bin'
WORK = '/private/tmp/claude-501/s/591495283247/scratchpad'

BOOT = ['0 none', '3400 start', '3410 none', '3800 cross', '3810 none']   # title START, map CROSS -> N. Sanity Beach
SPAWN = (2073344, 1387511, 34188544)


def run(name, script, fields, a):
    out = tempfile.mkdtemp(prefix=f'crashmem_{name}_', dir=a.work)
    inp = os.path.join(out, 'input.txt')
    with open(inp, 'w') as f:
        f.write('\n'.join(script) + '\n')
    env = dict(os.environ, PSX_NORENDER='1', PSX_INPUT=inp, PSX_DUMPRAM=','.join(str(x) for x in sorted(fields)))
    with open(os.path.join(out, 'out.txt'), 'w') as lo:
        subprocess.run([a.emu, a.bios, a.disc, out, str(max(fields) + 1)], env=env, stdout=lo, stderr=lo, check=True)
    states = {}
    for f in sorted(fields):
        p = os.path.join(out, f'ram_{f}.bin')
        ram = open(p, 'rb').read()
        os.remove(p)
        states[f] = read_state(ram)
    for junk in ('audio.pcm',):
        if os.path.exists(os.path.join(out, junk)):
            os.remove(os.path.join(out, junk))
    return name, states


def c(s, key):
    return s.get('crash', {}).get(key)


SCENARIOS = {
    # idle, then pause at 4700 and unpause at 4800
    'modes_pause': (BOOT + ['4700 start', '4705 none', '4800 start', '4805 none'],
                    {3000: 'title', 3300: 'title', 3700: 'map', 3900: 'loading', 4100: 'loading', 4300: 'level entry',
                     4600: 'idle at spawn', 4725: 'paused', 4790: 'paused', 4850: 'unpaused'}),
    # walk up, spin (breaks one crate), jump in place, walk left, walk right
    'move': (BOOT + ['4700 up', '4760 none', '4800 square', '4810 none', '4900 cross', '4905 none', '5000 left',
                     '5060 none', '5100 right', '5160 none'],
             {4695: 'idle', 4740: 'walking up', 4850: 'one crate spun', 4920: 'mid jump', 5030: 'walking left',
              5130: 'walking right'}),
    # hold up with periodic jumps: falls in a pit (~4950) and is killed by a crab (~5390)
    'deaths': (BOOT + ['4600 up', '4800 up+cross', '4805 up', '5000 up+cross', '5005 up', '5200 up+cross', '5205 up',
                       '5400 up+cross', '5405 up', '5600 up+cross', '5605 up', '5800 up+cross', '5805 up'],
               {4700: 'crab patrolling', 4840: 'crab under Crash', 4880: 'crab defeated',
                4940: 'before first death', 4960: 'pit death', 5100: 'after respawn 1', 5450: 'crab death',
                5550: 'crab death', 5700: 'after respawn 2'}),
    # bounce on the wumpa crate at the start six times
    'wumpa': (BOOT + ['4600 none', '4650 cross+up+left', '4662 cross+up', '4690 cross', '4696 cross+down', '4732 cross',
                      '4744 cross+up', '4766 cross'],
              {4640: 'before', 4720: 'one wumpa', 4995: 'six wumpa'}),
    # spin the three start crates (the ? crate drops a 1-up), then walk onto the 1-up
    'oneup': (BOOT + ['4700 up', '4735 square', '4745 none', '4800 down+right', '4815 down', '4840 none'],
              {4730: 'before', 4790: 'crates broken', 4990: 'after 1-up'}),
}


def checks(name, S):
    """yield (description, ok)"""
    if name == 'modes_pause':
        for f in (3000, 3300):
            yield f'{f} title', S[f]['mode'] == 'title' and S[f]['level_id'] == 0x19
        yield '3700 map', S[3700]['mode'] == 'map' and S[3700]['level_id'] == 0x19
        for f in (3900, 4100):
            yield f'{f} loading N. Sanity Beach', S[f]['mode'] == 'loading' and S[f].get('level') == 'N. Sanity Beach'
        s = S[4300]
        yield '4300 level entry sequence', s['mode'] == 'gameplay' and c(s, 'life') == 'entering'
        s = S[4600]
        yield '4600 idle at spawn', (s['mode'] == 'gameplay' and c(s, 'alive') and c(s, 'on_ground')
                                     and (c(s, 'x'), c(s, 'y'), c(s, 'z')) == SPAWN and c(s, 'yaw') == 2048
                                     and (c(s, 'vx'), c(s, 'vz')) == (0, 0) and s['lives'] == 4 and s['wumpa'] == 0
                                     and s['crates_broken'] == 0 and s['deaths'] == 0)
        crates = {k['entity_id']: k for k in s['crates']}
        objs = s['objects']
        yield '4600 object table: Crash, HUD, scenery', (
            any(o['name'] == 'WillC' and o['gool_type'] == 0 and o['list'] == 6
                and (o['x'], o['y'], o['z']) == SPAWN for o in objs)
            and any(o['name'] == 'DispC' and o['list'] == 1 for o in objs)
            and any(o['name'] == 'BeaOC' and o['list'] == 3 for o in objs))
        yield '4600 opening crates: kinds and positions', (
            sorted(crates) == [6, 7, 10, 13]
            and [crates[i]['kind'] for i in (6, 7, 10, 13)] == ['wumpa', 'wumpa', '? (bonus)', 'aku aku']
            and (crates[7]['x'], crates[7]['y'], crates[7]['z']) == (1996544, 1381888, 33944832)
            and (crates[10]['x'], crates[10]['y'], crates[10]['z']) == (2201344, 1370624, 33842432)
            and (crates[13]['x'], crates[13]['y'], crates[13]['z']) == (1790720, 1076736, 30975488))
        yield '4600 first crab spawned', [(e['kind'], e['entity_id']) for e in s['enemies']] == [('crab', 14)]
        yield '4725 paused', S[4725]['mode'] == 'paused'
        yield '4790 paused', S[4790]['mode'] == 'paused'
        yield '4850 unpaused', S[4850]['mode'] == 'gameplay'
    elif name == 'move':
        s = S[4740]
        yield '4740 walking up: z decreasing, vz<0, on ground', (c(s, 'z') < SPAWN[2] - 100000 and c(s, 'vz') < 0
                                                                 and c(s, 'on_ground') and 2040 <= c(s, 'yaw') <= 2056)
        yield '4850 one crate broken by spin', S[4850]['crates_broken'] == 1 and S[4695]['crates_broken'] == 0
        s = S[4920]
        yield '4920 mid jump: airborne, above floor', (not c(s, 'on_ground') and c(s, 'height_above_floor') > 50000
                                                       and c(s, 'y') > S[4850]['crash']['y'])
        s = S[5030]
        yield '5030 walking left: vx<0, yaw ~3072', c(s, 'vx') < 0 and abs(c(s, 'yaw') - 3072) <= 16
        s = S[5130]
        yield '5130 walking right: vx>0, yaw ~1024', c(s, 'vx') > 0 and abs(c(s, 'yaw') - 1024) <= 16
    elif name == 'deaths':
        crab = lambda f: [e for e in S[f]['enemies'] if e['entity_id'] == 14]
        yield '4840 crab 14 alive and patrolling', (len(crab(4700)) == 1 and len(crab(4840)) == 1
                                                    and crab(4840)[0]['alive'] and crab(4840)[0]['x'] - crab(4700)[0]['x'] > 100000)
        yield '4880 crab 14 defeated while the opening crates are still spawned', (
            not crab(4880) and {6, 7} <= {k['entity_id'] for k in S[4880]['crates']})
        yield '4940 over the first pit: no floor below', c(S[4940], 'over_pit') is True and c(S[4940], 'height_above_floor') is None
        yield '4960 death cause: fall', c(S[4960], 'death_cause') == 'fall' and 'killed_by' not in S[4960]['crash']
        yield '5450 death cause: enemy, killed by a crab', (c(S[5450], 'death_cause') == 'enemy'
                                                           and c(S[5450], 'killed_by') == 'crab')
        yield '4940 alive, 4 lives', c(S[4940], 'alive') and S[4940]['lives'] == 4
        yield '4960 dying (pit)', c(S[4960], 'life') == 'dying' and not c(S[4960], 'alive')
        s = S[5100]
        yield '5100 respawned: 3 lives, 1 death, back at spawn x', (s['lives'] == 3 and s['deaths'] == 1
                                                                    and c(s, 'x') == SPAWN[0])
        for f in (5450, 5550):
            yield f'{f} dying (crab)', c(S[f], 'life') == 'dying' and S[f]['lives'] == 3
        s = S[5700]
        yield '5700 alive: 2 lives, 2 deaths', c(s, 'alive') and s['lives'] == 2 and s['deaths'] == 2
    elif name == 'wumpa':
        yield '4640 wumpa 0', S[4640]['wumpa'] == 0
        yield '4720 wumpa 1', S[4720]['wumpa'] == 1
        yield '4995 wumpa 6', S[4995]['wumpa'] == 6
        yield '4995 the bounced crate (entity 7) is a wumpa crate and still intact', (
            [k['kind'] for k in S[4995]['crates'] if k['entity_id'] == 7] == ['wumpa'])
    elif name == 'oneup':
        yield '4730 before: 0 crates, 4 lives', S[4730]['crates_broken'] == 0 and S[4730]['lives'] == 4
        yield '4790 three crates broken', S[4790]['crates_broken'] == 3 and S[4790]['lives'] == 4
        yield '4790 broken crates (6, 7, 10) left the object lists; the aku aku crate (13) remains', (
            sorted(k['entity_id'] for k in S[4730]['crates']) == [6, 7, 10, 13]
            and [(k['entity_id'], k['kind']) for k in S[4790]['crates']] == [(13, 'aku aku')])
        yield '4990 1-up collected: 5 lives', S[4990]['lives'] == 5


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--emu', default=EMU)
    ap.add_argument('--bios', default=BIOS)
    ap.add_argument('--disc', default=DISC)
    ap.add_argument('--work', default=WORK)
    ap.add_argument('--show', action='store_true')
    a = ap.parse_args()
    import time
    started = time.time()
    fails = 0
    results = {}
    with cf.ThreadPoolExecutor(1) as ex:   # one emulator at a time: parallel runs overheat the laptop
        futs = [ex.submit(run, n, sc, list(fl), a) for n, (sc, fl) in SCENARIOS.items()]
        for fu in cf.as_completed(futs):
            name, S = fu.result()
            if a.show:
                for f, s in S.items():
                    print(f'  {name} {f}: {json.dumps(s)}')
            for desc, ok in checks(name, S):
                cid = f'{name}.{desc.split()[0]}'     # check id as named in docs/crash_ram.json
                results[cid] = results.get(cid, True) and bool(ok)
                print(f'{"PASS" if ok else "FAIL"} {cid}: {desc}', flush=True)
                fails += not ok
    need = crash_memory.required_checks()
    unknown = sorted(c for c in need if c not in results)
    if unknown:
        print(f'FAIL registry names checks validate.py does not define: {unknown}')
        fails += len(unknown)
    record = {'time': started, 'emulator': os.path.abspath(a.emu), 'disc': a.disc, 'checks': results,
              'all_passed': not fails}
    with open(crash_memory.RECORD, 'w') as f:
        json.dump(record, f, indent=1)
    print('ALL PASS' if not fails else f'{fails} FAILED', f'(record: {crash_memory.RECORD})')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
