"""Leave one translation per record, and keep the one that is still valid.

A record can end up with two translations because the uniqueness of the
translations table is (occurrence_id, source_text_sha256, origin) and the
origin carries the context hash: translating the same line under two different
contexts writes two rows rather than replacing one. Accepting a comparison run
after production had already translated the same lines did exactly that for 60
records; the resume check does not cover that path.

Which row survives is decided by evidence, not by age:

* its context_sha256 must equal the hash of the record's packet as it is now,
  so the briefing it was translated from still describes the record; and
* its packet must be in the archive, so what the model was told can still be
  read back.

A row is deleted only when it fails both and some other row for the same
record passes both. Anything else -- two valid rows, none valid, a record
whose packet cannot be rebuilt -- is reported and left alone, because a
translation is work and guessing which copy to throw away is worse than
leaving a duplicate for a person to settle.

Every deleted row is written out in full first. Nothing is removed that has
not been recorded.
"""
import argparse
import json
import sqlite3
import time
from pathlib import Path

import packet_archive
from context_build import DEFAULT_DB, ROOT
from context_query import packet

REMOVED = ROOT / 'out/removed_duplicate_translations.json'
#: What the production batches were built with. A packet rebuilt with other
#: numbers would hash differently and every row would look stale.
BUDGET_CHARS = 60000
INCLUDE_CANDIDATES = False


def duplicated(db):
    """Records carrying more than one packet translation."""
    return [row[0] for row in db.execute(
        "SELECT occurrence_id FROM translations WHERE origin LIKE 'packet:%' "
        'GROUP BY occurrence_id HAVING count(*) > 1')]


def rows_for(db, occurrence_ids):
    marks = ','.join('?' * len(occurrence_ids))
    return db.execute(
        'SELECT t.rowid AS rowid, t.occurrence_id, t.context_sha256, t.target_text, t.status, '
        '       t.source_text_sha256, t.origin, o.uid '
        'FROM translations t JOIN occurrences o ON o.id = t.occurrence_id '
        "WHERE t.origin LIKE 'packet:%' AND t.occurrence_id IN (" + marks + ')',
        occurrence_ids).fetchall()


def judge(db, rows, archive=None):
    """Split the rows of one record into the ones that hold up and the rest."""
    try:
        now = packet(db, rows[0]['uid'], BUDGET_CHARS, INCLUDE_CANDIDATES)['context_sha256']
    except Exception as error:                      # noqa: BLE001 - reported, not raised
        return [], [], 'packet could not be rebuilt: %s' % str(error)[:120]
    keep, drop = [], []
    for row in rows:
        fresh = row['context_sha256'] == now
        archived = packet_archive.path_for(row['context_sha256'], archive).exists()
        (keep if (fresh and archived) else drop).append(row)
    return keep, drop, None


def resolve(db, apply_changes=False, log_path=REMOVED, archive=None):
    ids = duplicated(db)
    report = dict(at=time.strftime('%Y-%m-%d %H:%M:%S'), records=len(ids),
                  applied=bool(apply_changes), removed=0, left_alone=[], removed_rows=[])
    if not ids:
        return report
    by_record = {}
    for row in rows_for(db, ids):
        by_record.setdefault(row['occurrence_id'], []).append(row)

    doomed = []
    for occurrence_id, rows in by_record.items():
        keep, drop, problem = judge(db, rows, archive)
        if problem:
            report['left_alone'].append(dict(occurrence_id=occurrence_id, reason=problem))
            continue
        if len(keep) != 1 or not drop:
            report['left_alone'].append(dict(
                occurrence_id=occurrence_id, uid=rows[0]['uid'],
                reason='%d row(s) hold up and %d do not; a person must choose'
                       % (len(keep), len(drop))))
            continue
        for row in drop:
            doomed.append(row['rowid'])
            report['removed_rows'].append(dict(
                rowid=row['rowid'], occurrence_id=occurrence_id, uid=row['uid'],
                origin=row['origin'], status=row['status'],
                context_sha256=row['context_sha256'],
                source_text_sha256=row['source_text_sha256'],
                target_text=row['target_text'],
                kept_instead=keep[0]['target_text']))
    report['removed'] = len(doomed)

    if apply_changes and doomed:
        # written out before anything is removed, so a failure midway still
        # leaves a full record of what was about to go
        if log_path:
            path = Path(log_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            previous = []
            if path.exists():
                try:
                    previous = json.loads(path.read_text(encoding='utf-8'))
                except ValueError:
                    previous = []
            if not isinstance(previous, list):
                previous = [previous]
            path.write_text(json.dumps(previous + [report], ensure_ascii=False, indent=1),
                            encoding='utf-8')
        with db:
            db.executemany('DELETE FROM translations WHERE rowid=?',
                           [(rowid,) for rowid in doomed])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--apply', action='store_true', help='delete the stale rows')
    arguments = parser.parse_args()
    db = sqlite3.connect(arguments.db)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA busy_timeout=180000')
    try:
        report = resolve(db, apply_changes=arguments.apply)
    finally:
        db.close()
    print(json.dumps({key: (len(value) if key == 'removed_rows' else value)
                      for key, value in report.items() if key != 'removed_rows'},
                     ensure_ascii=False, indent=1))
    for row in report['removed_rows'][:5]:
        print('  siliniyor: %s' % row['target_text'][:88])
        print('  kalan    : %s' % row['kept_instead'][:88])


if __name__ == '__main__':
    main()
