"""Search context, emit bounded translation packets, and validate responses.

No model calls or API keys. Sources are read-only. Reviewed facts and candidate
observations stay separate; storage neighbours never become dialogue edges.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote

from context_build import DEFAULT_DB, ROOT, summary
from context_rules import (canonical_hash, glossary_matches, glossary_targets, label_pairing,
                           protected, validate_translation, variant_role)


def connect(path, writable=False):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError('Context database does not exist; build it first')
    db = sqlite3.connect(path if writable else f'file:{quote(path.as_posix(), safe="/:")}?mode=ro', uri=not writable)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    # Full-game graph joins exceed SQLite's small default page cache.
    db.execute('PRAGMA cache_size=-65536')
    db.execute('PRAGMA mmap_size=2147483648')
    version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not version or json.loads(version[0]) != 1:
        db.close()
        raise ValueError('Unsupported context schema')
    return db


def search(db, term, limit=20):
    if not term.strip() or not 1 <= limit <= 100:
        raise ValueError('Provide a nonempty search and a limit from 1 to 100')
    # Treat the user term as a literal phrase, not executable FTS syntax.
    expression = '"' + term.replace('"', '""') + '"'
    rows = db.execute('''SELECT o.id,o.uid,o.k1,o.k2,o.variant,o.flag,t.text,a.internal_path,
        EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id) AS has_binary_context
        FROM text_search f JOIN texts t ON t.rowid=f.rowid
        JOIN occurrences o ON o.text_sha256=t.sha256 JOIN assets a ON a.id=o.asset_id
        WHERE text_search MATCH ? ORDER BY has_binary_context DESC,o.id LIMIT ?''', (expression, limit)).fetchall()
    return [dict(row) for row in rows]


def occurrence(db, identity):
    field = 'id' if isinstance(identity, int) or str(identity).isdigit() else 'uid'
    row = db.execute(f'''SELECT o.*,t.text,t.protected_json,a.sh,a.ph,a.internal_path,
                        s.sha256 AS archive_sha256 FROM occurrences o
                        JOIN texts t ON t.sha256=o.text_sha256 JOIN assets a ON a.id=o.asset_id
                        JOIN sources s ON s.id=a.source_id WHERE o.{field}=?''', (identity,)).fetchone()
    if not row:
        raise ValueError('Unknown string occurrence')
    return dict(row)


def reviewed_fields(db, row):
    facts, candidates = {}, []
    for fact in db.execute('SELECT * FROM facts WHERE occurrence_id=? ORDER BY field,id', (row['id'],)):
        value = dict(field=fact['field'], value=json.loads(fact['value_json']),
                     evidence=fact['evidence'], confidence=fact['confidence'])
        if fact['field'] in ('previous_lines', 'next_lines') and fact['confidence'] == 'reviewed':
            value['resolved_lines'] = [dict(uid=linked['uid'], source_text=linked['text'],
                                            source_text_sha256=linked['text_sha256'])
                                       for linked in (occurrence(db, uid) for uid in value['value'])]
        if fact['source_text_sha256'] != row['text_sha256']:
            value['stale'] = True
            candidates.append(value)
        elif fact['confidence'] == 'reviewed':
            facts.setdefault(fact['field'], []).append(value)
        else:
            candidates.append(value)
    resolved, conflicts = {}, []
    for field, values in facts.items():
        if len({canonical_hash(v['value']) for v in values}) == 1:
            resolved[field] = values[0]
        else:
            conflicts.append(dict(field=field, alternatives=values))
    return resolved, conflicts, candidates


def packet(db, identity, max_chars=18000, include_candidates=False, policy=None, glossary=None):
    if not 3000 <= max_chars <= 100000:
        raise ValueError('max_chars must be between 3000 and 100000')
    row = occurrence(db, identity)
    policy = policy or json.loads((ROOT / 'context/translation_policy.json').read_text(encoding='utf-8'))
    glossary = glossary or json.loads((ROOT / 'context/glossary.json').read_text(encoding='utf-8'))
    facts, conflicts, candidate_facts = reviewed_fields(db, row)
    refs = [dict(r) for r in db.execute('''SELECT r.id AS reference_id,r.payload_offset,r.physical_ordinal,
              r.table_fqn,r.confidence,r.evidence_hex,e.id AS entity_id,e.fqn,e.namespace,e.guid,
              e.payload_sha256,e.payload_scope,e.object_offset,a.sh,a.ph,s.sha256 AS archive_sha256
              FROM ref_occurrences link JOIN string_refs r ON r.id=link.ref_id
              JOIN entities e ON e.id=r.entity_id JOIN assets a ON a.id=e.asset_id
              JOIN sources s ON s.id=a.source_id WHERE link.occurrence_id=?
              ORDER BY e.fqn,r.payload_offset LIMIT 12''', (row['id'],))]
    variants = [dict(r, variant=chr(r['variant']), variant_role=variant_role(r['variant']))
                for r in db.execute('''SELECT o.uid,o.variant,o.flag,t.text,o.text_sha256
                FROM occurrences o JOIN texts t ON t.sha256=o.text_sha256
                WHERE o.asset_id=? AND o.k1=? AND o.k2=? AND o.id<>? ORDER BY o.ordinal LIMIT 12''',
                (row['asset_id'], row['k1'], row['k2'], row['id']))]
    reference_count = db.execute('SELECT count(*) FROM ref_occurrences WHERE occurrence_id=?', (row['id'],)).fetchone()[0]
    variant_count = db.execute('SELECT count(*) FROM occurrences WHERE asset_id=? AND k1=? AND k2=? AND id<>?',
                               (row['asset_id'], row['k1'], row['k2'], row['id'])).fetchone()[0]
    relevant = [dict(source=entry['source'], status=entry['status'],
                     turkish=[form for form in glossary_targets(entry) if form['target']])
                for entry in glossary_matches(glossary['entries'], row['text'])]
    dialogues = any(r['namespace'] == 'cnv' for r in refs)
    from ui_context import context_for as ui_context_for, surface_for as ui_surface_for
    ui_refs,ui_ref_count=ui_context_for(db,row['id'])
    ui_surfaces,ui_surface_count=ui_surface_for(db,row['id'])
    from gamedata_context import context_for as gamedata_context_for
    gamedata_refs,gamedata_ref_count=gamedata_context_for(db,row['id'])
    unknown = [name for name in ('speaker', 'listener', 'quest', 'scene_summary', 'previous_lines', 'next_lines') if name not in facts]
    result = dict(schema_version=1, policy=policy, budget_max_chars=max_chars,
        target=dict(uid=row['uid'], source_text=row['text'], source_text_sha256=row['text_sha256'],
                    variant=chr(row['variant']), variant_role=variant_role(row['variant']),
                    flag=row['flag'], k1=row['k1'], k2=row['k2'],
                    protected=json.loads(row['protected_json'])),
        source=dict(archive_sha256=row['archive_sha256'], sh=f"{row['sh']:08x}",
                    ph=f"{row['ph']:08x}", internal_path=row['internal_path'], record_ordinal=row['ordinal']),
        verified=dict(binary_references=refs, sibling_variants=variants, reviewed_facts=facts,
                      ui_localization_references=ui_refs, ui_surface_tables=ui_surfaces,
                      gamedata_references=gamedata_refs),
        available_ui_reference_count=ui_ref_count,
        available_ui_surface_count=ui_surface_count,
        available_gamedata_reference_count=gamedata_ref_count,
        available_reference_count=reference_count, available_sibling_variant_count=variant_count,
        unknown=unknown, conflicts=conflicts,
        chronology='unknown; physical_ordinal is a byte-storage position, not a previous/next relationship',
        glossary_approved=[g for g in relevant if g['status'] == 'approved'],
        glossary_suggestions=[g for g in relevant if g['status'] != 'approved'],
        readiness='needs_context_review' if conflicts or (dialogues and unknown) or not refs and not facts and not ui_refs and not gamedata_refs and not ui_surfaces else 'available_context',
        candidates_included=include_candidates)
    from conversation_context import context_for
    graph = context_for(db, row['id'])
    if graph:
        result['verified']['conversation_graph'] = graph
        # The measured letter meanings apply once a dialogue graph reaches this
        # record, so the roles are restated with that known.
        result['target']['variant_role'] = variant_role(row['variant'], dialogue=True)
        for sibling in result['verified']['sibling_variants']:
            sibling['variant_role'] = variant_role(sibling['variant'], dialogue=True)
        # Whether a player response has its own short on-screen label decides
        # whether this text also has to fit that label. Every player line has a
        # P row but 17,448 of them are empty, and an empty row is not a label,
        # so only rows that actually carry text count.
        letters = ({chr(row['variant'])} if row['text'] else set()) \
            | {v['variant'] for v in variants if v['text']}
        result['target']['player_response_label'] = label_pairing(
            letters, any(g['speaker_role'] == 'player' for g in graph))
        if all(g['speaker_role'] != 'unknown' for g in graph):
            result['unknown'] = [key for key in result['unknown'] if key != 'speaker']
        if all(g['listener_guid'] for g in graph):
            result['unknown'] = [key for key in result['unknown'] if key != 'listener']
        result['chronology'] = 'Explicit possible graph paths; runtime conditions and the selected branch remain unevaluated.'
        if not conflicts and all(g['speaker_role'] != 'unknown' for g in graph):
            result['readiness'] = 'available_structural_context'
    if include_candidates:
        actors = []
        seen = set()
        for ref in refs:
            for actor in db.execute('''SELECT c.guid,c.payload_offset,e.fqn,e.namespace FROM actor_candidates c
                          LEFT JOIN entities e ON e.guid=c.guid AND e.namespace='npc' WHERE c.ref_id=?
                          ORDER BY c.payload_offset,e.fqn LIMIT 32''', (ref['reference_id'],)):
                key = actor['guid'], actor['fqn']
                if key not in seen:
                    seen.add(key)
                    actors.append(dict(actor))
        result['candidate_observations'] = dict(facts=candidate_facts, npc_references_near_text=actors,
                                               warning='Not established speakers, listeners, or chronology.')
    # Bounded related lines from the same explicitly referenced object. They
    # are useful vocabulary samples, never asserted predecessors/successors.
    result['related_same_object_lines'] = []
    for ref in refs[:1]:
        related = db.execute('''SELECT o.uid,t.text,r.physical_ordinal FROM string_refs r
                JOIN ref_occurrences l ON l.ref_id=r.id JOIN occurrences o ON o.id=l.occurrence_id
                JOIN texts t ON t.sha256=o.text_sha256 WHERE r.entity_id=? AND o.id<>?
                AND o.byte_length>0 ORDER BY abs(r.physical_ordinal-?),r.id,o.id LIMIT 6''',
                (ref['entity_id'], row['id'], ref['physical_ordinal'])).fetchall()
        for sample in related:
            result['related_same_object_lines'].append(dict(sample))
    # Do not silently truncate source, protected tokens or evidence. Optional
    # vocabulary examples/variants may be omitted with explicit bookkeeping.
    if reference_count > len(refs):
        # The packet can only carry a bounded reference list. Naming every
        # namespace that references this text lets the gate see whether the
        # omitted ones could be a different kind of usage or only more of the
        # same. Added only when something is actually omitted, so packets with a
        # complete list are unchanged.
        result['reference_namespaces'] = dict(
            included=sorted({r['namespace'] for r in refs if r.get('namespace')}),
            across_all_references=[r[0] for r in db.execute(
                '''SELECT DISTINCT e.namespace FROM ref_occurrences link
                   JOIN string_refs r ON r.id=link.ref_id JOIN entities e ON e.id=r.entity_id
                   WHERE link.occurrence_id=? ORDER BY e.namespace''', (row['id'],))])
    result['omitted_optional_context'] = max(0, reference_count - len(refs)) + max(0, variant_count - len(variants))
    from context_ready import assess
    result['production_context_gate'] = assess(result)
    def trim_scene(key):
        for node in result['verified'].get('conversation_graph', []):
            if node.get(key):
                node[key].pop()
                node[key + '_truncated'] = True
                return True
        return False

    while len(json.dumps(result, ensure_ascii=False, indent=2)) + 120 > max_chars:
        if result['related_same_object_lines']:
            result['related_same_object_lines'].pop()
        elif result.get('candidate_observations', {}).get('npc_references_near_text'):
            result['candidate_observations']['npc_references_near_text'].pop()
        elif trim_scene('node_quest_step_references') or trim_scene('declared_participants')                 or trim_scene('node_transactions'):
            pass
        elif result['verified']['sibling_variants']:
            result['verified']['sibling_variants'].pop()
        else:
            raise ValueError('Target and mandatory context exceed budget; request a larger packet')
        result['omitted_optional_context'] += 1
    result['context_sha256'] = canonical_hash(result)
    return result


def validate_response(context, response):
    errors = []
    unsigned = dict(context)
    stored_hash = unsigned.pop('context_sha256', None)
    if canonical_hash(unsigned) != stored_hash:
        errors.append('packet_fingerprint_mismatch')
    target = context['target']
    for field, expected in [('uid', target['uid']), ('source_text_sha256', target['source_text_sha256']),
                            ('context_sha256', stored_hash)]:
        if response.get(field) != expected:
            errors.append(field + '_mismatch')
    errors.extend(validate_translation(target['source_text'], response.get('translation')))
    if not isinstance(response.get('uncertainties'), list):
        errors.append('uncertainties_must_be_list')
    gate = context.get('production_context_gate')
    review = context['readiness'] == 'needs_context_review' or bool(gate and not gate['eligible']) or bool(response.get('uncertainties'))
    return dict(valid=not errors, errors=errors, requires_context_review=review)


def accept_response(db, context, response, archive=None):
    result = validate_response(context, response)
    if not result['valid']:
        raise ValueError('Invalid translation response: ' + ', '.join(result['errors']))
    current = packet(db, context['target']['uid'], context['budget_max_chars'], context['candidates_included'])
    if current['context_sha256'] != context['context_sha256']:
        raise ValueError('Context/policy/glossary changed since packet creation; regenerate the packet')
    row = occurrence(db, context['target']['uid'])
    status = 'draft_context_review' if result['requires_context_review'] else 'draft_language_review'
    # Archive the packet before writing the translation. The context_sha256 says
    # which context was used; only the packet says what it contained, and losing
    # it costs the ability to tell a bad translation from a bad briefing. If this
    # raises, nothing is accepted.
    from packet_archive import store
    store(context, archive)
    with db:
        db.execute('''INSERT INTO translations(occurrence_id,source_text_sha256,context_sha256,target_text,status,origin)
                      VALUES(?,?,?,?,?,?) ON CONFLICT(occurrence_id,source_text_sha256,origin)
                      DO UPDATE SET target_text=excluded.target_text,status=excluded.status''',
                   (row['id'], row['text_sha256'], context['context_sha256'], response['translation'], status,
                    'packet:' + context['context_sha256']))
    return dict(saved=True, uid=row['uid'], status=status)


def import_facts(db, rows):
    allowed = {'speaker', 'listener', 'quest', 'scene_summary', 'previous_lines', 'next_lines',
               'role', 'ui_surface', 'conditions', 'gender', 'location',
               # A root label table (qst.stb, npc.stb, abl.stb ...) whose family a
               # named reviewer signed off. Separate from ui_surface on purpose:
               # these records are not an interface surface, they are labels the
               # client resolves in code.
               'client_label_family'}
    with db:
        for fact in rows:
            row = occurrence(db, fact['uid'])
            if fact['source_text_sha256'] != row['text_sha256']:
                raise ValueError('Stale context annotation; source hash differs')
            if fact['field'] not in allowed or fact['confidence'] not in ('reviewed', 'candidate'):
                raise ValueError('Invalid fact field/confidence; parser-verified status cannot be imported')
            if not fact['evidence'].strip():
                raise ValueError('Context evidence is required')
            if fact['field'] in ('previous_lines', 'next_lines'):
                if not isinstance(fact['value'], list):
                    raise ValueError('Graph relations must be a list of occurrence UIDs')
                for uid in fact['value']:
                    occurrence(db, uid)
            db.execute('''INSERT INTO facts(occurrence_id,field,value_json,confidence,evidence,source_text_sha256)
                       VALUES(?,?,?,?,?,?) ON CONFLICT(occurrence_id,field,value_json,evidence)
                       DO UPDATE SET confidence=CASE WHEN excluded.confidence='reviewed' THEN 'reviewed' ELSE facts.confidence END''',
                       (row['id'], fact['field'], json.dumps(fact['value'], ensure_ascii=False, sort_keys=True),
                                               fact['confidence'], fact['evidence'], row['text_sha256']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('stats')
    search_parser = commands.add_parser('search')
    search_parser.add_argument('text')
    search_parser.add_argument('--limit', type=int, default=20)
    packet_parser = commands.add_parser('packet')
    packet_parser.add_argument('identity')
    packet_parser.add_argument('--out', type=Path, required=True)
    packet_parser.add_argument('--max-chars', type=int, default=18000)
    packet_parser.add_argument('--include-candidates', action='store_true')
    check = commands.add_parser('validate')
    check.add_argument('packet', type=Path)
    check.add_argument('response', type=Path)
    accept = commands.add_parser('accept')
    accept.add_argument('packet', type=Path)
    accept.add_argument('response', type=Path)
    facts = commands.add_parser('import-facts')
    facts.add_argument('json_file', type=Path)
    args = parser.parse_args()
    if args.command == 'validate':
        result = validate_response(json.loads(args.packet.read_text(encoding='utf-8')),
                                   json.loads(args.response.read_text(encoding='utf-8')))
    else:
        db = connect(args.db, writable=args.command in ('import-facts', 'accept'))
        try:
            if args.command == 'stats':
                result = summary(db)
            elif args.command == 'search':
                result = search(db, args.text, args.limit)
            elif args.command == 'packet':
                result = packet(db, args.identity, args.max_chars, args.include_candidates)
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
                result = dict(path=str(args.out.resolve()), uid=result['target']['uid'],
                              context_sha256=result['context_sha256'], readiness=result['readiness'])
            elif args.command == 'import-facts':
                rows = json.loads(args.json_file.read_text(encoding='utf-8'))
                import_facts(db, rows)
                result = dict(imported=len(rows))
            elif args.command == 'accept':
                result = accept_response(db, json.loads(args.packet.read_text(encoding='utf-8')),
                                         json.loads(args.response.read_text(encoding='utf-8')))
        finally:
            db.close()
    print(json.dumps(result, ensure_ascii=True, indent=2))
    if args.command == 'validate' and not result['valid']:
        raise SystemExit(1)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, sqlite3.Error) as error:
        raise SystemExit(f'ERROR: {error}') from error
