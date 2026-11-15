import json
import unittest
from pathlib import Path

from context_build import DEFAULT_DB, ROOT
from context_query import connect, packet
from context_rules import glossary_matches, glossary_targets

GLOSSARY = json.loads((ROOT / 'context/glossary.json').read_text(encoding='utf-8'))


class GlossaryShapeTests(unittest.TestCase):
    def test_every_entry_records_who_decided_and_when(self):
        for entry in GLOSSARY['entries']:
            self.assertIn(entry['status'], ('approved', 'draft', 'not_a_glossary_term'), entry['source'])
            self.assertTrue(entry.get('decided_by'), entry['source'])
            self.assertRegex(entry.get('decided_on', ''), r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$')
            self.assertTrue(entry.get('note'), entry['source'])

    def test_a_conditional_entry_states_a_condition_for_each_form(self):
        conditional = [e for e in GLOSSARY['entries'] if e.get('variants')]
        self.assertTrue(conditional)
        for entry in conditional:
            self.assertNotIn('target', entry, entry['source'])
            for variant in entry['variants']:
                self.assertTrue(variant['when'], entry['source'])
                self.assertTrue(variant['target'], entry['source'])

    def test_the_contested_terms_are_conditional_rather_than_fixed(self):
        shape = {e['source']: ('variants' if e.get('variants') else e['status'])
                 for e in GLOSSARY['entries']}
        for term in ('Master', 'Captain', 'Imperial', 'Imperials', 'Force'):
            self.assertEqual(shape[term], 'variants', term)
        for term in ('Flirt', 'Refuse', 'Attack'):
            self.assertEqual(shape[term], 'not_a_glossary_term', term)

    def test_a_term_excluded_from_the_glossary_offers_no_turkish(self):
        for entry in GLOSSARY['entries']:
            if entry['status'] == 'not_a_glossary_term':
                self.assertIsNone(entry['target'])


class GlossaryMatchTests(unittest.TestCase):
    def test_a_term_matches_only_as_a_whole_word(self):
        entries = [e for e in GLOSSARY['entries'] if e['source'] in ('Force', 'Master')]
        self.assertEqual(len(entries), 2)
        self.assertFalse(glossary_matches(entries, 'He forced the door open.'))
        self.assertFalse(glossary_matches(entries, 'The Grandmaster spoke.'))
        self.assertTrue(glossary_matches(entries, 'The Force is strong here.'))
        self.assertTrue(glossary_matches(entries, 'Master Yuon Par is waiting.'))

    def test_bracket_markers_are_matched_with_their_brackets(self):
        flirt = [e for e in GLOSSARY['entries'] if e['source'] == '[Flirt]']
        self.assertTrue(flirt)
        self.assertTrue(glossary_matches(flirt, "[Flirt] Don't sound so grim."))
        self.assertEqual(glossary_targets(flirt[0])[0]['target'], '[Flört]')


class GlossaryInPacketTests(unittest.TestCase):
    def test_a_packet_carries_each_form_with_its_condition(self):
        db = connect(DEFAULT_DB)
        try:
            db.execute('PRAGMA cache_size=-262144')
            row = db.execute('''SELECT t.occurrence_id FROM conversation_node_texts t
                JOIN occurrences o ON o.id=t.occurrence_id JOIN texts x ON x.sha256=o.text_sha256
                WHERE o.byte_length>0 AND x.text LIKE '%Republic%'
                ORDER BY t.occurrence_id LIMIT 1''').fetchone()
            self.assertIsNotNone(row)
            result = packet(db, row[0], max_chars=60000)
            terms = {entry['source']: entry for entry in result['glossary_approved']}
            self.assertIn('Republic', terms)
            self.assertEqual(terms['Republic']['turkish'][0]['target'], 'Cumhuriyet')
            self.assertIsNone(terms['Republic']['turkish'][0]['when'])
        finally:
            db.close()


if __name__ == '__main__':
    unittest.main()
