"""The full-archive driver's own rules, tested without an archive or a key.

``build_archive`` is already covered where it lives. What is new here is the
deciding: which translation is used, which is stale, and what one bad table
may cost the rest.
"""
import hashlib
import struct
import unittest

import build_full_patch
from signature_preserving_patch import parse_stb


def stb(entries):
    """A minimal STB table. ``entries`` is [((k1, k2, variant, flag), text)]."""
    head = b'\x01\0\0' + struct.pack('<I', len(entries))
    base = 7 + len(entries) * 26
    table, data = bytearray(), bytearray()
    for (k1, k2, variant, flag), text in entries:
        raw = text.encode('utf-8')
        table.extend(struct.pack('<IIBBf', k1, k2, variant, flag, 0.0))
        table.extend(struct.pack('<III', len(raw), base + len(data), len(raw)))
        data.extend(raw)
    return head + bytes(table) + bytes(data)


def row(source, target):
    return dict(source_sha256=hashlib.sha256(source.encode('utf-8')).hexdigest(),
                target=target)


class TableBodyTests(unittest.TestCase):
    KEY = (1, 2, 0, 1)
    OTHER = (3, 4, 0, 1)

    def body(self, entries, rows):
        self.stale, self.refused = [], []
        return build_full_patch.body_for_table(
            parse_stb(stb(entries)), rows, self.stale, self.refused, 'test')

    def test_a_translated_line_is_written(self):
        body = self.body([(self.KEY, 'Hello.')], {self.KEY: row('Hello.', 'Merhaba.')})
        self.assertIn('Merhaba.', body.decode('utf-8'))

    def test_the_untranslated_lines_keep_their_english(self):
        body = self.body([(self.KEY, 'Hello.'), (self.OTHER, 'Goodbye.')],
                         {self.KEY: row('Hello.', 'Merhaba.')})
        text = body.decode('utf-8')
        self.assertIn('Merhaba.', text)
        self.assertIn('Goodbye.', text)

    def test_a_table_with_nothing_translated_is_left_alone(self):
        """Rewriting a table to the bytes it already has is work for nothing,
        and every rewritten table costs a payload in the archive."""
        self.assertIsNone(self.body([(self.KEY, 'Hello.')], {}))

    def test_a_translation_of_text_that_has_changed_is_refused(self):
        """The game was patched under us: the line on disk is no longer the
        line that was translated, so the English stays and the row is named."""
        body = self.body([(self.KEY, 'Hello again.')],
                         {self.KEY: row('Hello.', 'Merhaba.')})
        self.assertIsNone(body)
        self.assertEqual(len(self.stale), 1)
        self.assertEqual(self.stale[0]['key'], list(self.KEY))

    def test_a_stale_line_does_not_stop_its_neighbours(self):
        body = self.body([(self.KEY, 'Hello again.'), (self.OTHER, 'Goodbye.')],
                         {self.KEY: row('Hello.', 'Merhaba.'),
                          self.OTHER: row('Goodbye.', 'Hosca kal.')})
        self.assertIn('Hosca kal.', body.decode('utf-8'))
        self.assertIn('Hello again.', body.decode('utf-8'))
        self.assertEqual(len(self.stale), 1)

    def test_a_key_the_table_does_not_hold_is_ignored(self):
        """The database is wider than any one table; a key that belongs to
        another table is not an error here."""
        body = self.body([(self.KEY, 'Hello.')],
                         {self.KEY: row('Hello.', 'Merhaba.'),
                          (9, 9, 0, 1): row('Elsewhere.', 'Baska yerde.')})
        self.assertIn('Merhaba.', body.decode('utf-8'))
        self.assertEqual(self.refused, [])

    def test_a_changed_placeholder_fails_only_its_own_table(self):
        """build_stb refuses the whole table, which is right -- but the
        refusal must not reach the other 5,665."""
        body = self.body([(self.KEY, 'Go to <<1>>.')],
                         {self.KEY: row('Go to <<1>>.', 'Oraya git.')})
        self.assertIsNone(body)
        self.assertEqual(len(self.refused), 1)
        self.assertEqual(self.refused[0]['table'], 'test')

    def test_identical_texts_share_one_offset(self):
        """The format allows it and Turkish repeats itself; paying twice for
        the same bytes grows the archive for nothing."""
        body = self.body([(self.KEY, 'Yes.'), (self.OTHER, 'Yes.')],
                         {self.KEY: row('Yes.', 'Evet.'),
                          self.OTHER: row('Yes.', 'Evet.')})
        self.assertEqual(body.decode('utf-8').count('Evet.'), 1)


class CapitalLabelTests(unittest.TestCase):
    """The client capitalises menu labels with a table that stops at Latin-1.

    Seen in the game on 14 November: "Öğreticiler" drawn as "ÖğRETİCİLER",
    "Kişisel" as "KIşISEL". Writing the label already in capitals leaves the
    client nothing to convert.
    """

    def test_turkish_capitals(self):
        self.assertEqual(build_full_patch.turkish_upper('Öğreticiler'), 'ÖĞRETİCİLER')
        self.assertEqual(build_full_patch.turkish_upper('Kişisel'), 'KİŞİSEL')
        self.assertEqual(build_full_patch.turkish_upper('Sınıf'), 'SINIF')
        self.assertEqual(build_full_patch.turkish_upper('Hızlı Erişim Çubuğu'),
                         'HIZLI ERİŞİM ÇUBUĞU')

    def test_a_whole_table_rule_capitalises_every_plain_label(self):
        self.assertEqual(build_full_patch.capitalised_label(
            '/resources/en-us/str/gui/gameoptions.stb', 'Oyundan Çık'), 'OYUNDAN ÇIK')

    def test_a_listed_rule_capitalises_only_what_it_lists(self):
        path = '/resources/en-us/str/gui/preferences.stb'
        self.assertEqual(build_full_patch.capitalised_label(path, 'Çeşitli'), 'ÇEŞİTLİ')
        self.assertEqual(build_full_patch.capitalised_label(path, 'Olduğun Yerde Siper Al'),
                         'Olduğun Yerde Siper Al')

    def test_other_tables_are_untouched(self):
        self.assertEqual(build_full_patch.capitalised_label(
            '/resources/en-us/str/qst.stb', 'Çeşitli'), 'Çeşitli')

    def test_a_text_with_a_variable_is_left_alone(self):
        path = '/resources/en-us/str/gui/gameoptions.stb'
        self.assertEqual(build_full_patch.capitalised_label(path, '<<1>> ile çık'),
                         '<<1>> ile çık')

    def test_a_table_without_a_path_is_left_alone(self):
        self.assertEqual(build_full_patch.capitalised_label(None, 'Çeşitli'), 'Çeşitli')


class PluralChoiceTests(unittest.TestCase):
    """The options of "<<1[...]>>" tokens, put into Turkish at build time.

    The pipeline copies a token verbatim, so the options stayed English
    inside Turkish sentences: "0 Güçlendirilmiş Characters".
    """

    SECONDS = '<<2[%d seconds/%d second/%d seconds]>>'

    def test_a_known_set_is_written_in_turkish(self):
        self.assertEqual(
            build_full_patch.turkish_plural_choices('Hız %s boyunca azalır.' % self.SECONDS),
            'Hız <<2[%d saniye/%d saniye/%d saniye]>> boyunca azalır.')

    def test_the_space_before_the_bracket_is_kept(self):
        """"<<1 [" and "<<1[" are both in the game; rewriting one into the
        other is a change to the token the client parses, not to its words."""
        self.assertEqual(
            build_full_patch.turkish_plural_choices(
                '<<1>> Güçlendirilmiş <<1 [Characters/Character/Characters]>>'),
            '<<1>> Güçlendirilmiş <<1 [Karakter/Karakter/Karakter]>>')

    def test_an_unknown_set_passes_through(self):
        """Grammatical sets ("is/are", "s/") wait for a decision; a set the
        mapping does not name must reach the archive exactly as written."""
        for text in ('<<CA:1>>, şuna karşı <<1[is/are]>> bağışık:',
                     'kışkırt<<1[s/]>>', '<<1[%d/%d/%d]>> saniye', 'Merhaba.'):
            with self.subTest(text=text):
                self.assertEqual(build_full_patch.turkish_plural_choices(text), text)

    def test_a_unit_already_in_the_sentence_is_not_written_twice(self):
        """The model sometimes wrote the unit after the token: "<<2[...]>>
        saniyeliğine". Turkish options there would read "5 saniye saniyeliğine"."""
        self.assertEqual(
            build_full_patch.turkish_plural_choices('hedefi %s saniyeliğine sersemletir' % self.SECONDS),
            'hedefi <<2[%d/%d/%d]>> saniyeliğine sersemletir')
        self.assertEqual(
            build_full_patch.turkish_plural_choices('%s boyunca' % self.SECONDS),
            '<<2[%d saniye/%d saniye/%d saniye]>> boyunca')

    def test_every_token_in_a_line_is_rewritten(self):
        self.assertEqual(
            build_full_patch.turkish_plural_choices(
                '<<1[$d Days/$d Day/$d Days]>>, <<2[$d Hours/$d Hour/$d Hours]>>'),
            '<<1[$d Gün/$d Gün/$d Gün]>>, <<2[$d Saat/$d Saat/$d Saat]>>')

    def test_every_mapping_keeps_the_shape_the_archive_check_demands(self):
        """A mapping entry that dropped an option or a "%d" would make
        build_stb refuse every table that carries it, at build time, far from
        the line that caused it."""
        from signature_preserving_patch import placeholders
        entries = dict(build_full_patch.PLURAL_CHOICES)
        entries.update({english: bare for english, (_, bare)
                        in build_full_patch.PLURAL_CHOICE_UNITS.items()})
        for english, turkish in entries.items():
            with self.subTest(english=english):
                self.assertEqual(placeholders('<<1[%s]>>' % english),
                                 placeholders('<<1[%s]>>' % turkish))
                self.assertEqual(english.count('/'), turkish.count('/'))

    def test_the_rewritten_line_passes_the_placeholder_check(self):
        """The rewrite changes the token's text; the table must still be
        written rather than refused for a changed placeholder."""
        key = (1, 2, 0, 1)
        source = 'Grants %s of immunity.' % self.SECONDS
        target = build_full_patch.archive_text(
            '/resources/en-us/str/abl.stb', '%s bağışıklık sağlar.' % self.SECONDS)
        refused = []
        body = build_full_patch.body_for_table(
            parse_stb(stb([(key, source)])), {key: row(source, target)}, [], refused, 't')
        self.assertEqual(refused, [])
        self.assertIn('<<2[%d saniye/%d saniye/%d saniye]>> bağışıklık sağlar.',
                      body.decode('utf-8'))

    def test_a_label_table_still_capitalises(self):
        """The plural layer sits beside the capital-label layer; it must not
        replace it."""
        self.assertEqual(build_full_patch.archive_text(
            '/resources/en-us/str/gui/gameoptions.stb', 'Oyundan Çık'), 'OYUNDAN ÇIK')


class InstallPlanTests(unittest.TestCase):
    """What an install does, decided without a 37 MB file or a closed game."""

    ENGLISH = 'e' * 64
    PILOT = 'p' * 64
    NEW = 'n' * 64

    def plan(self, live):
        return build_full_patch.install_plan(live, self.NEW, self.ENGLISH)

    def test_installing_over_the_english_is_one_step(self):
        self.assertEqual(self.plan(self.ENGLISH),
                         [('install', self.ENGLISH, self.NEW)])

    def test_installing_over_the_pilot_restores_first(self):
        """An install must start from a state that can be named, and a failure
        between the two steps leaves the game in English, not in half a patch."""
        self.assertEqual(self.plan(self.PILOT),
                         [('restore', self.PILOT, self.ENGLISH),
                          ('install', self.ENGLISH, self.NEW)])

    def test_installing_what_is_already_there_does_nothing(self):
        self.assertEqual(self.plan(self.NEW), [])

    def test_every_step_names_what_it_expects_to_find_and_to_leave(self):
        """atomic_install refuses on a mismatch, so a wrong pair here is a
        refused install rather than a replaced archive."""
        for current, result in [(c, r) for _, c, r in self.plan(self.PILOT)]:
            self.assertEqual(len(current), 64)
            self.assertEqual(len(result), 64)


class SourceTests(unittest.TestCase):
    def test_the_source_is_the_untouched_english_archive(self):
        """The live archive carries the pilot patch. Building from it would
        translate a translation, and the report would still look clean."""
        self.assertTrue(str(build_full_patch.SOURCE).endswith('.tor.orig'))

    def test_the_candidate_is_not_the_live_archive(self):
        self.assertIn('out', build_full_patch.CANDIDATE.parts)


if __name__ == '__main__':
    unittest.main()
