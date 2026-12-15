/* R3000A interpreter: load delay slots, branch delay slots, COP0 exceptions, COP2 (GTE) transfers */
#include "psx.h"

u32 cpu_regs[32];
static u32 hi, lo;
u32 cpu_pc;
static u32 next_pc, cur_pc;
static u32 cop0[32];
static int in_delay, branch_taken;
static int ld_reg;
static u32 ld_val;
static int ld_cancel;

#define SR cop0[12]
#define CAUSE cop0[13]
#define EPC cop0[14]

enum { EX_INT = 0, EX_ADEL = 4, EX_ADES = 5, EX_SYS = 8, EX_BP = 9, EX_RI = 10, EX_CPU = 11, EX_OV = 12 };

void cpu_reset(void) {
    memset(cpu_regs, 0, sizeof cpu_regs);
    memset(cop0, 0, sizeof cop0);
    cpu_pc = 0xbfc00000;
    next_pc = cpu_pc + 4;
    cop0[15] = 0x00000002; /* PRId */
    SR = 0x00400000;       /* BEV */
}

static inline void set_reg(int r, u32 v) {
    if (r == ld_reg) ld_cancel = 1;
    cpu_regs[r] = v;
    cpu_regs[0] = 0;
}

void failfast(const char *what, u32 a, u32 v);
static void exception(int code) {
    /* address errors, reserved/coprocessor-unusable instructions and breakpoints are faults in lab runs */
    if (code == EX_ADEL || code == EX_ADES || code == EX_RI || code == EX_CPU || code == EX_BP)
        failfast(code == EX_ADEL ? "cpu: address error (load)" : code == EX_ADES ? "cpu: address error (store)"
                 : code == EX_RI ? "cpu: reserved instruction" : code == EX_CPU ? "cpu: coprocessor unusable"
                 : "cpu: break", cop0[8], bus_read(cur_pc, 4));
    u32 mode = SR & 0x3f;
    SR = (SR & ~0x3fu) | ((mode << 2) & 0x3f);
    CAUSE = (CAUSE & ~0x8000007cu) | ((u32)code << 2);
    if (in_delay) {
        EPC = cur_pc - 4;
        CAUSE |= 0x80000000u;
    } else {
        EPC = cur_pc;
    }
    cpu_pc = (SR & 0x400000) ? 0xbfc00180 : 0x80000080;
    next_pc = cpu_pc + 4;
}


static void branch(u32 target) {
    next_pc = target;
    branch_taken = 1;
}

int trace_pc_hits;
static u32 cpu_call_raw(u32 addr, u32 a0);

/* timing: I-cache (4 KB, 16-byte lines), memory wait states, mult/div latency */
static u32 icache_tag[256];
static u64 ctime, hilo_ready;
static u32 stall;

/* CPU write queue: stores retire to memory in the background, wq_drain cycles each, back to back; a load
   that goes out to the bus waits until the queue has drained (the scratchpad sits inside the CPU and is
   exempt). With RAM reads at 1+4 cycles (cpu/access-time: 5.2 on console), a drain of 5 keeps the
   measured boot of crash_pvd.bin where the RAM-read-6 model had it (8003f080 at 195 vs 191, "Execute !"
   at 926 vs 933). A drain of 8 would match dma/chain-looping's 16040-cycle store/load loop exactly but
   moves the boot 24 fields later: the single drain figure cannot fit both, so PSX_WQ=<n> overrides it. */
static u64 wq_until;
static int wq_drain = -1;
static int on_bus(u32 a) { u32 p = a & 0x1fffffff; return !(p >= 0x1f800000 && p < 0x1f800400) && a != 0xfffe0130; }
static void wq_load(u32 a) {
    if (on_bus(a) && wq_until > ctime + stall) stall += (u32)(wq_until - (ctime + stall));
}
static void wq_store(u32 a) {
    if (wq_drain < 0) wq_drain = getenv("PSX_WQ") ? atoi(getenv("PSX_WQ")) : 5;
    if (!on_bus(a) || !wq_drain) return;
    u64 s = wq_until > ctime + stall ? wq_until : ctime + stall;
    wq_until = s + (u64)wq_drain;
}

static void hilo_stall(void) { if (ctime < hilo_ready) stall += (u32)(hilo_ready - ctime); }
static void mul_lat(u32 a, int sign) { /* latencies less the issuing instruction's own cycle */
    s32 s = (s32)a;
    int t;
    if (sign && s < 0) t = s >= -2048 ? 5 : s >= -1048576 ? 8 : 12;
    else t = a < 0x800 ? 5 : a < 0x100000 ? 8 : 12;
    hilo_ready = ctime + t;
}

/* instruction fetch: 1 cycle, plus the uncached read, or an I-cache line fill from the word onwards
   (RAM fills cost 1 cycle per word, ROM fills a full word access per word) */
static u32 fetch_cost(u32 pc) {
    u32 pa = pc & 0x1fffffff;
    int is_ram = pa < 0x00800000;
    if (pc >= 0xa0000000u) return 1 + (is_ram ? 6 : (u32)bus_cost(pc, 4));
    u32 idx = (pa >> 4) & 0xff, tag = (pa >> 4) | 0x80000000u;
    if (icache_tag[idx] == tag) return 1;
    icache_tag[idx] = tag;
    u32 words = 4 - ((pa >> 2) & 3);
    return 1 + (is_ram ? words : words * (u32)bus_cost(pc, 4));
}

static void step_inner(void) {
    cur_pc = cpu_pc;
    int was_delay = branch_taken;
    in_delay = was_delay;
    branch_taken = 0;

    /* interrupts */
    if ((SR & 1) && (SR & CAUSE & 0xff00)) {
        u32 ins = bus_read(cpu_pc, 4);
        if (ld_reg) { cpu_regs[ld_reg] = ld_val; ld_reg = 0; }
        if ((ins >> 25) == 0x25) gte_command(ins); /* GTE op executes before the IRQ is taken */
        exception(EX_INT);
        cur_pc = cpu_pc;
        in_delay = 0;
        return;
    }

    if (cpu_pc & 3) {
        cop0[8] = cpu_pc;
        exception(EX_ADEL);
        return;
    }
    u32 ins = bus_read(cpu_pc, 4);
    cpu_pc = next_pc;
    next_pc += 4;

    int p_reg = ld_reg;
    u32 p_val = ld_val;
    ld_reg = 0;
    ld_cancel = 0;
    int new_ld_reg = 0;
    u32 new_ld_val = 0;

    u32 op = ins >> 26, rs = (ins >> 21) & 31, rt = (ins >> 16) & 31, rd = (ins >> 11) & 31;
    u32 sh = (ins >> 6) & 31, fn = ins & 63;
    u32 imm = ins & 0xffff;
    u32 simm = (u32)(s32)(s16)imm;
    u32 S = cpu_regs[rs], T = cpu_regs[rt];

    /* the pending load lands after this instruction reads its operands, unless it writes rt itself */
    ld_reg = p_reg; /* so set_reg can cancel it */

#define LOADV(r, v) do { new_ld_reg = (r); new_ld_val = (v); } while (0)

    switch (op) {
    case 0x00:
        switch (fn) {
        case 0x00: set_reg(rd, T << sh); break;
        case 0x02: set_reg(rd, T >> sh); break;
        case 0x03: set_reg(rd, (u32)((s32)T >> sh)); break;
        case 0x04: set_reg(rd, T << (S & 31)); break;
        case 0x06: set_reg(rd, T >> (S & 31)); break;
        case 0x07: set_reg(rd, (u32)((s32)T >> (S & 31))); break;
        case 0x08: branch(S); break;
        case 0x09: set_reg(rd, cur_pc + 8); branch(S); break;
        case 0x0c: exception(EX_SYS); goto out;
        case 0x0d: exception(EX_BP); goto out;
        case 0x10: hilo_stall(); set_reg(rd, hi); break;
        case 0x11: hi = S; break;
        case 0x12: hilo_stall(); set_reg(rd, lo); break;
        case 0x13: lo = S; break;
        case 0x18: { mul_lat(S, 1); s64 r = (s64)(s32)S * (s64)(s32)T; lo = (u32)r; hi = (u32)(r >> 32); } break;
        case 0x19: { mul_lat(S, 0); u64 r = (u64)S * (u64)T; lo = (u32)r; hi = (u32)(r >> 32); } break;
        case 0x1a: { hilo_ready = ctime + 35;
            s32 n = (s32)S, d = (s32)T;
            if (d == 0) { hi = (u32)n; lo = n >= 0 ? 0xffffffffu : 1; }
            else if ((u32)n == 0x80000000u && d == -1) { hi = 0; lo = 0x80000000u; }
            else { hi = (u32)(n % d); lo = (u32)(n / d); }
        } break;
        case 0x1b: hilo_ready = ctime + 35;
            if (T == 0) { hi = S; lo = 0xffffffffu; }
            else { hi = S % T; lo = S / T; }
            break;
        case 0x20: { s32 r; if (__builtin_add_overflow((s32)S, (s32)T, &r)) { exception(EX_OV); goto out; } set_reg(rd, (u32)r); } break;
        case 0x21: set_reg(rd, S + T); break;
        case 0x22: { s32 r; if (__builtin_sub_overflow((s32)S, (s32)T, &r)) { exception(EX_OV); goto out; } set_reg(rd, (u32)r); } break;
        case 0x23: set_reg(rd, S - T); break;
        case 0x24: set_reg(rd, S & T); break;
        case 0x25: set_reg(rd, S | T); break;
        case 0x26: set_reg(rd, S ^ T); break;
        case 0x27: set_reg(rd, ~(S | T)); break;
        case 0x2a: set_reg(rd, (s32)S < (s32)T); break;
        case 0x2b: set_reg(rd, S < T); break;
        default: exception(EX_RI); goto out;
        }
        break;
    case 0x01: {
        int ge = rt & 1, link = (rt & 0x1e) == 0x10;
        int cond = ((s32)S < 0) ^ ge;
        if (link) set_reg(31, cur_pc + 8);
        if (cond) branch(cpu_pc + (simm << 2));
    } break;
    case 0x02: branch((cpu_pc & 0xf0000000u) | ((ins & 0x3ffffff) << 2)); break;
    case 0x03: set_reg(31, cur_pc + 8); branch((cpu_pc & 0xf0000000u) | ((ins & 0x3ffffff) << 2)); break;
    case 0x04: if (S == T) branch(cpu_pc + (simm << 2)); break;
    case 0x05: if (S != T) branch(cpu_pc + (simm << 2)); break;
    case 0x06: if ((s32)S <= 0) branch(cpu_pc + (simm << 2)); break;
    case 0x07: if ((s32)S > 0) branch(cpu_pc + (simm << 2)); break;
    case 0x08: { s32 r; if (__builtin_add_overflow((s32)S, (s32)simm, &r)) { exception(EX_OV); goto out; } set_reg(rt, (u32)r); } break;
    case 0x09: set_reg(rt, S + simm); break;
    case 0x0a: set_reg(rt, (s32)S < (s32)simm); break;
    case 0x0b: set_reg(rt, S < simm); break;
    case 0x0c: set_reg(rt, S & imm); break;
    case 0x0d: set_reg(rt, S | imm); break;
    case 0x0e: set_reg(rt, S ^ imm); break;
    case 0x0f: set_reg(rt, imm << 16); break;
    case 0x10: /* COP0 */
        switch (rs) {
        case 0x00: LOADV(rt, cop0[rd]); break;
        case 0x04:
            if (rd == 13) CAUSE = (CAUSE & ~0x300u) | (T & 0x300);
            else cop0[rd] = T;
            break;
        case 0x10:
            if (fn == 0x10) SR = (SR & ~0xfu) | ((SR >> 2) & 0xf);
            break;
        default: break;
        }
        break;
    case 0x12: /* COP2 */
        if (ins & (1u << 25)) { gte_command(ins); stall += gte_cycles(ins); break; }
        switch (rs) {
        case 0x00: LOADV(rt, gte_read(rd)); break;
        case 0x02: LOADV(rt, gte_read(rd + 32)); break;
        case 0x04: gte_write(rd, T); break;
        case 0x06: gte_write(rd + 32, T); break;
        default: break;
        }
        break;
    case 0x11: case 0x13: exception(EX_CPU); goto out;
    case 0x20: case 0x21: case 0x23: case 0x24: case 0x25: {
        u32 a = S + simm;
        if ((op == 0x21 || op == 0x25) && (a & 1)) { cop0[8] = a; exception(EX_ADEL); goto out; }
        if (op == 0x23 && (a & 3)) { cop0[8] = a; exception(EX_ADEL); goto out; }
        if (SR & 0x10000) { LOADV(rt, 0); break; }
        wq_load(a);
        u32 v;
        switch (op) {
        case 0x20: v = (u32)(s32)(s8)bus_read(a, 1); break;
        case 0x21: v = (u32)(s32)(s16)bus_read(a, 2); break;
        case 0x23: v = bus_read(a, 4); break;
        case 0x24: v = bus_read(a, 1) & 0xff; break;
        default: v = bus_read(a, 2) & 0xffff; break;
        }
        LOADV(rt, v);
    } break;
    case 0x22: case 0x26: { /* LWL / LWR merge with the in-flight load */
        u32 a = S + simm;
        u32 cur = (p_reg == (int)rt) ? p_val : T;
        wq_load(a);
        u32 w = bus_read(a & ~3u, 4);
        u32 v;
        if (op == 0x22) {
            switch (a & 3) {
            case 0: v = (cur & 0x00ffffff) | (w << 24); break;
            case 1: v = (cur & 0x0000ffff) | (w << 16); break;
            case 2: v = (cur & 0x000000ff) | (w << 8); break;
            default: v = w; break;
            }
        } else {
            switch (a & 3) {
            case 0: v = w; break;
            case 1: v = (cur & 0xff000000) | (w >> 8); break;
            case 2: v = (cur & 0xffff0000) | (w >> 16); break;
            default: v = (cur & 0xffffff00) | (w >> 24); break;
            }
        }
        LOADV(rt, v);
    } break;
    case 0x28: case 0x29: case 0x2b: {
        u32 a = S + simm;
        if (op == 0x29 && (a & 1)) { cop0[8] = a; exception(EX_ADES); goto out; }
        if (op == 0x2b && (a & 3)) { cop0[8] = a; exception(EX_ADES); goto out; }
        if (SR & 0x10000) { icache_tag[((S + simm) >> 4) & 0xff] = 0; break; } /* isolated: invalidates I-cache line */
        wq_store(a);
        bus_write(a, T, op == 0x28 ? 1 : op == 0x29 ? 2 : 4);
    } break;
    case 0x2a: case 0x2e: {
        u32 a = S + simm;
        if (SR & 0x10000) break;
        u32 bw = bus_wait; /* the merge read is the emulator's, not a bus cycle: SWL/SWR are plain stores */
        u32 w = bus_read(a & ~3u, 4), v;
        bus_wait = bw;
        wq_store(a);
        if (op == 0x2a) {
            switch (a & 3) {
            case 0: v = (w & 0xffffff00) | (T >> 24); break;
            case 1: v = (w & 0xffff0000) | (T >> 16); break;
            case 2: v = (w & 0xff000000) | (T >> 8); break;
            default: v = T; break;
            }
        } else {
            switch (a & 3) {
            case 0: v = T; break;
            case 1: v = (w & 0x000000ff) | (T << 8); break;
            case 2: v = (w & 0x0000ffff) | (T << 16); break;
            default: v = (w & 0x00ffffff) | (T << 24); break;
            }
        }
        bus_write(a & ~3u, v, 4);
    } break;
    case 0x32: { u32 a = S + simm; wq_load(a); gte_write(rt, bus_read(a, 4)); } break;
    case 0x3a: { u32 a = S + simm; wq_store(a); bus_write(a, gte_read(rt), 4); } break;
    case 0x30: case 0x31: case 0x33: case 0x38: case 0x39: case 0x3b:
        exception(EX_CPU); goto out;
    default: exception(EX_RI); goto out;
    }
    /* retire the old pending load unless this instruction overwrote that register */
    if (p_reg && !ld_cancel && p_reg != new_ld_reg) cpu_regs[p_reg] = p_val;
    cpu_regs[0] = 0;
    ld_reg = new_ld_reg;
    ld_val = new_ld_val;
    return;
out:
    if (p_reg && !ld_cancel) cpu_regs[p_reg] = p_val;
    cpu_regs[0] = 0;
    ld_reg = 0;
}

/* PSX_EXE=<path>: when the BIOS reaches the shell entry (0x80030000, kernel fully initialised), load a
   PS-X EXE there instead and jump to it (same hook point as DuckStation's fast boot) */
static void sideload_exe(void) {
    static int done;
    const char *p = getenv("PSX_EXE");
    if (done || !p) return;
    done = 1;
    FILE *f = fopen(p, "rb");
    if (!f) { fprintf(stderr, "PSX_EXE: cannot open %s\n", p); exit(1); }
    u8 h[0x800];
    if (fread(h, 1, sizeof h, f) != sizeof h || memcmp(h, "PS-X EXE", 8)) { fprintf(stderr, "PSX_EXE: bad header\n"); exit(1); }
    u32 w[0x40];
    memcpy(w, h, sizeof w);
    u32 pc0 = w[4], gp0 = w[5], taddr = w[6], tsize = w[7], baddr = w[10], bsize = w[11], saddr = w[12], ssize = w[13];
    if (fread(ram + (taddr & (RAM_SIZE - 1)), 1, tsize, f) != tsize) { fprintf(stderr, "PSX_EXE: short file\n"); exit(1); }
    fclose(f);
    if (bsize) memset(ram + (baddr & (RAM_SIZE - 1)), 0, bsize);
    memset(icache_tag, 0, sizeof icache_tag);
    cpu_regs[28] = gp0;
    if (saddr) cpu_regs[29] = cpu_regs[30] = saddr + ssize;
    cpu_pc = pc0;
    next_pc = pc0 + 4;
    branch_taken = 0;
}

u32 cpu_step(void) {
    if (cpu_pc == 0x80030000u) sideload_exe();
    u32 pc = cpu_pc;
    u32 fc = fetch_cost(pc);
    bus_wait = 0;
    stall = 0;
    step_inner();
    u32 own = (u32)bus_cost(pc, 4); /* the fetch went through bus_read too; its cost is in fc */
    u32 w = bus_wait > own ? bus_wait - own : 0;
    u32 cost = fc + w + stall;
    ctime += cost;
    return cost;
}

/* Call a BIOS routine on the emulated CPU (interrupts masked, stack in the scratchpad) and return v0.
   The whole CPU state and the scratchpad are saved and restored, so the running machine is untouched. */
u32 cpu_call(u32 addr, u32 a0) {
    u32 s_regs[32], s_cop0[32], s_hi = hi, s_lo = lo, s_pc = cpu_pc, s_npc = next_pc, s_cur = cur_pc;
    int s_del = in_delay, s_bt = branch_taken, s_ldr = ld_reg, s_ldc = ld_cancel;
    u32 s_ldv = ld_val, s_itag[256];
    u64 s_ct = ctime, s_hr = hilo_ready;
    u32 s_st = stall, s_bw = bus_wait;
    u8 s_scr[1024];
    memcpy(s_regs, cpu_regs, sizeof s_regs);
    memcpy(s_cop0, cop0, sizeof s_cop0);
    memcpy(s_itag, icache_tag, sizeof s_itag);
    memcpy(s_scr, scratch, sizeof s_scr);
    u32 r = cpu_call_raw(addr, a0);
    memcpy(cpu_regs, s_regs, sizeof s_regs);
    memcpy(cop0, s_cop0, sizeof s_cop0);
    memcpy(icache_tag, s_itag, sizeof s_itag);
    memcpy(scratch, s_scr, sizeof s_scr);
    hi = s_hi; lo = s_lo; cpu_pc = s_pc; next_pc = s_npc; cur_pc = s_cur;
    in_delay = s_del; branch_taken = s_bt; ld_reg = s_ldr; ld_cancel = s_ldc; ld_val = s_ldv;
    ctime = s_ct; hilo_ready = s_hr; stall = s_st; bus_wait = s_bw;
    return r;
}

static u32 cpu_call_raw(u32 addr, u32 a0) {
    const u32 RET = 0xbfc7fff0; /* never executed: we stop when the PC reaches it */
    SR &= ~1u;
    cpu_regs[4] = a0;
    cpu_regs[31] = RET;
    cpu_regs[29] = 0x1f8003c0;
    cpu_pc = addr;
    next_pc = addr + 4;
    branch_taken = 0;
    ld_reg = 0;
    for (int n = 0; n < 100000 && cpu_pc != RET; n++) step_inner();
    return cpu_pc == RET ? cpu_regs[2] : 0xffffffffu;
}

void cpu_set_irq_line(int on) {
    if (on) CAUSE |= 0x400; else CAUSE &= ~0x400u;
}

/* read-only view for the debug server (debug.c) */
void cpu_debug_state(u32 *h, u32 *l, u32 *c0) {
    *h = hi;
    *l = lo;
    memcpy(c0, cop0, sizeof cop0);
}
