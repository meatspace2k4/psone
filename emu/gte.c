/* COP2 Geometry Transformation Engine (per psx-spx "Geometry Transformation Engine") */
#include "psx.h"

typedef struct { s16 x, y, z; } V3;

static V3 V[3];
static u8 RGBC[4];
static u16 OTZ;
static s16 IR[4];
static s16 SX[3], SY[3];
static u16 SZ[4];
static u8 RGBF[3][4];
static u32 RES1;
static s32 MAC[4];
static u32 LZCS, LZCR;
static s16 RT[3][3], LM[3][3], LC[3][3];
static s32 TR[3], BK[3], FC[3];
static s32 OFX, OFY;
static u16 H;
static s16 DQA;
static s32 DQB;
static s16 ZSF3, ZSF4;
static u32 FLAG;

static u8 unr_table[0x101];
static int unr_init;

static int clz32(u32 v) { return v ? __builtin_clz(v) : 32; }

static u32 lzcr_of(u32 v) { return (v & 0x80000000u) ? clz32(~v) : clz32(v); }

u32 gte_read(int r) {
    switch (r) {
    case 0: return (u16)V[0].x | ((u32)(u16)V[0].y << 16);
    case 1: return (u32)(s32)V[0].z;
    case 2: return (u16)V[1].x | ((u32)(u16)V[1].y << 16);
    case 3: return (u32)(s32)V[1].z;
    case 4: return (u16)V[2].x | ((u32)(u16)V[2].y << 16);
    case 5: return (u32)(s32)V[2].z;
    case 6: return RGBC[0] | (RGBC[1] << 8) | (RGBC[2] << 16) | ((u32)RGBC[3] << 24);
    case 7: return OTZ;
    case 8: case 9: case 10: case 11: return (u32)(s32)IR[r - 8];
    case 12: case 13: case 14: return (u16)SX[r - 12] | ((u32)(u16)SY[r - 12] << 16);
    case 15: return (u16)SX[2] | ((u32)(u16)SY[2] << 16);
    case 16: case 17: case 18: case 19: return SZ[r - 16];
    case 20: case 21: case 22: return RGBF[r - 20][0] | (RGBF[r - 20][1] << 8) | (RGBF[r - 20][2] << 16) | ((u32)RGBF[r - 20][3] << 24);
    case 23: return RES1;
    case 24: case 25: case 26: case 27: return (u32)MAC[r - 24];
    case 28: case 29: {
        u32 v = 0;
        for (int i = 0; i < 3; i++) {
            int c = IR[i + 1] >> 7;
            if (c < 0) c = 0;
            if (c > 0x1f) c = 0x1f;
            v |= (u32)c << (5 * i);
        }
        return v;
    }
    case 30: return LZCS;
    case 31: return LZCR;
    case 32: return (u16)RT[0][0] | ((u32)(u16)RT[0][1] << 16);
    case 33: return (u16)RT[0][2] | ((u32)(u16)RT[1][0] << 16);
    case 34: return (u16)RT[1][1] | ((u32)(u16)RT[1][2] << 16);
    case 35: return (u16)RT[2][0] | ((u32)(u16)RT[2][1] << 16);
    case 36: return (u32)(s32)RT[2][2];
    case 37: case 38: case 39: return (u32)TR[r - 37];
    case 40: return (u16)LM[0][0] | ((u32)(u16)LM[0][1] << 16);
    case 41: return (u16)LM[0][2] | ((u32)(u16)LM[1][0] << 16);
    case 42: return (u16)LM[1][1] | ((u32)(u16)LM[1][2] << 16);
    case 43: return (u16)LM[2][0] | ((u32)(u16)LM[2][1] << 16);
    case 44: return (u32)(s32)LM[2][2];
    case 45: case 46: case 47: return (u32)BK[r - 45];
    case 48: return (u16)LC[0][0] | ((u32)(u16)LC[0][1] << 16);
    case 49: return (u16)LC[0][2] | ((u32)(u16)LC[1][0] << 16);
    case 50: return (u16)LC[1][1] | ((u32)(u16)LC[1][2] << 16);
    case 51: return (u16)LC[2][0] | ((u32)(u16)LC[2][1] << 16);
    case 52: return (u32)(s32)LC[2][2];
    case 53: case 54: case 55: return (u32)FC[r - 53];
    case 56: return (u32)OFX;
    case 57: return (u32)OFY;
    case 58: return (u32)(s32)(s16)H; /* hardware bug: sign-extended on read */
    case 59: return (u32)(s32)DQA;
    case 60: return (u32)DQB;
    case 61: return (u32)(s32)ZSF3;
    case 62: return (u32)(s32)ZSF4;
    case 63: return FLAG;
    }
    return 0;
}

static void set_pair(s16 *a, s16 *b, u32 v) { *a = (s16)v; *b = (s16)(v >> 16); }

void gte_write(int r, u32 v) {
    switch (r) {
    case 0: set_pair(&V[0].x, &V[0].y, v); break;
    case 1: V[0].z = (s16)v; break;
    case 2: set_pair(&V[1].x, &V[1].y, v); break;
    case 3: V[1].z = (s16)v; break;
    case 4: set_pair(&V[2].x, &V[2].y, v); break;
    case 5: V[2].z = (s16)v; break;
    case 6: RGBC[0] = v; RGBC[1] = v >> 8; RGBC[2] = v >> 16; RGBC[3] = v >> 24; break;
    case 7: OTZ = (u16)v; break;
    case 8: case 9: case 10: case 11: IR[r - 8] = (s16)v; break;
    case 12: case 13: case 14: set_pair(&SX[r - 12], &SY[r - 12], v); break;
    case 15:
        SX[0] = SX[1]; SY[0] = SY[1];
        SX[1] = SX[2]; SY[1] = SY[2];
        set_pair(&SX[2], &SY[2], v);
        break;
    case 16: case 17: case 18: case 19: SZ[r - 16] = (u16)v; break;
    case 20: case 21: case 22: for (int i = 0; i < 4; i++) RGBF[r - 20][i] = v >> (8 * i); break;
    case 23: RES1 = v; break;
    case 24: case 25: case 26: case 27: MAC[r - 24] = (s32)v; break;
    case 28:
        IR[1] = (s16)((v & 0x1f) << 7);
        IR[2] = (s16)(((v >> 5) & 0x1f) << 7);
        IR[3] = (s16)(((v >> 10) & 0x1f) << 7);
        break;
    case 29: break;
    case 30: LZCS = v; LZCR = lzcr_of(v); break;
    case 31: break;
    case 32: set_pair(&RT[0][0], &RT[0][1], v); break;
    case 33: set_pair(&RT[0][2], &RT[1][0], v); break;
    case 34: set_pair(&RT[1][1], &RT[1][2], v); break;
    case 35: set_pair(&RT[2][0], &RT[2][1], v); break;
    case 36: RT[2][2] = (s16)v; break;
    case 37: case 38: case 39: TR[r - 37] = (s32)v; break;
    case 40: set_pair(&LM[0][0], &LM[0][1], v); break;
    case 41: set_pair(&LM[0][2], &LM[1][0], v); break;
    case 42: set_pair(&LM[1][1], &LM[1][2], v); break;
    case 43: set_pair(&LM[2][0], &LM[2][1], v); break;
    case 44: LM[2][2] = (s16)v; break;
    case 45: case 46: case 47: BK[r - 45] = (s32)v; break;
    case 48: set_pair(&LC[0][0], &LC[0][1], v); break;
    case 49: set_pair(&LC[0][2], &LC[1][0], v); break;
    case 50: set_pair(&LC[1][1], &LC[1][2], v); break;
    case 51: set_pair(&LC[2][0], &LC[2][1], v); break;
    case 52: LC[2][2] = (s16)v; break;
    case 53: case 54: case 55: FC[r - 53] = (s32)v; break;
    case 56: OFX = (s32)v; break;
    case 57: OFY = (s32)v; break;
    case 58: H = (u16)v; break;
    case 59: DQA = (s16)v; break;
    case 60: DQB = (s32)v; break;
    case 61: ZSF3 = (s16)v; break;
    case 62: ZSF4 = (s16)v; break;
    case 63:
        FLAG = v & 0x7ffff000u;
        if (FLAG & 0x7f87e000u) FLAG |= 0x80000000u;
        break;
    }
}

/* ---------------------------------------------------------------- arithmetic with flags */
static int sf, lm;

static s64 A(int i, s64 v) { /* 44-bit MAC1..3 overflow check, result sign-extended to 44 bits */
    static const u32 pos[3] = {1u << 30, 1u << 29, 1u << 28}, neg[3] = {1u << 27, 1u << 26, 1u << 25};
    if (v > 0x7ffffffffffLL) FLAG |= pos[i];
    else if (v < -0x80000000000LL) FLAG |= neg[i];
    return (s64)((u64)v << 20) >> 20;
}

static void set_mac(int i, s64 v, int shift) { /* i = 1..3 */
    v = A(i - 1, v);
    MAC[i] = (s32)(v >> shift);
}

static void set_mac0(s64 v) {
    if (v > 0x7fffffffLL) FLAG |= 1u << 16;
    else if (v < -0x80000000LL) FLAG |= 1u << 15;
    MAC[0] = (s32)v;
}

static s16 lim_ir(int i, s32 v, int l) {
    static const u32 bit[4] = {0, 1u << 24, 1u << 23, 1u << 22};
    s32 lo = l ? 0 : -0x8000;
    if (v < lo) { FLAG |= bit[i]; return (s16)lo; }
    if (v > 0x7fff) { FLAG |= bit[i]; return 0x7fff; }
    return (s16)v;
}

static void mac_to_ir(int l) {
    IR[1] = lim_ir(1, MAC[1], l);
    IR[2] = lim_ir(2, MAC[2], l);
    IR[3] = lim_ir(3, MAC[3], l);
}

static u8 lim_c(int i, s32 v) {
    static const u32 bit[3] = {1u << 21, 1u << 20, 1u << 19};
    if (v < 0) { FLAG |= bit[i]; return 0; }
    if (v > 255) { FLAG |= bit[i]; return 255; }
    return (u8)v;
}

static void push_color(void) {
    memcpy(RGBF[0], RGBF[1], 4);
    memcpy(RGBF[1], RGBF[2], 4);
    RGBF[2][0] = lim_c(0, MAC[1] >> 4);
    RGBF[2][1] = lim_c(1, MAC[2] >> 4);
    RGBF[2][2] = lim_c(2, MAC[3] >> 4);
    RGBF[2][3] = RGBC[3];
}

static void push_z(s32 v) {
    SZ[0] = SZ[1]; SZ[1] = SZ[2]; SZ[2] = SZ[3];
    if (v < 0) { FLAG |= 1u << 18; v = 0; }
    if (v > 0xffff) { FLAG |= 1u << 18; v = 0xffff; }
    SZ[3] = (u16)v;
}

static u32 divide(void) {
    if (!unr_init) {
        for (int i = 0; i <= 0x100; i++) {
            int x = (0x40000 / (i + 0x100) + 1) / 2 - 0x101;
            unr_table[i] = x < 0 ? 0 : x;
        }
        unr_init = 1;
    }
    if ((u32)H < (u32)SZ[3] * 2) {
        int z = __builtin_clz((u32)SZ[3]) - 16;
        u32 n = (u32)H << z;
        u32 d = (u32)SZ[3] << z;
        u32 u = unr_table[(d - 0x7fc0) >> 7] + 0x101;
        d = (0x2000080 - (d * u)) >> 8;
        d = (0x0000080 + (d * u)) >> 8;
        u64 q = ((u64)n * d + 0x8000) >> 16;
        return q > 0x1ffff ? 0x1ffff : (u32)q;
    }
    FLAG |= 1u << 17;
    return 0x1ffff;
}

static void rtp(int vi, int last) {
    s64 x = V[vi].x, y = V[vi].y, z = V[vi].z;
    s64 m[3];
    for (int i = 0; i < 3; i++) {
        s64 v = A(i, ((s64)TR[i] << 12) + RT[i][0] * x);
        v = A(i, v + RT[i][1] * y);
        v = A(i, v + RT[i][2] * z);
        m[i] = v;
        MAC[i + 1] = (s32)(v >> (sf * 12));
    }
    IR[1] = lim_ir(1, MAC[1], lm);
    IR[2] = lim_ir(2, MAC[2], lm);
    /* IR3 saturation flag is computed from MAC3 >> 12 regardless of sf */
    {
        s32 raw = (s32)(m[2] >> 12);
        s32 lo = lm ? 0 : -0x8000;
        if (raw < -0x8000 || raw > 0x7fff) FLAG |= 1u << 22;
        s32 v = MAC[3];
        IR[3] = (s16)(v < lo ? lo : v > 0x7fff ? 0x7fff : v);
    }
    push_z((s32)(m[2] >> 12));
    u32 h = divide();
    s64 sx = (s64)h * IR[1] + OFX;
    set_mac0(sx);
    s64 sy = (s64)h * IR[2] + OFY;
    set_mac0(sy);
    s32 X = (s32)(sx >> 16), Y = (s32)(sy >> 16);
    if (X < -0x400) { FLAG |= 1u << 14; X = -0x400; }
    if (X > 0x3ff) { FLAG |= 1u << 14; X = 0x3ff; }
    if (Y < -0x400) { FLAG |= 1u << 13; Y = -0x400; }
    if (Y > 0x3ff) { FLAG |= 1u << 13; Y = 0x3ff; }
    SX[0] = SX[1]; SY[0] = SY[1];
    SX[1] = SX[2]; SY[1] = SY[2];
    SX[2] = (s16)X; SY[2] = (s16)Y;
    if (last) {
        s64 d = (s64)h * DQA + DQB;
        set_mac0(d);
        s32 i0 = (s32)(d >> 12);
        if (i0 < 0) { FLAG |= 1u << 12; i0 = 0; }
        if (i0 > 0x1000) { FLAG |= 1u << 12; i0 = 0x1000; }
        IR[0] = (s16)i0;
    }
}

/* MAC = (T<<12 + M*v) >> sf, IR = lim(MAC) */
static void mvm(const s16 M[3][3], const s32 T[3], s64 v0, s64 v1, s64 v2) {
    for (int i = 0; i < 3; i++) {
        s64 v = A(i, ((s64)(T ? T[i] : 0) << 12) + M[i][0] * v0);
        v = A(i, v + M[i][1] * v1);
        v = A(i, v + M[i][2] * v2);
        MAC[i + 1] = (s32)(v >> (sf * 12));
    }
    mac_to_ir(lm);
}

static void interp_color(s64 m1, s64 m2, s64 m3) {
    s64 in[3] = {m1, m2, m3};
    s16 t[3];
    for (int i = 0; i < 3; i++) {
        s64 v = A(i, ((s64)FC[i] << 12) - in[i]);
        t[i] = lim_ir(i + 1, (s32)(v >> (sf * 12)), 0);
    }
    for (int i = 0; i < 3; i++) {
        s64 v = A(i, (s64)t[i] * IR[0] + in[i]);
        MAC[i + 1] = (s32)(v >> (sf * 12));
    }
    mac_to_ir(lm);
}

static void nc_light(int vi) { /* IR = lim(L*V); then IR = lim(BK + LC*IR) */
    mvm((const s16(*)[3])LM, 0, V[vi].x, V[vi].y, V[vi].z);
    mvm((const s16(*)[3])LC, BK, IR[1], IR[2], IR[3]);
}

static void color_mul(int depth) {
    s64 m1 = ((s64)RGBC[0] * IR[1]) << 4, m2 = ((s64)RGBC[1] * IR[2]) << 4, m3 = ((s64)RGBC[2] * IR[3]) << 4;
    if (depth) interp_color(m1, m2, m3);
    else {
        set_mac(1, m1, sf * 12);
        set_mac(2, m2, sf * 12);
        set_mac(3, m3, sf * 12);
        mac_to_ir(lm);
    }
}

int gte_cycles(u32 ins) {
    switch (ins & 0x3f) {
    case 0x01: return 15; case 0x06: return 8; case 0x0c: return 6; case 0x10: return 8;
    case 0x11: return 8; case 0x12: return 8; case 0x13: return 19; case 0x14: return 13;
    case 0x16: return 44; case 0x1b: return 17; case 0x1c: return 11; case 0x1e: return 14;
    case 0x20: return 30; case 0x28: return 5; case 0x29: return 8; case 0x2a: return 17;
    case 0x2d: return 5; case 0x2e: return 6; case 0x30: return 23; case 0x3d: return 5;
    case 0x3e: return 5; case 0x3f: return 39;
    }
    return 1;
}

void gte_command(u32 ins) {
    sf = (ins >> 19) & 1;
    lm = (ins >> 10) & 1;
    FLAG = 0;
    switch (ins & 0x3f) {
    case 0x01: rtp(0, 1); break; /* RTPS */
    case 0x30: rtp(0, 0); rtp(1, 0); rtp(2, 1); break; /* RTPT */
    case 0x06: { /* NCLIP */
        s64 v = (s64)SX[0] * SY[1] + (s64)SX[1] * SY[2] + (s64)SX[2] * SY[0]
              - (s64)SX[0] * SY[2] - (s64)SX[1] * SY[0] - (s64)SX[2] * SY[1];
        set_mac0(v);
    } break;
    case 0x0c: { /* OP */
        s64 d1 = RT[0][0], d2 = RT[1][1], d3 = RT[2][2];
        set_mac(1, d2 * IR[3] - d3 * IR[2], sf * 12);
        set_mac(2, d3 * IR[1] - d1 * IR[3], sf * 12);
        set_mac(3, d1 * IR[2] - d2 * IR[1], sf * 12);
        mac_to_ir(lm);
    } break;
    case 0x10: /* DPCS */
        interp_color((s64)RGBC[0] << 16, (s64)RGBC[1] << 16, (s64)RGBC[2] << 16);
        push_color();
        break;
    case 0x11: /* INTPL */
        interp_color((s64)IR[1] << 12, (s64)IR[2] << 12, (s64)IR[3] << 12);
        push_color();
        break;
    case 0x12: { /* MVMVA */
        int mx = (ins >> 17) & 3, vv = (ins >> 15) & 3, cv = (ins >> 13) & 3;
        s16 M[3][3];
        if (mx == 0) memcpy(M, RT, sizeof M);
        else if (mx == 1) memcpy(M, LM, sizeof M);
        else if (mx == 2) memcpy(M, LC, sizeof M);
        else {
            M[0][0] = -(s16)(RGBC[0] << 4); M[0][1] = (s16)(RGBC[0] << 4); M[0][2] = IR[0];
            M[1][0] = M[1][1] = M[1][2] = RT[0][2];
            M[2][0] = M[2][1] = M[2][2] = RT[1][1];
        }
        s64 v0, v1, v2;
        if (vv < 3) { v0 = V[vv].x; v1 = V[vv].y; v2 = V[vv].z; }
        else { v0 = IR[1]; v1 = IR[2]; v2 = IR[3]; }
        const s32 *T = cv == 0 ? TR : cv == 1 ? BK : cv == 2 ? FC : 0;
        if (cv == 2) { /* FC bug: first column only affects flags */
            for (int i = 0; i < 3; i++) {
                s64 f = A(i, ((s64)T[i] << 12) + M[i][0] * v0);
                lim_ir(i + 1, (s32)(f >> (sf * 12)), 0);
                s64 v = A(i, (s64)M[i][1] * v1);
                v = A(i, v + M[i][2] * v2);
                MAC[i + 1] = (s32)(v >> (sf * 12));
            }
            mac_to_ir(lm);
        } else {
            mvm((const s16(*)[3])M, T, v0, v1, v2);
        }
    } break;
    case 0x13: nc_light(0); color_mul(1); push_color(); break; /* NCDS */
    case 0x14: /* CDP */
        mvm((const s16(*)[3])LC, BK, IR[1], IR[2], IR[3]);
        color_mul(1);
        push_color();
        break;
    case 0x16: for (int i = 0; i < 3; i++) { nc_light(i); color_mul(1); push_color(); } break; /* NCDT */
    case 0x1b: nc_light(0); color_mul(0); push_color(); break; /* NCCS */
    case 0x1c: /* CC */
        mvm((const s16(*)[3])LC, BK, IR[1], IR[2], IR[3]);
        color_mul(0);
        push_color();
        break;
    case 0x1e: nc_light(0); push_color(); break; /* NCS */
    case 0x20: for (int i = 0; i < 3; i++) { nc_light(i); push_color(); } break; /* NCT */
    case 0x28: /* SQR */
        set_mac(1, (s64)IR[1] * IR[1], sf * 12);
        set_mac(2, (s64)IR[2] * IR[2], sf * 12);
        set_mac(3, (s64)IR[3] * IR[3], sf * 12);
        mac_to_ir(lm);
        break;
    case 0x29: /* DCPL */
        interp_color(((s64)RGBC[0] * IR[1]) << 4, ((s64)RGBC[1] * IR[2]) << 4, ((s64)RGBC[2] * IR[3]) << 4);
        push_color();
        break;
    case 0x2a: /* DPCT */
        for (int i = 0; i < 3; i++) {
            interp_color((s64)RGBF[0][0] << 16, (s64)RGBF[0][1] << 16, (s64)RGBF[0][2] << 16);
            push_color();
        }
        break;
    case 0x2d: { /* AVSZ3 */
        s64 v = (s64)ZSF3 * (SZ[1] + SZ[2] + SZ[3]);
        set_mac0(v);
        s64 o = v >> 12;
        if (o < 0) { FLAG |= 1u << 18; o = 0; }
        if (o > 0xffff) { FLAG |= 1u << 18; o = 0xffff; }
        OTZ = (u16)o;
    } break;
    case 0x2e: { /* AVSZ4 */
        s64 v = (s64)ZSF4 * (SZ[0] + SZ[1] + SZ[2] + SZ[3]);
        set_mac0(v);
        s64 o = v >> 12;
        if (o < 0) { FLAG |= 1u << 18; o = 0; }
        if (o > 0xffff) { FLAG |= 1u << 18; o = 0xffff; }
        OTZ = (u16)o;
    } break;
    case 0x3d: /* GPF */
        set_mac(1, (s64)IR[0] * IR[1], sf * 12);
        set_mac(2, (s64)IR[0] * IR[2], sf * 12);
        set_mac(3, (s64)IR[0] * IR[3], sf * 12);
        mac_to_ir(lm);
        push_color();
        break;
    case 0x3e: /* GPL */
        set_mac(1, ((s64)MAC[1] << (sf * 12)) + (s64)IR[0] * IR[1], sf * 12);
        set_mac(2, ((s64)MAC[2] << (sf * 12)) + (s64)IR[0] * IR[2], sf * 12);
        set_mac(3, ((s64)MAC[3] << (sf * 12)) + (s64)IR[0] * IR[3], sf * 12);
        mac_to_ir(lm);
        push_color();
        break;
    case 0x3f: for (int i = 0; i < 3; i++) { nc_light(i); color_mul(0); push_color(); } break; /* NCCT */
    default: break;
    }
    if (FLAG & 0x7f87e000u) FLAG |= 0x80000000u;
}
