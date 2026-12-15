"""One headless emulator driven through its debug server (emu/debug.c): pad, step_fields, mem, snapshots.

    emu = DebugEmu(session_dir, outdir, boot_input)   # nice -n 15, PSX_NORENDER, PSX_OBS=<session dir>
    emu.run_to(4500)                                  # boot under the scripted pad (PSX_INPUT)
    sid = emu.save('decision')                        # snapshot (a parked fork inside the emulator)
    stop = emu.play('0:up,2:up+cross,20:up', 60)      # stop event; reason 'crash' is a CPU crash
    ram = emu.ram()                                   # 2 MB image holding the pages read_state needs
    emu.load(sid)                                     # rewind (reconnects), the snapshot stays reusable

The studio debugger can attach to the same machine (the port is in <session dir>/debug.json). Only one
emulator process runs at a time; branches are snapshots inside it. The emulator's audio.pcm, ticks.txt
and tty.txt are symlinks to /dev/null so long runs write nothing to disk.
"""
import json
import os
import socket
import subprocess
import time

import crash_memory
from emu_ctl import BIOS, DISC, read_ppm
from moves import steps

RAM_BASE, RAM_LEN, PAGE = 0x80000000, 0x200000, 16384


class Crashed(Exception):
    pass


class DebugEmu:
    def __init__(self, session_dir, outdir, boot_input, psx, bios=BIOS, disc=DISC, obs_every=2):
        os.makedirs(outdir, exist_ok=True)
        for name in ('audio.pcm', 'ticks.txt', 'tty.txt'):
            p = os.path.join(outdir, name)
            if os.path.lexists(p):
                os.remove(p)
            os.symlink('/dev/null', p)
        self.dir = session_dir
        self.outdir = os.path.abspath(outdir)
        outdir = self.outdir
        dj =os.path.join(session_dir, 'debug.json')
        if os.path.exists(dj):
            os.remove(dj)
        env = dict(os.environ, PSX_NORENDER='1', PSX_OBS=session_dir, PSX_OBS_EVERY=str(obs_every),
                   PSX_INPUT=boot_input)
        for k in ('PSX_WINDOW', 'PSX_CONTROL', 'PSX_DEBUG_PORT'):
            env.pop(k, None)
        self.p = subprocess.Popen(['nice', '-n', '15', psx, bios, disc, outdir, '100000000'],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        for _ in range(400):
            if os.path.exists(dj):
                try:
                    with open(dj) as f:
                        self.port = json.load(f)['port']
                    break
                except (ValueError, KeyError):
                    pass
            time.sleep(0.025)
        else:
            raise RuntimeError('emulator did not publish debug.json')
        self.n = 0
        self.events = []
        self._connect()
        self.req(cmd='pause')
        self.field = self.wait_stop()['field']
        self._pages = None

    @classmethod
    def attach(cls, session_dir):
        """connect to an emulator that is already running (host.py); close() then leaves it running"""
        self = cls.__new__(cls)
        self.dir, self.outdir, self.p = session_dir, None, None
        with open(os.path.join(session_dir, 'debug.json')) as f:
            self.port = json.load(f)['port']
        self.n, self.events, self._pages = 0, [], None
        self._connect()
        self.field = self.req(cmd='hello')['field']
        return self

    # transport
    def _connect(self):
        for _ in range(400):
            try:
                self.s = socket.create_connection(('127.0.0.1', self.port))
                self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # small requests go out at once
                self.f = self.s.makefile('rw')
                self.events = []
                return
            except OSError:
                time.sleep(0.025)
        raise RuntimeError('cannot reconnect to the debug server')

    def _read(self):
        line = self.f.readline()
        if not line:
            raise ConnectionError('debug server closed the connection')
        return json.loads(line)

    def req(self, **o):
        self.n += 1
        o['id'] = self.n
        self.f.write(json.dumps(o) + '\n')
        self.f.flush()
        while True:
            j = self._read()
            if j.get('id') == o['id']:
                if not j.get('ok', True):
                    raise RuntimeError(f'{o["cmd"]}: {j.get("error")}')
                return j
            if 'event' in j:
                self.events.append(j)

    def wait_stop(self):
        while True:
            j = self.events.pop(0) if self.events else self._read()
            if j.get('event') == 'stopped':
                return j

    # machine control
    def step(self, fields):
        """run `fields` fields; returns the stop event. A CPU crash raises Crashed."""
        self.req(cmd='step_fields', fields=fields)
        ev = self.wait_stop()
        self.field = ev['field']
        if ev.get('reason') == 'crash':
            raise Crashed(json.dumps(ev))
        return ev

    def pad(self, buttons):
        self.req(cmd='pad', buttons=buttons)

    def play(self, spec, fields):
        """hold spec's buttons step by step for `fields` fields (steps at or past `fields` are ignored)"""
        st = [(o, b) for o, b in steps(spec) if o < fields]
        for i, (o, b) in enumerate(st):
            end = st[i + 1][0] if i + 1 < len(st) else fields
            self.pad(b)
            if end > o:
                self.step(end - o)

    def run_to(self, field):
        if field > self.field:
            self.step(field - self.field)

    def save(self, label):
        return self.req(cmd='snapshot_save', label=label[:40])['snapshot']['id']

    def load(self, sid):
        try:
            self.req(cmd='snapshot_load', snapshot=sid)
        except ConnectionError:
            pass
        self.s.close()
        time.sleep(0.02)
        self._connect()
        self.field = self.req(cmd='hello')['field']

    def drop(self, sid):
        self.req(cmd='snapshot_drop', snapshot=sid)

    # observation
    def mem(self, addr, n):
        return bytes.fromhex(self.req(cmd='mem', addr=f'{addr:08x}', len=n)['hex'])

    def ram(self):
        """2 MB RAM image with every page that a confirmed crash_memory field (and the player object) lives
        in filled from the machine; other bytes are zero. Addresses come only from docs/crash_ram.json."""
        img = bytearray(RAM_LEN)
        pages = set()
        player = []
        for name, f in crash_memory.FIELDS.items():
            if f.get('status') != 'confirmed' or not f.get('where'):
                continue
            w = f['where']
            if 'global' in w:
                pages.add((int(w['global'], 16) - RAM_BASE) // PAGE)
            elif 'player' in w:
                player.append(int(w['player'], 16))
        for pg in sorted(pages):
            img[pg * PAGE:(pg + 1) * PAGE] = self.mem(RAM_BASE + pg * PAGE, PAGE)
        ptr = int.from_bytes(img[(crash_memory._addr('player_ptr') & 0x1fffff):][:4], 'little')
        if player and RAM_BASE <= ptr < RAM_BASE + RAM_LEN:
            lo, hi = ptr - RAM_BASE, ptr - RAM_BASE + max(player) + 4
            for a in range(lo // PAGE, (hi - 1) // PAGE + 1):
                img[a * PAGE:(a + 1) * PAGE] = self.mem(RAM_BASE + a * PAGE, PAGE)
        return bytes(img)

    def full_ram(self):
        return self.mem(RAM_BASE, RAM_LEN)          # one request

    def frame(self):
        """the displayed picture at the current field (published every obs_every fields: keep fields even)"""
        return read_ppm(os.path.join(self.dir, 'frame.ppm'))

    def close(self):
        """drop every snapshot (parked copies exit), then end the runner. After a load the runner is a
        descendant Popen does not track, so it is found by this run's unique outdir argument."""
        if self.p is None:          # attached to a host emulator: leave it running, paused
            try:
                self.req(cmd='pause')
                self.s.close()
            except (OSError, RuntimeError, ValueError):
                pass
            return
        try:
            for s in self.req(cmd='snapshot_list')['snapshots']:
                self.drop(s['id'])
        except (OSError, RuntimeError, ValueError):
            pass
        self.p.poll()
        subprocess.run(['pkill', '-f', f'{self.outdir} 100000000'], check=False)
        self.p.wait()
