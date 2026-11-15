import json
import shutil
import tempfile
import unittest
from pathlib import Path

from batch_plan import plan
from context_build import DEFAULT_DB
from context_batch import export
from context_query import connect


class BatchPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        handle.close()
        cls.scratch = Path(handle.name)
        cls.report = plan(batch_size=2000, out=cls.scratch)

    @classmethod
    def tearDownClass(cls):
        cls.scratch.unlink(missing_ok=True)

    def test_every_group_names_its_evidence_and_its_commands(self):
        names = {group['namespace'] for group in self.report['groups']}
        self.assertEqual(names, {'cnv', 'ui', 'reviewed_ui', 'label', 'content', 'gamedata'})
        for group in self.report['groups']:
            self.assertTrue(group['evidence'])
            if group['candidate_records']:
                self.assertTrue(group['commands'])
                self.assertIn('--skip 0', group['commands'][0])

    def test_the_plan_states_that_counts_are_not_the_gate_verdict(self):
        self.assertTrue(self.report['counts_are_candidates_not_the_gate_verdict'])
        self.assertEqual(self.report['api_calls'], 0)

    def test_the_approved_family_group_matches_the_approvals_in_the_index(self):
        reviewed = next(g for g in self.report['groups'] if g['namespace'] == 'reviewed_ui')
        db = connect(DEFAULT_DB)
        try:
            # Records whose only usage evidence is a family approval: exactly what
            # the reviewed_ui group is for, whether that is none or many.
            only_approval = db.execute(
                """SELECT count(DISTINCT f.occurrence_id) FROM facts f
                   JOIN occurrences o ON o.id=f.occurrence_id
                   WHERE f.field='ui_surface' AND f.confidence='reviewed' AND o.byte_length>0
                     AND NOT EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
                     AND NOT EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
                     AND NOT EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
                     AND NOT EXISTS(SELECT 1 FROM ui_surface_tables s
                                    WHERE s.table_asset_id=o.asset_id)""").fetchone()[0]
            # An approval is only an approval if it says who made it and when.
            unsigned = db.execute(
                """SELECT count(*) FROM facts WHERE field='ui_surface' AND confidence='reviewed'
                   AND evidence LIKE 'Family review of %'
                   AND evidence NOT GLOB '*by * on [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'""").fetchone()[0]
        finally:
            db.close()
        self.assertEqual(reviewed['candidate_records'], only_approval)
        self.assertEqual(unsigned, 0)


class SequentialBatchTests(unittest.TestCase):
    def test_skip_makes_consecutive_batches_disjoint(self):
        db = connect(DEFAULT_DB)
        root = Path(tempfile.mkdtemp())
        try:
            first = export(db, root / 'one', limit=20, namespace='cnv', max_chars=60000, skip=0)
            second = export(db, root / 'two', limit=20, namespace='cnv', max_chars=60000, skip=20)
            self.assertEqual(first['skipped'], 0)
            self.assertEqual(second['skipped'], 20)
            self.assertEqual(first['api_calls'], 0)
            # Disjointness is about which records each batch took, not about
            # how the gate judged them: a batch may legitimately hold all of
            # its records, as the alien-speech rule does for the first ones.
            def examined(name):
                manifest = json.loads((root / name / 'manifest.json').read_text(encoding='utf-8'))
                taken = {p['uid'] for p in manifest['packets']}
                taken |= {q['uid'] for q in manifest['review_queue'] if 'uid' in q}
                taken |= {str(q['occurrence_id']) for q in manifest['review_queue'] if 'uid' not in q}
                return taken

            uids = [examined(name) for name in ('one', 'two')]
            self.assertEqual(len(uids[0]), 20)
            self.assertEqual(len(uids[1]), 20)
            self.assertFalse(uids[0] & uids[1])
        finally:
            shutil.rmtree(root, ignore_errors=True)
            db.close()

    def test_a_negative_skip_is_refused(self):
        db = connect(DEFAULT_DB)
        root = Path(tempfile.mkdtemp())
        try:
            with self.assertRaisesRegex(ValueError, 'skip'):
                export(db, root / 'bad', limit=5, namespace='cnv', skip=-1)
        finally:
            shutil.rmtree(root, ignore_errors=True)
            db.close()


if __name__ == '__main__':
    unittest.main()
