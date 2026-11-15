"""Offline checks of the real opening scene and its signature-preserving patch."""
import json
import unittest
from pathlib import Path

from conversation_graph import Reader, decode, field, numeric
from context_query import connect, packet
from context_build import DEFAULT_DB
from myp import Myp
from signature_audit import read_payload
import syo_trial as trial


class ConversationTrialTests(unittest.TestCase):
    def test_root_and_explicit_graph_are_complete(self):
        data = trial.SCENE.read_bytes()
        root, roots, nodes = decode(data)
        self.assertEqual(root.end, len(data))
        self.assertEqual(len(nodes), 296)
        self.assertTrue(roots)
        self.assertTrue(all(r in nodes for r in roots))
        for node in nodes.values():
            self.assertTrue(all(child in nodes for child in node['children']))
            if node['link_target'] is not None:
                self.assertIn(node['link_target'], nodes)
        self.assertEqual(nodes[4]['children'], [13, 24, 5])

    def test_opening_does_not_include_later_story(self):
        ids, entry, reached = trial.scene_ids()
        self.assertEqual(entry, 2)
        self.assertEqual(len(reached), 94)
        self.assertEqual(len(ids), 45)
        self.assertTrue(all(91097 <= value <= 91163 for value in ids))
        self.assertNotIn(90937, ids)

    def test_speakers_are_typed_fields_not_nearby_guids(self):
        _, _, nodes = decode(trial.SCENE.read_bytes())
        syo = numeric(field(nodes[2]['raw'], 0xADA8873C))
        yuon = numeric(field(nodes[510]['raw'], 0xADA8873C))
        self.assertIsNotNone(syo)
        self.assertIsNotNone(yuon)
        self.assertNotEqual(syo, yuon)
        self.assertTrue(nodes[13]['player_choice'])
        self.assertEqual(numeric(field(nodes[13]['raw'], 0xADA8873F)), syo)
        self.assertEqual(numeric(field(nodes[66]['raw'], 0xADA8873C)), syo)
        self.assertEqual(numeric(field(nodes[66]['raw'], 0xADA8873F)), yuon)

    def test_truncated_graph_is_rejected(self):
        with self.assertRaises(ValueError):
            decode(trial.SCENE.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            Reader(b'\xff').value(0xff)

    def test_candidate_has_exactly_reviewed_changes_and_valid_signature(self):
        verified = trial.verify(trial.OUTPUT)
        self.assertTrue(verified['rsa_valid'])
        self.assertTrue(verified['signed_bytes_identical'])
        self.assertTrue(verified['unrelated_data_unchanged'])
        self.assertEqual([t['changed_strings'] for t in verified['targets']], [60,15])

    def test_split_block_compression_round_trips_all_text(self):
        base, candidate = Myp(str(trial.BASE)), Myp(str(trial.OUTPUT))
        try:
            for plan in trial.planned_changes(base):
                entry = plan['entry']
                result = next(e for e in candidate.entries if (e['sh'],e['ph'])==(entry['sh'],entry['ph']))
                self.assertEqual(read_payload(candidate,result),plan['body'])
                self.assertEqual(result['csize'],entry['csize'])
                if plan['kind']=='dialogue':
                    self.assertEqual(plan['compression']['block_split'],12539)
        finally:
            base.f.close()
            candidate.f.close()

    def test_context_packets_use_explicit_possible_paths(self):
        db = connect(DEFAULT_DB)
        try:
            oid = db.execute('''SELECT o.id FROM occurrences o JOIN assets a ON a.id=o.asset_id
                       WHERE a.sh=? AND a.ph=? AND o.k1=? AND o.variant=65''',
                       (0x7ADA644B,0xB3BAFC2D,91097)).fetchone()[0]
            # Production exports at 60000; this record's mandatory evidence alone
            # needs about 19k, so the 18000 default is not the budget to test under.
            p=packet(db,oid,max_chars=60000)
            graph=p['verified']['conversation_graph'][0]
            self.assertEqual(graph['speaker_role'],'npc')
            self.assertIn('npc.location.tython.class.jedi_wizard.multi.master_syo_bakarn',graph['speaker_entities'])
            self.assertEqual(graph['node_id'],2)
            self.assertTrue(graph['possible_next_lines'])
            self.assertIn('runtime conditions',p['chronology'])
        finally:
            db.close()


if __name__=='__main__':
    unittest.main(verbosity=2)
