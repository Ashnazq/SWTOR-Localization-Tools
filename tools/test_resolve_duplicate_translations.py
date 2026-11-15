"""A row is deleted only when another row for the same record is provably the
live one. Everything else is left for a person."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

import resolve_duplicate_translations as module


class Fixture(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.execute('CREATE TABLE occurrences(id INTEGER PRIMARY KEY, uid TEXT)')
        self.db.execute('CREATE TABLE translations(occurrence_id INT, context_sha256 TEXT,'
                        ' target_text TEXT, status TEXT, source_text_sha256 TEXT, origin TEXT)')
        self.db.execute("INSERT INTO occurrences VALUES(1,'u1')")
        self.archive = Path(tempfile.mkdtemp())
        self.live = 'a' * 64
        self.stale = 'b' * 64
        # only the live packet is in the archive
        target = module.packet_archive.path_for(self.live, self.archive)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{}', encoding='utf-8')
        self.patch_packet(self.live)

    def tearDown(self):
        module.packet = self.previous
        self.db.close()

    def patch_packet(self, sha):
        self.previous = module.packet
        module.packet = lambda db, uid, chars, cands: dict(context_sha256=sha)
        self.addCleanup(setattr, module, 'packet', self.previous)

    def add(self, sha, text):
        self.db.execute('INSERT INTO translations VALUES(1,?,?,?,?,?)',
                        (sha, text, 'draft_language_review', 'c' * 64, 'packet:' + sha))

    def run_it(self, apply_changes=False):
        return module.resolve(self.db, apply_changes=apply_changes,
                              log_path=None, archive=self.archive)

    def texts(self):
        return [row[0] for row in self.db.execute('SELECT target_text FROM translations')]


class ResolveTests(Fixture):
    def test_a_record_with_one_translation_is_not_touched(self):
        self.add(self.live, 'tek')
        report = self.run_it(apply_changes=True)
        self.assertEqual(report['records'], 0)
        self.assertEqual(self.texts(), ['tek'])

    def test_the_stale_row_goes_and_the_live_one_stays(self):
        self.add(self.live, 'güncel')
        self.add(self.stale, 'eski')
        report = self.run_it(apply_changes=True)
        self.assertEqual(report['removed'], 1)
        self.assertEqual(self.texts(), ['güncel'])

    def test_a_dry_run_deletes_nothing(self):
        self.add(self.live, 'güncel')
        self.add(self.stale, 'eski')
        report = self.run_it()
        self.assertEqual(report['removed'], 1)
        self.assertEqual(sorted(self.texts()), ['eski', 'güncel'])

    def test_two_live_rows_are_left_for_a_person(self):
        self.add(self.live, 'bir')
        self.add(self.live, 'iki')
        report = self.run_it(apply_changes=True)
        self.assertEqual(report['removed'], 0)
        self.assertEqual(len(report['left_alone']), 1)
        self.assertEqual(len(self.texts()), 2)

    def test_when_no_row_holds_up_nothing_is_deleted(self):
        self.add(self.stale, 'eski bir')
        self.add('c' * 64, 'eski iki')
        report = self.run_it(apply_changes=True)
        self.assertEqual(report['removed'], 0)
        self.assertEqual(len(self.texts()), 2, 'losing both would lose the work entirely')

    def test_a_matching_hash_without_an_archived_packet_does_not_count(self):
        """Without the packet there is no record of what the model was told."""
        self.add(self.live, 'arşivli')
        unarchived = 'd' * 64
        self.add(unarchived, 'arşivsiz')
        report = self.run_it(apply_changes=True)
        self.assertEqual(self.texts(), ['arşivli'])
        self.assertEqual(report['removed'], 1)

    def test_a_record_whose_packet_cannot_be_rebuilt_is_left_alone(self):
        def explode(db, uid, chars, cands):
            raise ValueError('no such record')
        module.packet = explode
        self.add(self.live, 'bir')
        self.add(self.stale, 'iki')
        report = self.run_it(apply_changes=True)
        self.assertEqual(report['removed'], 0)
        self.assertIn('could not be rebuilt', report['left_alone'][0]['reason'])

    def test_the_removed_row_is_recorded_in_full(self):
        self.add(self.live, 'güncel')
        self.add(self.stale, 'eski')
        report = self.run_it()
        row = report['removed_rows'][0]
        self.assertEqual(row['target_text'], 'eski')
        self.assertEqual(row['kept_instead'], 'güncel')
        self.assertEqual(row['context_sha256'], self.stale)

    def test_running_twice_is_safe(self):
        self.add(self.live, 'güncel')
        self.add(self.stale, 'eski')
        self.run_it(apply_changes=True)
        self.assertEqual(self.run_it(apply_changes=True)['removed'], 0)


class LogTests(Fixture):
    def test_the_log_is_written_before_the_delete(self):
        import json
        self.add(self.live, 'güncel')
        self.add(self.stale, 'eski')
        log = Path(tempfile.mkdtemp()) / 'removed.json'
        module.resolve(self.db, apply_changes=True, log_path=log, archive=self.archive)
        written = json.loads(log.read_text(encoding='utf-8'))
        self.assertEqual(written[0]['removed_rows'][0]['target_text'], 'eski')
        self.assertEqual(self.texts(), ['güncel'])


if __name__ == '__main__':
    unittest.main()
