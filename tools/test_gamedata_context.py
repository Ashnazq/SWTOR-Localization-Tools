import unittest

from context_build import DEFAULT_DB
from context_query import connect, packet
from gamedata_context import context_for


class GamedataContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = connect(DEFAULT_DB)
        cls.available = bool(cls.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='gamedata_ref_occurrences'").fetchone())

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_absent_table_is_not_an_error(self):
        rows, count = context_for(self.db, 1)
        self.assertIsInstance(rows, list)
        self.assertIsInstance(count, int)

    def test_a_survey_string_carries_its_role_and_definition(self):
        if not self.available:
            self.skipTest('gamedata references not imported')
        row = self.db.execute('''SELECT l.occurrence_id FROM gamedata_ref_occurrences l
            JOIN gamedata_text_refs r ON r.id=l.ref_id WHERE r.role='survey_answer_option'
            ORDER BY l.occurrence_id LIMIT 1''').fetchone()
        self.assertIsNotNone(row)
        rows, count = context_for(self.db, row[0])
        self.assertGreaterEqual(count, 1)
        self.assertTrue(rows)
        self.assertTrue(rows[0]['definition_fqn'].startswith('svy.'))
        self.assertIn('option value', rows[0]['role_detail'])
        self.assertEqual(rows[0]['status'], 'verified_by_inline_text')

    def test_gamedata_reference_counts_as_verified_usage_context(self):
        if not self.available:
            self.skipTest('gamedata references not imported')
        row = self.db.execute('''SELECT l.occurrence_id FROM gamedata_ref_occurrences l
            JOIN occurrences o ON o.id=l.occurrence_id
            WHERE o.byte_length>0 AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
            ORDER BY l.occurrence_id LIMIT 1''').fetchone()
        self.assertIsNotNone(row)
        result = packet(self.db, row[0], max_chars=100000)
        self.assertTrue(result['verified']['gamedata_references'])
        gate = result['production_context_gate']
        self.assertNotIn('no_verified_usage_context', gate['reasons'])
        self.assertTrue(gate['language_review_required'])


if __name__ == '__main__':
    unittest.main()
