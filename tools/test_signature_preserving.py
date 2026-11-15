"""Offline regression checks. No test writes to the live game archive."""
import copy
import io
import json
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch

import zstandard as zstd

from ftsig import hashlittle2
from myp import Myp
import signature_preserving_patch as pilot
from signature_audit import inspect_archive, public_key, recover_signed_digest, read_payload, signed_projection


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "archive.tor"

    def test_rsa_verifies_original_and_turkish_candidate(self):
        original = inspect_archive(pilot.BACKUP, full=True)
        candidate = pilot.verify_candidate()
        self.assertEqual(original["table_digest"], "261984ab5410277f")
        self.assertEqual(original["metadata_sha256_mismatches"], candidate["metadata_sha256_mismatches"])
        self.assertEqual(len(original["metadata_sha256_mismatches"]), 99)
        self.assertEqual(candidate["translated_strings"], 110)
        self.assertEqual(candidate["preserved_csize"], 1772)
        self.assertEqual(candidate["payloads_sha256_checked"], 5977)
        self.assertTrue(candidate["rsa_valid"])

    def test_each_protected_field_rejects_one_bit_change(self):
        archive = Myp(str(pilot.BACKUP))
        try:
            position = pilot.table_position(archive, pilot.TARGET)
        finally:
            archive.f.close()
        for name, offset in [("hsize", 8), ("csize", 12), ("sh", 20), ("ph", 24),
                             ("crc", 28), ("comp", 32)]:
            with self.subTest(field=name):
                shutil.copyfile(pilot.BACKUP, self.path)
                with self.path.open("r+b") as stream:
                    stream.seek(position + offset)
                    value = stream.read(1)
                    stream.seek(position + offset)
                    stream.write(bytes([value[0] ^ 1]))
                with self.assertRaisesRegex(ValueError, "Signed table digest mismatch"):
                    inspect_archive(self.path)

    def test_offset_and_usize_are_outside_signature_projection(self):
        archive = Myp(str(pilot.BACKUP))
        try:
            original = signed_projection(archive)[0]
            entries = copy.deepcopy(archive.entries)
            target = next(e for e in archive.entries if (e["sh"], e["ph"]) == pilot.TARGET)
            target["off"] += 512
            target["usize"] += 123
            self.assertEqual(original, signed_projection(archive)[0])
            archive.entries = entries
        finally:
            archive.f.close()

    def test_corrupted_rsa_signature_rejected(self):
        archive = Myp(str(pilot.BACKUP))
        try:
            _, ft = signed_projection(archive)
            signature = bytearray(read_payload(archive, ft))
        finally:
            archive.f.close()
        signature[-1] ^= 1
        with self.assertRaises(ValueError):
            recover_signed_digest(signature, public_key())
        for truncated in (b"", b"\0", b"\0\xc1\x01"):
            with self.subTest(signature=truncated):
                with self.assertRaises(ValueError):
                    recover_signed_digest(truncated, public_key())

    def test_new_metadata_corruption_detected_even_with_valid_table_signature(self):
        shutil.copyfile(pilot.CANDIDATE, self.path)
        archive = Myp(str(self.path))
        try:
            entry = next(e for e in archive.entries if (e["sh"], e["ph"]) == pilot.TARGET)
        finally:
            archive.f.close()
        with self.path.open("r+b") as stream:
            stream.seek(entry["off"] + 4)
            value = stream.read(1)
            stream.seek(entry["off"] + 4)
            stream.write(bytes([value[0] ^ 1]))
        self.assertTrue(inspect_archive(self.path)["rsa_valid"])
        with self.assertRaisesRegex(ValueError, "metadata_sha256_mismatches"):
            pilot.verify_candidate(self.path)

    def test_skippable_padding_consumes_entire_stream(self):
        body = "Türkçe metin: ĞğİıŞşÇçÖöÜü".encode("utf-8") * 50
        frame = zstd.ZstdCompressor(level=19).compress(body)
        packed, info = pilot.pack_to_budget(body, len(frame) + 23)
        self.assertEqual(len(packed), len(frame) + 23)
        self.assertEqual(info["padding_size"], 23)
        with zstd.ZstdDecompressor().stream_reader(io.BytesIO(packed)) as stream:
            self.assertEqual(stream.read(), body)
        with self.assertRaises(zstd.ZstdError):
            with zstd.ZstdDecompressor().stream_reader(io.BytesIO(frame + bytes(23))) as stream:
                stream.read()
        with self.assertRaisesRegex(ValueError, "compression budget"):
            pilot.pack_to_budget(body, 1)

    def test_placeholder_and_source_checks(self):
        key = (1, 2, 65, 0)
        header = struct.pack("<IIBBf", *key, 1.0)
        records = [(header, key, b"Level <<1>>")]
        for row in [{"source": "Level <<1>>", "target": "Seviye"},
                    {"source": "Level <<2>>", "target": "Seviye <<2>>"}]:
            with self.subTest(row=row):
                with self.assertRaises(ValueError):
                    pilot.build_stb(records, {key: row})
        blob, _ = pilot.build_stb(records, {key: {"source": "Level <<1>>", "target": "Seviye <<1>>"}})
        self.assertEqual(pilot.parse_stb(blob)[0][2], b"Seviye <<1>>")

    def test_plural_choice_options_may_be_translated(self):
        """The options of "<<1[...]>>" are words. Requiring them verbatim
        refused every table whose plural options were put into Turkish."""
        key = (1, 2, 65, 0)
        source = "For <<1[%d seconds/%d second/%d seconds]>>."
        records = [(struct.pack("<IIBBf", *key, 1.0), key, source.encode("utf-8"))]
        target = "<<1[%d saniye/%d saniye/%d saniye]>> boyunca."
        blob, _ = pilot.build_stb(records, {key: {"source": source, "target": target}})
        self.assertEqual(pilot.parse_stb(blob)[0][2].decode("utf-8"), target)

    def test_a_plural_choice_token_still_guards_its_shape(self):
        """Only the option words are free. A different variable, a lost or
        added option, a lost "%d", other spacing, or the token turned into a
        plain variable each change what the client parses, and are refused."""
        key = (1, 2, 65, 0)
        source = "For <<1[%d seconds/%d second/%d seconds]>>."
        records = [(struct.pack("<IIBBf", *key, 1.0), key, source.encode("utf-8"))]
        for target in ["<<2[%d saniye/%d saniye/%d saniye]>>.",
                       "<<1[%d saniye/%d saniye]>>.",
                       "<<1[%d saniye/%d saniye/%d saniye/%d saniye]>>.",
                       "<<1[saniye/%d saniye/%d saniye]>>.",
                       "<<1[%s saniye/%d saniye/%d saniye]>>.",
                       "<<1 [%d saniye/%d saniye/%d saniye]>>.",
                       "<<1>> saniye.",
                       "saniye."]:
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    pilot.build_stb(records, {key: {"source": source, "target": target}})

    def test_other_tokens_are_still_compared_whole(self):
        """The relaxation is for plural-choice options only: a named token's
        text is the client's to parse, and stays exact."""
        self.assertEqual(pilot.token_signature("<<Cp2:1>>"), "<<Cp2:1>>")
        self.assertEqual(pilot.token_signature("<<AG:3,1>>"), "<<AG:3,1>>")
        self.assertNotEqual(pilot.placeholders("<<Cp2:1>>"), pilot.placeholders("<<CA:1>>"))
        self.assertEqual(pilot.token_signature("<<1[/$dh /$dh ]>>"), "<<1[/$d/$d]>>")

    def test_unknown_live_version_not_overwritten_and_install_round_trip(self):
        self.path.write_bytes(b"unknown update")
        original = self.path.read_bytes()
        with patch.object(pilot, "ARCHIVE", self.path), patch.object(pilot, "require_game_closed"):
            with self.assertRaisesRegex(ValueError, "Live archive changed"):
                pilot.atomic_install(pilot.BACKUP, pilot.SOURCE_SHA256, pilot.SOURCE_SHA256)
            self.assertEqual(self.path.read_bytes(), original)
            shutil.copyfile(pilot.BACKUP, self.path)
            patched_hash = pilot.sha256_file(pilot.CANDIDATE)
            pilot.atomic_install(pilot.CANDIDATE, pilot.SOURCE_SHA256, patched_hash)
            self.assertEqual(pilot.sha256_file(self.path), patched_hash)
            pilot.atomic_install(pilot.BACKUP, patched_hash, pilot.SOURCE_SHA256)
            self.assertEqual(pilot.sha256_file(self.path), pilot.SOURCE_SHA256)

    def test_known_hash_vector_and_translation_keys(self):
        self.assertEqual(hashlittle2(b""), (0xDEADBEEF, 0xDEADBEEF))
        self.assertEqual(hashlittle2(b"ft.sig"), (0xCB34F836, 0x8478D2E1))
        rows = json.loads(pilot.TRANSLATIONS.read_text(encoding="utf-8"))
        self.assertEqual(len(rows), len({tuple(row["key"]) for row in rows}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
