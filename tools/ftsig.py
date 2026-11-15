# -*- coding: utf-8 -*-
"""MYP dosya tablosu ozeti — Jenkins lookup3 hashlittle2.

Oyun (0x1407c34d0) arsivdeki "ft.sig" dosyasini okur, dosya listesini
(kendi girdisi haric) sh,ph'ye gore siralar, her kayittan
  csize(4) comp(2) sh(4) ph(4) crc(4) metasize(4)   = 22 bayt
yazar ve hashlittle2 ile 64-bit ozet uretir. Ozetin kriptografik imzasi
ft.sig icindedir; ozeti hesaplamak yeni bir imza uretmek DEGILDIR.
Dosya offset'i ve usize imzaya GIRMEZ.
"""
import struct

M = 0xffffffff
def rot(x, k): return ((x << k) | (x >> (32 - k))) & M

def hashlittle2(data, pc=0, pb=0):
    length = len(data)
    a = b = c = (0xdeadbeef + length + pc) & M
    c = (c + pb) & M
    i = 0
    while length > 12:
        a = (a + struct.unpack_from("<I", data, i)[0]) & M
        b = (b + struct.unpack_from("<I", data, i + 4)[0]) & M
        c = (c + struct.unpack_from("<I", data, i + 8)[0]) & M
        # mix
        a = (a - c) & M; a ^= rot(c, 4);  c = (c + b) & M
        b = (b - a) & M; b ^= rot(a, 6);  a = (a + c) & M
        c = (c - b) & M; c ^= rot(b, 8);  b = (b + a) & M
        a = (a - c) & M; a ^= rot(c, 16); c = (c + b) & M
        b = (b - a) & M; b ^= rot(a, 19); a = (a + c) & M
        c = (c - b) & M; c ^= rot(b, 4);  b = (b + a) & M
        i += 12; length -= 12
    t = data[i:i + 12] + b"\x00" * 12
    if length == 0:
        return c, b
    if length >= 1:  a = (a + t[0]) & M
    if length >= 2:  a = (a + (t[1] << 8)) & M
    if length >= 3:  a = (a + (t[2] << 16)) & M
    if length >= 4:  a = (a + (t[3] << 24)) & M
    if length >= 5:  b = (b + t[4]) & M
    if length >= 6:  b = (b + (t[5] << 8)) & M
    if length >= 7:  b = (b + (t[6] << 16)) & M
    if length >= 8:  b = (b + (t[7] << 24)) & M
    if length >= 9:  c = (c + t[8]) & M
    if length >= 10: c = (c + (t[9] << 8)) & M
    if length >= 11: c = (c + (t[10] << 16)) & M
    if length >= 12: c = (c + (t[11] << 24)) & M
    # final
    c ^= b; c = (c - rot(b, 14)) & M
    a ^= c; a = (a - rot(c, 11)) & M
    b ^= a; b = (b - rot(a, 25)) & M
    c ^= b; c = (c - rot(b, 16)) & M
    a ^= c; a = (a - rot(c, 4))  & M
    b ^= a; b = (b - rot(a, 14)) & M
    c ^= b; c = (c - rot(b, 24)) & M
    return c, b


def build_buffer(entries):
    """entries: (sh, ph, comp, csize, metasize, crc) listesi. Sirali olmali."""
    out = bytearray()
    for sh, ph, comp, csize, meta, crc in entries:
        out += struct.pack("<I", csize & M)
        out += struct.pack("<H", comp & 0xffff)
        out += struct.pack("<I", sh & M)
        out += struct.pack("<I", ph & M)
        out += struct.pack("<I", crc & M)
        out += struct.pack("<I", meta & M)
    return bytes(out)


def table_signature(entries):
    """siralar, tamponu kurar, 64-bit imzayi dondurur (pc<<32 | pb)."""
    ents = sorted(entries, key=lambda e: (e[0] & M, e[1] & M))
    buf = build_buffer(ents)
    pc, pb = hashlittle2(buf, 0, 0)
    return (pc << 32) | pb, pc, pb, len(buf)
