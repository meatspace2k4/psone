#!/bin/bash
# usage: lab/smoke.sh <test.py> <port>   start one niced headless emulator with the debug server, run the test
# against it, stop the emulator; prints "<test> rc=<code>"
cd "$(dirname "$0")/.." || exit 1
S=/private/tmp/claude-501/s/591495283247/scratchpad
mkdir -p "$S/smoke"
PSX_NORENDER=1 PSX_DEBUG_PORT="$2" nice -n 15 ./psx "../BIOS/Sony PlayStation DTL-H1001 BIOS v2.0 (1995-05-07)(Sony)(US).bin" \
    "$S/disc/crash_pvd.bin" "$S/smoke" 100000 2>"$S/smoke/err.txt" &
emu=$!
timeout 600 python3 "$1" "$2"
rc=$?
kill "$emu" 2>/dev/null
wait "$emu" 2>/dev/null
rm -f "$S/smoke/audio.pcm"
echo "$(basename "$1") rc=$rc"
