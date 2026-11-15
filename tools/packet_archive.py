"""Keep the packet every accepted translation was written against.

A translation records its ``context_sha256``, which says WHICH context was used
but not WHAT it said. On 2026-11-04 that difference cost us the provenance of
168 of the 184 translations that existed: the batches had been regenerated under
a new policy and the packets those translations came from no longer existed.

So an accepted translation now archives its packet first and is written to the
database second. If the archive cannot be written, nothing is accepted -- a
translation without its context is the thing we are trying to avoid.

The file is named by the packet's own ``context_sha256``, so the ``origin``
column of ``translations`` (``packet:<sha>``) is already the pointer to it, and
two translations made against the same context share one file.
"""
import json
import os
from pathlib import Path

from context_build import ROOT

ARCHIVE = ROOT / 'backup/translated_packets'


def path_for(context_sha256, archive=None):
    """Where the packet with this fingerprint is kept.

    Sharded by the first two hex characters: 256 directories instead of one
    holding hundreds of thousands of files.
    """
    sha = str(context_sha256 or '').strip().lower()
    if len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
        raise ValueError('context_sha256 must be 64 hex characters, got %r' % (context_sha256,))
    return Path(archive or ARCHIVE) / sha[:2] / (sha + '.json')


def store(context, archive=None):
    """Archive this packet. Returns (path, already_present).

    Writing is atomic: a temporary file in the same directory, then a rename, so
    a half-written packet never appears under the real name. An existing file is
    left alone -- the fingerprint covers the whole packet, so a file under that
    name already holds exactly this content.
    """
    sha = context.get('context_sha256')
    target = path_for(sha, archive)
    if target.exists():
        return target, True
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix('.json.part')
    temporary.write_text(json.dumps(context, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temporary, target)
    return target, False


def audit(db, archive=None):
    """Which packet-origin translations still have their packet, and which do not."""
    rows = db.execute("""SELECT o.uid, t.context_sha256, t.status FROM translations t
                         JOIN occurrences o ON o.id=t.occurrence_id
                         WHERE t.origin LIKE 'packet:%'""").fetchall()
    kept, lost = [], []
    for row in rows:
        sha = row['context_sha256'] if not isinstance(row, tuple) else row[1]
        uid = row['uid'] if not isinstance(row, tuple) else row[0]
        try:
            present = path_for(sha, archive).exists()
        except ValueError:
            present = False
        (kept if present else lost).append(dict(uid=uid, context_sha256=sha))
    return dict(translations_from_packets=len(rows), packet_kept=len(kept), packet_lost=len(lost),
                lost=lost[:50],
                note=('A lost packet means the context that translation was written against cannot be '
                      'read back. Translations accepted before the archive existed are the expected '
                      'cause; a lost packet on a later translation is a fault.'))


def main():
    import argparse
    import sqlite3
    from context_build import DEFAULT_DB
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    args = parser.parse_args()
    db = sqlite3.connect('file:%s?mode=ro' % str(args.db).replace(os.sep, '/'), uri=True)
    db.row_factory = sqlite3.Row
    try:
        report = audit(db)
    finally:
        db.close()
    files = sum(len(names) for _, _, names in os.walk(ARCHIVE))
    report['files_in_archive'] = files
    report['archive'] = str(ARCHIVE)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
