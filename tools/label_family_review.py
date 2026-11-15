"""Approve a root label table as a translatable family.

Some string tables carry no reference from any GOM object, UI movie or gamedata
definition, yet plainly hold live, player-visible text: ``str/qst.stb`` holds
quest names and objectives, ``str/npc.stb`` holds NPC display names,
``str/abl.stb`` holds ability names and descriptions. The client resolves these
in code, so there is no data-level reference to find -- which is why the usage
scan reports nothing for them.

What CAN be established is the family: the table is identified by its 64-bit
lookup3 path hash, its name states what it holds, and its own records agree
with that name. A named reviewer signs that, and every record of the table gets
a reviewed ``client_label_family`` fact. The gate then treats the record as
having usage evidence and adds
``usage_is_a_reviewed_label_family_not_a_screen_reference``, because which
screen draws a given record remains unknown.

This is deliberately NOT ``ui_surface``: these are not interface surfaces, and
``ui_surface_review.py`` is right to refuse them.

Refused on purpose:

* a table with no known path -- its identity is a bare hash with no name, so
  there is nothing to review the content against;
* ``gui/credits.stb`` -- personal names, which the policy reproduces verbatim;
* anything under ``str/test/`` -- developer data;
* ``gui/hyperlinks.stb`` -- web addresses, which are tokens, not text.

Nothing is written without --apply.
"""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

from context_build import DEFAULT_DB, ROOT
from context_query import connect, import_facts

PROPOSAL = ROOT / 'out/label_family_proposal.json'
PLACEHOLDERS = {'', 'your name', 'reviewer', 'tbd', 'todo', 'name', 'xxx', '...'}

# The families this tool will consider at all: a root table directly under
# /resources/en-us/str/ whose name is a known content namespace. The name is
# the family claim; the sample rows in the proposal are how a reviewer checks it.
ELIGIBLE = re.compile(r'^/resources/en-us/str/(qst|npc|abl|itm|ach|plc|cdx|tal|mpn|dec|rdd|apt|lky|mrp)\.stb$')

REFUSED = (
    ('/resources/en-us/str/gui/credits.stb', 'personal names; the policy reproduces them verbatim'),
    ('/resources/en-us/str/gui/hyperlinks.stb', 'web addresses are tokens, not translatable text'),
)
REFUSED_PREFIX = ('/resources/en-us/str/test/',)

NO_USAGE = """NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
 AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
 AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
 AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)
 AND NOT EXISTS(SELECT 1 FROM facts f WHERE f.occurrence_id=o.id AND f.confidence='reviewed')"""


def signature(value, field):
    """Refuse an unsigned or placeholder approval: it records who decided, and when."""
    text = (value or '').strip()
    if not text or text.casefold() in PLACEHOLDERS:
        raise ValueError('Fill in %r before applying: an approval records who decided and when' % field)
    if field == 'date' and not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', text):
        raise ValueError('date must be an ISO day, for example 2026-11-04')
    return text


def refusal(path):
    """Why this table may not be approved as a label family, or None."""
    if not path:
        return 'the table has no known path, so its identity is a bare hash with no name to review against'
    for refused, why in REFUSED:
        if path == refused:
            return why
    for prefix in REFUSED_PREFIX:
        if path.startswith(prefix):
            return 'developer test data'
    if not ELIGIBLE.match(path):
        return 'not a root label table of a known content namespace'
    return None


def propose(db_path=DEFAULT_DB, out=None):
    """List the candidate families with sample rows, for a person to check."""
    out = Path(out) if out else PROPOSAL
    db = connect(db_path)
    try:
        db.execute('PRAGMA cache_size=-262144')
        rows = db.execute("""SELECT a.id, a.internal_path, a.path_evidence, count(*) n
            FROM occurrences o JOIN assets a ON a.id=o.asset_id
            WHERE o.byte_length>0 AND """ + NO_USAGE + """
            GROUP BY a.id ORDER BY n DESC""").fetchall()
        families, refused = [], []
        for row in rows:
            why = refusal(row['internal_path'])
            entry = dict(table_path=row['internal_path'], records=row['n'])
            if why:
                refused.append(dict(entry, refused_because=why))
                continue
            entry['samples'] = [r[0][:90] for r in db.execute(
                """SELECT x.text FROM occurrences o JOIN texts x ON x.sha256=o.text_sha256
                   WHERE o.asset_id=? AND o.byte_length>0 ORDER BY o.ordinal LIMIT 5""", (row['id'],))]
            entry['path_evidence'] = row['path_evidence'] or 'typed table reference'
            entry['label_family'] = Path(row['internal_path']).stem
            entry['approve'] = True
            families.append(entry)
        document = dict(schema='label_family_approval', reviewer=None, date=None,
                        instructions=[
                            'Set reviewer to the person deciding and date to the ISO day.',
                            'Check each family against its samples; set approve false to leave one out.',
                            'label_family is stored on every record of that table as the reviewed fact.',
                            'Then run: python tools/label_family_review.py --approve <this file> --apply',
                        ],
                        proposed_records=sum(f['records'] for f in families),
                        refused_records=sum(r['records'] for r in refused),
                        evidence_note=('The family is established: a hash-verified table whose name and '
                                       'content agree. The screen that draws each record is NOT '
                                       'established, and every packet says so.'),
                        families=families,
                        refused=sorted(refused, key=lambda r: -r['records']))
        out.write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return document
    finally:
        db.close()


def approve(decision_file, db_path=DEFAULT_DB, apply=False):
    document = json.loads(Path(decision_file).read_text(encoding='utf-8'))
    shared = dict(reviewer=document.get('reviewer'), date=document.get('date'))
    decisions = [d for d in document.get('families', []) if d.get('approve', True)]
    if not decisions:
        raise ValueError('No approved family in ' + str(decision_file))
    db = connect(db_path, writable=apply)
    written = Counter()
    try:
        db.execute('PRAGMA busy_timeout=120000')
        for decision in decisions:
            path = decision.get('table_path')
            family = decision.get('label_family') or (Path(path).stem if path else None)
            if not path or not family:
                raise ValueError('Each approval needs table_path and label_family')
            why = refusal(path)
            if why:
                raise ValueError('%s may not be approved as a label family: %s' % (path, why))
            reviewer = signature(decision.get('reviewer') or shared['reviewer'], 'reviewer')
            date = signature(decision.get('date') or shared['date'], 'date')
            asset = db.execute('SELECT id,path_evidence FROM assets WHERE internal_path=?', (path,)).fetchone()
            if not asset:
                raise ValueError('No indexed table at ' + path)
            evidence = ('Label family review of %s by %s on %s; path established by %s. The family is '
                        'established; the screen that draws each record is not, because the client '
                        'resolves these labels in code rather than through a data reference.'
                        % (path, reviewer, date, asset['path_evidence'] or 'typed table reference'))
            # Only the records this approval is actually for: the ones with no
            # usage evidence of their own. Most of itm.stb and npc.stb is already
            # referenced key-level by the items and NPCs that use it, and giving
            # those a label-family fact would attach the weaker
            # "family, not a screen reference" advisory to records that have
            # something better.
            rows = [dict(uid=r['uid'], field='client_label_family', value=family, confidence='reviewed',
                         evidence=evidence, source_text_sha256=r['text_sha256'])
                    for r in db.execute('SELECT o.uid,o.text_sha256 FROM occurrences o '
                                        'WHERE o.asset_id=? AND o.byte_length>0 AND ' + NO_USAGE,
                                        (asset['id'],))]
            written[path] = len(rows)
            if apply:
                for start in range(0, len(rows), 2000):
                    import_facts(db, rows[start:start + 2000])
        return dict(applied=apply, families=len(decisions), records=dict(written),
                    total_records=sum(written.values()))
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--propose', action='store_true')
    parser.add_argument('--approve')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.approve:
        result = approve(args.approve, args.db, args.apply)
    else:
        document = propose(args.db)
        result = {k: v for k, v in document.items() if k not in ('families', 'refused', 'instructions')}
        result['families'] = [dict(table_path=f['table_path'], records=f['records']) for f in document['families']]
        result['proposal_file'] = str(PROPOSAL)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
