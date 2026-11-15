"""Recover string-table paths the GOM never names, by full 64-bit path hash.

Candidates come from four sources, all literal or compositional, never from
similar text or nearby ids:

* names that appear as text inside the shipped client files;
* an exhaustive search of short names;
* names composed from the vocabulary the known client table names are built
  from, which reconstructs 118 of the 149 known client names and so is a
  measured generator rather than a guess;
* for each table whose path is unknown, names composed from that table's own
  frequent English words, since a table's name usually describes what it holds.

Every hit is re-verified with the scalar archive hash and refused if two
different candidate strings claim the same asset.

A recovered path is file identity. It is not usage context, a widget meaning, a
speaker or a quest, and it does not make the records in that table ready to
translate.
"""
import argparse
from collections import Counter
import itertools
import json
import re
import time

from context_build import DEFAULT_DB, ROOT
from context_query import connect
from ftsig import hashlittle2
from lookup3_batch import hash_many
from signature_audit import GAME, sha256_file

REPORT = ROOT / 'out/stb_path_recovery.json'
PREFIX = '/resources/en-us/str/'
SUBDIRS = ('', 'gui/', 'sys/', 'ui/', 'cnv/', 'client/', 'interface/')
LITERAL_SOURCES = (GAME / 'swtor/retailclient/swtor.exe',
                   GAME / 'swtor/retailclient/client_defaults.ini',
                   ROOT / 'out/client.gom')
TOKEN = re.compile(rb'[A-Za-z_][A-Za-z0-9_./-]{2,120}')
UTF16_TOKEN = re.compile(rb'(?:[A-Za-z0-9_./-]\x00){4,120}')
NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_./-]{2,120}')
ALPHA = 'abcdefghijklmnopqrstuvwxyz'
ALNUM = ALPHA + '0123456789_'
# Word endings that recur across the known client table names.
NAME_SUFFIXES = ('', 's', 'window', 'panel', 'categories', 'category', 'names', 'name', 'list', 'text',
                 'tooltip', 'tooltips', 'bar', 'frame', 'screen', 'dialog', 'menu', 'tab', 'types', 'type',
                 'descriptions', 'description', 'titles', 'title', 'labels', 'label', 'errors', 'error',
                 'messages', 'message', 'items', 'item', 'entries', 'entry', 'strings', 'info', 'status',
                 'state', 'missions', 'mission', 'rewards', 'reward', 'results', 'result', 'slots', 'slot',
                 'groups', 'group')
STOP_WORDS = frozenset(
    'the and for you your with that this from have has was are not but all can out get now one two been '
    'will when who what why how its his her their they them then than there here only also more most some '
    'such very just like into over under about after before does did done'.split())


def known_client_names(paths):
    """The leaf names of string tables the client owns, not content tables."""
    names = set()
    for path in paths:
        rest = path.removeprefix(PREFIX).removesuffix('.stb')
        parts = rest.split('/')
        if len(parts) == 1 or parts[0] in ('gui', 'sys', 'ui'):
            names.add(parts[-1])
    return names


def split_name(name, vocabulary, limit=3):
    """Split a name into at most `limit` vocabulary words, longest match first."""
    if not name:
        return []
    if limit == 0:
        return None
    for size in range(min(len(name), 20), 2, -1):
        head = name[:size]
        if head in vocabulary:
            rest = split_name(name[size:], vocabulary, limit - 1)
            if rest is not None:
                return [head] + rest
    return None


def name_components(names, vocabulary):
    """The words the known client table names decompose into."""
    components = Counter()
    for name in names:
        for segment in name.split('_'):
            pieces = split_name(segment, vocabulary)
            components.update(pieces if pieces else [segment])
    return sorted(components)


def literal_names():
    """Collect candidate table names that appear verbatim in client files."""
    names = {}
    for path in LITERAL_SOURCES:
        if not path.is_file():
            continue
        data = path.read_bytes()
        digest = sha256_file(path)
        for match in TOKEN.finditer(data):
            names.setdefault(match.group().decode('ascii').lower(),
                             dict(source=path.name, source_sha256=digest, offset=match.start(),
                                  encoding='ascii'))
        for match in UTF16_TOKEN.finditer(data):
            token = match.group()[::2].decode('ascii', 'ignore')
            if NAME.fullmatch(token):
                names.setdefault(token.lower(), dict(source=path.name, source_sha256=digest,
                                                     offset=match.start(), encoding='utf-16le'))
    return names


def recover(db_path=DEFAULT_DB, apply=False, max_short=4, compose=True):
    started = time.monotonic()
    db = connect(db_path, writable=apply)
    try:
        unknown = {(r['sh'], r['ph']): dict(r) for r in db.execute('''SELECT a.id,a.sh,a.ph,
            (SELECT count(*) FROM occurrences o WHERE o.asset_id=a.id AND o.byte_length>0) AS nonempty_records,
            (SELECT count(*) FROM occurrences o WHERE o.asset_id=a.id AND o.byte_length>0
                AND NOT EXISTS(SELECT 1 FROM ref_occurrences x WHERE x.occurrence_id=o.id)) AS unlinked_records
            FROM assets a JOIN sources s ON s.id=a.source_id
            WHERE s.kind='english' AND a.internal_path IS NULL''')}
        taken = {r[0] for r in db.execute('SELECT internal_path FROM assets WHERE internal_path IS NOT NULL')}
        found, batch, meta, tested = {}, [], [], 0

        def flush():
            nonlocal tested
            if not batch:
                return
            for key, (path, evidence) in zip(hash_many([p.encode('ascii') for p in batch]), meta):
                asset = unknown.get(key)
                if asset is None:
                    continue
                if hashlittle2(path.encode('ascii')) != key:
                    raise ValueError('Scalar path-hash verification failed for ' + path)
                if key in found and found[key]['internal_path'] != path:
                    raise ValueError('Two candidate paths claim one asset: %s and %s'
                                     % (found[key]['internal_path'], path))
                found.setdefault(key, dict(asset_id=asset['id'], sh=key[0], ph=key[1], internal_path=path,
                                           nonempty_records=asset['nonempty_records'],
                                           unlinked_records=asset['unlinked_records'],
                                           evidence=evidence, usage_proven=False))
            tested += len(batch)
            batch.clear()
            meta.clear()

        def add(path, evidence):
            if path in taken:
                return
            batch.append(path)
            meta.append((path, evidence))
            if len(batch) >= 100000:
                flush()

        def add_name(name, evidence, subdirs=SUBDIRS[:5]):
            if not name or len(name) > 48 or not name[0].isalpha():
                return
            for subdir in subdirs:
                add(PREFIX + subdir + name + '.stb', evidence)

        names = literal_names()
        for token, origin in names.items():
            base = token.strip('/').replace('.', '/')
            if not base or len(base) > 120:
                continue
            for subdir in SUBDIRS:
                add(PREFIX + subdir + base + '.stb',
                    'Literal name %r at offset %d of %s (%s, sha256 %s); full 64-bit lookup3 path hash'
                    % (origin.get('raw', token), origin['offset'], origin['source'], origin['encoding'],
                       origin['source_sha256'][:16]))
        flush()
        for subdir in SUBDIRS[:5]:
            for length in range(1, max_short + 1):
                alphabet = ALPHA if length >= 5 else ALNUM
                for combination in itertools.product(alphabet, repeat=length):
                    add(PREFIX + subdir + ''.join(combination) + '.stb',
                        'Exhaustive search of names up to %d characters under %r; full 64-bit lookup3 path hash'
                        % (max_short, PREFIX + subdir))
                flush()
        flush()
        if compose:
            vocabulary = set(names)
            client = known_client_names(taken)
            components = name_components(client, vocabulary)
            composed = ('Composed from the vocabulary the %d known client table names are built from '
                        '(%d components); full 64-bit lookup3 path hash' % (len(client), len(components)))
            for first in components:
                add_name(first, composed)
                add_name(first + 's', composed)
                for second in components:
                    add_name(first + second, composed)
                    add_name(first + '_' + second, composed)
                flush()
            literal_suffix = ('Client literal joined with a recurring table-name ending; '
                              'full 64-bit lookup3 path hash')
            for first in sorted(vocabulary):
                for ending in NAME_SUFFIXES:
                    add_name(first + ending, literal_suffix, SUBDIRS[:3])
                if len(batch) >= 100000:
                    flush()
            flush()
            # A table's own words are a strong prior for its own name.
            for key, asset in sorted(unknown.items(), key=lambda kv: -kv[1]['nonempty_records']):
                words = Counter()
                for (text,) in db.execute(
                        'SELECT t.text FROM occurrences o JOIN texts t ON t.sha256=o.text_sha256 '
                        'WHERE o.asset_id=? AND o.byte_length>0 LIMIT 4000', (asset['id'],)):
                    for run in re.findall(r'[A-Za-z]{3,18}', text):
                        run = run.lower()
                        if run not in STOP_WORDS:
                            words[run] += 1
                seeds = [word for word, _ in words.most_common(60)]
                seeded = ('Composed from the frequent English words of the table itself; '
                          'full 64-bit lookup3 path hash')
                for first in seeds:
                    for ending in NAME_SUFFIXES:
                        add_name(first + ending, seeded)
                        if ending:
                            add_name(first + '_' + ending, seeded)
                for first, second in itertools.permutations(seeds[:30], 2):
                    add_name(first + second, seeded)
                    add_name(first + '_' + second, seeded)
                for first in seeds[:30]:
                    for second in sorted(client):
                        add_name(first + second, seeded)
                        add_name(second + first, seeded)
                flush()
        rows = sorted(found.values(), key=lambda r: -r['unlinked_records'])
        if apply:
            db.execute('PRAGMA busy_timeout=60000')
            with db:
                for row in rows:
                    db.execute('''UPDATE assets SET internal_path=?,path_evidence=? WHERE id=? AND internal_path IS NULL''',
                               (row['internal_path'], row['evidence'], row['asset_id']))
        report = dict(finished_s=round(time.monotonic() - started, 1), applied=apply,
                      english_assets_without_path=len(unknown), literal_names=len(names),
                      candidates_tested=tested, paths_recovered=len(rows),
                      nonempty_records_in_recovered_tables=sum(r['nonempty_records'] for r in rows),
                      unlinked_records_in_recovered_tables=sum(r['unlinked_records'] for r in rows),
                      path_is_file_identity_not_usage_context=True, matches=rows)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({k: v for k, v in report.items() if k != 'matches'}, indent=2), flush=True)
        for row in rows:
            print('  %-58s unlinked=%d' % (row['internal_path'], row['unlinked_records']), flush=True)
        return report
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--max-short', type=int, default=4)
    parser.add_argument('--no-compose', action='store_true')
    arguments = parser.parse_args()
    recover(apply=arguments.apply, max_short=arguments.max_short, compose=not arguments.no_compose)
