"""CD-ROM Mode 2 sector EDC/ECC, vectorised over many sectors with numpy (ECMA-130 / psx-spx encode_sector)."""
import numpy as np

# EDC: CRC-32, reflected polynomial 0xD8018001
_EDC = np.zeros(256, dtype=np.uint32)
for i in range(256):
    e = i
    for _ in range(8):
        e = (e >> 1) ^ (0xD8018001 if e & 1 else 0)
    _EDC[i] = e

# ECC GF(2^8) tables
_F = np.zeros(256, dtype=np.uint8)
_B = np.zeros(256, dtype=np.uint8)
for i in range(256):
    j = (i << 1) ^ (0x11D if i & 0x80 else 0)
    _F[i] = j & 0xff
    _B[i ^ j] = i


def edc(block):
    """block: uint8 array (n_sectors, length) -> uint32 array (n_sectors,)."""
    crc = np.zeros(block.shape[0], dtype=np.uint32)
    for k in range(block.shape[1]):
        crc = (crc >> 8) ^ _EDC[(crc ^ block[:, k]) & 0xff]
    return crc


def _parity(sec, major_count, minor_count, major_mult, minor_inc, dst):
    """sec: (n, 2352) uint8, parity computed over bytes 0x0C.. ; writes into sec at dst."""
    src = sec[:, 0x0C:]
    size = major_count * minor_count
    for major in range(major_count):
        index = (major >> 1) * major_mult + (major & 1)
        a = np.zeros(sec.shape[0], dtype=np.uint8)
        b = np.zeros(sec.shape[0], dtype=np.uint8)
        for _ in range(minor_count):
            t = src[:, index]
            index += minor_inc
            if index >= size:
                index -= size
            a ^= t
            b ^= t
            a = _F[a]
        a = _B[_F[a] ^ b]
        sec[:, dst + major] = a
        sec[:, dst + major + major_count] = a ^ b


def ecc(sec):
    _parity(sec, 86, 24, 2, 86, 0x81C)    # P
    _parity(sec, 52, 43, 86, 88, 0x8C8)   # Q


def encode_form1(sec):
    """Recompute EDC+ECC of Mode2/Form1 sectors in place (header cleared during ECC per spec)."""
    sec[:, 0x14:0x18] = sec[:, 0x10:0x14]
    e = edc(sec[:, 0x10:0x818])
    sec[:, 0x818:0x81C] = e.view(np.uint8).reshape(-1, 4)
    hdr = sec[:, 0x0C:0x10].copy()
    sec[:, 0x0C:0x10] = 0
    ecc(sec)
    sec[:, 0x0C:0x10] = hdr


def encode_form2(sec):
    sec[:, 0x14:0x18] = sec[:, 0x10:0x14]
    e = edc(sec[:, 0x10:0x92C])
    sec[:, 0x92C:0x930] = e.view(np.uint8).reshape(-1, 4)
