"""Plan the production packet batches: what is ready, in what order, with the commands.

Counts here are candidates per evidence class, taken straight from the index.
They are not the gate's verdict: ``context_batch.py`` applies the gate per
packet and puts whatever fails into its ``review_queue``, and that manifest is
the authoritative result. The two agreed exactly on the validation batches, so
the counts are a reliable plan, not a promise.

No API call is made here or by the batches it describes.
"""
import argparse
import json
from pathlib import Path

from context_build import DEFAULT_DB, ROOT
from context_query import connect

REPORT = ROOT / 'out/batch_plan.json'

# Each group: the batch namespace, what its usage evidence is, and the packet
# budget it needs. Dialogue packets carry neighbour lines and need the larger
# budget; interface packets are small.
# The content_wide group was retired on 2026-11-06. It existed because 102
# shared labels ("Lore", 369 references) were held by the reference-omission
# rule. Once the gate learned to state such an omission instead of blocking it
# (17.2), those records became eligible in their OWN content batches, so a
# separate group would export them twice. They are produced by `content`.
GROUPS = (
    dict(name='cnv', title='Dialogue lines reached by a conversation graph', max_chars=60000,
         evidence='GOM string reference plus a typed dialogue graph with a named speaker',
         sql='''SELECT count(DISTINCT o.id) FROM occurrences o JOIN ref_occurrences l ON l.occurrence_id=o.id
                JOIN string_refs r ON r.id=l.ref_id JOIN entities e ON e.id=r.entity_id
                WHERE o.byte_length>0 AND e.namespace='cnv' '''),
    dict(name='ui', title='Interface records with a Scaleform literal or a movie-proven table', max_chars=60000,
         evidence='Scaleform localization literal (key level) or a movie proven to read the table (surface level)',
         sql='''SELECT count(*) FROM occurrences o WHERE o.byte_length>0
                AND (EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
                     OR EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id))
                AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)'''),
    dict(name='reviewed_ui', title='Interface families a person approved', max_chars=60000,
         evidence='Reviewed ui_surface fact written by a named reviewer for a hash-verified table',
         sql='''SELECT count(DISTINCT o.id) FROM occurrences o JOIN facts f ON f.occurrence_id=o.id
                WHERE o.byte_length>0 AND f.field='ui_surface' AND f.confidence='reviewed'
                AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)'''),
    dict(name='label', title='Root label tables a person approved as a family', max_chars=60000,
         evidence='Reviewed client_label_family fact written by a named reviewer for a hash-verified '
                  'root label table (quest names, NPC names, ability text and the like)',
         sql='''SELECT count(DISTINCT o.id) FROM occurrences o JOIN facts f ON f.occurrence_id=o.id
                WHERE o.byte_length>0 AND f.field='client_label_family' AND f.confidence='reviewed'
                AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)'''),
    dict(name='content', title='Non-dialogue text a GOM object names key-level', max_chars=60000,
         evidence='GOM string reference from the object that uses the text (item, ability, quest, '
                  'npc, achievement, placeable, map note, codex, title)',
         sql='''SELECT count(*) FROM occurrences o WHERE o.byte_length>0
                AND EXISTS(SELECT 1 FROM ref_occurrences l JOIN string_refs r ON r.id=l.ref_id
                           JOIN entities e ON e.id=r.entity_id
                           WHERE l.occurrence_id=o.id AND e.namespace<>'cnv')
                AND NOT EXISTS(SELECT 1 FROM ref_occurrences l JOIN string_refs r ON r.id=l.ref_id
                           JOIN entities e ON e.id=r.entity_id
                           WHERE l.occurrence_id=o.id AND e.namespace='cnv')'''),
    dict(name='gamedata', title='Survey text verified against its XML definition', max_chars=60000,
         evidence='SurveyInstance definition in swtor_main_gamedata_1.tor whose inline English text '
                  'equals the indexed text',
         sql='''SELECT count(*) FROM occurrences o WHERE o.byte_length>0
                AND EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)'''),
)


def plan(db_path=DEFAULT_DB, batch_size=2000, out=None):
    if not 1 <= batch_size <= 10000:
        raise ValueError('batch_size must be between 1 and 10000')
    out = Path(out) if out else REPORT
    db = connect(db_path)
    try:
        db.execute('PRAGMA cache_size=-262144')
        db.execute('PRAGMA mmap_size=4294967296')
        gamedata = db.execute('''SELECT count(DISTINCT g.occurrence_id) FROM gamedata_ref_occurrences g
            JOIN occurrences o ON o.id=g.occurrence_id WHERE o.byte_length>0''').fetchone()[0] \
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='gamedata_ref_occurrences'").fetchone() else 0
        groups = []
        for group in GROUPS:
            candidates = db.execute(group['sql']).fetchone()[0]
            batches = (candidates + batch_size - 1) // batch_size
            groups.append(dict(namespace=group['name'], title=group['title'], evidence=group['evidence'],
                               candidate_records=candidates, batches=batches, max_chars=group['max_chars'],
                               commands=[('python TurkceYama/tools/context_batch.py --out '
                                          'TurkceYama/context/batch_%s_%02d --namespace %s --limit %d '
                                          '--skip %d --max-chars %d'
                                          % (group['name'], n + 1, group['name'], batch_size,
                                             n * batch_size, group['max_chars']))
                                         for n in range(min(batches, 3))],
                               remaining_batches=max(0, batches - 3),
                               note=('Each batch skips what the earlier ones took, so they follow one another; '
                                     'keep raising --skip by %d. The tool refuses to overwrite an existing '
                                     'output directory.' % batch_size)))
        held = db.execute('''SELECT count(*) FROM occurrences o WHERE o.byte_length>0
            AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)
            AND NOT EXISTS(SELECT 1 FROM facts f WHERE f.occurrence_id=o.id AND f.confidence='reviewed')''').fetchone()[0]
        report = dict(batch_size=batch_size, api_calls=0,
                      groups=groups,
                      gamedata_definition_records=gamedata,
                      records_with_no_usage_evidence_at_all=held,
                      counts_are_candidates_not_the_gate_verdict=True,
                      authoritative_result='each batch manifest: packets, review_queue and held_for_review',
                      order=['cnv — the largest and best evidenced group; speaker, neighbours and scene come '
                             'with every packet.',
                             'ui — interface records; the table-level ones carry the '
                             'ui_usage_is_table_level_not_key_level advisory.',
                             'reviewed_ui — empty until a family approval is applied, then one batch per '
                             'approved family set.',
                             'label — root label tables (quest names, NPC names, ability text) whose family a named reviewer signed; they carry the usage_is_a_reviewed_label_family_not_a_screen_reference advisory.',
                             'content — item, ability, quest, npc, achievement, placeable, map note, codex and title text: the largest group and the strongest evidence, with no dialogue identity to establish.'],
                      reminders=['A packet batch makes no API call and writes no translation.',
                                 'Passing the gate is not language approval.',
                                 'Records carrying a developer marker are held by the gate, not exported.'])
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(report, indent=2, ensure_ascii=True))
        return report
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch-size', type=int, default=2000)
    plan(batch_size=parser.parse_args().batch_size)
