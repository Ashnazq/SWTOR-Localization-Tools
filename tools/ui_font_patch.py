"""Give the interface's embedded header font its missing Turkish letters.

The game draws text in two different fonts. Body text asks the font library
for ``SWTOREuro``, which ``font_patch`` handles. Window titles, column headers
and tab captions use ``SWEuro``, a separate font embedded with its glyphs
inside eight interface movies in ``swtor/retailclient/main_gfx_1.tor``. It has
C-cedilla, O/U-umlaut and dotless i, and lacks G-breve, dotted capital I and
S-cedilla -- which is exactly what showed as boxes in every window title
(measured 14 November; see DEVIR_BAGLAM.md section 43).

The letters are composed the way the body font's already are, a path known to
render in the game: the font's own cedilla and i-dot, and a breve from
Franklin Gothic in the font library.

The patched movies grow by a few hundred bytes and their archive entries are
stored uncompressed, so they cannot be written in place. They go through
``unrestricted_patch.build_archive``, the writer that produced the text
archive the client already accepts.

Default: build and verify a candidate. --apply installs it with the game
closed; --restore puts the saved original back.
"""
import argparse
import json
import shutil
import struct
import zlib
from pathlib import Path

from myp import Myp
from signature_audit import GAME, read_payload, sha256_file
from signature_preserving_patch import atomic_install
from turkish_fonts import parse_font, pack_font, rect_end, unpack_movie
from glyph_geometry import compose
from unrestricted_patch import build_archive
import font_patch

ROOT = GAME / 'TurkceYama'
ARCHIVE = GAME / 'swtor/retailclient/main_gfx_1.tor'
BACKUP = ROOT / 'backup/main_gfx_1.tor.orig'
CANDIDATE = ROOT / 'out/turkce_arayuz_font.tor'
MANIFEST = ROOT / 'out/turkce_arayuz_font.json'

FONT = b'SWEuro'
LETTERS = 'ĞğİŞş'
#: A copy with a handful of glyphs is a subset embedded for one static label;
#: only the full copies are used for live text.
FULL_FONT = 100


def breve_donors():
    """Franklin Gothic from the font library, by name."""
    archive = Myp(str(font_patch.BACKUP))
    try:
        entry = next(e for e in archive.entries
                     if (e['sh'], e['ph']) == font_patch.TARGETS[0])
        fonts = [parse_font(p) for code, p, _ in unpack_movie(read_payload(archive, entry))[1]
                 if code == 75]
    finally:
        archive.f.close()
    return {f['name']: f for f in fonts if 'Franklin' in f['name']}


def patch_ui_movie(data, donors):
    """The movie with every full SWEuro given the five letters, or None."""
    if data[:3] != b'CFX':
        return None, []
    body = zlib.decompress(data[8:])
    if struct.unpack_from('<I', data, 4)[0] != len(body):
        # these exporter-written movies store the body length, not length + 8
        pass
    start = rect_end(body, 0) + 4
    position, records = start, []
    while position + 2 <= len(body):
        begin = position
        word = struct.unpack_from('<H', body, position)[0]
        position += 2
        code, size = word >> 6, word & 63
        if size == 63:
            size = struct.unpack_from('<I', body, position)[0]
            position += 4
        payload = body[position:position + size]
        position += size
        records.append((code, payload, body[begin:position]))
        if code == 0:
            break
    tail = body[position:]

    changed, report = {}, []
    for code, payload, _ in records:
        if code != 75 or len(payload) < 7:
            continue
        name_length = payload[4]
        if payload[5:5 + name_length].rstrip(b'\0') != FONT:
            continue
        if struct.unpack_from('<H', payload, 5 + name_length)[0] < FULL_FONT:
            continue
        font = parse_font(payload)
        if pack_font(parse_font(payload)) != payload:
            raise ValueError('SWEuro does not round-trip; refusing to rewrite it')
        original = dict(font['glyphs'])
        donor = donors['Franklin Gothic Demi' if font['flags'] & 1 else 'Franklin Gothic Book']
        added = [ch for ch in LETTERS if ord(ch) not in font['glyphs']]
        for ch in added:
            font['glyphs'][ord(ch)] = compose(font, ord(ch), donor)
        if not added:
            continue
        packed = pack_font(font)
        parsed = parse_font(packed)
        if any(parsed['glyphs'][c] != g for c, g in original.items()):
            raise ValueError('an existing SWEuro glyph changed')
        changed[font['id']] = packed
        report.append(dict(font_id=font['id'], style=font['flags'] & 3, added=''.join(added)))
    if not changed:
        return None, []

    out = bytearray(body[:start])
    for code, payload, raw in records:
        font_id = struct.unpack_from('<H', payload)[0] if len(payload) >= 2 else None
        if code == 73 and font_id in changed:
            continue   # alignment zones are per glyph and no longer match
        if code == 75 and font_id in changed:
            new = changed[font_id]
            out.extend(struct.pack('<HI', (75 << 6) | 63, len(new)))
            out.extend(new)
        else:
            out.extend(raw)
    out.extend(tail)
    # keep whatever relation the original header had between its length field
    # and the body, rather than assuming one
    delta = struct.unpack_from('<I', data, 4)[0] - len(body)
    movie = data[:4] + struct.pack('<I', len(out) + delta) + zlib.compress(bytes(out), 9)
    return movie, report


def build():
    if not BACKUP.exists():
        BACKUP.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ARCHIVE, BACKUP)
    source_sha = sha256_file(BACKUP)
    donors = breve_donors()
    archive = Myp(str(BACKUP))
    replacements, fonts = {}, []
    try:
        for entry in archive.entries:
            data = read_payload(archive, entry)
            movie, report = patch_ui_movie(data, donors)
            if movie is None:
                continue
            key = (entry['sh'], entry['ph'])
            replacements[key] = movie
            fonts.extend(dict(movie='%08x:%08x' % key, **row) for row in report)
    finally:
        archive.f.close()
    if not replacements:
        raise ValueError('no SWEuro font found to patch')
    CANDIDATE.unlink(missing_ok=True)
    result = build_archive(BACKUP, CANDIDATE, replacements)

    # read the candidate back: every patched font must now hold the letters
    candidate = Myp(str(CANDIDATE))
    try:
        for entry in candidate.entries:
            key = (entry['sh'], entry['ph'])
            if key not in replacements:
                continue
            data = read_payload(candidate, entry)
            if data != replacements[key]:
                raise ValueError('candidate movie differs from what was built')
            body = zlib.decompress(data[8:])
            position = rect_end(body, 0) + 4
            while position + 2 <= len(body):
                word = struct.unpack_from('<H', body, position)[0]
                position += 2
                code, size = word >> 6, word & 63
                if size == 63:
                    size = struct.unpack_from('<I', body, position)[0]
                    position += 4
                payload = body[position:position + size]
                position += size
                if code == 75 and len(payload) > 6:
                    n = payload[4]
                    if (payload[5:5 + n].rstrip(b'\0') == FONT
                            and struct.unpack_from('<H', payload, 5 + n)[0] >= FULL_FONT):
                        glyphs = parse_font(payload)['glyphs']
                        if any(ord(ch) not in glyphs for ch in LETTERS):
                            raise ValueError('a patched SWEuro still lacks a letter')
                if code == 0:
                    break
    finally:
        candidate.f.close()

    manifest = dict(sha256=result['sha256'], source_sha256=source_sha,
                    movies=len(replacements), fonts=fonts,
                    balance_attempts=result['balance_attempts'],
                    signature_preserved=True, in_game_verified=False,
                    path=str(CANDIDATE))
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n',
                        encoding='utf-8')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--apply', action='store_true')
    action.add_argument('--restore', action='store_true')
    args = parser.parse_args()
    if args.restore:
        live, original = sha256_file(ARCHIVE), sha256_file(BACKUP)
        if live != original:
            atomic_install(BACKUP, live, original, ARCHIVE)
        print(json.dumps(dict(status='original', sha256=sha256_file(ARCHIVE)), indent=2))
        return
    manifest = build()
    if args.apply:
        live = sha256_file(ARCHIVE)
        if live != manifest['sha256']:
            if live != manifest['source_sha256']:
                raise ValueError('live interface archive is not the saved original; '
                                 'not installing over an unknown file')
            atomic_install(CANDIDATE, live, manifest['sha256'], ARCHIVE)
        manifest['status'] = 'installed'
    else:
        manifest['status'] = 'candidate_built'
    summary = dict(manifest)
    summary['fonts'] = len(summary['fonts'])
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, StopIteration) as error:
        raise SystemExit('ERROR: %s' % error) from error
