#pragma once
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int8_t s8;
typedef int16_t s16;
typedef int32_t s32;
typedef int64_t s64;

#define RAM_SIZE (8u * 1024 * 1024) /* DTL-H1001 development unit */
#define BIOS_SIZE (512u * 1024)

#define CPU_HZ 33868800ull
#define CYCLES_PER_SAMPLE 768
/* NTSC: 263 lines x 3413 GPU clocks; GPU clock 53.693175 MHz vs CPU 33.8688 MHz */
#define GPU_CLOCKS_PER_LINE 3413
#define GPU_FROM_CPU(c) ((c) * 2147727ull / 1354752ull)
#define LINES_PER_FIELD 263

extern u8 *ram, *bios;
extern u8 scratch[1024];
extern u64 cycles;

/* bus */
u32 bus_read(u32 addr, int size);
void bus_write(u32 addr, u32 val, int size);
void irq_raise(int n);
u64 bus_frame(void);
void bus_tick(void);

/* cpu */
void cpu_reset(void);
u32 cpu_step(void); /* returns CPU cycles used */
extern u32 bus_wait;
int bus_cost(u32 addr, int size);
int gte_cycles(u32 instr);
extern u32 cpu_pc;
extern u32 cpu_regs[32];
extern int trace_pc_hits;

/* gte */
u32 gte_read(int reg);
void gte_write(int reg, u32 v);
void gte_command(u32 instr);

/* gpu */
void gpu_reset(void);
void gpu_gp0(u32 v);
void gpu_gp1(u32 v);
u32 gpu_read(void);
u32 gpu_stat(void);
void gpu_dump_frame(FILE *f, int *w, int *h);
void gpu_display_info(int *x, int *y, int *w, int *h, int *depth24);
extern u16 vram[512][1024];
extern u64 gpu_busy_until;
extern u32 gpu_last_ticks;
extern u64 gpu_clock;               /* arrival time of GP0 words pushed by DMA (0: the CPU's clock) */
u64 gpu_fifo_room_at(u64 t);        /* earliest time >= t the GP0 FIFO accepts a word */
int gpu_vblank_line(void);
int gpu_interlaced(void);
int gpu_v1(void);
/* CRTC state maintained by the scheduler in bus.c */
extern int crtc_field, crtc_display_field, crtc_in_vblank, crtc_line, gstat_field;

/* spu */
void spu_reset(void);
u16 spu_read(u32 off);
void spu_write(u32 off, u16 v);
void spu_dma_write(u32 v);
u32 spu_dma_read(void);
void spu_sample(s16 *l, s16 *r);

/* cdrom */
void cd_open(const char *path);
u8 cd_read(u32 reg);
void cd_write(u32 reg, u8 v);
void cd_tick(u32 c);
u32 cd_dma_read(void);
