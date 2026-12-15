"""Drive the emulator in closed-loop control mode (PSX_CONTROL) with the branch commands in emu/fork.c.

    emu = Emulator(outdir)          # starts ./psx headless, waits for the first CTL prompt
    emu.play(4500, '0:none,3400:start,3410:none,3800:cross,3810:none')
    ram = emu.dump()                # bytes of the first 2 MB of RAM (file deleted after reading)
    emu.fork('run', 120, '0:up,60:snap,60:none')
    results = emu.join()            # {id: Branch}; each branch's files are read and deleted here
"""
import os
import subprocess

EMU_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PSX = os.path.join(EMU_DIR, 'psx')
BIOS = os.path.join(os.path.dirname(EMU_DIR), 'BIOS',
                    'Sony PlayStation DTL-H1001 BIOS v2.0 (1995-05-07)(Sony)(US).bin')
DISC = '/private/tmp/claude-501/s/591495283247/scratchpad/disc/crash_pvd.bin'


def read_ppm(path):
    """(width, height, rgb bytes) of a binary PPM."""
    with open(path, 'rb') as f:
        data = f.read()
    parts = data.split(b'\n', 3)
    w, h = map(int, parts[1].split())
    return w, h, parts[3][:w * h * 3]


def take(path, reader):
    """Read a file the emulator wrote, then delete it (scratch disk budget)."""
    try:
        return reader(path)
    finally:
        os.remove(path)


def read_bytes(path):
    with open(path, 'rb') as f:
        return f.read()


class Branch:
    def __init__(self, id, status, frame, ram, snaps):
        self.id, self.status, self.frame, self.ram, self.snaps = id, status, frame, ram, snaps


class Emulator:
    def __init__(self, outdir, max_fields=200000, bios=BIOS, disc=DISC, psx=PSX):
        os.makedirs(outdir, exist_ok=True)
        self.outdir = outdir
        env = dict(os.environ, PSX_NORENDER='1', PSX_CONTROL='1')
        for k in ('PSX_WINDOW', 'PSX_OBS', 'PSX_DEBUG_PORT', 'PSX_INPUT'):
            env.pop(k, None)
        self.p = subprocess.Popen([psx, bios, disc, outdir, str(max_fields)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1, env=env)
        self.field, self.frame_path = None, None
        self._wait_ctl()
        self._snaps = {}

    def _line(self):
        s = self.p.stdout.readline()
        if not s:
            raise RuntimeError(f'emulator exited (status {self.p.poll()})')
        s = s.strip()
        if s.startswith('ERR'):
            raise RuntimeError(s)
        return s

    def _wait_ctl(self):
        s = self._line()
        if not s.startswith('CTL '):
            raise RuntimeError(f'expected CTL, got {s!r}')
        _, f, path = s.split(' ', 2)
        self.field, self.frame_path = int(f), path

    def _send(self, line):
        self.p.stdin.write(line + '\n')
        self.p.stdin.flush()

    def frame(self):
        """The picture at the current prompt (width, height, rgb)."""
        return read_ppm(self.frame_path)

    def play(self, fields, spec):
        self._send(f'play {fields} {spec}')
        self._wait_ctl()

    def dump(self):
        self._send('dump')
        s = self._line()
        assert s.startswith('DUMP '), s
        return take(s[5:], read_bytes)

    def fork(self, id, fields, spec):
        """spec may contain '<k>:snap' steps; their picture and RAM come back in Branch.snaps[k]."""
        self._snaps[id] = [int(x.split(':')[0]) for x in spec.split(',') if x.endswith(':snap')]
        self._send(f'fork {id} {fields} {spec}')

    def join(self):
        self._send('join')
        out = {}
        while True:
            s = self._line()
            if s.startswith('JOINED'):
                break
            _, id, status, ppm, ramp = s.split(' ')
            status = int(status)
            frame = take(ppm, read_ppm) if status == 0 else None
            ram = take(ramp, read_bytes) if status == 0 else None
            snaps = {}
            for k in self._snaps.pop(id, []):
                base = os.path.join(self.outdir, f'fork_{id}_{k}')
                if os.path.exists(base + '.ram'):
                    snaps[k] = (take(base + '.ppm', read_ppm), take(base + '.ram', read_bytes))
            out[id] = Branch(id, status, frame, ram, snaps)
        return out

    def close(self):
        if self.p.poll() is None:
            try:
                self._send('quit')
            except BrokenPipeError:
                pass
            self.p.wait()
        for name in ('audio.pcm', 'ctl.ppm', 'ticks.txt', 'tty.txt'):
            path = os.path.join(self.outdir, name)
            if os.path.exists(path):
                os.remove(path)
