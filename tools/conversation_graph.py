"""Bounded typed GOM decoding and explicit conversation graph extraction.

Field fingerprints researched in Kessel conversation_graph.rs. Every accepted
root must decode to EOF and contain the expected typed node map. Storage order
is never an edge. Field offsets are retained for source evidence.
"""
from dataclasses import dataclass
import struct
from context_binary import Cursor


@dataclass
class Value:
    kind: str
    value: object
    start: int
    end: int


class Reader(Cursor):
    def __init__(self, data, pos=0):
        super().__init__(data, pos)
        self.remaining = 500000

    def value(self, tag, depth=0):
        if depth > 80 or self.remaining <= 0:
            raise ValueError('GOM recursion/value limit')
        self.remaining -= 1
        start = self.pos
        if tag in (1, 15, 14, 20, 21):
            kind, value = ('class_ref' if tag == 15 else 'uint'), self.number()
        elif tag == 2:
            kind, value = 'int', self.number(signed=True)
        elif tag == 3:
            raw = self.take(1)[0]
            if raw not in (0, 1):
                raise ValueError('Invalid Boolean')
            kind, value = 'bool', bool(raw)
        elif tag == 4:
            kind, value = 'float', struct.unpack('<f', self.take(4))[0]
        elif tag == 5:
            kind, value = 'enum', self.number() - 1
        elif tag == 6:
            size = self.number()
            if size > 1000000:
                raise ValueError('GOM string limit')
            kind, value = 'string', self.take(size).decode('utf-8')
        elif tag in (9, 24):
            script_type, count = self.number(), self.number()
            if count > 65536:
                raise ValueError('GOM field limit')
            fields, field_id = [], 0
            for _ in range(count):
                pos = self.pos
                field_id = (field_id + self.number()) & ((1 << 64) - 1)
                child = self.value(self.take(1)[0], depth + 1)
                fields.append((field_id, pos, child))
            kind, value = 'object', dict(script_type=script_type, fields=fields)
        elif tag in (7, 8):
            key_tag = self.take(1)[0]
            val_tag = self.take(1)[0] if tag == 8 else key_tag
            count, repeat = self.number(), self.number()
            if count != repeat or count > 200000:
                raise ValueError('GOM container length mismatch/limit')
            entries = []
            for _ in range(count):
                if tag == 7:
                    key = self.number()
                elif key_tag == 0:
                    key = Value('int', self.number(signed=True), self.pos, self.pos)
                else:
                    key = self.value(key_tag, depth + 1)
                entries.append((key, self.value(val_tag, depth + 1)))
            kind, value = ('list' if tag == 7 else 'map'), entries
        elif tag == 0:
            kind, value = 'null', None
        elif tag == 17:
            kind, value = 'engine_stub', [self.number() for _ in range(12)]
        elif tag == 18:
            kind, value = 'vector', struct.unpack('<fff', self.take(12))
        else:
            raise ValueError(f'Unsupported GOM tag {tag:02x} at {self.pos-1}')
        return Value(kind, value, start, self.pos)


def field(obj, low):
    if obj.kind != 'object':
        return None
    matches = [value for fid, _, value in obj.value['fields'] if fid & 0xFFFFFFFF == low]
    if len(matches) > 1:
        raise ValueError('Ambiguous low32 field id')
    return matches[0] if matches else None


def numeric(value):
    if value and value.kind in ('int', 'uint', 'enum', 'class_ref'):
        return value.value
    return None


def integers(value):
    if not value or value.kind != 'list':
        return []
    result = [numeric(v) for _, v in value.value]
    if any(v is None for v in result):
        raise ValueError('Expected numeric node list')
    return result


def parse_root(data):
    start = data.find(b'\0', 20) + 1 if data[:4] == b'PROT' else 0
    failures = []
    for pos in range(start, min(start + 96, len(data))):
        try:
            reader = Reader(data, pos)
            root = reader.value(9)
            nodes = field(root, 0x6683C66D)
            declared_root = field(root, 0x50281A20)
            links = field(root, 0x6683C66E)
            empty_graph = nodes is None and links is None and declared_root is not None and declared_root.kind == 'object'
            if reader.pos == len(data) and ((nodes and nodes.kind == 'map') or empty_graph):
                return root
        except (ValueError, UnicodeError, struct.error) as error:
            failures.append(str(error))
    raise ValueError('No complete typed conversation root: ' + '; '.join(failures[-3:]))


def decode(data, strict=True):
    root = parse_root(data)
    nodes = {}
    for fingerprint in (0x6683C66D, 0x6683C66E):
        group = field(root, fingerprint)
        if group is None:
            continue
        if group.kind != 'map':
            raise ValueError('Node group is not a map')
        for _, obj in group.value:
            node_id = numeric(field(obj, 0x24C978E5))
            if node_id is None or node_id in nodes:
                raise ValueError('Missing or duplicate graph node id')
            refs = []
            text_map = field(obj, 0xA787EE87)
            if text_map and text_map.kind == 'map':
                for selector, text_obj in text_map.value:
                    ref = field(text_obj, 0x5CE87488)
                    name = field(text_obj, 0x5CE87489)
                    number = numeric(ref)
                    if number is not None and name and name.kind == 'string':
                        refs.append(dict(k1=number & 0xFFFFFFFF, k2=number >> 32,
                                         table_fqn=name.value, selector=numeric(selector),
                                         evidence_offset=ref.start, field_end=name.end))
            pc = field(obj, 0x259E02F8)
            nodes[node_id] = dict(id=node_id, children=integers(field(obj, 0x24C978B9)),
                                  link_target=numeric(field(obj, 0x24CD478E)),
                                  player_choice=bool(pc.value) if pc and pc.kind == 'bool' else None,
                                  texts=refs, offset=obj.start, end=obj.end, raw=obj)
    root_node = field(root, 0x50281A20)
    roots = integers(field(root_node, 0x24C978B9)) if root_node and root_node.kind == 'object' else integers(root_node)
    dangling = [(n['id'], target) for n in nodes.values() for target in n['children'] +
                ([] if n['link_target'] is None else [n['link_target']]) if target not in nodes]
    if strict and (any(r not in nodes for r in roots) or dangling):
        raise ValueError(f'Graph has missing node targets: {dangling[:5]}')
    return root, roots, nodes


if __name__ == '__main__':
    import json
    from pathlib import Path
    data = (Path(__file__).resolve().parents[1] / 'out/conversation_pilot.prot').read_bytes()
    root, roots, nodes = decode(data)
    print('ROOTS', roots, 'NODES', len(nodes), 'ROOT FIELDS', [(hex(f & 0xffffffff),v.kind) for f,_,v in root.value['fields']])
    for node in list(nodes.values())[:3]:
        print(json.dumps({k:v for k,v in node.items() if k!='raw'},ensure_ascii=True))
        if node['texts']:
            print('FIELDS', [(hex(f & 0xffffffff), v.kind, v.value if v.kind not in ('object','map','list') else len(v.value)) for f,_,v in node['raw'].value['fields']])
