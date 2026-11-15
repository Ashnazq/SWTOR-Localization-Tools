"""Build a provenance-aware SQLite context index without changing game files."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import time

from context_binary import objects, stb_records, string_references, mentions, text_hash
from context_rules import protected
from ftsig import hashlittle2
from myp import Myp
from signature_audit import GAME, sha256_file

ROOT = GAME / 'TurkceYama'
DEFAULT_DB = ROOT / 'context/context.sqlite'
SCHEMA = ROOT / 'context/schema.sql'
ENGLISH = ROOT / 'backup/swtor_en-us_global_1.tor.orig'
GLOBAL = GAME / 'Assets/swtor_main_global_1.tor'
EXPECTED_ENGLISH = 'e317153b93b4c6bfcdcf2c595a4690e2a687bffee90b982fda533a99b8474173'


def summary(db):
    query = lambda sql: db.execute(sql).fetchone()[0]
    result = dict(
        assets=query('SELECT count(*) FROM assets'),
        stb_assets=query("SELECT count(*) FROM assets a JOIN sources s ON s.id=a.source_id WHERE s.kind='english'"),
        records=query('SELECT count(*) FROM occurrences'),
        nonempty_records=query("SELECT count(*) FROM occurrences o JOIN texts t ON t.sha256=o.text_sha256 WHERE t.text<>''"),
        unique_nonempty_texts=query("SELECT count(*) FROM texts WHERE text<>''"),
        entities=query('SELECT count(*) FROM entities'),
        conversations=query("SELECT count(*) FROM entities WHERE namespace='cnv'"),
        string_references=query('SELECT count(*) FROM string_refs'),
        resolved_references=query("SELECT count(*) FROM string_refs WHERE status='resolved'"),
        nonempty_records_with_binary_context=query("SELECT count(DISTINCT r.occurrence_id) FROM ref_occurrences r JOIN occurrences o ON o.id=r.occurrence_id WHERE o.byte_length>0"),
        unresolved_references=query("SELECT count(*) FROM string_refs WHERE status<>'resolved'"),
        actor_candidates=query('SELECT count(*) FROM actor_candidates'),
        actor_candidates_resolving_to_npc=query("SELECT count(*) FROM actor_candidates a WHERE EXISTS(SELECT 1 FROM entities e WHERE e.guid=a.guid AND e.namespace='npc')"),
        typed_fqn_mentions=query('SELECT count(*) FROM mentions'),
        reviewed_facts=query("SELECT count(*) FROM facts WHERE confidence='reviewed'"),
        issues=query('SELECT count(*) FROM issues'),
        verified_dialogue_edges=0,
        limitations=['Physical storage order is not dialogue flow.',
                     'Actor candidates are not confirmed speakers or listeners.',
                     'Repeated English text is not a shared translation identity.'])
    result['nonempty_records_without_binary_context'] = result['nonempty_records'] - result['nonempty_records_with_binary_context']
    result['nonempty_binary_context_coverage_percent'] = round(100 * result['nonempty_records_with_binary_context'] / max(1, result['nonempty_records']), 4)
    result['reference_status_counts'] = dict(db.execute('SELECT status,count(*) FROM string_refs GROUP BY status'))
    result['entity_namespace_counts'] = dict(db.execute('SELECT namespace,count(*) FROM entities GROUP BY namespace'))
    result['reviewed_graph_assertions'] = query("SELECT count(*) FROM facts WHERE field IN ('previous_lines','next_lines') AND confidence='reviewed'")
    if query("SELECT count(*) FROM sqlite_master WHERE name='conversation_graphs'"):
        result['verified_conversation_graphs'] = query('SELECT count(*) FROM conversation_graphs')
        result['verified_dialogue_edges'] = query('SELECT count(*) FROM conversation_edges')
        result['records_with_verified_graph'] = query('SELECT count(DISTINCT occurrence_id) FROM conversation_node_texts')
    return result


def add_asset(db, source_id, entry, body):
    return db.execute('INSERT INTO assets(source_id,sh,ph,data_offset,compressed_size,uncompressed_size,content_sha256) VALUES(?,?,?,?,?,?,?)',
                      (source_id, entry['sh'], entry['ph'], entry['off'], entry['csize'], entry['usize'],
                       hashlib.sha256(body).hexdigest())).lastrowid


def build(path=DEFAULT_DB, english=ENGLISH, global_archive=GLOBAL):
    path, english, global_archive = Path(path), Path(english), Path(global_archive)
    if path.exists():
        raise ValueError('Context database exists. Use a new --db path to preserve reviews/translations.')
    if english.resolve() == (GAME / 'Assets/swtor_en-us_global_1.tor').resolve():
        raise ValueError('Use an English original, not the installed translated archive')
    en_sha, global_sha = sha256_file(english), sha256_file(global_archive)
    if english == ENGLISH and en_sha != EXPECTED_ENGLISH:
        raise ValueError('English backup version mismatch')
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f'.building-{os.getpid()}')
    if temporary.exists():
        raise ValueError('Build staging file already exists')
    db = sqlite3.connect(temporary)
    try:
        db.executescript(SCHEMA.read_text(encoding='utf-8'))
        db.execute('PRAGMA journal_mode=DELETE')
        db.execute('PRAGMA synchronous=NORMAL')
        db.execute('PRAGMA cache_size=-65536')
        for key, value in dict(schema_version=1, created_utc=datetime.now(timezone.utc).isoformat(),
                               english_sha256=en_sha, global_sha256=global_sha,
                               dialogue_order_policy='unknown_until_explicit_graph_evidence').items():
            db.execute('INSERT INTO meta VALUES(?,?)', (key, json.dumps(value)))
        source_en = db.execute('INSERT INTO sources(path,sha256,kind) VALUES(?,?,?)',
                               (str(english.resolve()), en_sha, 'english')).lastrowid
        source_global = db.execute('INSERT INTO sources(path,sha256,kind) VALUES(?,?,?)',
                                   (str(global_archive.resolve()), global_sha, 'gom')).lastrowid
        archive = Myp(str(english))
        assets, known_texts, total = {}, set(), 0
        timer = time.monotonic()
        try:
            for index, entry in enumerate(archive.entries):
                body = archive.read(entry)
                if body[:3] != b'\x01\0\0':
                    continue
                if len(body) < 7 or 7 + struct.unpack_from('<I', body, 3)[0] * 26 > len(body):
                    db.execute('INSERT INTO issues(stage,payload_offset,message) VALUES(?,?,?)',
                               ('non_stb_english_entry', 0, f"{entry['sh']:08x}:{entry['ph']:08x}: version-like prefix but no STB table"))
                    continue
                asset_id = add_asset(db, source_en, entry, body)
                assets[(entry['sh'], entry['ph'])] = asset_id
                text_rows, rows = [], []
                for ordinal, k1, k2, variant, flag, offset, size, text in stb_records(body):
                    digest = text_hash(text)
                    if digest not in known_texts:
                        text_rows.append((digest, text, json.dumps(protected(text), ensure_ascii=False)))
                        known_texts.add(digest)
                    uid = f"{entry['sh']:08x}:{entry['ph']:08x}:{k1}:{k2}:{variant}:{flag}:{ordinal}"
                    rows.append((uid, asset_id, ordinal, k1, k2, variant, flag, digest, offset, size))
                db.executemany('INSERT INTO texts VALUES(?,?,?)', text_rows)
                db.executemany('INSERT INTO occurrences(uid,asset_id,ordinal,k1,k2,variant,flag,text_sha256,byte_offset,byte_length) VALUES(?,?,?,?,?,?,?,?,?,?)', rows)
                total += len(rows)
                if time.monotonic() - timer > 4:
                    print(f'English index: {index+1}/{len(archive.entries)} assets; {total} records', flush=True)
                    db.commit()
                    timer = time.monotonic()
        finally:
            archive.f.close()
        db.commit()
        print(f'English complete: {total} records, {len(known_texts)} unique texts (including empty)', flush=True)
        archive = Myp(str(global_archive))
        entity_count = ref_count = 0
        timer = time.monotonic()
        try:
            for index, entry in enumerate(archive.entries):
                body = archive.read(entry)
                if body[:4] not in (b'PROT', b'PBUK'):
                    continue
                asset_id = add_asset(db, source_global, entry, body)
                errors = []
                for obj in objects(body, errors):
                    entity_id = db.execute('INSERT INTO entities(asset_id,object_offset,guid,fqn,namespace,payload_sha256,payload_scope) VALUES(?,?,?,?,?,?,?)',
                                           (asset_id, obj['offset'], obj['guid'], obj['fqn'], obj['fqn'].split('.')[0],
                                            hashlib.sha256(obj['payload']).hexdigest(), obj['scope'])).lastrowid
                    entity_count += 1
                    payload = obj['payload']
                    ref_errors = []
                    for ref in string_references(payload, ref_errors):
                        internal_path = '/resources/en-us/' + ref['table_fqn'].replace('.', '/') + '.stb'
                        target = assets.get(hashlittle2(internal_path.encode('ascii')))
                        if target:
                            existing = db.execute('SELECT internal_path FROM assets WHERE id=?', (target,)).fetchone()[0]
                            if existing and existing != internal_path:
                                raise ValueError('Conflicting hash-resolved STB paths')
                            db.execute('UPDATE assets SET internal_path=?,path_evidence=? WHERE id=?',
                                       (internal_path, 'typed_table_fqn + lookup3 path hash', target))
                        ref_id = db.execute('INSERT INTO string_refs(entity_id,payload_offset,physical_ordinal,k1,k2,table_fqn,target_asset_id,status,evidence_hex) VALUES(?,?,?,?,?,?,?,?,?)',
                                            (entity_id, ref['offset'], ref['ordinal'], ref['k1'], ref['k2'], ref['table_fqn'],
                                             target, 'table_found' if target else 'missing_table', ref['evidence_hex'])).lastrowid
                        db.executemany('INSERT INTO actor_candidates VALUES(?,?,?)',
                                       [(ref_id, offset, guid) for offset, guid in ref['actor_candidates']])
                        ref_count += 1
                    # References are structured; arbitrary typed mentions have no
                    # speaker/quest/parent-child semantics attached to them.
                    db.executemany('INSERT INTO mentions(entity_id,payload_offset,target_fqn) VALUES(?,?,?)',
                                   [(entity_id, offset, fqn) for offset, fqn in mentions(payload)])
                    db.executemany('INSERT INTO issues(stage,asset_id,payload_offset,message) VALUES(?,?,?,?)',
                                   [('string_reference', asset_id, offset, f"{obj['fqn']}: {message}") for offset, message in ref_errors])
                db.executemany('INSERT INTO issues(stage,asset_id,payload_offset,message) VALUES(?,?,?,?)',
                               [('object', asset_id, offset, message) for offset, message in errors])
                if time.monotonic() - timer > 4:
                    print(f'GOM index: {index+1}/{len(archive.entries)} assets; {entity_count} objects, {ref_count} string refs', flush=True)
                    db.commit()
                    timer = time.monotonic()
        finally:
            archive.f.close()
        print('Resolving exact STB keys and building full-text search...', flush=True)
        db.execute('INSERT INTO ref_occurrences SELECT r.id,o.id FROM string_refs r JOIN occurrences o ON o.asset_id=r.target_asset_id AND o.k1=r.k1 AND o.k2=r.k2')
        db.execute("UPDATE string_refs SET status=CASE WHEN EXISTS(SELECT 1 FROM ref_occurrences x WHERE x.ref_id=string_refs.id) THEN 'resolved' WHEN target_asset_id IS NOT NULL THEN 'table_found_missing_key' ELSE 'missing_table' END")
        import_pilot(db)
        db.execute("INSERT INTO text_search(text_search) VALUES('rebuild')")
        result = summary(db)
        db.execute('INSERT INTO meta VALUES(?,?)', ('build_summary', json.dumps(result)))
        db.commit()
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('Database integrity check failed')
        # Detect a concurrent game update; provenance cannot silently drift.
        if sha256_file(english) != en_sha or sha256_file(global_archive) != global_sha:
            raise ValueError('Source archive changed while indexing; refusing inconsistent database')
        db.close()
        if path.exists():
            raise ValueError('Output database appeared during build')
        os.replace(temporary, path)
        path.with_suffix('.summary.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        return result
    except BaseException:
        db.close()
        temporary.unlink(missing_ok=True)
        raise


def import_pilot(db):
    asset = db.execute('SELECT id FROM assets WHERE sh=? AND ph=? AND source_id IN (SELECT id FROM sources WHERE kind=?)',
                       (0xF6BA8263, 0x67E36C69, 'english')).fetchone()
    if not asset:
        return
    for row in json.loads((ROOT / 'pilot_tr.json').read_text(encoding='utf-8')):
        matches = db.execute('SELECT o.id,o.text_sha256,t.text FROM occurrences o JOIN texts t ON t.sha256=o.text_sha256 WHERE o.asset_id=? AND o.k1=? AND o.k2=? AND o.variant=? AND o.flag=?',
                             (asset[0], *row['key'])).fetchall()
        if len(matches) != 1 or matches[0][2] != row['source']:
            raise ValueError('Pilot translation source/identity mismatch')
        oid, digest, _ = matches[0]
        db.execute('INSERT INTO translations(occurrence_id,source_text_sha256,target_text,status,origin) VALUES(?,?,?,?,?)',
                   (oid, digest, row['target'], 'render_verified_not_language_reviewed', 'pilot_tr.json'))
        db.execute('INSERT INTO facts(occurrence_id,field,value_json,confidence,evidence,source_text_sha256) VALUES(?,?,?,?,?,?)',
                   (oid, 'ui_surface', json.dumps('HUD/ESC menus'), 'reviewed',
                    'Pilot target table and user-provided in-game screenshots, 2026-11-03', digest))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    print(json.dumps(build(args.db), indent=2, ensure_ascii=True))
