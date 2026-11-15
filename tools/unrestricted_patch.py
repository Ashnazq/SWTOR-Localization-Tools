"""Build a larger localization archive while preserving its existing ft.sig.

Default action only builds and verifies a separate trial. --apply installs it
only over the known, corrected Syo trial and only with the game closed.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct

import zstandard as zstd

from ftsig import hashlittle2
from lookup3_balance import balance
from myp import Myp
from signature_audit import GAME, FT_KEY, inspect_archive, read_payload, sha256_file, signed_projection
from signature_preserving_patch import atomic_install

ROOT = GAME / 'TurkceYama'
SOURCE = ROOT / 'out/tython_syo_deneme.tor'
SOURCE_SHA = 'cea07f9d7b4b210b901c19dc7cf02afc4f4f796a37cdebd2750283efb62fdd3a'
OUTPUT = ROOT / 'out/boyut_serbest_deneme.tor'
MANIFEST = ROOT / 'out/boyut_serbest_deneme.json'
LIVE = GAME / 'Assets/swtor_en-us_global_1.tor'
TARGET = (0x7ada644b, 0xb3bafc2d)


def slots(data):
    offset = struct.unpack_from('<q', data, 12)[0]
    seen, used, free, tables = set(), {}, [], []
    while offset:
        if offset in seen or offset < 0 or offset + 12 > len(data):
            raise ValueError('Invalid or cyclic file table')
        seen.add(offset)
        count, following = struct.unpack_from('<iq', data, offset)
        if count < 0 or offset + 12 + count * 34 > len(data):
            raise ValueError('Invalid table extent')
        tables.append((offset, offset + 12 + count * 34))
        for index in range(count):
            pos = offset + 12 + index * 34
            values = struct.unpack_from('<qiiiIIIh', data, pos)
            if not values[0]:
                if any(values):
                    raise ValueError('Nonzero unused file-table slot')
                free.append(pos)
            else:
                key = values[4:6]
                if key in used:
                    raise ValueError('Duplicate file key')
                used[key] = pos
        offset = following
    return used, free, tables


def append_payload(data, body, packed):
    offset = len(data)
    data.extend(b'\x02\0\x20\0' + hashlib.sha256(body).digest() + packed)
    return offset


def build_archive(source, output, replacements, level=19):
    """Reusable writer: replacements maps existing (SH,PH) to full STB bytes.

    Compression sizes are recomputed without the old budget. Build from a
    source with the original signed-record count, not a previous balanced build.
    The returned manifest contains every size change and all four dummy keys.
    """
    source, output = Path(source), Path(output)
    if output.resolve() in (source.resolve(), LIVE.resolve()) or output.exists():
        raise ValueError('Build requires a new, separate output path')
    before = inspect_archive(source, full=True)
    data = bytearray(source.read_bytes())
    if hashlib.sha256(data).hexdigest() != before['sha256']:
        raise ValueError('Source changed during verification')
    used, free, tables = slots(data)
    archive = Myp(str(source))
    try:
        projection, ft = signed_projection(archive)
        old_entries = {(e['sh'], e['ph']): dict(e) for e in archive.entries}
        if len(old_entries) != archive.total or len(free) < 4:
            raise ValueError('Unsupported file count or insufficient table slots')
        if not replacements or FT_KEY in replacements or not set(replacements) <= old_entries.keys():
            raise ValueError('Replacement keys must identify existing localization assets')
        changed = []
        entries = {key: dict(e) for key, e in old_entries.items()}
        for key, body in replacements.items():
            entry = entries[key]
            # An entry goes back the way it was stored. The interface movies
            # of main_gfx_1.tor are kept raw (comp=0) and the client loads
            # them that way: writing eight of them zstd-compressed left the
            # game spinning at 90% on the loading screen (14 November). The
            # text archive's tables are all compressed, so nothing changes
            # for the archive this was written for.
            stored_raw = old_entries[key]['comp'] == 0
            packed = body if stored_raw else zstd.ZstdCompressor(level=level).compress(body)
            if max(len(body), len(packed)) >= 2**31:
                raise ValueError('Payload exceeds the format signed-int32 size limit')
            entry.update(off=append_payload(data, body, packed), hsize=36,
                         csize=len(packed), usize=len(body),
                         comp=0 if stored_raw else 1)
            struct.pack_into('<qiiiIIIh', data, used[key], *(entry[k] for k in
                             ('off','hsize','csize','usize','sh','ph','crc','comp')))
            changed.append({'key': f'{key[0]:08x}:{key[1]:08x}',
                            'old_csize': old_entries[key]['csize'], 'new_csize': len(packed),
                            'usize': len(body), 'body_sha256': hashlib.sha256(body).hexdigest()})
        signed = [(e['sh'], e['ph'], e['comp'], e['csize'], e['hsize'], e['crc'])
                  for key, e in entries.items() if key != FT_KEY]
        dummies, attempts = balance(signed, hashlittle2(projection))
        for position, (sh, ph, comp, csize, hsize, crc) in zip(free, dummies):
            offset = append_payload(data, b'\0', b'\0')
            struct.pack_into('<qiiiIIIh', data, position, offset, hsize, csize, 1, sh, ph, crc, comp)
        struct.pack_into('<I', data, 24, archive.total + len(dummies))
        # Reject overlap independently of the reader and digest verifier.
        used_after, _, _ = slots(data)
        ranges = [(0, 36)] + tables
        for position in used_after.values():
            off, meta, size = struct.unpack_from('<qii', data, position)
            if off < 0 or meta != 36 or size < 1 or off + meta + size > len(data):
                raise ValueError('Invalid live payload extent')
            ranges.append((off, off + meta + size))
        ranges.sort()
        if any(left[1] > right[0] for left, right in zip(ranges, ranges[1:])):
            raise ValueError('Overlapping archive allocations')
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open('xb') as stream:
            stream.write(data)
        after = inspect_archive(output, full=True)
        if after['table_digest'] != before['table_digest'] or after['ft_sig_sha256'] != before['ft_sig_sha256']:
            raise ValueError('Existing RSA signature was not preserved')
        if after['signed_projection_sha256'] == before['signed_projection_sha256']:
            raise ValueError('Proof trial did not change the signed table')
        fixed = {f'{k[0]:08x}:{k[1]:08x}' for k in replacements}
        expected_stale = sorted(set(before['metadata_sha256_mismatches']) - fixed)
        if after['metadata_sha256_mismatches'] != expected_stale:
            raise ValueError('Introduced payload metadata mismatch')
        candidate = Myp(str(output))
        try:
            actual = {(e['sh'], e['ph']): e for e in candidate.entries}
            for key, entry in old_entries.items():
                expected = replacements[key] if key in replacements else read_payload(archive, entry)
                if read_payload(candidate, actual[key]) != expected:
                    raise ValueError('Payload comparison failed: ' + repr(key))
            for dummy in dummies:
                if read_payload(candidate, actual[dummy[:2]]) != b'\0':
                    raise ValueError('Invalid balancing payload')
        finally:
            candidate.f.close()
        return dict(after, source_sha256=before['sha256'], source=str(source.resolve()),
                    changes=changed, balance_attempts=attempts,
                    balancing_records=[{'sh': f'{d[0]:08x}', 'ph': f'{d[1]:08x}', 'crc': f'{d[5]:08x}'} for d in dummies],
                    identical_original_payloads=True, client_modified=False,
                    in_game_verified=False)
    except Exception:
        output.unlink(missing_ok=True)
        raise
    finally:
        archive.f.close()


def build_trial():
    if sha256_file(SOURCE) != SOURCE_SHA:
        raise ValueError('Corrected Syo trial source differs')
    archive = Myp(str(SOURCE))
    try:
        entry = next(e for e in archive.entries if (e['sh'], e['ph']) == TARGET)
        body = read_payload(archive, entry)
        if len(zstd.ZstdCompressor(level=1).compress(body)) <= entry['csize']:
            raise ValueError('Trial must exceed the original compressed size')
    finally:
        archive.f.close()
    # Only this dedicated generated artifact may be replaced on rebuild.
    OUTPUT.unlink(missing_ok=True)
    result = build_archive(SOURCE, OUTPUT, {TARGET: body}, level=1)
    MANIFEST.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--apply', action='store_true')
    action.add_argument('--restore', action='store_true')
    action.add_argument('--restore-if-installed', action='store_true')
    action.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.restore_if_installed:
        if not MANIFEST.exists():
            result = {'status': 'expanded_trial_not_built'}
        else:
            saved = json.loads(MANIFEST.read_text(encoding='utf-8'))
            if sha256_file(LIVE) == saved['sha256']:
                if saved['source_sha256'] != SOURCE_SHA or sha256_file(SOURCE) != SOURCE_SHA:
                    raise ValueError('Trial source identity mismatch')
                atomic_install(SOURCE, saved['sha256'], SOURCE_SHA, LIVE)
                result = {'status': 'restored_previous_syo_trial'}
            else:
                result = {'status': 'expanded_trial_not_installed'}
    elif args.restore or args.check:
        saved = json.loads(MANIFEST.read_text(encoding='utf-8'))
        if saved['source_sha256'] != SOURCE_SHA or sha256_file(SOURCE) != SOURCE_SHA:
            raise ValueError('Trial source identity mismatch')
        live_hash = sha256_file(LIVE)
        if args.restore:
            if live_hash != SOURCE_SHA:
                atomic_install(SOURCE, saved['sha256'], SOURCE_SHA, LIVE)
            result = {'status': 'restored_previous_syo_trial', 'sha256': sha256_file(LIVE)}
        else:
            if live_hash not in (SOURCE_SHA, saved['sha256']):
                raise ValueError('Unknown installed localization archive')
            result = inspect_archive(LIVE, full=True)
            result['status'] = 'expanded_trial_installed' if live_hash == saved['sha256'] else 'previous_syo_trial_installed'
    else:
        result = build_trial()
        if args.apply:
            if sha256_file(LIVE) != result['sha256']:
                atomic_install(OUTPUT, SOURCE_SHA, result['sha256'], LIVE)
            result['status'] = 'expanded_trial_installed_pending_game_test'
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
