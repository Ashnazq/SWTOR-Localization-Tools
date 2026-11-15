"""Bounded usage context from XML gamedata definitions for one occurrence."""


def context_for(db, occurrence_id, limit=12):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='gamedata_text_refs'").fetchone():
        return [], 0
    count = db.execute('SELECT count(*) FROM gamedata_ref_occurrences WHERE occurrence_id=?',
                       (occurrence_id,)).fetchone()[0]
    rows = db.execute('''SELECT r.definition_fqn,r.definition_kind,r.loc_bucket,r.string_id,r.role,
        r.role_detail,r.loc_comment,r.status,a.sh AS definition_sh,a.ph AS definition_ph,
        s.sha256 AS archive_sha256 FROM gamedata_ref_occurrences l
        JOIN gamedata_text_refs r ON r.id=l.ref_id JOIN assets a ON a.id=r.definition_asset_id
        JOIN sources s ON s.id=a.source_id WHERE l.occurrence_id=?
        ORDER BY r.definition_fqn,r.role,r.string_id LIMIT ?''', (occurrence_id, limit)).fetchall()
    return [dict(r, evidence_scope='Declared string id in an XML gamedata definition, verified against the '
                                   'definition\'s inline English text; widget layout is not inferred')
            for r in rows], count
