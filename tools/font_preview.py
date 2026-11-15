"""Render actual embedded glyph outlines; also validate each SHAPE bitstream."""
from pathlib import Path
import struct
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.path import Path as DrawPath
from matplotlib.patches import PathPatch
from turkish_fonts import unpack_movie, parse_font


class Bits:
    def __init__(self, data):
        self.data, self.pos = data, 0

    def read(self, count, signed=False):
        if self.pos + count > len(self.data) * 8:
            raise ValueError('Truncated glyph shape')
        value = 0
        for _ in range(count):
            value = (value << 1) | ((self.data[self.pos // 8] >> (7 - self.pos % 8)) & 1)
            self.pos += 1
        if signed and count and value & (1 << (count - 1)):
            value -= 1 << count
        return value


def outline(data, shift=0):
    bits = Bits(data)
    fills, lines = bits.read(4), bits.read(4)
    x = y = 0
    vertices, codes = [], []
    for _ in range(100000):
        if bits.read(1):
            straight = bits.read(1)
            count = bits.read(4) + 2
            if straight:
                if bits.read(1):
                    x += bits.read(count, True)
                    y += bits.read(count, True)
                elif bits.read(1):
                    y += bits.read(count, True)
                else:
                    x += bits.read(count, True)
                vertices.append((x + shift, -y))
                codes.append(DrawPath.LINETO)
            else:
                x += bits.read(count, True)
                y += bits.read(count, True)
                vertices.append((x + shift, -y))
                codes.append(DrawPath.CURVE3)
                x += bits.read(count, True)
                y += bits.read(count, True)
                vertices.append((x + shift, -y))
                codes.append(DrawPath.CURVE3)
        else:
            flags = bits.read(5)
            if not flags:
                return vertices, codes
            if flags & 1:
                count = bits.read(5)
                x, y = bits.read(count, True), bits.read(count, True)
                vertices.append((x + shift, -y))
                codes.append(DrawPath.MOVETO)
            if flags & 2:
                bits.read(fills)
            if flags & 4:
                bits.read(fills)
            if flags & 8:
                bits.read(lines)
            if flags & 16:
                raise ValueError('Unexpected font NewStyles record')
    raise ValueError('Glyph record limit exceeded')


def main():
    root = Path(__file__).resolve().parents[1]
    fonts = []
    checked = 0
    for code, payload, _ in unpack_movie((root / 'out/swtor_fonts.turkish.gfx').read_bytes())[1]:
        if code == 75:
            font = parse_font(payload)
            for shape, _, _ in font['glyphs'].values():
                outline(shape)
                checked += 1
            if font['name'] == 'SWTOREuro':
                fonts.append(font)
    fig, axes = plt.subplots(4, 1, figsize=(15, 6), facecolor='#071e2a')
    text = 'Savaş   Şş   Ğğ   İı   Çç Öö Üü'
    for ax, font in zip(axes, fonts):
        ax.set_facecolor('#071e2a')
        vertices, codes, shift = [], [], 0
        for char in text:
            shape, advance, _ = font['glyphs'][ord(char)]
            v, c = outline(shape, shift)
            vertices.extend(v)
            codes.extend(c)
            shift += struct.unpack('<h', advance)[0]
        ax.add_patch(PathPatch(DrawPath(vertices, codes), facecolor='#bceeff', linewidth=0))
        ax.set_xlim(-1000, shift + 1000)
        ax.set_ylim(-6000, 21000)
        ax.set_aspect('equal')
        ax.axis('off')
    fig.tight_layout()
    target = root / 'out/turkce_font_onizleme.png'
    fig.savefig(target, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    print('Valid glyph SHAPE streams:', checked)
    print(target)


if __name__ == '__main__':
    main()
