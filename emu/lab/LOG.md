# Lab log

Runs: `lab/run.sh <outdir> <fields>` (headless, fail-fast; `PSX_BIN` picks the binary) or
`python3 tests/integration.py --fields N`. Disassembly of a `PSX_DUMPRAM` dump: `python3 -B lab/mdis.py ram.bin <addr> <n>`.

## 1. "Stall" at 0x8003e664-0x8003e6b4 from field ~1800: not a failure
- Signature: progress PCs land in 0x8003e660-0x8003e6c0 for thousands of fields; PSX_PROF 1700-1760 shows
  ~760k hits per instruction there.
- Cause: it is the game's VSync wait (0x8003e638: spin until the vblank counter at 0x800549f0 reaches a0,
  with a timeout of a1<<15 iterations). PSX_TRACE=8003e638 shows it called twice per field with a0 advancing
  by one per field, i.e. the game runs one frame per field and idles in the wait.
- Rendered run (8000 fields): ND logo ~2130-3100, Crash Bandicoot title menu from ~3150, animated.
  PC-window stall checks false-positive here; the picture-hash check (integration.py live_screen) is the
  correct signal.

## 3. Hardware reference suite (JaCzekanski/ps1-tests build-158)
- Tooling: `PSX_EXE=<exe>` sideload (cpu.c `sideload_exe`, hooked at the shell entry 0x80030000 like
  DuckStation fast boot), `PSX_VRAMDUMP=<path>` (gpu.c, raw VRAM at exit), `lab/ps1tests.py [filter]`
  compares tty with psx.log and VRAM with vram.png (diff.png/got.png per test).
  Binaries in scratchpad/dl/ps1tests, sources fetched as needed to scratchpad/dl/ps1src.
- Baseline (before fixes): GTE test-all 1150/1150 and gte-fuzz pass; GPU clipping/quad/rectangles/
  texture-overflow/mask-bit pass. Failing: triangle (26k px, 1-LSB Gouraud), uv-interpolation (23k px, UV
  rounding), lines (1314 px), vram-to-vram-overlap (3335 px), gp0-e1 (5 cases), texture-flip, clut-cache.
- gpu.c fixes, each now exact against the console capture:
  - Triangles: barycentric per-pixel evaluation replaced by the hardware DDA (Mednafen/DuckStation):
    vertex sort, 32.32 edge walk, 12.12 attribute steps from the top-left vertex with half-unit bias.
    triangle.exe and uv-interpolation.exe exact. (UV rounding was truncating: textures sampled half a
    texel off along every polygon.)
  - Lines: hardware line walk (32.32 fixed point, rounding away from zero, always left to right, .12
    colour steps). Polylines: shaded polylines needed 4 words per segment, not 5 (every shaded polyline
    was mis-parsed and swallowed following commands); terminator accepted after the first vertex.
    lines.exe: 1314 -> 64 px, the rest is the test's uninitialised 4th vertex colour.
  - Dithering follows DuckStation FillDrawCommand: polygons dither when shaded or texture-blended,
    lines always follow the bit, rectangles never.
  - VRAM->VRAM copy runs right to left within a row when the destination overlaps the source to the right.
  - GPUSTAT bits 0-10 report the raw E1h bits (texture depth 3 stays 3); texture disable needs GP1(09).
- Not fixed, logged: texture-flip (x-flipped rectangles are one texel off on console: first texel is
  U0+1; DuckStation doesn't model it either), clut-cache (no CLUT cache model), transparency.exe differs
  only outside the test area (console VRAM power-on contents). CPU tests that provoke faults stop under
  FAILFAST by design. MDEC is unimplemented (MDEC log tests differ; Crash does not use MDEC).
- Timing gaps (bus.c / GPU cost model): GP0 writes have no FIFO back-pressure, so a CPU stream of draw
  commands costs nothing (bandwidth.exe: fills/rects 15000 MB/s vs 80-800 on console); DMA chopping
  per-block overhead; self-referencing GPU linked lists terminate (console: never finishes); OTC channel
  6 ignores sync mode and has fixed CHCR bits. See lab/bus.c.patch.

## 4. Attract-mode visuals (fields ~2300, ~5400, ~5990)
- ND logo black box at ~2300: frame-by-frame it is the letter-by-letter reveal (box shrinks as letters
  appear, final logo complete), not a fill/mask bug.
- Cyan regions at 5399/5401 (PSX_PRIMLOG): the primitives are opcode 34h (Gouraud textured, opaque) with
  vertex colours 00FFFFh (R=0,G=B=255) from the game, modulating a 4-bit texture: bright cyan is what
  those vertex colours produce; transparency.exe and the GTE suites pass. The UV rounding fix (section 3)
  shifts texel sampling on all such polygons.

## Regression status after sections 2-4
- `tests/integration.py --fields 8000`: PASS (norender, 2.6x real time) and `--render`: PASS (2.1x).
  Boot: 8003f080 at field 191, 8003f34c at 689, "Execute !" present. Rendered run reaches the title
  menu (~3150) and the attract intro cutscene and its LOADING screen (~7600), no FAILFAST.

## 5. Timing gaps (bus.c now owned by the lab; control_step untouched)
Measured with `lab/ps1tests.py` (console figures from the suite's psx.log) and `lab/execfield.sh <dir>`
(field of "Execute !" plus the 8003f080 / 8003f34c checkpoints).
- GP0 FIFO back-pressure (gpu.c `gq[]`, `gpu_fifo_room_at`; bus.c GP0 write): each command's words stay in a
  16-word FIFO until the GPU starts it; a CPU write to a full FIFO stalls until a queued command starts.
  GPUSTAT bit 28 = FIFO has room. gpu/bandwidth (ms, console / before / after): FillScreen 77.9 / 4.7 /
  93.4; Rectangle 481 / 4.9 / 453; semi 725 / 5.0 / 694; quad 489 / 5.1 / 465; quad semi 738 / 5.2 / 702;
  1/4 off 371 / 5.1 / 350; 1/2 off 252 / 5.1 / 237; vramToVram 1213 / 2.1 / 1298. Still off: textured
  quad 2530 / 3.2 / 918 (15-bit texture-cache misses are not costed), textured rect semi 960 / 4.1 / 1371.
- Request-mode (sync 1) DMA is asynchronous (bus.c `dq[]`, `dma_unit`, `dma_service` from bus_tick): CPU
  halted only while a block moves (bs + bs/16 cycles), then a device gap: GPU write 10, GPU read 18, SPU
  64/word (DuckStation's 32 cycles per halfword FIFO drain). dma/chopping SyncMode 1 rows: 22819 -> 22573
  (bs 1), 12508 -> 12309 (2), 4790 -> 4653 (8), 2998 -> 2837 (32), 2642 -> 2501 (63): all within 6%,
  was 2229 flat. vramToCpu 999 -> 993 ms, cpuToVram 772 ms (was 485).
- Manual-mode chopping: words + words/16 + chunks * (cpu window + 6). All 64 SyncMode 0 rows within 2%
  except 1-word/2-clk (20595 vs 18606) and 2-word/1-clk (10520 vs 9389).
- DREQ: a channel starts when enabled and its device requests (GPU: GP1(04) direction set; SPU: SPUCNT
  DMA mode) or bit 28 is set (DuckStation CanTransferChannel). spu/memory-transfer's sync-0 transfers have
  no bit 28 and never ran before; now all pass, and the mode-1 timing test (CPU runs between blocks) passes.
- Linked lists: still walked when started (CPU held 8 + node cost per node, done when the GPU starts the
  last command). A list that does not reach the end marker within 0x40000 nodes never completes: CHCR
  stays busy, no IRQ, and the CPU loses 3/8 of its time until CHCR is cleared. dma/chain-looping:
  finished = false, irq = false; work 13016 -> 20648 (ratio 1.59; console 16040 -> 25632, 1.60).
  An asynchronous lazily walked list was tried and rejected: the BIOS shell rebuilds packets while its
  list drains, the walk read half-rebuilt links, a list never ended and libgpu printed "GPU timeout".
- Memory: expansion 3 (1FA00000-1FBFFFFF) mapped as open bus with MEMCTRL[3] timing (access-time read
  it and fault-failed). RAM reads 1+4 cycles (access-time: 5.21/5.3/5.14 on console, 7.1/7.1/7.5 before,
  5.1/5.1/5.5 now) plus a CPU write queue in cpu.c (drain 5 cycles per store, a bus load waits for the
  drain). SWL/SWR no longer charge their emulator-side merge read as a bus read.

### Regression the coordinator flagged: "Execute !" at 1174 (was 933)
- Bisected with temporary toggles: the asynchronous, lazily walked linked list (first version, with a
  13-cycle CPU gap per node) moved the PlayStation-logo step 8003f34c from 689 to 930 and "Execute !"
  to 1174; with lists walked synchronously the boot was back at 933. RAM read cost alone moved it to 897
  (faster). Not hardware-correct: the console boots in the old time.
- Fix: lists walked at start again (above). Boot now: 8003f080 at 195 (was 191), 8003f34c at 682 (689),
  "Execute !" at 926 (933).

## 2. ReadN/ReadS always re-seeked to the last Setloc (cdrom.c)
- Not triggered by this disc's boot path (it always sends Setloc, Setmode, ReadN), found while reading
  DuckStation CDROM::BeginReading.
- Hardware: ReadN/ReadS seek only when a Setloc is pending (not yet consumed by a seek or read); otherwise
  they read on from the current position, and a ReadN while already reading is ignored.
- Fix: cdrom.c `setloc_pending`, set by Setloc (02), cleared by SeekL/SeekP (15/16) and by the read that
  consumes it; ReadN/ReadS (06/1B) pick target = pending ? setloc : current LBA.
