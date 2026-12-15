#!/usr/bin/env python3
"""Extract a CD CHD (v5) to a raw 2352-byte/sector .bin (first track layout, subcode dropped).
Supports cdlz (LZMA + deflate) and cdzl (deflate) hunks, uncompressed and self-referencing hunks.
usage: chd2bin.py <in.chd> <out.bin>"""
import lzma
import struct
import sys
import zlib

import numpy as np

import cdsector

SYNC = np.array([0] + [0xff] * 10 + [0], dtype=np.uint8)
CD_FRAME = 2448
CD_DATA = 2352
CD_SUB = 96


class Bits:
    def __init__(self, data):
        self.d = data
        self.pos = 0

    def read(self, n):
        v = 0
        for _ in range(n):
            byte = self.d[self.pos >> 3] if (self.pos >> 3) < len(self.d) else 0
            v = (v << 1) | ((byte >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return v


class Huffman:
    def __init__(self, numcodes, maxbits):
        self.n = numcodes
        self.maxbits = maxbits

    def import_tree_rle(self, bits):
        numbits = 5 if self.maxbits >= 16 else (4 if self.maxbits >= 8 else 3)
        lens = []
        while len(lens) < self.n:
            nb = bits.read(numbits)
            if nb != 1:
                lens.append(nb)
            else:
                nb = bits.read(numbits)
                if nb == 1:
                    lens.append(nb)
                else:
                    rep = bits.read(numbits) + 3
                    lens += [nb] * rep
        self.lens = lens[:self.n]
        histo = [0] * 33
        for L in self.lens:
            histo[L] += 1
        cur = 0
        for L in range(32, 0, -1):
            nxt = (cur + histo[L]) >> 1
            histo[L] = cur
            cur = nxt
        self.codes = {}
        for sym, L in enumerate(self.lens):
            if L > 0:
                self.codes[(L, histo[L])] = sym
                histo[L] += 1

    def decode(self, bits):
        code = 0
        for L in range(1, self.maxbits + 1):
            code = (code << 1) | bits.read(1)
            s = self.codes.get((L, code))
            if s is not None:
                return s
        raise ValueError('bad huffman code')


def main():
    src, dst = sys.argv[1], sys.argv[2]
    f = open(src, 'rb')
    hdr = f.read(124)
    if hdr[:8] != b'MComprHD' or struct.unpack('>I', hdr[12:16])[0] != 5:
        raise SystemExit('not a v5 CHD')
    comps = [hdr[16 + 4 * i:20 + 4 * i] for i in range(4)]
    logical, mapoff, metaoff = struct.unpack('>QQQ', hdr[32:56])
    hunkbytes, unitbytes = struct.unpack('>II', hdr[56:64])
    nhunks = (logical + hunkbytes - 1) // hunkbytes
    f.seek(mapoff)
    mh = f.read(16)
    maplen = struct.unpack('>I', mh[0:4])[0]
    firstoffs = int.from_bytes(mh[4:10], 'big')
    lengthbits, selfbits, parentbits = mh[12], mh[13], mh[14]
    bits = Bits(f.read(maplen))
    hf = Huffman(16, 8)
    hf.import_tree_rle(bits)
    raw = []
    last, rep = 0, 0
    for _ in range(nhunks):
        if rep:
            raw.append(last)
            rep -= 1
            continue
        v = hf.decode(bits)
        if v == 7:
            raw.append(last)
            rep = 2 + hf.decode(bits)
        elif v == 8:
            raw.append(last)
            rep = 2 + 16 + (hf.decode(bits) << 4)
            rep += hf.decode(bits)
        else:
            raw.append(v)
            last = v
    entries = []
    cur = firstoffs
    last_self = 0
    for h in range(nhunks):
        t = raw[h]
        off, length = cur, 0
        if t <= 3:
            length = bits.read(lengthbits)
            cur += length
            bits.read(16)
        elif t == 4:
            length = hunkbytes
            cur += length
            bits.read(16)
        elif t == 5:
            last_self = off = bits.read(selfbits)
        elif t == 6:
            raise SystemExit('parent CHD not supported')
        elif t in (9, 10):
            if t == 10:
                last_self += 1
            t, off = 5, last_self
        else:
            raise SystemExit(f'unsupported map type {t}')
        entries.append((t, off, length))

    frames = hunkbytes // CD_FRAME
    cache = {}

    def hunk(h):
        if h in cache:
            return cache[h]
        t, off, length = entries[h]
        if t == 5:
            data = hunk(off)
        elif t == 4:
            f.seek(off)
            data = f.read(hunkbytes)
        else:
            comp = comps[t]
            f.seek(off)
            s = f.read(length)
            if comp in (b'cdlz', b'cdzl'):
                ecc_bytes = (frames + 7) // 8
                clb = 2 if hunkbytes < 65536 else 3
                hb = ecc_bytes + clb
                cbase = int.from_bytes(s[ecc_bytes:ecc_bytes + clb], 'big')
                if comp == b'cdlz':
                    dict_size = 24576
                    d = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[
                        {'id': lzma.FILTER_LZMA1, 'dict_size': dict_size, 'lc': 3, 'lp': 0, 'pb': 2}])
                    base = d.decompress(s[hb:hb + cbase], max_length=frames * CD_DATA)
                else:
                    base = zlib.decompressobj(-15).decompress(s[hb:hb + cbase])
                if len(base) < frames * CD_DATA:
                    raise SystemExit(f'hunk {h}: short base data {len(base)}')
                secs = np.frombuffer(base[:frames * CD_DATA], dtype=np.uint8).reshape(frames, CD_DATA).copy()
                # frames flagged in the ECC bitmap had sync + ECC stripped by the compressor: regenerate
                flagged = [i for i in range(frames) if s[i >> 3] >> (i & 7) & 1]
                if flagged:
                    sub = secs[flagged]
                    sub[:, :12] = SYNC
                    hdr = sub[:, 0x0C:0x10].copy()
                    mode2 = hdr[:, 3] == 2
                    sub[mode2, 0x0C:0x10] = 0  # mode 2 ECC is computed with the header cleared
                    cdsector.ecc(sub)
                    sub[:, 0x0C:0x10] = hdr
                    secs[flagged] = sub
                data = b''.join(secs[i].tobytes() + bytes(CD_SUB) for i in range(frames))
            else:
                raise SystemExit(f'hunk {h}: unsupported codec {comp!r}')
        cache.clear()
        cache[h] = data
        return data

    # track metadata
    f.seek(metaoff)
    tracks = []
    while metaoff:
        f.seek(metaoff)
        tag, flen, nxt = struct.unpack('>4sIQ', f.read(16))
        length = flen & 0xffffff
        tracks.append((tag, f.read(length).rstrip(b'\0').decode()))
        metaoff = nxt
    for t in tracks:
        print(t)
    import hashlib
    raw_sha1 = hdr[64:84]
    sha = hashlib.sha1()
    total_frames = logical // CD_FRAME
    with open(dst, 'wb') as out:
        for h in range(nhunks):
            data = hunk(h)
            sha.update(data[:min(hunkbytes, logical - h * hunkbytes)])
            for i in range(frames):
                if h * frames + i < total_frames:
                    out.write(data[i * CD_FRAME:i * CD_FRAME + CD_DATA])
    print(f'{total_frames} frames written')
    ok = sha.digest() == raw_sha1
    print('raw SHA-1', sha.hexdigest(), 'matches CHD header' if ok else f'MISMATCH (header {raw_sha1.hex()})')
    if not ok:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
