"""Jedi Knight / Tython: Derrin Weller + Attack of the Flesh Raiders trial.

Builds from the known Syo/HUD base, preserving those translations. Uses larger
compressed blocks and lookup3 balancing. Never installs while the game is open.
"""
import argparse
import json

from context_rules import validate_translation
from myp import Myp
from signature_audit import read_payload, inspect_archive, sha256_file
from signature_preserving_patch import atomic_install, build_stb, parse_stb
from unrestricted_patch import ROOT, LIVE, SOURCE, SOURCE_SHA, TARGET as SYO, build_archive
from unrestricted_patch import OUTPUT as PREVIOUS

PREVIOUS_SHA = 'c821cd17005fe9d1b1a1112914656123bd43c4c376a2586ba059485a8e8e22bd'
OUTPUT = ROOT / 'out/derrin_weller_deneme.tor'
MANIFEST = ROOT / 'out/derrin_weller_deneme.json'
TRANSLATIONS = ROOT / 'context/derrin_weller_tr.json'
DIALOGUE = (0xa781cb7a, 0x65825021)
QUEST = (0x8ed12356, 0xd0974307)
QUEST_ID = 101994


def planned_changes():
    if sha256_file(SOURCE) != SOURCE_SHA:
        raise ValueError('Known Syo/HUD source changed; rebuild context for this version')
    translations = json.loads(TRANSLATIONS.read_text(encoding='utf-8'))
    archive = Myp(str(SOURCE))
    replacements, counts = {}, {}
    try:
        for key, kind, expected in [(DIALOGUE, 'dialogue', 68), (QUEST, 'quest', 25)]:
            entry = next(e for e in archive.entries if (e['sh'], e['ph']) == key)
            records = parse_stb(read_payload(archive, entry))
            desired = {(int(k), variant): value for variant in ('A', 'P') for k, value in translations[variant].items()} if kind == 'dialogue' else {(int(k), 'A'): value for k, value in translations['quest'].items()}
            selected, used = {}, set()
            for header, identity, raw in records:
                k1, k2, variant, flag = identity
                if not raw or kind == 'quest' and k2 != QUEST_ID:
                    continue
                token = k1, chr(variant)
                if token not in desired:
                    raise ValueError('Missing selected translation: ' + repr(identity))
                source, target = raw.decode('utf-8'), desired[token]
                errors = validate_translation(source, target)
                if errors:
                    raise ValueError(f'{identity}: {errors}')
                if token in used:
                    raise ValueError('Ambiguous translation identity')
                used.add(token)
                selected[identity] = dict(key=list(identity), source=source, target=target)
            if used != set(desired) or len(selected) != expected:
                raise ValueError('Translation coverage differs from the reviewed source scope')
            body, changes = build_stb(records, selected)
            # Confirm every record, including blanks and unrelated quests.
            rebuilt = parse_stb(body)
            if len(rebuilt) != len(records):
                raise ValueError('STB record count changed')
            for (head, identity, old), (new_head, new_identity, new) in zip(records, rebuilt):
                expected_text = selected[identity]['target'].encode('utf-8') if identity in selected else old
                if head != new_head or identity != new_identity or new != expected_text:
                    raise ValueError('STB round-trip or unrelated-text preservation failed')
            replacements[key] = body
            counts[kind] = len(changes)
        # Keep the previous larger-block Syo experiment as well.
        syo_entry = next(e for e in archive.entries if (e['sh'], e['ph']) == SYO)
        replacements[SYO] = read_payload(archive, syo_entry)
    finally:
        archive.f.close()
    return replacements, counts


def build():
    replacements, counts = planned_changes()
    OUTPUT.unlink(missing_ok=True)
    result = build_archive(SOURCE, OUTPUT, replacements, level=1)
    try:
        change = next(e for e in result['changes'] if e['key'] == f'{DIALOGUE[0]:08x}:{DIALOGUE[1]:08x}')
        if change['new_csize'] <= change['old_csize']:
            raise ValueError('Derrin trial must exercise a larger dialogue block')
        result.update(translation_counts=counts, translation_file_sha256=sha256_file(TRANSLATIONS),
                      story='Jedi Knight', location='Tython', quest='Attack of the Flesh Raiders',
                      quest_tr='Et Yağmacılarının Saldırısı', objective_tr='Derrin Weller ile konuş',
                      npc='Derrin Weller', first_line_tr=json.loads(TRANSLATIONS.read_text(encoding='utf-8'))['A']['482922'],
                      previous_sha256=PREVIOUS_SHA)
        MANIFEST.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    except Exception:
        OUTPUT.unlink(missing_ok=True)
        raise
    return result


def restore(if_installed=False):
    if not MANIFEST.exists():
        if if_installed:
            return {'status': 'derrin_trial_not_built'}
        raise ValueError('Derrin build manifest is missing')
    saved = json.loads(MANIFEST.read_text(encoding='utf-8'))
    current = sha256_file(LIVE)
    if current == PREVIOUS_SHA:
        return {'status': 'already_previous_size_trial'}
    if if_installed and current != saved['sha256']:
        return {'status': 'derrin_trial_not_installed'}
    if saved['previous_sha256'] != PREVIOUS_SHA or sha256_file(PREVIOUS) != PREVIOUS_SHA:
        raise ValueError('Verified rollback archive differs')
    atomic_install(PREVIOUS, saved['sha256'], PREVIOUS_SHA, LIVE)
    return {'status': 'restored_previous_size_trial', 'sha256': sha256_file(LIVE)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--apply', action='store_true')
    action.add_argument('--restore', action='store_true')
    action.add_argument('--restore-if-installed', action='store_true')
    action.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.restore or args.restore_if_installed:
        result = restore(args.restore_if_installed)
    elif args.check:
        result = inspect_archive(LIVE, full=True)
        saved = json.loads(MANIFEST.read_text(encoding='utf-8'))
        if result['sha256'] not in (saved['sha256'], PREVIOUS_SHA):
            raise ValueError('Unknown live archive; no replacement attempted')
        result['status'] = 'derrin_trial_installed' if result['sha256'] == saved['sha256'] else 'previous_size_trial_installed'
    else:
        result = build()
        if args.apply:
            if sha256_file(PREVIOUS) != PREVIOUS_SHA:
                raise ValueError('Verified rollback archive differs')
            if sha256_file(LIVE) != result['sha256']:
                atomic_install(OUTPUT, PREVIOUS_SHA, result['sha256'], LIVE)
            result['status'] = 'derrin_trial_installed_pending_game_test'
        else:
            result['status'] = 'built_not_installed'
    # Keep console output readable; the complete audit remains in the manifest.
    print(json.dumps({k:v for k,v in result.items() if k != 'metadata_sha256_mismatches'}, indent=2, ensure_ascii=True))


if __name__ == '__main__':
    main()
