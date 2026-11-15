"""Cross-check the player's new test against binary sources and context packets."""
import hashlib
import json
import unittest

from context_query import validate_response
from derrin_trial import DIALOGUE, QUEST, SOURCE, OUTPUT, MANIFEST, ROOT
from myp import Myp
from signature_audit import inspect_archive, read_payload, sha256_file
from signature_preserving_patch import parse_stb


class DerrinTrialTests(unittest.TestCase):
    def test_packets_match_original_and_packed_translations(self):
        packets = json.loads((ROOT / 'context/derrin_context_packets.json').read_text(encoding='utf-8'))
        original, candidate = Myp(str(SOURCE)), Myp(str(OUTPUT))
        try:
            tables = {}
            for key in (DIALOGUE, QUEST):
                old = next(e for e in original.entries if (e['sh'], e['ph']) == key)
                new = next(e for e in candidate.entries if (e['sh'], e['ph']) == key)
                tables[key] = ({identity: text for _, identity, text in parse_stb(read_payload(original, old))},
                               {identity: text for _, identity, text in parse_stb(read_payload(candidate, new))})
            self.assertEqual(len(packets), 93)
            seen = set()
            for packet in packets:
                p, response = packet['context'], packet['response']
                with self.subTest(uid=p['target']['uid']):
                    self.assertTrue(validate_response(p, response)['valid'])
                    self.assertNotIn(p['target']['uid'], seen)
                    seen.add(p['target']['uid'])
                    key = int(p['source']['sh'], 16), int(p['source']['ph'], 16)
                    t = p['target']
                    identity = t['k1'], t['k2'], ord(t['variant']), t['flag']
                    old, new = tables[key]
                    self.assertEqual(old[identity].decode('utf-8'), t['source_text'])
                    self.assertEqual(hashlib.sha256(old[identity]).hexdigest(), t['source_text_sha256'])
                    self.assertEqual(new[identity].decode('utf-8'), response['translation'])
            # A blank spoken variant must stay blank when only its wheel option exists.
            old, new = tables[DIALOGUE]
            blank = [identity for identity, text in old.items() if identity[0] == 482956 and identity[2] == ord('A')]
            self.assertTrue(blank)
            for identity in blank:
                self.assertEqual(old[identity], b'')
                self.assertEqual(new[identity], b'')
        finally:
            original.f.close()
            candidate.f.close()

    def test_larger_archive_and_visible_checkpoint(self):
        saved = json.loads(MANIFEST.read_text(encoding='utf-8'))
        checked = inspect_archive(OUTPUT, full=True)
        self.assertEqual(sha256_file(OUTPUT), saved['sha256'])
        self.assertTrue(checked['rsa_valid'])
        self.assertEqual(checked['payloads_sha256_checked'], 5981)
        for changed in saved['changes']:
            self.assertGreater(changed['new_csize'], changed['old_csize'])
        candidate = Myp(str(OUTPUT))
        try:
            entry = next(e for e in candidate.entries if (e['sh'], e['ph']) == QUEST)
            records = {identity: text.decode('utf-8') for _, identity, text in parse_stb(read_payload(candidate, entry))}
            self.assertEqual(records[(88, 101994, 65, 5)], 'Et Yağmacılarının Saldırısı')
            self.assertEqual(records[(469, 101994, 65, 1)], 'Derrin Weller ile konuş')
        finally:
            candidate.f.close()


if __name__ == '__main__':
    unittest.main()
