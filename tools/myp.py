import struct, sys, zlib
import zstandard as zstd

ZSTD_MAGIC = bytes([0x28, 0xB5, 0x2F, 0xFD])
_dctx = zstd.ZstdDecompressor()

class Myp:
    """Reader for Mythic MYP v6 archives as used by SWTOR (.tor)."""
    def __init__(self, path):
        self.path = path
        self.f = open(path, 'rb')
        hdr = self.f.read(0x24)
        magic, ver, bom = struct.unpack_from('<4sII', hdr, 0)
        assert magic == b'MYP\0', magic
        self.version, self.bom = ver, bom
        self.table_off = struct.unpack_from('<q', hdr, 0x0C)[0]
        self.capacity, self.total = struct.unpack_from('<II', hdr, 0x14)
        self.entries = []
        off = self.table_off
        while off:
            self.f.seek(off)
            n, nxt = struct.unpack('<iq', self.f.read(12))
            raw = self.f.read(n * 34)
            for i in range(n):
                eoff, hsize, csize, usize, sh, ph, crc, comp = struct.unpack_from('<qiiiIIIh', raw, i * 34)
                if eoff == 0:
                    continue
                self.entries.append(dict(off=eoff, hsize=hsize, csize=csize, usize=usize,
                                         sh=sh, ph=ph, crc=crc, comp=comp))
            off = nxt

    def read(self, e):
        self.f.seek(e['off'] + e['hsize'])
        data = self.f.read(e['csize'])
        if e['comp'] == 0:
            return data
        if data[:4] == ZSTD_MAGIC:
            return _dctx.decompress(data, max_output_size=max(e['usize'], 1) * 2 + 4096)
        try:
            return zlib.decompress(data)
        except zlib.error:
            return zlib.decompressobj().decompress(data)

if __name__ == '__main__':
    m = Myp(sys.argv[1])
    print(f"version={m.version} bom=0x{m.bom:08x} table@{m.table_off} capacity={m.capacity} files={len(m.entries)}")
    comps = {}
    for e in m.entries:
        comps[e['comp']] = comps.get(e['comp'], 0) + 1
    print("compression:", comps, " uncompressed total:",
          f"{sum(e['usize'] for e in m.entries)/1048576:.1f} MiB")
