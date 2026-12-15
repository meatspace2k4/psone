/* Boot console: the text the BIOS prints (kernel putchar) shown on screen while the display is black,
   in Sony's kernel ROM font. Each character is converted to its full-width Shift-JIS code (CP932) and
   its glyph found by running the BIOS's own Krom2RawAdd (B0h:51h, ROM 0xbfc16070) on the emulated CPU.
   Glyphs are 16x15, 1 bit per pixel, MSB first; the page is 640x480: 40 columns x 32 rows. */
#include "psx.h"

#define COLS 40
#define ROWS 32
static u16 page[ROWS][COLS];
static int cx, cy;
static u32 glyph_addr[0x80]; /* per ASCII char, ROM address from Krom2RawAdd (0 = not yet looked up) */
u32 cpu_call(u32 addr, u32 a0);

static const u16 sjis[0x5f] = {
    0x8140, 0x8149, 0x8168, 0x8194, 0x8190, 0x8193, 0x8195, 0x8166, 0x8169, 0x816a, 0x8196, 0x817b, 0x8143, 0x817c,
    0x8144, 0x815e, 0x824f, 0x8250, 0x8251, 0x8252, 0x8253, 0x8254, 0x8255, 0x8256, 0x8257, 0x8258, 0x8146, 0x8147,
    0x8183, 0x8181, 0x8184, 0x8148, 0x8197, 0x8260, 0x8261, 0x8262, 0x8263, 0x8264, 0x8265, 0x8266, 0x8267, 0x8268,
    0x8269, 0x826a, 0x826b, 0x826c, 0x826d, 0x826e, 0x826f, 0x8270, 0x8271, 0x8272, 0x8273, 0x8274, 0x8275, 0x8276,
    0x8277, 0x8278, 0x8279, 0x816d, 0x818f, 0x816e, 0x814f, 0x8151, 0x814d, 0x8281, 0x8282, 0x8283, 0x8284, 0x8285,
    0x8286, 0x8287, 0x8288, 0x8289, 0x828a, 0x828b, 0x828c, 0x828d, 0x828e, 0x828f, 0x8290, 0x8291, 0x8292, 0x8293,
    0x8294, 0x8295, 0x8296, 0x8297, 0x8298, 0x8299, 0x829a, 0x816f, 0x8162, 0x8170, 0x8160};
/* CP932 has no full-width " and ' in this row; Sony text uses the curly forms 8168/8166 */

static void newline(void) {
    cx = 0;
    if (++cy >= ROWS) {
        memmove(page[0], page[1], sizeof page[0] * (ROWS - 1));
        memset(page[ROWS - 1], 0, sizeof page[0]);
        cy = ROWS - 1;
    }
}

void con_putc(u8 c) {
    if (c == '\n') { newline(); return; }
    if (c == '\r') { cx = 0; return; }
    if (c == '\t') { do { con_putc(' '); } while (cx % 8); return; }
    if (c < 0x20 || c > 0x7e) return;
    if (cx >= COLS) newline();
    page[cy][cx++] = c;
}

/* the kernel runs Krom2RawAdd from its RAM copy at 0x6570 (ROM 0x16070 is the source image);
   only call it once the kernel has actually been copied there */
static int kernel_ready(void) { return memcmp(ram + 0x6570, bios + 0x16070, 64) == 0; }

static const u8 *glyph(u8 c) {
    if (!glyph_addr[c]) {
        if (!kernel_ready()) return NULL;
        u32 a = cpu_call(0x80006570, sjis[c - 0x20]);
        glyph_addr[c] = (a >= 0xbfc00000 && a < 0xbfc80000) ? a : 1;
    }
    if (glyph_addr[c] < 0xbfc00000) return NULL;
    return bios + (glyph_addr[c] - 0xbfc00000);
}

/* draw the page into a 640x480 RGB24 buffer (white on black) */
void con_draw(u8 *out) {
    memset(out, 0, 640 * 480 * 3);
    for (int r = 0; r < ROWS; r++)
        for (int c = 0; c < COLS; c++) {
            u8 ch = (u8)page[r][c];
            if (!ch || ch == ' ') continue;
            const u8 *g = glyph(ch);
            if (!g) continue;
            for (int y = 0; y < 15; y++) {
                u16 bits = (u16)(g[y * 2] << 8 | g[y * 2 + 1]);
                for (int x = 0; x < 16; x++)
                    if (bits & (0x8000 >> x)) {
                        u8 *o = out + ((r * 15 + y) * 640 + c * 16 + x) * 3;
                        o[0] = o[1] = o[2] = 0xff;
                    }
            }
        }
}
