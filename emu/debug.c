/* Debug server: a line-based JSON protocol over TCP. Several debuggers can attach at once (the ImHex
   plugin's provider and views, agents, scripts). Commands and replies are documented in
   observatory/plugins/debugger/protocol.json; extend both together.

   Enabled by PSX_DEBUG_PORT=<port> (0 = pick a free port), or automatically when PSX_OBS is set.
   The chosen port is written to <PSX_OBS>/debug.json so a debugger can find the session.

   Requests:  {"id":7,"cmd":"regs"}          one JSON object per line
   Replies:   {"id":7,"ok":true,...}          same id, to the client that asked
   Events:    {"event":"stopped","reason":"breakpoint","pc":"8003f19c","field":191}   to every client */
#include "psx.h"
#include <stdarg.h>
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>

u64 bus_frame(void);
void cpu_debug_state(u32 *hi, u32 *lo, u32 *cop0);

#define MAXCLI 8
typedef struct { int fd; char buf[8192]; int len; } Client;
static Client cli[MAXCLI];
static int lsock = -1;
static int cur = -1; /* client whose request is being handled */

int dbg_stopped;                    /* machine held: the main loop spins in dbg_wait() */
int dbg_active;                     /* breakpoints or instruction stepping armed */
static long long step_insns = -1;   /* >0: stop after this many instructions */
static long long step_fields = -1;  /* >0: stop after this many fields */
static u32 bps[64];
static int nbps;

/* side-effect-free read: RAM, BIOS and scratchpad only (I/O reads would disturb devices) */
static u8 peek8(u32 addr) {
    u32 a = addr & 0x1fffffff;
    if (a < 0x00800000) return ram[a & (RAM_SIZE - 1)];
    if (a >= 0x1fc00000 && a < 0x1fc80000) return bios[a - 0x1fc00000];
    if (a >= 0x1f800000 && a < 0x1f800400) return scratch[a & 0x3ff];
    return 0;
}

static void drop(int i) {
    if (cli[i].fd >= 0) close(cli[i].fd);
    cli[i].fd = -1;
    cli[i].len = 0;
}

static void send_to(int i, const char *s, int n) {
    if (i < 0 || cli[i].fd < 0) return;
    for (int off = 0; off < n;) {
        ssize_t w = send(cli[i].fd, s + off, n - off, 0);
        if (w < 0 && errno == EAGAIN) {
            fd_set ws;
            FD_ZERO(&ws);
            FD_SET(cli[i].fd, &ws);
            struct timeval tv = {1, 0};
            if (select(cli[i].fd + 1, NULL, &ws, NULL, &tv) <= 0) { drop(i); return; }
            continue;
        }
        if (w <= 0) { drop(i); return; }
        off += (int)w;
    }
}

/* to = -1: every client (events), otherwise that client (replies) */
static void sendf(int to, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void sendf(int to, const char *fmt, ...) {
    static char buf[65536];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof buf - 2, fmt, ap);
    va_end(ap);
    if (n < 0) return;
    if (n > (int)sizeof buf - 2) n = sizeof buf - 2;
    buf[n++] = '\n';
    if (to >= 0) send_to(to, buf, n);
    else for (int i = 0; i < MAXCLI; i++) send_to(i, buf, n);
}

static void stop(const char *reason) {
    dbg_stopped = 1;
    step_insns = step_fields = -1;
    dbg_active = nbps > 0;
    sendf(-1, "{\"event\":\"stopped\",\"reason\":\"%s\",\"pc\":\"%08x\",\"field\":%llu}", reason, cpu_pc,
          (unsigned long long)bus_frame());
}

void dbg_init(void) {
    for (int i = 0; i < MAXCLI; i++) cli[i].fd = -1;
    const char *ps = getenv("PSX_DEBUG_PORT");
    const char *obs = getenv("PSX_OBS");
    if (!ps && !obs) return;
    int port = ps ? atoi(ps) : 0;
    lsock = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(lsock, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a.sin_port = htons((u16)port);
    if (bind(lsock, (struct sockaddr *)&a, sizeof a) || listen(lsock, MAXCLI)) {
        fprintf(stderr, "debug: cannot listen on port %d\n", port);
        close(lsock);
        lsock = -1;
        return;
    }
    socklen_t al = sizeof a;
    getsockname(lsock, (struct sockaddr *)&a, &al);
    fcntl(lsock, F_SETFL, O_NONBLOCK);
    fprintf(stderr, "debug: listening on 127.0.0.1:%d\n", ntohs(a.sin_port));
    if (obs) {
        char p[1024];
        snprintf(p, sizeof p, "%s/debug.json", obs);
        FILE *f = fopen(p, "w");
        if (f) { fprintf(f, "{\"host\":\"127.0.0.1\",\"port\":%d,\"pid\":%d}\n", ntohs(a.sin_port), (int)getpid()); fclose(f); }
    }
}

/* tiny field extractors for flat JSON requests */
static int jstr(const char *j, const char *key, char *out, int outsz) {
    char pat[64];
    snprintf(pat, sizeof pat, "\"%s\"", key);
    const char *p = strstr(j, pat);
    if (!p) return 0;
    p = strchr(p + strlen(pat), ':');
    if (!p) return 0;
    while (*++p == ' ') {}
    int i = 0;
    if (*p == '"') {
        for (p++; *p && *p != '"' && i < outsz - 1; p++) out[i++] = *p;
    } else {
        for (; *p && *p != ',' && *p != '}' && *p != ' ' && i < outsz - 1; p++) out[i++] = *p;
    }
    out[i] = 0;
    return 1;
}
static long long jint(const char *j, const char *key, long long def) {
    char s[64];
    if (!jstr(j, key, s, sizeof s)) return def;
    return strtoll(s, NULL, 0);
}
static u32 jaddr(const char *j, const char *key, u32 def) {
    char s[64];
    if (!jstr(j, key, s, sizeof s)) return def;
    return (u32)strtoul(s, NULL, 16); /* addresses and values are hex strings, with or without 0x */
}

static void handle(const char *line) {
    char cmd[32] = "", idbuf[32] = "null";
    jstr(line, "cmd", cmd, sizeof cmd);
    jstr(line, "id", idbuf, sizeof idbuf);
    const char *id = idbuf;
    if (!strcmp(cmd, "hello")) {
        sendf(cur, "{\"id\":%s,\"ok\":true,\"emulator\":\"psone\",\"field\":%llu,\"stopped\":%s,\"pc\":\"%08x\"}", id,
              (unsigned long long)bus_frame(), dbg_stopped ? "true" : "false", cpu_pc);
    } else if (!strcmp(cmd, "pause")) {
        sendf(cur, "{\"id\":%s,\"ok\":true}", id);
        stop("pause");
    } else if (!strcmp(cmd, "continue")) {
        dbg_stopped = 0;
        sendf(cur, "{\"id\":%s,\"ok\":true}", id);
    } else if (!strcmp(cmd, "step")) {
        step_insns = jint(line, "insns", 1);
        if (step_insns < 1) step_insns = 1;
        dbg_active = 1;
        dbg_stopped = 0;
        sendf(cur, "{\"id\":%s,\"ok\":true}", id);
    } else if (!strcmp(cmd, "step_fields")) {
        step_fields = jint(line, "fields", 1);
        if (step_fields < 1) step_fields = 1;
        dbg_stopped = 0;
        sendf(cur, "{\"id\":%s,\"ok\":true}", id);
    } else if (!strcmp(cmd, "break_add") || !strcmp(cmd, "break_del") || !strcmp(cmd, "break_list")) {
        if (strcmp(cmd, "break_list")) {
            u32 pc = jaddr(line, "pc", 0);
            int found = -1;
            for (int i = 0; i < nbps; i++) if (bps[i] == pc) found = i;
            if (cmd[6] == 'a' && found < 0 && nbps < 64) bps[nbps++] = pc;
            if (cmd[6] == 'd' && found >= 0) bps[found] = bps[--nbps];
            dbg_active = nbps > 0 || step_insns > 0;
        }
        char b[64 * 12 + 4] = "";
        for (int i = 0; i < nbps; i++) {
            char one[16];
            snprintf(one, sizeof one, "%s\"%08x\"", i ? "," : "", bps[i]);
            strcat(b, one);
        }
        sendf(cur, "{\"id\":%s,\"ok\":true,\"breakpoints\":[%s]}", id, b);
    } else if (!strcmp(cmd, "regs")) {
        static const char *names[32] = {"zero", "at", "v0", "v1", "a0", "a1", "a2", "a3", "t0", "t1", "t2",
                                        "t3", "t4", "t5", "t6", "t7", "s0", "s1", "s2", "s3", "s4", "s5",
                                        "s6", "s7", "t8", "t9", "k0", "k1", "gp", "sp", "fp", "ra"};
        u32 hi, lo, c0[32];
        cpu_debug_state(&hi, &lo, c0);
        char g[32 * 24] = "";
        for (int i = 0; i < 32; i++) {
            char one[32];
            snprintf(one, sizeof one, "%s\"%s\":\"%08x\"", i ? "," : "", names[i], cpu_regs[i]);
            strcat(g, one);
        }
        sendf(cur, "{\"id\":%s,\"ok\":true,\"pc\":\"%08x\",\"stopped\":%s,\"gpr\":{%s},\"hi\":\"%08x\",\"lo\":\"%08x\","
                   "\"cop0\":{\"sr\":\"%08x\",\"cause\":\"%08x\",\"epc\":\"%08x\",\"badvaddr\":\"%08x\"},"
                   "\"field\":%llu,\"cycles\":%llu}",
              id, cpu_pc, dbg_stopped ? "true" : "false", g, hi, lo, c0[12], c0[13], c0[14], c0[8],
              (unsigned long long)bus_frame(), (unsigned long long)cycles);
    } else if (!strcmp(cmd, "mem")) {
        u32 addr = jaddr(line, "addr", 0);
        long long len = jint(line, "len", 64);
        if (len < 1) len = 1;
        if (len > 16384) len = 16384;
        char *hex = malloc((size_t)len * 2 + 1);
        for (long long i = 0; i < len; i++) snprintf(hex + i * 2, 3, "%02x", peek8(addr + (u32)i));
        sendf(cur, "{\"id\":%s,\"ok\":true,\"addr\":\"%08x\",\"hex\":\"%s\"}", id, addr, hex);
        free(hex);
    } else if (!strcmp(cmd, "poke")) {
        u32 addr = jaddr(line, "addr", 0);
        u32 val = jaddr(line, "value", 0);
        int size = (int)jint(line, "size", 4);
        if (size != 1 && size != 2) size = 4;
        bus_write(addr, val, size);
        sendf(cur, "{\"id\":%s,\"ok\":true}", id);
    } else {
        sendf(cur, "{\"id\":%s,\"ok\":false,\"error\":\"unknown cmd '%s' (see protocol.json)\"}", id, cmd);
    }
}

/* accept new debuggers and run every complete request line */
void dbg_poll(void) {
    if (lsock < 0) return;
    for (;;) {
        int c = accept(lsock, NULL, NULL);
        if (c < 0) break;
        int slot = -1;
        for (int i = 0; i < MAXCLI; i++) if (cli[i].fd < 0) { slot = i; break; }
        if (slot < 0) { close(c); continue; }
        fcntl(c, F_SETFL, O_NONBLOCK);
        cli[slot].fd = c;
        cli[slot].len = 0;
        sendf(slot, "{\"event\":\"attached\",\"pc\":\"%08x\",\"field\":%llu,\"stopped\":%s}", cpu_pc,
              (unsigned long long)bus_frame(), dbg_stopped ? "true" : "false");
    }
    for (int i = 0; i < MAXCLI; i++) {
        Client *k = &cli[i];
        while (k->fd >= 0) {
            ssize_t r = recv(k->fd, k->buf + k->len, sizeof k->buf - 1 - k->len, 0);
            if (r == 0) { drop(i); break; } /* detached: the machine keeps its state */
            if (r < 0) break;
            k->len += (int)r;
            k->buf[k->len] = 0;
            char *nl;
            while (k->fd >= 0 && (nl = strchr(k->buf, '\n'))) {
                *nl = 0;
                cur = i;
                if (nl > k->buf) handle(k->buf);
                cur = -1;
                if (k->fd < 0) break;
                int rest = k->len - (int)(nl + 1 - k->buf);
                memmove(k->buf, nl + 1, rest);
                k->len = rest;
                k->buf[k->len] = 0;
            }
            if (k->len >= (int)sizeof k->buf - 1) k->len = 0;
        }
    }
}

/* called before every instruction while dbg_active */
void dbg_before_insn(u32 pc) {
    for (int i = 0; i < nbps; i++)
        if (bps[i] == pc) { stop("breakpoint"); return; }
    if (step_insns > 0 && --step_insns == 0) stop("step");
}

/* called once per field */
void dbg_field(void) {
    dbg_poll();
    if (step_fields > 0 && --step_fields == 0) stop("step_fields");
}

/* hold the machine while stopped, still serving debuggers */
void dbg_wait(void) {
    while (dbg_stopped) {
        dbg_poll();
        if (lsock < 0) { dbg_stopped = 0; break; }
        fd_set rs;
        FD_ZERO(&rs);
        int m = lsock;
        FD_SET(lsock, &rs);
        for (int i = 0; i < MAXCLI; i++)
            if (cli[i].fd >= 0) { FD_SET(cli[i].fd, &rs); if (cli[i].fd > m) m = cli[i].fd; }
        struct timeval tv = {0, 100000};
        select(m + 1, &rs, NULL, NULL, &tv);
    }
}
