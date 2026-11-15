"""Expand typed dialogue context across the indexed game, with source evidence.

Preserves translation/review records. A SQLite backup precedes the first run.
Unresolved STB references remain explicit and do not invalidate a sound graph.
Failures are persisted, resumable, and never converted into guessed edges.
"""
import argparse
from collections import Counter, deque
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from context_build import DEFAULT_DB, ROOT
from context_query import connect
from conversation_context import SCHEMA as GRAPH_SCHEMA
from conversation_graph import decode, field, numeric
from myp import Myp
from signature_audit import sha256_file

VERSION = 3
BACKUP = ROOT / 'backup/context_before_full_graphs.sqlite'
REPORT = ROOT / 'out/context_expansion.json'
SCHEMA = GRAPH_SCHEMA + '''
CREATE INDEX IF NOT EXISTS entity_namespace ON entities(namespace);
CREATE INDEX IF NOT EXISTS entity_actor_identity ON entities(guid,namespace,fqn);
CREATE TABLE IF NOT EXISTS conversation_scan_status(
 entity_id INTEGER PRIMARY KEY REFERENCES entities, parser_version INTEGER NOT NULL,
 payload_sha256 TEXT NOT NULL, status TEXT NOT NULL, error TEXT,
 nodes INTEGER NOT NULL DEFAULT 0, edges INTEGER NOT NULL DEFAULT 0,
 unresolved_text_refs INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS conversation_text_refs(
 entity_id INTEGER NOT NULL, node_id INTEGER NOT NULL, selector INTEGER,
 evidence_offset INTEGER NOT NULL, k1 INTEGER NOT NULL, k2 INTEGER NOT NULL,
 table_fqn TEXT NOT NULL, reference_id INTEGER, resolution_status TEXT NOT NULL,
 FOREIGN KEY(entity_id,node_id) REFERENCES conversation_nodes(entity_id,node_id),
 PRIMARY KEY(entity_id,node_id,evidence_offset));
CREATE TABLE IF NOT EXISTS conversation_node_details(
 entity_id INTEGER NOT NULL, node_id INTEGER NOT NULL,
 reachable_from_roots INTEGER NOT NULL, speaker_evidence TEXT NOT NULL,
 alignment TEXT, extra_fields_json TEXT NOT NULL,
 FOREIGN KEY(entity_id,node_id) REFERENCES conversation_nodes(entity_id,node_id),
 PRIMARY KEY(entity_id,node_id));
CREATE TABLE IF NOT EXISTS context_entity_links(
 source_entity_id INTEGER NOT NULL REFERENCES entities,
 target_entity_id INTEGER NOT NULL REFERENCES entities,
 evidence_offset INTEGER NOT NULL, kind TEXT NOT NULL,
 field_path TEXT NOT NULL, evidence_hex TEXT NOT NULL,
 PRIMARY KEY(source_entity_id,target_entity_id,evidence_offset,kind));
CREATE INDEX IF NOT EXISTS context_link_target ON context_entity_links(target_entity_id);
CREATE TABLE IF NOT EXISTS conversation_dangling_edges(
 entity_id INTEGER NOT NULL REFERENCES conversation_graphs,
 from_id INTEGER NOT NULL, to_id INTEGER NOT NULL, kind TEXT NOT NULL,
 PRIMARY KEY(entity_id,from_id,to_id,kind));
CREATE TABLE IF NOT EXISTS conversation_dangling_impact(
 entity_id INTEGER NOT NULL, node_id INTEGER NOT NULL,
 FOREIGN KEY(entity_id,node_id) REFERENCES conversation_nodes(entity_id,node_id),
 PRIMARY KEY(entity_id,node_id));
'''
# Tables derived from the graph by other tools. Their rows reference
# conversation_nodes, so a rescan must clear them before replacing the nodes.
DERIVED = ('conversation_node_transactions', 'conversation_node_quest_steps', 'conversation_node_quests',
           'conversation_speaker_identities', 'conversation_dangling_impact')


def utc():
    return datetime.now(timezone.utc).isoformat()


def compact(value, data, depth=0):
    """Retain typed field evidence without pretending unknown fields are guards."""
    result = {'kind': value.kind, 'offset': value.start, 'end': value.end}
    if value.kind in ('int', 'uint', 'class_ref', 'bool', 'enum', 'string', 'float', 'null'):
        result['value'] = value.value
    elif depth < 3:
        if value.kind == 'object':
            entries = value.value['fields']
            result['script_type'] = value.value['script_type']
            result['fields'] = [{'id': f'{fid:016x}', 'value': compact(v, data, depth + 1)} for fid, _, v in entries[:32]]
        elif value.kind in ('list', 'map'):
            entries = value.value
            result['entries'] = [{'key': key if isinstance(key, int) else compact(key, data, depth + 1),
                                  'value': compact(v, data, depth + 1)} for key, v in entries[:32]]
        else:
            entries = []
            result['value'] = value.value
        if len(entries) > 32:
            result['truncated'] = True
    else:
        result['truncated'] = True
    if result.get('truncated'):
        result['source_sha256'] = hashlib.sha256(data[value.start:value.end]).hexdigest()
    return result


def typed_numbers(value, path=()):
    if value.kind in ('int', 'uint', 'class_ref'):
        yield value, path
    elif value.kind == 'object':
        for fid, _, child in value.value['fields']:
            yield from typed_numbers(child, path + (f'{fid:016x}',))
    elif value.kind in ('list', 'map'):
        for index, (key, child) in enumerate(value.value):
            yield from typed_numbers(child, path + (f'[{index}]',))


def prepare(entity, body, refs, guid_entities):
    if hashlib.sha256(body).hexdigest() != entity['payload_sha256']:
        raise ValueError('Conversation payload differs from the indexed source')
    root, roots, nodes = decode(body, strict=False)
    root_node = field(root, 0x50281A20)
    default = numeric(field(root_node, 0xADA8873B)) if root_node else None
    default = default if default else None
    dangling=[(entity['id'],-1,nid,'declared_root') for nid in roots if nid not in nodes]
    root_reached, queue = set(), deque(nid for nid in roots if nid in nodes)
    while queue:
        nid = queue.popleft()
        if nid in root_reached:
            continue
        root_reached.add(nid)
        queue.extend(child for child in nodes[nid]['children'] if child in nodes)
        if nodes[nid]['link_target'] is not None and nodes[nid]['link_target'] in nodes:
            queue.append(nodes[nid]['link_target'])
    eid, node_rows, edge_rows, text_rows, ref_rows, details = entity['id'], [], [], [], [], []
    guid = lambda number: f'{number:016x}' if number is not None else None
    unresolved = 0
    ignored = {0x24C978E5,0x24C978B9,0x24CD478E,0x259E02F8,0xA787EE87,0xADA8873C,0xADA8873F}
    for nid, node in nodes.items():
        speaker = numeric(field(node['raw'], 0xADA8873C))
        listener = numeric(field(node['raw'], 0xADA8873F))
        speaker = speaker if speaker else None
        listener = listener if listener else None
        extra = [{'id':f'{fid:016x}', 'value':compact(v,body)} for fid,_,v in node['raw'].value['fields'] if fid & 0xffffffff not in ignored]
        # Script type 4 is a redirect: across 600 sampled conversations every
        # such node had a link target, no actor field, no player flag, no text
        # and no other typed field, and no script-type-68 dialogue node did.
        # The conversation's default actor is not evidence that a redirect is a
        # line spoken by that actor, so it is not attributed to anyone.
        structural = (node['raw'].value['script_type'] == 4 and speaker is None
                      and node['player_choice'] is not True and not node['texts']
                      and node['link_target'] is not None and not extra)
        if structural:
            role, evidence = 'link', 'typed_link_node'
        elif node['player_choice'] is True:
            role, evidence = 'player', 'typed_player_flag'
        elif speaker is not None:
            role, evidence = 'npc', 'typed_node_field'
        else:
            role, evidence = 'unknown', 'no_typed_actor_evidence'
        # Some records carry an actor field on a player node. Do not silently
        # treat it as the player's identity or drop contradictory evidence.
        if role == 'player' and speaker is not None:
            raise ValueError('Conflicting explicit player flag and NPC actor field')
        node_rows.append((eid,nid,node['offset'],node['end'],role,guid(speaker),guid(listener),node['player_choice']))
        edge_rows.extend((eid,nid,target,'child',order) for order,target in enumerate(node['children']) if target in nodes)
        dangling.extend((eid,nid,target,'child') for target in node['children'] if target not in nodes)
        if node['link_target'] is not None:
            if node['link_target'] in nodes:edge_rows.append((eid,nid,node['link_target'],'link',0))
            else:dangling.append((eid,nid,node['link_target'],'link'))
        reward = numeric(field(node['raw'], 0xA744D62A))
        alignment = {1:'lightside',2:'darkside'}.get(reward)
        details.append((eid,nid,int(nid in root_reached),evidence,alignment,json.dumps(extra,separators=(',',':'))))
        for text in node['texts']:
            identity = (text['evidence_offset'] - 10, text['k1'],text['k2'],text['table_fqn'])
            ref = refs.get(identity)
            if ref is None:
                raise ValueError(f'Typed text reference not independently indexed at {text["evidence_offset"]}')
            matches = ref['occurrences']
            if not matches:
                unresolved += 1
            ref_rows.append((eid,nid,text['selector'],text['evidence_offset'],text['k1'],text['k2'],text['table_fqn'],ref['id'],ref['status']))
            text_rows.extend((eid,nid,oid,text['selector'],text['evidence_offset']) for oid in matches)
    # A stale child reference only affects the lines that can reach it, so the
    # nodes with a forward path to a dangling source are recorded separately.
    impact = []
    if dangling:
        parents = {}
        for nid, node in nodes.items():
            for target in node['children'] + ([] if node['link_target'] is None else [node['link_target']]):
                if target in nodes:
                    parents.setdefault(target, set()).add(nid)
        affected, queue = set(), deque(row[1] for row in dangling if row[1] in nodes)
        while queue:
            nid = queue.popleft()
            if nid in affected:
                continue
            affected.add(nid)
            queue.extend(parents.get(nid, ()))
        impact = [(eid, nid) for nid in sorted(affected)]
    links = []
    for value, path in typed_numbers(root):
        number = value.value
        if number < 0:
            number &= (1 << 64) - 1
        for target in guid_entities.get(f'{number:016x}', ()):
            if target['namespace'] in ('qst','stg'):
                links.append((eid,target['id'],value.start,'typed_numeric_reference','/'.join(path),body[value.start:value.end].hex()))
    return {'root':root,'roots':roots,'default':guid(default),'nodes':node_rows,'edges':edge_rows,
            'texts':list(dict.fromkeys(text_rows)),'refs':ref_rows,'details':details,'links':links,
            'unresolved':unresolved,'dangling':dangling,'impact':impact}


def save(db, entity, graph):
    eid = entity['id']
    # Children must be removed before replacing their parent graph.
    for table in DERIVED + ('conversation_dangling_edges','conversation_text_refs','conversation_node_details','conversation_node_texts','conversation_edges','conversation_nodes'):
        if db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
            db.execute(f'DELETE FROM {table} WHERE entity_id=?', (eid,))
    db.execute('DELETE FROM context_entity_links WHERE source_entity_id=? AND kind=?',(eid,'typed_numeric_reference'))
    db.execute('''INSERT INTO conversation_graphs VALUES(?,?,?,?,?,?,?) ON CONFLICT(entity_id) DO UPDATE SET
        source_sha256=excluded.source_sha256,root_offset=excluded.root_offset,roots_json=excluded.roots_json,
        default_speaker_guid=excluded.default_speaker_guid,parser_version=excluded.parser_version,payload_sha256=excluded.payload_sha256''',
        (eid,entity['archive_sha256'],graph['root'].start,json.dumps(graph['roots']),graph['default'],VERSION,entity['payload_sha256']))
    db.executemany('INSERT INTO conversation_nodes VALUES(?,?,?,?,?,?,?,?)',graph['nodes'])
    db.executemany('INSERT INTO conversation_edges VALUES(?,?,?,?,?)',graph['edges'])
    db.executemany('INSERT INTO conversation_node_texts VALUES(?,?,?,?,?)',graph['texts'])
    db.executemany('INSERT INTO conversation_text_refs VALUES(?,?,?,?,?,?,?,?,?)',graph['refs'])
    db.executemany('INSERT INTO conversation_node_details VALUES(?,?,?,?,?,?)',graph['details'])
    db.executemany('INSERT OR IGNORE INTO context_entity_links VALUES(?,?,?,?,?,?)',graph['links'])
    db.executemany('INSERT INTO conversation_dangling_edges VALUES(?,?,?,?)',graph['dangling'])
    db.executemany('INSERT OR IGNORE INTO conversation_dangling_impact VALUES(?,?)',graph['impact'])
    db.execute('INSERT OR REPLACE INTO conversation_scan_status VALUES(?,?,?,?,?,?,?,?)',
               (eid,VERSION,entity['payload_sha256'],'parsed_with_dangling_edges' if graph['dangling'] else 'parsed',None,len(graph['nodes']),len(graph['edges']),graph['unresolved']))


def expand(db_path=DEFAULT_DB, limit=None, retry=False):
    started = time.monotonic()
    if not BACKUP.exists():
        BACKUP.parent.mkdir(parents=True,exist_ok=True)
        source = sqlite3.connect(f'file:{Path(db_path).as_posix()}?mode=ro',uri=True)
        destination = sqlite3.connect(BACKUP)
        try:
            print('Creating consistent pre-expansion SQLite backup',flush=True)
            source.backup(destination,pages=4096)
        finally:
            destination.close(); source.close()
    db = connect(db_path,writable=True)
    archives, maps = {}, {}
    try:
        db.execute('PRAGMA busy_timeout=60000')
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=NORMAL')
        db.executescript(SCHEMA)
        db.execute('PRAGMA cache_size=-131072')
        source_rows = [dict(r) for r in db.execute('SELECT * FROM sources')]
        for s in source_rows:
            if sha256_file(s['path']) != s['sha256']:
                raise ValueError('Source archive changed; expansion refused')
            archives[s['id']] = Myp(s['path'])
            maps[s['id']] = {(e['sh'],e['ph']):e for e in archives[s['id']].entries}
        entities = [dict(r) for r in db.execute('''SELECT e.*,a.source_id,a.sh,a.ph,s.sha256 AS archive_sha256
            FROM entities e JOIN assets a ON a.id=e.asset_id JOIN sources s ON s.id=a.source_id
            WHERE e.namespace='cnv' ORDER BY e.id''')]
        guid_entities = {}
        for r in db.execute("SELECT id,guid,namespace FROM entities WHERE namespace IN ('qst','stg')"):
            guid_entities.setdefault(r['guid'],[]).append(dict(r))
        done = {r['entity_id']:(r['payload_sha256'],r['parser_version'],r['status']) for r in db.execute('SELECT * FROM conversation_scan_status')}
        selected = [e for e in entities if e['id'] not in done or done[e['id']][:2]!=(e['payload_sha256'],VERSION) or retry and done[e['id']][2]!='parsed']
        selected.sort(key=lambda e:(e['source_id'],maps[e['source_id']][e['sh'],e['ph']]['off']))
        if limit is not None:
            selected=selected[:limit]
        print(json.dumps({'conversations':len(entities),'selected':len(selected)}),flush=True)
        db.execute('BEGIN IMMEDIATE')
        for index,entity in enumerate(selected,1):
            savepoint = False
            try:
                body = archives[entity['source_id']].read(maps[entity['source_id']][entity['sh'],entity['ph']])
                refs = {}
                for r in db.execute('''SELECT r.*,l.occurrence_id FROM string_refs r LEFT JOIN ref_occurrences l ON l.ref_id=r.id WHERE r.entity_id=?''',(entity['id'],)):
                    key=(r['payload_offset'],r['k1'],r['k2'],r['table_fqn'])
                    ref=refs.setdefault(key,{'id':r['id'],'status':r['status'],'occurrences':[]})
                    if r['occurrence_id'] is not None:
                        ref['occurrences'].append(r['occurrence_id'])
                graph=prepare(entity,body,refs,guid_entities)
                db.execute('SAVEPOINT graph')
                savepoint = True
                save(db,entity,graph)
                db.execute('RELEASE graph')
                savepoint = False
            except (ValueError,UnicodeError,KeyError,OverflowError,sqlite3.IntegrityError) as error:
                if savepoint:
                    db.execute('ROLLBACK TO graph')
                    db.execute('RELEASE graph')
                db.execute('INSERT OR REPLACE INTO conversation_scan_status VALUES(?,?,?,?,?,?,?,?)',
                           (entity['id'],VERSION,entity['payload_sha256'],'failed',str(error),0,0,0))
            if index%25==0:
                db.commit()
                db.execute('BEGIN IMMEDIATE')
            if index%100==0 or index==len(selected):
                counts=dict(db.execute('SELECT status,count(*) FROM conversation_scan_status GROUP BY status'))
                print(json.dumps({'processed':index,'selected':len(selected),'counts':counts,'elapsed_s':round(time.monotonic()-started,1)}),flush=True)
        db.commit()
        # A literal name is evidence of a reference, not exclusive quest ownership.
        with db:
            db.execute('''INSERT OR IGNORE INTO context_entity_links
                SELECT m.entity_id,t.id,m.payload_offset,'literal_fqn_reference','', '' FROM mentions m
                JOIN entities e ON e.id=m.entity_id JOIN entities t ON t.fqn=m.target_fqn
                WHERE (e.namespace IN ('qst','stg') AND t.namespace='cnv')
                   OR (e.namespace='cnv' AND t.namespace IN ('qst','stg'))''')
        for s in source_rows:
            if sha256_file(s['path'])!=s['sha256']:
                raise ValueError('Source changed during extraction; do not use the new context')
        report={'parser_version':VERSION,'finished_utc':utc(),'elapsed_s':round(time.monotonic()-started,1),
                'conversations_indexed':len(entities),'statuses':dict(db.execute('SELECT status,count(*) FROM conversation_scan_status GROUP BY status')),
                'graphs':db.execute('SELECT count(*) FROM conversation_graphs').fetchone()[0],
                'nodes':db.execute('SELECT count(*) FROM conversation_nodes').fetchone()[0],
                'edges':db.execute('SELECT count(*) FROM conversation_edges').fetchone()[0],
                'graph_linked_nonempty_records':db.execute('SELECT count(distinct t.occurrence_id) FROM conversation_node_texts t JOIN occurrences o ON o.id=t.occurrence_id WHERE o.byte_length>0').fetchone()[0],
                'graph_roles':dict(db.execute('SELECT speaker_role,count(*) FROM conversation_nodes GROUP BY speaker_role')),
                'empty_graphs':db.execute('SELECT count(*) FROM conversation_scan_status WHERE status=\'parsed\' AND nodes=0').fetchone()[0],
                'dangling_edges':db.execute('SELECT count(*) FROM conversation_dangling_edges').fetchone()[0],
                'nodes_reaching_a_dangling_edge':db.execute('SELECT count(*) FROM conversation_dangling_impact').fetchone()[0],
                'speaker_evidence':dict(db.execute('SELECT speaker_evidence,count(*) FROM conversation_node_details GROUP BY speaker_evidence')),
                'unresolved_graph_references':dict(db.execute("SELECT resolution_status,count(*) FROM conversation_text_refs WHERE resolution_status<>'resolved' GROUP BY resolution_status")),
                'entity_links':dict(db.execute('SELECT kind,count(*) FROM context_entity_links GROUP BY kind')),
                'errors':[dict(r) for r in db.execute("SELECT e.fqn,s.error FROM conversation_scan_status s JOIN entities e ON e.id=s.entity_id WHERE s.status='failed' ORDER BY e.id")],
                'backup':str(BACKUP),'source_archives_unchanged':True,'runtime_conditions_evaluated':False}
        REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        print(json.dumps(report,ensure_ascii=True),flush=True)
        return report
    finally:
        for a in archives.values():a.f.close()
        db.close()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--limit',type=int)
    p.add_argument('--retry',action='store_true')
    a=p.parse_args()
    expand(limit=a.limit,retry=a.retry)
