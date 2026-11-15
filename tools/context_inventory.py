"""Inventory context gaps without guessing meanings or discarding test names."""
from collections import Counter
import json

from context_build import DEFAULT_DB, ROOT
from context_query import connect


def inventory():
    db=connect(DEFAULT_DB)
    out=ROOT/'out'
    families,counts=Counter(),Counter()
    missing=out/'context_unlinked_records.jsonl'
    try:
        with missing.open('w',encoding='utf-8') as stream:
            rows=db.execute('''SELECT o.uid,o.k1,o.k2,o.variant,o.flag,o.text_sha256,a.internal_path,
                a.sh,a.ph,substr(t.text,1,160) AS preview,
                EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id) AS ui_literal_context,
                EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id) AS gamedata_context,
                EXISTS(SELECT 1 FROM ui_surface_tables u2 WHERE u2.table_asset_id=o.asset_id) AS ui_surface_context,
                EXISTS(SELECT 1 FROM facts f WHERE f.occurrence_id=o.id AND f.confidence='reviewed') AS reviewed_context
                FROM occurrences o JOIN assets a ON a.id=o.asset_id JOIN texts t ON t.sha256=o.text_sha256
                WHERE o.byte_length>0 AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
                ORDER BY o.id''')
            for row in rows:
                r=dict(row)
                path=r['internal_path']
                family=path.removeprefix('/resources/en-us/str/').split('/')[0] if path else 'unknown_path'
                r['path_family_hint']=family
                r['path_is_not_semantic_context']=True
                r['review_reason']='ui_literal_usage_available' if r['ui_literal_context'] else 'gamedata_definition_usage_available' if r['gamedata_context'] else 'ui_surface_table_usage_available' if r['ui_surface_context'] else 'reviewed_context_exists_without_binary_usage_reference' if r['reviewed_context'] else 'binary_usage_reference_missing'
                r['preview_is_truncated']=True
                stream.write(json.dumps(r,ensure_ascii=False)+'\n')
                families[family]+=1
                counts[r['review_reason']]+=1
        statuses=[dict(r) for r in db.execute('''SELECT status,
            CASE WHEN table_fqn LIKE 'str.test.%' THEN 'test_namespace_marker' ELSE 'other_namespace' END AS category,
            count(*) AS count FROM string_refs WHERE status<>'resolved' GROUP BY status,category''')]
        top=[dict(r) for r in db.execute('''SELECT status,table_fqn,count(*) AS count FROM string_refs
            WHERE status<>'resolved' GROUP BY status,table_fqn ORDER BY count(*) DESC LIMIT 40''')]
        report={'date':'2026-11-03','unlinked_records':sum(counts.values()),'unlinked_review_states':dict(counts),
                'unlinked_records_definition':'Without a GOM reference; UI literal references and reviewed facts are counted separately.',
                'records_without_verified_usage_context':counts['binary_usage_reference_missing'],
                'path_family_hints':dict(families.most_common()),'unresolved_references_by_namespace_marker':statuses,
                'largest_unresolved_reference_groups':top,'unlinked_record_queue':str(missing),
                'namespace_marker_does_not_prove_unused_content':True,
                'rules':['Do not resolve missing references by similar text or nearest IDs.',
                         'A path family is a classification hint, not a speaker, quest or scene.',
                         'Keep every unresolved occurrence in the review inventory.']}
        (out/'context_inventory.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps({k:v for k,v in report.items() if k!='largest_unresolved_reference_groups'},ensure_ascii=True,indent=2),flush=True)
        return report
    finally:db.close()


if __name__=='__main__':inventory()
