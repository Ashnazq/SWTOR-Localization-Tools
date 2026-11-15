"""Lay one conversation out for a language review, English beside Turkish.

Reviewing a sample is only useful if the sample is really what will ship, and
if each line can be traced back to the record it came from. So the lines are
pulled through the conversation graph by occurrence id, never matched on their
English text: 319 English strings in this game already have more than one
distinct Turkish translation, so a text lookup silently picks the wrong row.
An earlier attempt did exactly that and produced a file where every line was
another record's translation.

Order is the node order of the graph, which is the order the lines can be
reached in, not the order they sit in the archive.
"""
import argparse
import json
import sqlite3
from pathlib import Path

from context_build import DEFAULT_DB, ROOT

FIXES = ROOT / 'out/orthography_fixes.json'


def corrections(path=FIXES):
    """rowid -> the wording before the orthography pass, if it changed it."""
    before = {}
    try:
        passes = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return before
    for one in passes if isinstance(passes, list) else [passes]:
        for edit in one.get('edits') or ():
            # the earliest recorded wording wins: later passes build on it
            before.setdefault(edit['rowid'], edit['before'])
    return before


def find(db, phrase):
    """Conversations holding a line that starts with this English phrase."""
    return db.execute("""SELECT nt.entity_id, count(*) FROM conversation_node_texts nt
        WHERE nt.occurrence_id IN (SELECT o.id FROM occurrences o
            JOIN texts x ON x.sha256=o.text_sha256 WHERE x.text LIKE ?)
        GROUP BY nt.entity_id ORDER BY 2 DESC""", (phrase + '%',)).fetchall()


def lines(db, entity_id):
    return db.execute("""SELECT nt.node_id, n.is_player, o.uid, x.text,
                                t.target_text, t.status, t.rowid
        FROM conversation_node_texts nt
        JOIN occurrences o ON o.id = nt.occurrence_id
        JOIN texts x ON x.sha256 = o.text_sha256
        LEFT JOIN conversation_nodes n
               ON n.entity_id = nt.entity_id AND n.node_id = nt.node_id
        LEFT JOIN translations t
               ON t.occurrence_id = o.id AND t.origin LIKE 'packet:%'
        WHERE nt.entity_id = ?
        ORDER BY nt.node_id, nt.selector""", (entity_id,)).fetchall()


def render(rows, entity_id, before):
    changed = translated = 0
    out = ['# Dil incelemesi — konuşma %d' % entity_id, '',
           'Satırlar konuşma grafiğindeki düğüm sırasına göre dizildi; arşivdeki',
           'fiziksel sıra değildir. Her satır kayıt kimliğinden çekildi.', '',
           'Bakılacaklar: **sen/siz** doğru mu, **terimler** oturmuş mu,',
           'oyuncu seçenekleri yeterince **kısa** mı.', '',
           '`ÖNCE:` satırı varsa o satıra yazım düzeltmesi uygulanmıştır.', '', '---', '']
    for node, is_player, uid, english, turkish, status, rowid in rows:
        if not turkish:
            continue
        translated += 1
        who = 'OYUNCU' if is_player else 'NPC'
        out.append('**%s** · düğüm %s · `%s`' % (who, node, uid))
        out.append('')
        out.append('- EN: %s' % english)
        out.append('- **TR: %s**' % turkish)
        was = before.get(rowid)
        if was and was != turkish:
            changed += 1
            out.append('- ÖNCE: %s' % was)
        if status == 'draft_context_review':
            out.append('- ⚠ model bir belirsizlik bildirdi')
        out.append('')
    out += ['---', '',
            'Çevrilmiş satır: **%d** / %d. Yazım düzeltmesi görmüş: **%d**.'
            % (translated, len(rows), changed)]
    return '\n'.join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--entity', type=int, help='konuşma kimliği')
    parser.add_argument('--find', help='bu İngilizce ifadeyle başlayan satırın konuşmasını bul')
    parser.add_argument('--out', default=str(ROOT / 'out/DIL_INCELEMESI.md'))
    arguments = parser.parse_args()

    db = sqlite3.connect('file:%s?mode=ro' % arguments.db.replace('\\', '/'), uri=True)
    try:
        entity = arguments.entity
        if arguments.find:
            found = find(db, arguments.find)
            print(json.dumps(dict(matches=found), ensure_ascii=False))
            if not found:
                return
            entity = entity or found[0][0]
        if not entity:
            raise SystemExit('--entity ya da --find gerekli')
        rows = lines(db, entity)
        page = render(rows, entity, corrections())
    finally:
        db.close()
    Path(arguments.out).write_text(page, encoding='utf-8')
    print(json.dumps(dict(entity=entity, nodes=len(rows), out=arguments.out), ensure_ascii=False))


if __name__ == '__main__':
    main()
