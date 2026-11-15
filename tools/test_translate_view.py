import json
import unittest

from translate_view import (FORENSIC, build_request, glossary_for, group_key, line_view,
                            neighbour_lines, parse_reply, protected_summary, response_for,
                            scene_of, speaker_of, system_prompt)


def packet(**overrides):
    base = {
        'policy': {'target_language': 'tr-TR', 'rules': ['Translate into natural Turkish.'],
                   'variant_roles': {'A': 'spoken_line', 'P': 'player_choice_label'}},
        'target': {'uid': 'u1', 'source_text': 'You are a beast!',
                   'source_text_sha256': 'a' * 64,
                   'variant_role': {'role': 'spoken_line'},
                   'protected': {'variables': ['<<1>>'], 'printf': [], 'markup': [],
                                 'format_fields': [], 'client_escapes': [], 'named_fields': [],
                                 'urls': []},
                   'player_response_label': {'pairing': 'not_a_player_response'}},
        'source': {'internal_path': '/resources/en-us/str/cnv/x/y.stb'},
        'verified': {'conversation_graph': [{
            'fqn': 'cnv.alliance.alderaan.broonmark.broonmark',
            'speaker_role': 'npc',
            'speaker_entities': ['npc.alliance.alderaan.broonmark.wookiee_diplomat'],
            'speaker_guid': 'e00009ea293e3373',
            'payload_sha256': 'b' * 64,
            'declared_participants': [{'fqn': 'npc.a.b', 'namespace': 'npc'}],
            'stage_references': ['stg.alliance.x'],
            'possible_next_lines': [{'node_id': 7, 'speaker_entities': ['npc.a.broonmark'],
                                     'variants': [{'text': 'We are the last Talz.', 'uid': 'u9'}]}],
        }], 'binary_references': [{'table_fqn': 'str.cnv.x.y', 'fqn': 'cnv.x.y',
                                   'namespace': 'cnv', 'evidence_hex': 'deadbeef'}]},
        'glossary_approved': [{'source': 'Jedi', 'turkish': 'Jedi', 'status': 'approved'}],
        'production_context_gate': {'eligible': True, 'advisories': [
            'no_declared_quest_reference_on_this_node', 'an_adjacent_line_is_absent_from_the_shipped_data']},
        'unknown': ['quest'],
        'context_sha256': 'c' * 64,
    }
    base.update(overrides)
    return base


class GroupingTests(unittest.TestCase):
    def test_dialogue_groups_by_conversation(self):
        self.assertEqual(group_key(packet()), 'cnv:cnv.alliance.alderaan.broonmark.broonmark')

    def test_non_dialogue_groups_by_table(self):
        p = packet(verified={'binary_references': [{'table_fqn': 'str.itm', 'namespace': 'itm'}]})
        self.assertEqual(group_key(p), 'tbl:str.itm')

    def test_a_packet_with_neither_groups_by_its_source_table(self):
        p = packet(verified={})
        self.assertEqual(group_key(p), 'src:/resources/en-us/str/cnv/x/y.stb')

    def test_two_lines_of_one_conversation_land_in_one_group(self):
        a, b = packet(), packet()
        b['target'] = dict(b['target'], uid='u2')
        self.assertEqual(group_key(a), group_key(b))


class ViewTests(unittest.TestCase):
    def test_the_speaker_is_named(self):
        self.assertEqual(speaker_of(packet()),
                         'npc.alliance.alderaan.broonmark.wookiee_diplomat')

    def test_a_player_line_says_so(self):
        p = packet()
        p['verified']['conversation_graph'][0]['speaker_role'] = 'player'
        p['verified']['conversation_graph'][0]['speaker_entities'] = []
        self.assertEqual(speaker_of(p), 'the player character')

    def test_protected_tokens_are_collected_flat(self):
        self.assertEqual(protected_summary(packet()), ['<<1>>'])

    def test_the_scene_is_stated_without_hashes(self):
        scene = scene_of(packet())
        self.assertEqual(scene['conversation'], 'cnv.alliance.alderaan.broonmark.broonmark')
        self.assertIn('declared_cast', scene)
        self.assertNotIn('payload_sha256', json.dumps(scene))

    def test_neighbours_come_through_as_plain_text(self):
        around = neighbour_lines(packet())
        self.assertIn('may_lead_to', around)
        self.assertIn('We are the last Talz.', around['may_lead_to'][0])

    def test_a_line_view_carries_no_forensic_field(self):
        # keys, not substrings: "sh" lives inside the word "english"
        def keys(value):
            if isinstance(value, dict):
                for key, inner in value.items():
                    yield key
                    for found in keys(inner):
                        yield found
            elif isinstance(value, list):
                for inner in value:
                    for found in keys(inner):
                        yield found

        present = set(keys(line_view(packet(), 1)))
        self.assertEqual(present & FORENSIC, set())

    def test_the_noisy_quest_advisory_is_dropped_but_a_real_one_is_kept(self):
        view = line_view(packet(), 1)
        self.assertEqual(view['notes'], ['an_adjacent_line_is_absent_from_the_shipped_data'])

    def test_the_line_number_is_preserved(self):
        self.assertEqual(line_view(packet(), 5)['n'], 5)


class RequestTests(unittest.TestCase):
    def test_the_scene_appears_once_for_many_lines(self):
        packets = []
        for i in range(4):
            p = packet()
            p['target'] = dict(p['target'], uid='u%d' % i, source_text='line %d' % i)
            packets.append(p)
        system, user, uids = build_request(packets)
        self.assertEqual(uids, ['u0', 'u1', 'u2', 'u3'])
        self.assertEqual(user.count('cnv.alliance.alderaan.broonmark.broonmark'), 1)
        self.assertEqual(len(json.loads(user)['lines']), 4)

    def test_the_policy_is_in_the_system_part_not_the_user_part(self):
        system, user, _ = build_request([packet()])
        self.assertIn('Translate into natural Turkish.', system)
        self.assertNotIn('Translate into natural Turkish.', user)

    def test_the_system_part_is_identical_across_groups(self):
        a = packet()
        b = packet(verified={'binary_references': [{'table_fqn': 'str.itm', 'namespace': 'itm'}]})
        self.assertEqual(system_prompt(a), system_prompt(b))

    def test_the_glossary_is_deduplicated_across_the_group(self):
        entries = glossary_for([packet(), packet(), packet()])
        self.assertEqual([e['source'] for e in entries], ['Jedi'])

    def test_an_empty_group_is_refused(self):
        with self.assertRaises(ValueError):
            build_request([])

    def test_grouping_removes_the_repetition_it_is_meant_to(self):
        # 20 lines of one conversation in one request must be far smaller than
        # 20 separate packets: that ratio is the whole point.
        packets = []
        for i in range(20):
            p = packet()
            p['target'] = dict(p['target'], uid='u%d' % i)
            packets.append(p)
        system, user, _ = build_request(packets)
        grouped = len(system) + len(user)
        separate = sum(len(json.dumps(p, ensure_ascii=False, indent=2)) for p in packets)
        self.assertLess(grouped, separate / 3)


class ReplyTests(unittest.TestCase):
    def test_a_clean_reply_maps_onto_the_uids(self):
        rows = parse_reply('[{"n":1,"translation":"Bir","uncertainties":[]},'
                           '{"n":2,"translation":"İki","uncertainties":["ton"]}]', ['a', 'b'])
        self.assertEqual([r['uid'] for r in rows], ['a', 'b'])
        self.assertEqual(rows[1]['uncertainties'], ['ton'])

    def test_a_fenced_reply_is_accepted(self):
        rows = parse_reply('```json\n[{"n":1,"translation":"Bir"}]\n```', ['a'])
        self.assertEqual(rows[0]['translation'], 'Bir')

    def test_prose_around_the_array_is_tolerated(self):
        rows = parse_reply('Here you go:\n[{"n":1,"translation":"Bir"}]\nThanks!', ['a'])
        self.assertEqual(rows[0]['translation'], 'Bir')

    def test_a_missing_line_is_an_error_not_a_gap(self):
        with self.assertRaisesRegex(ValueError, 'missing lines'):
            parse_reply('[{"n":1,"translation":"Bir"}]', ['a', 'b'])

    def test_a_repeated_number_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'repeats'):
            parse_reply('[{"n":1,"translation":"Bir"},{"n":1,"translation":"Bir"}]', ['a', 'b'])

    def test_a_number_outside_the_group_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'outside the group'):
            parse_reply('[{"n":3,"translation":"Bir"}]', ['a'])

    def test_an_entry_without_a_translation_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'no translation'):
            parse_reply('[{"n":1,"uncertainties":[]}]', ['a'])

    def test_a_non_array_reply_is_refused(self):
        for text in ('not json at all', '{"n":1}', ''):
            with self.assertRaises(ValueError):
                parse_reply(text, ['a'])


class ResponseTests(unittest.TestCase):
    def test_the_hashes_come_from_the_packet_not_the_model(self):
        response = response_for(packet(), dict(translation='Sen bir hayvansın!', uncertainties=[]))
        self.assertEqual(response['source_text_sha256'], 'a' * 64)
        self.assertEqual(response['context_sha256'], 'c' * 64)
        self.assertEqual(response['uid'], 'u1')
        self.assertEqual(response['translation'], 'Sen bir hayvansın!')


if __name__ == '__main__':
    unittest.main()
