import json
import tempfile
import unittest
from pathlib import Path

from ui_surface_review import CAUTION, NOT_FOR_TRANSLATION, approve, propose_approvals, signature, surface_class


def written(document):
    handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
    with handle:
        json.dump(document, handle, ensure_ascii=False)
    return handle.name


class SignatureTests(unittest.TestCase):
    def test_an_unsigned_or_placeholder_approval_is_refused(self):
        for value in (None, '', '   ', 'TODO', 'reviewer', 'adınız', 'DRY-RUN-DEMO'):
            with self.assertRaisesRegex(ValueError, 'who decided and when'):
                signature(value, 'reviewer')

    def test_a_date_must_be_an_iso_day(self):
        with self.assertRaisesRegex(ValueError, 'ISO day'):
            signature('bugun', 'date')
        self.assertEqual(signature(' 2026-11-04 ', 'date'), '2026-11-04')

    def test_a_real_name_passes(self):
        self.assertEqual(signature('Deniz', 'reviewer'), 'Deniz')


class SurfaceClassTests(unittest.TestCase):
    def test_paths_are_split_into_client_and_content_tables(self):
        self.assertEqual(surface_class('/resources/en-us/str/gui/preferences.stb'), 'client_interface_table')
        self.assertEqual(surface_class('/resources/en-us/str/sys/worldmap.stb'), 'client_system_table')
        self.assertEqual(surface_class('/resources/en-us/str/pcs.stb'), 'client_namespace_table')
        self.assertEqual(surface_class('/resources/en-us/str/npc.stb'), 'content_namespace_table')


class ApproveRefusalTests(unittest.TestCase):
    def test_an_unsigned_document_applies_nothing(self):
        path = written(dict(reviewer=None, date=None,
                            approvals=[dict(table_path='/resources/en-us/str/gui/classnames.stb',
                                            ui_surface='gui/classnames', approve=True)]))
        try:
            with self.assertRaisesRegex(ValueError, 'who decided and when'):
                approve(path, apply=True)
        finally:
            Path(path).unlink()

    def test_a_content_table_is_not_an_interface_surface(self):
        path = written(dict(reviewer='Deniz', date='2026-11-04',
                            approvals=[dict(table_path='/resources/en-us/str/npc.stb',
                                            ui_surface='npc', approve=True)]))
        try:
            with self.assertRaisesRegex(ValueError, 'content table'):
                approve(path, apply=True)
        finally:
            Path(path).unlink()

    def test_rows_marked_not_approved_are_skipped(self):
        path = written(dict(reviewer='Deniz', date='2026-11-04',
                            approvals=[dict(table_path='/resources/en-us/str/gui/credits.stb',
                                            ui_surface='gui/credits', approve=False),
                                       dict(table_path='/resources/en-us/str/gui/classnames.stb',
                                            ui_surface='gui/classnames', approve=True)]))
        try:
            result = approve(path, apply=False)
            self.assertFalse(result['applied'])
            self.assertEqual(result['facts'], 868)
        finally:
            Path(path).unlink()

    def test_an_unknown_table_is_refused(self):
        path = written(dict(reviewer='Deniz', date='2026-11-04',
                            approvals=[dict(table_path='/resources/en-us/str/gui/not_a_table.stb',
                                            ui_surface='gui/not_a_table', approve=True)]))
        try:
            with self.assertRaisesRegex(ValueError, 'No indexed table'):
                approve(path, apply=True)
        finally:
            Path(path).unlink()


class ProposalTests(unittest.TestCase):
    def test_hazardous_families_are_proposed_as_not_approved(self):
        report = dict(table_detail=[
            dict(table_path=path, table_path_evidence='test', records_without_usage_evidence=5,
                 table_records=5, proposed_ui_surface=path.split('/str/')[-1].removesuffix('.stb'),
                 mean_length=1.0, max_length=1, translation_risk={}, samples=[])
            for path in list(NOT_FOR_TRANSLATION) + ['/resources/en-us/str/gui/combat.stb',
                                                     '/resources/en-us/str/npc.stb', ]] +
            [dict(table_path=None, table_path_evidence=None, records_without_usage_evidence=7,
                  table_records=7, proposed_ui_surface=None, mean_length=1.0, max_length=1,
                  translation_risk={}, samples=[])])
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        handle.close()
        try:
            document = propose_approvals(report, out=handle.name)
            self.assertTrue(json.loads(Path(handle.name).read_text(encoding='utf-8'))['approvals'])
        finally:
            Path(handle.name).unlink()
        by_path = {row['table_path']: row for row in document['approvals']}
        for path in NOT_FOR_TRANSLATION:
            self.assertFalse(by_path[path]['approve'], path)
            self.assertIn('do_not_approve_reason', by_path[path])
        combat = by_path['/resources/en-us/str/gui/combat.stb']
        self.assertTrue(combat['approve'])
        self.assertEqual(combat['caution'], CAUTION['/resources/en-us/str/gui/combat.stb'])
        self.assertNotIn('/resources/en-us/str/npc.stb', by_path)
        self.assertEqual(document['excluded_records'],
                         {'content_table_orphan_rows': 5, 'path_unknown': 7})
        self.assertIsNone(document['reviewer'])


if __name__ == '__main__':
    unittest.main()
