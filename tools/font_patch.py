"""Build, verify, install or restore the Turkish glyph patch for this build."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile

from myp import Myp
from signature_audit import GAME, inspect_archive, read_payload, sha256_file, signed_projection
from signature_preserving_patch import atomic_install, pack_to_budget, table_position
from turkish_fonts import (patch_movie, unpack_movie, parse_font, pack_font,
                           PATCHABLE, TURKISH)

ROOT = GAME / 'TurkceYama'
ARCHIVE = GAME / 'Assets/swtor_main_gfx_assets_1.tor'
BACKUP = ROOT / 'backup/swtor_main_gfx_assets_1.tor.orig'
CANDIDATE = ROOT / 'out/turkce_font.tor'
MANIFEST = ROOT / 'out/turkce_font.json'
#: Every archive this tool has built, oldest first. Written on each successful
#: build and read by the installer, so a build may always be installed over an
#: earlier one of its own. Keeping this by hand failed twice in one evening:
#: each time the installer refused -- correctly, since an unrecognised archive
#: may be a game update -- and each time the only thing wrong was that the
#: previous build had not been written down.
BUILDS = ROOT / 'out/turkce_font_builds.json'
#: The untouched archive of game build 26644949 (Steam update of 14 November
#: 2026). The build before it was 637c1ce0...; that update rewrote the file
#: table and three header bytes and left every entry, the font movies
#: included, byte-identical.
SOURCE_HASH = '0a30683aed491b98af2203d08aef37133465af33a10558dcb4a02ff233569101'
#: Builds of this patch that may be upgraded over. The second is the
#: single-movie build installed on 10 November, which left the friends panel
#: drawing boxes because the movie it reads its fonts from was never visited.
PREVIOUS_HASHES = ('ecc4fde6828f145be608e21482e91fa7cf45d6d372db36ab89966db98b5c9676',
                   # one movie: left the friends panel in boxes
                   'a1c9dc951c7906832ba2d0393656c9f269dffabb0fccb3eac8ea1fcd54460a0a',
                   # two movies: fixed the panel body, not its Eurostile headers
                   'ee1f581369947369f6a5e2a882216bb69a58052e9afe8c31fdc314656ec754fd')
#: Every UI movie in this archive that embeds SWTOREuro or Atkinson
#: Hyperlegible. Seven movies carry fonts; the other five hold only
#: Aurek-Besh (the in-universe alphabet, which has no business holding
#: Turkish), Eurostile, FrizQuaReg and Slate Mobile -- and those three have no
#: Franklin donor inside their own movie to compose a glyph from. Measured
#: 10 November: patching only the first of these is what put boxes in the
#: friends panel, because its fonts come from the second.
#: Written in hex, because that is how the archive and every report name a
#: movie; converting by hand is how the second target was first entered wrong.
#:
#: Of the seven movies in this archive that carry fonts, these four hold the
#: ones the interface is written in. The other three carry only Aurek-Besh,
#: the in-universe alphabet, which must not hold Turkish.
TARGETS = ((0xa98c7211, 0x994442c9),)   # the GFX font library the client loads
#: Not patched, and why: 5ce13a58:59dcebf2 is the CWS source copy of the same
#: library; 50c97a56:1931926e (Eurostile) and de9f49c2:ec874439 (FrizQuaReg,
#: Slate Mobile) were patched on 10 November and changed nothing on screen.
#: The header font that showed boxes is SWEuro, embedded in the interface
#: movies of main_gfx_1.tor -- see ui_font_patch.py.


def donors(archive):
    """Franklin fonts from anywhere in the targeted movies.

    Two of the three movies have no Franklin of their own, and their fonts are
    the ones the window titles are drawn in. A donor is checked for layout
    compatibility before a contour is taken from it, so which movie it was
    found in does not change what it is.
    """
    found = []
    for target in TARGETS:
        entry = next((e for e in archive.entries if (e['sh'], e['ph']) == target), None)
        if entry is None:
            continue
        for code, payload, _ in unpack_movie(read_payload(archive, entry))[1]:
            if code != 75:
                continue
            font = parse_font(payload)
            if 'Franklin' in font['name'] and TURKISH <= font['glyphs'].keys():
                found.append(font)
    if not found:
        raise ValueError('No Franklin donor anywhere in the targeted movies')
    return found


def known_builds():
    """Hashes this tool produced before, as a tuple. Never raises: a missing
    or damaged list must not stop a build, only narrow what may be upgraded
    over."""
    try:
        saved = json.loads(BUILDS.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return ()
    return tuple(h for h in saved if isinstance(h, str) and len(h) == 64)


def remember_build(digest):
    """Add a freshly built archive to the list, keeping the order."""
    seen = list(known_builds())
    if digest not in seen:
        seen.append(digest)
        BUILDS.parent.mkdir(parents=True, exist_ok=True)
        BUILDS.write_text(json.dumps(seen, indent=2) + '\n', encoding='utf-8')


def installable_over():
    """Every archive the installer may replace: the untouched original and
    anything this tool built."""
    return (SOURCE_HASH,) + PREVIOUS_HASHES + known_builds()


def compare_outside(source, candidate, ranges):
    """Stream-compare all other bytes; do not load this 762 MB archive in RAM."""
    if source.stat().st_size != candidate.stat().st_size:
        raise ValueError('Archive size changed')
    with source.open('rb') as a, candidate.open('rb') as b:
        cursor = 0
        for start, end in sorted(ranges) + [(source.stat().st_size, source.stat().st_size)]:
            while cursor < start:
                count = min(start - cursor, 4 * 1024 * 1024)
                if a.read(count) != b.read(count):
                    raise ValueError(f'Unexpected change outside font block at {cursor}')
                cursor += count
            a.seek(end)
            b.seek(end)
            cursor = end


def verify(path):
    if sha256_file(BACKUP) != SOURCE_HASH:
        raise ValueError('Unrecognised font backup version')
    result = inspect_archive(path)
    a, b = Myp(str(BACKUP)), Myp(str(path))
    try:
        pa, fa = signed_projection(a)
        pb, fb = signed_projection(b)
        if pa != pb or read_payload(a, fa) != read_payload(b, fb):
            raise ValueError('Signed bytes or ft.sig changed')
        ranges, changes, sizes = [], [], []
        gifts = donors(a)
        for target in TARGETS:
            entry = next(e for e in a.entries if (e['sh'], e['ph']) == target)
            new_entry = next(e for e in b.entries if (e['sh'], e['ph']) == target)
            position = table_position(a, target)
            expected, movie_changes = patch_movie(read_payload(a, entry), gifts)
            if read_payload(b, new_entry) != expected:
                raise ValueError('Unexpected patched font content')
            b.f.seek(new_entry['off'])
            if b.f.read(36) != b'\x02\0\x20\0' + hashlib.sha256(expected).digest():
                raise ValueError('Patched font metadata SHA-256 mismatch')
            ranges.append((position + 16, position + 20))
            ranges.append((entry['off'], entry['off'] + entry['hsize'] + entry['csize']))
            changes.extend(dict(movie='%08x:%08x' % target, **change)
                           for change in movie_changes)
            sizes.append(dict(movie='%08x:%08x' % target, original_usize=entry['usize'],
                              new_usize=len(expected), preserved_csize=entry['csize']))
        # every byte outside the patched blocks, in one pass over 726 MB
        compare_outside(BACKUP, Path(path), ranges)
        result.update(source_sha256=SOURCE_HASH, fonts=changes, signed_bytes_identical=True,
                      only_font_block_and_usize_changed=True, in_game_font_verified=False,
                      movies=sizes)
        return result
    finally:
        a.f.close()
        b.f.close()


def build():
    if not BACKUP.exists():
        if sha256_file(ARCHIVE) != SOURCE_HASH:
            raise ValueError('Live font archive is not the supported original')
        if shutil.disk_usage(ROOT).free < ARCHIVE.stat().st_size * 3 + 100_000_000:
            raise ValueError('Need approximately 2.4 GB free for backup and atomic installation')
        shutil.copy2(ARCHIVE, BACKUP)
    if sha256_file(BACKUP) != SOURCE_HASH:
        raise ValueError('Font backup hash mismatch')
    original = Myp(str(BACKUP))
    try:
        prepared = []
        gifts = donors(original)
        for target in TARGETS:
            entry = next(e for e in original.entries if (e['sh'], e['ph']) == target)
            source = read_payload(original, entry)
            # Bit-exact round trips ensure all layout, bounds and kerning fields
            # of the original fonts have been accounted for by the parser.
            for code, payload, _ in unpack_movie(source)[1]:
                if code == 75 and pack_font(parse_font(payload)) != payload:
                    raise ValueError('Original DefineFont3 round-trip mismatch')
            new, movie_report = patch_movie(source, gifts)
            for code, payload, _ in unpack_movie(new)[1]:
                if code == 75:
                    font = parse_font(payload)
                    # Letters patch_movie reported as refused stay missing on
                    # purpose; the manifest names them. Anything else missing
                    # from a font the patch claims to have done is a fault.
                    if font['name'] in PATCHABLE and not TURKISH <= font['glyphs'].keys():
                        shortfall = sorted(TURKISH - font['glyphs'].keys())
                        allowed = set(''.join(r.get('still_missing', '')
                                              for r in movie_report
                                              if r['id'] == font['id']))
                        if any(chr(c) not in allowed for c in shortfall):
                            raise ValueError('Missing Turkish glyph after patch')
            packed, compression = pack_to_budget(new, entry['csize'])
            prepared.append((entry, table_position(original, target), new, packed,
                             dict(movie='%08x:%08x' % target, **compression)))
        with tempfile.NamedTemporaryFile(dir=CANDIDATE.parent, suffix='.tor', delete=False) as stream:
            temporary = Path(stream.name)
        try:
            shutil.copyfile(BACKUP, temporary)
            with temporary.open('r+b') as stream:
                for entry, position, new, packed, _ in prepared:
                    stream.seek(entry['off'])
                    stream.write(b'\x02\0\x20\0' + hashlib.sha256(new).digest() + packed)
                    stream.seek(position + 16)
                    stream.write(struct.pack('<i', len(new)))
            result = verify(temporary)
            os.replace(temporary, CANDIDATE)
        finally:
            temporary.unlink(missing_ok=True)
        result.update(path=str(CANDIDATE),
                      compression=[info for _, _, _, _, info in prepared])
        remember_build(result['sha256'])
        MANIFEST.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        for (_, _, movie, _, info) in prepared:
            name = 'out/swtor_fonts.turkish.%s.gfx' % info['movie'].replace(':', '_')
            (ROOT / name).write_bytes(movie)
        return result
    finally:
        original.f.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--apply', action='store_true')
    action.add_argument('--restore', action='store_true')
    action.add_argument('--check', action='store_true')
    args = parser.parse_args()
    live = sha256_file(ARCHIVE)
    if args.restore:
        if live != SOURCE_HASH:
            saved = json.loads(MANIFEST.read_text(encoding='utf-8'))
            if sha256_file(BACKUP) != SOURCE_HASH:
                raise ValueError('Font backup hash mismatch')
            if live not in (saved['sha256'],) + installable_over():
                raise ValueError('Unknown live font archive; not restoring over an update')
            atomic_install(BACKUP, live, SOURCE_HASH, ARCHIVE)
        result = dict(status='font_original', sha256=sha256_file(ARCHIVE))
    elif args.check:
        result = inspect_archive(ARCHIVE) if live == SOURCE_HASH else verify(ARCHIVE)
        result['status'] = 'font_original' if live == SOURCE_HASH else 'turkish_font_installed'
    else:
        result = build()
        if args.apply:
            if live != result['sha256']:
                if live not in installable_over():
                    raise ValueError('Unknown live font archive; not upgrading over an update')
                atomic_install(CANDIDATE, live, result['sha256'], ARCHIVE)
            result['status'] = 'turkish_font_installed'
        else:
            result['status'] = 'font_candidate_built'
    print(json.dumps(result, indent=2, ensure_ascii=True))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, StopIteration) as error:
        raise SystemExit(f'ERROR: {error}') from error
