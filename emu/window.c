/* Live SDL2 window, decoupled from the emulation.
   The emulator runs on its own thread and only publishes finished fields into a mutex-protected slot
   (and queues its audio). The window runs on the main thread at the display's own refresh, showing the
   most recent field at native size: one emulated pixel per physical screen pixel, no scaling. */
#define SDL_MAIN_HANDLED
#include <SDL.h>
#include "psx.h"

static SDL_Window *win;
static SDL_Renderer *ren;
static SDL_Texture *tex;
static SDL_AudioDeviceID adev;
static SDL_mutex *mtx;
static u8 *slot;
static int slot_w, slot_h;
static u64 slot_seq;
static u64 wall0;
static int on;
#define OUT_W 1280 /* 2x of the 640x480 4:3 picture, in physical pixels */
#define OUT_H 960
volatile int win_quit;
static volatile int emu_done;

int win_open(void) {
    SDL_SetMainReady();
    if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_AUDIO) != 0) { fprintf(stderr, "SDL: %s\n", SDL_GetError()); return 0; }
    SDL_SetHint(SDL_HINT_RENDER_SCALE_QUALITY, "0");
    win = SDL_CreateWindow("PS1 emulator - DTL-H1001 BIOS", SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED, 350, 240,
                           SDL_WINDOW_SHOWN | SDL_WINDOW_ALLOW_HIGHDPI);
    ren = SDL_CreateRenderer(win, -1, SDL_RENDERER_ACCELERATED | SDL_RENDERER_PRESENTVSYNC);
    SDL_AudioSpec want = {0}, have;
    want.freq = 44100;
    want.format = AUDIO_S16SYS;
    want.channels = 2;
    want.samples = 1024;
    adev = SDL_OpenAudioDevice(NULL, 0, &want, &have, 0);
    SDL_PauseAudioDevice(adev, 0);
    mtx = SDL_CreateMutex();
    slot = malloc(1024 * 512 * 3);
    SDL_RaiseWindow(win);
    on = 1;
    return 1;
}

/* ---- called from the emulation thread ---- */

void win_audio(const s16 *lr, int frames) {
    if (on && adev) SDL_QueueAudio(adev, lr, (Uint32)frames * 4);
}

/* publish a finished field, then keep the emulation on real time against its own clock */
void win_frame(const u8 *rgb, int w, int h, u64 emu_cycles) {
    if (!on) return;
    SDL_LockMutex(mtx);
    memcpy(slot, rgb, (size_t)w * h * 3);
    slot_w = w;
    slot_h = h;
    slot_seq++;
    SDL_UnlockMutex(mtx);
    if (!wall0) wall0 = SDL_GetPerformanceCounter() - (u64)((double)emu_cycles / CPU_HZ * SDL_GetPerformanceFrequency());
    double emu_s = (double)emu_cycles / CPU_HZ;
    for (;;) {
        double wall_s = (double)(SDL_GetPerformanceCounter() - wall0) / SDL_GetPerformanceFrequency();
        if (wall_s >= emu_s || win_quit) break;
        double d = emu_s - wall_s;
        SDL_Delay(d > 0.002 ? (Uint32)(d * 1000) - 1 : 0);
    }
}

/* ---- main thread ---- */

typedef int (*emu_fn)(void *);

static int emu_thread(void *arg) {
    int r = ((emu_fn)arg)(NULL);
    emu_done = 1;
    return r;
}

/* run the emulation on its own thread; this thread services the window until either side ends */
int win_run(emu_fn emu) {
    SDL_Thread *t = SDL_CreateThread(emu_thread, "emulation", (void *)emu);
    u8 *local = malloc(1024 * 512 * 3);
    u64 shown = 0;
    int cw = 0, ch = 0, kx = 1, ky = 1;
    SDL_Texture *pre = NULL;
    (void)kx; (void)ky;
    while (!emu_done) {
        SDL_Event e;
        while (SDL_PollEvent(&e))
            if (e.type == SDL_QUIT || (e.type == SDL_KEYDOWN && e.key.keysym.sym == SDLK_ESCAPE)) win_quit = 1;
        int w = 0, h = 0, fresh = 0;
        SDL_LockMutex(mtx);
        if (slot_seq != shown) {
            w = slot_w; h = slot_h;
            memcpy(local, slot, (size_t)w * h * 3);
            shown = slot_seq;
            fresh = 1;
        }
        SDL_UnlockMutex(mtx);
        if (fresh) {
            if (w != cw || h != ch) {
                /* every mode's full NTSC active picture is 4:3; shown at 2x = 1280x960 physical pixels */
                if (!cw) {
                    int pw, ph, lw, lh;
                    SDL_GetWindowSize(win, &lw, &lh);
                    SDL_GetRendererOutputSize(ren, &pw, &ph);
                    double scale = lw ? (double)pw / lw : 1.0;
                    SDL_SetWindowSize(win, (int)(OUT_W / scale + 0.5), (int)(OUT_H / scale + 0.5));
                    SDL_SetWindowPosition(win, SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED);
                }
                if (tex) SDL_DestroyTexture(tex);
                if (pre) SDL_DestroyTexture(pre);
                tex = SDL_CreateTexture(ren, SDL_PIXELFORMAT_RGB24, SDL_TEXTUREACCESS_STREAMING, w, h);
                SDL_SetTextureScaleMode(tex, SDL_ScaleModeNearest);
                /* sharp bilinear: integer nearest-neighbour prescale, then one linear resample to 4:3 */
                kx = (OUT_W + w - 1) / w;
                ky = OUT_H / h;
                pre = SDL_CreateTexture(ren, SDL_PIXELFORMAT_RGB888, SDL_TEXTUREACCESS_TARGET, w * kx, h * ky);
                SDL_SetTextureScaleMode(pre, SDL_ScaleModeLinear);
                cw = w; ch = h;
            }
            SDL_UpdateTexture(tex, NULL, local, w * 3);
            SDL_SetRenderTarget(ren, pre);
            SDL_RenderCopy(ren, tex, NULL, NULL);
            SDL_SetRenderTarget(ren, NULL);
        }
        SDL_SetRenderDrawColor(ren, 0, 0, 0, 255);
        SDL_RenderClear(ren);
        if (pre) {
            int pw, ph;
            SDL_GetRendererOutputSize(ren, &pw, &ph);
            SDL_Rect dst = {(pw - OUT_W) / 2, (ph - OUT_H) / 2, OUT_W, OUT_H};
            SDL_RenderCopy(ren, pre, NULL, &dst);
        }
        SDL_RenderPresent(ren); /* paced by the display, not by the emulation */
    }
    int r;
    SDL_WaitThread(t, &r);
    while (adev && !win_quit && SDL_GetQueuedAudioSize(adev) > 0) SDL_Delay(10);
    SDL_Quit();
    free(local);
    return r;
}
