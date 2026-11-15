"""Re-derive stored protected-token sets after the token rules change.

``texts.protected_json`` is written at index time. When ``protected()`` learns a
token class the stored sets go stale, and a stale set is what the response
validator compares a translation against. This recomputes the affected rows and
reports which translations referred to them, since their packet fingerprint no
longer matches and the stored answer must be reviewed again.
"""
import argparse
import json

from context_build import DEFAULT_DB, ROOT
from context_query import connect
from context_rules import protected

REPORT = ROOT / 'out/protected_token_refresh.json'


def refresh(db_path=DEFAULT_DB, apply=False):
    db = connect(db_path, writable=apply)
    try:
        db.execute('PRAGMA busy_timeout=60000')
        changed, examined = [], 0
        for row in db.execute('SELECT sha256,text,protected_json FROM texts'):
            examined += 1
            fresh = protected(row['text'])
            if json.loads(row['protected_json']) != fresh:
                changed.append(dict(sha256=row['sha256'], text=row['text'][:120],
                                    added={k: v for k, v in fresh.items()
                                           if k in ('client_escapes', 'named_fields') and v}))
        affected = []
        digests = [entry['sha256'] for entry in changed]
        for start in range(0, len(digests), 500):
            chunk = digests[start:start + 500]
            affected.extend(dict(r) for r in db.execute(
                '''SELECT t.id,o.uid,t.status,t.origin FROM translations t JOIN occurrences o ON o.id=t.occurrence_id
                   WHERE t.source_text_sha256 IN (%s)''' % ','.join('?' * len(chunk)), chunk))
        if apply and changed:
            with db:
                for entry in changed:
                    text = db.execute('SELECT text FROM texts WHERE sha256=?', (entry['sha256'],)).fetchone()[0]
                    db.execute('UPDATE texts SET protected_json=? WHERE sha256=?',
                               (json.dumps(protected(text), ensure_ascii=False), entry['sha256']))
        gained = sum(1 for entry in changed if entry['added'])
        report = dict(applied=apply, candidate_texts_examined=examined, texts_refreshed=len(changed),
                      texts_that_gained_a_token=gained,
                      stored_translations_needing_revalidation=affected, changed=changed[:40],
                      note='A refreshed token set changes the packet fingerprint, so any stored answer for these '
                           'records is not auto-accepted; the packet must be regenerated.')
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({k: v for k, v in report.items() if k != 'changed'}, indent=2, ensure_ascii=True))
        for entry in changed[:20]:
            print('  %s  %s' % (entry['added'], entry['text'][:80]))
        return report
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    refresh(apply=parser.parse_args().apply)
