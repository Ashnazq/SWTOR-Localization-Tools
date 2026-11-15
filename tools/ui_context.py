"""Bounded, byte-replayed UI localization context for an occurrence.

Two strengths of evidence are kept apart and never merged:

``context_for``  key-level. A Scaleform movie names this exact string id, so
                 the record itself is proven to be read by that movie.
``surface_for``  table-level. The movie names other ids in the same string
                 table, so the table is proven to belong to that movie's
                 screen, but which widget shows this record is unknown.
"""

RESOLVED = ('resolved', 'resolved_by_key_membership')


def context_for(db, occurrence_id, limit=48):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ui_text_refs'").fetchone():
        return [],0
    count=db.execute('SELECT count(*) FROM ui_ref_occurrences WHERE occurrence_id=?',(occurrence_id,)).fetchone()[0]
    rows=db.execute('''SELECT r.literal,r.table_token,r.k1,r.status,r.expanded_body_sha256,r.expanded_body_offset,
        a.sh AS movie_sh,a.ph AS movie_ph,s.sha256 AS archive_sha256,t.internal_path AS table_path
        FROM ui_ref_occurrences l JOIN ui_text_refs r ON r.id=l.ref_id
        JOIN assets a ON a.id=r.movie_asset_id JOIN sources s ON s.id=a.source_id
        JOIN assets t ON t.id=r.target_asset_id WHERE l.occurrence_id=? AND r.status IN (?,?)
        ORDER BY r.movie_asset_id,r.expanded_body_offset LIMIT ?''',(occurrence_id,*RESOLVED,limit)).fetchall()
    return [dict(r, evidence_scope='Localization literal inside the declared Scaleform movie; widget semantics not inferred') for r in rows],count


def surface_for(db, occurrence_id, limit=24):
    """Movies proven to read this record's string table, without a key-level hit."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ui_surface_tables'").fetchone():
        return [], 0
    count = db.execute('''SELECT count(*) FROM ui_surface_tables u JOIN occurrences o ON o.asset_id=u.table_asset_id
        WHERE o.id=?''', (occurrence_id,)).fetchone()[0]
    rows = db.execute('''SELECT u.resolved_references,u.evidence_offset,u.literal,u.expanded_body_sha256,
        m.sh AS movie_sh,m.ph AS movie_ph,s.sha256 AS archive_sha256,t.internal_path AS table_path,
        t.path_evidence AS table_path_evidence
        FROM occurrences o JOIN ui_surface_tables u ON u.table_asset_id=o.asset_id
        JOIN assets m ON m.id=u.movie_asset_id JOIN sources s ON s.id=m.source_id
        JOIN assets t ON t.id=u.table_asset_id WHERE o.id=?
        ORDER BY u.resolved_references DESC,u.movie_asset_id LIMIT ?''', (occurrence_id, limit)).fetchall()
    return [dict(r, evidence_scope='This Scaleform movie names other string ids of the same table, so the table '
                                   'belongs to that screen. Table level only: the widget showing this record is '
                                   'not established.') for r in rows], count
