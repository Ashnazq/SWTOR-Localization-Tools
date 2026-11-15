"""The rule under test, in one line: front vowels after "Jedi", and an
apostrophe before a case suffix but never before a plural one."""
import sqlite3
import unittest

from turkish_orthography import JEDI, JEDI_CORRECT, PADAWAN, fix, repair


class PronunciationTests(unittest.TestCase):
    """"Jedi" is said /ceday/ in Turkish, so its suffixes are back-vowelled.

    The suffix follows the sound, not the spelling -- the rule that gives
    "Bordeaux'ya" and not "Bordeaux'ye". An earlier version of this pass took
    the harmony from the written "-di" and produced "Jediler"; nobody says
    "cedi", so these tests pin the reading down.
    """

    def test_the_plural_is_back_vowelled(self):
        self.assertEqual(fix('Daha deneyimli Jediler ilgilenmeli.')[0],
                         "Daha deneyimli Jedi'lar ilgilenmeli.")

    def test_a_suffix_after_the_plural_follows_too(self):
        self.assertEqual(fix('İlk Jedilerin yolu')[0], "İlk Jedi'ların yolu")

    def test_the_genitive_has_no_buffer_consonant(self):
        """Spoken the word ends in a consonant, so it is Jedayin, not Jedaynin."""
        self.assertEqual(fix("Jedi'nin gücü")[0], "Jedi'ın gücü")

    def test_the_accusative_and_dative_lose_the_y(self):
        self.assertEqual(fix("Jedi'yi gördüm")[0], "Jedi'ı gördüm")
        self.assertEqual(fix("Jedi'ye söyle")[0], "Jedi'a söyle")

    def test_the_ablative_and_locative_are_back_vowelled(self):
        self.assertEqual(fix("Jedi'den kaçtı")[0], "Jedi'dan kaçtı")
        self.assertEqual(fix("Jedi'de kaldı")[0], "Jedi'da kaldı")

    def test_the_copula_follows_the_sound(self):
        self.assertEqual(fix("Jedi'yim ben")[0], "Jedi'ım ben")
        self.assertEqual(fix("Sen bir Jedi'sin")[0], "Sen bir Jedi'sın")

    def test_a_form_already_right_is_left_alone(self):
        for correct in ("Jedi'lar", "Jedi'ların", "Jedi'ın", "Jedi'ı", "Jedi'a", "Jedi'dan"):
            with self.subTest(correct):
                self.assertEqual(fix('Bir %s var.' % correct)[0], 'Bir %s var.' % correct)

    def test_a_missing_apostrophe_is_restored(self):
        self.assertEqual(fix('Jediların yolu')[0], "Jedi'ların yolu")


class ApostropheKeptForJediTests(unittest.TestCase):
    """The general "no apostrophe before a plural" rule must not reach Jedi."""

    def test_jedi_keeps_its_apostrophe_in_the_plural(self):
        self.assertEqual(fix("Jedi'lar geldi")[0], "Jedi'lar geldi")
        self.assertEqual(fix("Jedi'ların yolu")[0], "Jedi'ların yolu")

    def test_a_name_read_as_written_still_loses_it(self):
        self.assertEqual(fix("Hutt'larla savaştık")[0], 'Huttlarla savaştık')
        self.assertEqual(fix("Sith'lerin gücü")[0], 'Sithlerin gücü')

    def test_the_compound_names_are_untouched(self):
        for name in ('Jedi Konseyi', 'Jedi Tarikatı', 'Jedi Şövalyesi', 'Jedi Üstadı'):
            with self.subTest(name):
                self.assertEqual(fix('Bu %s.' % name)[0], 'Bu %s.' % name)

    def test_the_bare_word_is_untouched(self):
        self.assertEqual(fix('Bir Jedi geldi.')[0], 'Bir Jedi geldi.')


class UntouchedTests(unittest.TestCase):
    def test_the_bare_words_are_left_alone(self):
        self.assertEqual(fix('Bir Jedi geldi. Ah, Padawan.')[0], 'Bir Jedi geldi. Ah, Padawan.')

    def test_an_unrecognised_form_is_reported_not_guessed(self):
        text, changes, unknown = fix("Jedi'zminden bahsetti")
        self.assertEqual(text, "Jedi'zminden bahsetti")
        self.assertEqual(changes, [])
        self.assertEqual(unknown, ["Jedi'zminden"])

    def test_the_pass_is_idempotent(self):
        once = fix("Jediler, Jedi'nin, Padawanı ve Padawan'ları....")[0]
        self.assertEqual(fix(once)[0], once)


class EllipsisTests(unittest.TestCase):
    def test_four_or_more_dots_become_three(self):
        self.assertEqual(fix('Ben....')[0], 'Ben...')
        self.assertEqual(fix('Ben......')[0], 'Ben...')

    def test_three_dots_and_a_full_stop_are_left_alone(self):
        self.assertEqual(fix('Çok... iyi. Bitti.')[0], 'Çok... iyi. Bitti.')


class ProtectedTokenTests(unittest.TestCase):
    """A repair must never disturb a placeholder."""

    def test_a_printf_token_survives(self):
        text = fix('%s adlı Jediler %d kez geldi....')[0]
        self.assertIn('%s', text)
        self.assertIn('%d', text)
        self.assertIn("Jedi'lar", text)

    def test_a_markup_token_survives(self):
        self.assertEqual(fix('<<1>>Jedileri koru')[0], "<<1>>Jedi'ları koru")


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE translations(target_text TEXT, origin TEXT)')
        for text in ('Jediler geldi', 'Padawanı gitti', 'Ben....', 'Temiz satır'):
            self.db.execute("INSERT INTO translations VALUES(?,'packet:aa')", (text,))
        self.db.execute("INSERT INTO translations VALUES(?,'pilot_tr.json')", ('Jediler',))

    def tearDown(self):
        self.db.close()

    def test_a_dry_run_changes_nothing(self):
        report = repair(self.db)
        self.assertEqual(report['corrected'], 3)
        self.assertFalse(report['applied'])
        kept = [row[0] for row in self.db.execute('SELECT target_text FROM translations')]
        self.assertIn('Jediler geldi', kept)

    def test_applying_writes_the_corrections(self):
        repair(self.db, apply_changes=True, log_path=None)
        texts = [row[0] for row in self.db.execute('SELECT target_text FROM translations')]
        self.assertIn("Jedi'lar geldi", texts)
        self.assertIn("Padawan'ı gitti", texts)
        self.assertIn('Ben...', texts)

    def test_rows_from_another_origin_are_left_alone(self):
        repair(self.db, apply_changes=True, log_path=None)
        other = self.db.execute(
            "SELECT target_text FROM translations WHERE origin='pilot_tr.json'").fetchone()
        self.assertEqual(other[0], 'Jediler')

    def test_a_second_run_finds_nothing_left(self):
        repair(self.db, apply_changes=True, log_path=None)
        self.assertEqual(repair(self.db)['corrected'], 0)

    def test_the_log_keeps_the_original_wording(self):
        import json
        import tempfile
        from pathlib import Path
        log = Path(tempfile.mkdtemp()) / 'fixes.json'
        repair(self.db, apply_changes=True, log_path=log)
        written = json.loads(log.read_text(encoding='utf-8'))
        befores = [edit['before'] for edit in written[0]['edits']]
        self.assertIn('Jediler geldi', befores)


if __name__ == '__main__':
    unittest.main()


class OtherProperNounTests(unittest.TestCase):
    """The same rule as Jedi, for every other name: no apostrophe before -lar."""

    def test_a_species_name_loses_the_apostrophe(self):
        self.assertEqual(fix("Hutt'larla savaştık")[0], 'Huttlarla savaştık')
        self.assertEqual(fix("Sith'lerin gücü")[0], 'Sithlerin gücü')

    def test_the_vowel_harmony_of_other_names_is_not_touched(self):
        """Only Jedi had the harmony wrong; changing others would break them."""
        self.assertEqual(fix("Hutt'lar")[0], 'Huttlar')
        self.assertEqual(fix("Wookiee'ler")[0], 'Wookieeler')

    def test_an_abbreviation_keeps_its_apostrophe(self):
        self.assertEqual(fix("TIE'ler havalandı")[0], "TIE'ler havalandı")

    def test_a_lowercase_word_is_not_affected(self):
        self.assertEqual(fix("asker'ler")[0], "asker'ler")

    def test_a_name_already_written_correctly_is_left_alone(self):
        self.assertEqual(fix('Huttlarla savaştık')[0], 'Huttlarla savaştık')

    def test_the_pass_stays_idempotent_with_the_new_rule(self):
        once = fix("Hutt'ların Sith'lerle ve Jedilerin savaşı....")[0]
        self.assertEqual(fix(once)[0], once)


class DerivedFormTests(unittest.TestCase):
    """Forms no table entry covers are derived from the rule, not reported."""

    def test_a_buffer_letter_is_dropped(self):
        self.assertEqual(fix("Jedi'ydı ve gitti")[0], "Jedi'dı ve gitti")
        self.assertEqual(fix("Jedi'ydın")[0], "Jedi'dın")

    def test_the_third_person_possessive_loses_its_s(self):
        self.assertEqual(fix("Jedi'si geldi")[0], "Jedi'ı geldi")

    def test_the_second_person_copula_keeps_its_s(self):
        self.assertEqual(fix("Sen bir Jedi'sın")[0], "Sen bir Jedi'sın")

    def test_a_long_unseen_form_is_handled(self):
        self.assertEqual(fix("Jedi'larımızdan biri")[0], "Jedi'larımızdan biri")
        self.assertEqual(fix("Jedi'lığa adanmış")[0], "Jedi'lığa adanmış")

    def test_an_unseen_padawan_form_gets_its_apostrophe(self):
        self.assertEqual(fix('Padawanımı çağır')[0], "Padawan'ımı çağır")
        self.assertEqual(fix("Padawan'ımı çağır")[0], "Padawan'ımı çağır")

    def test_nothing_is_reported_as_unknown_for_these(self):
        for text in ("Jedi'ydı", "Jedi'si", 'Padawanımı', "Jedi'larımızdan"):
            with self.subTest(text):
                self.assertEqual(fix(text)[2], [])
