"""Regenerate the packets a glossary decision touches, into their own batch.

A term decided after the translation run cannot be patched into the finished
lines: Turkish suffixes follow the word (cirak -> ciragi, akolit -> akoliti),
and the run's own rule is that a changed glossary means changed packets, never
hand-edited ones. So the lines whose English carries the term are found in the
untouched English archive, their packets are built again -- the new glossary
entry is now inside them and their fingerprint changes with it -- and the
batch is handed to ``translate_run`` like any other.

Nothing here contacts a network or touches a translation. Replacing the old
translations is ``swap`` below, run only after the new ones validated.
"""
import argparse
import json
import re
import sqlite3
from pathlib import Path

from context_build import DEFAULT_DB, ROOT
from context_query import connect, packet
from context_rules import canonical_hash
from myp import Myp
from signature_audit import read_payload
from signature_preserving_patch import parse_stb

SOURCE = ROOT / 'backup/swtor_en-us_global_1.tor.orig'


def occurrences_with_term(db, pattern, source=SOURCE):
    """Occurrence ids whose English text matches, among lines already translated."""
    translated = {}
    for row in db.execute(
            '''SELECT a.sh, a.ph, o.k1, o.k2, o.variant, o.flag, o.id
               FROM translations t JOIN occurrences o ON o.id = t.occurrence_id
               JOIN assets a ON a.id = o.asset_id WHERE t.origin LIKE 'packet:%' '''):
        translated[tuple(row[:6])] = row[6]
    wanted = re.compile(pattern, re.IGNORECASE)
    found = []
    archive = Myp(str(source))
    try:
        for entry in archive.entries:
            try:
                records = parse_stb(read_payload(archive, entry))
            except ValueError:
                continue
            for _, key, text in records:
                identity = translated.get((entry['sh'], entry['ph']) + key)
                if identity is not None and wanted.search(text.decode('utf-8')):
                    found.append(identity)
    finally:
        archive.f.close()
    return sorted(set(found))


def export(db, identities, output, max_chars=18000):
    """Write one batch directory in the shape ``translate_run`` loads."""
    output = Path(output)
    if output.exists():
        raise ValueError('batch directory already exists: %s' % output)
    output.mkdir(parents=True)
    manifest = dict(schema_version=1, namespace='term', mode='production',
                    examined=len(identities), packets=[], review_queue=[])
    for index, identity in enumerate(identities):
        try:
            context = packet(db, identity, max_chars=max_chars)
        except ValueError as error:
            manifest['review_queue'].append(dict(occurrence_id=identity, error=str(error)))
            continue
        if not context['production_context_gate']['eligible']:
            manifest['review_queue'].append(dict(
                uid=context['target']['uid'],
                reasons=context['production_context_gate']['reasons']))
            continue
        name = '%04d-%s.json' % (index + 1, canonical_hash(context['target']['uid'])[:16])
        (output / name).write_text(json.dumps(context, ensure_ascii=False, indent=2) + '\n',
                                   encoding='utf-8')
        manifest['packets'].append(dict(
            file=name, uid=context['target']['uid'],
            source_text_sha256=context['target']['source_text_sha256'],
            context_sha256=context['context_sha256'], readiness=context['readiness']))
    manifest['exported'] = len(manifest['packets'])
    manifest['held_for_review'] = len(manifest['review_queue'])
    manifest['manifest_sha256'] = canonical_hash(manifest)
    (output / 'manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return manifest


def swap(db, batch, keep_path):
    """Retire the old translation of every line the batch has now re-translated.

    A line is touched only when a translation made against the batch's own
    packet -- the new fingerprint -- is already in the database. The retired
    rows are written to ``keep_path`` first: they are the only record of what
    the run said before the term was decided.
    """
    manifest = json.loads((Path(batch) / 'manifest.json').read_text(encoding='utf-8'))
    retired = []
    for entry in manifest['packets']:
        row = db.execute('SELECT id FROM occurrences WHERE uid=?', (entry['uid'],)).fetchone()
        if row is None:
            continue
        new_origin = 'packet:' + entry['context_sha256']
        rows = db.execute('SELECT id, origin, status, context_sha256, target_text '
                          'FROM translations WHERE occurrence_id=?', (row[0],)).fetchall()
        if not any(r[1] == new_origin for r in rows):
            continue          # not re-translated: the old line stays
        for r in rows:
            if r[1].startswith('packet:') and r[1] != new_origin:
                retired.append(dict(uid=entry['uid'], translation_id=r[0], origin=r[1],
                                    status=r[2], context_sha256=r[3], target_text=r[4]))
    keep_path = Path(keep_path)
    previous = json.loads(keep_path.read_text(encoding='utf-8')) if keep_path.exists() else []
    keep_path.write_text(json.dumps(previous + retired, ensure_ascii=False, indent=1) + '\n',
                         encoding='utf-8')
    with db:
        db.executemany('DELETE FROM translations WHERE id=?',
                       [(r['translation_id'],) for r in retired])
    return dict(retired=len(retired), kept_in=str(keep_path))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    sub = parser.add_subparsers(dest='command', required=True)
    make = sub.add_parser('export')
    make.add_argument('--pattern', required=True, help='regex over the English text')
    make.add_argument('--out', required=True)
    done = sub.add_parser('swap')
    done.add_argument('--batch', required=True)
    done.add_argument('--keep', required=True)
    arguments = parser.parse_args()
    if arguments.command == 'export':
        db = connect(arguments.db, writable=False)
        identities = occurrences_with_term(db, arguments.pattern)
        manifest = export(db, identities, arguments.out)
        print(json.dumps(dict(matched=len(identities), exported=manifest['exported'],
                              held_for_review=manifest['held_for_review']), indent=2))
    else:
        db = sqlite3.connect(arguments.db)
        print(json.dumps(swap(db, arguments.batch, arguments.keep), indent=2))


if __name__ == '__main__':
    main()
