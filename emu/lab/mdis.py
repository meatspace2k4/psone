#!/usr/bin/env python3
"""dis.py ram.bin <hexaddr> <count>: disassemble RAM dump (KSEG0 addresses) with capstone"""
import sys
from capstone import Cs, CS_ARCH_MIPS, CS_MODE_MIPS32, CS_MODE_LITTLE_ENDIAN

d = open(sys.argv[1], 'rb').read()
a = int(sys.argv[2], 16)
n = int(sys.argv[3])
md = Cs(CS_ARCH_MIPS, CS_MODE_MIPS32 | CS_MODE_LITTLE_ENDIAN)
off = a & 0x1fffff
for ins in md.disasm(d[off:off + 4 * n], a):
    print('%08x  %s %s' % (ins.address, ins.mnemonic, ins.op_str))
