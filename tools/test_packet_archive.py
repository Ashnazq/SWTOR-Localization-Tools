import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from packet_archive import audit, path_for, store

SHA = 'a' * 64


class PathTests(unittest.TestCase):
    def test_a_packet_is_sharded_by_its_first_two_characters(self):
        path = path_for('ab' + 'c' * 62, archive=Path('/x'))
        self.assertEqual(path.parent.name, 'ab')
        self.assertEqual(path.name, 'ab' + 'c' * 62 + '.json')

    def test_a_fingerprint_that_is_not_a_sha256_is_refused(self):
        for value in (None, '', 'short', 'g' * 64, 'a' * 63, 'a' * 65):
            with self.assertRaises(ValueError):
                path_for(value, archive=Path('/x'))

    def test_case_and_padding_do_not_split_one_packet_into_two(self):
        self.assertEqual(path_for('A' * 64, archive=Path('/x')),
                         path_for('  ' + 'a' * 64 + ' ', archive=Path('/x')))


class DefaultArchiveTests(unittest.TestCase):
    def test_the_default_archive_is_the_projects_own_store(self):
        # accept_response calls store(context, None); this is what that resolves
        # to, checked without writing a file.
        from packet_archive import ARCHIVE
        self.assertEqual(path_for(SHA).parent.parent, ARCHIVE)
        self.assertEqual(path_for(SHA).parent.name, SHA[:2])

    def test_accept_response_archives_before_it_writes(self):
        import inspect
        from context_query import accept_response
        body = inspect.getsource(accept_response)
        self.assertLess(body.index('store(context'), body.index('INSERT INTO translations'),
                        'the packet must be archived before the translation is written')


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def packet(self, sha=SHA, text='Monster!'):
        return dict(context_sha256=sha, target=dict(uid='u1', source_text=text), policy=dict(version=5))

    def test_a_packet_is_written_and_reads_back_unchanged(self):
        path, existed = store(self.packet(), archive=self.dir)
        self.assertFalse(existed)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), self.packet())

    def test_storing_the_same_packet_twice_keeps_one_file(self):
        store(self.packet(), archive=self.dir)
        path, existed = store(self.packet(), archive=self.dir)
        self.assertTrue(existed)
        self.assertEqual(len(list(path.parent.iterdir())), 1)

    def test_no_part_file_is_left_behind(self):
        path, _ = store(self.packet(), archive=self.dir)
        self.assertEqual([p.name for p in path.parent.iterdir()], [SHA + '.json'])

    def test_a_packet_with_no_fingerprint_is_refused_rather_than_stored_anonymously(self):
        with self.assertRaises(ValueError):
            store(dict(target=dict(uid='u1')), archive=self.dir)


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.execute('CREATE TABLE occurrences(id INTEGER PRIMARY KEY, uid TEXT)')
        self.db.execute('CREATE TABLE translations(occurrence_id INTEGER, context_sha256 TEXT, '
                        'status TEXT, origin TEXT)')

    def tearDown(self):
        self.db.close()

    def add(self, oid, uid, sha, origin=None):
        self.db.execute('INSERT INTO occurrences VALUES(?,?)', (oid, uid))
        self.db.execute('INSERT INTO translations VALUES(?,?,?,?)',
                        (oid, sha, 'draft_language_review', origin or ('packet:' + sha)))

    def test_a_translation_whose_packet_is_archived_counts_as_kept(self):
        self.add(1, 'u1', SHA)
        store(dict(context_sha256=SHA, target=dict(uid='u1')), archive=self.dir)
        report = audit(self.db, archive=self.dir)
        self.assertEqual((report['packet_kept'], report['packet_lost']), (1, 0))

    def test_a_translation_with_no_archived_packet_is_reported_as_lost(self):
        self.add(1, 'u1', SHA)
        report = audit(self.db, archive=self.dir)
        self.assertEqual((report['packet_kept'], report['packet_lost']), (0, 1))
        self.assertEqual(report['lost'][0]['uid'], 'u1')

    def test_a_translation_that_did_not_come_from_a_packet_is_not_audited(self):
        self.add(1, 'u1', SHA, origin='pilot_tr.json')
        report = audit(self.db, archive=self.dir)
        self.assertEqual(report['translations_from_packets'], 0)

    def test_an_unusable_fingerprint_is_counted_as_lost_not_crashed(self):
        self.add(1, 'u1', 'not-a-hash')
        report = audit(self.db, archive=self.dir)
        self.assertEqual(report['packet_lost'], 1)


if __name__ == '__main__':
    unittest.main()
