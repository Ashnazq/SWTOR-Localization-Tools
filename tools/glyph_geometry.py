"""Decode/encode the simple filled SHAPE outlines embedded in DefineFont3."""


class Bits:
    def __init__(self, data=b''):
        self.data, self.pos, self.out = data, 0, []

    def read(self, n, signed=False):
        if self.pos + n > len(self.data) * 8:
            raise ValueError('Truncated glyph')
        value = 0
        for _ in range(n):
            value = value * 2 + ((self.data[self.pos // 8] >> (7 - self.pos % 8)) & 1)
            self.pos += 1
        return value - (1 << n) if signed and n and value >> (n - 1) else value

    def write(self, value, n):
        self.out.extend((value >> i) & 1 for i in reversed(range(n)))

    def finish(self):
        self.out.extend([0] * (-len(self.out) % 8))
        return bytes(sum(self.out[i + j] << (7 - j) for j in range(8))
                     for i in range(0, len(self.out), 8))


def paths(shape, with_end=False):
    bits = Bits(shape)
    fills, lines = bits.read(4), bits.read(4)
    x = y = 0
    result = []
    for _ in range(100000):
        if bits.read(1):
            straight, n = bits.read(1), bits.read(4) + 2
            if not result:
                result.append([('M', x, y)])
            if straight:
                if bits.read(1):
                    x += bits.read(n, True)
                    y += bits.read(n, True)
                elif bits.read(1):
                    y += bits.read(n, True)
                else:
                    x += bits.read(n, True)
                result[-1].append(('L', x, y))
            else:
                cx, cy = x + bits.read(n, True), y + bits.read(n, True)
                x, y = cx + bits.read(n, True), cy + bits.read(n, True)
                result[-1].append(('Q', cx, cy, x, y))
        else:
            flags = bits.read(5)
            if not flags:
                contours = [p for p in result if len(p) > 1]
                return (contours, bits.pos - 6) if with_end else contours
            if flags & 1:
                n = bits.read(5)
                x, y = bits.read(n, True), bits.read(n, True)
                result.append([('M', x, y)])
            if flags & 2:
                bits.read(fills)
            if flags & 4:
                bits.read(fills)
            if flags & 8:
                bits.read(lines)
            if flags & 16:
                raise ValueError('Unsupported NewStyles in glyph')
    raise ValueError('Too many glyph edges')


def width(values):
    return max(2, max(abs(v).bit_length() + 1 for v in values))


def shape(contours):
    bits = Bits()
    bits.write(1, 4)
    bits.write(0, 4)
    for contour in contours:
        _, x, y = contour[0]
        n = width((x, y))
        bits.write(0, 1)
        bits.write(3, 5)  # MoveTo and FillStyle0
        bits.write(n, 5)
        bits.write(x, n)
        bits.write(y, n)
        bits.write(1, 1)
        for command in contour[1:]:
            if command[0] == 'L':
                nx, ny = command[1:]
                deltas = (nx - x, ny - y)
            else:
                cx, cy, nx, ny = command[1:]
                deltas = (cx - x, cy - y, nx - cx, ny - cy)
            n = width(deltas)
            if n > 17:
                raise ValueError('Glyph delta too large')
            bits.write(1, 1)
            bits.write(command[0] == 'L', 1)
            bits.write(n - 2, 4)
            if command[0] == 'L':
                bits.write(1, 1)  # general line
            for value in deltas:
                bits.write(value, n)
            x, y = nx, ny
    bits.write(0, 6)
    return bits.finish()


def bounds(contours):
    points = [(command[i], command[i + 1]) for path in contours for command in path
              for i in range(1, len(command), 2)]
    return min(x for x, y in points), max(x for x, y in points), min(y for x, y in points), max(y for x, y in points)


def transform(contours, dx=0, dy=0, shear=0):
    return [[tuple([cmd[0]] + [round(v) for i in range(1, len(cmd), 2)
                              for v in (cmd[i] + dx - shear * cmd[i + 1], cmd[i + 1] + dy)])
             for cmd in path] for path in contours]


def rect(contours):
    limits = bounds(contours)
    bits = Bits()
    n = width(limits)
    bits.write(n, 5)
    for value in limits:
        bits.write(value, n)
    return bits.finish()


def append_accent(native_shape, accents):
    # Keep native edge records byte-for-byte through their last bit. Besides
    # preserving the outline exactly, this lets Zstd reuse the original glyph.
    if native_shape[0] != 0x10:
        raise ValueError('Unsupported font fill/line bit counts')
    _, end = paths(native_shape, with_end=True)
    accent = shape(accents)
    _, accent_end = paths(accent, with_end=True)
    out = Bits()
    a, b = Bits(native_shape), Bits(accent)
    out.out = [a.read(1) for _ in range(end)]
    b.read(8)
    out.out.extend(b.read(1) for _ in range(accent_end + 6 - 8))
    return out.finish()


def compose(font, code, donor):
    glyphs = font['glyphs']
    char = chr(code)
    base = {'Ş': 'S', 'ş': 's', 'Ğ': 'G', 'ğ': 'g', 'İ': 'I'}[char]
    native = paths(glyphs[ord(base)][0])
    bx0, bx1, by0, by1 = bounds(native)
    if char in 'Şş':
        source = 'Ç' if char == 'Ş' else 'ç'
        accents = [p for p in paths(glyphs[ord(source)][0]) if bounds([p])[2] >= 0]
        if accents:
            ax0, ax1, _, _ = bounds(accents)
            # Native italic cedilla already includes the matching slant.
            accents = transform(accents, dx=(bx0 + bx1 - ax0 - ax1) / 2)
        else:
            # This font draws its own C-cedilla as one closed path, so there
            # is no cedilla in it to lift out. Take the accent from the donor
            # instead -- the same thing the breve already does -- and hang it
            # from the baseline, which is where a native cedilla sits: the
            # contours selected above are exactly those at or below y=0.
            # Measured 10 November: FrizQuaReg and Slate Mobile are drawn this
            # way, and they are the fonts the friends panel headers use.
            accents = [p for p in paths(donor['glyphs'][ord(source)][0])
                       if bounds([p])[2] >= 0]
            if not accents:
                raise ValueError('No cedilla contour in this font or its donor')
            if font['flags'] & 2:
                accents = transform(accents, shear=0.20)
            ax0, ax1, ay0, _ = bounds(accents)
            accents = transform(accents, dx=(bx0 + bx1 - ax0 - ax1) / 2, dy=-ay0)
    elif char == 'İ':
        accents = [p for p in paths(glyphs[ord('i')][0]) if bounds([p])[3] < -10000]
        if not accents:
            raise ValueError('No native i dot')
        ax0, ax1, ay0, ay1 = bounds(accents)
        # Use the cap-accent height of the font's own Ö, rather than i height.
        dots = [p for p in paths(glyphs[ord('Ö')][0]) if bounds([p])[3] < by0]
        top = bounds(dots)[2] if dots else by0 - 3500
        accents = transform(accents, dx=(bx0 + bx1 - ax0 - ax1) / 2, dy=top - ay0)
    else:
        accents = [p for p in paths(donor['glyphs'][ord('Ğ')][0]) if bounds([p])[3] < -14000]
        if not accents:
            raise ValueError('No breve contour')
        # Only the accent comes from the donor. G/g and spacing stay native.
        if font['flags'] & 2:
            accents = transform(accents, shear=0.20)
        ax0, ax1, ay0, ay1 = bounds(accents)
        accents = transform(accents, dx=(bx0 + bx1 - ax0 - ax1) / 2, dy=by0 - 1500 - ay1)
    combined = native + accents
    encoded = append_accent(glyphs[ord(base)][0], accents)
    if paths(encoded) != combined:
        raise ValueError('Composed glyph geometry round-trip failed')
    if paths(encoded)[:len(native)] != native:
        raise ValueError('Native letter outline changed')
    return [encoded, glyphs[ord(base)][1], rect(combined)]
