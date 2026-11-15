"""Family-level review for interface records that no reference names one by one.

A client-owned string table has no GOM reference by construction, and most of
its rows are not named by a Scaleform literal either. For those rows the
strongest evidence the shipped files offer is the table itself: a hash-verified
path, and sometimes a movie proven to read the table. That is a surface, not a
widget, so this tool does not promote it to a reviewed fact on its own.

``--propose`` writes one row per table still holding records without usage
evidence: the hash-verified path, how the path was established, whether a movie
is known to read the table, the record count, the translation risks in the text
and samples. A person reads that and decides.

``--approve`` takes the decisions back. For each approved table it writes a
reviewed ``ui_surface`` fact for every nonempty record of that table, with the
reviewer and date as the evidence, because that is what the evidence actually
is: a person's judgement about a named table, not an extracted reference.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

from context_build import DEFAULT_DB, ROOT
from context_query import connect, import_facts
from context_rules import protected

REPORT = ROOT / 'out/ui_surface_review.json'
APPROVALS = ROOT / 'out/ui_surface_approvals.json'
CONTENT_NAMESPACES = ('itm', 'npc', 'qst', 'abl', 'plc', 'cdx', 'ach', 'tal', 'schem', 'mpn', 'stg', 'cnv', 'dec')
PLACEHOLDERS = {'todo', 'tbd', 'xxx', 'name', 'your name', 'reviewer', 'adiniz', 'adınız', 'isim',
                'inceleyen', 'none', 'null', 'n/a', 'dry-run-demo', 'example', 'ornek', 'örnek'}
# Families whose contents were read before proposing them. Approving one of
# these as an ordinary translation surface would send text through that must
# not be translated, or must be decided on its own terms first.
NOT_FOR_TRANSLATION = {
    '/resources/en-us/str/gui/credits.stb':
        'Development credit roll: alternating role lines and personal names. Approving this family would send '
        '6,577 personal-name records into the ordinary translation flow. Handle the role lines separately.',
    '/resources/en-us/str/sys/localizedslashcommands.stb':
        'The records are the slash commands themselves ("/bug", "/e", "/emote", "/dismiss"). Translating them '
        'changes what the player types, so they need their own decision: each must stay unique, keep its '
        'leading slash, and the question of whether the English forms keep working is not answered here.',
    '/resources/en-us/str/gui/hyperlinks.stb':
        'Mixes bare addresses ("http://www.swtor.com/rothc") with their link labels. Addresses are protected '
        'tokens now, but 16 records are cheap to handle on their own rather than behind a family approval.',
    '/resources/en-us/str/test/abl.stb':
        'Developer test text ("Dyn Boom", "Testing"); not an interface surface. Kept in review, not deleted.',
    '/resources/en-us/str/test/itm.stb':
        'Developer test text ("Item222", "ololo"); not an interface surface. Kept in review, not deleted.',
}
# Approved families that still need a specific instruction with them.
CAUTION = {
    '/resources/en-us/str/gui/keysabbreviated.stb':
        'Abbreviated key names shown in the keybinding list: a hard width budget, and each must stay '
        'distinguishable from the others.',
    '/resources/en-us/str/gui/keys.stb':
        'Key names. Keep them distinguishable from one another and consistent with the abbreviated table.',
    '/resources/en-us/str/gui/combat.stb':
        '1,076 of these records carry English inflection selectors such as <<1[s/]>>. Keep the token exactly '
        'and build the Turkish sentence around it.',
    '/resources/en-us/str/sys/worldmap.stb':
        'Place and zone names. Mostly proper nouns; decide once which are preserved and which are translated.',
    '/resources/en-us/str/gui/emotes.stb':
        '1,348 of these records carry substitution variables for the acting and target player.',
    '/resources/en-us/str/pcs.stb':
        'Character creation labels with a narrow width budget.',
}


def proposed_surface(path):
    if not path:
        return None
    name = path.removeprefix('/resources/en-us/str/').removesuffix('.stb')
    return name


def surface_class(path):
    name = path.removeprefix('/resources/en-us/str/')
    if name.startswith('gui/'):
        return 'client_interface_table'
    if name.startswith('sys/'):
        return 'client_system_table'
    head = name.split('/')[0].removesuffix('.stb')
    return 'content_namespace_table' if head in CONTENT_NAMESPACES else 'client_namespace_table'


def signature(value, field):
    """Refuse an unsigned or placeholder approval: it records who decided, and when."""
    text = (value or '').strip()
    if not text or text.casefold() in PLACEHOLDERS:
        raise ValueError('Fill in %r before applying: an approval records who decided and when' % field)
    if field == 'date' and not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', text):
        raise ValueError('date must be an ISO day, for example 2026-11-04')
    return text


def propose_approvals(report=None, out=None):
    """Write a sign-ready approval file from the latest review dossier.

    Only tables with a hash-verified path are listed: a table whose path is
    unknown has no surface to approve. Content tables are left out because
    their unreferenced rows are orphans in live content, not an interface
    surface, and ui_surface would be the wrong field for them.
    """
    report = report or json.loads(REPORT.read_text(encoding='utf-8'))
    out = Path(out) if out else APPROVALS
    rows, skipped = [], Counter()
    for table in report['table_detail']:
        path = table['table_path']
        if not path:
            skipped['path_unknown'] += table['records_without_usage_evidence']
            continue
        kind = surface_class(path)
        if kind == 'content_namespace_table':
            skipped['content_table_orphan_rows'] += table['records_without_usage_evidence']
            continue
        note = ('%s, %d of %d records in this table have no usage reference; mean length %s, longest %d.'
                % (kind, table['records_without_usage_evidence'], table['table_records'],
                   table['mean_length'], table['max_length']))
        if table['translation_risk']:
            note += ' Translation risk: %s.' % json.dumps(table['translation_risk'], sort_keys=True)
        entry = dict(table_path=path, ui_surface=table['proposed_ui_surface'], approve=True,
                     records=table['records_without_usage_evidence'],
                     path_evidence=table['table_path_evidence'], note=note, samples=table['samples'][:4])
        if path in CAUTION:
            entry['caution'] = CAUTION[path]
        if path in NOT_FOR_TRANSLATION:
            entry.update(approve=False, do_not_approve_reason=NOT_FOR_TRANSLATION[path])
        rows.append(entry)
    rows.sort(key=lambda r: (not r['approve'], -r['records']))
    document = dict(schema='ui_surface_approval', reviewer=None, date=None,
                    instructions=['Set reviewer to the person deciding and date to the ISO day.',
                                  'Leave approve true for a family you accept as a translation surface; '
                                  'set it to false to leave that family in review.',
                                  'ui_surface is the hash-verified table identity. Change the text if you '
                                  'prefer another label; it is stored verbatim on every record.',
                                  'Then run: python tools/ui_surface_review.py --approve <this file> --apply'],
                    proposed_records=sum(r['records'] for r in rows if r['approve']),
                    withheld_records=sum(r['records'] for r in rows if not r['approve']),
                    excluded_records=dict(skipped),
                    evidence_note='Approval is a judgement about a named table, recorded as such. It '
                                  'establishes the surface, never the widget showing each record.',
                    approvals=rows)
    out.write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in document.items() if k != 'approvals'}, indent=2, ensure_ascii=True))
    for row in rows:
        print('  %-6s %7d  %-52s %-28s %s' % ('keep' if row['approve'] else 'HOLD', row['records'],
                                              row['table_path'][:52], row['ui_surface'],
                                              'caution' if row.get('caution') else ''))
    return document


def propose(db_path=DEFAULT_DB, samples=6):
    db = connect(db_path)
    try:
        db.execute('PRAGMA cache_size=-262144')
        db.execute('PRAGMA mmap_size=4294967296')
        surfaces = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='ui_surface_tables'").fetchone())
        db.execute('''CREATE TEMP TABLE pending AS SELECT o.id,o.asset_id,o.text_sha256 FROM occurrences o
            WHERE o.byte_length>0
              AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
              AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
              AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
              AND NOT EXISTS(SELECT 1 FROM facts f WHERE f.occurrence_id=o.id AND f.confidence='reviewed')''' +
            ("""\n              AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)"""
             if surfaces else ''))
        db.execute('CREATE INDEX temp.pending_asset ON pending(asset_id)')
        total = db.execute('SELECT count(*) FROM pending').fetchone()[0]
        tables = []
        for row in db.execute('''SELECT p.asset_id,a.internal_path,a.path_evidence,count(*) AS records,
                (SELECT count(*) FROM occurrences o WHERE o.asset_id=p.asset_id AND o.byte_length>0) AS table_records
              FROM pending p JOIN assets a ON a.id=p.asset_id GROUP BY 1 ORDER BY records DESC'''):
            risk = Counter()
            lengths = []
            for (text,) in db.execute('''SELECT t.text FROM pending p JOIN texts t ON t.sha256=p.text_sha256
                    WHERE p.asset_id=?''', (row['asset_id'],)):
                lengths.append(len(text))
                fields = protected(text)
                if fields['variables']:
                    risk['substitution_variable'] += 1
                if any('[' in variable for variable in fields['variables']):
                    risk['english_inflection_selector'] += 1
                if fields['client_escapes'] or fields['named_fields'] or fields['printf']:
                    risk['client_token'] += 1
                if re.match(r'\[[A-Za-z]', text):
                    risk['leading_bracket_marker'] += 1
            tables.append(dict(asset_id=row['asset_id'], table_path=row['internal_path'],
                               table_path_evidence=row['path_evidence'],
                               records_without_usage_evidence=row['records'],
                               table_records=row['table_records'],
                               movie_known_to_read_this_table=False,
                               proposed_ui_surface=proposed_surface(row['internal_path']),
                               mean_length=round(sum(lengths) / max(1, len(lengths)), 1),
                               max_length=max(lengths) if lengths else 0,
                               translation_risk=dict(risk),
                               samples=[r[0][:140] for r in db.execute(
                                   '''SELECT t.text FROM pending p JOIN texts t ON t.sha256=p.text_sha256
                                      WHERE p.asset_id=? LIMIT ?''', (row['asset_id'], samples))]))
        report = dict(records_without_usage_evidence=total, tables=len(tables),
                      records_in_tables_with_a_known_path=sum(t['records_without_usage_evidence']
                                                              for t in tables if t['table_path']),
                      records_in_tables_with_an_unknown_path=sum(t['records_without_usage_evidence']
                                                                 for t in tables if not t['table_path']),
                      how_to_approve='Copy the approved rows into a file of '
                                     '{"table_path": ..., "ui_surface": ..., "reviewer": ..., "date": ...} objects '
                                     'and run this tool with --approve <file>.',
                      rules=['A table path is a surface, never a widget, speaker or quest.',
                             'A table with no known path cannot be approved by path; it needs its own evidence.',
                             'Approval is a person\'s judgement and is recorded as such, not as an extraction.'],
                      table_detail=tables)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({k: v for k, v in report.items() if k != 'table_detail'}, indent=2, ensure_ascii=True))
        for entry in tables[:30]:
            print('  %7d  %-56s risk=%s' % (entry['records_without_usage_evidence'],
                                            (entry['table_path'] or '(path unknown)')[:56],
                                            entry['translation_risk'] or '{}'))
        return report
    finally:
        db.close()


def approve(decision_file, db_path=DEFAULT_DB, apply=False):
    document = json.loads(open(decision_file, encoding='utf-8').read())
    shared = {}
    if isinstance(document, dict):
        shared = dict(reviewer=document.get('reviewer'), date=document.get('date'))
        decisions = [d for d in document.get('approvals', []) if d.get('approve', True)]
    else:
        decisions = document
    if not isinstance(decisions, list) or not decisions:
        raise ValueError('Provide a nonempty list of approved tables')
    db = connect(db_path, writable=apply)
    written = Counter()
    try:
        db.execute('PRAGMA busy_timeout=60000')
        for decision in decisions:
            path = decision.get('table_path')
            surface = decision.get('ui_surface') or proposed_surface(path)
            if not path or not surface:
                raise ValueError('Each approval needs table_path and ui_surface')
            reviewer = signature(decision.get('reviewer') or shared.get('reviewer'), 'reviewer')
            date = signature(decision.get('date') or shared.get('date'), 'date')
            if surface_class(path) == 'content_namespace_table':
                raise ValueError('%s is a content table, not an interface surface; ui_surface is the wrong '
                                 'field for its orphan rows' % path)
            asset = db.execute('SELECT id,path_evidence FROM assets WHERE internal_path=?', (path,)).fetchone()
            if not asset:
                raise ValueError('No indexed table at ' + path)
            evidence = ('Family review of %s by %s on %s; path established by %s. Surface only: the widget '
                        'showing each record is not established.'
                        % (path, reviewer, date, asset['path_evidence'] or 'typed table reference'))
            if decision.get('caution'):
                evidence += ' Caution carried from the approval: ' + decision['caution']
            rows = [dict(uid=r['uid'], field='ui_surface', value=surface, confidence='reviewed',
                         evidence=evidence, source_text_sha256=r['text_sha256'])
                    for r in db.execute('SELECT uid,text_sha256 FROM occurrences WHERE asset_id=? AND byte_length>0',
                                        (asset['id'],))]
            written[path] = len(rows)
            if apply:
                for start in range(0, len(rows), 2000):
                    import_facts(db, rows[start:start + 2000])
        print(json.dumps(dict(applied=apply, tables=len(written), facts=sum(written.values()),
                              per_table=dict(written)), indent=2, ensure_ascii=True))
        return dict(applied=apply, facts=sum(written.values()))
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--propose', action='store_true')
    parser.add_argument('--propose-approvals', action='store_true')
    parser.add_argument('--approve')
    parser.add_argument('--apply', action='store_true')
    arguments = parser.parse_args()
    if arguments.approve:
        approve(arguments.approve, apply=arguments.apply)
    elif arguments.propose_approvals:
        propose_approvals()
    else:
        propose()
