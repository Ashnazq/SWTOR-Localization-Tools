"""Check relational invariants and replay evidence from the original archives."""
import argparse
import hashlib
import json
from pathlib import Path

from context_binary import objects, string_references, stb_records
from context_build import DEFAULT_DB
from context_query import connect
from ftsig import hashlittle2
from myp import Myp
from signature_audit import sha256_file


def audit(db, samples=24):
    if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
        raise ValueError('SQLite integrity failure')
    if db.execute('PRAGMA foreign_key_check').fetchone():
        raise ValueError('Foreign-key failure')
    wrong_links = db.execute('''SELECT count(*) FROM ref_occurrences l
        JOIN string_refs r ON r.id=l.ref_id JOIN occurrences o ON o.id=l.occurrence_id
        WHERE r.target_asset_id<>o.asset_id OR r.k1<>o.k1 OR r.k2<>o.k2 OR r.status<>'resolved' ''').fetchone()[0]
    if wrong_links:
        raise ValueError('Cross-linked STB identity')
    paths_checked = 0
    for row in db.execute('SELECT sh,ph,internal_path FROM assets WHERE internal_path IS NOT NULL'):
        if hashlittle2(row['internal_path'].encode('ascii')) != (row['sh'], row['ph']):
            raise ValueError('STB path hash mismatch')
        paths_checked += 1
    handles, maps, bodies, checked = {}, {}, {}, []
    try:
        for row in db.execute('SELECT * FROM sources'):
            if sha256_file(row['path']) != row['sha256']:
                raise ValueError('Context source archive changed')
            archive = Myp(row['path'])
            handles[row['id']] = archive
            maps[row['id']] = {(e['sh'], e['ph']): e for e in archive.entries}

        def body_for(asset_id):
            if asset_id not in bodies:
                asset = db.execute('SELECT * FROM assets WHERE id=?', (asset_id,)).fetchone()
                entry = maps[asset['source_id']][asset['sh'], asset['ph']]
                body = handles[asset['source_id']].read(entry)
                if hashlib.sha256(body).hexdigest() != asset['content_sha256']:
                    raise ValueError('Asset content hash mismatch')
                bodies[asset_id] = body
            return bodies[asset_id]

        total = db.execute('SELECT count(*) FROM string_refs').fetchone()[0]
        step = max(1, total // max(1, samples))
        refs = db.execute('''SELECT r.*,e.asset_id,e.object_offset,e.payload_scope,e.payload_sha256,e.fqn
             FROM string_refs r JOIN entities e ON e.id=r.entity_id WHERE r.id%?=1 OR r.id=1
             ORDER BY r.id LIMIT ?''', (step, samples)).fetchall()
        for ref in refs:
            source = body_for(ref['asset_id'])
            if ref['payload_scope'] == 'archive_payload':
                payload = source
            else:
                obj = next(obj for obj in objects(source) if obj['offset'] == ref['object_offset'])
                if obj['fqn'] != ref['fqn']:
                    raise ValueError('Object identity mismatch')
                payload = obj['payload']
            if hashlib.sha256(payload).hexdigest() != ref['payload_sha256']:
                raise ValueError('Object payload hash mismatch')
            evidence = bytes.fromhex(ref['evidence_hex'])
            offset = ref['payload_offset']
            if payload[offset:offset + len(evidence)] != evidence:
                raise ValueError('Reference evidence is not present at source offset')
            decoded = list(string_references(evidence))
            if len(decoded) != 1 or (decoded[0]['k1'], decoded[0]['k2'], decoded[0]['table_fqn']) != (ref['k1'], ref['k2'], ref['table_fqn']):
                raise ValueError('Reference evidence decoded differently')
            linked = db.execute('''SELECT o.*,t.text FROM ref_occurrences l
                     JOIN occurrences o ON o.id=l.occurrence_id JOIN texts t ON t.sha256=o.text_sha256
                     WHERE l.ref_id=? ORDER BY o.ordinal''', (ref['id'],)).fetchall()
            if linked:
                expected = {r[0]: r for r in stb_records(body_for(linked[0]['asset_id']))}
                for row in linked:
                    record = expected[row['ordinal']]
                    if (record[1], record[2], record[3], record[4], record[-1]) != (row['k1'], row['k2'], row['variant'], row['flag'], row['text']):
                        raise ValueError('Linked occurrence differs from original STB record')
            checked.append(dict(ref_id=ref['id'], fqn=ref['fqn'], status=ref['status'], matched_variants=len(linked)))
        return dict(database_integrity='ok', foreign_keys='ok', mismatched_links=wrong_links,
                    hash_resolved_paths_checked=paths_checked, source_archives_checked=len(handles),
                    evidence_replayed=len(checked), samples=checked)
    finally:
        for archive in handles.values():
            archive.f.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DEFAULT_DB)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    db = connect(args.db)
    try:
        result = audit(db)
        encoded = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
        if args.out:
            args.out.write_text(encoded, encoding='utf-8')
        print(json.dumps(result, ensure_ascii=True, indent=2))
    finally:
        db.close()
