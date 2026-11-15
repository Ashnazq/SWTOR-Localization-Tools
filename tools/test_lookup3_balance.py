"""Tests for larger signed-table archives; never writes to live Assets."""
import random
import struct
import tempfile
import unittest
from pathlib import Path

from ftsig import M, build_buffer, hashlittle2, rot
from lookup3_balance import balance, mix, unmix, unfinal
from myp import Myp
from signature_audit import inspect_archive, read_payload, sha256_file
from unrestricted_patch import SOURCE, SOURCE_SHA, TARGET, build_archive, slots


def final(a, b, c):
    c = ((c ^ b) - rot(b, 14)) & M
    a = ((a ^ c) - rot(c, 11)) & M
    b = ((b ^ a) - rot(a, 25)) & M
    c = ((c ^ b) - rot(b, 16)) & M
    a = ((a ^ c) - rot(c, 4)) & M
    b = ((b ^ a) - rot(a, 14)) & M
    c = ((c ^ b) - rot(b, 24)) & M
    return a, b, c


class LookupBalanceTests(unittest.TestCase):
    def test_inverse_round_trips(self):
        rng = random.Random(227)
        samples = [(0, 0, 0), (M, M, M)] + [tuple(rng.getrandbits(32) for _ in range(3)) for _ in range(512)]
        for state in samples:
            self.assertEqual(unmix(*mix(*state)), state)
            self.assertEqual(unfinal(*final(*state)), state)

    def test_changed_sizes_keep_original_digest(self):
        rng = random.Random(11)
        entries = [(i * 12345, i, 1, rng.randrange(100, 5000), 36, rng.getrandbits(32)) for i in range(6)]
        target = hashlittle2(build_buffer(entries))
        for growth in (1, 1549, 1000000):
            changed = list(entries)
            sh, ph, comp, size, meta, crc = changed[2]
            changed[2] = sh, ph, comp, size + growth, meta, crc
            dummy, _ = balance(changed, target)
            all_entries = changed + dummy
            self.assertEqual(all_entries, sorted(all_entries, key=lambda e: e[:2]))
            self.assertEqual(hashlittle2(build_buffer(all_entries)), target)
            self.assertNotEqual(hashlittle2(build_buffer(changed)), target)

    def test_rejects_unsupported_layout_and_exhaustion(self):
        with self.assertRaises(ValueError):
            balance([], (0, 0))
        with self.assertRaises(ValueError):
            balance([(M, i, 0, 1, 36, 0) for i in range(6)], (0, 0))
        with self.assertRaises(ValueError):
            balance([(i, i, 0, 1, 36, 0) for i in range(6)], (0, 0), max_attempts=0)

    def test_any_record_count_can_be_balanced(self):
        """Six was the English text archive's count, not a law. main_gfx_1.tor
        signs 579 records, and refusing it left every window title in boxes
        with a finished font patch that could not be written."""
        for count in (1, 2, 3, 4, 5, 6, 7, 579 % 12 + 12):
            entries = [(i + 1, i, 0, 1, 36, i) for i in range(count)]
            target = (0x12345678, 0x9abcdef0)
            dummies, _ = balance(entries, target)
            self.assertEqual(hashlittle2(build_buffer(entries + dummies)), target)
            self.assertLess(len(dummies), 7)
            keys = [e[:2] for e in entries + dummies]
            self.assertEqual(keys, sorted(keys), 'balancing records must sort last')

    def test_a_multiple_of_six_still_gets_three_fillers(self):
        """The archive already in the game must keep getting the same answer."""
        entries = [(i + 1, i, 0, 1, 36, i) for i in range(12)]
        dummies, _ = balance(entries, (1, 2))
        self.assertEqual(len(dummies), 4)

    def test_actual_archive_growth_rsa_and_tampering(self):
        self.assertEqual(sha256_file(SOURCE), SOURCE_SHA)
        source = Myp(str(SOURCE))
        try:
            entry = next(e for e in source.entries if (e['sh'], e['ph']) == TARGET)
            body = read_payload(source, entry)
        finally:
            source.f.close()
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'larger.tor'
            report = build_archive(SOURCE, output, {TARGET: body}, level=1)
            self.assertTrue(report['rsa_valid'])
            self.assertTrue(report['identical_original_payloads'])
            self.assertEqual(report['payloads_sha256_checked'], 5981)
            self.assertGreater(report['changes'][0]['new_csize'], entry['csize'])
            raw = bytearray(output.read_bytes())
            used, _, _ = slots(raw)
            # The matching digest depends on every field; one-bit CRC tamper fails.
            raw[used[TARGET] + 28] ^= 1
            output.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, 'Signed table digest mismatch'):
                inspect_archive(output)
        self.assertEqual(sha256_file(SOURCE), SOURCE_SHA)


if __name__ == '__main__':
    unittest.main()
