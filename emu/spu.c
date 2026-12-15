/* SPU: 24 ADPCM voices, ADSR, Gaussian interpolation, reverb with 39-tap FIR resampling.
   Same algorithms as bootsound/render.py, driven by register writes from the emulated CPU. */
#include "psx.h"

static u8 sram[512 * 1024];
static u16 regs[0x200];

static const s16 gauss[512] = {
#include "gauss.inc"
};
static const s32 fir[39] = {
    -0x0001, 0x0000, 0x0002, 0x0000, -0x000A, 0x0000, 0x0023, 0x0000,
    -0x0067, 0x0000, 0x010A, 0x0000, -0x0268, 0x0000, 0x0534, 0x0000,
    -0x0B90, 0x0000, 0x2806, 0x4000, 0x2806, 0x0000, -0x0B90, 0x0000,
    0x0534, 0x0000, -0x0268, 0x0000, 0x010A, 0x0000, -0x0067, 0x0000,
    0x0023, 0x0000, -0x000A, 0x0000, 0x0002, 0x0000, -0x0001};
static const int fpos[5] = {0, 60, 115, 98, 122}, fneg[5] = {0, 0, -52, -55, -60};

enum { ATTACK, DECAY, SUSTAIN, RELEASE, OFF };

typedef struct {
    u32 addr;     /* current block address (bytes) */
    u32 rep;      /* repeat address (bytes) */
    u8 flags;
    s16 buf[31];
    s16 p1, p2;
    int need;
    u32 cnt;
    int phase;
    s32 level;
    u32 ecnt;
} Voice;

static Voice vc[24];
static u32 tsa; /* transfer address, bytes */
static u32 endx;
static u32 rev_cur; /* reverb buffer address, in 16-bit units relative to ESA */
static s32 rin_hist[2][64];
static s32 rup_hist[2][64];
static int rpos;
static s32 rev_out_last[2];

#define R(o) regs[(o) / 2]

static inline s32 clamp16(s32 v) { return v < -0x8000 ? -0x8000 : v > 0x7fff ? 0x7fff : v; }

void spu_reset(void) {
    memset(sram, 0, sizeof sram);
    memset(regs, 0, sizeof regs);
    memset(vc, 0, sizeof vc);
    for (int i = 0; i < 24; i++) vc[i].phase = OFF;
}

static void key_on(int i) {
    Voice *v = &vc[i];
    v->addr = (u32)R(i * 16 + 6) * 8;
    v->rep = v->addr;
    memset(v->buf, 0, sizeof v->buf);
    v->p1 = v->p2 = 0;
    v->need = 1;
    v->cnt = 0;
    v->phase = ATTACK;
    v->level = 0;
    v->ecnt = 0;
    endx &= ~(1u << i);
}

static void key_off(int i) {
    if (vc[i].phase != OFF) { vc[i].phase = RELEASE; vc[i].ecnt = 0; }
}

static void decode(Voice *v) {
    const u8 *b = &sram[v->addr & 0x7fff0];
    int shift = b[0] & 15, filt = (b[0] >> 4) & 7;
    if (shift > 12) shift = 9;
    if (filt > 4) filt = 4;
    v->flags = b[1];
    if (v->flags & 4) v->rep = v->addr;
    s16 nb[31];
    nb[0] = v->buf[28]; nb[1] = v->buf[29]; nb[2] = v->buf[30];
    s32 p1 = v->p1, p2 = v->p2;
    for (int i = 0; i < 28; i++) {
        int nib = (b[2 + i / 2] >> ((i & 1) * 4)) & 15;
        s32 s = ((s16)(nib << 12)) >> shift;
        s += (p1 * fpos[filt] + p2 * fneg[filt] + 32) >> 6;
        s = clamp16(s);
        nb[3 + i] = (s16)s;
        p2 = p1; p1 = s;
    }
    v->p1 = (s16)p1; v->p2 = (s16)p2;
    memcpy(v->buf, nb, sizeof nb);
    v->need = 0;
}

static void tick_env(Voice *v, int idx) {
    if (v->phase == OFF) return;
    u16 a1 = R(idx * 16 + 8), a2 = R(idx * 16 + 10);
    int shift, stepv, expo, dec, target = 0;
    switch (v->phase) {
    case ATTACK: shift = (a1 >> 10) & 31; stepv = (a1 >> 8) & 3; expo = (a1 >> 15) & 1; dec = 0; break;
    case DECAY: shift = (a1 >> 4) & 15; stepv = 0; expo = 1; dec = 1;
        target = ((a1 & 15) + 1) * 0x800; if (target > 0x7fff) target = 0x7fff; break;
    case SUSTAIN: shift = (a2 >> 8) & 31; stepv = (a2 >> 6) & 3; expo = (a2 >> 15) & 1; dec = (a2 >> 14) & 1; break;
    default: shift = a2 & 31; stepv = 0; expo = (a2 >> 5) & 1; dec = 1; break;
    }
    int rate = (v->phase == DECAY || v->phase == RELEASE) ? (shift << 2) : ((shift << 2) | stepv);
    if (rate == 0x7f && v->phase == SUSTAIN) return;
    s32 step = 7 - stepv;
    if (dec) step = ~step;
    step <<= (11 - shift > 0 ? 11 - shift : 0);
    u32 inc = 0x8000 >> (shift - 11 > 0 ? shift - 11 : 0);
    s32 lvl = v->level;
    if (expo && !dec && lvl > 0x6000) {
        if (shift < 10) step >>= 2;
        else if (shift >= 11) inc >>= 2;
        else { step >>= 1; inc >>= 1; }
    } else if (expo && dec) {
        step = (s32)(((s64)step * lvl) >> 15);
    }
    if (inc < 1) inc = 1;
    v->ecnt += inc;
    if (!(v->ecnt & 0x8000)) return;
    v->ecnt = 0;
    lvl += step;
    if (!dec) lvl = clamp16(lvl);
    else if (lvl < 0) lvl = 0;
    v->level = lvl;
    if (v->phase == ATTACK && lvl >= 0x7fff) v->phase = DECAY;
    else if (v->phase == DECAY && lvl <= target) v->phase = SUSTAIN;
    else if (v->phase == RELEASE && lvl <= 0) v->phase = OFF;
}

static s32 voice_sample(int i) {
    Voice *v = &vc[i];
    if (v->phase == OFF) return 0;
    if (v->need) decode(v);
    int si = v->cnt >> 12, ix = (v->cnt >> 4) & 0xff;
    s32 out = ((gauss[0xff - ix] * v->buf[si]) >> 15) + ((gauss[0x1ff - ix] * v->buf[si + 1]) >> 15)
            + ((gauss[0x100 + ix] * v->buf[si + 2]) >> 15) + ((gauss[ix] * v->buf[si + 3]) >> 15);
    out = (out * v->level) >> 15;
    tick_env(v, i);
    u32 step = R(i * 16 + 4);
    if (step > 0x4000) step = 0x4000;
    v->cnt += step;
    if ((v->cnt >> 12) >= 28) {
        v->cnt -= 28 << 12;
        if (v->flags & 1) {
            endx |= 1u << i;
            v->addr = v->rep;
            if (!(v->flags & 2)) { v->phase = OFF; v->level = 0; }
        } else {
            v->addr = (v->addr + 16) & 0x7ffff;
        }
        v->need = 1;
    }
    return out;
}

/* ---------------------------------------------------------------- reverb (22.05 kHz core) */
static inline u32 rv_addr(u32 off_units, s32 extra) {
    u32 base = (u32)R(0x1a2) * 4; /* in 16-bit units */
    u32 size = 0x40000 - base;
    if (!size) return base;
    u32 rel = (rev_cur + off_units * 4 + (u32)(extra + (s32)size)) % size;
    return base + rel;
}
static inline s32 rv_rd(u32 o, s32 extra) { u32 a = rv_addr(o, extra); return (s16)(sram[a * 2] | (sram[a * 2 + 1] << 8)); }
static inline void rv_wr(u32 o, s32 v) {
    if (!(R(0x1aa) & 0x80)) return;
    u32 a = rv_addr(o, 0);
    v = clamp16(v);
    sram[a * 2] = (u8)v; sram[a * 2 + 1] = (u8)(v >> 8);
}

static void reverb_core(s32 inL, s32 inR, s32 *oL, s32 *oR) {
#define RG(i) regs[0x1c0 / 2 + (i)]
#define SV(i) ((s32)(s16)RG(i))
    u32 dAPF1 = RG(0), dAPF2 = RG(1);
    s32 vIIR = SV(2), vC1 = SV(3), vC2 = SV(4), vC3 = SV(5), vC4 = SV(6), vWALL = SV(7), vAPF1 = SV(8), vAPF2 = SV(9);
    u32 mLSAME = RG(10), mRSAME = RG(11), mLC1 = RG(12), mRC1 = RG(13), mLC2 = RG(14), mRC2 = RG(15);
    u32 dLSAME = RG(16), dRSAME = RG(17), mLDIFF = RG(18), mRDIFF = RG(19), mLC3 = RG(20), mRC3 = RG(21);
    u32 mLC4 = RG(22), mRC4 = RG(23), dLDIFF = RG(24), dRDIFF = RG(25), mLAPF1 = RG(26), mRAPF1 = RG(27);
    u32 mLAPF2 = RG(28), mRAPF2 = RG(29);
    s32 vLIN = SV(30), vRIN = SV(31);
    s32 Lin = (vLIN * inL) >> 15, Rin = (vRIN * inR) >> 15;
    s32 ls1 = rv_rd(mLSAME, -1), rs1 = rv_rd(mRSAME, -1), ld1 = rv_rd(mLDIFF, -1), rd1 = rv_rd(mRDIFF, -1);
    rv_wr(mLSAME, ((((Lin + ((rv_rd(dLSAME, 0) * vWALL) >> 15) - ls1) * vIIR) >> 15) + ls1));
    rv_wr(mRSAME, ((((Rin + ((rv_rd(dRSAME, 0) * vWALL) >> 15) - rs1) * vIIR) >> 15) + rs1));
    rv_wr(mLDIFF, ((((Lin + ((rv_rd(dRDIFF, 0) * vWALL) >> 15) - ld1) * vIIR) >> 15) + ld1));
    rv_wr(mRDIFF, ((((Rin + ((rv_rd(dLDIFF, 0) * vWALL) >> 15) - rd1) * vIIR) >> 15) + rd1));
    s32 Lo = (vC1 * rv_rd(mLC1, 0) + vC2 * rv_rd(mLC2, 0) + vC3 * rv_rd(mLC3, 0) + vC4 * rv_rd(mLC4, 0)) >> 15;
    s32 Ro = (vC1 * rv_rd(mRC1, 0) + vC2 * rv_rd(mRC2, 0) + vC3 * rv_rd(mRC3, 0) + vC4 * rv_rd(mRC4, 0)) >> 15;
    s32 a = rv_rd(mLAPF1 - dAPF1, 0);
    Lo = Lo - ((vAPF1 * a) >> 15); rv_wr(mLAPF1, Lo); Lo = ((clamp16(Lo) * vAPF1) >> 15) + a;
    a = rv_rd(mRAPF1 - dAPF1, 0);
    Ro = Ro - ((vAPF1 * a) >> 15); rv_wr(mRAPF1, Ro); Ro = ((clamp16(Ro) * vAPF1) >> 15) + a;
    a = rv_rd(mLAPF2 - dAPF2, 0);
    Lo = Lo - ((vAPF2 * a) >> 15); rv_wr(mLAPF2, Lo); Lo = ((clamp16(Lo) * vAPF2) >> 15) + a;
    a = rv_rd(mRAPF2 - dAPF2, 0);
    Ro = Ro - ((vAPF2 * a) >> 15); rv_wr(mRAPF2, Ro); Ro = ((clamp16(Ro) * vAPF2) >> 15) + a;
    *oL = clamp16(Lo);
    *oR = clamp16(Ro);
    u32 base = (u32)R(0x1a2) * 4, size = 0x40000 - base;
    if (size) rev_cur = (rev_cur + 1) % size;
#undef RG
#undef SV
}

static void reverb(s32 inL, s32 inR, s32 *outL, s32 *outR) {
    rin_hist[0][rpos & 63] = inL;
    rin_hist[1][rpos & 63] = inR;
    s32 y[2] = {0, 0};
    int produced = rpos & 1;
    if (produced) {
        s32 d[2];
        for (int c = 0; c < 2; c++) {
            s64 acc = 0;
            for (int k = 0; k < 39; k++) acc += (s64)fir[k] * rin_hist[c][(rpos - 38 + k) & 63];
            d[c] = clamp16((s32)(acc >> 15));
        }
        reverb_core(d[0], d[1], &y[0], &y[1]);
    }
    for (int c = 0; c < 2; c++) {
        rup_hist[c][rpos & 63] = produced ? y[c] : 0;
        s64 acc = 0;
        for (int k = 0; k < 39; k++) acc += (s64)fir[k] * rup_hist[c][(rpos - k) & 63];
        s32 up = clamp16((s32)(acc >> 14));
        s32 vol = (s16)R(0x184 + 2 * c);
        (c ? outR : outL)[0] = (up * vol) >> 15;
    }
    rpos++;
}

void spu_sample(s16 *l, s16 *r) {
    s32 dl = 0, dr = 0, wl = 0, wr = 0;
    u32 eon = R(0x198) | ((u32)R(0x19a) << 16);
    for (int i = 0; i < 24; i++) {
        if (vc[i].phase == OFF) continue;
        s32 s = voice_sample(i);
        s32 vl = (s16)(R(i * 16 + 0) << 1), vr = (s16)(R(i * 16 + 2) << 1);
        if (R(i * 16 + 0) & 0x8000) vl = 0x7fff; /* sweep mode not used by the BIOS */
        if (R(i * 16 + 2) & 0x8000) vr = 0x7fff;
        s32 L = (s * vl) >> 15, Rr = (s * vr) >> 15;
        dl += L; dr += Rr;
        if (eon >> i & 1) { wl += L; wr += Rr; }
    }
    s32 rl, rr;
    reverb(clamp16(wl), clamp16(wr), &rl, &rr);
    u16 cnt = R(0x1aa);
    s32 ml = (s16)(R(0x180) << 1), mr = (s16)(R(0x182) << 1);
    if (!(cnt & 0x4000)) { ml = mr = 0; } /* mute */
    if (!(cnt & 0x8000)) { dl = dr = rl = rr = 0; }
    *l = (s16)((clamp16(dl + rl) * ml) >> 15);
    *r = (s16)((clamp16(dr + rr) * mr) >> 15);
}

/* SPU DMA request line: asserted while SPUCNT selects DMA write (2) or DMA read (3) transfer mode */
int spu_dma_request(void) { return ((R(0x1aa) >> 4) & 3) >= 2; }

u16 spu_read(u32 off) {
    off &= 0x3fe;
    if (off < 0x180) {
        int i = off >> 4;
        if ((off & 15) == 0xc) return (u16)vc[i].level;
        if ((off & 15) == 0xe) return (u16)(vc[i].rep / 8);
        return R(off);
    }
    switch (off) {
    case 0x19c: return (u16)endx;
    case 0x19e: return (u16)(endx >> 16);
    case 0x1a6: return (u16)(tsa / 8);
    case 0x1ae: {
        u16 cnt = R(0x1aa);
        int mode = (cnt >> 4) & 3;
        return (cnt & 0x3f) | (mode == 2 ? 0x100 : 0) | (mode == 3 ? 0x200 : 0) | ((cnt & 0x20) ? 0x80 : 0);
    }
    case 0x1b8: return R(0x180);
    case 0x1ba: return R(0x182);
    }
    if (off >= 0x200) return 0;
    return R(off);
}

void spu_write(u32 off, u16 v) {
    off &= 0x3fe;
    if (off < 0x200) R(off) = v;
    if (off < 0x180) {
        int i = off >> 4;
        if ((off & 15) == 0xe) vc[i].rep = (u32)v * 8;
        if ((off & 15) == 0xc) vc[i].level = (s16)v;
        return;
    }
    switch (off) {
    case 0x188: for (int i = 0; i < 16; i++) if (v >> i & 1) key_on(i); break;
    case 0x18a: for (int i = 0; i < 8; i++) if (v >> i & 1) key_on(16 + i); break;
    case 0x18c: for (int i = 0; i < 16; i++) if (v >> i & 1) key_off(i); break;
    case 0x18e: for (int i = 0; i < 8; i++) if (v >> i & 1) key_off(16 + i); break;
    case 0x1a2: rev_cur = 0; break;
    case 0x1a6: tsa = (u32)v * 8; break;
    case 0x1a8:
        sram[tsa & 0x7ffff] = (u8)v; sram[(tsa + 1) & 0x7ffff] = (u8)(v >> 8);
        tsa = (tsa + 2) & 0x7ffff;
        break;
    }
}

void spu_dma_write(u32 v) {
    spu_write(0x1a8, (u16)v);
    spu_write(0x1a8, (u16)(v >> 16));
}

u32 spu_dma_read(void) {
    u32 v = sram[tsa] | (sram[(tsa + 1) & 0x7ffff] << 8) | (sram[(tsa + 2) & 0x7ffff] << 16) | ((u32)sram[(tsa + 3) & 0x7ffff] << 24);
    tsa = (tsa + 4) & 0x7ffff;
    return v;
}
