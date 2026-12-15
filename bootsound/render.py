#!/usr/bin/env python3
"""Render the PlayStation boot sound from a BIOS image (SCPH-1001 / DTL-H1001 v2.0 layout).

Everything audible comes from the BIOS: the VAB sound bank, the two event timelines, the
libsnd voice-allocation / volume / pitch maths, the libspu reverb preset and the volume
registers the shell writes. The SPU is emulated per sample at 44.1 kHz (SPU-ADPCM,
4-point Gaussian interpolation, ADSR, Space Echo reverb at 22.05 kHz with the 39-tap FIR).

Reverse-engineered locations (ROM offset / RAM address once the shell is copied to 0x80030000):
  VAB "pBAV"                        ROM 0x50920 (RAM 0x80068920)
  timeline 1 (SCE screen)           RAM 0x800743a0, stepped by 0x8003f19c (<= compare)
  timeline 2 (PlayStation logo)     RAM 0x800744e8, stepped by 0x8003f34c (== compare)
  note on/off (libsnd)              0x80052908  args (ch, vab, prog, note, vel, pan)
  voice allocator                   0x80051fec
  volume / pan                      0x800521d8
  pitch                             0x8005258c, table RAM 0x80078fac
  reverb type 6 (Space Echo)        0x8003f624 -> 0x80053958; libspu table ROM 0x612c0
  reverb depth 94                   0x8003f788(0x5e) -> EVOL = 94*0x7fff/127
  master volume (127, 111)          0x8003f520 -> 0x80053a30 -> MVOL = v*0x3fff/127
"""
import struct
import sys
import wave

import numpy as np

SHELL_ROM = 0x18000
SHELL_RAM = 0x80030000


def ram(a):
    return a - SHELL_RAM + SHELL_ROM


def s16(v):
    v &= 0xffff
    return v - 0x10000 if v & 0x8000 else v


def clamp16(v):
    return -0x8000 if v < -0x8000 else (0x7fff if v > 0x7fff else v)


# ---------------------------------------------------------------- BIOS data
class Bios:
    def __init__(self, path):
        with open(path, 'rb') as f:
            d = f.read()
        self.d = d
        vab = 0x50920
        if d[vab:vab + 4] != b'pBAV':
            raise SystemExit('VAB not found at ROM 0x50920: not the expected BIOS layout')
        _, _, _, _, _, ps, _, vs, self.vab_mvol, _, _, _, _ = struct.unpack_from('<4sIIIHHHHBBBBI', d, vab)
        self.progs = []
        for p in range(128):
            tones, mvol, prior, mode, mpan = struct.unpack_from('<BBBBB', d, vab + 0x20 + p * 16)
            self.progs.append(dict(tones=tones, mvol=mvol, mpan=mpan))
        tone_base = vab + 0x20 + 0x800
        self.tones = {}
        for p in range(ps):
            for t in range(16):
                f = struct.unpack_from('<16B2H2h', d, tone_base + (p * 16 + t) * 32)
                self.tones[(p, t)] = dict(prior=f[0], mode=f[1], vol=f[2], pan=f[3], center=f[4],
                                          shift=f[5], min=f[6], max=f[7], adsr1=f[16], adsr2=f[17],
                                          vag=f[19])
        size_tab = tone_base + ps * 16 * 32
        sizes = [s * 8 for s in struct.unpack_from('<256H', d, size_tab)]
        o = size_tab + 512
        self.vags = {}
        for k in range(1, vs + 1):
            self.vags[k] = d[o:o + sizes[k]]
            o += sizes[k]
        self.pitch_tab = struct.unpack_from('<192H', d, ram(0x80078fac))
        # libspu reverb tables: ESA per mode (u32) at ROM 0x612c0, params (mask + 32 regs) at 0x612e8
        self.rev_esa = [struct.unpack_from('<I', d, 0x612c0 + 4 * m)[0] for m in range(10)]
        self.rev_regs = [struct.unpack_from('<32H', d, 0x612e8 + 0x44 * m + 4) for m in range(10)]

    def timeline(self, addr):
        out = []
        o = ram(addr)
        while True:
            frame, prog, note, vel, pan = struct.unpack_from('<Ibbbb', self.d, o)
            if frame == 9999:
                return out
            out.append((frame, prog, note, vel, pan))
            o += 8


# ---------------------------------------------------------------- SPU
GAUSS = None
FIR = [-0x0001, 0x0000, 0x0002, 0x0000, -0x000A, 0x0000, 0x0023, 0x0000,
       -0x0067, 0x0000, 0x010A, 0x0000, -0x0268, 0x0000, 0x0534, 0x0000,
       -0x0B90, 0x0000, 0x2806, 0x4000, 0x2806, 0x0000, -0x0B90, 0x0000,
       0x0534, 0x0000, -0x0268, 0x0000, 0x010A, 0x0000, -0x0067, 0x0000,
       0x0023, 0x0000, -0x000A, 0x0000, 0x0002, 0x0000, -0x0001]
POS = (0, 60, 115, 98, 122)
NEG = (0, 0, -52, -55, -60)

ATTACK, DECAY, SUSTAIN, RELEASE, OFF = range(5)


class Voice:
    __slots__ = ('vag', 'blk', 'nblk', 'rep', 'flags', 'buf', 'p1', 'p2', 'need', 'cnt',
                 'pitch', 'voll', 'volr', 'adsr1', 'adsr2', 'phase', 'level', 'ecnt', 'eon')

    def __init__(self):
        self.phase = OFF
        self.level = 0
        self.vag = b''
        self.pitch = 0
        self.voll = self.volr = 0
        self.adsr1 = self.adsr2 = 0
        self.eon = False

    def key_on(self):
        self.blk = 0
        self.nblk = len(self.vag) // 16
        self.rep = 0
        self.buf = [0, 0, 0] + [0] * 28
        self.p1 = self.p2 = 0
        self.need = True
        self.cnt = 0
        self.phase = ATTACK
        self.level = 0
        self.ecnt = 0

    def key_off(self):
        if self.phase != OFF:
            self.phase = RELEASE
            self.ecnt = 0

    def decode(self):
        b = self.blk * 16
        v = self.vag
        sf = v[b]
        shift = sf & 15
        if shift > 12:
            shift = 9
        filt = min((sf >> 4) & 7, 4)
        fp, fn = POS[filt], NEG[filt]
        self.flags = v[b + 1]
        if self.flags & 4:
            self.rep = self.blk
        old = self.buf
        out = [old[28], old[29], old[30]]
        p1, p2 = self.p1, self.p2
        for i in range(14):
            byte = v[b + 2 + i]
            for nib in (byte & 15, byte >> 4):
                s = s16(nib << 12) >> shift
                s += (p1 * fp + p2 * fn + 32) >> 6
                s = clamp16(s)
                out.append(s)
                p2, p1 = p1, s
        self.p1, self.p2 = p1, p2
        self.buf = out
        self.need = False

    def env_params(self):
        a1, a2 = self.adsr1, self.adsr2
        ph = self.phase
        if ph == ATTACK:
            return (a1 >> 10) & 31, (a1 >> 8) & 3, bool(a1 & 0x8000), False, 0x7fff
        if ph == DECAY:
            return ((a1 >> 4) & 15) << 0, 0, True, True, min(((a1 & 15) + 1) * 0x800, 0x7fff)
        if ph == SUSTAIN:
            return (a2 >> 8) & 31, (a2 >> 6) & 3, bool(a2 & 0x8000), bool(a2 & 0x4000), None
        return a2 & 31, 0, bool(a2 & 0x20), True, 0

    def tick_env(self):
        if self.phase == OFF:
            return
        shift, stepv, expo, dec, target = self.env_params()
        if self.phase in (DECAY, RELEASE):
            rate = shift << 2
        else:
            rate = (shift << 2) | stepv
        if rate == 0x7f and self.phase == SUSTAIN:
            return
        step = 7 - stepv
        if dec:
            step = ~step
        step <<= max(0, 11 - shift)
        inc = 0x8000 >> max(0, shift - 11)
        lvl = self.level
        if expo and not dec and lvl > 0x6000:
            if shift < 10:
                step >>= 2
            elif shift >= 11:
                inc >>= 2
            else:
                step >>= 1
                inc >>= 1
        elif expo and dec:
            step = (step * lvl) >> 15
        inc = max(inc, 1)
        self.ecnt += inc
        if not self.ecnt & 0x8000:
            return
        self.ecnt = 0
        lvl += step
        if not dec:
            lvl = clamp16(lvl)
        else:
            lvl = max(lvl, 0)
        self.level = lvl
        if self.phase == ATTACK and lvl >= 0x7fff:
            self.phase = DECAY
        elif self.phase == DECAY and lvl <= target:
            self.phase = SUSTAIN
        elif self.phase == RELEASE and lvl <= 0:
            self.phase = OFF

    def sample(self, g):
        if self.phase == OFF:
            return 0
        if self.need:
            self.decode()
        c = self.cnt
        si = c >> 12
        i = (c >> 4) & 0xff
        b = self.buf
        out = ((g[0xff - i] * b[si]) >> 15) + ((g[0x1ff - i] * b[si + 1]) >> 15) \
            + ((g[0x100 + i] * b[si + 2]) >> 15) + ((g[i] * b[si + 3]) >> 15)
        out = (out * self.level) >> 15
        self.tick_env()
        c += min(self.pitch, 0x4000)
        if (c >> 12) >= 28:
            c -= 28 << 12
            if self.flags & 1:
                self.blk = self.rep
                if not self.flags & 2:
                    self.phase = OFF
                    self.level = 0
            else:
                self.blk += 1
            self.need = True
        self.cnt = c
        return out


def load_gauss():
    # psx-spx gauss table, 512 entries
    t = """
-001 -001 -001 -001 -001 -001 -001 -001 -001 -001 -001 -001 -001 -001 -001 -001
0000 0000 0000 0000 0000 0000 0000 0001 0001 0001 0001 0002 0002 0002 0003 0003
0003 0004 0004 0005 0005 0006 0007 0007 0008 0009 0009 000A 000B 000C 000D 000E
000F 0010 0011 0012 0013 0015 0016 0018 0019 001B 001C 001E 0020 0021 0023 0025
0027 0029 002C 002E 0030 0033 0035 0038 003A 003D 0040 0043 0046 0049 004D 0050
0054 0057 005B 005F 0063 0067 006B 006F 0074 0078 007D 0082 0087 008C 0091 0096
009C 00A1 00A7 00AD 00B3 00BA 00C0 00C7 00CD 00D4 00DB 00E3 00EA 00F2 00FA 0101
010A 0112 011B 0123 012C 0135 013F 0148 0152 015C 0166 0171 017B 0186 0191 019C
01A8 01B4 01C0 01CC 01D9 01E5 01F2 0200 020D 021B 0229 0237 0246 0255 0264 0273
0283 0293 02A3 02B4 02C4 02D6 02E7 02F9 030B 031D 0330 0343 0356 036A 037E 0392
03A7 03BC 03D1 03E7 03FC 0413 042A 0441 0458 0470 0488 04A0 04B9 04D2 04EC 0506
0520 053B 0556 0572 058E 05AA 05C7 05E4 0601 061F 063E 065C 067C 069B 06BB 06DC
06FD 071E 0740 0762 0784 07A7 07CB 07EF 0813 0838 085D 0883 08A9 08D0 08F7 091E
0946 096F 0998 09C1 09EB 0A16 0A40 0A6C 0A98 0AC4 0AF1 0B1E 0B4C 0B7A 0BA9 0BD8
0C07 0C38 0C68 0C99 0CCB 0CFD 0D30 0D63 0D97 0DCB 0E00 0E35 0E6B 0EA1 0ED7 0F0F
0F46 0F7F 0FB7 0FF1 102A 1065 109F 10DB 1116 1153 118F 11CD 120B 1249 1288 12C7
1307 1347 1388 13C9 140B 144D 1490 14D4 1517 155C 15A0 15E6 162C 1672 16B9 1700
1747 1790 17D8 1821 186B 18B5 1900 194B 1996 19E2 1A2E 1A7B 1AC8 1B16 1B64 1BB3
1C02 1C51 1CA1 1CF1 1D42 1D93 1DE5 1E37 1E89 1EDC 1F2F 1F82 1FD6 202A 207F 20D4
2129 217F 21D5 222C 2282 22DA 2331 2389 23E1 2439 2492 24EB 2545 259E 25F8 2653
26AD 2708 2763 27BE 281A 2876 28D2 292E 298B 29E7 2A44 2AA1 2AFF 2B5C 2BBA 2C18
2C76 2CD4 2D33 2D91 2DF0 2E4F 2EAE 2F0D 2F6C 2FCC 302B 308B 30EA 314A 31AA 3209
3269 32C9 3329 3389 33E9 3449 34A9 3509 3569 35C9 3629 3689 36E8 3748 37A8 3807
3867 38C6 3926 3985 39E4 3A43 3AA2 3B00 3B5F 3BBD 3C1B 3C79 3CD7 3D35 3D92 3DEF
3E4C 3EA9 3F05 3F62 3FBD 4019 4074 40D0 412A 4185 41DF 4239 4292 42EB 4344 439C
43F4 444C 44A3 44FA 4550 45A6 45FC 4651 46A6 46FA 474E 47A1 47F4 4846 4898 48E9
493A 498A 49D9 4A29 4A77 4AC5 4B13 4B5F 4BAC 4BF7 4C42 4C8D 4CD7 4D20 4D68 4DB0
4DF7 4E3E 4E84 4EC9 4F0E 4F52 4F95 4FD7 5019 505A 509A 50DA 5118 5156 5194 51D0
520C 5247 5281 52BA 52F3 532A 5361 5397 53CC 5401 5434 5467 5499 54CA 54FA 5529
5558 5585 55B2 55DE 5609 5632 565B 5684 56AB 56D1 56F6 571B 573E 5761 5782 57A3
57C3 57E2 57FF 581C 5838 5853 586D 5886 589E 58B5 58CB 58E0 58F4 5907 5919 592A
593A 5949 5958 5965 5971 597C 5986 598F 5997 599E 59A4 59A9 59AD 59B0 59B2 59B3
"""
    g = [int(x, 16) for x in t.split()]
    assert len(g) == 512
    return g


# ---------------------------------------------------------------- libsnd (as in the BIOS)
NVOICES = 24  # SsInit -> 0x80051e60(0x18)


class SndVoice:
    __slots__ = ('flag', 'age', 'env', 'prior', 'note', 'prog', 'ch', 'vab')

    def __init__(self):
        self.flag = 0
        self.age = 0
        self.env = 0
        self.prior = 0
        self.note = self.prog = self.ch = self.vab = -1


class Snd:
    def __init__(self, bios, spu):
        self.b = bios
        self.spu = spu
        self.v = [SndVoice() for _ in range(NVOICES)]
        self.kon = 0
        self.koff = 0
        self.ch_vol = (127, 127)  # per-channel volume table, initialised to 127 by SsInit

    def alloc(self, new_prior):  # 0x80051fec
        bf, bf_pr, bf_env = 99, 0xffff, 0xffff
        bb, bb_pr, bb_env = 99, 0xffff, 0xffff
        for t, v in enumerate(self.v):
            if v.flag == 0:
                if v.env == 0:
                    return t
                if v.prior < bf_pr:
                    bf, bf_pr, bf_env = t, v.prior, v.env
                elif v.prior == bf_pr and v.env < bf_env:
                    bf, bf_env = t, v.env
            elif bf == 99 and not new_prior < v.prior:
                if v.prior < bb_pr:
                    bb, bb_pr, bb_env = t, v.prior, v.env
                elif v.prior == bb_pr and v.env < bb_env:
                    bb, bb_env = t, v.env
            v.age += 1
        if bf != 99:
            return bf
        if bb != 99:
            return bb
        best, age = NVOICES, 0
        for t, v in enumerate(self.v):
            if not new_prior < v.prior and age < v.age:
                best, age = t, v.age
        return best

    def pitch(self, note, tone):  # 0x8005258c
        a2 = note - tone['center'] + 60
        fine = min(int(tone['shift'] / 8), 15)
        p = self.b.pitch_tab[(a2 % 12) * 16 + fine]
        o = int(a2 / 12) - 5
        if o > 0:
            p = (p << o) & 0xffff
        elif o < 0:
            p >>= -o
        return p

    def volume(self, vel, pan, prog, tone):  # 0x800521d8
        l = self.ch_vol[0] * 0x3fff * vel // 0x3f01
        r = self.ch_vol[1] * 0x3fff * vel // 0x3f01
        l = l * prog['mvol'] // 127
        r = r * prog['mvol'] // 127
        for p in (tone['pan'], prog['mpan'], pan):
            if p < 64:
                r = (r * p) >> 6
            else:
                l = (l * (127 - p)) >> 6
        return l * l // 0x3fff, r * r // 0x3fff

    def event(self, prog_i, note, vel, pan, ch=0, vab=0):  # 0x80052908
        if vel == 0:  # key off, 0x80052bf4
            for t, v in enumerate(self.v):
                if v.note == note and v.prog == prog_i and v.ch == ch and v.vab == vab:
                    v.flag = 0
                    self.koff |= 1 << t
            return
        prog = self.b.progs[prog_i]
        for ti in range(prog['tones']):  # 0x80052664
            tone = self.b.tones[(prog_i, ti)]
            if not tone['min'] <= note <= tone['max']:
                continue
            t = self.alloc(tone['prior'])
            if t >= NVOICES:
                continue
            v = self.v[t]
            v.flag, v.age, v.prior = 1, 0, tone['prior']
            v.note, v.prog, v.ch, v.vab = note, prog_i, ch, vab
            sv = self.spu.voices[t]
            sv.vag = self.b.vags[tone['vag']]
            sv.adsr1, sv.adsr2 = tone['adsr1'], tone['adsr2']
            sv.pitch = self.pitch(note, tone)
            sv.voll, sv.volr = self.volume(vel, pan, prog, tone)
            sv.eon = bool(tone['mode'] & 4)
            self.kon |= 1 << t

    def flush(self):  # 0x80052d00
        for t, v in enumerate(self.v):
            v.env = self.spu.voices[t].level
        koff = self.koff & ~self.kon
        for t in range(NVOICES):
            if koff >> t & 1:
                self.spu.voices[t].key_off()
        for t in range(NVOICES):
            if self.kon >> t & 1:
                self.spu.voices[t].key_on()
        self.kon = self.koff = 0


class Spu:
    def __init__(self):
        self.voices = [Voice() for _ in range(NVOICES)]

    def run(self, n, g, dry, wet, pos):
        """Render n samples of voice output into dry/wet int arrays starting at pos."""
        act = [v for v in self.voices if v.phase != OFF]
        for k in range(n):
            dl = dr = wl = wr = 0
            for v in act:
                s = v.sample(g)
                l = (s * (v.voll * 2)) >> 15
                r = (s * (v.volr * 2)) >> 15
                dl += l
                dr += r
                if v.eon:
                    wl += l
                    wr += r
            dry[0][pos + k] = dl
            dry[1][pos + k] = dr
            wet[0][pos + k] = clamp16(wl)
            wet[1][pos + k] = clamp16(wr)


def reverb(wet, regs, esa, evol, phase=1):
    """Space Echo at 22.05 kHz with the SPU's 39-tap FIR resampler. Returns int arrays (L, R).
    phase: which sample parity runs the 22.05 kHz core (the SPU's global sample counter is odd there).
    Both FIRs are causal, as in the hardware/emulator path."""
    r = [s16(x) if i in (2, 3, 4, 5, 6, 7, 8, 9, 30, 31) else x for i, x in enumerate(regs)]
    (dAPF1, dAPF2, vIIR, vC1, vC2, vC3, vC4, vWALL, vAPF1, vAPF2,
     mLSAME, mRSAME, mLC1, mRC1, mLC2, mRC2, dLSAME, dRSAME, mLDIFF, mRDIFF,
     mLC3, mRC3, mLC4, mRC4, dLDIFF, dRDIFF, mLAPF1, mRAPF1, mLAPF2, mRAPF2, vLIN, vRIN) = r
    size = (0x80000 - esa * 8) // 2
    mem = [0] * size
    fir = np.array(FIR, dtype=np.int64)
    n = len(wet[0])
    # downsample: FIR on the 44.1k input, keep odd positions
    dn = []
    for ch in (0, 1):
        x = np.concatenate([np.zeros(38, dtype=np.int64), np.asarray(wet[ch], dtype=np.int64)])
        y = np.convolve(x, fir[::-1], mode='valid')[:n] >> 15
        dn.append(np.clip(y[phase::2], -0x8000, 0x7fff).astype(np.int64).tolist())
    m = len(dn[0])
    outL = [0] * m
    outR = [0] * m
    cur = 0

    def rd(off, extra=0):
        return mem[(cur + off * 4 + extra) % size]

    def wr(off, val):
        mem[(cur + off * 4) % size] = clamp16(val)

    for i in range(m):
        Lin = (vLIN * dn[0][i]) >> 15
        Rin = (vRIN * dn[1][i]) >> 15
        ls1 = rd(mLSAME, -1)
        rs1 = rd(mRSAME, -1)
        ld1 = rd(mLDIFF, -1)
        rd1 = rd(mRDIFF, -1)
        wr(mLSAME, (((Lin + ((rd(dLSAME) * vWALL) >> 15) - ls1) * vIIR) >> 15) + ls1)
        wr(mRSAME, (((Rin + ((rd(dRSAME) * vWALL) >> 15) - rs1) * vIIR) >> 15) + rs1)
        wr(mLDIFF, (((Lin + ((rd(dRDIFF) * vWALL) >> 15) - ld1) * vIIR) >> 15) + ld1)
        wr(mRDIFF, (((Rin + ((rd(dLDIFF) * vWALL) >> 15) - rd1) * vIIR) >> 15) + rd1)
        Lo = (vC1 * rd(mLC1) + vC2 * rd(mLC2) + vC3 * rd(mLC3) + vC4 * rd(mLC4)) >> 15
        Ro = (vC1 * rd(mRC1) + vC2 * rd(mRC2) + vC3 * rd(mRC3) + vC4 * rd(mRC4)) >> 15
        a = rd(mLAPF1 - dAPF1)
        Lo = Lo - ((vAPF1 * a) >> 15)
        wr(mLAPF1, Lo)
        Lo = ((clamp16(Lo) * vAPF1) >> 15) + a
        a = rd(mRAPF1 - dAPF1)
        Ro = Ro - ((vAPF1 * a) >> 15)
        wr(mRAPF1, Ro)
        Ro = ((clamp16(Ro) * vAPF1) >> 15) + a
        a = rd(mLAPF2 - dAPF2)
        Lo = Lo - ((vAPF2 * a) >> 15)
        wr(mLAPF2, Lo)
        Lo = ((clamp16(Lo) * vAPF2) >> 15) + a
        a = rd(mRAPF2 - dAPF2)
        Ro = Ro - ((vAPF2 * a) >> 15)
        wr(mRAPF2, Ro)
        Ro = ((clamp16(Ro) * vAPF2) >> 15) + a
        outL[i] = clamp16(Lo)
        outR[i] = clamp16(Ro)
        cur = (cur + 1) % size
    # upsample x2 (zero-stuff + same FIR, gain 2), then output volume
    res = []
    for o in (outL, outR):
        z = np.zeros(n, dtype=np.int64)
        z[phase::2] = np.asarray(o, dtype=np.int64)[:len(z[phase::2])]
        y = np.convolve(z, fir, mode='full')[:n] >> 14
        y = np.clip(y, -0x8000, 0x7fff)
        res.append((y * evol) >> 15)
    return res


# ---------------------------------------------------------------- timelines
SR = 44100
VSYNC_HZ = 53693175 / (3413 * 263)  # NTSC, 263-line progressive field


CPU_HZ = 33868800
CYCLES_PER_SAMPLE = 768


def sce_steps(bios, n_loop_steps):
    """Timeline 1 as the shell plays it: frame-0 events in the pre-roll step (0x8003f080), counter
    forced to 89, then one loop step (0x8003f19c) per iteration of the SCE screen loop.
    Returns the event list of each step: [pre-roll, loop step 0, loop step 1, ...]."""
    ev = bios.timeline(0x800743a0)
    steps = [[e for e in ev if e[0] <= 0]]
    rest = [e for e in ev if e[0] > 0]
    counter = 89
    for _ in range(n_loop_steps):
        steps.append([e for e in rest if e[0] <= counter])
        rest = [e for e in rest if e[0] > counter]
        counter += 1
    return steps


def logo_steps(bios, n_steps):
    """Timeline 2 (0x8003f34c): step k plays the events whose frame equals k."""
    ev = bios.timeline(0x800744e8)
    return [[e for e in ev if e[0] == k] for k in range(n_steps)]


def ticks_static(bios):
    """Schedules from static analysis alone: pre-roll, then 2 VSyncs + the 61-step fade before the
    SCE loop's first step, one step per 59.826 Hz VSync. Superseded by ticks_measured()."""
    sce = sce_steps(bios, 180)
    sce_pos = [0] + [round((64 + i) * SR / VSYNC_HZ) for i in range(180)]
    logo = logo_steps(bios, 51)
    logo_pos = [round(k * SR / VSYNC_HZ) for k in range(51)]
    return list(zip(sce_pos, sce)), list(zip(logo_pos, logo))


def ticks_measured(bios, log_path):
    """Schedules from the emulator's log of the shell's sound-step entry points (field, pc, CPU cycle).
    Positions are the emulator's SPU sample indices (cycle / 768), relative to each segment's first step."""
    rows = [l.split() for l in open(log_path)]
    rows = [(int(f), pc, int(c)) for f, pc, c in rows]
    pre = next(r for r in rows if r[1] == '8003f080')
    logo_rows = []
    for r in rows:
        # consecutive fields; the hand-off from the logo loop to the shell's wait loop runs two steps in one field
        if r[1] == '8003f34c' and (not logo_rows or r[0] - logo_rows[-1][0] in (0, 1)):
            logo_rows.append(r)
        elif logo_rows and r[1] == '8003f34c':
            break
    loop_rows = [r for r in rows if r[1] == '8003f19c' and pre[2] < r[2] < logo_rows[0][2]]
    kons = [r[2] for r in rows if r[1] == 'kon']

    def at(entry_cycle, next_entry):
        """sample from which the step is heard: the KON register write at the end of libsnd's flush
        (0x80052d00); the emulator outputs sample k once cycles >= (k+1)*768, so a write at cycle c
        first affects sample floor(c/768). None when the step ran no flush (the call that reads the
        table terminator returns early)."""
        k = next((c for c in kons if entry_cycle < c < next_entry), None)
        return None if k is None else k // CYCLES_PER_SAMPLE

    def schedule(entries, steps):
        out = []
        for i, (cyc, ev) in enumerate(zip(entries, steps)):
            nxt = entries[i + 1] if i + 1 < len(entries) else float('inf')
            p = at(cyc, nxt)
            if p is not None:
                out.append((p, ev))
        base = out[0][0]
        return [(p - base, ev) for p, ev in out], base

    sce, s0 = schedule([pre[2]] + [r[2] for r in loop_rows], sce_steps(bios, len(loop_rows)))
    logo, l0 = schedule([r[2] for r in logo_rows], logo_steps(bios, len(logo_rows)))
    return sce, logo, (s0, l0)


def silent(v):
    """Off, or held in a decreasing sustain that has reached level 0 (it can never rise again)."""
    return v.phase == OFF or (v.phase == SUSTAIN and v.level == 0 and v.adsr2 & 0x4000)


def render(bios, steps, voice_tail_s=30.0, reverb_tail_s=15.0, start_sample=0):
    """start_sample: the SPU sample index of this render's sample 0 (sets the reverb's 22.05 kHz phase)."""
    """steps: [(sample position, [events])] for every sound step the shell runs (each ends with a flush)."""
    spu = Spu()
    snd = Snd(bios, spu)
    last_pos = steps[-1][0]
    n = last_pos + int((voice_tail_s + reverb_tail_s) * SR)
    dry = [[0] * n, [0] * n]
    wet = [[0] * n, [0] * n]
    pos = 0
    i = 0
    voice_end = last_pos + int(voice_tail_s * SR)
    while pos < voice_end:
        if i < len(steps):
            at, events = steps[i]
            if at > pos:
                spu.run(at - pos, GAUSS, dry, wet, pos)
                pos = at
            for (_, prog, note, vel, pan) in events:
                snd.event(prog, note, vel, pan)
            snd.flush()  # the step calls it every time, events or not
            i += 1
            continue
        else:
            if all(silent(v) for v in spu.voices):
                break
            nxt = min(pos + SR // 10, voice_end)
        spu.run(nxt - pos, GAUSS, dry, wet, pos)
        pos = nxt
    if not all(silent(v) for v in spu.voices):
        print(f'warning: voices still sounding at {pos / SR:.1f}s', file=sys.stderr)
    n = pos + int(reverb_tail_s * SR)
    dry = [c[:n] for c in dry]
    wet = [c[:n] for c in wet]
    mode = 6
    rv = reverb(wet, bios.rev_regs[mode], bios.rev_esa[mode], (94 * 0x7fff) // 127, phase=(1 + start_sample) % 2)
    mvol = ((127 * 0x3fff // 127) * 2, (111 * 0x3fff // 127) * 2)
    out = []
    for ch in (0, 1):
        s = np.asarray(dry[ch], dtype=np.int64) + rv[ch]
        s = np.clip(s, -0x8000, 0x7fff)
        out.append((s * mvol[ch]) >> 15)
    out = np.stack(out, axis=1)
    nz = np.nonzero(np.any(out != 0, axis=1))[0]
    end = (nz[-1] + 1) if len(nz) else 0
    return out[:end].astype(np.int16)


def write_wav(path, pcm):
    with wave.open(path, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def write_spectrogram(path, pcm, title):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(3, 1, figsize=(14, 10), sharex=True)
    t = np.arange(len(pcm)) / SR
    for ch, ax in zip((0, 1), axes[:2]):
        ax.specgram(pcm[:, ch].astype(np.float64) + 1e-3, NFFT=4096, Fs=SR, noverlap=3584,
                    cmap='magma', vmin=-40, vmax=60)
        ax.set_ylim(0, 8000)
        ax.set_ylabel(('L', 'R')[ch] + ' Hz')
    axes[2].plot(t, pcm[:, 0], lw=0.3, label='L')
    axes[2].plot(t, pcm[:, 1], lw=0.3, label='R', alpha=0.7)
    axes[2].set_ylim(-32768, 32767)
    axes[2].set_xlabel('s')
    axes[2].legend(loc='upper right')
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


def main():
    global GAUSS
    if len(sys.argv) not in (4, 5) or sys.argv[1] not in ('spectrogram', 'wav'):
        raise SystemExit('usage: render.py spectrogram|wav <bios.bin> <outdir> [emulator ticks.txt]')
    mode, bios_path, outdir = sys.argv[1:4]
    bios = Bios(bios_path)
    GAUSS = load_gauss()
    if len(sys.argv) == 5:
        sce, logo, starts = ticks_measured(bios, sys.argv[4])
        print(f'measured schedule: SCE starts at sample {starts[0]}, logo at {starts[1]}')
    else:
        sce, logo = ticks_static(bios)
        starts = (0, 0)
    for name, steps, s0 in (('sce_screen', sce, starts[0]), ('ps_logo', logo, starts[1])):
        pcm = render(bios, steps, start_sample=s0)
        info = f'{name}: {len(pcm) / SR:.2f}s, peak {int(np.abs(pcm.astype(np.int32)).max())}'
        if mode == 'spectrogram':
            path = f'{outdir}/{name}.png'
            write_spectrogram(path, pcm, info)
        else:
            path = f'{outdir}/{name}.wav'
            write_wav(path, pcm)
        print(path, info)


if __name__ == '__main__':
    main()
