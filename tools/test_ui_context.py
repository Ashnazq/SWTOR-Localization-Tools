import struct
import unittest
import zlib
from gfx_context_scan import LOC, movie_body
from context_ready import assess


class UiContextTests(unittest.TestCase):
    def test_old_page_bytes_are_never_localization_evidence(self):
        valid=b'\x08\0'+b'\0'*6  # bounded RECT, frame header and End tag
        data=b'CFX\x08'+struct.pack('<I',len(valid)+8)+zlib.compress(valid+b'loc:999:stale_ui_table')
        self.assertEqual(movie_body(data),valid)
        self.assertFalse(LOC.search(movie_body(data)))

    def test_invalid_extent_is_not_scanned(self):
        data=b'CFX\x08'+struct.pack('<I',999)+zlib.compress(b'\0'*8)
        with self.assertRaises(ValueError):movie_body(data)

    def test_missing_end_tag_is_not_scanned(self):
        valid=b'\x08\0'+b'\0'*4
        data=b'GFX\x08'+struct.pack('<I',len(valid)+8)+valid
        with self.assertRaises(ValueError):movie_body(data)

    def test_exact_ui_literal_context_is_eligible_without_a_speaker(self):
        p={'verified':{'ui_localization_references':[{'literal':'loc:1:preferences'}]},'available_ui_reference_count':1}
        self.assertTrue(assess(p)['eligible'])
        p['available_ui_reference_count']=2
        self.assertFalse(assess(p)['eligible'])

    def test_table_level_surface_evidence_is_eligible_but_says_so(self):
        p={'verified':{'ui_surface_tables':[{'table_path':'/resources/en-us/str/gui/preferences.stb'}]},
           'available_ui_surface_count':1}
        result=assess(p)
        self.assertTrue(result['eligible'])
        self.assertIn('ui_usage_is_table_level_not_key_level',result['advisories'])

    def test_a_key_level_reference_is_not_downgraded_to_a_surface_note(self):
        p={'verified':{'ui_localization_references':[{'literal':'loc:1:preferences'}],
                       'ui_surface_tables':[{'table_path':'/resources/en-us/str/gui/preferences.stb'}]},
           'available_ui_reference_count':1,'available_ui_surface_count':1}
        result=assess(p)
        self.assertTrue(result['eligible'])
        self.assertNotIn('ui_usage_is_table_level_not_key_level',result['advisories'])


class UiSurfaceDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from context_build import DEFAULT_DB
        from context_query import connect
        cls.db=connect(DEFAULT_DB)
        cls.available=bool(cls.db.execute("SELECT 1 FROM sqlite_master WHERE name='ui_surface_tables'").fetchone())

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_surface_rows_name_a_movie_and_a_hash_verified_table_path(self):
        if not self.available:
            self.skipTest('ui surface tables not imported')
        from ui_context import surface_for
        row=self.db.execute('''SELECT o.id FROM occurrences o JOIN ui_surface_tables u ON u.table_asset_id=o.asset_id
            WHERE o.byte_length>0 AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences x WHERE x.occurrence_id=o.id)
            ORDER BY o.id LIMIT 1''').fetchone()
        self.assertIsNotNone(row)
        rows,count=surface_for(self.db,row[0])
        self.assertGreaterEqual(count,1)
        self.assertTrue(rows[0]['table_path'].startswith('/resources/en-us/str/'))
        self.assertGreater(rows[0]['resolved_references'],0)
        self.assertIn('Table level only',rows[0]['evidence_scope'])

    def test_a_key_membership_resolution_is_forced_by_the_key(self):
        if not self.available:
            self.skipTest('ui surface tables not imported')
        import json
        rows=self.db.execute('''SELECT k1,target_asset_id,candidate_paths_json FROM ui_text_refs
            WHERE status='resolved_by_key_membership' LIMIT 25''').fetchall()
        self.assertTrue(rows)
        for ref in rows:
            candidates=json.loads(ref['candidate_paths_json'])
            self.assertGreater(len(candidates),1)
            holders=[path for path in candidates if self.db.execute(
                '''SELECT 1 FROM occurrences o JOIN assets a ON a.id=o.asset_id
                   WHERE a.internal_path=? AND o.k1=? AND o.variant=65 LIMIT 1''',
                (path,ref['k1'])).fetchone()]
            self.assertEqual(len(holders),1)
            self.assertEqual(self.db.execute('SELECT internal_path FROM assets WHERE id=?',
                                             (ref['target_asset_id'],)).fetchone()[0],holders[0])


if __name__=='__main__':unittest.main()
