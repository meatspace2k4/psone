#!/bin/bash
# usage: lab/execfield.sh <outdir> [fields]   prints the field of the kernel's "Execute !" (env passes through)
cd "$(dirname "$0")/.." || exit 1
mkdir -p "$1"
PSX_NORENDER=1 nice -n 15 "${PSX_BIN:-./psx}" "../BIOS/Sony PlayStation DTL-H1001 BIOS v2.0 (1995-05-07)(Sony)(US).bin" \
    /private/tmp/claude-501/s/591495283247/scratchpad/disc/crash_pvd.bin "$1" "${2:-1300}" 2>/dev/null
rm -f "$1/audio.pcm" "$1/ram.bin"
python3 -I -c "
import sys
s = ''
for l in open(sys.argv[1] + '/tty.txt'):
    f, _, c = l.split()
    s += chr(int(c))
    if s.endswith('Execute !'):
        print('Execute at field', f); break
else:
    print('no Execute')
" "$1"
awk '$2=="8003f080"{print "8003f080 at", $1; exit}' "$1/ticks.txt"
awk '$2=="8003f34c"{print "8003f34c at", $1; exit}' "$1/ticks.txt"
