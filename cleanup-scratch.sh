#!/bin/sh
# Frees space taken by this project's scratch output. Run it in Terminal:  sh ~/Developer/psone/cleanup-scratch.sh
# Keeps: the memory agent's dumps cm/r3 cm/r4b cm/r5c cm/r6_4700 cm/r6_4710 cm/r6_4720, the final capture run
# (final5), the repaired disc images (disc/crash_repaired.bin, disc/crash_pvd.bin) and the working ImHex build (imhex/build2).
S=/private/tmp/claude-501/s/591495283247/scratchpad
echo "before:"; df -h /private/tmp | tail -1
cd "$S" || exit 1
for d in cm/r1 cm/r5 cm/r7_* run1 final t1 final2 final3 final4 t2 t3 lab* it_* bench_* dbg* ctl* con live watch1; do
  [ -e "$d" ] && rm -rf "$d"
done
for d in cm/r6_*; do
  case "$d" in cm/r6_4700|cm/r6_4710|cm/r6_4720) ;; *) [ -e "$d" ] && rm -rf "$d";; esac
done
rm -f disc/crash.bin
rm -rf /Users/johusha/Developer/psone/imhex/build /Users/johusha/Developer/psone/imhex/build-xc
echo "after:"; df -h /private/tmp | tail -1
