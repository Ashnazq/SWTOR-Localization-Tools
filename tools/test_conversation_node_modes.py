import json
import sqlite3
import unittest

from conversation_node_modes import collect, extract, split_alien_vo


def node(fields):
    return json.dumps(fields)


def field(fid, kind, value):
    return {'id': '40000000%08x' % fid, 'value': {'kind': kind, 'value': value}}


class SplitTests(unittest.TestCase):
    def test_species_and_voice_are_read_not_guessed(self):
        self.assertEqual(split_alien_vo('cnv.alien_vo.trandoshan.male_qyzen_fess'),
                         ('trandoshan', 'male_qyzen_fess'))

    def test_a_voice_name_with_dots_keeps_its_tail(self):
        self.assertEqual(split_alien_vo('cnv.alien_vo.gand.male.sgt_yuun'),
                         ('gand', 'male.sgt_yuun'))

    def test_anything_that_is_not_an_alien_vo_path_yields_nothing(self):
        self.assertEqual(split_alien_vo('npc.alliance.camp.hylo_visz'), (None, None))
        self.assertEqual(split_alien_vo(''), (None, None))


class CollectTests(unittest.TestCase):
    def test_the_three_fields_are_picked_up(self):
        found = {}
        collect([field(0xD05D14BE, 'string', 'Multiplayer'),
                 field(0x7332DBD7, 'string', 'cnv.alien_vo.hutttwilek.male'),
                 field(0x2BD6139A, 'string', 'grant_codex')], found)
        self.assertEqual(found['dialogue_mode'], 'Multiplayer')
        self.assertEqual(found['alien_vo_fqn'], 'cnv.alien_vo.hutttwilek.male')
        self.assertEqual(found['actions'], ['grant_codex'])

    def test_a_field_nested_inside_a_list_is_still_found(self):
        found = {}
        collect([{'id': '4000000000000001', 'value': {'kind': 'list', 'entries': [
            {'key': 1, 'value': {'kind': 'object', 'fields': [field(0xD05D14BE, 'string', 'Singleplayer')]}}]}}],
            found)
        self.assertEqual(found['dialogue_mode'], 'Singleplayer')

    def test_a_non_string_value_is_not_taken_as_a_mode(self):
        found = {}
        collect([field(0xD05D14BE, 'int', 3)], found)
        self.assertEqual(found, {})

    def test_duplicate_action_labels_are_not_repeated(self):
        found = {}
        collect([field(0x2BD6139A, 'string', 'veteran'), field(0x0E062CA2, 'string', 'veteran')], found)
        self.assertEqual(found['actions'], ['veteran'])


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.execute('CREATE TABLE conversation_node_details(entity_id INTEGER, node_id INTEGER, '
                        'extra_fields_json TEXT)')

    def tearDown(self):
        self.db.close()

    def add(self, entity_id, node_id, fields):
        self.db.execute('INSERT INTO conversation_node_details VALUES(?,?,?)',
                        (entity_id, node_id, node(fields)))

    def test_only_nodes_that_carry_a_field_get_a_row(self):
        self.add(1, 1, [field(0xD05D14BE, 'string', 'Default')])
        self.add(1, 2, [field(0x4A55533B, 'int', -1)])          # nothing we read
        report = extract(self.db)
        self.assertEqual(report['nodes_scanned'], 2)
        self.assertEqual(report['rows_written'], 1)
        rows = self.db.execute('SELECT entity_id,node_id,dialogue_mode FROM conversation_node_modes').fetchall()
        self.assertEqual([tuple(r) for r in rows], [(1, 1, 'Default')])

    def test_alien_vo_is_split_into_species_and_voice(self):
        self.add(2, 5, [field(0x7332DBD7, 'string', 'cnv.alien_vo.duros.male_envoy')])
        extract(self.db)
        row = self.db.execute('SELECT alien_vo_species,alien_vo_voice FROM conversation_node_modes').fetchone()
        self.assertEqual(tuple(row), ('duros', 'male_envoy'))

    def test_rerunning_does_not_duplicate_rows(self):
        self.add(3, 1, [field(0xD05D14BE, 'string', 'Default')])
        extract(self.db)
        extract(self.db)
        self.assertEqual(self.db.execute('SELECT count(*) FROM conversation_node_modes').fetchone()[0], 1)

    def test_unparsable_json_is_skipped_not_fatal(self):
        self.db.execute('INSERT INTO conversation_node_details VALUES(?,?,?)', (4, 1, '{not json'))
        self.add(4, 2, [field(0xD05D14BE, 'string', 'Default')])
        report = extract(self.db)
        self.assertEqual(report['rows_written'], 1)

    def test_the_report_states_that_a_mode_is_not_an_addressee_count(self):
        self.add(5, 1, [field(0xD05D14BE, 'string', 'Multiplayer')])
        report = extract(self.db)
        self.assertTrue(any('addressee' in line for line in report['policy']))


if __name__ == '__main__':
    unittest.main()
