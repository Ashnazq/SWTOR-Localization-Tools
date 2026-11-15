"""Produce every production packet batch the plan lists, resumably.

Each batch is one call of ``context_batch.export`` into its own directory, with
``skip`` advanced past the records the earlier batches took. A directory that
already exists is left alone and counted as done, so an interrupted run can be
restarted without redoing work or overwriting a batch.

No API call is made. A batch that the gate holds is reported, not retried: the
hold is the answer, and its reason is in that batch's own manifest.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import time

from batch_plan import GROUPS
from context_build import DEFAULT_DB, ROOT
from context_batch import export
from context_query import connect

REPORT = ROOT / 'out/batch_production.json'
BATCHES = ROOT / 'context'


def produce(db_path=DEFAULT_DB, batch_size=2000, namespaces=None, max_batches=None):
    if not 1 <= batch_size <= 10000:
        raise ValueError('batch_size must be between 1 and 10000')
    started = time.monotonic()
    db = connect(db_path)
    groups, totals, reasons = [], Counter(), Counter()
    try:
        db.execute('PRAGMA cache_size=-262144')
        db.execute('PRAGMA mmap_size=4294967296')
        for group in GROUPS:
            if namespaces and group['name'] not in namespaces:
                continue
            candidates = db.execute(group['sql']).fetchone()[0]
            planned = (candidates + batch_size - 1) // batch_size
            if max_batches is not None:
                planned = min(planned, max_batches)
            produced, skipped_existing, exported, held = 0, 0, 0, 0
            for index in range(planned):
                output = BATCHES / ('batch_%s_%02d' % (group['name'], index + 1))
                if output.exists():
                    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
                    skipped_existing += 1
                else:
                    manifest = export(db, output, limit=batch_size, namespace=group['name'],
                                      max_chars=group['max_chars'], skip=index * batch_size)
                    produced += 1
                exported += manifest['exported']
                held += manifest['held_for_review']
                for entry in manifest['review_queue']:
                    for reason in entry.get('reasons', ['packet_requires_review']):
                        reasons[reason] += 1
                if (index + 1) % 10 == 0 or index + 1 == planned:
                    print(json.dumps(dict(namespace=group['name'], batch=index + 1, of=planned,
                                          exported=exported, held=held,
                                          elapsed_s=round(time.monotonic() - started, 1))), flush=True)
            groups.append(dict(namespace=group['name'], candidate_records=candidates,
                               batches=planned, newly_produced=produced,
                               already_present=skipped_existing,
                               exported_packets=exported, held_for_review=held,
                               max_chars=group['max_chars']))
            totals['exported'] += exported
            totals['held'] += held
            totals['batches'] += planned
        report = dict(finished_utc=datetime.now(timezone.utc).isoformat(),
                      elapsed_s=round(time.monotonic() - started, 1), batch_size=batch_size,
                      api_calls=0, groups=groups, totals=dict(totals),
                      hold_reasons=dict(reasons.most_common()),
                      note='A held record is not a failure: the gate answered, and the reason is in '
                           'the batch manifest. Passing the gate is not language approval.')
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({k: v for k, v in report.items() if k != 'groups'}, ensure_ascii=True), flush=True)
        return report
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch-size', type=int, default=2000)
    parser.add_argument('--namespace', action='append', dest='namespaces')
    parser.add_argument('--max-batches', type=int)
    arguments = parser.parse_args()
    produce(batch_size=arguments.batch_size, namespaces=arguments.namespaces,
            max_batches=arguments.max_batches)
