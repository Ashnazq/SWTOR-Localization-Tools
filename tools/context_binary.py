"""Narrow, bounded readers for context evidence, never a guessed dialogue order.

Format research: Kessel's pbuk.rs, gom_reader.rs, conversation_tree.rs, inspected
alongside this installation. Independent Python implementation; see provenance
in BAGLAM_MIMARISI.md. Unknown structures stay unknown and are counted.
"""
import hashlib
import re
import struct
import zstandard as zstd

STRING_FIELD = bytes.fromhex('cf400000115ce87488')
FQN = re.compile(rb'(?:str|cnv|npc|qst|itm|abl|plc|cdx|ach|tal|schem|mpn|stg)\.[A-Za-z0-9_.]+\Z')
OBJECT_NAME = re.compile(rb'\x01[\x02\x03]([A-Za-z][A-Za-z0-9_.]{2,250})\x00')
RELEVANT = {'npc', 'qst', 'itm', 'abl', 'plc', 'cdx', 'ach', 'tal', 'schem', 'mpn', 'stg'}


class Cursor:
    def __init__(self, data, pos=0):
        self.data, self.pos = data, pos

    def take(self, n):
        if n < 0 or self.pos + n > len(self.data):
            raise ValueError('Truncated GOM value')
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out

    def number(self, signed=False):
        prefix = self.take(1)[0]
        if prefix == 0xD2:
            if signed:
                size = self.take(1)[0]
                value = self.take(size).decode('ascii')
                if not re.fullmatch(r'-?[0-9]{1,20}', value):
                    raise ValueError('Invalid signed numeric string')
                return int(value)
            prefix = self.take(1)[0]
        if prefix < 0xC0:
            return prefix
        if 0xC0 <= prefix <= 0xCF:
            negative = prefix < 0xC8
            size = prefix - (0xBF if negative else 0xC7)
            value = int.from_bytes(self.take(size), 'big')
            return -value if signed and negative else value
        if prefix == 0xD0:
            return 0 if signed else self.take(1)[0]
        raise ValueError(f'Unsupported numeric prefix {prefix:02x}')


def stb_records(body):
    if len(body) < 7 or body[:3] != b'\x01\0\0':
        raise ValueError('Not an STB')
    count = struct.unpack_from('<I', body, 3)[0]
    table_end = 7 + count * 26
    if table_end > len(body):
        raise ValueError('STB table overrun')
    for ordinal in range(count):
        offset = 7 + ordinal * 26
        k1, k2, variant, flag = struct.unpack_from('<IIBB', body, offset)
        size, start, repeated = struct.unpack_from('<III', body, offset + 14)
        if size != repeated or start < table_end or start + size > len(body):
            raise ValueError('STB string bounds/length mismatch')
        text = body[start:start + size].decode('utf-8', errors='strict')
        yield ordinal, k1, k2, variant, flag, start, size, text


def string_references(body, errors=None):
    positions = [m.start() for m in re.finditer(re.escape(STRING_FIELD), body)]
    for sequence, pos in enumerate(positions):
        try:
            cursor = Cursor(body, pos + len(STRING_FIELD))
            if cursor.take(1) != b'\x02':
                raise ValueError('Reference is not INT64')
            packed = cursor.number(signed=True)
            if packed < 0 or packed >= 1 << 64:
                raise ValueError('Negative/oversized string reference')
            if cursor.number() != 1 or cursor.take(1) != b'\x06':
                raise ValueError('Missing adjacent table-name string field')
            size = cursor.number()
            if not 4 <= size <= 1024:
                raise ValueError('Invalid table-name length')
            raw = cursor.take(size)
            if not raw.startswith(b'str.') or not FQN.fullmatch(raw):
                raise ValueError('Invalid string-table FQN')
            end = positions[sequence + 1] if sequence + 1 < len(positions) else len(body)
            actors = [(m.start() + pos, body[pos + m.start() + 1:pos + m.start() + 9].hex())
                      for m in re.finditer(b'\xcf\xe0[\s\S]{7}', body[pos:end])]
            yield dict(offset=pos, ordinal=sequence, k1=packed & 0xFFFFFFFF,
                       k2=packed >> 32, table_fqn=raw.decode('ascii'),
                       evidence_hex=body[pos:cursor.pos].hex(), actor_candidates=actors)
        except (ValueError, UnicodeError) as error:
            if errors is not None:
                errors.append((pos, str(error)))


def mentions(body):
    """A typed string proves a mention, never speaker/quest/branch semantics."""
    for pos in (m.start() for m in re.finditer(b'\x06', body)):
        try:
            cursor = Cursor(body, pos + 1)
            size = cursor.number()
            if not 5 <= size <= 250:
                continue
            raw = cursor.take(size)
            if FQN.fullmatch(raw):
                yield pos, raw.decode('ascii')
        except (ValueError, UnicodeError):
            continue


def objects(body, errors=None):
    """Return provenance-addressable PROT conversations and selected PBUK nodes."""
    if body[:4] == b'PROT':
        size = struct.unpack_from('<I', body, 16)[0]
        if not 1 <= size <= 251 or 20 + size > len(body):
            raise ValueError('Invalid PROT FQN length')
        raw = body[20:20 + size]
        if raw[-1:] != b'\0' or not raw.startswith(b'cnv.') or not FQN.fullmatch(raw[:-1]):
            raise ValueError('Invalid PROT name')
        yield dict(offset=0, guid=body[8:16][::-1].hex(), fqn=raw[:-1].decode('ascii'),
                   payload=body, scope='archive_payload')
    elif body[:4] == b'PBUK':
        if len(body) < 44 or body[12:16] != b'DBLB' or body[28:32] != b'DBLB':
            raise ValueError('Unsupported PBUK container')
        for match in OBJECT_NAME.finditer(body):
            raw = match.group(1)
            if raw.split(b'.')[0].decode('ascii') not in RELEVANT:
                continue
            start = match.start(1) - 42
            try:
                if start < 44:
                    raise ValueError('Object header underflow')
                header = body[start:start + 42]
                begin = start + struct.unpack_from('<H', header, 10)[0] - 8
                if begin <= match.end(1) or begin > len(body):
                    raise ValueError('Invalid object payload start')
                if header[8] == 15:
                    if body[begin:begin + 4] != b'\x28\xb5\x2f\xfd':
                        raise ValueError('Missing inner Zstd magic')
                    payload = zstd.ZstdDecompressor().decompress(body[begin:], max_output_size=32 * 1024 * 1024)
                elif header[8] == 14:
                    end = start + struct.unpack_from('<H', header, 30)[0] + struct.unpack_from('<I', header, 32)[0] - 8
                    if not begin <= end <= len(body):
                        raise ValueError('Object payload overrun')
                    payload = body[begin:end]
                else:
                    raise ValueError('Unsupported object payload flag')
                yield dict(offset=start, guid=header[:8][::-1].hex(), fqn=raw.decode('ascii'),
                           payload=payload, scope='decompressed_object_payload')
            except (ValueError, zstd.ZstdError) as error:
                if errors is not None:
                    errors.append((start, str(error)))


def text_hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()
