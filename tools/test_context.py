import copy
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest

from context_binary import Cursor, STRING_FIELD, stb_records, string_references, text_hash
from context_build import SCHEMA
from context_query import packet, import_facts, validate_response, search, accept_response
from context_batch import export
from context_rules import match_trailing_newlines, protected, validate_translation


class BinaryTests(unittest.TestCase):
    def test_custom_number_codec_and_truncation(self):
        self.assertEqual(Cursor(bytes.fromhex('cc1100079311')).number(), 0x1100079311)
        self.assertEqual(Cursor(bytes.fromhex('ce1234567890abcd')).number(), 0x1234567890abcd)
        self.assertEqual(Cursor(bytes.fromhex('c2030405')).number(signed=True), -0x030405)
        with self.assertRaises(ValueError):
            Cursor(b'\xcf\x01').number()

    def test_reference_preserves_nonascending_storage_order(self):
        name = b'str.cnv.test.sample'
        def ref(n):
            return STRING_FIELD + b'\x02\xcc\x11' + n.to_bytes(4, 'big') + b'\x01\x06' + bytes([len(name)]) + name
        rows = list(string_references(ref(496401) + ref(496296)))
        self.assertEqual([r['k1'] for r in rows], [496401, 496296])
        self.assertEqual([r['k2'] for r in rows], [17, 17])
        self.assertTrue(all('next' not in r and 'speaker' not in r for r in rows))

    def test_truncated_reference_is_recorded_not_invented(self):
        errors = []
        self.assertEqual(list(string_references(STRING_FIELD + b'\x02\xcf\x01', errors)), [])
        self.assertEqual(len(errors), 1)

    def test_stb_shared_offsets_and_unicode(self):
        text = 'ŞİŞ Ğğ'.encode()
        header = b'\x01\0\0' + struct.pack('<I', 2)
        row = struct.pack('<IIBBfIII', 1, 17, 65, 1, 1., len(text), 59, len(text))
        rows = list(stb_records(header + row + row + text))
        self.assertEqual([r[-1] for r in rows], ['ŞİŞ Ğğ', 'ŞİŞ Ğğ'])
        with self.assertRaises(ValueError):
            list(stb_records(header + row))


class RuleTests(unittest.TestCase):
    def test_nested_variables_tokens_and_translatable_labels(self):
        s = '[Flirt] <<1[<<2>>/x]>> %1$s <font color="red">{0}</font>\n'
        info = protected(s)
        self.assertEqual(info['variables'], ['<<1[<<2>>/x]>>'])
        self.assertNotIn('[Flirt]', json.dumps(info))
        self.assertFalse(validate_translation(s, s.replace('[Flirt]', '[Flört]')))
        self.assertIn('variables_changed', validate_translation('<<1>> <<1>>', '<<1>>'))
        self.assertIn('printf_changed', validate_translation('%d', '%s'))
        self.assertIn('markup_changed', validate_translation('<br>', ''))
        self.assertIn('markup_order_changed', validate_translation('<b><i>x</i></b>', '<i><b>x</b></i>'))

    def test_dynamic_suffix_requires_review(self):
        self.assertIn('dynamic_turkish_suffix_requires_review', validate_translation('Go to <<1>>', "<<1>>'a git"))


class TrailingNewlineTests(unittest.TestCase):
    """The model drops the line's last newline; the game needs it.

    Measured 10 November: 1,574 translations were refused for changing the
    newline count and 999 of them had newlines only at the very end of the
    source -- correct Turkish thrown away over a character that carries no
    meaning.
    """

    def test_a_dropped_trailing_newline_is_restored(self):
        self.assertEqual(match_trailing_newlines('Hello.\n', 'Merhaba.'), 'Merhaba.\n')

    def test_every_trailing_newline_is_restored(self):
        self.assertEqual(match_trailing_newlines('a\n\n', 'b'), 'b\n\n')

    def test_a_newline_the_source_does_not_have_is_removed(self):
        self.assertEqual(match_trailing_newlines('a', 'b\n'), 'b')

    def test_newlines_inside_the_text_are_left_alone(self):
        """A moved paragraph break is structure a reader sees, so it stays
        the model's business and stays refusable."""
        self.assertEqual(match_trailing_newlines('a\nb\n', 'c\n\nd'), 'c\n\nd\n')

    def test_a_non_string_translation_is_handed_back_untouched(self):
        self.assertIsNone(match_trailing_newlines('a\n', None))

    def test_the_restored_line_now_validates(self):
        source = 'They never had your back.\n'
        self.assertIn('newlines_changed',
                      validate_translation(source, 'Arkanda hic durmadilar.'))
        self.assertFalse(validate_translation(
            source, match_trailing_newlines(source, 'Arkanda hic durmadilar.')))

    def test_a_moved_paragraph_break_is_still_refused(self):
        source = 'One.\n\nTwo.\n'
        fixed = match_trailing_newlines(source, 'Bir. Iki.')
        self.assertIn('newlines_changed', validate_translation(source, fixed))

class PacketTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA.read_text(encoding='utf-8'))
        self.db.execute("INSERT INTO sources VALUES(1,'test.tor','archivehash','english')")
        self.db.execute("INSERT INTO assets VALUES(1,1,1,2,512,30,50,'assetsha','/resources/en-us/str/cnv/test.stb','fixture')")
        digest = text_hash('Charge <<1>>')
        self.db.execute('INSERT INTO texts VALUES(?,?,?)', (digest, 'Charge <<1>>', json.dumps(protected('Charge <<1>>'))))
        for oid in (1, 2):
            self.db.execute('INSERT INTO occurrences VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                            (oid, f'uid{oid}', 1, oid, oid, 17, 65, 1, digest, 59, 12))
        self.db.execute("INSERT INTO entities VALUES(1,1,0,'e000000000000001','cnv.test','cnv','payloadsha','archive_payload')")
        self.db.execute("INSERT INTO string_refs VALUES(1,1,100,0,1,17,'str.cnv.test',1,'resolved','cf40','binary_reference')")
        self.db.execute('INSERT INTO ref_occurrences VALUES(1,1)')
        self.db.execute("INSERT INTO entities VALUES(2,1,1,'e000000000000002','npc.test.alice','npc','npcsha','object_payload')")
        self.db.execute("INSERT INTO actor_candidates VALUES(1,200,'e000000000000002')")
        self.db.execute("INSERT INTO text_search(text_search) VALUES('rebuild')")
        self.db.commit()

    def annotation(self, value='Alice', confidence='reviewed', field='speaker'):
        return dict(uid='uid1', source_text_sha256=text_hash('Charge <<1>>'), field=field,
                    value=value, confidence=confidence, evidence='Reviewed fixture evidence')

    def test_identical_source_occurrences_remain_distinct(self):
        a, b = packet(self.db, 1), packet(self.db, 2)
        self.assertEqual(a['target']['source_text_sha256'], b['target']['source_text_sha256'])
        self.assertNotEqual(a['target']['uid'], b['target']['uid'])
        self.assertNotEqual(a['context_sha256'], b['context_sha256'])

    def test_npc_candidate_never_becomes_verified_speaker(self):
        a = packet(self.db, 1)
        self.assertNotIn('candidate_observations', a)
        self.assertIn('speaker', a['unknown'])
        self.assertEqual(a['readiness'], 'needs_context_review')
        b = packet(self.db, 1, include_candidates=True)
        self.assertEqual(b['candidate_observations']['npc_references_near_text'][0]['fqn'], 'npc.test.alice')
        self.assertNotIn('speaker', b['verified']['reviewed_facts'])

    def test_stale_annotation_rolls_back_whole_import(self):
        stale = self.annotation('Bob')
        stale['source_text_sha256'] = 'oldhash'
        with self.assertRaises(ValueError):
            import_facts(self.db, [self.annotation(), stale])
        self.assertEqual(self.db.execute('SELECT count(*) FROM facts').fetchone()[0], 0)

    def test_conflicting_reviewed_facts_are_not_silently_selected(self):
        import_facts(self.db, [self.annotation('Alice'), self.annotation('Bob')])
        p = packet(self.db, 1)
        self.assertIn('speaker', p['unknown'])
        self.assertEqual(len(p['conflicts']), 1)

    def test_candidate_upgrade_and_reviewed_graph_enrichment(self):
        import_facts(self.db, [self.annotation(confidence='candidate')])
        self.assertIn('speaker', packet(self.db, 1)['unknown'])
        import_facts(self.db, [self.annotation(), self.annotation(['uid2'], field='next_lines')])
        facts = packet(self.db, 1)['verified']['reviewed_facts']
        self.assertEqual(facts['speaker']['value'], 'Alice')
        self.assertEqual(facts['next_lines']['resolved_lines'][0]['source_text'], 'Charge <<1>>')

    def test_response_binds_exact_packet_and_protected_tokens(self):
        p = packet(self.db, 1)
        response = dict(uid='uid1', source_text_sha256=p['target']['source_text_sha256'],
                        context_sha256=p['context_sha256'], translation='Hücum: <<1>>', uncertainties=[])
        self.assertTrue(validate_response(p, response)['valid'])
        response['uid'] = 'uid2'
        self.assertFalse(validate_response(p, response)['valid'])
        response['uid'] = 'uid1'
        bad = copy.deepcopy(p)
        bad['target']['source_text'] = 'tampered'
        self.assertIn('packet_fingerprint_mismatch', validate_response(bad, response)['errors'])

    def test_literal_search_and_budget(self):
        self.assertEqual(len(search(self.db, 'Charge')), 2)
        # The policy block is repeated verbatim in every packet, so its own size
        # is the floor: no amount of trimming can go below it. Deriving the
        # budget from it keeps this test honest when a rule is added or removed
        # instead of silently pinning a number that the policy has outgrown.
        from context_build import ROOT
        floor = len(json.dumps(json.loads((ROOT / 'context/translation_policy.json')
                                          .read_text(encoding='utf-8')), ensure_ascii=False, indent=2))
        budget = floor + 4000
        p = packet(self.db, 1, max_chars=budget)
        self.assertLessEqual(len(json.dumps(p, ensure_ascii=False, indent=2)), budget)
        with self.assertRaises(ValueError):
            packet(self.db, 1, max_chars=floor)

    def test_accept_rejects_context_changed_after_request(self):
        p = packet(self.db, 1)
        response = dict(uid='uid1', source_text_sha256=p['target']['source_text_sha256'],
                        context_sha256=p['context_sha256'], translation='Hücum: <<1>>', uncertainties=[])
        # a temporary archive: the test must not write into the project's own
        # provenance store
        archive = Path(tempfile.mkdtemp())
        accepted = accept_response(self.db, p, response, archive=archive)
        self.assertEqual(accepted['status'], 'draft_context_review')
        import_facts(self.db, [self.annotation()])
        with self.assertRaisesRegex(ValueError, 'changed since packet'):
            accept_response(self.db, p, response, archive=archive)
        self.assertEqual(self.db.execute('SELECT count(*) FROM translations').fetchone()[0], 1)

    def test_batch_keeps_occurrences_separate_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / 'pilot'
            result = export(self.db, output, limit=2, namespace='all',mode='review')
            self.assertEqual(result['exported'], 2)
            self.assertEqual(result['api_calls'], 0)
            manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual({r['uid'] for r in manifest['packets']}, {'uid1', 'uid2'})
            with self.assertRaisesRegex(ValueError, 'exists'):
                export(self.db, output, limit=2, namespace='all',mode='review')

    def test_production_batch_holds_dialogue_without_a_verified_graph(self):
        with tempfile.TemporaryDirectory() as root:
            output=Path(root)/'production'
            result=export(self.db,output,limit=2,namespace='all')
            self.assertEqual(result['exported'],0)
            self.assertEqual(result['held_for_review'],2)
            manifest=json.loads((output/'manifest.json').read_text(encoding='utf-8'))
            self.assertFalse(manifest['packets'])
            self.assertEqual({r['uid'] for r in manifest['review_queue']},{'uid1','uid2'})


if __name__ == '__main__':
    unittest.main(verbosity=2)
