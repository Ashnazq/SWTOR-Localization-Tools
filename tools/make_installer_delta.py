"""Pack the three patches as deltas an installer can apply to a player's own game.

The installer must not carry the game's archives: one of them is 760 MB of the
publisher's assets, and all a player needs is what we changed. Each patched
archive is the original with some bytes rewritten in place and some appended,
so it is stored as exactly that -- a list of (offset, bytes) edits against the
original, plus both files' SHA-256 so the installer can refuse a game version
it was not built for and prove the result afterwards.

Format (little endian), read by installer/TurkceYamaKur.cs:

    "SWTRTR01"  u32 archive count
    per archive:
        u16 length + UTF-8 path relative to the game folder
        32 bytes  SHA-256 of the original
        32 bytes  SHA-256 of the patched file
        u64 original length, u64 patched length
        u32 edit count, then per edit: u64 offset, u32 length, bytes

Edits at or past the original length are the appended tail. The tool applies
its own delta to the original before writing it and refuses to write one that
does not reproduce the patched file byte for byte.
"""
import argparse
import hashlib
import json
import struct
from pathlib import Path

from context_build import ROOT

#: (path inside the game folder, untouched original, patched build)
ARCHIVES = (
    ('Assets/swtor_en-us_global_1.tor',
     ROOT / 'backup/swtor_en-us_global_1.tor.orig', ROOT / 'out/turkce_tam.tor'),
    ('Assets/swtor_main_gfx_assets_1.tor',
     ROOT / 'backup/swtor_main_gfx_assets_1.tor.orig', ROOT / 'out/turkce_font.tor'),
    ('swtor/retailclient/main_gfx_1.tor',
     ROOT / 'backup/main_gfx_1.tor.orig', ROOT / 'out/turkce_arayuz_font.tor'),
)
OUTPUT = ROOT / 'installer/yama.bin'
CHUNK = 1 << 22
#: Differences closer than this are one edit: an edit costs 12 bytes of header,
#: and the entry table changes a few fields out of every 34-byte record.
JOIN = 64


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(CHUNK), b''):
            digest.update(block)
    return digest.digest()


def edits_between(original, patched):
    """[(offset, bytes)] turning ``original`` into ``patched``."""
    ranges = []
    size = Path(original).stat().st_size
    with open(original, 'rb') as a, open(patched, 'rb') as b:
        position = 0
        while position < size:
            x, y = a.read(CHUNK), b.read(CHUNK)
            if x != y:
                limit = min(len(x), len(y))
                i = 0
                while i < limit:
                    if x[i] != y[i]:
                        j = i + 1
                        while j < limit and x[j] != y[j]:
                            j += 1
                        if ranges and position + i - ranges[-1][1] < JOIN:
                            ranges[-1][1] = position + j
                        else:
                            ranges.append([position + i, position + j])
                        i = j
                    else:
                        i += 1
            position += len(x)
    edits = []
    with open(patched, 'rb') as b:
        for start, end in ranges:
            b.seek(start)
            edits.append((start, b.read(end - start)))
        patched_size = Path(patched).stat().st_size
        if patched_size > size:
            b.seek(size)
            remaining = patched_size - size
            offset = size
            while remaining:
                block = b.read(min(remaining, 1 << 26))   # an edit length is a u32
                edits.append((offset, block))
                offset += len(block)
                remaining -= len(block)
    return edits


def apply(original, edits, patched_size):
    """SHA-256 of what the edits produce -- the check the installer repeats."""
    data = bytearray(Path(original).read_bytes())
    if patched_size > len(data):
        data.extend(bytes(patched_size - len(data)))
    for offset, block in edits:
        data[offset:offset + len(block)] = block
    del data[patched_size:]
    return hashlib.sha256(data).digest()


def build(output=OUTPUT, archives=ARCHIVES):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    blob = bytearray(b'SWTRTR01' + struct.pack('<I', len(archives)))
    report = []
    for relative, original, patched in archives:
        before, after = sha256(original), sha256(patched)
        edits = edits_between(original, patched)
        patched_size = Path(patched).stat().st_size
        if apply(original, edits, patched_size) != after:
            raise ValueError('delta does not reproduce %s' % patched)
        name = relative.encode('utf-8')
        blob += struct.pack('<H', len(name)) + name + before + after
        blob += struct.pack('<QQI', Path(original).stat().st_size, patched_size, len(edits))
        for offset, block in edits:
            blob += struct.pack('<QI', offset, len(block)) + block
        report.append(dict(path=relative, original_sha256=before.hex(),
                           patched_sha256=after.hex(), edits=len(edits),
                           delta_bytes=sum(len(b) for _, b in edits)))
    output.write_bytes(blob)
    summary = dict(output=str(output), size=len(blob),
                   sha256=hashlib.sha256(blob).hexdigest(), archives=report)
    output.with_suffix('.json').write_text(json.dumps(summary, indent=2) + '\n',
                                           encoding='utf-8')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', default=str(OUTPUT))
    print(json.dumps(build(parser.parse_args().out), indent=2))
