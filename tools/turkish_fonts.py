"""Add Turkish glyphs to embedded DefineFont3 fonts using existing game fonts.

Missing letters use native letter bodies and advances with added accents.
Existing glyphs are preserved.
DefineFontAlignZones for amended fonts are removed (optional hinting records).
"""
import struct
import zlib
from glyph_geometry import bounds, compose, paths
from collections import Counter
from pathlib import Path

TURKISH = set(map(ord, 'ĞğİıŞşÇçÖöÜü'))

#: The fonts the interface is actually written in. Aurek-Besh is deliberately
#: absent: it is the in-universe alphabet and has no business holding Turkish
#: letters. Everything here was found by reading the archive, not guessed --
#: the friends panel draws its window title and column headers in Eurostile,
#: which is why patching SWTOREuro alone left those in boxes.
PATCHABLE = ('SWTOREuro', 'Atkinson Hyperlegible', 'Eurostile', 'Eurostile Bold',
             'FrizQuaReg', 'Slate Mobile')


def rect_end(data, position):
    bits = data[position] >> 3
    end = position + (5 + 4 * bits + 7) // 8
    if end > len(data):
        raise ValueError('Truncated RECT')
    return end


def unpack_movie(data):
    if data[:3] not in (b'GFX', b'FWS', b'CFX', b'CWS'):
        raise ValueError('Unsupported movie signature')
    body = zlib.decompress(data[8:]) if data[0] == ord('C') else data[8:]
    if struct.unpack_from('<I', data, 4)[0] != len(body) + 8:
        raise ValueError('Movie length mismatch')
    start = rect_end(body, 0) + 4
    position, tags = start, []
    while position < len(body):
        begin = position
        word = struct.unpack_from('<H', body, position)[0]
        position += 2
        code, size = word >> 6, word & 63
        if size == 63:
            size = struct.unpack_from('<I', body, position)[0]
            position += 4
        payload = body[position:position + size]
        if len(payload) != size:
            raise ValueError('Truncated movie tag')
        position += size
        tags.append((code, payload, body[begin:position]))
        if code == 0:
            break
    return body[:start], tags, body[position:]


def parse_font(data):
    cid = struct.unpack_from('<H', data)[0]
    flags, nlen = data[2], data[4]
    name = data[5:5 + nlen].rstrip(b'\0').decode('latin1')
    countpos = 5 + nlen
    count = struct.unpack_from('<H', data, countpos)[0]
    start = countpos + 2
    width = 4 if flags & 8 else 2
    fmt = '<I' if width == 4 else '<H'
    offsets = [struct.unpack_from(fmt, data, start + i * width)[0] for i in range(count + 1)]
    cwidth = 2 if flags & 4 else 1
    codes = [int.from_bytes(data[start + offsets[-1] + i * cwidth:start + offsets[-1] + (i + 1) * cwidth], 'little')
             for i in range(count)]
    if len(set(codes)) != count or codes != sorted(codes):
        raise ValueError('Duplicate or unsorted font codes')
    glyphs = {code: [data[start + offsets[i]:start + offsets[i + 1]], None, None]
              for i, code in enumerate(codes)}
    position = start + offsets[-1] + count * cwidth
    metrics = b''
    if flags & 128:
        metrics = data[position:position + 6]
        position += 6
        for code in codes:
            glyphs[code][1] = data[position:position + 2]
            position += 2
        for code in codes:
            end = rect_end(data, position)
            glyphs[code][2] = data[position:end]
            position = end
    return dict(id=cid, name=name, flags=flags, prefix=data[:countpos], glyphs=glyphs,
                metrics=metrics, suffix=data[position:])


def pack_font(font):
    codes = sorted(font['glyphs'])
    count = len(codes)
    width = 4 if font['flags'] & 8 else 2
    shape_size = sum(len(font['glyphs'][code][0]) for code in codes)
    if (count + 1) * width + shape_size > 65535:
        width = 4
    prefix = bytearray(font['prefix'])
    prefix[2] |= 4  # UCS-2
    if width == 4:
        prefix[2] |= 8
    position = (count + 1) * width
    offsets, shapes = bytearray(), bytearray()
    for code in codes:
        offsets.extend(position.to_bytes(width, 'little'))
        shape = font['glyphs'][code][0]
        shapes.extend(shape)
        position += len(shape)
    offsets.extend(position.to_bytes(width, 'little'))
    out = prefix + struct.pack('<H', count) + offsets + shapes
    out.extend(b''.join(struct.pack('<H', code) for code in codes))
    if font['flags'] & 128:
        out.extend(font['metrics'])
        out.extend(b''.join(font['glyphs'][code][1] for code in codes))
        out.extend(b''.join(font['glyphs'][code][2] for code in codes))
    out.extend(font['suffix'])
    return bytes(out)


def donor_options(code, fonts):
    """Fonts that can lend the accent this letter needs.

    The breve wants a Franklin, which carries a clean one. The cedilla wants
    something else entirely: a font whose C-cedilla is drawn as two paths, so
    the cedilla can be lifted off it. Most of this archive's fonts draw it as
    one, Franklin included, which is why asking Franklin for a cedilla failed.
    """
    if chr(code) in 'Şş':
        source = ord('Ç') if chr(code) == 'Ş' else ord('ç')
        return [f for f in fonts if source in f['glyphs']
                and any(bounds([p])[2] >= 0 for p in paths(f['glyphs'][source][0]))]
    return [f for f in fonts if code in f['glyphs'] and 'Franklin' in f['name']]


def patch_movie(data, donors=()):
    """Add the missing Turkish letters to every interface font in one movie.

    ``donors`` are fonts from elsewhere in the archive. Three movies carry
    interface fonts but no Franklin to compose from, and their fonts are the
    ones the window titles and column headers use, so refusing to look outside
    the movie left those headers in boxes. A donor is still checked for layout
    compatibility before anything is taken from it; where it comes from does
    not change what it is.
    """
    header, tags, tail = unpack_movie(data)
    fonts = [parse_font(payload) for code, payload, _ in tags if code == 75]
    available = list(fonts) + list(donors)
    changed, report = {}, []
    for font in fonts:
        if font['name'] not in PATCHABLE:
            continue
        missing = sorted(TURKISH - font['glyphs'].keys())
        if not missing:
            continue
        original = dict(font['glyphs'])
        donors, refused = [], []
        for code in missing:
            # A letter this font cannot be given is that letter's problem. It
            # must not cost the font its other four, nor the rest of the movie
            # its fonts: Slate Mobile wants a dotless i, which is made by
            # taking the dot off an i rather than putting an accent on, and
            # that is work this routine does not do. The shortfall is reported
            # so it stays visible instead of looking finished.
            options = donor_options(code, available)
            if not options:
                refused.append((code, 'no donor carries this accent'))
                continue
            preferred = 'Franklin Gothic Demi' if font['flags'] & 1 else 'Franklin Gothic Book'
            donor = min(options, key=lambda f: f['name'] != preferred)
            if bool(donor['flags'] & 128) != bool(font['flags'] & 128):
                refused.append((code, 'donor layout flags differ'))
                continue
            try:
                font['glyphs'][code] = compose(font, code, donor)
            except (KeyError, ValueError) as error:
                refused.append((code, str(error)[:80]))
                continue
            donors.append(font['name'] + (' + breve accent' if chr(code) in 'Ğğ' else ' native contours'))
        if not donors:
            continue
        result = pack_font(font)
        parsed = parse_font(result)
        for code, glyph in original.items():
            if parsed['glyphs'][code] != glyph:
                raise ValueError('Existing glyph changed')
        still_missing = sorted(TURKISH - parsed['glyphs'].keys())
        if still_missing and not refused:
            raise ValueError('Incomplete Turkish coverage')
        changed[font['id']] = result
        report.append(dict(id=font['id'], name=font['name'], style=font['flags'] & 3,
                           added=''.join(chr(c) for c in missing if c not in
                                         {code for code, _ in refused}),
                           still_missing=''.join(map(chr, still_missing)),
                           refused=[dict(letter=chr(code), reason=why) for code, why in refused],
                           donor=sorted(set(donors)),
                           method='native_letter_composition'))
    body = bytearray(header)
    for code, payload, raw in tags:
        if code == 73 and struct.unpack_from('<H', payload)[0] in changed:
            continue
        if code == 75 and struct.unpack_from('<H', payload)[0] in changed:
            payload = changed[struct.unpack_from('<H', payload)[0]]
            body.extend(struct.pack('<HI', (code << 6) | 63, len(payload)))
            body.extend(payload)
        else:
            body.extend(raw)
    body.extend(tail)
    # Keep the original container, whichever it is. The length field holds the
    # uncompressed size either way -- that is what unpack_movie checks -- so a
    # compressed movie differs only in that its body is deflated. The archive
    # keeps some UI movies compressed and some not, and the compressed ones
    # hold the fonts the friends panel draws with, so refusing them left those
    # panels in boxes. Measured 10 November.
    head = data[:4] + struct.pack('<I', len(body) + 8)
    if data[:3] in (b'GFX', b'FWS'):
        return head + bytes(body), report
    if data[:3] in (b'CFX', b'CWS'):
        return head + zlib.compress(bytes(body), 9), report
    raise ValueError('Unsupported movie container')


if __name__ == '__main__':
    import json
    source = Path(__file__).resolve().parents[1] / 'out/swtor_fonts.original.gfx'
    header, tags, _ = unpack_movie(source.read_bytes())
    print('tags', dict(Counter(code for code, _, _ in tags)))
    for code, payload, _ in tags:
        if code == 75:
            font = parse_font(payload)
            print(font['id'], font['name'], hex(font['flags']), len(font['glyphs']))
    result, report = patch_movie(source.read_bytes())
    source.with_name('swtor_fonts.turkish.gfx').write_bytes(result)
    print(json.dumps(report, ensure_ascii=True, indent=2))
