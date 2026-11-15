import json
import tempfile
import unittest
from pathlib import Path

from context_build import DEFAULT_DB
from context_query import connect, packet
from context_ready import assess
from glossary_candidates import PROPOSALS, candidates, import_decisions, propose_top


def dialogue(path):
    return {'target': {'source_text': 'Coro way nim-nee kna naa ka sunree'},
            'source': {'internal_path': path},
            'verified': {'binary_references': [{'namespace': 'cnv'}], 'reviewed_facts': {},
                         'conversation_graph': [{'speaker_role': 'npc', 'speaker_entities': ['npc.test.a'],
                                                 'is_reachable': True}]},
            'available_reference_count': 1}


class AlienSpeechTests(unittest.TestCase):
    def test_alien_speech_is_held_even_with_a_named_speaker(self):
        result = assess(dialogue('/resources/en-us/str/cnv/alien_vo/hutt/male_dark.stb'))
        self.assertFalse(result['eligible'])
        self.assertIn('alien_speech_is_not_translated', result['reasons'])

    def test_an_ordinary_dialogue_table_is_not_caught_by_the_rule(self):
        result = assess(dialogue('/resources/en-us/str/cnv/location/hoth/class/spy/aristocra_saganu.stb'))
        self.assertTrue(result['eligible'])

    def test_the_shipped_alien_records_are_all_held(self):
        db = connect(DEFAULT_DB)
        try:
            rows = db.execute('''SELECT o.id FROM occurrences o JOIN assets a ON a.id=o.asset_id
                WHERE a.internal_path LIKE '%/alien_vo/%' AND o.byte_length>0
                ORDER BY o.id LIMIT 5''').fetchall()
            self.assertTrue(rows)
            for row in rows:
                gate = packet(db, row[0], max_chars=60000)['production_context_gate']
                self.assertIn('alien_speech_is_not_translated', gate['reasons'])
        finally:
            db.close()


class GlossaryCandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        handle.close()
        cls.scratch = Path(handle.name)
        cls.document = candidates(min_uses=200, out=cls.scratch)

    @classmethod
    def tearDownClass(cls):
        cls.scratch.unlink(missing_ok=True)

    def test_terms_are_counted_with_their_evidence(self):
        self.assertTrue(self.document['decisions'])
        for decision in self.document['decisions']:
            self.assertGreaterEqual(decision['uses'], 200)
            self.assertGreaterEqual(decision['distinct_records'], 1)
        self.assertIsNone(self.document['reviewer'])

    def test_grammar_capitals_are_not_offered_as_terms(self):
        offered = {decision['source'] for decision in self.document['decisions']}
        self.assertNotIn('You', offered)
        self.assertNotIn('The', offered)


class GlossaryProposalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        handle.close()
        cls.scratch = Path(handle.name)
        cls.document = propose_top(count=50, out=cls.scratch)

    @classmethod
    def tearDownClass(cls):
        cls.scratch.unlink(missing_ok=True)

    def test_a_decided_term_is_reported_as_decided_not_asked_again(self):
        decided = [r for r in self.document['decisions'] if r['status'] == 'already_decided']
        self.assertTrue(decided)
        for row in decided:
            self.assertIn(row['proposed_kind'], ('preserve', 'translate', 'conditional', 'not_a_term'))
            self.assertIn('karar:', row['reason'])
            if row['proposed_kind'] == 'preserve':
                self.assertEqual(row['target'], row['source'])
            if row['proposed_kind'] == 'conditional':
                self.assertTrue(row['variants'])
            if row['proposed_kind'] == 'not_a_term':
                self.assertIsNone(row['target'])

    def test_an_undecided_term_says_so_with_a_usable_reason(self):
        for row in self.document['decisions']:
            if row['status'] != 'already_decided':
                self.assertIn(row['status'], ('draft', 'needs_decision'))
                self.assertGreater(len(row['reason']), 30, row['source'])

    def test_the_ambiguous_terms_are_conditional_rather_than_fixed(self):
        kinds = {row['source']: row['proposed_kind'] for row in self.document['decisions']}
        for term in ('Master', 'Captain', 'Imperial', 'Force'):
            self.assertEqual(kinds[term], 'conditional', term)

    def test_the_proposal_is_unsigned(self):
        self.assertIsNone(self.document['reviewer'])
        self.assertIsNone(self.document['date'])
        self.assertEqual(PROPOSALS['Jedi'][0], 'preserve')

    def test_proposing_does_not_overwrite_the_candidate_listing(self):
        listing = Path(__file__).resolve().parents[1] / 'out/glossary_candidates.json'
        before = json.loads(listing.read_text(encoding='utf-8'))
        propose_top(count=10, out=self.scratch)
        after = json.loads(listing.read_text(encoding='utf-8'))
        self.assertEqual(before['min_uses'], after['min_uses'])
        self.assertEqual(before['terms'], after['terms'])


class GlossaryImportTests(unittest.TestCase):
    def document(self):
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        handle.close()
        path = Path(handle.name)
        try:
            return candidates(min_uses=2000, out=path), path
        finally:
            path.unlink(missing_ok=True)

    def test_an_unsigned_or_empty_decision_file_imports_nothing(self):
        document, _ = self.document()
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        handle.close()
        path = Path(handle.name)
        try:
            path.write_text(json.dumps(document), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'reviewer'):
                import_decisions(path, apply=False)
            path.write_text(json.dumps(dict(document, reviewer='Deniz', date='2026-11-04')), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'nothing to import'):
                import_decisions(path, apply=False)
        finally:
            path.unlink(missing_ok=True)

    def test_a_signed_decision_with_a_target_is_accepted_without_writing(self):
        document, _ = self.document()
        signed = dict(document, reviewer='Deniz', date='2026-11-04')
        signed['decisions'] = [dict(signed['decisions'][0], target='Cumhuriyet', status='draft')]
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        handle.close()
        path = Path(handle.name)
        try:
            path.write_text(json.dumps(signed), encoding='utf-8')
            import_decisions(path, apply=False)
        finally:
            path.unlink(missing_ok=True)


if __name__ == '__main__':
    unittest.main()

class LiteralPercentTests(unittest.TestCase):
    """A percent sign in prose is not a printf conversion."""

    def test_a_percentage_followed_by_a_word_is_not_a_token(self):
        from context_rules import protected
        for text in ('Less than 25% of the abilities', 'Increases accuracy by 30% and armor',
                     'Armor has been reduced by 5% for 15 seconds.', '75% or higher'):
            self.assertEqual(protected(text)['printf'], [], text)

    def test_turkish_may_move_the_percent_sign(self):
        from context_rules import validate_translation
        self.assertEqual(validate_translation('Less than 25% of the abilities',
                                              "Yeteneklerin %25'inden azı"), [])
        self.assertEqual(validate_translation('75% or higher', '%75 veya üzeri'), [])

    def test_a_real_printf_token_is_still_protected(self):
        from context_rules import protected, validate_translation
        self.assertEqual(protected('You have %d credits')['printf'], ['%d'])
        self.assertEqual(protected('%1$s joined')['printf'], ['%1$s'])
        self.assertIn('printf_changed', validate_translation('You have %d credits', 'Krediniz var'))

