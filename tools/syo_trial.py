"""Verified 60-string Tython opening scene + 15 quest-log strings.

Builds from the validated HUD pilot, so the installed font and earlier Turkish
menus are preserved. No conversation graph, game logic or quest state is edited.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile

from context_rules import validate_translation
from conversation_graph import decode
from myp import Myp
from signature_audit import GAME, inspect_archive, read_payload, sha256_file, signed_projection
from signature_preserving_patch import atomic_install, parse_stb, build_stb, pack_to_budget, table_position

ROOT = GAME / 'TurkceYama'
LIVE = GAME / 'Assets/swtor_en-us_global_1.tor'
BASE = ROOT / 'out/imza_korumali_deneme.tor'
BASE_HASH = '65691dda9eef1846e9ce30d7218a638840e54055359b5637ac83739f13a4ad6c'
ORIGINAL_HASH = 'e317153b93b4c6bfcdcf2c595a4690e2a687bffee90b982fda533a99b8474173'
TRANSLATIONS = ROOT / 'context/syo_intro_tr.json'
SCENE = ROOT / 'out/master_syo_bakarn.prot'
SCENE_HASH = '033ed0fe25b0335933bfb4df3c3528dd16f2982ad927b08243bf8d8738cab90e'
OUTPUT = ROOT / 'out/tython_syo_deneme.tor'
MANIFEST = ROOT / 'out/tython_syo_deneme.json'
TARGETS = [((0x7ADA644B, 0xB3BAFC2D), 'dialogue'), ((0x8ED12356, 0xD0974307), 'quest')]


def scene_ids():
    if sha256_file(SCENE) != SCENE_HASH:
        raise ValueError('Conversation source differs from the indexed game data')
    _, _, nodes = decode(SCENE.read_bytes())
    starts = [n['id'] for n in nodes.values() if any(t['k1'] == 91097 for t in n['texts'])]
    if len(starts) != 1:
        raise ValueError('Opening-scene entry is ambiguous')
    pending, seen = starts[:], set()
    while pending:
        nid = pending.pop()
        if nid in seen:
            continue
        seen.add(nid)
        pending.extend(nodes[nid]['children'])
        if nodes[nid]['link_target'] is not None:
            pending.append(nodes[nid]['link_target'])
    return {text['k1'] for nid in seen for text in nodes[nid]['texts']}, starts[0], seen


def planned_changes(archive):
    text = json.loads(TRANSLATIONS.read_text(encoding='utf-8'))
    ids, start, reachable = scene_ids()
    if set(map(int, text['A'])) != ids or not set(map(int, text['P'])) <= ids:
        raise ValueError('Translations do not exactly cover the selected scene')
    result = []
    for key, kind in TARGETS:
        entry = next(e for e in archive.entries if (e['sh'], e['ph']) == key)
        original = read_payload(archive, entry)
        records = parse_stb(original)
        translations = {}
        for header, identity, raw in records:
            k1, k2, variant, flag = identity
            target = text.get(chr(variant), {}).get(str(k1)) if kind == 'dialogue' else text['quest'].get(str(k1)) if k2 == 289 else None
            if target is not None and raw:
                source = raw.decode('utf-8')
                errors = validate_translation(source, target)
                if errors:
                    raise ValueError(f'{identity}: {errors}')
                translations[identity] = dict(key=list(identity), source=source, target=target)
        expected_count = 60 if kind == 'dialogue' else 15
        if len(translations) != expected_count:
            raise ValueError('Translation count changed from the reviewed trial')
        body, changes = build_stb(records, translations)
        packed, compression = pack_to_budget(body, entry['csize'])
        result.append(dict(kind=kind, entry=entry, table_position=table_position(archive, key),
                           body=body, packed=packed, compression=compression, changes=changes))
    return result


def verify(path):
    if sha256_file(BASE) != BASE_HASH:
        raise ValueError('Validated English/HUD baseline changed')
    result, baseline = inspect_archive(path, full=True), inspect_archive(BASE, full=True)
    for key in ('size', 'entries', 'signed_projection_sha256', 'ft_sig_sha256', 'table_digest', 'metadata_sha256_mismatches'):
        if result[key] != baseline[key]:
            raise ValueError('Trial changed protected data: ' + key)
    original, candidate = Myp(str(BASE)), Myp(str(path))
    try:
        if signed_projection(original)[0] != signed_projection(candidate)[0]:
            raise ValueError('Signed bytes differ')
        plans = planned_changes(original)
        old, new = BASE.read_bytes(), Path(path).read_bytes()
        ranges = []
        for plan in plans:
            entry = plan['entry']
            patched = next(e for e in candidate.entries if (e['sh'],e['ph']) == (entry['sh'],entry['ph']))
            if read_payload(candidate, patched) != plan['body']:
                raise ValueError('Patched STB text mismatch')
            candidate.f.seek(patched['off'])
            if candidate.f.read(36) != b'\x02\0\x20\0' + hashlib.sha256(plan['body']).digest():
                raise ValueError('New STB SHA-256 mismatch')
            ranges.extend([(entry['off'], entry['off'] + entry['hsize'] + entry['csize']),
                           (plan['table_position'] + 16, plan['table_position'] + 20)])
            before, after = parse_stb(read_payload(original, entry)), parse_stb(plan['body'])
            if len(before) != len(after) or any(a[:2] != b[:2] for a,b in zip(before,after)):
                raise ValueError('STB record identity/header changed')
        cursor = 0
        for start,end in sorted(ranges):
            if old[cursor:start] != new[cursor:start]:
                raise ValueError('Unrelated archive data changed')
            cursor = end
        if old[cursor:] != new[cursor:]:
            raise ValueError('Unrelated archive tail changed')
        result.update(signed_bytes_identical=True, hud_pilot_preserved=True,
                      unrelated_data_unchanged=True, in_game_verified=False,
                      source_baseline_sha256=BASE_HASH,
                      translation_file_sha256=sha256_file(TRANSLATIONS),
                      scene_source_sha256=sha256_file(SCENE),
                      targets=[dict(kind=p['kind'], changed_strings=len(p['changes']),
                                    preserved_csize=p['entry']['csize'], original_usize=p['entry']['usize'],
                                    new_usize=len(p['body']),compression=p['compression']) for p in plans])
        return result
    finally:
        original.f.close()
        candidate.f.close()


def build():
    if sha256_file(BASE) != BASE_HASH:
        raise ValueError('HUD pilot baseline mismatch')
    source = Myp(str(BASE))
    try:
        plans = planned_changes(source)
        with tempfile.NamedTemporaryFile(dir=OUTPUT.parent, suffix='.tor', delete=False) as stream:
            temporary = Path(stream.name)
        try:
            shutil.copyfile(BASE, temporary)
            with temporary.open('r+b') as stream:
                for plan in plans:
                    stream.seek(plan['entry']['off'])
                    stream.write(b'\x02\0\x20\0' + hashlib.sha256(plan['body']).digest() + plan['packed'])
                    stream.seek(plan['table_position'] + 16)
                    stream.write(struct.pack('<i',len(plan['body'])))
            result = verify(temporary)
            os.replace(temporary, OUTPUT)
        finally:
            temporary.unlink(missing_ok=True)
    finally:
        source.f.close()
    result['path'] = str(OUTPUT)
    MANIFEST.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n',encoding='utf-8')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--apply',action='store_true')
    mode.add_argument('--restore',action='store_true')
    mode.add_argument('--check',action='store_true')
    args=parser.parse_args()
    live=sha256_file(LIVE)
    previous=json.loads(MANIFEST.read_text(encoding='utf-8')).get('sha256') if MANIFEST.exists() else None
    if args.restore:
        if live not in (BASE_HASH,ORIGINAL_HASH):
            if live!=previous or sha256_file(BASE)!=BASE_HASH:
                raise ValueError('Unknown live version; refusing restore over a game update')
            atomic_install(BASE,live,BASE_HASH,LIVE)
        result=dict(status='tython_trial_removed',sha256=sha256_file(LIVE))
    elif args.check:
        result=verify(LIVE)
        result['status']='tython_trial_installed'
    else:
        result=build()
        if args.apply:
            if live!=result['sha256']:
                if live not in (BASE_HASH,previous):
                    raise ValueError('Unknown live version; no archive replaced')
                atomic_install(OUTPUT,live,result['sha256'],LIVE)
            result['status']='tython_trial_installed'
        else:
            result['status']='candidate_built'
    output=dict(result)
    if output.get('metadata_sha256_mismatches') is not None:
        output['existing_metadata_mismatch_count']=len(output.pop('metadata_sha256_mismatches'))
    print(json.dumps(output,ensure_ascii=True,indent=2))


if __name__=='__main__':
    try:
        main()
    except (ValueError,OSError,KeyError,StopIteration) as error:
        raise SystemExit(f'ERROR: {error}') from error
