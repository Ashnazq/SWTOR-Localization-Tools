"""Import usage context from the client's XML gamedata definitions.

``swtor_main_gamedata_1.tor`` holds UTF-16 XML definitions. The survey
definitions in it carry, for every string they use, the string's 64-bit id, the
string table it lives in (``locBucket``), the string's role in the survey
(title, intro, question, answer option) and the English text inline. The id
splits the same way a GOM string reference does -- low 32 bits are k1, high 32
bits are k2 -- which is checked here against the indexed record rather than
assumed: a reference is only stored when the inline English text equals the
indexed text byte for byte.

That makes these records referenced usage, not merely records with a known
file. The role is read from the XML element that holds the id; no widget,
speaker or quest is inferred, and a mismatching text is reported, never forced.
"""
import argparse
from collections import Counter
import hashlib
import json
import xml.etree.ElementTree as ElementTree
import zlib

import zstandard as zstd

from context_build import DEFAULT_DB, ROOT
from context_query import connect
from signature_audit import GAME, sha256_file
from myp import Myp

SOURCE = GAME / 'Assets/swtor_main_gamedata_1.tor'
REPORT = ROOT / 'out/gamedata_context_import.json'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS gamedata_text_refs(
 id INTEGER PRIMARY KEY, definition_asset_id INTEGER NOT NULL REFERENCES assets,
 definition_fqn TEXT NOT NULL, definition_kind TEXT NOT NULL, loc_bucket TEXT,
 string_id TEXT NOT NULL, k1 INTEGER NOT NULL, k2 INTEGER NOT NULL,
 role TEXT NOT NULL, role_detail TEXT NOT NULL, inline_text_sha256 TEXT NOT NULL,
 loc_comment TEXT, status TEXT NOT NULL, UNIQUE(definition_asset_id,string_id,role));
CREATE TABLE IF NOT EXISTS gamedata_ref_occurrences(
 ref_id INTEGER NOT NULL REFERENCES gamedata_text_refs,
 occurrence_id INTEGER NOT NULL REFERENCES occurrences,
 PRIMARY KEY(ref_id,occurrence_id));
CREATE INDEX IF NOT EXISTS gamedata_ref_by_occurrence ON gamedata_ref_occurrences(occurrence_id);
'''


def xml_entries(archive):
    """Yield (entry, decoded XML text) for every UTF-16 XML entry in the archive."""
    decompressor = zstd.ZstdDecompressor()
    for entry in archive.entries:
        archive.f.seek(entry['off'] + entry['hsize'])
        packed = archive.f.read(entry['csize'])
        if entry['comp'] == 0:
            body = packed
        elif packed[:4] == b'\x28\xb5\x2f\xfd':
            try:
                body = decompressor.decompress(packed, max_output_size=max(entry['usize'], 1) * 2 + 4096)
            except zstd.ZstdError:
                continue
        else:
            try:
                body = zlib.decompress(packed)
            except zlib.error:
                continue
        if body[:2] != b'\xff\xfe':
            continue
        try:
            yield entry, body, body.decode('utf-16-le')
        except UnicodeError:
            continue


def survey_strings(root):
    """Yield (string id, role, detail, inline text, loc comment) for one survey."""
    def text_of(node):
        inline = node.find('text') if node is not None else None
        comment = node.find('locComment') if node is not None else None
        return (inline.text or '') if inline is not None else None, \
               (comment.text or '') if comment is not None else None

    for tag, role in (('TitleStringID', 'survey_title'), ('IntroStringID', 'survey_intro')):
        node = root.find(tag)
        if node is not None and node.text:
            holder = root.find(tag.replace('StringID', 'Text'))
            inline, comment = text_of(holder)
            yield int(node.text), role, tag, inline, comment
    for question in root.iterfind('./Questions/Question'):
        number = question.get('QuestionNumber', '?')
        kind = question.get('QuestionType', '?')
        node = question.find('TextStringID')
        if node is not None and node.text:
            inline, comment = text_of(question.find('QuestionText'))
            yield int(node.text), 'survey_question', 'question %s (%s)' % (number, kind), inline, comment
        for option in question.iterfind('./Options/Option'):
            node = option.find('TextStringID')
            if node is None or not node.text:
                continue
            inline, comment = text_of(option.find('OptionText'))
            value = option.findtext('Value', default='?')
            yield int(node.text), 'survey_answer_option', \
                'question %s (%s), option value %r' % (number, kind, value), inline, comment


def import_gamedata(db_path=DEFAULT_DB, apply=False):
    expected = sha256_file(SOURCE)
    archive = Myp(str(SOURCE))
    definitions = []
    try:
        for entry, body, text in xml_entries(archive):
            try:
                root = ElementTree.fromstring(text)
            except ElementTree.ParseError:
                continue
            if root.tag != 'SurveyInstance':
                continue
            definitions.append(dict(entry=entry, content_sha256=hashlib.sha256(body).hexdigest(),
                                    fqn=root.get('fqn') or root.get('Id') or '',
                                    loc_bucket=root.get('locBucket'),
                                    strings=list(survey_strings(root))))
    finally:
        archive.f.close()
    if sha256_file(SOURCE) != expected:
        raise ValueError('Gamedata archive changed while reading it')
    db = connect(db_path, writable=apply)
    statuses, buckets, roles = Counter(), Counter(), Counter()
    linked, mismatches = set(), []
    try:
        db.execute('PRAGMA busy_timeout=60000')
        if apply:
            db.executescript(SCHEMA)
        source = db.execute('SELECT id,sha256 FROM sources WHERE path=?', (str(SOURCE),)).fetchone()
        if source and source['sha256'] != expected:
            raise ValueError('Indexed gamedata archive version differs')
        rows = []
        for definition in definitions:
            for string_id, role, detail, inline, comment in definition['strings']:
                k1, k2 = string_id & 0xFFFFFFFF, string_id >> 32
                matches = [dict(r) for r in db.execute('''SELECT o.id,o.variant,o.flag,t.text
                    FROM occurrences o JOIN assets a ON a.id=o.asset_id JOIN sources s ON s.id=a.source_id
                    JOIN texts t ON t.sha256=o.text_sha256
                    WHERE s.kind='english' AND o.k1=? AND o.k2=? ORDER BY o.ordinal''', (k1, k2))]
                agree = [m for m in matches if inline is not None and m['text'] == inline]
                if not matches:
                    status = 'string_id_not_in_language_archive'
                elif inline is None:
                    status = 'no_inline_text_to_verify'
                elif agree:
                    status = 'verified_by_inline_text'
                else:
                    status = 'inline_text_disagrees'
                    mismatches.append(dict(definition=definition['fqn'], string_id=str(string_id),
                                           role=role, inline=inline[:80],
                                           indexed=[m['text'][:80] for m in matches[:2]]))
                statuses[status] += 1
                roles[role] += 1
                if definition['loc_bucket']:
                    buckets[definition['loc_bucket']] += 1
                rows.append(dict(definition=definition, string_id=string_id, k1=k1, k2=k2, role=role,
                                 detail=detail, inline=inline, comment=comment, status=status,
                                 occurrences=[m['id'] for m in (agree if agree else [])]))
                linked.update(m['id'] for m in agree)
        if apply:
            with db:
                if source:
                    source_id = source['id']
                else:
                    source_id = db.execute('INSERT INTO sources(path,sha256,kind) VALUES(?,?,?)',
                                           (str(SOURCE), expected, 'gamedata')).lastrowid
                assets = {}
                for definition in definitions:
                    entry = definition['entry']
                    existing = db.execute('SELECT id FROM assets WHERE source_id=? AND sh=? AND ph=?',
                                          (source_id, entry['sh'], entry['ph'])).fetchone()
                    assets[(entry['sh'], entry['ph'])] = existing[0] if existing else db.execute(
                        '''INSERT INTO assets(source_id,sh,ph,data_offset,compressed_size,uncompressed_size,
                           content_sha256,path_evidence) VALUES(?,?,?,?,?,?,?,?)''',
                        (source_id, entry['sh'], entry['ph'], entry['off'], entry['csize'], entry['usize'],
                         definition['content_sha256'], 'XML gamedata definition ' + definition['fqn'])).lastrowid
                for row in rows:
                    entry = row['definition']['entry']
                    ref_id = db.execute('''INSERT INTO gamedata_text_refs(definition_asset_id,definition_fqn,
                        definition_kind,loc_bucket,string_id,k1,k2,role,role_detail,inline_text_sha256,
                        loc_comment,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(definition_asset_id,string_id,role) DO UPDATE SET
                        role_detail=excluded.role_detail,status=excluded.status,
                        inline_text_sha256=excluded.inline_text_sha256,loc_comment=excluded.loc_comment''',
                        (assets[(entry['sh'], entry['ph'])], row['definition']['fqn'], 'SurveyInstance',
                         row['definition']['loc_bucket'], str(row['string_id']), row['k1'], row['k2'],
                         row['role'], row['detail'],
                         hashlib.sha256((row['inline'] or '').encode('utf-8')).hexdigest(),
                         row['comment'] or None, row['status'])).lastrowid
                    if ref_id is None:
                        ref_id = db.execute('''SELECT id FROM gamedata_text_refs WHERE definition_asset_id=?
                            AND string_id=? AND role=?''', (assets[(entry['sh'], entry['ph'])],
                                                            str(row['string_id']), row['role'])).fetchone()[0]
                    db.executemany('INSERT OR IGNORE INTO gamedata_ref_occurrences VALUES(?,?)',
                                   [(ref_id, oid) for oid in row['occurrences']])
        report = dict(applied=apply, source_path=str(SOURCE), source_sha256=expected,
                      survey_definitions=len(definitions), string_references=len(rows),
                      statuses=dict(statuses), roles=dict(roles), loc_buckets=dict(buckets),
                      distinct_occurrences_linked=len(linked),
                      inline_text_mismatches=mismatches[:20],
                      policy='A reference is stored only when the definition\'s inline English text equals the '
                             'indexed record. The role comes from the XML element; no widget meaning is inferred.')
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({k: v for k, v in report.items() if k != 'inline_text_mismatches'},
                         indent=2, ensure_ascii=True))
        return report
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    import_gamedata(apply=parser.parse_args().apply)
