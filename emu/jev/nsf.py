"""Read Crash Bandicoot's level files (NSF) straight from the disc image: ISO9660 over raw 2352-byte Mode 2
sectors, then the NSF's 64 KB pages and the entries in them.

    disc_file(bin_path, r'\\S0\\S0000009.NSF') -> bytes
    entries(nsf) -> {eid name: (type, [item bytes, ...])}

Formats (Crash 1, USA):
  NSF   a run of chunks, each starting on a 2 KB boundary. 0x1234: a plain 64 KB page. 0x1235: a compressed
        page (u16 magic, u16 0, i32 length, i32 skip, then LZ data; see _decompress).
  page  u16 magic 0x1234, u16 type (0 = normal, 1 = texture), u32 page id, u32 entry count, u32 checksum, then
        u32 offsets[count + 1] of the entries within the page.
  entry u32 magic 0x100FFFF, u32 eid, u32 type, u32 item count, u32 item offsets[count + 1] (from entry start).
"""
import struct

SECTOR, DATA_OFF, DATA_LEN = 2352, 24, 2048
PAGE = 0x10000
EID_CHARS = '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_!'


def eid_name(e):
    return ''.join(EID_CHARS[(e >> s) & 63] for s in (25, 19, 13, 7, 1))


def _sector(f, lba):
    f.seek(lba * SECTOR + DATA_OFF)
    return f.read(DATA_LEN)


def _dir_records(f, lba, size):
    out = []
    for s in range((size + DATA_LEN - 1) // DATA_LEN):
        d = _sector(f, lba + s)
        i = 0
        while i < DATA_LEN and d[i]:
            n = d[i]
            ext, length = struct.unpack_from('<I', d, i + 2)[0], struct.unpack_from('<I', d, i + 10)[0]
            flags, nl = d[i + 25], d[i + 32]
            name = d[i + 33:i + 33 + nl].decode('ascii', 'replace').split(';')[0]
            out.append((name, ext, length, bool(flags & 2)))
            i += n
    return out


def disc_file(bin_path, path):
    """one file's bytes, by its ISO9660 path (backslashes, as the game names it)"""
    with open(bin_path, 'rb') as f:
        pvd = _sector(f, 16)
        if pvd[1:6] != b'CD001':
            raise ValueError(f'{bin_path}: no ISO9660 volume descriptor at sector 16')
        lba, size = struct.unpack_from('<I', pvd, 156 + 2)[0], struct.unpack_from('<I', pvd, 156 + 10)[0]
        parts = [p for p in path.replace('/', '\\').split('\\') if p]
        for i, part in enumerate(parts):
            for name, ext, length, is_dir in _dir_records(f, lba, size):
                if name.upper() == part.upper():
                    lba, size = ext, length
                    break
            else:
                raise FileNotFoundError(f'{path}: {part} not on the disc')
        return b''.join(_sector(f, lba + s) for s in range((size + DATA_LEN - 1) // DATA_LEN))[:size]


def _decompress(nsf, p):
    """a 0x1235 chunk at p -> (64 KB page, bytes it took in the file). LZ back-references up to `length`, then
    `skip` bytes are skipped and the rest of the page is stored raw."""
    _m, _z, length, skip = struct.unpack_from('<HHii', nsf, p)
    out, pos = bytearray(), p + 12
    while len(out) < length:
        pre = nsf[pos]
        pos += 1
        if pre & 0x80:
            s = nsf[pos]
            pos += 1
            seek, span = (s >> 3) | ((pre & 0x7F) << 5), s & 7
            span = 64 if span == 7 else span + 3
            start = len(out) - seek
            for i in range(span):
                out.append(out[start + i])
        else:
            out += nsf[pos:pos + pre]
            pos += pre
    pos += skip
    rest = PAGE - len(out)
    out += nsf[pos:pos + rest]
    return bytes(out), pos + rest - p


def pages(nsf):
    """every 64 KB page, decompressed; chunks sit at 2 KB boundaries in the file"""
    out, p = [], 0
    while p + 4 <= len(nsf):
        magic = struct.unpack_from('<H', nsf, p)[0]
        if magic == 0x1235:
            page, used = _decompress(nsf, p)
        elif magic == 0x1234:
            page, used = nsf[p:p + PAGE], PAGE
        else:
            raise ValueError(f'NSF: no chunk magic at {p:#x}')
        out.append(page)
        p += (used + DATA_LEN - 1) // DATA_LEN * DATA_LEN
    return out


def entries(nsf):
    """every entry in the normal (non-texture) pages"""
    out = {}
    for page in pages(nsf):
        magic, ptype, _pid, count = struct.unpack_from('<HHII', page, 0)
        if magic != 0x1234 or ptype != 0:
            continue
        offs = struct.unpack_from(f'<{count + 1}I', page, 16)
        for k in range(count):
            e = offs[k]
            m, eid, etype, n = struct.unpack_from('<IIII', page, e)
            if m != 0x100FFFF:
                continue
            io = struct.unpack_from(f'<{n + 1}I', page, e + 16)
            out[eid_name(eid)] = (etype, [page[e + io[j]:e + io[j + 1]] for j in range(n)])
    return out
