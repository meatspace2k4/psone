/* SIO0: controller port 1 with a digital pad (SCPH-1010), port 2 and memory cards absent.
   Register behaviour and timing after DuckStation's pad.cpp and psx-spx:
   - a byte takes 8 bit-times, bit-time = (JOY_BAUD << factor_shift[MODE&3]) & ~1  (shift 0,0,4,6)
   - a device that keeps talking pulls /ACK ~450 cycles after the byte (IRQ7 when ACKINTEN)
   - JOY_STAT: 0 TXRDY, 1 RXFIFO not empty, 2 TXDONE, 7 ACKINPUT (cleared on read), 9 INTR
   Pad protocol: 01h -> FFh ack; 42h -> 41h ack; xx -> 5Ah ack; xx -> buttons lo ack; xx -> buttons hi (no ack).
   Buttons are active-low; bit order (lo,hi): Select L3 R3 Start Up Right Down Left / L2 R2 L1 R1 Tri Cir Cross Sq.

   Scripted input (PSX_INPUT=<file>): lines "<field> <buttons>" where buttons is a '+'-joined list of
   select,start,up,right,down,left,l2,r2,l1,r1,triangle,circle,cross,square or "none"; each line holds
   from its field until the next line. */
#include "psx.h"

extern u64 cycles;
void irq_raise(int n);
u64 bus_frame(void);

static u16 ctrl, mode, baud;
static u32 stat;
static int tx_full, rx_full, busy; /* busy: 0 idle, 1 transmitting, 2 waiting for ACK */
static u8 tx_buf, tx_val, rx_buf;
static u64 event_at;
static int active;  /* pad selected and mid-sequence */
static int seq;     /* byte index within the pad exchange */
static int ack_now; /* the byte just transferred will be ACKed */

static struct { u64 field; u16 buttons; } script[4096];
static int nscript, script_loaded;

static u16 parse_buttons(const char *s) {
    static const char *names[16] = {"select", "l3", "r3", "start", "up", "right", "down", "left",
                                    "l2", "r2", "l1", "r1", "triangle", "circle", "cross", "square"};
    u16 b = 0;
    char tmp[256];
    snprintf(tmp, sizeof tmp, "%s", s);
    for (char *t = strtok(tmp, "+\n\r "); t; t = strtok(NULL, "+\n\r "))
        for (int i = 0; i < 16; i++)
            if (!strcmp(t, names[i])) b |= (u16)(1u << i);
    return b;
}

static void load_script(void) {
    script_loaded = 1;
    const char *p = getenv("PSX_INPUT");
    if (!p) return;
    FILE *f = fopen(p, "r");
    if (!f) { fprintf(stderr, "PSX_INPUT: cannot open %s\n", p); return; }
    char line[512];
    while (fgets(line, sizeof line, f) && nscript < 4096) {
        if (line[0] == '#' || line[0] == '\n') continue;
        unsigned long long fld;
        char btn[256];
        if (sscanf(line, "%llu %255s", &fld, btn) == 2) {
            script[nscript].field = fld;
            script[nscript].buttons = parse_buttons(btn);
            nscript++;
        }
    }
    fclose(f);
}

/* live control (PSX_CONTROL): buttons set by an external player between fields */
static int live_on;
static u16 live_buttons;
void sio0_set_live(const char *spec) {
    live_on = 1;
    live_buttons = parse_buttons(spec);
}

static u16 pressed(void) {
    if (live_on) return live_buttons;
    if (!script_loaded) load_script();
    u64 f = bus_frame();
    u16 b = 0;
    for (int i = 0; i < nscript && script[i].field <= f; i++) b = script[i].buttons;
    return b;
}

static void update_stat(void) {
    stat = (stat & ~0x7u) | (tx_full ? 0 : 1) | (rx_full ? 2 : 0) | ((!tx_full && busy != 1) ? 4 : 0);
}

static u32 transfer_ticks(void) {
    static const int sh[4] = {0, 0, 4, 6};
    u32 bit = ((u32)baud << sh[mode & 3]) & ~1u;
    if (bit < 1) bit = 1;
    return bit * 8;
}

static int can_transfer(void) { return tx_full && (ctrl & 2) && (ctrl & 1); }

static void begin(void) {
    tx_val = tx_buf;
    tx_full = 0;
    busy = 1;
    event_at = cycles + transfer_ticks();
    update_stat();
}

/* one byte through the port 1 pad (port 2 / cards: nothing answers) */
static u8 pad_byte(u8 out, int *ack) {
    *ack = 0;
    if (ctrl & 0x2000) return 0xff; /* slot 2: empty */
    u16 btn = (u16)~pressed();
    if (!active) {
        if (out == 0x01) { active = 1; seq = 1; *ack = 1; }
        return 0xff;
    }
    switch (seq++) {
    case 1: if (out == 0x42) { *ack = 1; return 0x41; } active = 0; return 0xff;
    case 2: *ack = 1; return 0x5a;
    case 3: *ack = 1; return (u8)btn;
    case 4: active = 0; return (u8)(btn >> 8);
    }
    active = 0;
    return 0xff;
}

void sio0_tick(void) {
    if (!busy || cycles < event_at) return;
    if (busy == 1) {
        int ack;
        rx_buf = pad_byte(tx_val, &ack);
        rx_full = 1;
        ctrl &= ~4u; /* RXEN clears after one byte */
        if (ctrl & 0x800) { stat |= 0x200; irq_raise(7); }
        if (!ack) {
            active = 0;
            busy = 0;
            if (can_transfer()) begin();
        } else {
            busy = 2;
            event_at = cycles + 450;
        }
    } else {
        stat |= 0x80; /* ACKINPUT */
        if (ctrl & 0x1000) { stat |= 0x200; irq_raise(7); }
        busy = 0;
        if (can_transfer()) begin();
    }
    update_stat();
}

u32 sio0_read(u32 off) {
    switch (off) {
    case 0x0: {
        sio0_tick();
        u8 v = rx_full ? rx_buf : 0xff;
        rx_full = 0;
        update_stat();
        return v | (v << 8) | (v << 16) | ((u32)v << 24);
    }
    case 0x4: {
        sio0_tick();
        u32 v = stat;
        stat &= ~0x80u;
        return v;
    }
    case 0x8: return mode;
    case 0xa: return ctrl & 0x3f2f;
    case 0xe: return baud;
    }
    return 0xffffffffu;
}

void sio0_write(u32 off, u32 v) {
    switch (off) {
    case 0x0:
        tx_buf = (u8)v;
        tx_full = 1;
        if (ctrl & 0x400) { stat |= 0x200; irq_raise(7); }
        if (!busy && can_transfer()) begin();
        update_stat();
        break;
    case 0xa:
        ctrl = (u16)v;
        if (ctrl & 0x40) { /* reset */
            busy = 0; ctrl = 0; stat = 0; mode = 0; baud = 0;
            rx_full = tx_full = 0; active = 0;
        }
        if (ctrl & 0x10) stat &= ~0x200u; /* acknowledge */
        if (!(ctrl & 2)) active = 0;     /* deselect ends the exchange */
        if (!(ctrl & 2) || !(ctrl & 1)) busy = 0;
        else if (!busy && can_transfer()) begin();
        update_stat();
        break;
    case 0x8: mode = (u16)(v & 0x13f); break;
    case 0xe: baud = (u16)v; break;
    }
}
