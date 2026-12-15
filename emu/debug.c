/* Debug server: a line-based JSON protocol over TCP that the observatory's debugger plugin (or any agent)
   attaches to while the emulator runs. Commands and replies are documented in
   observatory/plugins/debugger/protocol.json; extend both together.

   Enabled by PSX_DEBUG_PORT=<port> (0 = pick a free port), or automatically when PSX_OBS is set.
   The chosen port is written to <PSX_OBS>/debug.json so a debugger can find the session.

   Requests:  {"id":7,"cmd":"regs"}          one JSON object per line
   Replies:   {"id":7,"ok":true,...}          same id
   Events:    {"event":"stopped","reason":"breakpoint","pc":"8003f19c","field":191}   (no id) */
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

/* side-effect-free read: RAM, BIOS and scratchpad only (I/O reads would disturb devices) */
static u32 cpu_peek(u32 addr, int size) {
    (void)size;
    u32 a = addr & 0x1fffffff;
    if (a < 0x00800000) return ram[a & (RAM_SIZE - 1)];
    if (a >= 0x1fc00000 && a < 0x1fc80000) return bios[a - 0x1fc00000];
    if (a >= 0x1f800000 && a < 0x1f800400) return scratch[a & 0x3ff];
    return 0;
}

static int lsock = -1, csock = -1;
static char inbuf[8192];
static int inlen;

int dbg_stopped;           /* machine held: the main loop spins in dbg_wait() */
static long long step_insns = -1;  /* >0: stop after this many instructions */
static long long step_fields = -1; /* >0: stop after this many fields */
static u32 bps[64];
static int nbps;
int dbg_active;            /* any breakpoint or step armed: main loop calls dbg_before_insn */

static void sendf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void sendf(const char *fmt, ...) {
    if (csock < 0) return;
    char buf[65536];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof buf - 2, fmt, ap);
    va_end(ap);
    if (n < 0) return;
    if (n > (int)sizeof buf - 2) n = sizeof buf - 2;
    buf[n++] = '\n';
    for (int off = 0; off < n;) {
        ssize_t w = send(csock, buf + off, n - off, 0);
        if (w <= 0) { close(csock); csock = -1; return; }
        off += (int)w;
    }
}

static void stop(const char *reason) {
    dbg_stopped = 1;
    step_insns = step_fields = -1;
    dbg_active = nbps > 0;
    sendf("{\"event\":\"stopped\",\"reason\":\"%s\",\"pc\":\"%08x\",\"field\":%llu}", reason, cpu_pc,
          (unsigned long long)bus_frame());
}

void dbg_init(void) {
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
    if (bind(lsock, (struct sockaddr *)&a, sizeof a) || listen(lsock, 1)) {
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
    if (*p == '"') {
        int i = 0;
        for (p++; *p && *p != '"' && i < outsz - 1; p++) out[i++] = *p;
        out[i] = 0;
    } else {
        int i = 0;
        for (; *p && *p != ',' && *p != '}' && *p != ' ' && i < outsz - 1; p++) out[i++] = *p;
        out[i] = 0;
    }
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
    return (u32)strtoul(s, NULL, 16); /* addresses are hex strings, with or without 0x */
}

static void handle(const char *line) {
    char cmd[32] = "", idbuf[32] = "null";
    jstr(line, "cmd", cmd, sizeof cmd);
    jstr(line, "id", idbuf, sizeof idbuf);
    const char *id = idbuf;
    if (!strcmp(cmd, "hello")) {
        sendf("{\"id\":%s,\"ok\":true,\"emulator\":\"psone\",\"field\":%llu,\"stopped\":%s,\"pc\":\"%08x\"}", id,
              (unsigned long long)bus_frame(), dbg_stopped ? "true" : "false", cpu_pc);
    } else if (!strcmp(cmd, "pause")) {
        sendf("{\"id\":%s,\"ok\":true}", id);
        stop("pause");
    } else if (!strcmp(cmd, "continue")) {
        dbg_stopped = 0;
        sendf("{\"id\":%s,\"ok\":true}", id);
    } else if (!strcmp(cmd, "step")) {
        step_insns = jint(line, "insns", 1);
        if (step_insns < 1) step_insns = 1;
        dbg_active = 1;
        dbg_stopped = 0;
        sendf("{\"id\":%s,\"ok\":true}", id);
    } else if (!strcmp(cmd, "step_fields")) {
        step_fields = jint(line, "fields", 1);
        if (step_fields < 1) step_fields = 1;
        dbg_stopped = 0;
        sendf("{\"id\":%s,\"ok\":true}", id);
    } else if (!strcmp(cmd, "break_add") || !strcmp(cmd, "break_del")) {
        u32 pc = jaddr(line, "pc", 0);
        int found = -1;
        for (int i = 0; i < nbps; i++) if (bps[i] == pc) found = i;
        if (cmd[6] == 'a' && found < 0 && nbps < 64) bps[nbps++] = pc;
        if (cmd[6] == 'd' && found >= 0) bps[found] = bps[--nbps];
        dbg_active = nbps > 0 || step_insns > 0;
        goto list;
    } else if (!strcmp(cmd, "break_list")) {
    list:;
        char b[64 * 12 + 4] = "";
        for (int i = 0; i < nbps; i++) {
            char one[16];
            snprintf(one, sizeof one, "%s\"%08x\"", i ? "," : "", bps[i]);
            strcat(b, one);
        }
        sendf("{\"id\":%s,\"ok\":true,\"breakpoints\":[%s]}", id, b);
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
        sendf("{\"id\":%s,\"ok\":true,\"pc\":\"%08x\",\"gpr\":{%s},\"hi\":\"%08x\",\"lo\":\"%08x\","
              "\"cop0\":{\"sr\":\"%08x\",\"cause\":\"%08x\",\"epc\":\"%08x\",\"badvaddr\":\"%08x\"},"
              "\"field\":%llu,\"cycles\":%llu}",
              id, cpu_pc, g, hi, lo, c0[12], c0[13], c0[14], c0[8], (unsigned long long)bus_frame(),
              (unsigned long long)cycles);
    } else if (!strcmp(cmd, "mem")) {
        u32 addr = jaddr(line, "addr", 0);
        long long len = jint(line, "len", 64);
        if (len < 1) len = 1;
        if (len > 16384) len = 16384;
        char *hex = malloc((size_t)len * 2 + 1);
        for (long long i = 0; i < len; i++) snprintf(hex + i * 2, 3, "%02x", cpu_peek(addr + (u32)i, 1) & 0xff);
        sendf("{\"id\":%s,\"ok\":true,\"addr\":\"%08x\",\"hex\":\"%s\"}", id, addr, hex);
        free(hex);
    } else if (!strcmp(cmd, "poke")) {
        u32 addr = jaddr(line, "addr", 0);
        u32 val = jaddr(line, "value", 0);
        int size = (int)jint(line, "size", 4);
        if (size != 1 && size != 2) size = 4;
        bus_write(addr, val, size);
        sendf("{\"id\":%s,\"ok\":true}", id);
    } else {
        sendf("{\"id\":%s,\"ok\":false,\"error\":\"unknown cmd '%s' (see protocol.json)\"}", id, cmd);
    }
}

/* service the socket: accept a debugger, run whole request lines */
void dbg_poll(void) {
    if (lsock < 0) return;
    if (csock < 0) {
        int c = accept(lsock, NULL, NULL);
        if (c >= 0) {
            fcntl(c, F_SETFL, O_NONBLOCK);
            csock = c;
            inlen = 0;
            sendf("{\"event\":\"attached\",\"pc\":\"%08x\",\"field\":%llu,\"stopped\":%s}", cpu_pc,
                  (unsigned long long)bus_frame(), dbg_stopped ? "true" : "false");
        }
    }
    if (csock < 0) return;
    for (;;) {
        ssize_t r = recv(csock, inbuf + inlen, sizeof inbuf - 1 - inlen, 0);
        if (r == 0) { close(csock); csock = -1; return; } /* detached: the machine keeps its state */
        if (r < 0) break;
        inlen += (int)r;
        inbuf[inlen] = 0;
        char *nl;
        while ((nl = strchr(inbuf, '\n'))) {
            *nl = 0;
            if (nl > inbuf) handle(inbuf);
            int rest = inlen - (int)(nl + 1 - inbuf);
            memmove(inbuf, nl + 1, rest);
            inlen = rest;
            inbuf[inlen] = 0;
        }
        if (inlen >= (int)sizeof inbuf - 1) inlen = 0;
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

/* hold the machine while stopped, still serving the debugger */
void dbg_wait(void) {
    while (dbg_stopped) {
        dbg_poll();
        if (lsock < 0) { dbg_stopped = 0; break; }
        fd_set rs;
        FD_ZERO(&rs);
        int m = lsock;
        FD_SET(lsock, &rs);
        if (csock >= 0) { FD_SET(csock, &rs); if (csock > m) m = csock; }
        struct timeval tv = {0, 100000};
        select(m + 1, &rs, NULL, NULL, &tv);
    }
}
