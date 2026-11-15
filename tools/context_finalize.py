"""Audit expanded graph identities and refresh coverage without changing sources."""
import json
from context_build import DEFAULT_DB, ROOT
from context_query import connect
from signature_audit import sha256_file, GAME


def finalize():
    db=connect(DEFAULT_DB)
    db.execute('PRAGMA cache_size=-262144')
    db.execute('PRAGMA mmap_size=8589934592')
    db.execute('PRAGMA temp_store=MEMORY')
    scalar=lambda q:db.execute(q).fetchone()[0]
    try:
        print('Checking every typed graph reference',flush=True)
        wrong_refs=scalar('''SELECT count(*) FROM conversation_text_refs t JOIN string_refs r ON r.id=t.reference_id
            WHERE t.entity_id<>r.entity_id OR t.k1<>r.k1 OR t.k2<>r.k2 OR t.table_fqn<>r.table_fqn
            OR t.evidence_offset<>r.payload_offset+10 OR t.resolution_status<>r.status''')
        wrong_texts=scalar('''SELECT count(*) FROM conversation_node_texts t JOIN occurrences o ON o.id=t.occurrence_id
            JOIN conversation_text_refs r ON r.entity_id=t.entity_id AND r.node_id=t.node_id AND r.evidence_offset=t.evidence_offset
            JOIN string_refs s ON s.id=r.reference_id WHERE o.k1<>r.k1 OR o.k2<>r.k2 OR o.asset_id<>s.target_asset_id''')
        if wrong_refs or wrong_texts:raise ValueError('Expanded graph identity audit failed')
        print('Graph reference and occurrence identities verified',flush=True)
        path_audits=0
        from ftsig import hashlittle2
        for r in db.execute('SELECT sh,ph,internal_path FROM assets WHERE internal_path IS NOT NULL'):
            if hashlittle2(r['internal_path'].encode('ascii'))!=(r['sh'],r['ph']):raise ValueError('Recovered path hash mismatch')
            path_audits+=1
        print('Recovered file paths verified',flush=True)
        ui_new=scalar('''SELECT count(DISTINCT u.occurrence_id) FROM ui_ref_occurrences u JOIN occurrences o ON o.id=u.occurrence_id
            WHERE o.byte_length>0 AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)''')
        gamedata_new=scalar('''SELECT count(DISTINCT g.occurrence_id) FROM gamedata_ref_occurrences g JOIN occurrences o ON o.id=g.occurrence_id
            WHERE o.byte_length>0 AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)''') if db.execute("SELECT 1 FROM sqlite_master WHERE name='gamedata_ref_occurrences'").fetchone() else 0
        surface_new=scalar('''SELECT count(*) FROM occurrences o WHERE o.byte_length>0
            AND o.asset_id IN (SELECT table_asset_id FROM ui_surface_tables)
            AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)''') if db.execute("SELECT 1 FROM sqlite_master WHERE name='ui_surface_tables'").fetchone() else 0
        reviewed_new=scalar('''SELECT count(DISTINCT f.occurrence_id) FROM facts f JOIN occurrences o ON o.id=f.occurrence_id
            WHERE f.confidence='reviewed' AND o.byte_length>0
            AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
            AND o.asset_id NOT IN (SELECT table_asset_id FROM ui_surface_tables)''')
        summary_path=ROOT/'context/context.summary.json'
        summary=json.loads(summary_path.read_text(encoding='utf-8'))
        summary.update(assets=scalar('SELECT count(*) FROM assets'),
            verified_conversation_graphs=scalar('SELECT count(*) FROM conversation_graphs'),
            verified_dialogue_edges=scalar('SELECT count(*) FROM conversation_edges'),
            records_with_verified_graph=scalar('SELECT count(DISTINCT occurrence_id) FROM conversation_node_texts'),
            graph_linked_nonempty_records=scalar('SELECT count(DISTINCT t.occurrence_id) FROM conversation_node_texts t JOIN occurrences o ON o.id=t.occurrence_id WHERE o.byte_length>0'),
            stored_translation_records=scalar('SELECT count(*) FROM translations'),
            source_archives=scalar('SELECT count(*) FROM sources'),
            ui_literal_references=scalar('SELECT count(*) FROM ui_text_refs'),
            ui_linked_nonempty_records=scalar('SELECT count(DISTINCT u.occurrence_id) FROM ui_ref_occurrences u JOIN occurrences o ON o.id=u.occurrence_id WHERE o.byte_length>0'),
            new_ui_usage_records=ui_new,new_gamedata_usage_records=gamedata_new,
            new_ui_surface_table_records=surface_new,
            reviewed_usage_records_without_binary_reference=reviewed_new)
        total=summary['nonempty_records_with_binary_context']+ui_new+gamedata_new+surface_new+reviewed_new
        summary['nonempty_records_with_verified_usage_context']=total
        summary['nonempty_records_without_verified_usage_context']=summary['nonempty_records']-total
        summary['verified_usage_context_coverage_percent']=round(100*total/summary['nonempty_records'],4)
        summary['conversation_scan_statuses']=dict(db.execute('SELECT status,count(*) FROM conversation_scan_status GROUP BY status'))
        summary['empty_conversation_graphs']=scalar('SELECT count(*) FROM conversation_scan_status WHERE nodes=0')
        summary['dangling_dialogue_edges']=scalar('SELECT count(*) FROM conversation_dangling_edges')
        summary_path.write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print('Coverage counters refreshed',flush=True)
        broken=[dict(r) for r in db.execute('''SELECT e.fqn,d.from_id,d.to_id,d.kind FROM conversation_dangling_edges d
            JOIN entities e ON e.id=d.entity_id ORDER BY e.fqn,d.from_id''')]
        current=sha256_file(GAME/'Assets/swtor_en-us_global_1.tor')
        expected='0cc8e3bff6ecf29c36a6551408db9697a15cc92feb10f6f5cd7788de22399a2d'
        if current!=expected:raise ValueError('Live archive differs from the tested Derrin build')
        report={'date':'2026-11-03','all_indexed_conversations_scanned':scalar('SELECT count(*) FROM conversation_scan_status')==summary['conversations'],
                'graph_identity_mismatches':wrong_refs,'graph_occurrence_mismatches':wrong_texts,'path_hashes_checked':path_audits,
                'conversations':summary['conversations'],'nodes':scalar('SELECT count(*) FROM conversation_nodes'),
                'edges':summary['verified_dialogue_edges'],'graph_linked_nonempty_records':summary['graph_linked_nonempty_records'],
                'scan_statuses':summary['conversation_scan_statuses'],'dangling_edges':broken,
                # A speaking actor may be a placeable, and a redirect node is
                # nobody's line, so identity is counted per evidence source and
                # separately for the nodes that actually carry text.
                'speaker_identity_counts':[dict(r) for r in db.execute('''SELECT n.speaker_role,
                    CASE WHEN n.speaker_role='player' THEN 'player_flag'
                         WHEN n.speaker_role='link' THEN 'structural_link_node'
                         WHEN EXISTS(SELECT 1 FROM entities e WHERE e.guid=n.speaker_guid AND e.namespace='npc') THEN 'npc_object_identity'
                         WHEN EXISTS(SELECT 1 FROM entities e WHERE e.guid=n.speaker_guid AND e.namespace='plc') THEN 'placeable_object_identity'
                         WHEN EXISTS(SELECT 1 FROM conversation_speaker_identities i WHERE i.entity_id=n.entity_id AND i.node_id=n.node_id) THEN 'declared_manifest_elimination'
                         ELSE 'actor_identity_unresolved' END AS identity_status,
                    count(*) AS nodes,
                    sum(EXISTS(SELECT 1 FROM conversation_node_texts t JOIN occurrences o ON o.id=t.occurrence_id
                        WHERE t.entity_id=n.entity_id AND t.node_id=n.node_id AND o.byte_length>0)) AS nodes_with_text
                    FROM conversation_nodes n GROUP BY n.speaker_role,identity_status''')],
                'context_link_types':dict(db.execute('SELECT kind,count(*) FROM context_entity_links GROUP BY kind')),
                'nonempty_records_with_verified_usage_context':total,
                'usage_context_by_evidence_strength':{'gom_key_level':summary['nonempty_records_with_binary_context'],
                    'ui_key_level':ui_new,'gamedata_key_level':gamedata_new,
                    'ui_table_level_surface_only':surface_new,'reviewed_only':reviewed_new},
                'nonempty_records_without_verified_usage_context':summary['nonempty_records_without_verified_usage_context'],
                'verified_usage_context_coverage_percent':summary['verified_usage_context_coverage_percent'],
                'whole_game_semantic_context_complete':False,'runtime_conditions_evaluated':False,
                'live_translation_archive_unchanged':True,'live_archive_sha256':current,'api_calls':0,
                'policy':'Production packets require the context gate; unclear usage, actors and incomplete graphs remain for review.'}
        (ROOT/'out/context_readiness_audit.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(report,ensure_ascii=True,indent=2),flush=True)
        return report
    finally:db.close()


if __name__=='__main__':finalize()
