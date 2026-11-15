"""Export occurrence-specific context packets for a pilot, without API calls."""
import argparse
import json
from pathlib import Path
import os
import tempfile

from context_build import DEFAULT_DB
from context_query import connect, packet
from context_rules import canonical_hash


def export(db, output, limit=500, namespace='cnv', max_chars=18000, mode='production', skip=0):
    if not 1 <= limit <= 10000:
        raise ValueError('limit must be between 1 and 10000')
    if skip < 0:
        raise ValueError('skip must not be negative')
    if namespace not in ('cnv', 'all', 'pilot_ui', 'ui', 'reviewed_ui', 'label', 'content',
                         'content_wide', 'gamedata'):
        raise ValueError('namespace must be cnv, ui, reviewed_ui, label, content, content_wide, '
                         'gamedata, pilot_ui or all')
    if mode not in ('review','production'):
        raise ValueError('mode must be review or production')
    output = Path(output)
    if output.exists():
        raise ValueError('Batch exists; choose a new output directory')
    output.parent.mkdir(parents=True, exist_ok=True)
    if namespace == 'cnv':
        query = '''SELECT DISTINCT o.id FROM occurrences o JOIN ref_occurrences l ON l.occurrence_id=o.id
                   JOIN string_refs r ON r.id=l.ref_id JOIN entities e ON e.id=r.entity_id
                   WHERE o.byte_length>0 AND e.namespace='cnv' ORDER BY o.id LIMIT ? OFFSET ?'''
    elif namespace == 'ui':
        query = '''SELECT o.id FROM occurrences o WHERE o.byte_length>0
                   AND (EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
                        OR EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id))
                   AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
                   ORDER BY o.id LIMIT ? OFFSET ?'''
    elif namespace == 'reviewed_ui':
        query = '''SELECT DISTINCT o.id FROM occurrences o JOIN facts f ON f.occurrence_id=o.id
                   WHERE o.byte_length>0 AND f.field='ui_surface' AND f.confidence='reviewed'
                   AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
                   AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
                   AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
                   AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)
                   ORDER BY o.id LIMIT ? OFFSET ?'''
    elif namespace == 'gamedata':
        # Survey text (svy.stb) whose only usage evidence is an XML definition
        # in swtor_main_gamedata_1.tor: the SurveyInstance whose inline English
        # text equals the indexed text. Nothing in GOM references it, so no
        # other group takes it, yet the player sees it when abandoning a quest.
        query = '''SELECT o.id FROM occurrences o WHERE o.byte_length>0
                AND EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
                AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)
                ORDER BY o.id LIMIT ? OFFSET ?'''
    elif namespace == 'content_wide':
        # The 102 records referenced more times than a packet's list holds:
        # shared category labels such as "Lore" (369 references) or
        # "Achievement: Titles" (417). The content batches held them because a
        # reference was omitted; the gate now states the omission instead when
        # every reference is the same kind of usage, so they belong in their own
        # batch rather than being left out.
        query = '''SELECT o.id FROM occurrences o WHERE o.byte_length>0
                AND EXISTS(SELECT 1 FROM ref_occurrences l JOIN string_refs r ON r.id=l.ref_id
                           JOIN entities e ON e.id=r.entity_id
                           WHERE l.occurrence_id=o.id AND e.namespace<>'cnv')
                AND NOT EXISTS(SELECT 1 FROM ref_occurrences l JOIN string_refs r ON r.id=l.ref_id
                           JOIN entities e ON e.id=r.entity_id
                           WHERE l.occurrence_id=o.id AND e.namespace='cnv')
                AND (SELECT count(*) FROM ref_occurrences l WHERE l.occurrence_id=o.id) > 12
                ORDER BY o.id LIMIT ? OFFSET ?'''
    elif namespace == 'content':
        # Everything a GOM object names key-level that is not dialogue: item
        # names and descriptions, ability text, quest titles and objectives, NPC
        # display names, achievements, map notes, codex entries, titles. The
        # evidence is the strongest kind -- the object that uses the string points
        # at it -- and there is no dialogue identity to establish, so no graph is
        # needed. Records a conversation references belong to the cnv group, and
        # the ui, reviewed_ui and label groups all exclude referenced records, so
        # the five sets stay disjoint.
        query = '''SELECT o.id FROM occurrences o WHERE o.byte_length>0
                AND EXISTS(SELECT 1 FROM ref_occurrences l JOIN string_refs r ON r.id=l.ref_id
                           JOIN entities e ON e.id=r.entity_id
                           WHERE l.occurrence_id=o.id AND e.namespace<>'cnv')
                AND NOT EXISTS(SELECT 1 FROM ref_occurrences l JOIN string_refs r ON r.id=l.ref_id
                           JOIN entities e ON e.id=r.entity_id
                           WHERE l.occurrence_id=o.id AND e.namespace='cnv')
                ORDER BY o.id LIMIT ? OFFSET ?'''
    elif namespace == 'label':
        # Root label tables (qst, npc, abl ...) whose family a named reviewer
        # signed off. These carry no data-level reference because the client
        # resolves them in code; the packet says the family is known and the
        # screen is not.
        query = '''SELECT DISTINCT o.id FROM occurrences o JOIN facts f ON f.occurrence_id=o.id
                   WHERE o.byte_length>0 AND f.field='client_label_family' AND f.confidence='reviewed'
                   AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
                   AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
                   AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
                   AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)
                   ORDER BY o.id LIMIT ? OFFSET ?'''
    elif namespace == 'pilot_ui':
        query = '''SELECT DISTINCT o.id FROM occurrences o JOIN facts f ON f.occurrence_id=o.id
                   WHERE o.byte_length>0 AND f.field='ui_surface' AND f.confidence='reviewed' ORDER BY o.id LIMIT ? OFFSET ?'''
    else:
        query = 'SELECT id FROM occurrences WHERE byte_length>0 ORDER BY id LIMIT ? OFFSET ?'
    ids = [r[0] for r in db.execute(query, (limit, skip))]
    if not ids:
        raise ValueError('No occurrences match this batch selection')
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='context-batch-') as scratch:
        stage = Path(scratch)
        manifest = dict(schema_version=1, namespace=namespace, mode=mode, requested=limit, skipped=skip,
                        examined=len(ids), exported=0,
                        api_calls=0, counts={}, packets=[], review_queue=[])
        for index, identity in enumerate(ids):
            try:
                context = packet(db, identity, max_chars=max_chars)
            except ValueError as error:
                if mode != 'production':
                    raise
                manifest['review_queue'].append(dict(occurrence_id=identity,reasons=['packet_requires_review'],error=str(error)))
                continue
            state = context['readiness']
            manifest['counts'][state] = manifest['counts'].get(state, 0) + 1
            if mode == 'production' and not context['production_context_gate']['eligible']:
                manifest['review_queue'].append(dict(uid=context['target']['uid'],
                    reasons=context['production_context_gate']['reasons']))
                continue
            filename = f'{index+1:04d}-{canonical_hash(context["target"]["uid"])[:16]}.json'
            (stage / filename).write_text(json.dumps(context, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            # An eligible packet can still rest on weaker evidence; carry the
            # gate's advisories into the manifest instead of dropping them.
            advisories = context['production_context_gate'].get('advisories', [])
            manifest['packets'].append(dict(file=filename, uid=context['target']['uid'],
                                            source_text_sha256=context['target']['source_text_sha256'],
                                            context_sha256=context['context_sha256'], readiness=context['readiness'],
                                            advisories=advisories))
            for advisory in advisories:
                manifest['counts']['advisory:' + advisory] = manifest['counts'].get('advisory:' + advisory, 0) + 1
        manifest['exported'] = len(manifest['packets'])
        manifest['held_for_review'] = len(manifest['review_queue'])
        manifest['manifest_sha256'] = canonical_hash(manifest)
        (stage / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        if output.exists():
            raise ValueError('Batch output appeared during export')
        os.replace(stage, output)
    return {key: value for key, value in manifest.items() if key != 'packets'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DEFAULT_DB)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--limit', type=int, default=500)
    parser.add_argument('--namespace', default='cnv',
                        choices=['cnv', 'ui', 'reviewed_ui', 'label', 'content', 'content_wide', 'gamedata', 'all', 'pilot_ui'])
    parser.add_argument('--max-chars', type=int, default=18000)
    parser.add_argument('--mode', choices=['review','production'],default='production')
    parser.add_argument('--skip', type=int, default=0,
                        help='records to pass over before this batch, so batches follow one another')
    args = parser.parse_args()
    db = connect(args.db)
    try:
        print(json.dumps(export(db, args.out, args.limit, args.namespace, args.max_chars,
                                args.mode, args.skip), indent=2))
    finally:
        db.close()
