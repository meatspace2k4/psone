/* CD-ROM controller (HLE of the command processor): responses, INT1..INT5, sector reads, data FIFO */
#include "psx.h"
#include <math.h>

static FILE *disc;
static u32 disc_frames;

static int index_reg;
static u8 params[16];
static int nparams;
static u8 resp[16];
static int resp_n, resp_pos;
static u8 irq_en, irq_flags;
static u8 stat_byte = 0x02;
static u8 mode;

static u8 sector[2352];
static u8 dfifo[2352];
static int dfifo_n, dfifo_pos;
static int sector_ready;

static u32 seek_lba, cur_lba;
static int setloc_pending; /* a Setloc target not yet consumed by a seek or read */
static u32 head_lba; /* where the pickup is */
static int reading;
static u64 next_read;

typedef struct { u64 at; u8 type; u8 data[16]; int n; } Pending;
static Pending q[16];
static int qn;

static u8 bcd(int v) { return (u8)(((v / 10) << 4) | (v % 10)); }
static int unbcd(u8 v) { return (v >> 4) * 10 + (v & 15); }

void cd_open(const char *path) {
    disc = fopen(path, "rb");
    if (!disc) { fprintf(stderr, "cannot open disc %s\n", path); exit(1); }
    fseek(disc, 0, SEEK_END);
    disc_frames = (u32)(ftell(disc) / 2352);
}

static void push(u64 delay, u8 type, const u8 *d, int n) {
    if (qn >= 16) return;
    u64 base = cycles;
    if (qn) { u64 last = q[qn - 1].at; if (last > base) base = last; }
    q[qn].at = base + delay;
    q[qn].type = type;
    memcpy(q[qn].data, d, n);
    q[qn].n = n;
    qn++;
}

static void push_stat(u64 delay, u8 type) { push(delay, type, &stat_byte, 1); }

static void deliver(void) {
    Pending p = q[0];
    memmove(q, q + 1, sizeof(Pending) * (--qn));
    memcpy(resp, p.data, p.n);
    resp_n = p.n;
    resp_pos = 0;
    irq_flags = p.type;
    if (irq_flags & irq_en) irq_raise(2);
}

static void read_sector(void) {
    memset(sector, 0, sizeof sector);
    if (disc && cur_lba < disc_frames) {
        fseek(disc, (long)cur_lba * 2352, SEEK_SET);
        if (fread(sector, 1, 2352, disc) != 2352) memset(sector, 0, sizeof sector);
    }
    sector_ready = 1;
    cur_lba++;
    head_lba = cur_lba;
}

static u32 read_period(void) { return (u32)(CPU_HZ / ((mode & 0x80) ? 150 : 75)); }

/* drive mechanics, after DuckStation's hardware-measured model (seek jitter fixed at its midpoint) */

static u32 sectors_per_track(u32 lba) {
    u32 mm = lba / (75 * 60);
    static const u8 lim[] = {0, 4, 7, 11, 16, 23, 27, 32, 39, 44, 52, 60, 67, 74, 255};
    for (int i = 0; i < 15; i++) if (mm <= lim[i]) return 8 + i;
    return 22;
}

static u32 seek_ticks(u32 target) {
    u32 cur = head_lba, diff = target > cur ? target - cur : cur - target;
    u32 tps = read_period(), spt = sectors_per_track(cur);
    u32 tj = cur >= spt ? cur - spt : 0;
    double t = 0;
    if (cur < target && diff <= spt) t = (double)tps * (diff > 2 ? diff : 2);
    else if (cur >= target && tj <= target) t = (double)tps * (target - tj > 1 ? target - tj : 1);
    else if (diff < 7200) {
        double m = (double)cur / (75 * 60);
        if (m < 1) m = 1;
        if (m > 72) m = 72;
        u32 sw = (u32)(330.0 - 63.1333 * log(m));
        t = (diff < sw ? 0.05 : 0.1) * CPU_HZ;
    } else {
        const double fixed = 0.05, var = 0.9 - 0.05, maxl = 72.0 * 75 * 60, lw = 0.4;
        t = (fixed + var * (log((double)diff) / log(maxl)) * lw + var * (diff / maxl) * (1 - lw)) * CPU_HZ;
    }
    double jlo = CPU_HZ / 2000.0, jhi = CPU_HZ / 1000.0 + tps;
    t += (jlo + jhi) / 2;
    return (u32)t;
}

u64 bus_frame(void);
static void command(u8 c) {
    u8 r[16];
    if (getenv("PSX_CDLOG"))
        fprintf(stderr, "cd field %llu cmd %02x params %d [%02x %02x %02x] head %u\n", (unsigned long long)bus_frame(), c,
                nparams, params[0], params[1], params[2], head_lba);
    const u64 ack = 25000;
    switch (c) {
    case 0x01: push_stat(ack, 3); break;
    case 0x02:
        seek_lba = (u32)((unbcd(params[0]) * 60 + unbcd(params[1])) * 75 + unbcd(params[2])) - 150;
        setloc_pending = 1;
        push_stat(ack, 3);
        break;
    case 0x03: push_stat(ack, 3); break;
    case 0x06: case 0x1b: {
        /* ReadN/ReadS seek only to a Setloc not yet consumed; otherwise they read on from the current
           position, and a read already in progress just continues (DuckStation CDROM::BeginReading) */
        stat_byte = 0x22;
        push_stat(ack, 3);
        if (reading && !setloc_pending) break;
        u32 target = setloc_pending ? seek_lba : cur_lba;
        setloc_pending = 0;
        u32 st = seek_ticks(target);
        cur_lba = target;
        head_lba = target;
        reading = 1;
        next_read = cycles + st + read_period();
    } break;
    case 0x08:
        reading = 0;
        push_stat(ack, 3);
        stat_byte = 0x00;
        push_stat(500000, 2);
        stat_byte = 0x02;
        break;
    case 0x09: {
        u32 t = 7400;
        if (reading) {
            s64 v = (s64)(sectors_per_track(cur_lba) - 2) * read_period();
            s64 mn = (mode & 0x80) ? 1000000 : 2000000;
            t = (u32)(v > mn ? v : mn);
        }
        push_stat(ack, 3);
        reading = 0;
        stat_byte = 0x02;
        push_stat(t, 2);
    } break;
    case 0x0a: {
        push_stat(80000, 3);
        reading = 0;
        u32 t = 4000000;
        if (head_lba != 0) { u32 s = seek_ticks(0); if (s > t) t = s; head_lba = 0; }
        mode = 0x20;
        stat_byte = 0x02;
        push_stat(t, 2);
    } break;
    case 0x0b: case 0x0c: case 0x0d: push_stat(ack, 3); break;
    case 0x0e: mode = params[0]; push_stat(ack, 3); break;
    case 0x0f: r[0] = stat_byte; r[1] = mode; r[2] = 0; r[3] = 0; r[4] = 0; push(ack, 3, r, 5); break;
    case 0x10: memcpy(r, sector + 12, 8); push(ack, 3, r, 8); break;
    case 0x11: {
        u32 l = cur_lba + 150, rel = cur_lba;
        r[0] = 1; r[1] = 1;
        r[2] = bcd(rel / 75 / 60); r[3] = bcd(rel / 75 % 60); r[4] = bcd(rel % 75);
        r[5] = bcd(l / 75 / 60); r[6] = bcd(l / 75 % 60); r[7] = bcd(l % 75);
        push(ack, 3, r, 8);
    } break;
    case 0x13: r[0] = stat_byte; r[1] = 1; r[2] = 1; push(ack, 3, r, 3); break;
    case 0x14: {
        u32 t = unbcd(params[0]);
        u32 l = t == 0 ? disc_frames + 150 : 150;
        r[0] = stat_byte; r[1] = bcd(l / 75 / 60); r[2] = bcd(l / 75 % 60);
        push(ack, 3, r, 3);
    } break;
    case 0x15: case 0x16: {
        reading = 0;
        setloc_pending = 0;
        u32 st = seek_ticks(seek_lba);
        cur_lba = seek_lba;
        head_lba = seek_lba;
        stat_byte = 0x42;
        push_stat(ack, 3);
        stat_byte = 0x02;
        push_stat(st, 2);
    } break;
    case 0x19:
        if (params[0] == 0x20) { r[0] = 0x94; r[1] = 0x09; r[2] = 0x19; r[3] = 0xc0; push(ack, 3, r, 4); }
        else push_stat(ack, 3);
        break;
    case 0x1a:
        push_stat(ack, 3);
        if (disc) {
            u8 id[8] = {0x02, 0x00, 0x20, 0x00, 'S', 'C', 'E', 'A'};
            push(33868, 2, id, 8);
        } else {
            u8 id[8] = {0x08, 0x40, 0, 0, 0, 0, 0, 0};
            push(0x4a00, 5, id, 8);
        }
        break;
    case 0x1e:
        push_stat(ack, 3);
        push_stat(CPU_HZ / 2, 2);
        break;
    default: {
        u8 e[2] = {(u8)(stat_byte | 1), 0x40};
        push(ack, 5, e, 2);
        fprintf(stderr, "[cd: unknown command %02x]\n", c);
    } break;
    }
    nparams = 0;
}

void cd_tick(u32 unused) {
    (void)unused;
    if (reading && cycles >= next_read) {
        if (irq_flags == 0 && qn == 0) {
            read_sector();
            u8 s = 0x22;
            stat_byte = 0x22;
            push(0, 1, &s, 1);
            next_read += read_period();
        } else {
            next_read = cycles + 1000;
        }
    }
    if (qn && irq_flags == 0 && cycles >= q[0].at) deliver();
}

u8 cd_read(u32 reg) {
    switch (reg) {
    case 0: {
        u8 s = (u8)index_reg;
        if (nparams == 0) s |= 0x08;
        if (nparams < 16) s |= 0x10;
        if (resp_pos < resp_n) s |= 0x20;
        if (dfifo_pos < dfifo_n) s |= 0x40;
        return s;
    }
    case 1: {
        u8 v = resp_pos < resp_n ? resp[resp_pos] : 0;
        if (resp_pos < 16) resp_pos++;
        return v;
    }
    case 2: return dfifo_pos < dfifo_n ? dfifo[dfifo_pos++] : 0;
    case 3:
        if (index_reg & 1) return irq_flags | 0xe0;
        return irq_en | 0xe0;
    }
    return 0;
}

void cd_write(u32 reg, u8 v) {
    switch (reg) {
    case 0: index_reg = v & 3; return;
    case 1:
        if (index_reg == 0) command(v);
        return;
    case 2:
        if (index_reg == 0) { if (nparams < 16) params[nparams++] = v; }
        else if (index_reg == 1) irq_en = v & 0x1f;
        return;
    case 3:
        if (index_reg == 0) {
            if (v & 0x80) {
                if (sector_ready) {
                    if (mode & 0x20) { memcpy(dfifo, sector + 12, 2340); dfifo_n = 2340; }
                    else { memcpy(dfifo, sector + 24, 2048); dfifo_n = 2048; }
                    dfifo_pos = 0;
                }
            } else {
                dfifo_n = dfifo_pos = 0;
            }
        } else if (index_reg == 1) {
            irq_flags &= ~(v & 0x1f);
            if (v & 0x40) nparams = 0;
            if (irq_flags == 0 && qn && q[0].at < cycles + 2000) q[0].at = cycles + 2000;
        }
        return;
    }
}

u32 cd_dma_read(void) {
    u32 v = 0;
    for (int i = 0; i < 4; i++) {
        u8 b = dfifo_pos < dfifo_n ? dfifo[dfifo_pos++] : 0;
        v |= (u32)b << (8 * i);
    }
    return v;
}
