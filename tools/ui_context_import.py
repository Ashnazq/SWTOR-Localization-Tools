"""Import independently replayed Scaleform localization-reference evidence."""
import hashlib
import json
import struct
import zlib
from collections import Counter

from context_build import DEFAULT_DB, ROOT
from context_query import connect
from ftsig import hashlittle2
from gfx_context_scan import SOURCE, LOC, movie_body
from myp import Myp
from signature_audit import sha256_file
from turkish_fonts import unpack_movie

SCHEMA='''
CREATE TABLE IF NOT EXISTS ui_text_refs(
 id INTEGER PRIMARY KEY, movie_asset_id INTEGER NOT NULL REFERENCES assets,
 expanded_body_sha256 TEXT NOT NULL, expanded_body_offset INTEGER NOT NULL,
 literal TEXT NOT NULL, table_token TEXT NOT NULL, k1 INTEGER NOT NULL,
 target_asset_id INTEGER REFERENCES assets, status TEXT NOT NULL,
 candidate_paths_json TEXT NOT NULL, UNIQUE(movie_asset_id,expanded_body_offset));
CREATE TABLE IF NOT EXISTS ui_ref_occurrences(
 ref_id INTEGER NOT NULL REFERENCES ui_text_refs, occurrence_id INTEGER NOT NULL REFERENCES occurrences,
 PRIMARY KEY(ref_id,occurrence_id));
CREATE INDEX IF NOT EXISTS ui_ref_by_occurrence ON ui_ref_occurrences(occurrence_id);
CREATE TABLE IF NOT EXISTS ui_surface_tables(
 table_asset_id INTEGER NOT NULL REFERENCES assets,
 movie_asset_id INTEGER NOT NULL REFERENCES assets,
 resolved_references INTEGER NOT NULL, evidence_offset INTEGER NOT NULL,
 literal TEXT NOT NULL, expanded_body_sha256 TEXT NOT NULL,
 PRIMARY KEY(table_asset_id,movie_asset_id));
CREATE INDEX IF NOT EXISTS ui_surface_by_table ON ui_surface_tables(table_asset_id);
'''


def import_ui():
    rows=[json.loads(line) for line in (ROOT/'out/gfx_localization_evidence.jsonl').read_text(encoding='utf-8').splitlines()]
    if not rows:raise ValueError('No UI evidence to import')
    expected=rows[0]['source_sha256']
    if any(r['source_sha256']!=expected for r in rows) or sha256_file(SOURCE)!=expected:
        raise ValueError('UI source evidence is stale')
    archive=Myp(str(SOURCE));entries={(e['sh'],e['ph']):e for e in archive.entries}
    db=connect(DEFAULT_DB,writable=True)
    try:
        db.execute('PRAGMA busy_timeout=60000')
        db.executescript(SCHEMA)
        assets={(r['sh'],r['ph']):dict(r) for r in db.execute('''SELECT a.* FROM assets a JOIN sources s ON s.id=a.source_id WHERE s.kind='english' ''')}
        paths={};matched={};statuses=Counter();linked=set();ref_count=0
        for name in {ref['table_token'] for row in rows for ref in row['references']}:
            candidates=[]
            for prefix in ('','gui/','sys/','ui/','client/','interface/'):
                path='/resources/en-us/str/'+prefix+name.replace('.','/')+'.stb'
                key=hashlittle2(path.encode('ascii'))
                if key in assets:
                    candidates.append((path,assets[key]['id']))
                    matched[path]=assets[key]['id']
            paths[name]=candidates
        with db:
            source=db.execute('SELECT id,sha256 FROM sources WHERE path=?',(str(SOURCE),)).fetchall()
            if source:
                if len(source)!=1 or source[0]['sha256']!=expected:raise ValueError('UI source version changed')
                sid=source[0]['id']
            else:sid=db.execute('INSERT INTO sources(path,sha256,kind) VALUES(?,?,?)',(str(SOURCE),expected,'scaleform')).lastrowid
            for path,aid in matched.items():
                old=db.execute('SELECT internal_path FROM assets WHERE id=?',(aid,)).fetchone()[0]
                if old is not None and old!=path:raise ValueError('Conflicting path-hash identity')
                db.execute('UPDATE assets SET internal_path=?,path_evidence=? WHERE id=?',(path,'Scaleform table token candidate; complete 64-bit path hash matches original archive',aid))
            for row in rows:
                entry=entries[row['sh'],row['ph']];data=archive.read(entry)
                if hashlib.sha256(data).hexdigest()!=row['body_sha256']:raise ValueError('Movie source differs')
                body=movie_body(data)
                if hashlib.sha256(body).hexdigest()!=row['expanded_movie_body_sha256']:raise ValueError('Expanded movie differs')
                aid=db.execute('SELECT id FROM assets WHERE source_id=? AND sh=? AND ph=?',(sid,row['sh'],row['ph'])).fetchone()
                if aid:aid=aid[0]
                else:aid=db.execute('''INSERT INTO assets(source_id,sh,ph,data_offset,compressed_size,uncompressed_size,content_sha256)
                    VALUES(?,?,?,?,?,?,?)''',(sid,row['sh'],row['ph'],entry['off'],entry['csize'],entry['usize'],row['body_sha256'])).lastrowid
                actual=[{'k1':int(m[1]),'table_token':m[2].decode('ascii'),'expanded_body_offset':m.start(),'literal':m.group().decode('ascii')} for m in LOC.finditer(body)]
                if actual!=row['references']:raise ValueError('Localization references fail byte replay')
                for ref in actual:
                    declared=paths[ref['table_token']];candidates=declared;target=None;occ=[];resolution='resolved'
                    if len(candidates)>1:
                        # A token that matches several candidate paths can still be
                        # settled by the key: if exactly one candidate actually holds
                        # this k1, that path is forced by the reference itself.
                        holders=[c for c in candidates if db.execute(
                            'SELECT 1 FROM occurrences WHERE asset_id=? AND k1=? AND variant=65 LIMIT 1',
                            (c[1],ref['k1'])).fetchone()]
                        if len(holders)==1:candidates=holders;resolution='resolved_by_key_membership'
                    if len(candidates)!=1:status='ambiguous_table_path' if candidates else 'table_path_missing'
                    else:
                        target=candidates[0][1]
                        occ=db.execute('SELECT id,k2 FROM occurrences WHERE asset_id=? AND k1=? AND variant=65',(target,ref['k1'])).fetchall()
                        if not occ:status='table_found_missing_key'
                        elif len({r['k2'] for r in occ})!=1:status='ambiguous_key_namespace';occ=[]
                        else:status=resolution
                    db.execute('''INSERT INTO ui_text_refs(movie_asset_id,expanded_body_sha256,expanded_body_offset,literal,table_token,k1,target_asset_id,status,candidate_paths_json)
                        VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(movie_asset_id,expanded_body_offset) DO UPDATE SET
                        expanded_body_sha256=excluded.expanded_body_sha256,literal=excluded.literal,table_token=excluded.table_token,
                        k1=excluded.k1,target_asset_id=excluded.target_asset_id,status=excluded.status,candidate_paths_json=excluded.candidate_paths_json''',
                        (aid,row['expanded_movie_body_sha256'],ref['expanded_body_offset'],ref['literal'],ref['table_token'],ref['k1'],target,status,json.dumps([p for p,_ in declared])))
                    rid=db.execute('SELECT id FROM ui_text_refs WHERE movie_asset_id=? AND expanded_body_offset=?',(aid,ref['expanded_body_offset'])).fetchone()[0]
                    db.execute('DELETE FROM ui_ref_occurrences WHERE ref_id=?',(rid,))
                    if status in ('resolved','resolved_by_key_membership'):
                        db.executemany('INSERT INTO ui_ref_occurrences VALUES(?,?)',[(rid,o['id']) for o in occ])
                        linked.update(o['id'] for o in occ)
                    statuses[status]+=1;ref_count+=1
            # A movie that demonstrably reads a table is usage evidence for that
            # table's surface. It is coarser than a key-level reference and is
            # kept in its own table so the two are never confused.
            db.execute('DELETE FROM ui_surface_tables')
            db.execute('''INSERT INTO ui_surface_tables
                SELECT target_asset_id,movie_asset_id,count(*),min(expanded_body_offset),
                       min(literal),min(expanded_body_sha256) FROM ui_text_refs
                WHERE status IN ('resolved','resolved_by_key_membership') AND target_asset_id IS NOT NULL
                GROUP BY target_asset_id,movie_asset_id''')
        if sha256_file(SOURCE)!=expected:raise ValueError('UI source changed during import')
        surfaces=db.execute('SELECT count(*) FROM ui_surface_tables').fetchone()[0]
        surface_tables=db.execute('SELECT count(DISTINCT table_asset_id) FROM ui_surface_tables').fetchone()[0]
        surface_records=db.execute('''SELECT count(*) FROM occurrences o WHERE o.byte_length>0
            AND o.asset_id IN (SELECT table_asset_id FROM ui_surface_tables)''').fetchone()[0]
        report={'movies_replayed':len(rows),'literal_references_replayed':ref_count,'path_hashes_verified':len(matched),
                'statuses':dict(statuses),'distinct_occurrences_linked':len(linked),'source_sha256':expected,
                'surface_movie_table_pairs':surfaces,'surface_tables':surface_tables,
                'records_in_surface_tables':surface_records,
                'surface_evidence_is_table_level_not_key_level':True,
                'unused_page_bytes_excluded':True,'widget_semantics_inferred':False}
        (ROOT/'out/ui_context_import.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(report,ensure_ascii=True,indent=2),flush=True)
        return report
    finally:archive.f.close();db.close()


if __name__=='__main__':import_ui()
