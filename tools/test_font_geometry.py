"""Regression checks for native-width Turkish letter composition."""
from pathlib import Path
import unittest
from glyph_geometry import paths
from turkish_fonts import unpack_movie, parse_font, patch_movie, TURKISH


class NativeGlyphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        cls.original = (root / 'out/swtor_fonts.original.gfx').read_bytes()
        cls.patched, cls.report = patch_movie(cls.original)
        cls.old_tags = unpack_movie(cls.original)[1]
        cls.new_tags = unpack_movie(cls.patched)[1]
        cls.old = {parse_font(p)['id']: parse_font(p) for c, p, _ in cls.old_tags if c == 75}
        cls.new = {parse_font(p)['id']: parse_font(p) for c, p, _ in cls.new_tags if c == 75}

    def test_all_24_new_letters_use_exact_native_body_and_advance(self):
        count = 0
        mapping = {'Ş': 'S', 'ş': 's', 'Ğ': 'G', 'ğ': 'g', 'İ': 'I'}
        for row in self.report:
            old, new = self.old[row['id']], self.new[row['id']]
            for char in row['added']:
                with self.subTest(font=row['id'], char=char):
                    base = old['glyphs'][ord(mapping[char])]
                    composed = new['glyphs'][ord(char)]
                    native = paths(base[0])
                    self.assertEqual(paths(composed[0])[:len(native)], native)
                    self.assertEqual(composed[1], base[1])
                    self.assertGreater(len(paths(composed[0])), len(native))
                    count += 1
        self.assertEqual(count, 24)

    def test_original_glyphs_and_nonfont_tags_untouched(self):
        for cid, old in self.old.items():
            for code, glyph in old['glyphs'].items():
                self.assertEqual(self.new[cid]['glyphs'][code], glyph)
        self.assertEqual([raw for c, _, raw in self.old_tags if c != 75],
                         [raw for c, _, raw in self.new_tags if c != 75])

    def test_full_coverage_in_all_eight_variants(self):
        self.assertEqual(len(self.report), 8)
        for row in self.report:
            self.assertTrue(TURKISH <= self.new[row['id']]['glyphs'].keys())

    def test_truncated_shapes_rejected(self):
        for data in (b'', b'\x10', b'\x10\xff'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                paths(data)


if __name__ == '__main__':
    unittest.main(verbosity=2)
