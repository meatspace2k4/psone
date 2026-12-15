#!/usr/bin/env python3
"""Undo the ripper's changes to a PS1 Mode2 .bin, per psx-spx "CDROM ISO Volume Descriptors" /
"CDROM XA Subheader":
  - sector 4: restore the NTSC-US licence string (rest of the sector zero-filled)
  - subheaders: data sectors 00,00,08,00; volume descriptors EOR; last sector of each path table,
    directory and file EOR|EOF; system-area sectors 12..15 Form2
  - remove an added root-directory file (default README.TXT;1) and zero its sectors
  - drop trailing mode-0 padding frames
  - re-encode EDC/ECC of every sector
usage: repair_disc.py <in.bin> <out.bin> [--remove NAME ...]"""
import struct
import sys

import numpy as np

import cdsector

LICENSE_US = b'          Licensed  by          ' + b'Sony Computer Entertainment Amer' + b'  ica '
SM_EOR, SM_DATA, SM_FORM2, SM_EOF = 0x01, 0x08, 0x20, 0x80


def data(img, lba, n=2048):
    return img[lba, 0x18:0x18 + n]


def dir_records(img, lba, size):
    out = []
    for s in range((size + 2047) // 2048):
        d = data(img, lba + s).tobytes()
        i = 0
        while i < 2048 and d[i]:
            L = d[i]
            ext, ln = struct.unpack_from('<I', d, i + 2)[0], struct.unpack_from('<I', d, i + 10)[0]
            flags, nl = d[i + 25], d[i + 32]
            out.append(dict(sector=lba + s, off=i, len=L, lba=ext, size=ln, dir=bool(flags & 2),
                            name=d[i + 33:i + 33 + nl]))
            i += L
    return out


def main():
    args = sys.argv[1:]
    remove = [b'README.TXT;1']
    if '--remove' in args:
        k = args.index('--remove')
        remove = [a.encode() for a in args[k + 1:]]
        args = args[:k]
    src, dst = args
    img = np.fromfile(src, dtype=np.uint8).reshape(-1, 2352).copy()
    orig = img.copy()
    while img[-1, 0x0F] == 0 and not img[-1, 0x10:].any():
        img = img[:-1]
        orig = orig[:-1]
    n = len(img)
    assert (img[:, 0x0F] == 2).all(), 'expected an all-Mode2 track'

    pvd = data(img, 16).tobytes()
    assert pvd[1:6] == b'CD001' and pvd[0] == 1
    sub = np.zeros((n, 4), dtype=np.uint8)
    sub[:, 2] = SM_DATA
    sub[12:16, 2] = SM_FORM2
    # volume descriptors: EOR on all, EOR|EOF on the terminator
    vd = 16
    while True:
        t = data(img, vd)[0]
        sub[vd, 2] = SM_DATA | SM_EOR | (SM_EOF if t == 0xFF else 0)
        if t == 0xFF:
            break
        vd += 1
    # path tables
    pt_size = struct.unpack_from('<I', pvd, 0x84)[0]
    pt_secs = (pt_size + 2047) // 2048
    for off, fmt in ((0x8C, '<I'), (0x90, '<I'), (0x94, '>I'), (0x98, '>I')):
        lba = struct.unpack_from(fmt, pvd, off)[0]
        if lba:
            sub[lba + pt_secs - 1, 2] |= SM_EOR | SM_EOF
    # directories and files
    rlba, rsize = struct.unpack_from('<I', pvd, 0x9C + 2)[0], struct.unpack_from('<I', pvd, 0x9C + 10)[0]
    removed = []
    todo = [(rlba, rsize)]
    seen = set()
    while todo:
        lba, size = todo.pop()
        if lba in seen:
            continue
        seen.add(lba)
        sub[lba + (size + 2047) // 2048 - 1, 2] |= SM_EOR | SM_EOF
        for r in dir_records(img, lba, size):
            if r['name'] in (b'\x00', b'\x01'):
                continue
            if r['dir']:
                todo.append((r['lba'], r['size']))
            elif r['name'] in remove:
                removed.append(r)
            elif r['size']:
                sub[r['lba'] + (r['size'] + 2047) // 2048 - 1, 2] |= SM_EOR | SM_EOF
    # remove added files: drop the directory record, zero the file's sectors
    for r in sorted(removed, key=lambda r: -r['off']):
        blk = data(img, r['sector'])
        rest = blk[r['off'] + r['len']:].copy()
        blk[r['off']:r['off'] + len(rest)] = rest
        blk[2048 - r['len']:] = 0
        for s in range(r['lba'], r['lba'] + (r['size'] + 2047) // 2048):
            img[s, 0x18:0x818] = 0
        print('removed', r['name'].decode(), 'lba', r['lba'], 'size', r['size'])
    # licence sector
    img[4, 0x18:0x818] = 0
    img[4, 0x18:0x18 + len(LICENSE_US)] = np.frombuffer(LICENSE_US, dtype=np.uint8)

    img[:, 0x10:0x14] = sub
    f2 = np.zeros(n, dtype=bool)
    f2[12:16] = True
    for lo in range(0, n, 8192):
        hi = min(n, lo + 8192)
        blk = img[lo:hi]
        m1 = ~f2[lo:hi]
        if m1.any():
            s1 = blk[m1]
            cdsector.encode_form1(s1)
            blk[m1] = s1
        if (~m1).any():
            s2 = blk[~m1]
            s2[:, 0x18:0x92C] = 0  # system-area sectors 12..15 are zero-filled Form2
            cdsector.encode_form2(s2)
            blk[~m1] = s2
    img.tofile(dst)
    changed = np.nonzero((img != orig).any(axis=1))[0]
    data_changed = np.nonzero((img[:, 0x18:0x818] != orig[:, 0x18:0x818]).any(axis=1))[0]
    print(f'{n} sectors written to {dst}')
    print(f'sectors with any byte changed: {len(changed)}; with user-data changed: {data_changed.tolist()}')


if __name__ == '__main__':
    main()
