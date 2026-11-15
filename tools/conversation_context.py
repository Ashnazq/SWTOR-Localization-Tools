"""Verified, explicitly typed graph enrichment for selected conversations."""
import hashlib
import json
from collections import deque
from context_rules import variant_role
from conversation_graph import decode, field, numeric
from myp import Myp
from signature_audit import sha256_file

SCHEMA = '''
CREATE TABLE IF NOT EXISTS conversation_graphs(
 entity_id INTEGER PRIMARY KEY REFERENCES entities, source_sha256 TEXT NOT NULL,
 root_offset INTEGER NOT NULL, roots_json TEXT NOT NULL, default_speaker_guid TEXT,
 parser_version INTEGER NOT NULL, payload_sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conversation_nodes(
 entity_id INTEGER NOT NULL REFERENCES conversation_graphs, node_id INTEGER NOT NULL,
 source_start INTEGER NOT NULL, source_end INTEGER NOT NULL, speaker_role TEXT NOT NULL,
 speaker_guid TEXT, listener_guid TEXT, is_player INTEGER, PRIMARY KEY(entity_id,node_id));
CREATE TABLE IF NOT EXISTS conversation_edges(
 entity_id INTEGER NOT NULL, from_id INTEGER NOT NULL, to_id INTEGER NOT NULL,
 kind TEXT NOT NULL, ordinal INTEGER NOT NULL,
 FOREIGN KEY(entity_id,from_id) REFERENCES conversation_nodes(entity_id,node_id),
 FOREIGN KEY(entity_id,to_id) REFERENCES conversation_nodes(entity_id,node_id),
 PRIMARY KEY(entity_id,from_id,to_id,kind));
CREATE TABLE IF NOT EXISTS conversation_node_texts(
 entity_id INTEGER NOT NULL, node_id INTEGER NOT NULL, occurrence_id INTEGER NOT NULL REFERENCES occurrences,
 selector INTEGER, evidence_offset INTEGER NOT NULL,
 FOREIGN KEY(entity_id,node_id) REFERENCES conversation_nodes(entity_id,node_id),
 PRIMARY KEY(entity_id,node_id,occurrence_id,selector));
CREATE INDEX IF NOT EXISTS conversation_text_lookup ON conversation_node_texts(occurrence_id);
CREATE INDEX IF NOT EXISTS conversation_reverse_edges ON conversation_edges(entity_id,to_id);
'''


def enrich(db, fqn):
    entity = db.execute('''SELECT e.*,a.sh,a.ph,a.content_sha256,s.path,s.sha256 AS archive_sha256
        FROM entities e JOIN assets a ON a.id=e.asset_id JOIN sources s ON s.id=a.source_id WHERE e.fqn=?''', (fqn,)).fetchall()
    if len(entity) != 1:
        raise ValueError('Conversation identity is missing or ambiguous')
    entity = dict(entity[0])
    if sha256_file(entity['path']) != entity['archive_sha256']:
        raise ValueError('Game archive updated; context index needs a new version')
    archive = Myp(entity['path'])
    try:
        entry = next(e for e in archive.entries if (e['sh'], e['ph']) == (entity['sh'], entity['ph']))
        body = archive.read(entry)
    finally:
        archive.f.close()
    if hashlib.sha256(body).hexdigest() != entity['payload_sha256']:
        raise ValueError('Conversation payload differs from indexed source')
    root, roots, nodes = decode(body)
    root_node = field(root, 0x50281A20)
    default = numeric(field(root_node, 0xADA8873B)) if root_node else None
    guid_text = lambda number: f'{number:016x}' if number is not None else None
    db.executescript(SCHEMA)
    eid = entity['id']
    with db:
        db.execute('DELETE FROM conversation_node_texts WHERE entity_id=?', (eid,))
        db.execute('DELETE FROM conversation_edges WHERE entity_id=?', (eid,))
        db.execute('DELETE FROM conversation_nodes WHERE entity_id=?', (eid,))
        db.execute('''INSERT OR REPLACE INTO conversation_graphs VALUES(?,?,?,?,?,?,?)''',
                   (eid, entity['archive_sha256'], root.start, json.dumps(roots), guid_text(default), 1,
                    hashlib.sha256(body).hexdigest()))
        for nid, node in nodes.items():
            speaker = numeric(field(node['raw'], 0xADA8873C))
            listener = numeric(field(node['raw'], 0xADA8873F))
            if node['raw'].value['script_type'] == 4 and speaker is None and not node['texts']:
                role = 'link'
            elif node['player_choice'] is True:
                role = 'player'
            elif speaker is not None:
                role = 'npc'
            else:
                role = 'unknown'
            if role == 'player' and speaker is not None:
                raise ValueError('Conflicting player/speaker fields')
            db.execute('INSERT INTO conversation_nodes VALUES(?,?,?,?,?,?,?,?)',
                       (eid, nid, node['offset'], node['end'], role, guid_text(speaker), guid_text(listener), node['player_choice']))
        for nid, node in nodes.items():
            targets = [(target, 'child', i) for i, target in enumerate(node['children'])]
            if node['link_target'] is not None:
                targets.append((node['link_target'], 'link', 0))
            db.executemany('INSERT INTO conversation_edges VALUES(?,?,?,?,?)',
                           [(eid, nid, target, kind, order) for target, kind, order in targets])
            for text in node['texts']:
                matches = db.execute('''SELECT l.occurrence_id FROM string_refs r
                    JOIN ref_occurrences l ON l.ref_id=r.id WHERE r.entity_id=? AND r.k1=? AND r.k2=?
                    AND r.table_fqn=? AND r.payload_offset+10=?''',
                    (eid, text['k1'], text['k2'], text['table_fqn'], text['evidence_offset'])).fetchall()
                if not matches:
                    raise ValueError('Graph text does not match an exact indexed binary reference')
                db.executemany('INSERT INTO conversation_node_texts VALUES(?,?,?,?,?)',
                               [(eid, nid, r[0], text['selector'], text['evidence_offset']) for r in matches])
    return dict(entity_id=eid, fqn=fqn, roots=roots, nodes=len(nodes),
                edges=db.execute('SELECT count(*) FROM conversation_edges WHERE entity_id=?',(eid,)).fetchone()[0])


def has_table(db, name):
    return bool(db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (name,)).fetchone())


# An actor GUID may name a placeable (plc) as well as an NPC: the client's own
# speaker enumeration has cnvSpeakerNpc and cnvSpeakerPlc, mission boards,
# terminals and consoles speak, and 1,260 distinct speaker GUIDs in this data
# resolve to plc objects. Restricting identity to the npc namespace reports
# those speakers as unknown.
ACTOR_NAMESPACES = ('npc', 'plc')


def actor_identities(db, guid, entity_id=None, node_id=None):
    """Return (identity FQNs, evidence source) for an actor GUID, or ([], None)."""
    if not guid:
        return [], None
    if entity_id is not None and has_table(db, 'conversation_speaker_identities'):
        rows = db.execute('''SELECT identity_fqn,identity_source FROM conversation_speaker_identities
            WHERE entity_id=? AND node_id=? AND guid=? ORDER BY identity_fqn''',
            (entity_id, node_id, guid)).fetchall()
        if rows:
            return [r[0] for r in rows], rows[0][1]
    rows = db.execute('SELECT DISTINCT fqn FROM entities WHERE guid=? AND namespace IN (?,?) ORDER BY fqn',
                      (guid, *ACTOR_NAMESPACES)).fetchall()
    return [r[0] for r in rows], 'object_guid_index' if rows else None


def context_for(db, occurrence_id):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_graphs'").fetchone():
        return []
    result = []
    extended = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_node_details'").fetchone())
    for row in db.execute('''SELECT n.*,e.fqn,g.source_sha256,g.payload_sha256 FROM conversation_node_texts t
            JOIN conversation_nodes n ON n.entity_id=t.entity_id AND n.node_id=t.node_id
            JOIN entities e ON e.id=n.entity_id JOIN conversation_graphs g ON g.entity_id=n.entity_id
            WHERE t.occurrence_id=? ORDER BY n.entity_id,n.node_id''', (occurrence_id,)):
        value = dict(row)
        value['speaker_entities'], value['speaker_identity_source'] = actor_identities(
            db, row['speaker_guid'], row['entity_id'], row['node_id'])
        value['listener_entities'] = actor_identities(db, row['listener_guid'])[0]
        value.update(scene_context(db, row['entity_id'], row['node_id']))
        value['possible_next_lines'] = speaking_neighbours(db, row['entity_id'], row['node_id'])
        value['possible_previous_lines'] = speaking_neighbours(db, row['entity_id'], row['node_id'], reverse=True)
        value['path_policy'] = 'Explicit graph edges; conditions are not evaluated and no branch is selected.'
        if extended:
            status=db.execute('SELECT status FROM conversation_scan_status WHERE entity_id=?',(row['entity_id'],)).fetchone()
            value['graph_integrity']=status['status'] if status else 'scan_not_completed'
            # A stale child reference elsewhere in the conversation only affects
            # the lines that can actually reach it.
            if has_table(db, 'conversation_dangling_impact'):
                value['affected_by_dangling_edge'] = bool(db.execute(
                    'SELECT 1 FROM conversation_dangling_impact WHERE entity_id=? AND node_id=?',
                    (row['entity_id'], row['node_id'])).fetchone())
            detail = db.execute('SELECT * FROM conversation_node_details WHERE entity_id=? AND node_id=?',
                                (row['entity_id'],row['node_id'])).fetchone()
            if detail:
                value['is_reachable'] = bool(detail['reachable_from_roots'])
                value['speaker_evidence'] = detail['speaker_evidence']
                value['alignment_reward'] = detail['alignment']
                extra = json.loads(detail['extra_fields_json'])
                value['uninterpreted_field_ids'] = [f['id'] for f in extra if int(f['id'],16)&0xffffffff != 0xA744D62A]
                value['field_evidence_table'] = 'conversation_node_details; unknown field meanings are not inferred'
            links = db.execute('''SELECT l.source_entity_id,l.target_entity_id,l.kind,l.evidence_offset,
                e.fqn AS source_fqn,t.fqn AS target_fqn FROM context_entity_links l
                JOIN entities e ON e.id=l.source_entity_id JOIN entities t ON t.id=l.target_entity_id
                WHERE l.source_entity_id=? OR l.target_entity_id=? ORDER BY l.source_entity_id,l.target_entity_id,l.evidence_offset LIMIT 13''',
                (row['entity_id'],row['entity_id'])).fetchall()
            value['related_quest_stage_references'] = [dict(link) for link in links[:12]]
            value['related_references_may_be_omitted'] = len(links)>12
            value['quest_relation_policy'] = 'Explicit references only; not exclusive quest ownership or a proven active stage.'
        result.append(value)
    return result


def scene_context(db, eid, nid):
    """Declared cast, stage, quest and transaction references for one node.

    Every row here is a typed reference read from the conversation payload. It
    does not prove that a quest is active, that a step is the player's current
    step, or which side of a transaction is the cost.
    """
    value = {}
    if has_table(db, 'conversation_properties'):
        properties = db.execute('''SELECT conversation_type_enum,default_actor_guid,stage_fqns_json,participants
            FROM conversation_properties WHERE entity_id=?''', (eid,)).fetchone()
        if properties:
            value['conversation_type_enum'] = properties['conversation_type_enum']
            value['stage_references'] = json.loads(properties['stage_fqns_json'])
            value['declared_participants'] = [dict(r) for r in db.execute(
                '''SELECT fqn,namespace,type_enum,target_entity_id IS NOT NULL AS indexed
                   FROM conversation_participants WHERE entity_id=? ORDER BY namespace,fqn LIMIT 12''', (eid,))]
            value['declared_participant_count'] = properties['participants']
    if has_table(db, 'conversation_node_quests'):
        value['node_quest_references'] = [dict(r) for r in db.execute(
            '''SELECT quest_fqn,quest_guid,evidence_offset FROM conversation_node_quests
               WHERE entity_id=? AND node_id=? ORDER BY quest_fqn''', (eid, nid))]
        value['node_quest_step_references'] = [dict(r) for r in db.execute(
            '''SELECT DISTINCT quest_fqn,step_index,field_id FROM conversation_node_quest_steps
               WHERE entity_id=? AND node_id=? ORDER BY quest_fqn,step_index LIMIT 12''', (eid, nid))]
        value['node_transactions'] = [dict(r) for r in db.execute(
            '''SELECT field_id,slot_field_id,target_fqn,target_guid,amount FROM conversation_node_transactions
               WHERE entity_id=? AND node_id=? ORDER BY field_id,slot_field_id,target_fqn LIMIT 8''', (eid, nid))]
        value['scene_reference_policy'] = (
            'Typed references only: a quest or step reference is not an evaluated condition or a '
            'proven active stage. A transaction direction IS established: field 0x946E6BF1 is what '
            'the player gives up, 0x946E6BF2 what the player receives, and slot 0x9A7BA581 is a '
            'credit total rather than a count.')
    if has_table(db, 'conversation_node_modes'):
        row = db.execute('''SELECT dialogue_mode,alien_vo_fqn,alien_vo_species,alien_vo_voice,action_labels_json
                            FROM conversation_node_modes WHERE entity_id=? AND node_id=?''', (eid, nid)).fetchone()
        if row:
            node_staging = {}
            if row['dialogue_mode']:
                node_staging['dialogue_mode'] = row['dialogue_mode']
            if row['alien_vo_fqn']:
                node_staging['alien_voice_over'] = dict(fqn=row['alien_vo_fqn'],
                                                        species=row['alien_vo_species'],
                                                        voice=row['alien_vo_voice'])
            if row['action_labels_json']:
                node_staging['node_action_labels'] = json.loads(row['action_labels_json'])
            if node_staging:
                # The packet-level policy rules already state the limits of these
                # three fields; repeating them on every graph node only eats the
                # budget, so this is a pointer, not a restatement.
                node_staging['policy'] = 'staging_and_voice_only_see_policy_rules'
                value['node_staging'] = node_staging
    return value


def speaking_neighbours(db, eid, nid, reverse=False):
    queue, seen, result = deque([nid]), {nid}, []
    while queue and len(seen) <= 10000:
        current = queue.popleft()
        sql = 'SELECT from_id FROM conversation_edges WHERE entity_id=? AND to_id=? ORDER BY ordinal' if reverse else 'SELECT to_id FROM conversation_edges WHERE entity_id=? AND from_id=? ORDER BY ordinal'
        for row in db.execute(sql, (eid, current)):
            target = row[0]
            if target in seen:
                continue
            seen.add(target)
            texts = [dict(r, variant_role=variant_role(r['variant'], dialogue=True)['role']) for r in db.execute(
                '''SELECT o.uid,t.text,o.text_sha256,o.variant FROM conversation_node_texts n
                 JOIN occurrences o ON o.id=n.occurrence_id JOIN texts t ON t.sha256=o.text_sha256
                 WHERE n.entity_id=? AND n.node_id=? AND o.byte_length>0 ORDER BY o.variant''', (eid,target))]
            if texts:
                actor=db.execute('SELECT speaker_role,speaker_guid FROM conversation_nodes WHERE entity_id=? AND node_id=?',(eid,target)).fetchone()
                identities,source=actor_identities(db,actor['speaker_guid'],eid,target)
                result.append(dict(node_id=target, variants=texts,
                                   speaker_role=actor['speaker_role'],speaker_guid=actor['speaker_guid'],
                                   speaker_entities=identities,speaker_identity_source=source))
            else:
                # A line missing from the language archive is not a silent
                # graph node. Stop here rather than inventing adjacency across it.
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_text_refs'").fetchone():
                    missing = db.execute('''SELECT k1,k2,table_fqn,resolution_status FROM conversation_text_refs
                        WHERE entity_id=? AND node_id=? AND resolution_status<>'resolved' ''',(eid,target)).fetchall()
                    if missing:
                        result.append(dict(node_id=target,variants=[],unresolved_text_references=[dict(r) for r in missing]))
                        continue
                queue.append(target)
    return result
