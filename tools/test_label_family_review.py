import json
import tempfile
import unittest
from pathlib import Path

from label_family_review import refusal, signature


class RefusalTests(unittest.TestCase):
    def test_a_root_label_table_is_eligible(self):
        for path in ('/resources/en-us/str/qst.stb', '/resources/en-us/str/npc.stb',
                     '/resources/en-us/str/abl.stb', '/resources/en-us/str/cdx.stb'):
            self.assertIsNone(refusal(path), path)

    def test_a_table_with_no_path_is_refused_because_it_has_no_name_to_check(self):
        why = refusal(None)
        self.assertIn('no known path', why)
        self.assertEqual(refusal(''), why)

    def test_the_credit_roll_is_refused(self):
        self.assertIn('verbatim', refusal('/resources/en-us/str/gui/credits.stb'))

    def test_web_addresses_are_refused(self):
        self.assertIn('tokens', refusal('/resources/en-us/str/gui/hyperlinks.stb'))

    def test_developer_test_data_is_refused(self):
        self.assertEqual(refusal('/resources/en-us/str/test/abl.stb'), 'developer test data')

    def test_a_dialogue_table_is_not_a_label_family(self):
        self.assertIn('not a root label table',
                      refusal('/resources/en-us/str/cnv/alliance/alderaan/broonmark/broonmark.stb'))

    def test_an_interface_table_is_not_a_label_family(self):
        self.assertIn('not a root label table', refusal('/resources/en-us/str/gui/dialog.stb'))


class SignatureTests(unittest.TestCase):
    def test_an_unsigned_approval_is_refused(self):
        for value in (None, '', '  ', 'TBD', 'your name', 'Reviewer'):
            with self.assertRaises(ValueError):
                signature(value, 'reviewer')

    def test_a_date_must_be_an_iso_day(self):
        self.assertEqual(signature('2026-11-04', 'date'), '2026-11-04')
        for value in ('4 November 2026', '2026/11/04', '20261104'):
            with self.assertRaises(ValueError):
                signature(value, 'date')


class ApproveGuardTests(unittest.TestCase):
    def document(self, **overrides):
        base = dict(schema='label_family_approval', reviewer='Someone', date='2026-11-04',
                    families=[dict(table_path='/resources/en-us/str/qst.stb',
                                   label_family='qst', approve=True)])
        base.update(overrides)
        return base

    def write(self, document):
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        json.dump(document, handle, ensure_ascii=False)
        handle.close()
        return Path(handle.name)

    def test_an_approval_with_no_approved_family_is_refused(self):
        from label_family_review import approve
        path = self.write(self.document(families=[dict(table_path='/resources/en-us/str/qst.stb',
                                                       label_family='qst', approve=False)]))
        with self.assertRaisesRegex(ValueError, 'No approved family'):
            approve(path)

    def test_a_refused_table_cannot_be_smuggled_in_through_the_decision_file(self):
        from label_family_review import approve
        path = self.write(self.document(families=[dict(table_path='/resources/en-us/str/gui/credits.stb',
                                                       label_family='credits', approve=True)]))
        with self.assertRaisesRegex(ValueError, 'may not be approved'):
            approve(path)

    def test_an_unsigned_decision_file_cannot_be_applied(self):
        from label_family_review import approve
        path = self.write(self.document(reviewer=None))
        with self.assertRaisesRegex(ValueError, 'reviewer'):
            approve(path)


if __name__ == '__main__':
    unittest.main()
