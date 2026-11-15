"""Review a string table that has no known path, by reading what is in it.

115 tables are present in the archive but no path recovery attempt has ever
named them (about 110 million candidates tried, zero hits), and no GOM object
references them, so nothing in the data says what they hold. Their 13,840
records are nevertheless live, player-visible text: crew-skill mission results,
in-game mail, legacy titles, medcenter names, taxi points, ship components.

``label_family_review.py`` refuses these on purpose: with no name, the content
cannot be checked against the name. This tool opens a different door, with the
weaker basis written into the evidence: a person reads samples spread through
the table and says what it is.

Two things make that review honest rather than a guess:

* **Spread sampling.** Samples are taken at even intervals across the whole
  table, never the first N rows. Reading the first rows of table 5886 suggests
  "class names"; sampling across it shows class names, PvP bonus titles and
  ability descriptions together. The first-rows view produced a wrong label
  during this project, which is why the spread is mandatory here.
* **`mixed` is a real answer.** A table that holds more than one kind of text
  is labelled ``mixed`` and says so; it is not forced into a tidy category.

The identity of a table with no name is its content: the asset's
``content_sha256`` plus its 64-bit path hash pair. Both go into the evidence, so
a later run can prove it reviewed the same table.

Nothing is written without --apply.
"""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

from context_build import DEFAULT_DB, ROOT
from context_query import connect, import_facts

PROPOSAL = ROOT / 'out/unnamed_family_proposal.json'
PLACEHOLDERS = {'', 'your name', 'reviewer', 'tbd', 'todo', 'name', 'xxx', '...'}
SAMPLES = 12
LABEL = re.compile(r'^[a-z][a-z0-9_]{2,40}$')

NO_USAGE = """NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
 AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
 AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
 AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)
 AND NOT EXISTS(SELECT 1 FROM facts f WHERE f.occurrence_id=o.id AND f.confidence='reviewed')"""


def signature(value, field):
    text = (value or '').strip()
    if not text or text.casefold() in PLACEHOLDERS:
        raise ValueError('Fill in %r before applying: an approval records who decided and when' % field)
    if field == 'date' and not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', text):
        raise ValueError('date must be an ISO day, for example 2026-11-04')
    return text


def spread(items, count=SAMPLES):
    """Samples at even intervals across the whole list, first and last included.

    Never the first N: a table's opening rows are not representative of it.
    """
    if len(items) <= count:
        return list(items)
    step = (len(items) - 1) / float(count - 1)
    return [items[int(round(i * step))] for i in range(count)]


def propose(db_path=DEFAULT_DB, out=None, minimum=1):
    out = Path(out) if out else PROPOSAL
    db = connect(db_path)
    try:
        db.execute('PRAGMA cache_size=-262144')
        tables = db.execute("""SELECT a.id, a.sh, a.ph, a.content_sha256, count(*) n
            FROM occurrences o JOIN assets a ON a.id=o.asset_id
            WHERE o.byte_length>0 AND (a.internal_path IS NULL OR a.internal_path='') AND """ + NO_USAGE + """
            GROUP BY a.id ORDER BY n DESC""").fetchall()
        families = []
        for row in tables:
            if row['n'] < minimum:
                continue
            texts = [r[0] for r in db.execute(
                """SELECT x.text FROM occurrences o JOIN texts x ON x.sha256=o.text_sha256
                   WHERE o.asset_id=? AND o.byte_length>0 ORDER BY o.ordinal""", (row['id'],))]
            families.append(dict(
                asset_id=row['id'], records=row['n'],
                path_hash='%08x:%08x' % (row['sh'] & 0xFFFFFFFF, row['ph'] & 0xFFFFFFFF),
                content_sha256=row['content_sha256'],
                samples_spread_across_the_table=[t.replace('\n', ' / ')[:160] for t in spread(texts)],
                label_family=None, approve=None, note=None))
        document = dict(
            schema='unnamed_family_approval', reviewer=None, date=None,
            instructions=[
                'Set reviewer to the person deciding and date to the ISO day.',
                'For each table: read the samples, write label_family (lowercase a-z0-9_) and set approve true.',
                'Samples are spread across the whole table on purpose. Judge from all of them, not the first.',
                'If a table holds more than one kind of text, label it mixed and still approve it: the '
                'records are translatable, only the single tidy category is not real.',
                'Set approve false for anything you are not willing to vouch for; it stays out.',
                'Then run: python tools/unnamed_family_review.py --approve <this file> --apply',
            ],
            tables=len(families), records=sum(f['records'] for f in families),
            evidence_note=('These tables have no name anywhere in the data. The family comes from a '
                           'person reading samples spread across the table; the identity is the content '
                           'hash and the path hash pair. The screen that draws each record is not '
                           'established, and neither is the table name.'),
            families=families)
        out.write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return document
    finally:
        db.close()


def approve(decision_file, db_path=DEFAULT_DB, apply=False):
    document = json.loads(Path(decision_file).read_text(encoding='utf-8'))
    if document.get('schema') != 'unnamed_family_approval':
        raise ValueError('Not an unnamed_family_approval file')
    shared = dict(reviewer=document.get('reviewer'), date=document.get('date'))
    decisions = [f for f in document.get('families', []) if f.get('approve') is True]
    if not decisions:
        raise ValueError('No approved family in ' + str(decision_file))
    db = connect(db_path, writable=apply)
    written = Counter()
    try:
        db.execute('PRAGMA busy_timeout=120000')
        for decision in decisions:
            asset_id = decision.get('asset_id')
            family = (decision.get('label_family') or '').strip()
            if not asset_id or not family:
                raise ValueError('Each approved table needs asset_id and label_family')
            if not LABEL.match(family):
                raise ValueError('label_family must be lowercase letters, digits and underscores: %r' % family)
            reviewer = signature(decision.get('reviewer') or shared['reviewer'], 'reviewer')
            date = signature(decision.get('date') or shared['date'], 'date')
            asset = db.execute('SELECT id,sh,ph,content_sha256,internal_path FROM assets WHERE id=?',
                               (asset_id,)).fetchone()
            if not asset:
                raise ValueError('No such table: %r' % asset_id)
            if asset['internal_path']:
                raise ValueError('%s has a known path; use label_family_review.py for it'
                                 % asset['internal_path'])
            if decision.get('content_sha256') and decision['content_sha256'] != asset['content_sha256']:
                raise ValueError('Table %s changed since the proposal was written; re-propose' % asset_id)
            samples = len(decision.get('samples_spread_across_the_table') or ())
            evidence = ('Unnamed table review by %s on %s. Identity: content sha256 %s, path hash %08x:%08x. '
                        'The table name is unknown and nothing in the data references it; the family "%s" '
                        'comes from reading %d samples spread across the table. Neither the name nor the '
                        'screen that draws each record is established.'
                        % (reviewer, date, asset['content_sha256'], asset['sh'] & 0xFFFFFFFF,
                           asset['ph'] & 0xFFFFFFFF, family, samples))
            if decision.get('note'):
                evidence += ' Reviewer note: ' + str(decision['note'])
            rows = [dict(uid=r['uid'], field='client_label_family', value=family, confidence='reviewed',
                         evidence=evidence, source_text_sha256=r['text_sha256'])
                    for r in db.execute('SELECT o.uid,o.text_sha256 FROM occurrences o '
                                        'WHERE o.asset_id=? AND o.byte_length>0 AND ' + NO_USAGE,
                                        (asset_id,))]
            written[asset_id] = len(rows)
            if apply:
                for start in range(0, len(rows), 2000):
                    import_facts(db, rows[start:start + 2000])
        return dict(applied=apply, tables=len(decisions), records=dict(written),
                    total_records=sum(written.values()))
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--propose', action='store_true')
    parser.add_argument('--approve')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--min-records', type=int, default=1)
    args = parser.parse_args()
    if args.approve:
        result = approve(args.approve, args.db, args.apply)
    else:
        document = propose(args.db, minimum=args.min_records)
        result = {k: v for k, v in document.items() if k not in ('families', 'instructions')}
        result['proposal_file'] = str(PROPOSAL)
        result['biggest'] = [dict(asset_id=f['asset_id'], records=f['records'])
                             for f in document['families'][:10]]
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
