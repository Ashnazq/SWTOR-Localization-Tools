"""Classify records that no GOM object references, using structure, not guesses.

A record with no GOM string reference is not automatically "context unknown".
The shipped data has two structurally different cases, and they are separated
here instead of being pooled:

* The whole string table is unreferenced by every GOM object. Content tables
  (itm, npc, qst, abl ...) are referenced from GOM objects; client-owned tables
  (gui/, sys/ and the short client namespaces) are read by the client and by
  Scaleform instead, so the absence of a GOM reference is expected and is a
  property of the table, not a missing fact about the record.
* The table is referenced, but these particular keys are not. Those rows are
  orphans within live content: duplicates and removed entries.

The table path tells you which surface a record belongs to. It still does not
tell you the widget, the speaker or the quest, and this tool asserts none of
them. Text shape counters are reported so that translation risk (inflection
selectors, substitution variables, personal names) is visible per table.
"""
import argparse
from collections import Counter
import json
import re

from context_build import DEFAULT_DB, ROOT
from context_query import connect
from context_rules import protected

REPORT = ROOT / 'out/context_unlinked_classification.json'
CONTENT_NAMESPACES = ('itm', 'npc', 'qst', 'abl', 'plc', 'cdx', 'ach', 'tal', 'schem', 'mpn', 'stg', 'cnv', 'dec')
# Evidence, not a label applied by name: the credit roll alternates a role line
# with a person's name, so it is the one table whose records are mostly proper
# names that must survive translation unchanged.
CREDIT_TABLE = '/resources/en-us/str/gui/credits.stb'


def surface(path):
    if path is None:
        return 'table_path_unknown'
    name = path.removeprefix('/resources/en-us/str/')
    if name.startswith('gui/'):
        return 'client_interface_table'
    if name.startswith('sys/'):
        return 'client_system_table'
    head = name.split('/')[0].removesuffix('.stb')
    if head in CONTENT_NAMESPACES:
        return 'content_namespace_table'
    return 'client_namespace_table'


def classify(db_path=DEFAULT_DB, samples=4):
    db = connect(db_path)
    try:
        db.execute('PRAGMA cache_size=-262144')
        db.execute('PRAGMA mmap_size=4294967296')
        db.execute('CREATE TEMP TABLE unlinked AS SELECT o.id,o.asset_id,o.text_sha256,'
                   'EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id) AS ui_ref,'
                   "EXISTS(SELECT 1 FROM facts f WHERE f.occurrence_id=o.id AND f.confidence='reviewed') AS reviewed "
                   'FROM occurrences o WHERE o.byte_length>0 '
                   'AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)')
        db.execute('CREATE INDEX temp.unlinked_asset ON unlinked(asset_id)')
        total = db.execute('SELECT count(*) FROM unlinked').fetchone()[0]
        tables, surfaces, shapes = [], Counter(), Counter()
        for row in db.execute('''SELECT u.asset_id,a.internal_path,a.path_evidence,count(*) AS records,
                sum(u.ui_ref) AS with_ui_reference, sum(u.reviewed) AS with_reviewed_fact,
                (SELECT count(*) FROM occurrences o WHERE o.asset_id=u.asset_id AND o.byte_length>0) AS table_records,
                (SELECT count(*) FROM string_refs r WHERE r.target_asset_id=u.asset_id) AS references_into_table
              FROM unlinked u JOIN assets a ON a.id=u.asset_id GROUP BY 1 ORDER BY records DESC'''):
            record = dict(row)
            path = record['internal_path']
            whole = record['records'] == record['table_records']
            reference_shape = ('table_not_referenced_by_any_gom_object' if whole and not record['references_into_table']
                               else 'unreferenced_keys_in_a_referenced_table')
            counters = Counter()
            texts = db.execute('''SELECT t.text FROM unlinked u JOIN texts t ON t.sha256=u.text_sha256
                WHERE u.asset_id=?''', (record['asset_id'],)).fetchall()
            lengths = []
            for (text,) in texts:
                lengths.append(len(text))
                fields = protected(text)
                if fields['variables']:
                    counters['with_substitution_variable'] += 1
                if any('[' in variable for variable in fields['variables']):
                    counters['with_inflection_selector'] += 1
                if fields['client_escapes'] or fields['named_fields'] or fields['printf']:
                    counters['with_client_token'] += 1
                if re.search(r'\[[A-Za-z][A-Za-z /\'-]{0,30}\]', text):
                    counters['with_bracket_marker'] += 1
            entry = dict(asset_id=record['asset_id'], table_path=path,
                         table_path_evidence=record['path_evidence'],
                         surface=surface(path), reference_shape=reference_shape,
                         unlinked_records=record['records'], table_records=record['table_records'],
                         gom_references_into_table=record['references_into_table'],
                         with_ui_literal_reference=record['with_ui_reference'],
                         with_reviewed_fact=record['with_reviewed_fact'],
                         mean_length=round(sum(lengths) / max(1, len(lengths)), 1),
                         max_length=max(lengths) if lengths else 0,
                         text_shape=dict(counters),
                         samples=[r[0][:120] for r in db.execute(
                             '''SELECT t.text FROM unlinked u JOIN texts t ON t.sha256=u.text_sha256
                                WHERE u.asset_id=? LIMIT ?''', (record['asset_id'], samples))])
            if path == CREDIT_TABLE:
                entry['translation_note'] = ('Development credit roll: alternating role lines and personal names. '
                                             'Personal names must be reproduced verbatim; only the role lines are '
                                             'translatable text.')
            tables.append(entry)
            surfaces[entry['surface']] += record['records']
            shapes[reference_shape] += record['records']
        report = dict(unlinked_nonempty_records=total,
                      records_by_surface=dict(surfaces.most_common()),
                      records_by_reference_shape=dict(shapes.most_common()),
                      records_with_known_table_path=sum(t['unlinked_records'] for t in tables if t['table_path']),
                      records_with_unknown_table_path=sum(t['unlinked_records'] for t in tables if not t['table_path']),
                      tables=len(tables),
                      rules=['A table path is the surface a record belongs to, never its widget, speaker or quest.',
                             'A client-owned table has no GOM reference by construction; that is not a missing fact.',
                             'Unreferenced keys inside a referenced table are orphan rows, not proof of unused content.',
                             'Text shape counters show translation risk; they are not usage evidence.'],
                      table_detail=tables)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({k: v for k, v in report.items() if k != 'table_detail'}, indent=2, ensure_ascii=True))
        return report
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=4)
    classify(samples=parser.parse_args().samples)
