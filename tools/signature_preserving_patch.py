"""Build/apply/restore the Turkish pilot while preserving the signed table.

Default: build a verified candidate under TurkceYama/out. --apply installs it
only over the known original; --restore restores only a recognised candidate.
"""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile

import zstandard as zstd

from myp import Myp
from signature_audit import GAME, inspect_archive, read_payload, sha256_file, signed_projection

ROOT = GAME / "TurkceYama"
ARCHIVE = GAME / "Assets/swtor_en-us_global_1.tor"
BACKUP = ROOT / "backup/swtor_en-us_global_1.tor.orig"
SOURCE_SHA256 = "e317153b93b4c6bfcdcf2c595a4690e2a687bffee90b982fda533a99b8474173"
TRANSLATIONS = ROOT / "pilot_tr.json"
CANDIDATE = ROOT / "out/imza_korumali_deneme.tor"
MANIFEST = ROOT / "out/imza_korumali_deneme.json"
TARGET = (0xF6BA8263, 0x67E36C69)
TOKEN = re.compile(r"<<[^<>]*>>")
#: A plural-choice variable: "<<1[%d seconds/%d second/%d seconds]>>". The
#: client substitutes one of the slash-separated options, picked by the value
#: of variable 1. The options are words, and translating them is allowed.
PLURAL_CHOICE = re.compile(r"^<<(\d+)(\s*)\[(.*)\]>>$", re.S)
#: A number or string the client writes into an option ("%d", "$d", "%s").
#: Exactly one conversion letter, so "$dh" is "$d" followed by a literal "h".
OPTION_FIELD = re.compile(r"[%$](?:[1-9][0-9]*\$)?[-+#0]*[0-9]*(?:\.[0-9]+)?[A-Za-z]")


def token_signature(token):
    """What of a token a translation must keep.

    For every token but one kind, that is all of it. A plural-choice token's
    option text is language, so only its shape counts: the variable number,
    the spacing before "[", how many options there are, and which fields the
    client fills in each one, in order. "<<1[%d seconds/%d second/%d seconds]>>"
    and "<<1[%d saniye/%d saniye/%d saniye]>>" are the same; changing the
    variable, dropping an option or losing a "%d" is not.
    """
    match = PLURAL_CHOICE.match(token)
    if match is None:
        return token
    number, spacing, options = match.groups()
    shape = "/".join("".join(OPTION_FIELD.findall(option)) for option in options.split("/"))
    return f"<<{number}{spacing}[{shape}]>>"


def placeholders(text):
    """The tokens of a text, compared order-free, as ``build_stb`` checks them."""
    return sorted(token_signature(token) for token in TOKEN.findall(text))


def parse_stb(body):
    if len(body) < 7 or body[:3] != b"\x01\0\0":
        raise ValueError("Unsupported STB header")
    count = struct.unpack_from("<I", body, 3)[0]
    end = 7 + count * 26
    if end > len(body):
        raise ValueError("Truncated STB table")
    records = []
    for index in range(count):
        raw = body[7 + index * 26:7 + (index + 1) * 26]
        k1, k2, variant, flag, _, length, offset, repeated = struct.unpack("<IIBBfIII", raw)
        if length != repeated or offset < end or offset + length > len(body):
            raise ValueError("Invalid STB string bounds")
        text = body[offset:offset + length]
        text.decode("utf-8")
        records.append((raw[:14], (k1, k2, variant, flag), text))
    return records


def build_stb(records, translations):
    """Keep record headers byte-identical; allow identical texts to share offsets.

    The client at 0x140a9b3b0 checks offset+length, without a contiguity rule.
    """
    table, data, offsets = bytearray(), bytearray(), {}
    base, changes = 7 + len(records) * 26, []
    unused = set(translations)
    for header, key, source in records:
        text = source
        if key in translations:
            row = translations[key]
            if row["source"] != source.decode("utf-8"):
                raise ValueError(f"Translation source changed: {key}")
            if placeholders(row["source"]) != placeholders(row["target"]):
                raise ValueError(f"Translation placeholders changed: {key}")
            text = row["target"].encode("utf-8")
            unused.remove(key)
            if text != source:
                changes.append(row)
        if text not in offsets:
            offsets[text] = base + len(data)
            data.extend(text)
        table.extend(header + struct.pack("<III", len(text), offsets[text], len(text)))
    if unused:
        raise ValueError(f"Unknown translation keys: {unused}")
    return b"\x01\0\0" + struct.pack("<I", len(records)) + table + data, changes


def pack_to_budget(body, budget):
    """Use an exact input size; arbitrary zero padding is NOT a valid Zstd tail."""
    best = None
    for level in (19, 22, 18, 15, 12):
        frame = zstd.ZstdCompressor(level=level).compress(body)
        if best is None or len(frame) < len(best):
            best = frame
        gap = budget - len(frame)
        if gap == 0:
            return frame, {"level": level, "frame_size": len(frame), "padding_size": 0}
        if gap >= 8:
            padding = struct.pack("<II", 0x184D2A50, gap - 8) + bytes(gap - 8)
            return frame + padding, {"level": level, "frame_size": len(frame), "padding_size": gap}
    # Binary STB records and UTF-8 prose have different entropy distributions.
    # Give them separate Zstd blocks in one standard frame, retaining content
    # size and all decompressed bytes. This is not a custom dictionary/codec.
    if len(body) >= 7 and body[:3] == b'\x01\0\0':
        split = 7 + 26 * struct.unpack_from('<I', body, 3)[0]
        if 7 < split < len(body):
            for level in (19, 22, 15):
                compressor = zstd.ZstdCompressor(level=level).compressobj(size=len(body))
                frame = (compressor.compress(body[:split]) + compressor.flush(zstd.COMPRESSOBJ_FLUSH_BLOCK)
                         + compressor.compress(body[split:]) + compressor.flush())
                if len(frame) < len(best):
                    best = frame
                gap = budget - len(frame)
                if gap == 0 or gap >= 8:
                    padding = struct.pack('<II', 0x184D2A50, gap - 8) + bytes(gap - 8) if gap else b''
                    return frame + padding, dict(level=level, frame_size=len(frame), padding_size=gap,
                                                 block_split=split)
    raise ValueError(f"Fixed signed compression budget not met: minimum {len(best)}, budget {budget}. "
                     "No archive was installed. Review translation length/storage first.")


def table_position(archive, key):
    offset = archive.table_off
    while offset:
        archive.f.seek(offset)
        count, next_offset = struct.unpack("<iq", archive.f.read(12))
        for index in range(count):
            position = offset + 12 + index * 34
            archive.f.seek(position)
            row = struct.unpack("<qiiiIIIh", archive.f.read(34))
            if row[0] and row[4:6] == key:
                return position
        offset = next_offset
    raise ValueError("Target file-table row not found")


def check_source():
    if sha256_file(BACKUP) != SOURCE_SHA256:
        raise ValueError("Backup differs from the analysed original; refusing this build")


def verify_candidate(path=CANDIDATE):
    check_source()
    result = inspect_archive(path, full=True)
    reference = inspect_archive(BACKUP, full=True)
    for field in ("size", "entries", "signed_projection_sha256", "ft_sig_sha256", "table_digest",
                  "metadata_sha256_mismatches"):
        if result[field] != reference[field]:
            raise ValueError(f"Candidate differs in protected data: {field}")
    original, patched = Myp(str(BACKUP)), Myp(str(path))
    try:
        # Compare the exact signature input too, independently of its SHA-256.
        if signed_projection(original)[0] != signed_projection(patched)[0]:
            raise ValueError("Signed byte streams are different")
        target = next(e for e in original.entries if (e["sh"], e["ph"]) == TARGET)
        pos = table_position(original, TARGET)
        a, b = BACKUP.read_bytes(), Path(path).read_bytes()
        ranges = sorted([(target["off"], target["off"] + target["hsize"] + target["csize"]),
                         (pos + 16, pos + 20)])
        cursor = 0
        for start, end in ranges:
            if a[cursor:start] != b[cursor:start]:
                raise ValueError("Unexpected change outside target block and usize")
            cursor = end
        if a[cursor:] != b[cursor:]:
            raise ValueError("Unexpected archive tail change")
        rows = json.loads(TRANSLATIONS.read_text(encoding="utf-8"))
        translations = {tuple(row["key"]): row for row in rows}
        expected, changes = build_stb(parse_stb(read_payload(original, target)), translations)
        target_after = next(e for e in patched.entries if (e["sh"], e["ph"]) == TARGET)
        if read_payload(patched, target_after) != expected:
            raise ValueError("Candidate does not contain the expected Turkish payload")
        # Confirm every record, including untranslated strings and raw header bits.
        parsed = parse_stb(expected)
        for old, new in zip(parse_stb(read_payload(original, target)), parsed):
            if old[:2] != new[:2]:
                raise ValueError("STB identity/header changed")
            wanted = translations.get(old[1], {}).get("target", old[2].decode("utf-8"))
            if new[2].decode("utf-8") != wanted:
                raise ValueError("STB text round-trip mismatch")
        result.update({"signed_bytes_identical": True, "only_target_block_and_usize_changed": True,
                       "translated_strings": len(changes), "stb_records": len(parsed),
                       "source_sha256": SOURCE_SHA256, "old_usize": target["usize"],
                       "new_usize": len(expected), "preserved_csize": target["csize"],
                       "font_missing_glyphs": "ĞğİŞş", "in_game_verified": False})
        return result
    finally:
        original.f.close()
        patched.f.close()


def build():
    check_source()
    source_audit = inspect_archive(BACKUP, full=True)
    rows = json.loads(TRANSLATIONS.read_text(encoding="utf-8"))
    translations = {tuple(row["key"]): row for row in rows}
    if len(translations) != len(rows):
        raise ValueError("Duplicate translation keys")
    archive = Myp(str(BACKUP))
    try:
        entry = next(e for e in archive.entries if (e["sh"], e["ph"]) == TARGET)
        if entry["comp"] != 1 or entry["hsize"] != 36:
            raise ValueError("Unexpected target entry layout")
        body, changes = build_stb(parse_stb(read_payload(archive, entry)), translations)
        packed, compression = pack_to_budget(body, entry["csize"])
        position = table_position(archive, TARGET)
        CANDIDATE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=CANDIDATE.parent, suffix=".tor", delete=False) as tmp:
            temporary = Path(tmp.name)
        try:
            shutil.copyfile(BACKUP, temporary)
            with temporary.open("r+b") as stream:
                stream.seek(entry["off"])
                stream.write(b"\x02\0\x20\0" + hashlib.sha256(body).digest() + packed)
                stream.seek(position + 16)
                stream.write(struct.pack("<i", len(body)))
            result = verify_candidate(temporary)
            os.replace(temporary, CANDIDATE)
        finally:
            temporary.unlink(missing_ok=True)
    finally:
        archive.f.close()
    result.update({"path": str(CANDIDATE), "compression": compression,
                   "client_sha256": sha256_file(GAME / "swtor/retailclient/swtor.exe"),
                   "source_audit": source_audit})
    MANIFEST.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def require_game_closed():
    if os.name != "nt":
        raise ValueError("Installation is supported on Windows only")
    # A read-only Toolhelp snapshot works without tasklist's WMI permissions.
    class ProcessEntry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD),
                    ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t),
                    ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG),
                    ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 260)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.Process32FirstW.restype = wintypes.BOOL
    kernel.Process32NextW.argtypes = kernel.Process32FirstW.argtypes
    kernel.Process32NextW.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        valid = kernel.Process32FirstW(handle, ctypes.byref(entry))
        if not valid:
            raise ctypes.WinError(ctypes.get_last_error())
        while valid:
            if entry.name.lower() in ("swtor.exe", "launcher.exe"):
                raise ValueError(f"Close {entry.name} before replacing the archive")
            valid = kernel.Process32NextW(handle, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def atomic_install(source, expected_current, expected_result, destination=None):
    destination = ARCHIVE if destination is None else Path(destination)
    require_game_closed()
    if sha256_file(destination) != expected_current:
        raise ValueError("Live archive changed or the game updated; no files replaced")
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".turkce.tmp", delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        shutil.copyfile(source, temporary)
        if sha256_file(temporary) != expected_result:
            raise ValueError("Staged archive hash mismatch")
        require_game_closed()
        if sha256_file(destination) != expected_current:
            raise ValueError("Live archive changed during staging")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    if sha256_file(destination) != expected_result:
        raise ValueError("Installed archive hash mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true")
    action.add_argument("--restore", action="store_true")
    action.add_argument("--check", action="store_true")
    args = parser.parse_args()
    check_source()
    if args.restore:
        live = sha256_file(ARCHIVE)
        if live == SOURCE_SHA256:
            result = {"status": "already_original", "sha256": live}
        else:
            saved = json.loads(MANIFEST.read_text(encoding="utf-8"))
            if saved.get("source_sha256") != SOURCE_SHA256:
                raise ValueError("Manifest source mismatch")
            atomic_install(BACKUP, saved["sha256"], SOURCE_SHA256)
            result = {"status": "restored", "sha256": sha256_file(ARCHIVE)}
    elif args.check:
        result = inspect_archive(ARCHIVE, full=True)
        if result["sha256"] != SOURCE_SHA256:
            result = verify_candidate(ARCHIVE)
        result["status"] = "original" if result["sha256"] == SOURCE_SHA256 else "pilot_installed"
    else:
        result = build()
        if args.apply:
            if sha256_file(ARCHIVE) != result["sha256"]:
                atomic_install(CANDIDATE, SOURCE_SHA256, result["sha256"])
            result["status"] = "pilot_installed"
        else:
            result["status"] = "candidate_built"
    summary = dict(result)
    if summary.get("metadata_sha256_mismatches") is not None:
        summary["metadata_sha256_mismatch_count"] = len(summary.pop("metadata_sha256_mismatches"))
    summary.pop("source_audit", None)
    print(json.dumps(summary, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, StopIteration, zstd.ZstdError) as error:
        raise SystemExit(f"ERROR: {error}") from error
