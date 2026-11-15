"""Extract the dialogue-mode, alien-voice and action fields carried on dialogue nodes.

These three typed fields were decoded on 2026-11-04 by aggregating every
undecoded field id found in ``conversation_node_details.extra_fields_json``
(79 distinct ids over 720,572 nodes) and reading the ones that carry strings:

``0xD05D14BE``  dialogue mode: ``Default`` / ``Singleplayer`` / ``Multiplayer``.
                A mode is how the conversation is staged, not how many people
                are addressed. It does NOT establish the addressee's number, so
                it must not be used to pick a plural second person.
``0x7332DBD7``  alien voice-over assignment, e.g.
                ``cnv.alien_vo.trandoshan.male_qyzen_fess``. The species and the
                voice name are read straight out of the value; the leading
                ``male_``/``female_`` token of the voice name is the voice
                actor's register, which is evidence about the voice, not a
                claim about the character's gender.
``0x2BD6139A`` / ``0x0E062CA2``
                named node actions, e.g. ``grant_codex``, ``Travel_Path``,
                ``SetAdvancedClass``. A label names what the node triggers.

Nothing here is inferred: a row is written only when the field is present on
that node. The table is new, so no packet that already exists changes.
"""
import argparse
import json
import sqlite3

from context_build import DEFAULT_DB, ROOT

REPORT = ROOT / 'out/conversation_node_modes.json'

MODE = 0xD05D14BE
ALIEN_VO = 0x7332DBD7
ACTION_FIELDS = (0x2BD6139A, 0x0E062CA2)

SCHEMA = '''CREATE TABLE IF NOT EXISTS conversation_node_modes(
    entity_id INTEGER NOT NULL,
    node_id INTEGER NOT NULL,
    dialogue_mode TEXT,
    alien_vo_fqn TEXT,
    alien_vo_species TEXT,
    alien_vo_voice TEXT,
    action_labels_json TEXT,
    PRIMARY KEY(entity_id, node_id))'''


def collect(fields, found, depth=0):
    """Gather the three fields from a node's undecoded field tree."""
    for entry in fields or ():
        try:
            fid = int(entry['id'], 16) & 0xFFFFFFFF
        except (KeyError, ValueError, TypeError):
            continue
        value = entry.get('value') or {}
        kind = value.get('kind')
        if kind == 'string' and isinstance(value.get('value'), str):
            text = value['value']
            if fid == MODE:
                found['dialogue_mode'] = text
            elif fid == ALIEN_VO:
                found['alien_vo_fqn'] = text
            elif fid in ACTION_FIELDS:
                found.setdefault('actions', [])
                if text not in found['actions']:
                    found['actions'].append(text)
        if depth < 4:
            if kind == 'object':
                collect(value.get('fields'), found, depth + 1)
            elif kind in ('list', 'map'):
                for item in value.get('entries') or ():
                    inner = item.get('value') or {}
                    if inner.get('kind') == 'object':
                        collect(inner.get('fields'), found, depth + 1)


def split_alien_vo(fqn):
    """``cnv.alien_vo.trandoshan.male_qyzen_fess`` -> ('trandoshan', 'male_qyzen_fess')."""
    parts = fqn.split('.')
    if len(parts) >= 4 and parts[0] == 'cnv' and parts[1] == 'alien_vo':
        return parts[2], '.'.join(parts[3:])
    return None, None


def extract(db, limit=None):
    db.execute('PRAGMA busy_timeout=120000')
    db.execute('PRAGMA cache_size=-262144')
    db.execute(SCHEMA)
    sql = ('SELECT entity_id, node_id, extra_fields_json FROM conversation_node_details '
           'WHERE extra_fields_json IS NOT NULL')
    if limit:
        sql += ' LIMIT %d' % int(limit)
    rows, counts = [], {'nodes_scanned': 0, 'rows_written': 0,
                        'with_dialogue_mode': 0, 'with_alien_vo': 0, 'with_actions': 0}
    modes, species, actions = {}, {}, {}
    for entity_id, node_id, blob in db.execute(sql).fetchall():
        counts['nodes_scanned'] += 1
        try:
            fields = json.loads(blob)
        except ValueError:
            continue
        found = {}
        collect(fields, found)
        if not found:
            continue
        fqn = found.get('alien_vo_fqn')
        sp, voice = split_alien_vo(fqn) if fqn else (None, None)
        mode = found.get('dialogue_mode')
        labels = found.get('actions')
        if mode:
            counts['with_dialogue_mode'] += 1
            modes[mode] = modes.get(mode, 0) + 1
        if fqn:
            counts['with_alien_vo'] += 1
            species[sp or 'unparsed'] = species.get(sp or 'unparsed', 0) + 1
        if labels:
            counts['with_actions'] += 1
            for label in labels:
                actions[label] = actions.get(label, 0) + 1
        rows.append((entity_id, node_id, mode, fqn, sp, voice,
                     json.dumps(labels, ensure_ascii=False) if labels else None))
    with db:
        db.execute('DELETE FROM conversation_node_modes')
        db.executemany('INSERT OR REPLACE INTO conversation_node_modes'
                       '(entity_id,node_id,dialogue_mode,alien_vo_fqn,alien_vo_species,'
                       'alien_vo_voice,action_labels_json) VALUES(?,?,?,?,?,?,?)', rows)
    counts['rows_written'] = len(rows)
    return dict(counts, dialogue_modes=modes,
                alien_vo_species=dict(sorted(species.items(), key=lambda kv: -kv[1])[:20]),
                action_labels=dict(sorted(actions.items(), key=lambda kv: -kv[1])[:25]),
                policy=['A dialogue mode is staging, not addressee number.',
                        'A male_/female_ voice token is evidence about the recorded voice, '
                        'not a stated character gender.',
                        'An action label names what the node triggers; it is not a condition.'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--limit', type=int)
    args = parser.parse_args()
    db = sqlite3.connect(args.db)
    db.row_factory = sqlite3.Row
    try:
        report = extract(db, args.limit)
    finally:
        db.close()
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, indent=2, ensure_ascii=True))


if __name__ == '__main__':
    main()
