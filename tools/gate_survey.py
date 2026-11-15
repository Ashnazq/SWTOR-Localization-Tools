"""Measure the production gate's dialogue verdict for every graph-linked record.

The gate's own implementation decides one packet at a time. This replays the
same dialogue rules over the whole graph so the effect of a rule change is a
counted result rather than a sampled impression. Two rule sets are evaluated:

``npc_only``      identity must be an npc object, and any stale child reference
                  in the conversation holds every line of it (the earlier rule).
``actor_aware``   identity may be an npc or a placeable object, or a name from
                  the conversation's declared participant manifest, and a stale
                  child reference holds only the lines that can reach it.

Neighbour lookup repeats ``speaking_neighbours``: walk explicit edges, stop at
the first node that carries text, and never step across a node whose text is
missing from the language archive. No branch is selected and no condition is
evaluated.
"""
import argparse
from collections import Counter, defaultdict, deque
import json

from context_build import DEFAULT_DB, ROOT
from context_query import connect

REPORT = ROOT / 'out/gate_survey.json'


def load(db):
    nodes, texts, out_edges, in_edges = {}, defaultdict(list), defaultdict(list), defaultdict(list)
    for row in db.execute('SELECT entity_id,node_id,speaker_role,speaker_guid FROM conversation_nodes'):
        nodes[(row['entity_id'], row['node_id'])] = dict(role=row['speaker_role'], guid=row['speaker_guid'])
    for row in db.execute('''SELECT t.entity_id,t.node_id,t.occurrence_id FROM conversation_node_texts t
            JOIN occurrences o ON o.id=t.occurrence_id WHERE o.byte_length>0'''):
        texts[(row['entity_id'], row['node_id'])].append(row['occurrence_id'])
    for row in db.execute('SELECT entity_id,from_id,to_id FROM conversation_edges'):
        out_edges[(row['entity_id'], row['from_id'])].append(row['to_id'])
        in_edges[(row['entity_id'], row['to_id'])].append(row['from_id'])
    npc_guids = {r[0] for r in db.execute("SELECT DISTINCT guid FROM entities WHERE namespace='npc'")}
    plc_guids = {r[0] for r in db.execute("SELECT DISTINCT guid FROM entities WHERE namespace='plc'")}
    manifest = {(r[0], r[1]) for r in db.execute(
        'SELECT entity_id,node_id FROM conversation_speaker_identities')} \
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_speaker_identities'").fetchone() else set()
    status = {r[0]: r[1] for r in db.execute('SELECT entity_id,status FROM conversation_scan_status')}
    impact = {(r[0], r[1]) for r in db.execute('SELECT entity_id,node_id FROM conversation_dangling_impact')} \
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_dangling_impact'").fetchone() else set()
    unresolved_text = {(r[0], r[1]) for r in db.execute(
        "SELECT DISTINCT entity_id,node_id FROM conversation_text_refs WHERE resolution_status<>'resolved'")}
    unreachable = {(r[0], r[1]) for r in db.execute(
        'SELECT entity_id,node_id FROM conversation_node_details WHERE reachable_from_roots=0')}
    return dict(nodes=nodes, texts=texts, out_edges=out_edges, in_edges=in_edges, npc=npc_guids, plc=plc_guids,
                manifest=manifest, status=status, impact=impact, unresolved_text=unresolved_text,
                unreachable=unreachable)


def identity(data, key, aware):
    node = data['nodes'][key]
    if node['role'] != 'npc':
        return 'not_npc'
    if node['guid'] in data['npc']:
        return 'resolved'
    if aware and node['guid'] in data['plc']:
        return 'resolved'
    if aware and key in data['manifest']:
        return 'resolved_by_manifest'
    return 'unresolved'


def frontier(data, key, reverse=False):
    edges = data['in_edges'] if reverse else data['out_edges']
    eid = key[0]
    seen, queue, result = {key[1]}, deque([key[1]]), []
    while queue and len(seen) <= 10000:
        current = queue.popleft()
        for target in edges[(eid, current)]:
            if target in seen:
                continue
            seen.add(target)
            if data['texts'].get((eid, target)):
                result.append((eid, target))
            elif (eid, target) in data['unresolved_text']:
                result.append(None)
            else:
                queue.append(target)
    return result


def survey(db_path=DEFAULT_DB):
    db = connect(db_path)
    try:
        db.execute('PRAGMA cache_size=-262144')
        db.execute('PRAGMA mmap_size=4294967296')
        data = load(db)
        verdicts = {'npc_only': Counter(), 'actor_aware': Counter()}
        reasons = {'npc_only': Counter(), 'actor_aware': Counter()}
        eligible = {'npc_only': set(), 'actor_aware': set()}
        node_keys = sorted(data['texts'])
        for key in node_keys:
            forward = frontier(data, key)
            backward = frontier(data, key, reverse=True)
            for name, aware in (('npc_only', False), ('actor_aware', True)):
                found = []
                own = identity(data, key, aware)
                if data['nodes'][key]['role'] == 'unknown':
                    found.append('speaker_unknown')
                if own == 'unresolved':
                    found.append('npc_speaker_identity_unresolved_or_ambiguous')
                if key in data['unreachable']:
                    found.append('node_not_reachable_from_declared_roots')
                if data['status'].get(key[0]) != 'parsed':
                    if aware and key not in data['impact']:
                        pass
                    else:
                        found.append('dialogue_graph_incomplete')
                if any(neighbour is None for neighbour in forward + backward):
                    found.append('adjacent_dialogue_text_missing')
                for neighbour in forward + backward:
                    if neighbour is None:
                        continue
                    if data['nodes'][neighbour]['role'] == 'unknown' or identity(data, neighbour, aware) == 'unresolved':
                        found.append('adjacent_dialogue_speaker_unresolved')
                        break
                for reason in set(found):
                    reasons[name][reason] += len(data['texts'][key])
                verdicts[name]['eligible' if not found else 'held'] += len(data['texts'][key])
                if not found:
                    eligible[name].update(data['texts'][key])
        gained = eligible['actor_aware'] - eligible['npc_only']
        lost = eligible['npc_only'] - eligible['actor_aware']
        report = dict(graph_linked_nonempty_records=sum(len(v) for v in data['texts'].values()),
                      text_bearing_nodes=len(node_keys),
                      dialogue_verdicts={name: dict(counter) for name, counter in verdicts.items()},
                      dialogue_hold_reasons={name: dict(counter.most_common()) for name, counter in reasons.items()},
                      records_eligible={name: len(value) for name, value in eligible.items()},
                      records_newly_eligible=len(gained), records_no_longer_eligible=len(lost),
                      scope='Dialogue rules only: usage references, packet truncation, reviewed conflicts and '
                            'language quality are decided per packet by context_ready.assess.')
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(report, indent=2, ensure_ascii=True))
        return report
    finally:
        db.close()


if __name__ == '__main__':
    argparse.ArgumentParser(description=__doc__).parse_args()
    survey()
