/* GPU: GP0/GP1 command processing and a software rasterizer following the hardware fill rules
   (pixel centres at integer coordinates, top/left edges inclusive, right/bottom edges excluded). */
#include "psx.h"

u16 vram[512][1024];

static u32 fifo[16];
static int fifo_n, fifo_need;
static int polyline;            /* collecting a polyline */
static u32 cmd;

/* VRAM transfer state */
static int xfer_mode; /* 0 none, 1 CPU->VRAM, 2 VRAM->CPU */
static int xf_x, xf_y, xf_w, xf_h, xf_i, xf_n;

/* draw state */
static int tp_x, tp_y, tp_abr, tp_depth, dither, draw_display, tex_disable;
static u32 stat_lo;      /* GPUSTAT bits 0-10: the raw E1h / polygon texpage bits */
static int allow_texdis; /* GP1(09): E1h bit 11 may set texture disable (GPUSTAT 15) */
static int rect_flip_x, rect_flip_y;
static int tw_mx, tw_my, tw_ox, tw_oy;
static int da_x1, da_y1, da_x2, da_y2;
static int off_x, off_y;
static int mask_set, mask_check;

/* display state */
static int disp_x, disp_y, h1 = 0x200, h2 = 0xc00, v1 = 0x10, v2 = 0x100;
static u32 dmode;
static int disp_off = 1;
static u32 gpuread_latch;
static int irq_flag;
static int dma_dir;

/* command timing (CPU cycles), DuckStation's measured v2 GPU costs */
u64 gpu_busy_until;
u32 gpu_last_ticks;
/* time at which words arrive: the CPU's clock, or the DMA engine's when it pushes words (gpu_clock != 0) */
u64 gpu_clock;
static u64 gnow(void) { return gpu_clock ? gpu_clock : cycles; }
static void add_ticks(u32 t) {
    u64 base = gpu_busy_until > gnow() ? gpu_busy_until : gnow();
    gpu_busy_until = base + t;
    gpu_last_ticks = t;
}

/* GP0 command FIFO (16 words). Commands execute functionally as soon as they are complete, but in time
   each starts only when the GPU has finished the previous ones; until it starts, its words sit in the FIFO.
   gq[] lists, in order, the words of queued commands with the time each command starts (leaves the FIFO). */
#define GP0_FIFO_WORDS 16
static struct { u64 start; u32 words; } gq[256];
static int gq_head, gq_n;
static void gq_push(u64 start, u32 words) {
    if (gq_n && gq[(gq_head + gq_n - 1) & 255].start == start) { gq[(gq_head + gq_n - 1) & 255].words += words; return; }
    if (gq_n == 256) { gq_head = (gq_head + 1) & 255; gq_n--; }
    gq[(gq_head + gq_n) & 255].start = start;
    gq[(gq_head + gq_n) & 255].words = words;
    gq_n++;
}
static void gq_drain(u64 t) {
    while (gq_n && gq[gq_head].start <= t) { gq_head = (gq_head + 1) & 255; gq_n--; }
}
static int fifo_n_partial(void) { return fifo_n; } /* words of the command still being assembled */
/* earliest time >= t at which the FIFO can take another word */
u64 gpu_fifo_room_at(u64 t) {
    gq_drain(t);
    u32 q = (u32)fifo_n_partial();
    for (int i = 0; i < gq_n; i++) q += gq[(gq_head + i) & 255].words;
    if (q < GP0_FIFO_WORDS) return t;
    for (int i = 0; i < gq_n; i++) {
        q -= gq[(gq_head + i) & 255].words;
        if (q < GP0_FIFO_WORDS) return gq[(gq_head + i) & 255].start;
    }
    return gpu_busy_until > t ? gpu_busy_until : t; /* only a partial command is waiting */
}
/* the time a command completed now would start executing */
static u64 cmd_start(void) { return gpu_busy_until > gnow() ? gpu_busy_until : gnow(); }

/* 480i with "draw to displayed field" off: rows of the field being scanned out are not drawn */
static int skip_lsb = -1;
static int skip_active(void) { return (dmode & 0x24) == 0x24 && !draw_display; }
static void update_skip(void) { skip_lsb = skip_active() ? (int)((disp_y + crtc_display_field) & 1) : -1; }

/* PSX_VRAMDUMP=<path>: raw 1024x512 little-endian 16-bit VRAM written at exit */
static void vram_dump(void) {
    FILE *f = fopen(getenv("PSX_VRAMDUMP"), "wb");
    if (f) { fwrite(vram, 2, 1024 * 512, f); fclose(f); }
}

void gpu_reset(void) {
    if (getenv("PSX_VRAMDUMP")) atexit(vram_dump);
    memset(vram, 0, sizeof vram);
    fifo_n = fifo_need = 0;
    xfer_mode = 0;
    disp_off = 1;
}

static int sx11(u32 v) { return ((s32)(v << 21)) >> 21; }

/* ---------------------------------------------------------------- pixel pipeline */
static const int dither_tab[4][4] = {{-4, 0, -3, 1}, {2, -2, 3, -1}, {-3, 1, -4, 0}, {3, -1, 2, -2}};

static inline u16 texel(int u, int v, int clut_x, int clut_y, int tx, int ty, int depth) {
    u &= 0xff; v &= 0xff;
    u = (u & ~(tw_mx * 8)) | ((tw_ox & tw_mx) * 8);
    v = (v & ~(tw_my * 8)) | ((tw_oy & tw_my) * 8);
    int y = (ty + v) & 511;
    if (depth == 0) {
        u16 w = vram[y][(tx + (u >> 2)) & 1023];
        int idx = (w >> ((u & 3) * 4)) & 0xf;
        return vram[clut_y & 511][(clut_x + idx) & 1023];
    } else if (depth == 1) {
        u16 w = vram[y][(tx + (u >> 1)) & 1023];
        int idx = (w >> ((u & 1) * 8)) & 0xff;
        return vram[clut_y & 511][(clut_x + idx) & 1023];
    }
    return vram[y][(tx + u) & 1023];
}

static inline void plot(int x, int y, int r, int g, int b, int semi, int abr, int dith, int is_tex_bit15) {
    /* r,g,b: 8-bit-ish (can exceed) values before 5-bit conversion */
    if (dith) {
        int d = dither_tab[y & 3][x & 3];
        r += d; g += d; b += d;
    }
    if (r < 0) r = 0; if (r > 255) r = 255;
    if (g < 0) g = 0; if (g > 255) g = 255;
    if (b < 0) b = 0; if (b > 255) b = 255;
    if (skip_lsb >= 0 && (y & 1) == skip_lsb) return;
    int R = r >> 3, G = g >> 3, B = b >> 3;
    u16 *dst = &vram[y & 511][x & 1023];
    if (mask_check && (*dst & 0x8000)) return;
    if (semi) {
        int br = *dst & 31, bg = (*dst >> 5) & 31, bb = (*dst >> 10) & 31;
        switch (abr) {
        case 0: R = (br + R) >> 1; G = (bg + G) >> 1; B = (bb + B) >> 1; break;
        case 1: R = br + R; G = bg + G; B = bb + B; break;
        case 2: R = br - R; G = bg - G; B = bb - B; break;
        default: R = br + (R >> 2); G = bg + (G >> 2); B = bb + (B >> 2); break;
        }
        if (R < 0) R = 0; if (R > 31) R = 31;
        if (G < 0) G = 0; if (G > 31) G = 31;
        if (B < 0) B = 0; if (B > 31) B = 31;
    }
    *dst = (u16)(R | (G << 5) | (B << 10) | ((is_tex_bit15 || mask_set) ? 0x8000 : 0));
}

typedef struct { int x, y, r, g, b, u, v; } Vtx;

static int in_area(int x, int y) { return x >= da_x1 && x <= da_x2 && y >= da_y1 && y <= da_y2; }

/* shade one pixel of a primitive */
static inline void shade(int x, int y, int r, int g, int b, int u, int v, int textured, int raw, int semi,
                         int gouraud, int clut_x, int clut_y, int tx, int ty, int depth, int abr) {
    if (textured) {
        u16 t = texel(u, v, clut_x, clut_y, tx, ty, depth);
        if (t == 0) return;
        int tr = (t & 31) << 3, tg = ((t >> 5) & 31) << 3, tb = ((t >> 10) & 31) << 3;
        int st = semi && (t & 0x8000);
        if (raw) {
            plot(x, y, tr, tg, tb, st, abr, 0, t & 0x8000);
        } else {
            /* modulate: (texel5 * color8) >> 7, computed in 8-bit domain */
            int R = ((t & 31) * r) >> 4, G = (((t >> 5) & 31) * g) >> 4, B = (((t >> 10) & 31) * b) >> 4;
            /* polygons dither when shaded or texture-blended (DuckStation FillDrawCommand) */
            plot(x, y, R, G, B, st, abr, dither, t & 0x8000);
        }
    } else {
        plot(x, y, r, g, b, semi, abr, dither && gouraud, 0);
    }
}

static void draw_tri(Vtx p0, Vtx p1, Vtx p2, int textured, int raw, int semi, int gouraud,
                     int clut_x, int clut_y, int tx, int ty, int depth, int abr) {
    /* reject oversized primitives as the hardware does */
    int minx = p0.x, maxx = p0.x, miny = p0.y, maxy = p0.y;
    Vtx *pp[3] = {&p0, &p1, &p2};
    for (int i = 1; i < 3; i++) {
        if (pp[i]->x < minx) minx = pp[i]->x;
        if (pp[i]->x > maxx) maxx = pp[i]->x;
        if (pp[i]->y < miny) miny = pp[i]->y;
        if (pp[i]->y > maxy) maxy = pp[i]->y;
    }
    if (maxx - minx >= 1024 || maxy - miny >= 512) return;
    {
        int cx[3], cy[3];
        for (int i = 0; i < 3; i++) {
            cx[i] = pp[i]->x < da_x1 ? da_x1 : pp[i]->x > da_x2 ? da_x2 : pp[i]->x;
            cy[i] = pp[i]->y < da_y1 ? da_y1 : pp[i]->y > da_y2 ? da_y2 : pp[i]->y;
        }
        s64 pix = llabs((s64)cx[0] * cy[1] + (s64)cx[1] * cy[2] + (s64)cx[2] * cy[0]
                      - (s64)cx[0] * cy[2] - (s64)cx[1] * cy[0] - (s64)cx[2] * cy[1]) / 2;
        int ymin = cy[0], ymax = cy[0];
        for (int i = 1; i < 3; i++) { if (cy[i] < ymin) ymin = cy[i]; if (cy[i] > ymax) ymax = cy[i]; }
        s64 rows = ymax - ymin;
        if (skip_lsb >= 0) { pix /= 2; rows /= 2; }
        int sm = semi || mask_check, flat = !gouraud && !textured;
        int pq = flat ? (sm ? 3 : 2) : 4, rt = 2 + (sm ? (flat ? 3 : 1) : 0);
        add_ticks((u32)((pix * pq + 3) / 4 + rows * rt));
    }
    /* Hardware DDA rasterization (the Mednafen algorithm, as in DuckStation's software renderer, which matches
       console captures): vertices sorted top/bottom/side, edges walked in 32.32 fixed point, attributes
       (r,g,b,u,v) stepped per pixel and per line in 12.12 fixed point from the top-left vertex with a
       half-unit bias. Spans cover [left, right) of each line, lines [top, bottom). */
    const Vtx *v0 = &p0, *v1 = &p1, *v2 = &p2, *t;
    u32 tl;
    if (v1->x <= v0->x) tl = (v2->x <= v1->x) ? 4 : 2;
    else if (v2->x < v0->x) tl = 4;
    else tl = 1;
    if (v2->y < v1->y) { t = v1; v1 = v2; v2 = t; tl = ((tl >> 1) & 2) | ((tl << 1) & 4) | (tl & 1); }
    if (v1->y < v0->y) { t = v0; v0 = v1; v1 = t; tl = ((tl >> 1) & 1) | ((tl << 1) & 2) | (tl & 4); }
    if (v2->y < v1->y) { t = v1; v1 = v2; v2 = t; tl = ((tl >> 1) & 2) | ((tl << 1) & 4) | (tl & 1); }
    const Vtx *vs[3] = {v0, v1, v2};
    tl >>= 1;
    if (v0->y == v2->y) return;
#define FP_XY(x) (((s64)(x) << 32) + ((1ll << 32) - (1 << 11)))
#define STEP_XY(dx, dy) ((((s64)(dx) << 32) + ((dx) < 0 ? -((dy) - 1) : (dx) > 0 ? ((dy) - 1) : 0)) / (dy))
    s64 base = FP_XY(v0->x), base_step = STEP_XY(v2->x - v0->x, v2->y - v0->y);
    s64 us = v1->y == v0->y ? 0 : STEP_XY(v1->x - v0->x, v1->y - v0->y);
    s64 ls = v2->y == v1->y ? 0 : STEP_XY(v2->x - v1->x, v2->y - v1->y);
    int vo = tl != 0, vp = tl == 2 ? 3 : 0;
    int right = v1->y == v0->y ? v1->x > v0->x : us > base_step;
    struct { s64 sx[2], dx[2]; int y0, y1, up; } part[2];
    int o = vo, p = vo ^ 1, rf = right, of = !right;
    part[o].y0 = vs[0 ^ vo]->y; part[o].y1 = vs[1 ^ vo]->y;
    part[p].y0 = vs[1 ^ vp]->y; part[p].y1 = vs[2 ^ vp]->y;
    part[o].sx[rf] = FP_XY(vs[0 ^ vo]->x); part[o].dx[rf] = us;
    part[o].sx[of] = base + (s64)(vs[vo]->y - vs[0]->y) * base_step; part[o].dx[of] = base_step;
    part[o].up = vo;
    part[p].sx[rf] = FP_XY(vs[1 ^ vp]->x); part[p].dx[rf] = ls;
    part[p].sx[of] = base + (s64)(vs[1 ^ vp]->y - vs[0]->y) * base_step; part[p].dx[of] = base_step;
    part[p].up = vp != 0;
#undef FP_XY
#undef STEP_XY
#define DET(a, b) ((s64)(v1->a - v0->a) * (v2->b - v1->b) - (s64)(v2->a - v1->a) * (v1->b - v0->b))
    s64 det = DET(x, y);
    if (det == 0) return;
#define ASTEP(a, b) ((u32)(s32)(DET(a, b) * 4096 / det) << 12)
    u32 st[5][2] = {{ASTEP(r, y), ASTEP(x, r)}, {ASTEP(g, y), ASTEP(x, g)}, {ASTEP(b, y), ASTEP(x, b)},
                    {ASTEP(u, y), ASTEP(x, u)}, {ASTEP(v, y), ASTEP(x, v)}};
#undef ASTEP
#undef DET
    const Vtx *tv = vs[tl];
    int tva[5] = {tv->r, tv->g, tv->b, tv->u, tv->v};
    u32 a0[5];
    for (int k = 0; k < 5; k++) {
        if (k < 3 && !gouraud) { st[k][0] = st[k][1] = 0; }
        a0[k] = (((u32)tva[k] << 12) + (1u << 11)) << 12;
        a0[k] += st[k][0] * (u32)(-tv->x) + st[k][1] * (u32)(-tv->y);
    }
    for (int i = 0; i < 2; i++) {
        s64 lx = part[i].sx[0], rx = part[i].sx[1];
        int y = part[i].y0, ye = part[i].y1;
        u32 la[5];
        for (int k = 0; k < 5; k++) la[k] = a0[k] + st[k][1] * (u32)y;
        if (part[i].up ? y <= ye : y >= ye) continue;
        for (;;) {
            if (part[i].up) {
                y--; lx -= part[i].dx[0]; rx -= part[i].dx[1];
                for (int k = 0; k < 5; k++) la[k] -= st[k][1];
                if (sx11((u32)y) < da_y1) break;
            }
            int sy = sx11((u32)y);
            if (!part[i].up && sy > da_y2) break;
            if (sy >= da_y1 && sy <= da_y2) {
                int xs = (int)(s32)((u64)lx >> 32), xb = (int)(s32)((u64)rx >> 32);
                int w = xb - xs, cx = sx11((u32)xs);
                if (cx < da_x1) { int d = da_x1 - cx; xs += d; cx += d; w -= d; }
                if (cx + w > da_x2 + 1) w = da_x2 + 1 - cx;
                if (w > 0) {
                    u32 pa[5];
                    for (int k = 0; k < 5; k++) pa[k] = la[k] + st[k][0] * (u32)xs;
                    for (; w > 0; w--, cx++) {
                        shade(cx, sy & 511, (int)((pa[0] >> 24) & 0xff), (int)((pa[1] >> 24) & 0xff),
                              (int)((pa[2] >> 24) & 0xff), (int)((pa[3] >> 24) & 0xff), (int)((pa[4] >> 24) & 0xff),
                              textured, raw, semi, gouraud, clut_x, clut_y, tx, ty, depth, abr);
                        for (int k = 0; k < 5; k++) pa[k] += st[k][0];
                    }
                }
            }
            if (part[i].up) { if (y <= ye) break; }
            else {
                y++; lx += part[i].dx[0]; rx += part[i].dx[1];
                for (int k = 0; k < 5; k++) la[k] += st[k][1];
                if (y >= ye) break;
            }
        }
    }
}

static void draw_polygon(void) {
    int quad = (cmd >> 27) & 1, gour = (cmd >> 28) & 1, tex = (cmd >> 26) & 1, semi = (cmd >> 25) & 1, raw = (cmd >> 24) & 1;
    int n = quad ? 4 : 3;
    Vtx v[4];
    int i = 0;
    u32 col = fifo[i++] & 0xffffff;
    int clut_x = 0, clut_y = 0, tx = tp_x, ty = tp_y, depth = tp_depth, abr = tp_abr;
    for (int k = 0; k < n; k++) {
        if (k > 0 && gour) col = fifo[i++] & 0xffffff;
        u32 xy = fifo[i++];
        v[k].x = sx11(xy) + off_x;
        v[k].y = sx11(xy >> 16) + off_y;
        v[k].r = col & 0xff; v[k].g = (col >> 8) & 0xff; v[k].b = (col >> 16) & 0xff;
        v[k].u = v[k].v = 0;
        if (tex) {
            u32 t = fifo[i++];
            v[k].u = t & 0xff;
            v[k].v = (t >> 8) & 0xff;
            if (k == 0) { clut_x = ((t >> 16) & 0x3f) * 16; clut_y = (t >> 22) & 0x1ff; }
            if (k == 1) {
                u32 page = t >> 16;
                tx = (page & 0xf) * 64; ty = ((page >> 4) & 1) * 256;
                abr = (page >> 5) & 3; depth = (page >> 7) & 3;
                if (depth == 3) depth = 2;
                /* polygon texpage also updates the global texpage (GPUSTAT bits) */
                tp_x = tx; tp_y = ty; tp_abr = abr; tp_depth = depth;
                stat_lo = (stat_lo & ~0x1ffu) | (page & 0x1ff); /* polygons change bits 0-8 and 11 only */
                tex_disable = allow_texdis ? (page >> 11) & 1 : 0;
            }
        }
    }
    if (!tex) raw = 0;
    static const u16 setup[2][2][2] = {{{50, 130}, {200, 295}}, {{50, 215}, {335, 495}}};
    add_ticks(setup[quad][gour][tex]);
    draw_tri(v[0], v[1], v[2], tex, raw, semi, gour, clut_x, clut_y, tx, ty, depth, abr);
    if (quad) draw_tri(v[1], v[2], v[3], tex, raw, semi, gour, clut_x, clut_y, tx, ty, depth, abr);
}

static void draw_line_seg(Vtx a, Vtx b, int gour, int semi) {
    int dx = b.x - a.x, dy = b.y - a.y;
    if (abs(dx) >= 1024 || abs(dy) >= 512) return;
    {
        add_ticks(gour ? 124 : 60);
        int x0 = a.x < b.x ? a.x : b.x, x1 = a.x < b.x ? b.x : a.x;
        int y0 = a.y < b.y ? a.y : b.y, y1 = a.y < b.y ? b.y : a.y;
        if (x0 < da_x1) x0 = da_x1;
        if (x1 > da_x2) x1 = da_x2;
        if (y0 < da_y1) y0 = da_y1;
        if (y1 > da_y2) y1 = da_y2;
        if (x1 >= x0 && y1 >= y0) {
            u32 w = x1 - x0 + 1, h = y1 - y0 + 1, major = w > h ? w : h;
            if (skip_lsb >= 0) { u32 fh = h / 2 ? h / 2 : 1; major = major * fh / h; h = fh; }
            add_ticks((major * 4 + h * ((semi || mask_check) ? 26 : 16) + 3) / 4);
        }
    }
    /* hardware line walk (psx-spx / Mednafen / DuckStation DrawLine): one pixel per step of the major axis,
       x and y in 32.32 fixed point starting at the pixel centre, steps rounded away from zero, the walk always
       left to right, and colours in .12 fixed point */
    int steps = abs(dx) > abs(dy) ? abs(dx) : abs(dy);
    if (a.x >= b.x && steps > 0) { Vtx t = a; a = b; b = t; dx = -dx; dy = -dy; }
    s64 sdx = 0, sdy = 0;
    s32 sdr = 0, sdg = 0, sdb = 0;
    if (steps) {
        sdx = (((s64)dx << 32) + (dx < 0 ? -(steps - 1) : dx > 0 ? steps - 1 : 0)) / steps;
        sdy = (((s64)dy << 32) + (dy < 0 ? -(steps - 1) : dy > 0 ? steps - 1 : 0)) / steps;
        sdr = ((b.r - a.r) << 12) / steps;
        sdg = ((b.g - a.g) << 12) / steps;
        sdb = ((b.b - a.b) << 12) / steps;
    }
    s64 cx = (((s64)a.x << 32) | (1ll << 31)) - 1024;
    s64 cy = (((s64)a.y << 32) | (1ll << 31)) - (sdy < 0 ? 1024 : 0);
    s32 cr = (a.r << 12) | 0x800, cg = (a.g << 12) | 0x800, cb = (a.b << 12) | 0x800;
    for (int i = 0; i <= steps; i++) {
        int x = sx11((u32)(s32)(cx >> 32)), y = sx11((u32)(s32)(cy >> 32));
        int r = gour ? cr >> 12 : a.r, g = gour ? cg >> 12 : a.g, bb = gour ? cb >> 12 : a.b;
        if (in_area(x, y)) plot(x, y, r, g, bb, semi, tp_abr, dither, 0); /* lines always follow the dither bit */
        cx += sdx; cy += sdy;
        cr += sdr; cg += sdg; cb += sdb;
    }
}

static void draw_rect(void) {
    int tex = (cmd >> 26) & 1, semi = (cmd >> 25) & 1, raw = (cmd >> 24) & 1, sz = (cmd >> 27) & 3;
    int i = 0;
    u32 col = fifo[i++] & 0xffffff;
    u32 xy = fifo[i++];
    int x0 = sx11(xy) + off_x, y0 = sx11(xy >> 16) + off_y;
    int u0 = 0, v0 = 0, clut_x = 0, clut_y = 0;
    if (tex) {
        u32 t = fifo[i++];
        u0 = t & 0xff; v0 = (t >> 8) & 0xff;
        clut_x = ((t >> 16) & 0x3f) * 16; clut_y = (t >> 22) & 0x1ff;
    }
    int w, h;
    if (sz == 0) { u32 s = fifo[i++]; w = s & 0x3ff; h = (s >> 16) & 0x1ff; }
    else if (sz == 1) w = h = 1;
    else if (sz == 2) w = h = 8;
    else w = h = 16;
    int r = col & 0xff, g = (col >> 8) & 0xff, b = (col >> 16) & 0xff;
    if (!tex) raw = 0;
    {
        add_ticks(50);
        int cx0 = x0 < da_x1 ? da_x1 : x0, cx1 = x0 + w - 1 > da_x2 ? da_x2 : x0 + w - 1;
        int cy0 = y0 < da_y1 ? da_y1 : y0, cy1 = y0 + h - 1 > da_y2 ? da_y2 : y0 + h - 1;
        u32 dw = cx1 >= cx0 ? (u32)(cx1 - cx0 + 1) : 0, dh = cy1 >= cy0 ? (u32)(cy1 - cy0 + 1) : 0;
        int sm = semi || mask_check;
        u32 ppr = sm ? dw : (dw & ~1u);
        u32 e = (sm ? 64 : 16) + ppr * (sm ? 6 : 4);
        if (tex) {
            if (tp_depth == 0) e += dw * 6;
            else if (tp_depth == 1) {
                if (dw > 128) e += dw * 11;
                else if (dw * dh > 2048) e += ((dw / 4) * (4 * (128 / (dw ? dw : 1)))) * 11 / 2;
                else e += dw * 11 / 2;
            } else {
                if (dw > 128) e += dw * 20;
                else if (dw * dh > 1024) e += ((dw / 4) * (8 * (128 / (dw ? dw : 1)))) * 5;
                else e += dw * 5;
            }
        }
        if (dw < 8 && dw > 0 && e < 36) e = 36;
        if (skip_lsb >= 0) dh = dh / 2 ? dh / 2 : 1;
        add_ticks((e * dh + 7) / 8);
    }
    for (int y = 0; y < h; y++) {
        int py = y0 + y;
        if (py < da_y1 || py > da_y2) continue;
        for (int x = 0; x < w; x++) {
            int px = x0 + x;
            if (px < da_x1 || px > da_x2) continue;
            int u = rect_flip_x ? u0 - x : u0 + x;
            int v = rect_flip_y ? v0 - y : v0 + y;
            if (tex) {
                u16 t = texel(u, v, clut_x, clut_y, tp_x, tp_y, tp_depth);
                if (t == 0) continue;
                int st = semi && (t & 0x8000);
                if (raw) plot(px, py, (t & 31) << 3, ((t >> 5) & 31) << 3, ((t >> 10) & 31) << 3, st, tp_abr, 0, t & 0x8000);
                else plot(px, py, ((t & 31) * r) >> 4, (((t >> 5) & 31) * g) >> 4, (((t >> 10) & 31) * b) >> 4, st, tp_abr, 0, t & 0x8000);
            } else {
                plot(px, py, r, g, b, semi, tp_abr, 0, 0);
            }
        }
    }
}

static int cmd_len(u32 c) {
    u32 op = c >> 24;
    if (op >= 0x20 && op < 0x40) {
        int n = (op & 8) ? 4 : 3;
        return 1 + n * (1 + ((op >> 2) & 1)) + ((op & 0x10) ? n - 1 : 0);
    }
    if (op >= 0x40 && op < 0x60) {
        if (op & 8) return -1; /* polyline */
        return (op & 0x10) ? 4 : 3;
    }
    if (op >= 0x60 && op < 0x80) {
        int sz = (op >> 3) & 3;
        return 2 + ((op >> 2) & 1) + (sz == 0 ? 1 : 0);
    }
    if (op == 0x02) return 3;
    if (op >= 0x80 && op < 0xa0) return 4;
    if (op >= 0xa0 && op < 0xe0) return 3;
    return 1;
}

static void exec_cmd(void) {
    u32 op = cmd >> 24;
    if (op >= 0x20 && op < 0x40) { draw_polygon(); return; }
    if (op >= 0x40 && op < 0x60) {
        int gour = (op >> 4) & 1;
        Vtx a, b;
        u32 c0 = fifo[0] & 0xffffff, c1 = gour ? fifo[2] & 0xffffff : c0;
        u32 p0 = fifo[1], p1 = fifo[gour ? 3 : 2];
        a.x = sx11(p0) + off_x; a.y = sx11(p0 >> 16) + off_y;
        b.x = sx11(p1) + off_x; b.y = sx11(p1 >> 16) + off_y;
        a.r = c0 & 0xff; a.g = (c0 >> 8) & 0xff; a.b = (c0 >> 16) & 0xff;
        b.r = c1 & 0xff; b.g = (c1 >> 8) & 0xff; b.b = (c1 >> 16) & 0xff;
        draw_line_seg(a, b, gour, (op >> 1) & 1);
        return;
    }
    if (op >= 0x60 && op < 0x80) { draw_rect(); return; }
    switch (op) {
    case 0x02: {
        u32 c = fifo[0];
        u16 p = (u16)(((c >> 3) & 31) | (((c >> 11) & 31) << 5) | (((c >> 19) & 31) << 10));
        int x = fifo[1] & 0x3f0, y = (fifo[1] >> 16) & 0x1ff;
        int w = ((fifo[2] & 0x3ff) + 15) & ~15, h = (fifo[2] >> 16) & 0x1ff;
        for (int j = 0; j < h; j++) {
            if (skip_lsb >= 0 && (((y + j) & 511) & 1) == skip_lsb) continue;
            for (int i = 0; i < w; i++) vram[(y + j) & 511][(x + i) & 1023] = p;
        }
        add_ticks((u32)(10 + 5 * h + (w * h) / 12));
    } break;
    case 0x80: {
        int sx = fifo[1] & 0x3ff, sy = (fifo[1] >> 16) & 0x1ff, dx = fifo[2] & 0x3ff, dy = (fifo[2] >> 16) & 0x1ff;
        int w = fifo[3] & 0x3ff, h = (fifo[3] >> 16) & 0x1ff;
        if (!w) w = 0x400;
        if (!h) h = 0x200;
        /* rows go top to bottom; within a row the copy runs right to left when source and destination share
           the row and the destination starts inside the source (DuckStation CopyVRAMImpl, verified on console) */
        int rev = sy == dy && sx < dx && dx < sx + w;
        for (int j = 0; j < h; j++)
            for (int k = 0; k < w; k++) {
                int i = rev ? w - 1 - k : k;
                u16 s = vram[(sy + j) & 511][(sx + i) & 1023];
                u16 *d = &vram[(dy + j) & 511][(dx + i) & 1023];
                if (mask_check && (*d & 0x8000)) continue;
                *d = s | (mask_set ? 0x8000 : 0);
            }
        add_ticks((u32)(50 + 21 * h * ((w + 127) / 128) + (w * h * 5) / 4));
    } break;
    case 0xa0: case 0xc0:
        if (getenv("PSX_GPULOG"))
            fprintf(stderr, "xfer %02x field %llu x %u y %u w %u h %u\n", op, (unsigned long long)bus_frame(),
                    fifo[1] & 0x3ff, (fifo[1] >> 16) & 0x1ff, fifo[2] & 0xffff, (fifo[2] >> 16) & 0xffff);
        xf_x = fifo[1] & 0x3ff; xf_y = (fifo[1] >> 16) & 0x1ff;
        xf_w = ((fifo[2] & 0xffff) - 1) % 0x400 + 1;
        xf_h = (((fifo[2] >> 16) & 0xffff) - 1) % 0x200 + 1;
        xf_i = 0;
        xf_n = xf_w * xf_h;
        xfer_mode = op == 0xa0 ? 1 : 2;
        break;
    case 0xe1:
        tp_x = (cmd & 0xf) * 64; tp_y = ((cmd >> 4) & 1) * 256;
        tp_abr = (cmd >> 5) & 3; tp_depth = (cmd >> 7) & 3; if (tp_depth == 3) tp_depth = 2;
        dither = (cmd >> 9) & 1; draw_display = (cmd >> 10) & 1;
        tex_disable = allow_texdis ? (cmd >> 11) & 1 : 0;
        stat_lo = cmd & 0x7ff;
        rect_flip_x = (cmd >> 12) & 1; rect_flip_y = (cmd >> 13) & 1;
        break;
    case 0xe2: tw_mx = cmd & 31; tw_my = (cmd >> 5) & 31; tw_ox = (cmd >> 10) & 31; tw_oy = (cmd >> 15) & 31; break;
    case 0xe3: da_x1 = cmd & 0x3ff; da_y1 = (cmd >> 10) & 0x1ff; break;
    case 0xe4: da_x2 = cmd & 0x3ff; da_y2 = (cmd >> 10) & 0x1ff; break;
    case 0xe5: off_x = sx11(cmd); off_y = sx11(cmd >> 11); break;
    case 0xe6: mask_set = cmd & 1; mask_check = (cmd >> 1) & 1; break;
    case 0x1f: irq_flag = 1; irq_raise(1); break;
    default: break;
    }
}

static void xfer_write_pixel(u16 p) {
    int x = (xf_x + xf_i % xf_w) & 1023, y = (xf_y + xf_i / xf_w) & 511;
    u16 *d = &vram[y][x];
    if (!(mask_check && (*d & 0x8000))) *d = p | (mask_set ? 0x8000 : 0);
    xf_i++;
}

void gpu_gp0(u32 v) {
    if (xfer_mode == 1) {
        gq_push(cmd_start(), 1);
        xfer_write_pixel((u16)v);
        if (xf_i < xf_n) xfer_write_pixel((u16)(v >> 16));
        if (xf_i >= xf_n) xfer_mode = 0;
        return;
    }
    if (polyline) {
        /* the terminator is recognised wherever a vertex (or, shaded, a vertex colour) may follow the first vertex */
        gq_push(cmd_start(), 1);
        if ((v & 0xf000f000) == 0x50005000 && fifo_n >= 2) { polyline = 0; fifo_n = 0; return; }
        fifo[fifo_n++] = v;
        int gour = (cmd >> 28) & 1;
        int need = gour ? 4 : 3; /* shaded: colour0+cmd, xy0, colour1, xy1; flat: colour+cmd, xy0, xy1 */
        if (fifo_n == need) {
            Vtx a, b;
            u32 c0 = fifo[0] & 0xffffff, c1 = gour ? fifo[2] & 0xffffff : c0;
            u32 p0 = fifo[1], p1 = fifo[gour ? 3 : 2];
            a.x = sx11(p0) + off_x; a.y = sx11(p0 >> 16) + off_y;
            b.x = sx11(p1) + off_x; b.y = sx11(p1 >> 16) + off_y;
            a.r = c0 & 0xff; a.g = (c0 >> 8) & 0xff; a.b = (c0 >> 16) & 0xff;
            b.r = c1 & 0xff; b.g = (c1 >> 8) & 0xff; b.b = (c1 >> 16) & 0xff;
            draw_line_seg(a, b, gour, (cmd >> 25) & 1);
            /* last vertex becomes the first of the next segment */
            if (gour) { fifo[0] = fifo[2]; fifo[1] = fifo[3]; fifo_n = 2; }
            else { fifo[1] = fifo[2]; fifo_n = 2; }
        }
        return;
    }
    if (fifo_n == 0) {
        cmd = v;
        int n = cmd_len(v);
        if (n == -1) { polyline = 1; fifo[0] = v; fifo_n = 1; add_ticks(16); update_skip(); return; }
        fifo_need = n;
    }
    fifo[fifo_n++] = v;
    if (fifo_n >= fifo_need) {
        fifo_n = 0;
        gq_push(cmd_start(), (u32)fifo_need);
        update_skip();
        u32 op = cmd >> 24;
        /* PSX_PRIMLOG=<field>: every GP0 command of that field, with its words and the current draw state */
        static long primlog = -2;
        if (primlog == -2) primlog = getenv("PSX_PRIMLOG") ? atol(getenv("PSX_PRIMLOG")) : -1;
        if (primlog >= 0 && bus_frame() == (u64)primlog) {
            fprintf(stderr, "prim tp=%d,%d abr=%d dep=%d dith=%d tw=%x,%x,%x,%x da=%d,%d-%d,%d off=%d,%d mask=%d%d :", tp_x,
                    tp_y, tp_abr, tp_depth, dither, tw_mx, tw_my, tw_ox, tw_oy, da_x1, da_y1, da_x2, da_y2, off_x, off_y,
                    mask_set, mask_check);
            for (int k = 0; k < fifo_need; k++) fprintf(stderr, " %08x", fifo[k]);
            fprintf(stderr, "\n");
        }
        if (op >= 0xe1 && op <= 0xe6) add_ticks(1);
        exec_cmd();
    }
}

u64 bus_frame(void);
void gpu_gp1(u32 v) {
    if (getenv("PSX_GPULOG") && ((v >> 24) >= 5 && (v >> 24) <= 8))
        fprintf(stderr, "gp1 field %llu %08x\n", (unsigned long long)bus_frame(), v);
    switch (v >> 24) {
    case 0x00:
        fifo_n = 0; xfer_mode = 0; polyline = 0; gq_n = 0;
        disp_off = 1; dmode = 0; disp_x = disp_y = 0;
        h1 = 0x200; h2 = 0xc00; v1 = 0x10; v2 = 0x100;
        tp_x = tp_y = tp_abr = tp_depth = dither = draw_display = tex_disable = 0;
        stat_lo = 0; allow_texdis = 0;
        tw_mx = tw_my = tw_ox = tw_oy = 0; da_x1 = da_y1 = da_x2 = da_y2 = 0; off_x = off_y = 0;
        mask_set = mask_check = 0;
        irq_flag = 0;
        break;
    case 0x01: fifo_n = 0; xfer_mode = 0; polyline = 0; gq_n = 0; break;
    case 0x02: irq_flag = 0; break;
    case 0x03: disp_off = v & 1; break;
    case 0x04: dma_dir = v & 3; break;
    case 0x05: disp_x = v & 0x3fe; disp_y = (v >> 10) & 0x1ff; break;
    case 0x06: h1 = v & 0xfff; h2 = (v >> 12) & 0xfff; break;
    case 0x07: v1 = v & 0x3ff; v2 = (v >> 10) & 0x3ff; break;
    case 0x08: dmode = v & 0xff; break;
    case 0x09: allow_texdis = v & 1; break;
    case 0x10: {
        switch (v & 7) {
        case 2: gpuread_latch = (tw_mx) | (tw_my << 5) | (tw_ox << 10) | (tw_oy << 15); break;
        case 3: gpuread_latch = da_x1 | (da_y1 << 10); break;
        case 4: gpuread_latch = da_x2 | (da_y2 << 10); break;
        case 5: gpuread_latch = (off_x & 0x7ff) | ((off_y & 0x7ff) << 11); break;
        case 7: gpuread_latch = 2; break;
        }
    } break;
    default: break;
    }
}

/* GPU DMA request line: GP1(04) direction 1 (FIFO), 2 (CPU->VRAM) or 3 (VRAM->CPU) */
int gpu_dma_request(void) { return dma_dir != 0; }

u32 gpu_read(void) {
    if (xfer_mode == 2) {
        u32 v = 0;
        for (int k = 0; k < 2; k++) {
            int x = (xf_x + xf_i % xf_w) & 1023, y = (xf_y + xf_i / xf_w) & 511;
            v |= (u32)vram[y][x] << (16 * k);
            xf_i++;
        }
        if (xf_i >= xf_n) xfer_mode = 0;
        return v;
    }
    return gpuread_latch;
}

extern u64 cycles;
u32 gpu_stat(void) {
    u32 s = 0;
    s |= stat_lo;
    s |= mask_set << 11 | mask_check << 12;
    s |= (tex_disable << 15);
    /* bit13 interlace field, bits 16-22 display mode */
    u32 m = dmode;
    s |= ((m >> 6) & 1) << 16;            /* hres2 */
    s |= (m & 3) << 17;                   /* hres1 */
    s |= ((m >> 2) & 1) << 19;            /* vres */
    s |= ((m >> 3) & 1) << 20;            /* video mode */
    s |= ((m >> 4) & 1) << 21;            /* color depth */
    s |= ((m >> 5) & 1) << 22;            /* interlace */
    s |= disp_off << 23;
    s |= irq_flag << 24;
    int idle = cycles >= gpu_busy_until && fifo_n == 0 && !polyline && xfer_mode == 0;
    int rdy_cmd = idle;
    int rdy_vram = xfer_mode == 2;
    int rdy_dma = gpu_fifo_room_at(cycles) <= cycles; /* FIFO has room */
    s |= (u32)rdy_cmd << 26;
    s |= (u32)rdy_vram << 27;
    s |= (u32)rdy_dma << 28;
    switch (dma_dir) {
    case 1: s |= (u32)rdy_dma << 25; break;
    case 2: s |= (u32)rdy_dma << 25; break;
    case 3: s |= (u32)rdy_vram << 25; break;
    }
    /* bit 13: interlace field (held at 1 while interlace is off); bit 31: displayed VRAM row parity */
    if ((m >> 5) & 1) s |= (u32)(gstat_field & 1) << 13;
    else s |= 1u << 13;
    int lsb;
    if ((m & 0x24) == 0x24)
        lsb = (disp_y + ((!crtc_in_vblank) & crtc_display_field)) & 1;
    else
        lsb = (disp_y + (crtc_in_vblank ? 0 : (crtc_line - v1))) & 1;
    s |= (u32)lsb << 31;
    return s;
}

/* The programmed display window only (GP1(05) start, GP1(06) X1..X2, GP1(07) Y1..Y2): the picture a TV
   fills its 4:3 screen with. Writes w*h RGB24 into out (at least 1024*512*3 bytes). */
void gpu_display_window(u8 *out, int *pw, int *ph) {
    static const int div_tab[4] = {10, 8, 5, 4};
    int div = (dmode & 0x40) ? 7 : div_tab[dmode & 3];
    int interl = (dmode >> 5) & 1, vres = (dmode >> 2) & 1, d24 = (dmode >> 4) & 1;
    int y_shift = interl && vres;
    int hstart = ((h1 < 3412 ? h1 : 3412) / div) * div, hend = ((h2 < 3412 ? h2 : 3412) / div) * div;
    int w = hend > hstart ? (hend - hstart) / div : 0;
    w = w == 1 ? 4 : (w + 2) & ~3;
    int vs = v1 < 263 ? v1 : 263, ve = v2 < 263 ? v2 : 263;
    int h = ve > vs ? (ve - vs) << y_shift : 0;
    if (w <= 0 || h <= 0) { w = 320; h = 240; }
    if (w > 1024) w = 1024;
    if (h > 512) h = 512;
    for (int y = 0; y < h; y++) {
        int vy = (disp_y + y) & 511;
        for (int x = 0; x < w; x++) {
            u8 r = 0, g = 0, b = 0;
            if (!disp_off) {
                if (d24) {
                    const u8 *src = (const u8 *)vram[vy];
                    int base = disp_x * 2 + x * 3;
                    r = src[base & 2047]; g = src[(base + 1) & 2047]; b = src[(base + 2) & 2047];
                } else {
                    u16 p = vram[vy][(disp_x + x) & 1023];
                    r = (p & 31) << 3; g = ((p >> 5) & 31) << 3; b = ((p >> 10) & 31) << 3;
                    r |= r >> 5; g |= g >> 5; b |= b >> 5;
                }
            }
            u8 *o = out + (y * w + x) * 3;
            o[0] = r; o[1] = g; o[2] = b;
        }
    }
    *pw = w;
    *ph = h;
}

int gpu_vblank_line(void) { return v2 > 263 ? 263 : v2; }
int gpu_interlaced(void) { return (dmode >> 5) & 1; }
int gpu_v1(void) { return v1; }

/* NTSC active picture: GPU ticks 488..3288 horizontally, lines 16..256 vertically (DuckStation's
   "no crop" window). Everything the CRTC scans out inside it is written, including the borders. */
#define ACT_H0 488
#define ACT_H1 3288
#define ACT_V0 16
#define ACT_V1 256

void gpu_display_info(int *x, int *y, int *w, int *h, int *depth24) {
    static const int div_tab[4] = {10, 8, 5, 4};
    int div = (dmode & 0x40) ? 7 : div_tab[dmode & 3];
    int hs = (dmode >> 5) & 1;
    *w = (ACT_H1 - ACT_H0) / div;
    *h = (ACT_V1 - ACT_V0) << hs;
    *x = disp_x;
    *y = disp_y;
    *depth24 = (dmode >> 4) & 1;
}

void gpu_dump_frame(FILE *f, int *pw, int *ph) {
    static const int div_tab[4] = {10, 8, 5, 4};
    int div = (dmode & 0x40) ? 7 : div_tab[dmode & 3];
    int interl = (dmode >> 5) & 1, vres = (dmode >> 2) & 1;
    int y_shift = interl && vres, h_shift = interl;
    int d24 = (dmode >> 4) & 1;
    int W = (ACT_H1 - ACT_H0) / div, H = (ACT_V1 - ACT_V0) << h_shift;
    *pw = W; *ph = H;

    int hstart = ((h1 < 3412 ? h1 : 3412) / div) * div, hend = ((h2 < 3412 ? h2 : 3412) / div) * div;
    int vstart = v1 < 263 ? v1 : 263, vend = v2 < 263 ? v2 : 263;
    int hpix = hend > hstart ? (hend - hstart) / div : 0;
    int vram_w = hpix == 1 ? 4 : (hpix + 2) & ~3;
    int org_left, vram_left = disp_x, skip;
    if (hstart >= ACT_H0) { org_left = (hstart - ACT_H0) / div; skip = 0; }
    else { skip = (ACT_H0 - hstart) / div; org_left = 0; vram_left = (disp_x + skip) % 1024; }
    vram_w -= vram_w < skip ? vram_w : skip;
    if (vram_w > W - org_left) vram_w = W - org_left;
    int org_top, vram_top = disp_y;
    if (vstart >= ACT_V0) org_top = (vstart - ACT_V0) << y_shift;
    else { org_top = 0; vram_top = (disp_y + ((ACT_V0 - vstart) << y_shift)) & 511; }
    int vlo = vstart > ACT_V0 ? vstart : ACT_V0, vhi = vend < ACT_V1 ? vend : ACT_V1;
    int vram_h = vhi > vlo ? (vhi - vlo) << h_shift : 0;

    fprintf(f, "P6\n%d %d\n255\n", W, H);
    u8 *row = malloc(W * 3);
    for (int y = 0; y < H; y++) {
        memset(row, 0, W * 3);
        int ry = y - org_top;
        if (!disp_off && ry >= 0 && ry < vram_h) {
            int vy = (vram_top + (ry >> (h_shift - y_shift))) & 511;
            for (int x = 0; x < vram_w; x++) {
                u8 r, g, b;
                if (d24) {
                    const u8 *src = (const u8 *)vram[vy];
                    int base = vram_left * 2 + x * 3;
                    r = src[base & 2047]; g = src[(base + 1) & 2047]; b = src[(base + 2) & 2047];
                } else {
                    u16 p = vram[vy][(vram_left + x) & 1023];
                    r = (p & 31) << 3; g = ((p >> 5) & 31) << 3; b = ((p >> 10) & 31) << 3;
                    r |= r >> 5; g |= g >> 5; b |= b >> 5;
                }
                u8 *o = row + (org_left + x) * 3;
                o[0] = r; o[1] = g; o[2] = b;
            }
        }
        fwrite(row, 1, W * 3, f);
    }
    free(row);
}
