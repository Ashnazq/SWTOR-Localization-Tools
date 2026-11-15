"""Read-only verification of this SWTOR build's ft.sig and archive payloads.

The client recovers an eight-byte table digest with raw RSA, then compares it
with lookup3. This is not a signer. No private key or client changes are used.
Addresses below refer to the locally analysed swtor.exe, not future releases.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import struct

import pefile
import zstandard as zstd

from ftsig import build_buffer, hashlittle2
from myp import Myp, ZSTD_MAGIC

GAME = Path(__file__).resolve().parents[2]
DEFAULT_EXE = GAME / "swtor/retailclient/swtor.exe"
FT_KEY = hashlittle2(b"ft.sig")
PUBLIC_KEY_RVA = 0x1AB8010


def sha256_file(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def public_key(exe=DEFAULT_EXE):
    """Read the public key used by FUN_1409b54f0; never execute the EXE."""
    pe = pefile.PE(str(exe), fast_load=True)
    try:
        data = pe.get_data(PUBLIC_KEY_RVA, 0xD2)
    finally:
        pe.close()
    if len(data) != 0xD2 or data[:5] != b"\x91\0\0\0\x01":
        raise ValueError("Unsupported client public-key layout; reanalyse this build")
    pos, numbers = 5, []
    for _ in range(2):
        size = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if not size or size > len(data) - pos:
            raise ValueError("Invalid public-key component")
        numbers.append(int.from_bytes(data[pos:pos + size], "big"))
        pos += size
    modulus, exponent = numbers
    if modulus.bit_length() != 1537 or exponent != 65537:
        raise ValueError("Unsupported RSA parameters")
    return modulus, exponent


def recover_signed_digest(signature, key):
    """Reproduce FUN_1409b5230/53c0 and check the observed FF padding too."""
    modulus, exponent = key
    pos, recovered = 0, bytearray()
    while pos < len(signature):
        if pos + 2 > len(signature):
            raise ValueError("Truncated ft.sig length")
        size = int.from_bytes(signature[pos:pos + 2], "big")
        pos += 2
        if not size or size > len(signature) - pos:
            raise ValueError("Truncated ft.sig RSA block")
        value = int.from_bytes(signature[pos:pos + size], "big")
        pos += size
        if value >= modulus:
            raise ValueError("RSA block exceeds modulus")
        value = pow(value, exponent, modulus)
        decoded = value.to_bytes((value.bit_length() + 7) // 8, "big")
        if len(decoded) != 24 or decoded[:8] != b"\xff" * 8 or decoded[16:] != b"\xff" * 8:
            raise ValueError("Unrecognised ft.sig padding or invalid signature")
        recovered.extend(decoded[8:16])
    if len(recovered) != 8:
        raise ValueError("ft.sig must recover exactly eight bytes")
    return bytes(recovered)


def signed_projection(archive):
    ft = [e for e in archive.entries if (e["sh"], e["ph"]) == FT_KEY]
    if len(ft) != 1:
        raise ValueError("Expected exactly one ft.sig")
    # The client removes the first entry matching either half. Refuse an
    # ambiguous half-hash match instead of silently modelling it incorrectly.
    if any(e is not ft[0] and (e["sh"] == FT_KEY[0] or e["ph"] == FT_KEY[1])
           for e in archive.entries):
        raise ValueError("Ambiguous ft.sig half-hash match")
    entries = [(e["sh"], e["ph"], e["comp"], e["csize"], e["hsize"], e["crc"])
               for e in archive.entries if e is not ft[0]]
    return build_buffer(sorted(entries, key=lambda e: (e[0], e[1]))), ft[0]


def read_payload(archive, entry):
    """Consume the complete compressed input, including any skippable frames."""
    archive.f.seek(entry["off"] + entry["hsize"])
    packed = archive.f.read(entry["csize"])
    if len(packed) != entry["csize"]:
        raise ValueError("Truncated archive payload")
    if entry["comp"] == 0:
        body = packed
    elif entry["comp"] == 1 and packed.startswith(ZSTD_MAGIC):
        with zstd.ZstdDecompressor().stream_reader(io.BytesIO(packed)) as reader:
            body = reader.read(entry["usize"] + 1)
    else:
        raise ValueError("Unsupported compression in this build")
    if len(body) != entry["usize"]:
        raise ValueError("Uncompressed size mismatch")
    return body


def inspect_archive(path, exe=DEFAULT_EXE, full=False):
    archive = Myp(str(path))
    try:
        projection, ft = signed_projection(archive)
        pc, pb = hashlittle2(projection)
        calculated = struct.pack("<Q", (pc << 32) | pb)
        stored = recover_signed_digest(read_payload(archive, ft), public_key(exe))
        if calculated != stored:
            raise ValueError(f"Signed table digest mismatch: {calculated.hex()} != {stored.hex()}")
        checked, mismatches = 0, []
        if full:
            for entry in archive.entries:
                if entry["off"] < 0 or entry["hsize"] != 36:
                    raise ValueError("Unsupported block metadata")
                body = read_payload(archive, entry)
                archive.f.seek(entry["off"])
                metadata = archive.f.read(entry["hsize"])
                if metadata[:4] != b"\x02\0\x20\0":
                    raise ValueError("Unsupported metadata tag")
                if metadata[4:] != hashlib.sha256(body).digest():
                    # The known original already contains 99 stale values.
                    # Report them; callers compare against the original baseline.
                    mismatches.append(f"{entry['sh']:08x}:{entry['ph']:08x}")
                checked += 1
        return {
            "path": str(Path(path).resolve()),
            "sha256": sha256_file(path),
            "size": Path(path).stat().st_size,
            "entries": len(archive.entries),
            "signed_bytes": len(projection),
            "signed_projection_sha256": hashlib.sha256(projection).hexdigest(),
            "table_digest": f"{(pc << 32) | pb:016x}",
            "ft_sig_sha256": hashlib.sha256(read_payload(archive, ft)).hexdigest(),
            "rsa_valid": True,
            "payloads_sha256_checked": checked,
            "metadata_sha256_mismatches": sorted(mismatches) if full else None,
        }
    finally:
        archive.f.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--exe", type=Path, default=DEFAULT_EXE)
    parser.add_argument("--full", action="store_true", help="Also check every payload's size and SHA-256")
    parser.add_argument("--compare", type=Path, help="Require identical signed bytes and ft.sig")
    args = parser.parse_args()
    result = inspect_archive(args.archive, args.exe, args.full)
    if args.compare:
        other = inspect_archive(args.compare, args.exe, args.full)
        for field in ("signed_projection_sha256", "ft_sig_sha256", "table_digest", "metadata_sha256_mismatches"):
            if result[field] != other[field]:
                raise ValueError(f"Archive comparison failed: {field}")
        result["signed_data_identical_to_reference"] = True
    print(json.dumps(result, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
