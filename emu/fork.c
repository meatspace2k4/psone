/* Branching for closed-loop play (PSX_CONTROL). control_step in bus.c hands each command line here.

   At a CTL prompt the player may send any number of these before the line that resumes the machine:
     fork <id> <fields> <spec>   fork() a copy of the machine (copy-on-write, nothing serialised). The copy
                                 plays <spec> for <fields> fields, writes <outdir>/fork_<id>.ppm (displayed
                                 picture) and <outdir>/fork_<id>.ram (the first 2 MB of RAM) and exits. The
                                 parent stays at this field and answers nothing; children run in parallel.
     join                        wait for every forked child: one "JOIN <id> <exit status> <ppm> <ram>" line
                                 each, then "JOINED <count>".
     dump                        write <outdir>/ctl.ram (first 2 MB of RAM) and answer "DUMP <path>".
     play <fields> <spec>        resume: the parent plays <spec> for <fields> fields, then prompts with CTL
                                 at exactly that field (whatever the PSX_CONTROL cadence). The emulator is
                                 deterministic, so replaying a child's spec reproduces that child's end state.
   <spec> is comma-separated "<offset>:<buttons>" steps, offsets in fields from the prompt, buttons as in
   sio0.c ('+'-joined names or none); each step holds until the next. Example: 0:up,40:up+cross,52:up
   A step "<offset>:snap" changes no buttons; in a child it also writes fork_<id>_<offset>.ppm/.ram (the
   picture and RAM at that field), so one child reports a mid-branch state and its end state.

   Forking needs a process with no shared outputs: it is refused unless PSX_NORENDER is set and
   PSX_WINDOW, PSX_OBS and PSX_DEBUG_PORT are not (a child would write into the video pipe, the
   observatory session or the debugger socket). */
#include "psx.h"
#include <ctype.h>
#include <sys/wait.h>
#include <unistd.h>

void sio0_set_live(const char *);
void gpu_display_window(u8 *, int *, int *);

#define MAXSTEP 256
static struct { u64 at; char btn[96]; } steps[MAXSTEP];
static int nsteps, cur, running, is_child;
static u64 start, len;
static char child_id[64];
static struct { pid_t pid; char id[64]; } kids[64];
static int nkids;

static int parse_spec(const char *spec) {
    nsteps = 0;
    char tmp[4096];
    snprintf(tmp, sizeof tmp, "%s", spec);
    for (char *t = strtok(tmp, ",\n\r "); t; t = strtok(NULL, ",\n\r ")) {
        char *c = strchr(t, ':');
        if (!c || nsteps >= MAXSTEP) return 0;
        *c = 0;
        steps[nsteps].at = strtoull(t, 0, 10);
        snprintf(steps[nsteps].btn, sizeof steps[nsteps].btn, "%s", c + 1);
        if (nsteps && steps[nsteps].at < steps[nsteps - 1].at) return 0;
        nsteps++;
    }
    return nsteps > 0;
}

static void write_ram(const char *path);
static void write_ppm(const char *path);
static const char *out_dir;

static void apply_due(u64 frame) {
    for (; cur < nsteps && steps[cur].at <= frame - start; cur++) {
        if (strcmp(steps[cur].btn, "snap")) { sio0_set_live(steps[cur].btn); continue; }
        if (!is_child) continue; /* a parent replaying a child's spec takes no snapshots */
        char p[1024];
        snprintf(p, sizeof p, "%s/fork_%s_%llu.ppm", out_dir, child_id, (unsigned long long)steps[cur].at);
        write_ppm(p);
        snprintf(p, sizeof p, "%s/fork_%s_%llu.ram", out_dir, child_id, (unsigned long long)steps[cur].at);
        write_ram(p);
    }
}

static void begin(u64 frame, u64 fields) {
    start = frame;
    len = fields;
    cur = 0;
    running = 1;
    apply_due(frame);
}

static void write_ram(const char *path) {
    FILE *f = fopen(path, "wb");
    if (f) { fwrite(ram, 1, 0x200000, f); fclose(f); }
}

static void write_ppm(const char *path) {
    static u8 *buf;
    if (!buf) buf = malloc(1024 * 512 * 3);
    int w, h;
    gpu_display_window(buf, &w, &h);
    FILE *f = fopen(path, "wb");
    if (!f) return;
    fprintf(f, "P6\n%d %d\n255\n", w, h);
    fwrite(buf, 1, (size_t)w * h * 3, f);
    fclose(f);
}

/* Called every field. 1: a branch is playing (no prompt); 2: the parent's branch just ended (prompt
   now); 0: idle. A child that reaches its end writes its outputs and exits here. */
int branch_field(u64 frame, const char *outdir) {
    if (!running) return 0;
    if (frame - start < len) { apply_due(frame); return 1; }
    running = 0;
    if (is_child) {
        char p[1024];
        snprintf(p, sizeof p, "%s/fork_%s.ppm", outdir, child_id);
        write_ppm(p);
        snprintf(p, sizeof p, "%s/fork_%s.ram", outdir, child_id);
        write_ram(p);
        _exit(0);
    }
    return 2;
}

static int forking_allowed(void) {
    return getenv("PSX_NORENDER") && !getenv("PSX_WINDOW") && !getenv("PSX_OBS") && !getenv("PSX_DEBUG_PORT");
}

/* 0: not a branch command (the line is buttons); 1: answered, read the next line; 2: play started.
   own[] lists the parent's output files (NULL-terminated); a child points them at /dev/null. */
int branch_command(const char *line, u64 frame, const char *outdir, FILE **own[], u64 *max_frames) {
    out_dir = outdir;
    char id[64];
    unsigned long long fields;
    int n = 0;
    if (sscanf(line, "fork %63s %llu %n", id, &fields, &n) == 2 && n) {
        for (char *c = id; *c; c++)
            if (!isalnum((unsigned char)*c) && *c != '_' && *c != '-') *c = '_';
        if (!forking_allowed()) { printf("ERR fork needs PSX_NORENDER without PSX_WINDOW/PSX_OBS/PSX_DEBUG_PORT\n"); fflush(stdout); return 1; }
        if (nkids >= 64) { printf("ERR too many children; join first\n"); fflush(stdout); return 1; }
        if (!parse_spec(line + n) || !fields) { printf("ERR bad spec for %s\n", id); fflush(stdout); return 1; }
        fflush(NULL); /* nothing buffered may be written twice */
        pid_t pid = fork();
        if (pid < 0) { printf("ERR fork failed\n"); fflush(stdout); return 1; }
        if (pid == 0) {
            is_child = 1;
            snprintf(child_id, sizeof child_id, "%s", id);
            freopen("/dev/null", "w", stdout);
            freopen("/dev/null", "w", stderr);
            FILE *null = fopen("/dev/null", "w");
            for (int i = 0; own[i]; i++) *own[i] = null;
            *max_frames = ~0ull;
            begin(frame, fields);
            return 2;
        }
        kids[nkids].pid = pid;
        snprintf(kids[nkids].id, sizeof kids[nkids].id, "%s", id);
        nkids++;
        return 1;
    }
    if (!strncmp(line, "join", 4)) {
        for (int i = 0; i < nkids; i++) {
            int st = 0;
            waitpid(kids[i].pid, &st, 0);
            printf("JOIN %s %d %s/fork_%s.ppm %s/fork_%s.ram\n", kids[i].id, WIFEXITED(st) ? WEXITSTATUS(st) : -1, outdir,
                   kids[i].id, outdir, kids[i].id);
        }
        printf("JOINED %d\n", nkids);
        fflush(stdout);
        nkids = 0;
        return 1;
    }
    if (!strncmp(line, "dump", 4)) {
        char p[1024];
        snprintf(p, sizeof p, "%s/ctl.ram", outdir);
        write_ram(p);
        printf("DUMP %s\n", p);
        fflush(stdout);
        return 1;
    }
    if (sscanf(line, "play %llu %n", &fields, &n) == 1 && n) {
        if (!parse_spec(line + n) || !fields) { printf("ERR bad play spec\n"); fflush(stdout); return 1; }
        (void)frame;
        begin(frame, fields);
        return 2;
    }
    return 0;
}
