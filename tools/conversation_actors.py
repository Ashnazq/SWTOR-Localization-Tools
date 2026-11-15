"""Extract the typed actor manifest, quest-stage and transaction fields of conversations.

Field meanings were established against the shipped payloads, not assumed:

* ``0xED10E6A0`` is a map of declared conversation participants. Each value
  carries the participant's literal FQN twice (``0x080CE2D2``, ``0xD5FB02D0``)
  and a type enum (``0xF21C80B6``). 96% of the speaker GUIDs that
  ``0xADA8873C`` names are members of this manifest, so the manifest is the
  conversation's own cast list and can name an actor the object index misses.
* ``0xB21F4106`` resolves to a ``qst`` object for 98% of the nodes that carry
  it, and the same GUID keys this node's ``0xC45852D0/D1`` and ``0x6428709A``
  maps. It is recorded as a quest reference, never as a proven active stage.
* ``0xBC126752/53/54`` hold 64-bit values whose high 48 bits are a quest
  GUID's low 48 bits and whose low 16 bits are a small index: a quest-step
  reference. The boolean structure around those values is not interpreted.
* ``0x946E6BF1/F2`` each hold ``0x9A7BA580`` (item GUID -> count) and
  ``0x9A7BA581`` (other GUID -> amount) maps. Which side is cost and which is
  reward is recorded as the field id, not as a claim.

Nothing here infers a speaker from proximity, file order or English text.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import time

from context_build import DEFAULT_DB, ROOT
from context_query import connect
from conversation_graph import decode, field, numeric
from myp import Myp
from signature_audit import sha256_file

VERSION = 1
REPORT = ROOT / 'out/conversation_actor_scan.json'

PARTICIPANTS = 0xED10E6A0
PARTICIPANT_FQN = 0x080CE2D2
PARTICIPANT_FQN_ALT = 0xD5FB02D0
PARTICIPANT_TYPE = 0xF21C80B6
STAGE_MAP = 0xD38A51EA
STAGE_LIST = 0xC61AE9A5
CONVERSATION_TYPE = 0x53812581
DEFAULT_ACTOR = 0xADA8873B
NODE_SPEAKER = 0xADA8873C
NODE_LISTENER = 0xADA8873F
NODE_QUEST = 0xB21F4106
QUEST_STEP_FIELDS = (0xBC126752, 0xBC126753, 0xBC126754)
TRANSACTION_FIELDS = (0x946E6BF1, 0x946E6BF2)
TRANSACTION_SLOTS = (0x9A7BA580, 0x9A7BA581)

SCHEMA = '''
CREATE TABLE IF NOT EXISTS conversation_properties(
 entity_id INTEGER PRIMARY KEY REFERENCES entities, payload_sha256 TEXT NOT NULL,
 parser_version INTEGER NOT NULL, conversation_type_enum INTEGER,
 default_actor_guid TEXT, stage_fqns_json TEXT NOT NULL,
 participants INTEGER NOT NULL, evidence_offset INTEGER);
CREATE TABLE IF NOT EXISTS conversation_participants(
 entity_id INTEGER NOT NULL REFERENCES conversation_properties, slot_key TEXT NOT NULL,
 fqn TEXT NOT NULL, namespace TEXT NOT NULL, type_enum INTEGER,
 target_entity_id INTEGER REFERENCES entities, target_guid TEXT,
 evidence_offset INTEGER NOT NULL, evidence_hex TEXT NOT NULL,
 PRIMARY KEY(entity_id,slot_key,evidence_offset));
CREATE INDEX IF NOT EXISTS participant_fqn ON conversation_participants(fqn);
CREATE TABLE IF NOT EXISTS conversation_speaker_identities(
 entity_id INTEGER NOT NULL, node_id INTEGER NOT NULL, guid TEXT NOT NULL,
 identity_fqn TEXT NOT NULL, identity_namespace TEXT NOT NULL,
 identity_source TEXT NOT NULL, evidence TEXT NOT NULL,
 FOREIGN KEY(entity_id,node_id) REFERENCES conversation_nodes(entity_id,node_id),
 PRIMARY KEY(entity_id,node_id,guid,identity_fqn));
CREATE INDEX IF NOT EXISTS speaker_identity_node ON conversation_speaker_identities(entity_id,node_id);
CREATE TABLE IF NOT EXISTS conversation_node_quests(
 entity_id INTEGER NOT NULL, node_id INTEGER NOT NULL, quest_guid TEXT NOT NULL,
 quest_entity_id INTEGER REFERENCES entities, quest_fqn TEXT,
 evidence_offset INTEGER NOT NULL, evidence_hex TEXT NOT NULL,
 FOREIGN KEY(entity_id,node_id) REFERENCES conversation_nodes(entity_id,node_id),
 PRIMARY KEY(entity_id,node_id,quest_guid));
CREATE TABLE IF NOT EXISTS conversation_node_quest_steps(
 entity_id INTEGER NOT NULL, node_id INTEGER NOT NULL, field_id TEXT NOT NULL,
 raw_value TEXT NOT NULL, quest_entity_id INTEGER REFERENCES entities,
 quest_fqn TEXT, step_index INTEGER NOT NULL, evidence_offset INTEGER NOT NULL,
 FOREIGN KEY(entity_id,node_id) REFERENCES conversation_nodes(entity_id,node_id),
 PRIMARY KEY(entity_id,node_id,field_id,evidence_offset));
CREATE INDEX IF NOT EXISTS quest_step_node ON conversation_node_quest_steps(entity_id,node_id);
CREATE TABLE IF NOT EXISTS conversation_node_transactions(
 entity_id INTEGER NOT NULL, node_id INTEGER NOT NULL, field_id TEXT NOT NULL,
 slot_field_id TEXT NOT NULL, target_guid TEXT NOT NULL,
 target_entity_id INTEGER REFERENCES entities, target_fqn TEXT,
 amount INTEGER, evidence_offset INTEGER NOT NULL,
 FOREIGN KEY(entity_id,node_id) REFERENCES conversation_nodes(entity_id,node_id),
 PRIMARY KEY(entity_id,node_id,field_id,slot_field_id,target_guid));
CREATE INDEX IF NOT EXISTS transaction_node ON conversation_node_transactions(entity_id,node_id);
'''


def utc():
    return datetime.now(timezone.utc).isoformat()


def key_value(key):
    return key if isinstance(key, int) else getattr(key, 'value', None)


def unsigned(value):
    return value & ((1 << 64) - 1)


def guid_text(value):
    return None if value is None else '%016x' % unsigned(value)


def participants_of(root, body):
    """Return the conversation's declared cast with byte evidence for each entry."""
    group = field(root, PARTICIPANTS)
    rows = []
    if not group or group.kind != 'map':
        return rows
    for slot, obj in group.value:
        if obj.kind != 'object':
            continue
        primary = field(obj, PARTICIPANT_FQN)
        alternate = field(obj, PARTICIPANT_FQN_ALT)
        if not primary or primary.kind != 'string':
            continue
        fqn = primary.value
        if alternate is not None and alternate.kind == 'string' and alternate.value != fqn:
            # Both name fields exist; a disagreement is kept, never merged away.
            rows.append(dict(slot_key=str(key_value(slot)), fqn=alternate.value,
                             namespace=alternate.value.split('.')[0],
                             type_enum=numeric(field(obj, PARTICIPANT_TYPE)),
                             evidence_offset=alternate.start,
                             evidence_hex=body[alternate.start:alternate.end].hex()))
        rows.append(dict(slot_key=str(key_value(slot)), fqn=fqn, namespace=fqn.split('.')[0],
                         type_enum=numeric(field(obj, PARTICIPANT_TYPE)),
                         evidence_offset=primary.start,
                         evidence_hex=body[primary.start:primary.end].hex()))
    return rows


def stages_of(root):
    names = []
    group = field(root, STAGE_MAP)
    if group and group.kind == 'map':
        names.extend(k for k in (key_value(key) for key, _ in group.value) if isinstance(k, str))
    listing = field(root, STAGE_LIST)
    if listing and listing.kind == 'list':
        names.extend(v.value for _, v in listing.value if v.kind == 'string')
    return sorted(set(names))


def quest_steps_of(node, quest_by_low48):
    """Decode (quest GUID low 48 bits << 16 | step index) values, or keep them raw."""
    rows, undecoded = [], 0
    for fid in QUEST_STEP_FIELDS:
        listing = field(node['raw'], fid)
        if not listing or listing.kind != 'list':
            continue
        for _, item in listing.value:
            value = numeric(item)
            if value is None or value < (1 << 32):
                continue
            quest = quest_by_low48.get(unsigned(value) >> 16)
            if quest is None:
                undecoded += 1
                continue
            rows.append(dict(field_id='%08x' % fid, raw_value=str(unsigned(value)),
                             quest_entity_id=quest['id'], quest_fqn=quest['fqn'],
                             step_index=unsigned(value) & 0xFFFF, evidence_offset=item.start))
    return rows, undecoded


def transactions_of(node):
    rows = []
    for fid in TRANSACTION_FIELDS:
        holder = field(node['raw'], fid)
        if not holder or holder.kind != 'object':
            continue
        for slot_fid, _, slot in holder.value['fields']:
            if slot.kind != 'map' or (slot_fid & 0xFFFFFFFF) not in TRANSACTION_SLOTS:
                continue
            for key, amount in slot.value:
                raw = key_value(key)
                if not isinstance(raw, int):
                    continue
                rows.append(dict(field_id='%08x' % fid, slot_field_id='%08x' % (slot_fid & 0xFFFFFFFF),
                                 target_guid=guid_text(raw), amount=numeric(amount),
                                 evidence_offset=slot.start))
    return rows


def scan(db_path=DEFAULT_DB, limit=None):
    started = time.monotonic()
    db = connect(db_path, writable=True)
    archives, entries = {}, {}
    try:
        db.execute('PRAGMA busy_timeout=60000')
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=NORMAL')
        db.executescript(SCHEMA)
        db.execute('PRAGMA cache_size=-131072')
        sources = [dict(r) for r in db.execute('SELECT * FROM sources')]
        for source in sources:
            if sha256_file(source['path']) != source['sha256']:
                raise ValueError('Source archive changed; actor scan refused')
            if source['kind'] == 'gom':
                archives[source['id']] = Myp(source['path'])
                entries[source['id']] = {(e['sh'], e['ph']): e for e in archives[source['id']].entries}
        by_fqn, by_guid, quest_by_low48 = {}, {}, {}
        for row in db.execute('SELECT id,guid,fqn,namespace FROM entities'):
            record = dict(row)
            by_fqn[row['fqn']] = record
            by_guid[row['guid']] = record
            if row['namespace'] in ('qst', 'stg'):
                quest_by_low48.setdefault(int(row['guid'], 16) & ((1 << 48) - 1), record)
        conversations = [dict(r) for r in db.execute('''SELECT e.*,a.source_id,a.sh,a.ph
            FROM entities e JOIN assets a ON a.id=e.asset_id
            WHERE e.namespace='cnv' ORDER BY e.id''')]
        if limit is not None:
            conversations = conversations[:limit]
        counts = Counter()
        type_enums, participant_kinds = Counter(), Counter()
        identity_sources = Counter()
        transaction_shape = Counter()
        samples = defaultdict(list)
        db.execute('BEGIN IMMEDIATE')
        for index, conversation in enumerate(conversations, 1):
            eid = conversation['id']
            source_id = conversation['source_id']
            body = archives[source_id].read(entries[source_id][conversation['sh'], conversation['ph']])
            if hashlib.sha256(body).hexdigest() != conversation['payload_sha256']:
                counts['payload_mismatch'] += 1
                continue
            try:
                root, _, nodes = decode(body, strict=False)
            except (ValueError, UnicodeError, OverflowError) as error:
                counts['decode_failed'] += 1
                db.execute('INSERT INTO issues(stage,asset_id,message) VALUES(?,?,?)',
                           ('conversation_actor_scan', conversation['asset_id'],
                            '%s: %s' % (conversation['fqn'], error)))
                continue
            counts['scanned'] += 1
            type_value = numeric(field(root, CONVERSATION_TYPE))
            type_enums[type_value] += 1
            default_actor = numeric(field(root, DEFAULT_ACTOR)) or None
            cast = participants_of(root, body)
            group = field(root, PARTICIPANTS)
            for table in ('conversation_node_transactions', 'conversation_node_quest_steps',
                          'conversation_node_quests', 'conversation_speaker_identities',
                          'conversation_participants'):
                db.execute('DELETE FROM %s WHERE entity_id=?' % table, (eid,))
            db.execute('''INSERT INTO conversation_properties VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(entity_id) DO UPDATE SET payload_sha256=excluded.payload_sha256,
                parser_version=excluded.parser_version,conversation_type_enum=excluded.conversation_type_enum,
                default_actor_guid=excluded.default_actor_guid,stage_fqns_json=excluded.stage_fqns_json,
                participants=excluded.participants,evidence_offset=excluded.evidence_offset''',
                       (eid, conversation['payload_sha256'], VERSION, type_value, guid_text(default_actor),
                        json.dumps(stages_of(root)), len(cast), group.start if group else None))
            cast_rows = []
            for row in cast:
                target = by_fqn.get(row['fqn'])
                participant_kinds[(row['type_enum'], row['namespace'],
                                   'indexed' if target else 'not_indexed')] += 1
                cast_rows.append((eid, row['slot_key'], row['fqn'], row['namespace'], row['type_enum'],
                                  target['id'] if target else None, target['guid'] if target else None,
                                  row['evidence_offset'], row['evidence_hex']))
                counts['participants'] += 1
            db.executemany('INSERT OR REPLACE INTO conversation_participants VALUES(?,?,?,?,?,?,?,?,?)', cast_rows)
            # A declared participant that the object index does not contain is the
            # only candidate an unknown GUID in this conversation may stand for.
            unindexed = [row for row in cast
                         if row['fqn'] not in by_fqn and row['namespace'] in ('npc', 'plc', 'dyn', 'spn')]
            unknown_guids = sorted({guid_text(numeric(field(node['raw'], NODE_SPEAKER)))
                                    for node in nodes.values()
                                    if numeric(field(node['raw'], NODE_SPEAKER))}
                                   - set(by_guid))
            forced = unindexed[0] if len(unindexed) == 1 and len(unknown_guids) == 1 else None
            identity_rows, quest_rows, step_rows, transaction_rows = [], [], [], []
            for node_id, node in nodes.items():
                speaker = numeric(field(node['raw'], NODE_SPEAKER))
                if speaker:
                    guid = guid_text(speaker)
                    known = by_guid.get(guid)
                    if known:
                        identity_sources[known['namespace'] + '_object_index'] += 1
                        identity_rows.append((eid, node_id, guid, known['fqn'], known['namespace'],
                                              'object_guid_index', 'entities.guid match'))
                    elif forced is not None:
                        identity_sources['declared_manifest_elimination'] += 1
                        identity_rows.append((eid, node_id, guid, forced['fqn'], forced['namespace'],
                                              'declared_manifest_elimination',
                                              'Sole unindexed actor in the declared participant manifest at payload '
                                              'offset %d; sole unresolved speaker GUID in this conversation'
                                              % forced['evidence_offset']))
                    else:
                        identity_sources['unresolved'] += 1
                quest = field(node['raw'], NODE_QUEST)
                quest_value = numeric(quest)
                if quest_value:
                    guid = guid_text(quest_value)
                    target = by_guid.get(guid)
                    counts['node_quest_refs'] += 1
                    counts['node_quest_refs_resolved' if target else 'node_quest_refs_unresolved'] += 1
                    quest_rows.append((eid, node_id, guid, target['id'] if target else None,
                                       target['fqn'] if target else None, quest.start,
                                       body[quest.start:quest.end].hex()))
                steps, undecoded = quest_steps_of(node, quest_by_low48)
                counts['quest_step_values_undecoded'] += undecoded
                for row in steps:
                    counts['quest_step_refs'] += 1
                    step_rows.append((eid, node_id, row['field_id'], row['raw_value'], row['quest_entity_id'],
                                      row['quest_fqn'], row['step_index'], row['evidence_offset']))
                for row in transactions_of(node):
                    target = by_guid.get(row['target_guid'])
                    counts['transactions'] += 1
                    transaction_shape[(row['field_id'], row['slot_field_id'],
                                       target['namespace'] if target else 'unresolved')] += 1
                    if target and len(samples[row['field_id'] + '/' + row['slot_field_id']]) < 6:
                        samples[row['field_id'] + '/' + row['slot_field_id']].append(
                            dict(conversation=conversation['fqn'], node_id=node_id,
                                 target=target['fqn'], amount=row['amount']))
                    transaction_rows.append((eid, node_id, row['field_id'], row['slot_field_id'],
                                             row['target_guid'], target['id'] if target else None,
                                             target['fqn'] if target else None, row['amount'],
                                             row['evidence_offset']))
            db.executemany('INSERT OR REPLACE INTO conversation_speaker_identities VALUES(?,?,?,?,?,?,?)', identity_rows)
            db.executemany('INSERT OR REPLACE INTO conversation_node_quests VALUES(?,?,?,?,?,?,?)', quest_rows)
            db.executemany('INSERT OR REPLACE INTO conversation_node_quest_steps VALUES(?,?,?,?,?,?,?,?)', step_rows)
            db.executemany('INSERT OR REPLACE INTO conversation_node_transactions VALUES(?,?,?,?,?,?,?,?,?)', transaction_rows)
            if index % 50 == 0:
                db.commit()
                db.execute('BEGIN IMMEDIATE')
            if index % 1000 == 0 or index == len(conversations):
                print(json.dumps(dict(processed=index, total=len(conversations),
                                      elapsed_s=round(time.monotonic() - started, 1))), flush=True)
        db.commit()
        for source in sources:
            if sha256_file(source['path']) != source['sha256']:
                raise ValueError('Source changed during the actor scan; discard this result')
        report = dict(parser_version=VERSION, finished_utc=utc(),
                      elapsed_s=round(time.monotonic() - started, 1),
                      conversations=len(conversations), counts=dict(counts),
                      conversation_type_enum={str(k): v for k, v in sorted(type_enums.items(), key=lambda x: str(x[0]))},
                      participant_type_enum={str(k): v for k, v in sorted(participant_kinds.items(), key=lambda x: str(x[0]))},
                      speaker_identity_sources=dict(identity_sources),
                      transaction_field_shape={str(k): v for k, v in sorted(transaction_shape.items(), key=lambda x: str(x[0]))},
                      transaction_samples={k: v for k, v in samples.items()},
                      stored=dict(participants=db.execute('SELECT count(*) FROM conversation_participants').fetchone()[0],
                                  speaker_identities=db.execute('SELECT count(*) FROM conversation_speaker_identities').fetchone()[0],
                                  node_quests=db.execute('SELECT count(*) FROM conversation_node_quests').fetchone()[0],
                                  node_quest_steps=db.execute('SELECT count(*) FROM conversation_node_quest_steps').fetchone()[0],
                                  node_transactions=db.execute('SELECT count(*) FROM conversation_node_transactions').fetchone()[0]),
                      policy='Declared references only. A quest reference is not a proven active stage, '
                             'and a transaction field id is not a proven cost/reward direction.')
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        print(json.dumps({k: v for k, v in report.items() if k != 'transaction_samples'},
                         ensure_ascii=True), flush=True)
        return report
    finally:
        for archive in archives.values():
            archive.f.close()
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int)
    scan(limit=parser.parse_args().limit)
