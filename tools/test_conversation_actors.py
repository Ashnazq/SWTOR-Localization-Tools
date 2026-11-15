import json
import unittest

from context_build import DEFAULT_DB
from context_query import connect
from context_rules import protected, validate_translation, variant_role
from conversation_actors import participants_of, quest_steps_of, stages_of, transactions_of
from conversation_graph import decode, field, numeric
from myp import Myp

PILOT = 'cnv.alliance.camp.general_aygo'


def payload(db, fqn):
    row = db.execute('''SELECT a.sh,a.ph,s.path FROM entities e JOIN assets a ON a.id=e.asset_id
        JOIN sources s ON s.id=a.source_id WHERE e.fqn=?''', (fqn,)).fetchone()
    archive = Myp(row['path'])
    try:
        return archive.read(next(e for e in archive.entries if (e['sh'], e['ph']) == (row['sh'], row['ph'])))
    finally:
        archive.f.close()


class VariantRoleTests(unittest.TestCase):
    def test_variant_letters_carry_their_measured_role_in_dialogue(self):
        self.assertEqual(variant_role(ord('A'), dialogue=True)['role'], 'spoken_line')
        self.assertEqual(variant_role(ord('P'), dialogue=True)['role'], 'player_choice_label')
        self.assertEqual(variant_role('A', dialogue=True)['role'], 'spoken_line')

    def test_outside_dialogue_the_letter_is_not_called_a_spoken_line(self):
        plain = variant_role(ord('A'))
        self.assertEqual(plain['role'], 'primary_variant')
        self.assertEqual(plain['evidence'], 'none')
        self.assertEqual(variant_role(ord('P'))['role'], 'secondary_variant')

    def test_an_empty_label_row_is_not_a_separate_label(self):
        from context_rules import label_pairing
        # Every player line has a P row, but 17,448 of them are empty; an empty
        # row means the spoken text is itself what the choice UI shows.
        self.assertEqual(label_pairing({'A'}, True)['pairing'], 'label_is_this_text')
        self.assertEqual(label_pairing({'A', 'P'}, True)['pairing'], 'separate_label')
        self.assertEqual(label_pairing({'A', 'P'}, False)['pairing'], 'not_a_player_response')

    def test_a_player_line_without_a_real_label_is_flagged_in_a_packet(self):
        from context_build import DEFAULT_DB
        from context_query import connect, packet
        db = connect(DEFAULT_DB)
        try:
            row = db.execute('''SELECT t.occurrence_id FROM conversation_node_texts t
                JOIN conversation_nodes n ON n.entity_id=t.entity_id AND n.node_id=t.node_id
                JOIN occurrences o ON o.id=t.occurrence_id
                WHERE n.speaker_role='player' AND o.variant=65 AND o.byte_length>0
                  AND NOT EXISTS(SELECT 1 FROM occurrences p WHERE p.asset_id=o.asset_id
                      AND p.k1=o.k1 AND p.k2=o.k2 AND p.variant=80 AND p.byte_length>0)
                ORDER BY t.occurrence_id LIMIT 1''').fetchone()
            self.assertIsNotNone(row)
            result = packet(db, row[0], max_chars=60000)
            self.assertEqual(result['target']['player_response_label']['pairing'], 'label_is_this_text')
            self.assertIn('player_response_text_is_also_the_on_screen_label',
                          result['production_context_gate']['advisories'])
        finally:
            db.close()

    def test_unmeasured_letter_is_not_given_a_meaning(self):
        unknown = variant_role(ord('F'), dialogue=True)
        self.assertEqual(unknown['role'], 'unknown_variant_letter')
        self.assertEqual(unknown['evidence'], 'none')


class ClientTokenTests(unittest.TestCase):
    def test_client_escapes_and_named_fields_are_protected(self):
        source = 'The $Q<<1>>$Q channel is in use. (%questName)'
        fields = protected(source)
        self.assertEqual(fields['client_escapes'], ['$Q', '$Q'])
        self.assertEqual(fields['named_fields'], ['%questName'])
        self.assertEqual(fields['variables'], ['<<1>>'])

    def test_dropping_a_client_escape_or_named_field_is_an_error(self):
        source = '$Rusage: Submit a bug report$R/bug [description]'
        self.assertEqual(validate_translation(source, source.replace('$R', '', 1)), ['client_escapes_changed'])
        survey = 'Tell us about (%questName).'
        self.assertEqual(validate_translation(survey, 'Bize (%quest) hakkinda bilgi verin.'),
                         ['named_fields_changed'])

    def test_a_literal_percent_sign_is_not_treated_as_a_field(self):
        self.assertEqual(protected('Healing received reduced by 15%.')['named_fields'], [])


class DeclaredManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = connect(DEFAULT_DB)
        cls.body = payload(cls.db, PILOT)
        cls.root, cls.roots, cls.nodes = decode(cls.body, strict=False)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_declared_cast_is_read_with_byte_evidence(self):
        cast = participants_of(self.root, self.body)
        names = {row['fqn']: row for row in cast}
        self.assertIn('npc.alliance.camp.admiral_aygo', names)
        self.assertIn('stg.alliance.alliance_1npc_ots', names)
        entry = names['npc.alliance.camp.admiral_aygo']
        self.assertEqual(entry['namespace'], 'npc')
        self.assertIn(b'npc.alliance.camp.admiral_aygo',
                      bytes.fromhex(entry['evidence_hex']))
        self.assertEqual(self.body[entry['evidence_offset']:entry['evidence_offset'] + 4],
                         bytes.fromhex(entry['evidence_hex'])[:4])

    def test_every_node_speaker_is_a_declared_participant(self):
        declared = {row['fqn'] for row in participants_of(self.root, self.body)}
        guids = {}
        for row in self.db.execute('SELECT guid,fqn FROM entities WHERE fqn IN (%s)'
                                   % ','.join('?' * len(declared)), tuple(declared)):
            guids[row['guid']] = row['fqn']
        speakers = {'%016x' % numeric(field(n['raw'], 0xADA8873C))
                    for n in self.nodes.values() if numeric(field(n['raw'], 0xADA8873C))}
        self.assertTrue(speakers)
        self.assertTrue(all(guids.get(guid) in declared for guid in speakers))

    def test_stage_reference_is_reported_without_claiming_a_scene_state(self):
        self.assertEqual(stages_of(self.root), ['stg.alliance.alliance_1npc_ots'])


class QuestStepDecodingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = connect(DEFAULT_DB)
        cls.body = payload(cls.db, PILOT)
        cls.root, _, cls.nodes = decode(cls.body, strict=False)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def quests(self):
        index = {}
        for row in self.db.execute("SELECT id,guid,fqn FROM entities WHERE namespace IN ('qst','stg')"):
            index.setdefault(int(row['guid'], 16) & ((1 << 48) - 1), dict(row))
        return index

    def test_quest_step_values_split_into_a_quest_and_a_small_index(self):
        index = self.quests()
        decoded, undecoded = [], 0
        for node in self.nodes.values():
            rows, missing = quest_steps_of(node, index)
            decoded.extend(rows)
            undecoded += missing
        self.assertTrue(decoded)
        self.assertEqual(undecoded, 0)
        for row in decoded:
            self.assertLess(row['step_index'], 1 << 16)
            self.assertEqual(int(row['raw_value']) >> 16,
                             int(index[int(row['raw_value']) >> 16]['guid'], 16) & ((1 << 48) - 1))

    def test_node_quest_field_resolves_to_a_quest_object(self):
        resolved = 0
        for node in self.nodes.values():
            value = numeric(field(node['raw'], 0xB21F4106))
            if not value:
                continue
            row = self.db.execute('SELECT namespace FROM entities WHERE guid=?', ('%016x' % value,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row['namespace'], 'qst')
            resolved += 1
        self.assertGreater(resolved, 0)

    def test_transaction_fields_keep_their_field_id_instead_of_a_guessed_direction(self):
        rows = [row for node in self.nodes.values() for row in transactions_of(node)]
        self.assertTrue(rows)
        self.assertEqual({row['field_id'] for row in rows} - {'946e6bf1', '946e6bf2'}, set())
        self.assertTrue(all(row['slot_field_id'] in ('9a7ba580', '9a7ba581') for row in rows))


if __name__ == '__main__':
    unittest.main()
