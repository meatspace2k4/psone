#!/bin/bash
# usage: lab/run.sh <outdir> <fields>   (PSX_* env passes through)
# stderr of the emulator streams to stdout prefixed, so a Monitor can grep it; final line is EXIT <code>
cd "$(dirname "$0")/.." || exit 1
mkdir -p "$1"
S=/private/tmp/claude-501/s/591495283247/scratchpad
start=$(date +%s)
PSX_NORENDER=1 PSX_FAILFAST=1 nice -n 15 "${PSX_BIN:-./psx}" "../BIOS/Sony PlayStation DTL-H1001 BIOS v2.0 (1995-05-07)(Sony)(US).bin" \
    $S/disc/crash_pvd.bin "$1" "$2" 2>&1 | tee "$1/stderr.txt"
rc=${PIPESTATUS[0]}
echo "EXIT $rc after $(( $(date +%s) - start ))s"
