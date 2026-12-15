/* Memory map, interrupt controller, DMA, timers, SIO, scheduler and main loop */
#include "psx.h"
#include <time.h>

u8 *ram, *bios;
u8 scratch[1024];
u64 cycles;

static u32 i_stat, i_mask;
static u32 memctrl[16], ram_size_reg, cache_ctrl;
void cpu_set_irq_line(int on);

static void recalc_timing(void);
static FILE *ticks_log;
static u64 flips; /* display-buffer flips so far */
static unsigned long long frame_no_get(void);
u64 bus_frame(void);
static void irq_update(void) { cpu_set_irq_line((i_stat & i_mask) != 0); }
void irq_raise(int n) { i_stat |= 1u << n; irq_update(); }

/* ------------------------------------------------------------------ unknown access log */
/* PSX_FAILFAST: lab testing stops at the first fault, with exit code 2 and the context on stderr */
void failfast(const char *what, u32 a, u32 v) {
    int dbg_fault(const char *what, u32 a, u32 v);
    if (dbg_fault(what, a, v)) return;   /* a debug server is running: stop the machine there instead */
    if (!getenv("PSX_FAILFAST")) return;
    fprintf(stderr, "FAILFAST %s addr=%08x val=%08x pc=%08x field=%llu cycles=%llu\n", what, a, v, cpu_pc,
            (unsigned long long)frame_no_get(), (unsigned long long)cycles);
    exit(2);
}

static void unk(const char *what, u32 a, u32 v) {
    failfast(what, a, v);
    static u32 seen[256];
    static int n;
    for (int i = 0; i < n; i++) if (seen[i] == a) return;
    if (n < 256) seen[n++] = a;
    fprintf(stderr, "[unk %s %08x = %08x pc=%08x]\n", what, a, v, cpu_pc);
}

/* ------------------------------------------------------------------ timers */
typedef struct { u32 count, mode, target; int fired; } Timer;
static Timer tm[3];
static u64 tm_last;
static u64 tm_div8_acc;

extern u64 crtc_lines_total;
static u64 tm_lines_last;

static void timer_irq(int i) {
    Timer *t = &tm[i];
    if ((t->mode & 0x40) || !t->fired) {
        t->fired = 1;
        irq_raise(4 + i);
    }
}

static void timer_add(int i, u64 ticks) {
    Timer *t = &tm[i];
    u32 c = t->count;
    while (ticks) {
        if (((t->mode & 8) && c == t->target) || c == 0xffff) { c = 0; ticks--; continue; }
        u32 next = 0xffff;
        if (t->target > c && t->target < next) next = t->target;
        u64 dist = next - c;
        if (ticks < dist) { c += (u32)ticks; break; }
        c = next;
        ticks -= dist;
        if (c == t->target) { t->mode |= 0x800; if (t->mode & 0x10) timer_irq(i); }
        if (c == 0xffff) { t->mode |= 0x1000; if (t->mode & 0x20) timer_irq(i); }
    }
    t->count = c;
}

static void timers_update(void) {
    u64 d = cycles - tm_last;
    if (!d) return;
    /* timer 0: sysclock (dotclock source approximated as sysclock) */
    timer_add(0, d);
    /* timer 1: sysclock or hblank */
    u32 src1 = (tm[1].mode >> 8) & 3;
    if (src1 == 1 || src1 == 3) { timer_add(1, crtc_lines_total - tm_lines_last); tm_lines_last = crtc_lines_total; }
    else timer_add(1, d);
    /* timer 2: sysclock or sysclock/8 */
    u32 src2 = (tm[2].mode >> 8) & 3;
    if (src2 >= 2) {
        tm_div8_acc += d;
        timer_add(2, tm_div8_acc / 8);
        tm_div8_acc %= 8;
    } else timer_add(2, d);
    tm_last = cycles;
}

/* ------------------------------------------------------------------ SIO0: see sio0.c */

/* ------------------------------------------------------------------ DMA */
static u32 madr[7], bcr[7], chcr[7], dpcr = 0x07654321, dicr;

static void dicr_update(int raise_edge) {
    int was = (dicr >> 31) & 1;
    int m = (dicr & 0x8000) || ((dicr & 0x800000) && ((dicr >> 16) & (dicr >> 24) & 0x7f));
    dicr = (dicr & 0x7fffffff) | ((u32)m << 31);
    if (m && !was && raise_edge) irq_raise(3);
}

static void dma_done(int ch) {
    chcr[ch] &= ~0x11000000u;
    if (dicr & (1u << (16 + ch))) dicr |= 1u << (24 + ch);
    dicr_update(1);
}

static u32 ram32(u32 a) { u32 v; memcpy(&v, ram + (a & (RAM_SIZE - 4)), 4); return v; }
static void wram32(u32 a, u32 v) { memcpy(ram + (a & (RAM_SIZE - 4)), &v, 4); }

/* DMA timing: the CPU is halted while DMA owns the bus (DRAM hyper-page: 1 cycle/word + 1 per 16 words);
   GPU transfers finish only as fast as the GPU drains its FIFO. */
u32 dma_stall;
static u64 dma_done_at[7];
static u32 dma_pending;
static u32 ram_ticks(u32 words) { return words + (words + 15) / 16; }

static void dma_finish_gpu(int ch, u32 ticks) {
    dma_stall += ticks;
    u64 xfer_end = cycles + dma_stall;
    u64 gpu_end = gpu_busy_until > gpu_last_ticks ? gpu_busy_until - gpu_last_ticks : 0;
    u64 at = xfer_end > gpu_end ? xfer_end : gpu_end;
    if (at <= xfer_end) { dma_done(ch); return; }
    dma_done_at[ch] = at;
    dma_pending |= 1u << ch;
}

/* Request (sync 1) transfers run in the background: the DMA holds the bus (CPU halted) only while it moves
   a block, and the CPU runs in between until the device asks for more. Gaps between blocks, fitted to
   console measurements (JaCzekanski ps1-tests):
     GPU -> VRAM: 10 cycles (dma/chopping: 22819 cycles for 2048 1-word blocks, 2998 at 32; now within 5%)
     VRAM -> RAM: 18 cycles (gpu/bandwidth vramToCpu 999 ms vs cpuToVram 772 ms for 16-word blocks)
     SPU: the SPU drains its 16-word FIFO at 64 cycles per word (DuckStation 32/halfword; the
          spu/memory-transfer timing window), so the next block waits for that
   GPU blocks also wait until the GP0 FIFO has room. Linked lists: see dma_run. */
static struct { int on; u64 at; u32 blocks, bs; } dq[7];
static u32 dma_unit(int ch, u64 t) {
    u32 c = chcr[ch], to_dev = c & 1, a = madr[ch] & 0xfffffc;
    int step = (c & 2) ? -4 : 4;
    u32 bs = dq[ch].bs;
    gpu_clock = t;
    for (u32 i = 0; i < bs; i++, a += step) {
        if (to_dev) {
            u32 v = ram32(a);
            if (ch == 2) gpu_gp0(v);
            else if (ch == 4) spu_dma_write(v);
        } else {
            u32 v = 0;
            if (ch == 2) v = gpu_read();
            else if (ch == 3) v = cd_dma_read();
            else if (ch == 4) v = spu_dma_read();
            wram32(a, v);
        }
    }
    gpu_clock = 0;
    madr[ch] = a & 0xffffff;
    dq[ch].blocks--;
    bcr[ch] = (bcr[ch] & 0xffff) | (dq[ch].blocks << 16);
    u32 ticks = bs + bs / 16; /* hyper-page: the row-address cycle is paid per 16 words streamed */
    /* The GPU keeps its request up between blocks, so the DMA re-arbitrates (10/18 cycles) and goes on
       with the bus still held: the CPU only runs when the GPU's FIFO is full. The SPU drops its request
       until its FIFO has drained, and the CPU runs meanwhile (spu/memory-transfer: code runs between
       blocks). */
    u32 gap = ch == 2 ? (to_dev ? 10 : 18) : ch == 4 ? bs * 64 : 0;
    dma_stall += ch == 2 ? ticks + gap : ticks;
    if (!dq[ch].blocks) { dq[ch].on = 0; dma_done(ch); return 0; }
    return ticks + gap;
}

static void dma_service(void) {
    if (dq[2].on == 2) { /* endless linked list: 3/8 of the bus time goes to its header reads */
        u64 now = cycles + dma_stall;
        if (now > dq[2].at) {
            u32 s = (u32)((now - dq[2].at) * 3 / 5);
            dma_stall += s;
            dq[2].at = now + s;
        }
    }
    for (int ch = 0; ch < 7; ch++) {
        if (dq[ch].on != 1) continue;
        for (u32 guard = 0; dq[ch].on && guard < 0x20000; guard++) {
            u64 t = dq[ch].at;
            if (ch == 2 && (chcr[ch] & 1)) { u64 r = gpu_fifo_room_at(t); if (r > t) t = r; }
            if (t > cycles + dma_stall) { dq[ch].at = t; break; }
            u32 next = dma_unit(ch, t);
            dq[ch].at = t + next;
        }
    }
}

static void dma_run(int ch) {
    u32 c = chcr[ch];
    u32 sync = (c >> 9) & 3, to_dev = c & 1;
    int step = (c & 2) ? -4 : 4;
    u32 a = madr[ch] & 0xfffffc;
    if (getenv("PSX_DMALOG"))
        fprintf(stderr, "dma ch%d chcr %08x madr %06x bcr %08x field %llu\n", ch, c, a, bcr[ch], (unsigned long long)frame_no_get());
    if (sync == 2 && ch == 2) {
        /* The list is walked now and its words reach the GPU in order; the CPU is held for the walk (8-cycle
           header per node, +5 and the words when the node has any) and the channel completes once the GPU
           has started the last command. Walking it ahead of time matters: games build the next frame's
           packets while the list drains, and a lazily walked list would read half-rebuilt links.
           A list that never reaches the end marker (a node chain that loops) never completes, as on
           hardware: the channel stays busy, the CPU keeps running with 3/8 of the bus taken by the endless
           header reads (dma/chain-looping: CPU work 16040 -> 25632 cycles), until CHCR is cleared. */
        u32 ticks = 0, guard;
        for (guard = 0; guard < 0x40000; guard++) {
            u32 h = ram32(a), n = h >> 24;
            ticks += 8 + (n ? 5 + ram_ticks(n) : 0);
            for (u32 i = 0; i < n; i++) gpu_gp0(ram32(a + 4 + 4 * i));
            if (h & 0x800000) break;
            a = h & 0xfffffc;
        }
        if (guard == 0x40000) {
            madr[ch] = a;
            dq[ch].on = 2;
            dq[ch].at = cycles + dma_stall;
            return;
        }
        madr[ch] = 0xffffff;
        dma_finish_gpu(ch, ticks);
        return;
    }
    if (sync == 1 && ch != 6) {
        dq[ch].on = 1;
        dq[ch].at = cycles + dma_stall;
        dq[ch].bs = (bcr[ch] & 0xffff) ? (bcr[ch] & 0xffff) : 0x10000;
        dq[ch].blocks = (bcr[ch] >> 16) ? (bcr[ch] >> 16) : 0x10000;
        dma_service();
        return;
    }
    u32 words;
    /* channel 6 (OTC) always counts BCR[15:0] words, whatever its sync bits say */
    if (sync == 0 || ch == 6) words = (bcr[ch] & 0xffff) ? (bcr[ch] & 0xffff) : 0x10000;
    else words = (bcr[ch] & 0xffff) * (bcr[ch] >> 16);
    if (ch == 6) {
        for (u32 i = 0; i < words; i++) {
            wram32(a, i == words - 1 ? 0xffffff : ((a - 4) & 0x1fffff));
            a -= 4;
        }
        dma_stall += ram_ticks(words);
        dma_done(ch);
        return;
    }
    for (u32 i = 0; i < words; i++) {
        if (to_dev) {
            u32 v = ram32(a);
            if (ch == 2) gpu_gp0(v);
            else if (ch == 4) spu_dma_write(v);
        } else {
            u32 v = 0;
            if (ch == 2) v = gpu_read();
            else if (ch == 3) v = cd_dma_read();
            else if (ch == 4) v = spu_dma_read();
            wram32(a, v);
        }
        a += step;
    }
    /* chopping (CHCR bit 8): the DMA gives the bus back for 2^cpuwin cycles after every 2^dmawin words;
       each window pair costs its words + the CPU window + 6 cycles of re-arbitration (dma/chopping, manual
       mode rows: e.g. 1/1 -> 16693, 1/16 -> 47672, 8/1 -> 4011, 128/16 -> 2536 cycles for 2048 words) */
    u32 ticks = ram_ticks(words);
    if (c & 0x100) {
        u32 dw = 1u << ((c >> 16) & 7), cw = 1u << ((c >> 20) & 7), chunks = (words + dw - 1) / dw;
        ticks = words + (words + 15) / 16 + chunks * (cw + 6);
    }
    if (ch == 2 && to_dev) { dma_finish_gpu(ch, ticks); return; }
    dma_stall += ticks;
    dma_done(ch);
}

/* ------------------------------------------------------------------ bus */
static u32 io_read(u32 a, int size) {
    u32 off = a - 0x1f801000;
    if (off < 0x24) return memctrl[off / 4];
    if (off == 0x60) return ram_size_reg;
    if (off == 0x70) return i_stat;
    if (off == 0x74) return i_mask;
    if (off >= 0x40 && off < 0x50) {
        switch (off) {
        case 0x40: case 0x44: case 0x48: case 0x4a: case 0x4e: {
            u32 sio0_read(u32);
            return sio0_read(off - 0x40);
        }
        }
        return 0;
    }
    if (off >= 0x50 && off < 0x60) return off == 0x54 ? 0x5 : 0;
    if (off >= 0x80 && off < 0x100) {
        int ch = (off - 0x80) >> 4, r = off & 0xf;
        if (ch == 7) return r == 0 ? dpcr : r == 4 ? dicr : 0;
        return r == 0 ? madr[ch] : r == 4 ? bcr[ch] : r == 8 ? chcr[ch] : 0;
    }
    if (off >= 0x100 && off < 0x130) {
        timers_update();
        Timer *t = &tm[(off - 0x100) >> 4];
        switch (off & 0xf) {
        case 0: return t->count;
        case 4: { u32 m = t->mode; t->mode &= ~0x1800u; return m; }
        case 8: return t->target;
        }
        return 0;
    }
    if (off >= 0x800 && off < 0x804) return cd_read(off & 3);
    if (off == 0x810) return gpu_read();
    if (off == 0x814) return gpu_stat();
    if (off == 0x820) return 0;
    if (off == 0x824) return 0x80040000;
    if (off >= 0xc00 && off < 0x1000) {
        if (size == 4) return spu_read(off - 0xc00) | ((u32)spu_read(off - 0xc00 + 2) << 16);
        return spu_read(off - 0xc00);
    }
    unk("rd", a, size);
    return 0;
}

static void io_write(u32 a, u32 v, int size) {
    u32 off = a - 0x1f801000;
    if (off < 0x24) { memctrl[off / 4] = v; recalc_timing(); return; }
    if (off == 0x60) { ram_size_reg = v; return; }
    if (off == 0x70) { i_stat &= v; irq_update(); return; }
    if (off == 0x74) { i_mask = v & 0x7ff; irq_update(); return; }
    if (off >= 0x40 && off < 0x50) {
        switch (off) {
        case 0x40: case 0x48: case 0x4a: case 0x4e: {
            void sio0_write(u32, u32);
            sio0_write(off - 0x40, v);
        } break;
        }
        return;
    }
    if (off >= 0x50 && off < 0x60) return;
    if (off >= 0x80 && off < 0x100) {
        int ch = (off - 0x80) >> 4, r = off & 0xf;
        if (ch == 7) {
            if (r == 0) dpcr = v;
            else if (r == 4) {
                dicr = (dicr & 0xff000000u & ~(v & 0x7f000000u)) | (v & 0x00ff803f);
                dicr_update(0);
            }
            return;
        }
        if (r == 0) madr[ch] = v & 0xffffff;
        else if (r == 4) bcr[ch] = v;
        else if (r == 8) {
            /* writable bits (ps1-tests dma/otc-test, psx-spx): OTC only start/trigger/bit30 and reads bit 1 as 1 */
            chcr[ch] = ch == 6 ? (v & 0x51000000u) | 2u : (v & 0x71770703u);
            v = chcr[ch];
            if (!(v & 0x01000000)) dq[ch].on = 0; /* clearing the enable bit stops a running transfer */
            if (getenv("PSX_DMALOG")) fprintf(stderr, "chcr%d <- %08x dpcr %08x on %d\n", ch, v, dpcr, dq[ch].on);
            int sync = (v >> 9) & 3;
            /* a channel moves data when enabled and its device raises DREQ; the start/trigger bit (28) raises
               it by hand, and is the only request OTC has (DuckStation dma.cpp; spu/memory-transfer runs
               SPU sync-0 transfers without bit 28) */
            int gpu_dma_request(void), spu_dma_request(void);
            int req = (v & 0x10000000) || (ch != 6 && sync != 0) || (ch == 2 && gpu_dma_request()) ||
                      (ch == 4 && spu_dma_request());
            if ((v & 0x01000000) && req && (dpcr & (8u << (ch * 4)))) dma_run(ch);
        }
        return;
    }
    if (off >= 0x100 && off < 0x130) {
        timers_update();
        Timer *t = &tm[(off - 0x100) >> 4];
        switch (off & 0xf) {
        case 0: t->count = v & 0xffff; break;
        case 4: t->mode = (v & 0x3ff) | 0x400; t->count = 0; t->fired = 0; break;
        case 8: t->target = v & 0xffff; break;
        }
        return;
    }
    if (off >= 0x800 && off < 0x804) { cd_write(off & 3, (u8)v); return; }
    if (off == 0x810) {
        /* a CPU write to a full GP0 FIFO holds the bus until the GPU starts a queued command */
        u64 now = cycles + dma_stall, t = gpu_fifo_room_at(now);
        if (t > now) dma_stall += (u32)(t - now);
        gpu_clock = t;
        gpu_gp0(v);
        gpu_clock = 0;
        return;
    }
    if (off == 0x814) {
        /* the game's frame rate = display-buffer flips (GP1(05) writes that move the display start) */
        static u32 last05 = 0xffffffffu;
        if ((v >> 24) == 0x05 && (v & 0xffffff) != last05) { last05 = v & 0xffffff; flips++; }
        gpu_gp1(v);
        return;
    }
    if (off >= 0x820 && off < 0x828) return;
    if (off >= 0xc00 && off < 0x1000) {
        if (getenv("PSX_SPULOG") && bus_frame() >= (u64)atoi(getenv("PSX_SPULOG")) && off >= 0xd80)
            fprintf(stderr, "spu field %llu pc %08x [%03x] = %04x\n", (unsigned long long)bus_frame(), cpu_pc,
                    off - 0xc00, v & 0xffff);
        if (off == 0xd88 && ticks_log) /* KON0: the instant the shell's notes start */
            fprintf(ticks_log, "%llu kon %llu\n", (unsigned long long)bus_frame(), (unsigned long long)cycles);
        spu_write(off - 0xc00, (u16)v);
        if (size == 4) spu_write(off - 0xc00 + 2, (u16)(v >> 16));
        return;
    }
    if (off >= 0x1000 && off < 0x2000) return; /* expansion 2: dev-unit DUART / POST, nothing attached */
    unk("wr", a, v);
}

static const u32 region_mask[8] = {0xffffffff, 0xffffffff, 0xffffffff, 0xffffffff,
                                   0x7fffffff, 0x1fffffff, 0xffffffff, 0xffffffff};

/* access cost in CPU cycles, accumulated by the CPU per instruction */
u32 bus_wait;

/* wait states from the MEMCTRL delay registers the BIOS programs (nocash formula) */
static int t_exp1[3], t_bios[3], t_spu[3], t_cd[3], t_exp2[3], t_exp3[3];

static void mem_timing(u32 d, u32 com, int out[3]) {
    int access = (d >> 4) & 15, c0 = com & 15, c2 = (com >> 8) & 15, c3 = (com >> 12) & 15;
    int first = 0, seq = 0, min = 0;
    if (d & 0x100) { first += c0 - 1; seq += c0 - 1; }
    if (d & 0x400) { first += c2; seq += c2; }
    if (d & 0x800) min = c3;
    if (first < 6) first++;
    first += access + 2;
    seq += access + 2;
    if (first < min + 6) first = min + 6;
    if (seq < min + 2) seq = min + 2;
    int b16 = (d >> 12) & 1;
    int tb = first, th = b16 ? first : first + seq, tw = b16 ? first + seq : first + 3 * seq;
    out[0] = tb > 1 ? tb - 1 : 0;
    out[1] = th > 1 ? th - 1 : 0;
    out[2] = tw > 1 ? tw - 1 : 0;
}

static void recalc_timing(void) {
    u32 com = memctrl[8];
    mem_timing(memctrl[2], com, t_exp1);
    mem_timing(memctrl[4], com, t_bios);
    mem_timing(memctrl[5], com, t_spu);
    mem_timing(memctrl[6], com, t_cd);
    mem_timing(memctrl[7], com, t_exp2);
    mem_timing(memctrl[3], com, t_exp3);
    if (getenv("PSX_MEMLOG"))
        fprintf(stderr, "memctrl exp1 %08x exp3 %08x bios %08x spu %08x cd %08x exp2 %08x com %08x -> spu %d/%d/%d\n",
                memctrl[2], memctrl[3], memctrl[4], memctrl[5], memctrl[6], memctrl[7], com, t_spu[0], t_spu[1], t_spu[2]);
}

int bus_cost(u32 addr, int size) {
    u32 a = addr & region_mask[addr >> 29];
    int si = size == 4 ? 2 : size == 2 ? 1 : 0;
    /* RAM data reads: 1 + 4 cycles at every width (cpu/access-time: 5.21/5.3/5.14 cycles on console) */
    if (a < 0x00800000) return 4; /* stores are queued: see the write queue in cpu.c */
    if (a >= 0x1fc00000 && a < 0x1fc80000) return t_bios[si];
    if (a >= 0x1f800000 && a < 0x1f800400) return 0;
    if (a >= 0x1f801c00 && a < 0x1f802000) return t_spu[si];
    if (a >= 0x1f801800 && a < 0x1f801804) return t_cd[si];
    if (a >= 0x1f801000 && a < 0x1f802000) return 2;
    if (a >= 0x1f802000 && a < 0x1f803000) return t_exp2[si];
    if (a >= 0x1f000000 && a < 0x1f800000) return t_exp1[si];
    if (a >= 0x1fa00000 && a < 0x1fc00000) return t_exp3[si];
    return 2;
}

u32 bus_read(u32 addr, int size) {
    if (addr == 0xfffe0130) return cache_ctrl;
    bus_wait += bus_cost(addr, size);
    u32 a = addr & region_mask[addr >> 29];
    u32 v = 0;
    if (a < 0x00800000) { memcpy(&v, ram + (a & (RAM_SIZE - 1)), size); return v; }
    if (a >= 0x1fc00000 && a < 0x1fc80000) { memcpy(&v, bios + (a - 0x1fc00000), size); return v; }
    if (a >= 0x1f800000 && a < 0x1f800400) { memcpy(&v, scratch + (a & 0x3ff), size); return v; }
    if (a >= 0x1f801000 && a < 0x1f803000) {
        if (a >= 0x1f802000) return size == 4 ? 0xffffffffu : size == 2 ? 0xffffu : 0xffu; /* expansion 2: open bus */
        u32 r = io_read(a, size);
        return size == 4 ? r : size == 2 ? (r & 0xffff) : (r & 0xff);
    }
    if (a >= 0x1f000000 && a < 0x1f800000) return size == 4 ? 0xffffffff : size == 2 ? 0xffff : 0xff;
    if (a >= 0x1fa00000 && a < 0x1fc00000) return size == 4 ? 0xffffffff : size == 2 ? 0xffff : 0xff; /* expansion 3: nothing fitted */
    unk("bus rd", addr, size);
    return 0;
}

void bus_write(u32 addr, u32 val, int size) {
    if (addr == 0xfffe0130) { cache_ctrl = val; return; }
    u32 a = addr & region_mask[addr >> 29];
    if (a < 0x00800000) { memcpy(ram + (a & (RAM_SIZE - 1)), &val, size); return; }
    if (a >= 0x1f800000 && a < 0x1f800400) { memcpy(scratch + (a & 0x3ff), &val, size); return; }
    if (a >= 0x1f801000 && a < 0x1f803000) {
        if (a >= 0x1f801800 && a < 0x1f801804) { io_write(a, val, size); return; }
        if (size == 1) { io_write(a, val, 1); return; }
        io_write(a, val, size);
        return;
    }
    if (a >= 0x1fc00000 && a < 0x1fc80000) return;
    if (a >= 0x1f000000 && a < 0x1f800000) return;
    if (a >= 0x1fa00000 && a < 0x1fc00000) return;
    unk("bus wr", addr, val);
}

/* ------------------------------------------------------------------ scheduler */
static u64 next_sample;
static u64 frame_no;
static FILE *pcm_out, *ticks_out;
static const char *outdir;
static u64 max_frames;

/* CRTC: 3413 GPU clocks per line; NTSC fields of 263 lines, alternating 263/262 when interlaced */
int crtc_field, crtc_display_field, crtc_in_vblank, crtc_line;
u64 crtc_lines_total;
static int crtc_vtotal = LINES_PER_FIELD;
int gstat_field = 1; /* GPUSTAT bit 13 latch */
static u64 crtc_gticks_done;

static void vblank(void);

static void crtc_line_step(void) {
    crtc_line++;
    crtc_lines_total++;
    int vb_line = gpu_vblank_line(), v1 = gpu_v1();
    if (crtc_line == vb_line) {
        crtc_in_vblank = 1;
        vblank();
        crtc_display_field = gpu_interlaced() ? (crtc_field ^ 1) : 0;
    }
    if (gpu_interlaced() && crtc_line == crtc_vtotal - 1) gstat_field = crtc_field;
    if (crtc_line >= crtc_vtotal) {
        int nf = gpu_interlaced() ? !gstat_field : 0;
        if (gpu_interlaced()) crtc_vtotal = crtc_vtotal + crtc_field - nf;
        else crtc_vtotal = LINES_PER_FIELD;
        crtc_line = 0;
        crtc_field = nf;
        if (gpu_interlaced()) crtc_display_field = nf;
    }
    if (crtc_line == v1) crtc_in_vblank = 0;
}

static void crtc_update(void) {
    u64 g = GPU_FROM_CPU(cycles);
    while (g - crtc_gticks_done >= GPU_CLOCKS_PER_LINE) {
        crtc_gticks_done += GPU_CLOCKS_PER_LINE;
        crtc_line_step();
    }
}

/* PSX_CONTROL[=N]: closed-loop play. Every N fields (default 6) the displayed picture is written to
   <outdir>/ctl.ppm, "CTL <field> <path>" goes to stdout, and the emulator blocks until one line comes
   back on stdin with the buttons to hold until the next query ('+'-joined names, or "none"; "quit" stops). */
static void control_step(void) {
    static int every = -1;
    if (every < 0) every = getenv("PSX_CONTROL") ? (atoi(getenv("PSX_CONTROL")) > 0 ? atoi(getenv("PSX_CONTROL")) : 6) : 0;
    if (!every) return;
    /* branching (fork/join/dump/play commands): emu/fork.c */
    int branch_field(u64, const char *);
    int branch_command(const char *, u64, const char *, FILE **[], u64 *);
    int br = branch_field(frame_no, outdir);
    if (br == 1 || (br == 0 && frame_no % every)) return;
    void gpu_display_window(u8 *, int *, int *);
    void sio0_set_live(const char *);
    static u8 *buf;
    if (!buf) buf = malloc(1024 * 512 * 3);
    int w, h;
    gpu_display_window(buf, &w, &h);
    char p[1024];
    snprintf(p, sizeof p, "%s/ctl.ppm", outdir);
    FILE *f = fopen(p, "wb");
    fprintf(f, "P6\n%d %d\n255\n", w, h);
    fwrite(buf, 1, (size_t)w * h * 3, f);
    fclose(f);
    printf("CTL %llu %s\n", (unsigned long long)frame_no, p);
    fflush(stdout);
    for (;;) {
        char line[4096];
        if (!fgets(line, sizeof line, stdin) || !strncmp(line, "quit", 4)) { max_frames = frame_no; return; }
        FILE **own[] = {&pcm_out, &ticks_out, &ticks_log, NULL};
        int r = branch_command(line, frame_no, outdir, own, &max_frames);
        if (r == 1) continue; /* answered: the player sends another line */
        if (r == 0) sio0_set_live(line);
        return;
    }
}

/* PSX_OBS=<session dir>: publish to the observatory bus and obey its debugger commands.
   Every PSX_OBS_EVERY fields (default 30): <dir>/frame.ppm (displayed picture) and an "emu" event in
   <dir>/events.jsonl. Each field: new lines of <dir>/control.jsonl are applied:
   {"cmd":"pause"} {"cmd":"resume"} {"cmd":"step","fields":N} {"cmd":"snapshot"} {"cmd":"dump_ram"} */
static void obs_publish(const char *dir, const char *why) {
    void gpu_display_window(u8 *, int *, int *);
    static u8 *buf;
    if (!buf) buf = malloc(1024 * 512 * 3);
    int w, h;
    gpu_display_window(buf, &w, &h);
    char p[1024], tmp[1100];
    snprintf(p, sizeof p, "%s/frame.ppm", dir);
    snprintf(tmp, sizeof tmp, "%s.tmp", p);
    FILE *f = fopen(tmp, "wb");
    if (f) {
        fprintf(f, "P6\n%d %d\n255\n", w, h);
        fwrite(buf, 1, (size_t)w * h * 3, f);
        fclose(f);
        rename(tmp, p); /* readers never see a half-written frame */
    }
    snprintf(p, sizeof p, "%s/events.jsonl", dir);
    f = fopen(p, "a");
    if (f) {
        fprintf(f, "{\"t\":%.3f,\"kind\":\"emu\",\"field\":%llu,\"pc\":\"%08x\",\"flips\":%llu,\"seconds\":%.2f,"
                   "\"width\":%d,\"height\":%d,\"why\":\"%s\",\"text\":\"Emulator at field %llu (%.1f s in), PC %08x\"}\n",
                (double)time(NULL), (unsigned long long)frame_no, cpu_pc, (unsigned long long)flips,
                (double)cycles / CPU_HZ, w, h, why, (unsigned long long)frame_no, (double)cycles / CPU_HZ, cpu_pc);
        fclose(f);
    }
}

static void obs_step(void) {
    static const char *dir;
    static int init, every = 30, paused;
    static long ctl_off;
    static long long step_left = -1;
    if (!init) {
        init = 1;
        dir = getenv("PSX_OBS");
        if (getenv("PSX_OBS_EVERY")) every = atoi(getenv("PSX_OBS_EVERY")) > 0 ? atoi(getenv("PSX_OBS_EVERY")) : 30;
    }
    if (!dir) return;
    if (frame_no % every == 0) obs_publish(dir, "periodic");
    if (step_left > 0 && --step_left == 0) { paused = 1; step_left = -1; obs_publish(dir, "step done"); }
    for (;;) {
        char p[1024];
        snprintf(p, sizeof p, "%s/control.jsonl", dir);
        FILE *f = fopen(p, "r");
        if (f) {
            fseek(f, ctl_off, SEEK_SET);
            char line[512];
            while (fgets(line, sizeof line, f)) {
                if (!strchr(line, '\n')) break; /* incomplete line: read it next time */
                ctl_off = ftell(f);
                if (strstr(line, "\"pause\"")) { paused = 1; obs_publish(dir, "paused"); }
                else if (strstr(line, "\"resume\"")) { paused = 0; step_left = -1; }
                else if (strstr(line, "\"step\"")) {
                    const char *n = strstr(line, "\"fields\"");
                    long long k = n ? atoll(strchr(n, ':') + 1) : 1;
                    step_left = k > 0 ? k : 1;
                    paused = 0;
                } else if (strstr(line, "\"snapshot\"")) obs_publish(dir, "snapshot");
                else if (strstr(line, "\"dump_ram\"")) {
                    char q[1100];
                    snprintf(q, sizeof q, "%s/ram_%llu.bin", dir, (unsigned long long)frame_no);
                    FILE *rf = fopen(q, "wb");
                    if (rf) { fwrite(ram, 1, 0x200000, rf); fclose(rf); }
                }
            }
            fclose(f);
        }
        if (!paused) break;
        struct timespec ts = {0, 50 * 1000000};
        nanosleep(&ts, NULL); /* paused by the debugger: hold the machine at this field */
    }
}

static void vblank(void) {
    irq_raise(0);
    frame_no++;
    obs_step();
    { void dbg_field(void); dbg_field(); }
    control_step();
    /* PSX_DUMPRAM=f1,f2,...: write the 2 MB of main RAM at each listed field to <outdir>/ram_<field>.bin
       (a single field also writes <outdir>/ram.bin, as before) */
    if (getenv("PSX_DUMPRAM")) {
        const char *s = getenv("PSX_DUMPRAM");
        int single = !strchr(s, ',');
        while (*s) {
            char *e;
            unsigned long long fld = strtoull(s, &e, 10);
            if (e == s) break;
            if (fld == frame_no) {
                char p[1024];
                snprintf(p, sizeof p, single ? "%s/ram.bin" : "%s/ram_%llu.bin", outdir, (unsigned long long)frame_no);
                FILE *rf = fopen(p, "wb");
                fwrite(ram, 1, 0x200000, rf);
                fclose(rf);
            }
            s = *e == ',' ? e + 1 : e;
        }
    }
    /* the integration test reads ticks.txt while the run streams: keep it current in every mode */
    if (ticks_out) fflush(ticks_out);
    /* PSX_NORENDER: lab runs produce no picture at all */
    if (getenv("PSX_NORENDER")) {
        if (frame_no % 60 == 0) {
            /* no picture is produced, but the test still needs to know whether the screen is live:
               FNV-1a hash of the displayed window, and whether it is entirely black */
            void gpu_display_window(u8 *, int *, int *);
            static u8 *hw;
            if (!hw) hw = malloc(1024 * 512 * 3);
            int ww, wh;
            gpu_display_window(hw, &ww, &wh);
            u32 hsh = 2166136261u;
            int blk = 1;
            for (size_t i = 0; i < (size_t)ww * wh * 3; i++) {
                hsh = (hsh ^ hw[i]) * 16777619u;
                if (hw[i]) blk = 0;
            }
            fprintf(stderr, "frame %llu pc=%08x hash=%08x black=%d flips=%llu\n", (unsigned long long)frame_no, cpu_pc,
                    hsh, blk, (unsigned long long)flips);
        }
        return;
    }
    /* every field goes to a lossless stream on a fixed 700x480 canvas (the 640-mode active picture;
       other modes are nearest-neighbour scaled), with its scan-out time logged */
    static FILE *vid, *vlog;
    static u8 *canvas;
    if (!vid) {
        char cmd[2048];
        snprintf(cmd, sizeof cmd,
                 "ffmpeg -loglevel error -y -f rawvideo -pix_fmt rgb24 -s 700x480 -r 60 -i - -c:v ffv1 -level 3 '%s/video.mkv'",
                 outdir);
        vid = popen(cmd, "w");
        snprintf(cmd, sizeof cmd, "%s/frames.txt", outdir);
        vlog = fopen(cmd, "w");
        canvas = malloc(700 * 480 * 3);
    }
    char *buf = NULL;
    size_t len = 0;
    FILE *mem = open_memstream(&buf, &len);
    int w, h;
    gpu_dump_frame(mem, &w, &h);
    fclose(mem);
    const u8 *px = (const u8 *)buf + len - (size_t)w * h * 3;
    for (int y = 0; y < 480; y++)
        for (int x = 0; x < 700; x++)
            memcpy(canvas + (y * 700 + x) * 3, px + ((y * h / 480) * w + x * w / 700) * 3, 3);
    fwrite(canvas, 1, 700 * 480 * 3, vid);
    {
        void win_frame(const u8 *, int, int, u64);
        void gpu_display_window(u8 *, int *, int *);
        static u8 *dw;
        if (!dw) dw = malloc(1024 * 512 * 3);
        int ww, wh;
        gpu_display_window(dw, &ww, &wh);
        /* before the first picture (the SCE logo) the screen is black: show the BIOS's console text
           there, and only there; later black fields stay black */
        static int logo_seen;
        int black = 1;
        for (size_t i = 0; i < (size_t)ww * wh * 3 && black; i++) black = dw[i] == 0;
        if (!black) logo_seen = 1;
        if (frame_no % 60 == 0) {
            u32 hsh = 2166136261u;
            for (size_t i = 0; i < (size_t)ww * wh * 3; i++) hsh = (hsh ^ dw[i]) * 16777619u;
            fprintf(stderr, "frame %llu pc=%08x hash=%08x black=%d flips=%llu\n", (unsigned long long)frame_no, cpu_pc,
                    hsh, black, (unsigned long long)flips);
        }
        if (black && !logo_seen) {
            void con_draw(u8 *);
            con_draw(dw);
            ww = 640; wh = 480;
            if (getenv("PSX_CONDUMP") && frame_no == strtoull(getenv("PSX_CONDUMP"), 0, 10)) {
                char p[1024];
                snprintf(p, sizeof p, "%s/console.ppm", outdir);
                FILE *cf = fopen(p, "wb");
                fprintf(cf, "P6\n640 480\n255\n");
                fwrite(dw, 1, 640 * 480 * 3, cf);
                fclose(cf);
            }
        }
        win_frame(dw, ww, wh, cycles);
    }
    free(buf);
    fprintf(vlog, "%llu %llu %d %d\n", (unsigned long long)frame_no, (unsigned long long)cycles, w, h);
    if (frame_no >= max_frames) { pclose(vid); fclose(vlog); }
}

void bus_tick(void) {
    while (cycles >= next_sample) {
        s16 lr[2];
        spu_sample(&lr[0], &lr[1]);
        fwrite(lr, 2, 2, pcm_out);
        { void win_audio(const s16 *, int); win_audio(lr, 1); }
        next_sample += CYCLES_PER_SAMPLE;
    }
    crtc_update();
    { void sio0_tick(void); sio0_tick(); }
    while (dma_pending) {
        int ch = __builtin_ctz(dma_pending);
        if (cycles < dma_done_at[ch]) break;
        dma_pending &= ~(1u << ch);
        dma_done(ch);
    }
    dma_service();
    cd_tick(0);
    timers_update();
}

u64 bus_frame(void) { return frame_no; }
static unsigned long long frame_no_get(void) { return frame_no; }

static int emu_main(void *);

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "usage: psx <bios.bin> <disc.bin|-> <outdir> [frames]\n");
        return 1;
    }
    ram = calloc(1, RAM_SIZE);
    bios = calloc(1, BIOS_SIZE);
    FILE *f = fopen(argv[1], "rb");
    if (!f || fread(bios, 1, BIOS_SIZE, f) != BIOS_SIZE) { fprintf(stderr, "bad bios\n"); return 1; }
    fclose(f);
    if (strcmp(argv[2], "-")) cd_open(argv[2]);
    outdir = argv[3];
    max_frames = argc > 4 ? strtoull(argv[4], 0, 10) : 1800;
    char path[1024];
    snprintf(path, sizeof path, "%s/audio.pcm", outdir);
    pcm_out = fopen(path, "wb");
    snprintf(path, sizeof path, "%s/ticks.txt", outdir);
    ticks_out = fopen(path, "w");
    ticks_log = ticks_out;
    gpu_reset();
    spu_reset();
    cpu_reset();
    next_sample = CYCLES_PER_SAMPLE;
    /* MEMCTRL power-on values */
    memctrl[0] = 0x1f000000; memctrl[1] = 0x1f802000;
    memctrl[2] = 0x0013243f; memctrl[3] = 0x00003022; memctrl[4] = 0x0013243f;
    memctrl[5] = 0x200931e1; memctrl[6] = 0x00020843; memctrl[7] = 0x00070777; memctrl[8] = 0x00031125;
    recalc_timing();
    /* PSX_WINDOW: the emulation runs on its own thread; the main thread only services the window */
    int win_open(void);
    int win_run(int (*)(void *));
    if (getenv("PSX_WINDOW") && win_open()) return win_run(emu_main);
    return emu_main(NULL);
}

static int emu_main(void *unused) {
    (void)unused;
    extern volatile int win_quit;
    extern int dbg_active, dbg_stopped;
    void dbg_init(void), dbg_before_insn(u32), dbg_wait(void);
    dbg_init();
    u64 next_tick = 0;
    /* extra PCs to trace: PSX_TRACE="8003fbb0,800474c8" */
    u32 trace[32];
    int ntrace = 0;
    const char *tr = getenv("PSX_TRACE");
    while (tr && *tr && ntrace < 32) {
        trace[ntrace++] = (u32)strtoul(tr, (char **)&tr, 16);
        if (*tr == ',') tr++;
    }
    while (frame_no < max_frames && !win_quit) {
        u32 pc = cpu_pc;
        /* shell sound entry points, logged with the field number for audio/video sync */
        if (pc == 0x8003f080 || pc == 0x8003f19c || pc == 0x8003f34c || pc == 0x8003f520 || pc == 0x80052d00)
            fprintf(ticks_out, "%llu %08x %llu\n", (unsigned long long)frame_no, pc, (unsigned long long)cycles);
        static u64 prof_from = ~0ull, prof_to;
        static int prof_init;
        static u32 *prof;
        if (!prof_init) {
            prof_init = 1;
            if (getenv("PSX_PROF")) {
                sscanf(getenv("PSX_PROF"), "%llu,%llu", (unsigned long long *)&prof_from, (unsigned long long *)&prof_to);
                prof = calloc(1 << 20, 4);
            }
        }
        if (prof && frame_no >= prof_from && frame_no < prof_to) prof[(pc >> 2) & 0xfffff]++;
        if (prof && frame_no == prof_to && prof_from != ~0ull) {
            for (u32 i = 0; i < (1 << 20); i++)
                if (prof[i] > 20000) fprintf(stderr, "prof %08x %u\n", (pc & 0xfc000000) | (i << 2), prof[i]);
            prof_from = ~0ull;
        }
        for (int i = 0; i < ntrace; i++)
            if (pc == trace[i]) fprintf(stderr, "trace %08x frame %llu cyc %llu a0 %08x a1 %08x a2 %08x ra %08x\n", pc,
                                        (unsigned long long)frame_no, (unsigned long long)cycles, cpu_regs[4], cpu_regs[5],
                                        cpu_regs[6], cpu_regs[31]);
        /* kernel console output: A(3Ch) putchar / B(3Dh) putchar, as called by the BIOS's printf */
        if ((pc == 0xa0 && (cpu_regs[9] & 0xff) == 0x3c) || (pc == 0xb0 && (cpu_regs[9] & 0xff) == 0x3d)) {
            static FILE *tty;
            if (!tty) { char p[1024]; snprintf(p, sizeof p, "%s/tty.txt", outdir); tty = fopen(p, "w"); }
            fprintf(tty, "%llu %llu %u\n", (unsigned long long)frame_no, (unsigned long long)cycles, cpu_regs[4] & 0xff);
            fflush(tty);
            void con_putc(u8);
            con_putc((u8)cpu_regs[4]);
        }
        if (dbg_active) dbg_before_insn(pc);
        if (dbg_stopped) dbg_wait();
        cycles += cpu_step();
        if (dma_stall) { cycles += dma_stall; dma_stall = 0; }
        if (cycles >= next_tick) {
            bus_tick();
            next_tick = cycles + 32;
        }
    }
    fclose(pcm_out);
    fclose(ticks_out);
    /* PSX_KROM=<path>: after the run, call the kernel's Krom2RawAdd (ROM 0x16070) for every Shift-JIS
       code it serves and write "code romaddr" pairs, so the overlay uses Sony's own glyph mapping */
    if (getenv("PSX_KROM")) {
        u32 cpu_call(u32 addr, u32 a0);
        FILE *kf = fopen(getenv("PSX_KROM"), "w");
        for (u32 c = 0x8140; c < 0x9873; c++) {
            u32 a = cpu_call(0xbfc16070, c);
            if (a != 0xffffffffu) fprintf(kf, "%04x %08x\n", c, a);
        }
        fclose(kf);
    }
    return 0;
}
