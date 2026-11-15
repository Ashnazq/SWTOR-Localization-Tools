import json
import tempfile
import unittest
from pathlib import Path

from unnamed_family_review import approve, signature, spread


class SpreadTests(unittest.TestCase):
    def test_a_short_list_is_returned_whole(self):
        self.assertEqual(spread(['a', 'b', 'c'], 12), ['a', 'b', 'c'])

    def test_samples_cover_the_whole_table_not_its_opening(self):
        items = list(range(1000))
        picked = spread(items, 12)
        self.assertEqual(picked[0], 0)
        self.assertEqual(picked[-1], 999)
        # the point of the spread: later rows must be represented
        self.assertTrue(any(value > 500 for value in picked))
        self.assertEqual(len(picked), 12)

    def test_the_spread_is_not_just_the_first_n(self):
        items = list(range(100))
        self.assertNotEqual(spread(items, 10), items[:10])

    def test_exactly_the_sample_count_is_returned_when_the_table_is_larger(self):
        for size in (13, 50, 3696):
            self.assertEqual(len(spread(list(range(size)), 12)), 12)


class SignatureTests(unittest.TestCase):
    def test_an_unsigned_review_is_refused(self):
        for value in (None, '', 'TBD', 'your name'):
            with self.assertRaises(ValueError):
                signature(value, 'reviewer')

    def test_a_date_must_be_an_iso_day(self):
        self.assertEqual(signature('2026-11-04', 'date'), '2026-11-04')
        with self.assertRaises(ValueError):
            signature('04.11.2026', 'date')


class ApproveGuardTests(unittest.TestCase):
    def write(self, document):
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        json.dump(document, handle, ensure_ascii=False)
        handle.close()
        return Path(handle.name)

    def document(self, **overrides):
        base = dict(schema='unnamed_family_approval', reviewer='Someone', date='2026-11-04',
                    families=[dict(asset_id=5938, records=3696, label_family='crew_skill_results',
                                   approve=True, samples_spread_across_the_table=['a', 'b'])])
        base.update(overrides)
        return base

    def test_a_file_of_the_wrong_schema_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'Not an unnamed_family_approval'):
            approve(self.write(self.document(schema='label_family_approval')))

    def test_a_table_left_undecided_is_not_approved(self):
        for value in (None, False):
            document = self.document()
            document['families'][0]['approve'] = value
            with self.assertRaisesRegex(ValueError, 'No approved family'):
                approve(self.write(document))

    def test_a_label_must_be_a_plain_slug(self):
        for bad in ('Mixed', 'crew skill', 'ç', 'a', ''):
            document = self.document()
            document['families'][0]['label_family'] = bad
            with self.assertRaises(ValueError):
                approve(self.write(document))

    def test_an_unsigned_file_cannot_be_applied(self):
        with self.assertRaisesRegex(ValueError, 'reviewer'):
            approve(self.write(self.document(reviewer=None)))

    def test_mixed_is_an_acceptable_label(self):
        # it must pass the slug check; the database work beyond it is not
        # exercised here, only that the label itself is not rejected
        document = self.document()
        document['families'][0]['label_family'] = 'mixed'
        try:
            approve(self.write(document))
        except ValueError as exc:
            self.assertNotIn('label_family must be', str(exc))


if __name__ == '__main__':
    unittest.main()
