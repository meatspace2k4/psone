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

## 2. ReadN/ReadS always re-seeked to the last Setloc (cdrom.c)
- Not triggered by this disc's boot path (it always sends Setloc, Setmode, ReadN), found while reading
  DuckStation CDROM::BeginReading.
- Hardware: ReadN/ReadS seek only when a Setloc is pending (not yet consumed by a seek or read); otherwise
  they read on from the current position, and a ReadN while already reading is ignored.
- Fix: cdrom.c `setloc_pending`, set by Setloc (02), cleared by SeekL/SeekP (15/16) and by the read that
  consumes it; ReadN/ReadS (06/1B) pick target = pending ? setloc : current LBA.
