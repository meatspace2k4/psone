#!/usr/bin/env python3
"""Unit tests for render.py. usage: python3 test_render.py <bios.bin>"""
import sys
import unittest

import render as R

BIOS = None


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = R.Bios(BIOS)
        R.GAUSS = R.load_gauss()

    def test_vab(self):
        b = self.b
        self.assertEqual([b.progs[p]['tones'] for p in range(4)], [2, 2, 2, 2])
        self.assertEqual([len(b.vags[k]) for k in (1, 2, 3)], [13472, 7328, 22304])
        self.assertEqual(b.tones[(1, 0)]['adsr1'], 0x8088)
        self.assertEqual(b.tones[(0, 1)]['shift'], 20)

    def test_tables(self):
        b = self.b
        self.assertEqual(b.pitch_tab[0], 0x1000)
        self.assertEqual(b.rev_esa[6], 0xe128)
        self.assertEqual(b.rev_regs[6][:3], (0x033d, 0x0231, 0x7e00))
        self.assertEqual(b.rev_regs[1][:2], (0x007d, 0x005b))  # Room
        g = R.GAUSS
        for i in range(256):  # psx-spx: each 4-tap set sums to 7F7Fh..7F81h
            self.assertTrue(0x7f7f <= g[i] + g[0xff - i] + g[0x100 + i] + g[0x1ff - i] <= 0x7f81)

    def test_timelines(self):
        t1 = self.b.timeline(0x800743a0)
        t2 = self.b.timeline(0x800744e8)
        self.assertEqual(t1[0], (0, 1, 0x24, 127, 0x50))
        self.assertEqual(t1[-1][0], 265)
        self.assertEqual(t2[0], (0, 0, 0x1f, 0x50, 0x40))
        self.assertEqual(t2[-1][0], 50)
        held = []
        for ev in (t1, t2):  # note-ons without a later note-off
            on = {}
            for f, p, n, v, _ in ev:
                if v:
                    on[(p, n)] = on.get((p, n), 0) + 1
                else:
                    on[(p, n)] -= 1
            held.append({k for k, c in on.items() if c})
        # the logo's low prog-0 note is never keyed off; it fades out in decreasing sustain
        self.assertEqual(held, [set(), {(0, 31)}])

    def test_pitch(self):
        snd = R.Snd(self.b, R.Spu())
        tone = dict(center=60, shift=0)
        self.assertEqual(snd.pitch(60, tone), 0x1000)       # center note = 44.1 kHz
        self.assertEqual(snd.pitch(72, tone), 0x2000)       # +1 octave
        self.assertEqual(snd.pitch(48, tone), 0x0800)       # -1 octave
        p = snd.pitch(67, tone)                              # fifth ~ 1.4983
        self.assertAlmostEqual(p / 0x1000, 2 ** (7 / 12), places=2)

    def test_volume(self):
        snd = R.Snd(self.b, R.Spu())
        prog = dict(mvol=127, mpan=64)
        l, r = snd.volume(127, 64, prog, dict(pan=64))
        self.assertGreater(l, 0x3000)
        self.assertEqual(snd.volume(127, 64, prog, dict(pan=0))[1], 0)    # hard left
        self.assertEqual(snd.volume(127, 64, prog, dict(pan=127))[0], 0)  # hard right
        self.assertEqual(snd.volume(0, 64, prog, dict(pan=64)), (0, 0))

    def test_adpcm_decode(self):
        v = R.Voice()
        v.vag = bytes([0x0c, 0, 0x71] + [0] * 13 + [0x00, 3] + [0] * 14)  # shift 12, filter 0
        v.key_on()
        v.decode()
        self.assertEqual(v.buf[3:5], [1, 7])
        self.assertEqual(v.flags, 0)

    def test_envelope_attack_release(self):
        v = R.Voice()
        v.vag = self.b.vags[3]
        v.adsr1, v.adsr2 = 0x8088, 0xdff1  # prog1: instant attack, decay to 0x4800
        v.pitch = 0x1000
        v.key_on()
        for _ in range(2000):
            v.sample(R.GAUSS)
        self.assertEqual(v.phase, R.SUSTAIN)
        self.assertLessEqual(v.level, 0x4800)
        v.key_off()
        n = 0
        while v.phase != R.OFF and n < 44100 * 20:
            v.sample(R.GAUSS)
            n += 1
        self.assertEqual(v.phase, R.OFF)
        self.assertEqual(v.level, 0)

    def test_oneshot_ends(self):
        v = R.Voice()
        v.vag = self.b.vags[2]  # one-shot (end+mute flag on last block)
        v.adsr1, v.adsr2 = 0x80ff, 0x1fc0
        v.pitch = 0x4000
        v.key_on()
        for _ in range(len(v.vag) // 16 * 28 // 4 + 100):
            v.sample(R.GAUSS)
        self.assertEqual(v.phase, R.OFF)

    def test_alloc_prefers_idle_then_quietest(self):
        snd = R.Snd(self.b, R.Spu())
        self.assertEqual(snd.alloc(0), 0)
        for i, v in enumerate(snd.v):
            v.flag, v.env = (1, 100) if i < 20 else (0, 500 - i)
        self.assertEqual(snd.alloc(0), 23)
        snd.v[21].env = 0
        self.assertEqual(snd.alloc(0), 21)

    def test_two_voices_per_note(self):
        spu = R.Spu()
        snd = R.Snd(self.b, spu)
        snd.event(3, 60, 100, 64)
        snd.flush()
        on = [i for i, v in enumerate(spu.voices) if v.phase != R.OFF]
        self.assertEqual(on, [0, 1])
        self.assertEqual(spu.voices[0].volr, 0)   # tone 0 hard left
        self.assertEqual(spu.voices[1].voll, 0)   # tone 1 hard right
        self.assertGreater(spu.voices[1].pitch, spu.voices[0].pitch)  # detuned by shift 20
        snd.event(3, 60, 0, 64)
        snd.flush()
        self.assertTrue(all(spu.voices[i].phase == R.RELEASE for i in (0, 1)))


if __name__ == '__main__':
    BIOS = sys.argv.pop(1)
    unittest.main()
