"""Balance the signed lookup3 digest with four unused archive records.

No RSA signing, private keys or executable modifications. For this archive
layout the final dummy record's SH/PH/CRC form one aligned 12-byte block.
lookup3's reversible mixing lets that block preserve any existing digest.
The resulting SH/PH must remain strictly after all preceding records.
"""
import struct

from ftsig import M, build_buffer, hashlittle2, rot
from signature_audit import FT_KEY


def mix(a, b, c):
    a = ((a - c) & M) ^ rot(c, 4); c = (c + b) & M
    b = ((b - a) & M) ^ rot(a, 6); a = (a + c) & M
    c = ((c - b) & M) ^ rot(b, 8); b = (b + a) & M
    a = ((a - c) & M) ^ rot(c, 16); c = (c + b) & M
    b = ((b - a) & M) ^ rot(a, 19); a = (a + c) & M
    c = ((c - b) & M) ^ rot(b, 4); b = (b + a) & M
    return a, b, c


def unmix(a, b, c):
    b = (b - a) & M; c = ((c ^ rot(b, 4)) + b) & M
    a = (a - c) & M; b = ((b ^ rot(a, 19)) + a) & M
    c = (c - b) & M; a = ((a ^ rot(c, 16)) + c) & M
    b = (b - a) & M; c = ((c ^ rot(b, 8)) + b) & M
    a = (a - c) & M; b = ((b ^ rot(a, 6)) + a) & M
    c = (c - b) & M; a = ((a ^ rot(c, 4)) + c) & M
    return a, b, c


def unfinal(a, b, c):
    c = ((c + rot(b, 24)) & M) ^ b
    b = ((b + rot(a, 14)) & M) ^ a
    a = ((a + rot(c, 4)) & M) ^ c
    c = ((c + rot(b, 16)) & M) ^ b
    b = ((b + rot(a, 25)) & M) ^ a
    a = ((a + rot(c, 11)) & M) ^ c
    c = ((c + rot(b, 14)) & M) ^ b
    return a, b, c


def balance(entries, target, max_attempts=2_000_000):
    """Return additional (sh,ph,comp,csize,hsize,crc) tuples and attempts.

    Supports the current English archive's 5976 signed records. Reject other
    alignments and tight terminal hash ranges instead of making unsafe guesses.
    """
    entries = sorted(entries, key=lambda e: (e[0], e[1]))
    if not entries:
        raise ValueError('Unsupported signed-record alignment')
    max_sh = entries[-1][0]
    if max_sh >= M - 1:
        raise ValueError('No usable terminal hash range')
    # A signed record is 22 bytes and lookup3 mixes 12 at a time, so the
    # solved record's SH/PH/CRC only land on one block for the right number
    # of filler records in front of it. That number depends on the count:
    # three for the English text archive's 5,976 records (the only case this
    # used to accept), none for the 579 of main_gfx_1.tor. Exactly one value
    # in 0..5 fits any count, so an archive this already handled gets the
    # same answer as before.
    for padding in range(6):
        fixed = [(max_sh + 1, i, 0, 1, 36, 0) for i in range(padding)]
        template = build_buffer(entries + fixed + [(0, 0, 0, 1, 36, 0)])
        block = len(template) - 16
        if block % 12 == 0:
            break
    else:
        raise ValueError('Unsupported signed-record alignment')
    if template[-4:] != struct.pack('<I', 36):
        raise ValueError('Unexpected balance-block layout')
    last = fixed[-1][:2] if fixed else entries[-1][:2]
    a = b = c = (0xdeadbeef + len(template)) & M
    for pos in range(0, block, 12):
        words = struct.unpack_from('<III', template, pos)
        a, b, c = mix((a + words[0]) & M, (b + words[1]) & M, (c + words[2]) & M)
    prefix = a, b, c
    pc, pb = target
    for attempt in range(max_attempts):
        a, b, c = unfinal(attempt, pb, pc)
        # The final four bytes are metadata length, added to a before final().
        a, b, c = unmix((a - 36) & M, b, c)
        sh, ph, crc = ((value - before) & M for value, before in zip((a, b, c), prefix))
        if (sh, ph) <= last or sh == FT_KEY[0] or ph == FT_KEY[1]:
            continue
        dummy = fixed + [(sh, ph, 0, 1, 36, crc)]
        if hashlittle2(build_buffer(entries + dummy)) != target:
            raise AssertionError('Independent forward lookup3 rejected balance')
        return dummy, attempt + 1
    raise ValueError('No sorted balancing record found within search budget')
