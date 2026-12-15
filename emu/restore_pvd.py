#!/usr/bin/env python3
"""Restore the retail Primary Volume Descriptor timestamps of Crash Bandicoot (USA, SCUS-94900)
from the redump.org record (disc 2250), rewriting sector 16's EDC/ECC.
usage: restore_pvd.py <in.bin> <out.bin>

redump PVD (hex of the 17-byte ISO 9660 date fields):
  Creation      31 39 39 36 30 32 32 39 31 39 30 32 30 31 30 30 ED   1996-02-29 19:02:01.00 -04:45
  Modification  30*16 00
  Expiration    30*16 00
  Effective     30*16 00
"""
import shutil
import sys

import numpy as np

import cdsector

SECTOR = 2352
PVD_LBA = 16
DATA = 24  # Mode 2 Form 1 user data offset
FIELDS = {
    813: bytes.fromhex('31393936303232393139303230313030ED'),
    830: b'0' * 16 + b'\x00',
    847: b'0' * 16 + b'\x00',
    864: b'0' * 16 + b'\x00',
}


def main():
    src, dst = sys.argv[1], sys.argv[2]
    shutil.copyfile(src, dst)
    with open(dst, 'r+b') as f:
        f.seek(PVD_LBA * SECTOR)
        sec = bytearray(f.read(SECTOR))
        if sec[DATA:DATA + 6] != b'\x01CD001':
            raise SystemExit('sector 16 is not a PVD')
        for off, val in FIELDS.items():
            print(f'PVD+{off}: {bytes(sec[DATA + off:DATA + off + 17])!r} -> {val!r}')
            sec[DATA + off:DATA + off + 17] = val
        arr = np.frombuffer(bytes(sec), dtype=np.uint8).reshape(1, SECTOR).copy()
        cdsector.encode_form1(arr)
        f.seek(PVD_LBA * SECTOR)
        f.write(arr.tobytes())


if __name__ == '__main__':
    main()
