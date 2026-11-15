"""Build the whole Turkish archive from the translations already in the database.

The pilot patchers each rewrote one string table from a hand-made JSON file.
This one walks every table the database has translations for -- 5,666 of them,
732,263 lines, all inside a single archive -- and hands the finished bodies to
``unrestricted_patch.build_archive``, which does the part that is genuinely
hard: it rewrites the entry table, appends the new payloads, and re-balances
the signed projection with four dummy records so the archive's existing RSA
signature still verifies.

Three rules, and they are the reason this is a separate tool rather than a
loop someone writes once:

* The original English comes from ``backup/swtor_en-us_global_1.tor.orig``.
  The live archive already carries the pilot patch, so reading the source from
  it would translate a translation.
* A translation is only used when the archive's own text still hashes to the
  ``source_text_sha256`` the translation was made against. Anything else is
  stale -- the game was patched under us -- and the English line is kept.
  Stale lines are counted and named in the report, never silently dropped.
* ``build_stb`` refuses a record whose placeholders changed. That refusal is
  kept per table: one bad line fails its own table and leaves the other 5,665
  alone, instead of failing the build at line 400,000.

Nothing here installs anything. The output is a candidate under
``TurkceYama/out``; installing it is ``signature_preserving_patch --apply``'s
job, with the game closed.
"""
import argparse
import hashlib
import json
import re
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

from context_build import DEFAULT_DB, ROOT
from context_rules import protected
from myp import Myp
from signature_audit import read_payload, sha256_file
from signature_preserving_patch import (ARCHIVE, BACKUP, SOURCE_SHA256,
                                        atomic_install, build_stb, parse_stb)
from unrestricted_patch import build_archive

#: The English the translations were made against, never the live archive.
SOURCE = ROOT / 'backup/swtor_en-us_global_1.tor.orig'
CANDIDATE = ROOT / 'out/turkce_tam.tor'
REPORT = ROOT / 'out/turkce_tam.json'

#: Rows worth naming in the report before it stops being a list and starts
#: being a wall. The counts stay exact either way.
NAMED = 40


#: Labels the client draws in capitals. It capitalises them itself, with a
#: table that knows Latin-1 and nothing after it: "Öğreticiler" comes out as
#: "ÖğRETİCİLER" and "Kişisel" as "KIşISEL" (seen in the game, 14 November).
#: Writing the label already capitalised leaves the client nothing to convert,
#: and the capital letters exist in the body font. The database keeps the
#: natural spelling; this is applied only on the way into the archive.
#:
#: Keyed by the table's path suffix. None means every plain label in the
#: table; a set means only those exact translations, for tables that also
#: hold sentences shown in ordinary case. Grown menu by menu, from what is
#: seen on screen -- the archive does not say which widget capitalises.
UPPERCASE_LABELS = {
    'gui/gameoptions.stb': None,
    'gui/preferences.stb': {'Hedefleme', 'Hızlı Erişim Çubuğu', 'Hareket', 'Çeşitli',
                            'Arayüz', 'Sohbet', 'Kamera'},
    'gui/stronghold.stb': {'Kişisel'},
    'gui/wholist.stb': {'Sınıf'},
}


def turkish_upper(text):
    """Capitals the way Turkish writes them: i -> İ and ı -> I."""
    return text.replace('i', 'İ').replace('ı', 'I').upper()


def capitalised_label(path, target):
    """The label in capitals if this table's rule asks for it, else unchanged.

    A text carrying anything the client substitutes or parses -- a variable,
    markup, a format field -- is left alone: capitalising "<<1>>" is harmless
    but capitalising a named field or a tag is not, and none of the labels
    this exists for carry one.
    """
    if not path:
        return target
    for suffix, wanted in UPPERCASE_LABELS.items():
        if path.endswith(suffix):
            if wanted is not None and target not in wanted:
                return target
            tokens = protected(target)
            if any(tokens[k] for k in ('variables', 'printf', 'markup', 'format_fields',
                                       'client_escapes', 'named_fields', 'urls')):
                return target
            if '\n' in target:
                return target
            return turkish_upper(target)
    return target


#: The options of plural-choice variables, in Turkish. A line such as
#: "<<1 [Characters/Character/Characters]>>" makes the client pick one of the
#: slash-separated options by the value of variable 1 (in the English text,
#: three options read as zero/one/many and two as one/other; the client's own
#: rule was not traced). The translation pipeline copies everything inside
#: "<<...>>" verbatim, so the sentence around it was translated and the options
#: stayed English: "0 Güçlendirilmiş Characters", "5 seconds boyunca".
#:
#: The database keeps what the model wrote; the options are rewritten only on
#: the way into the archive, like UPPERCASE_LABELS above. Turkish does not
#: pluralise a noun after a number, so the options usually become one form.
#: Every entry keeps the option count, the order and every "%d"/"$d" of the
#: English, and ``build_stb`` checks exactly that shape.
#:
#: Grown from a survey of all 99 option sets in the translated lines (15
#: November): only noun and unit phrases whose Turkish reads right in every
#: line that carries them. The sets that exist for English agreement ("is/are",
#: "switches/switch", "s/", ...), those needing a case suffix the sentence
#: decides ("$d player/$d players" -> "oyuncunun"), the time abbreviations and
#: "AM/PM" wait for a decision and are not here. An unknown set is left as is.
PLURAL_CHOICES = {
    # ability tooltips, 847 lines: "<<2[...]>> boyunca"
    '%d seconds/%d second/%d seconds': '%d saniye/%d saniye/%d saniye',
    # "500 silah hasarı ile vurur": the rest of the tooltips write bare numbers
    '$d point/$d point/$d points': '$d/$d/$d',
    '/$d character/$d characters': '/$d karakter/$d karakter',
    'now/in $d second/in $d seconds': 'şimdi/$d saniye içinde/$d saniye içinde',
    '/$d social point/$d social points': '/$d sosyal puan/$d sosyal puan',
    '$d Renown Point/$d Renown Points': '$d Ün Puanı/$d Ün Puanı',
    '$d Conquest Point/$d Conquest Points': '$d Fetih Puanı/$d Fetih Puanı',
    '$d Galactic Season Point/$d Galactic Season Points':
        '$d Galaktik Sezon Puanı/$d Galaktik Sezon Puanı',
    '$d PvPSeason Point/$d PvPSeason Points': '$d PvP Sezon Puanı/$d PvP Sezon Puanı',
    '$d credit/$d credits': '$d kredi/$d kredi',
    'credit/credits': 'kredi/kredi',
    '$d second/$d seconds': '$d saniye/$d saniye',
    '$d result/$d results': '$d sonuç/$d sonuç',
    '$d Friend Online/$d Friends Online': '$d Arkadaş Çevrimiçi/$d Arkadaş Çevrimiçi',
    '/Ability/Abilities': '/Yetenek/Yetenek',
    'Achievement/Achievements': 'Başarım/Başarım',
    'Mission/Missions': 'Görev/Görev',
    'Member/Members': 'Üye/Üye',
    'Characters/Character/Characters': 'Karakter/Karakter/Karakter',
    '%d Character Slots/%d Character Slot/%d Character Slots':
        '%d Karakter Yuvası/%d Karakter Yuvası/%d Karakter Yuvası',
    'Probes/Probe/Probes': 'Sonda/Sonda/Sonda',
    'time/times': 'kez/kez',
    'units/unit/units': 'birim/birim/birim',
    '%d units/%d unit/%d units': '%d birim/%d birim/%d birim',
    # durations written out in full
    '$d Days/$d Day/$d Days': '$d Gün/$d Gün/$d Gün',
    '$d Hours/$d Hour/$d Hours': '$d Saat/$d Saat/$d Saat',
    '$d Minutes/$d Minute/$d Minutes': '$d Dakika/$d Dakika/$d Dakika',
    '/$d Day/$d Days': '/$d Gün/$d Gün',
    '/$d Year/$d Years': '/$d Yıl/$d Yıl',
    '< Hour/$d Hour/$d Hours': '< Saat/$d Saat/$d Saat',
    '&lt; 1 Hour/$d Hour/$d Hours': '&lt; 1 Saat/$d Saat/$d Saat',
    '< 1 day/$d day/$d days': '< 1 gün/$d gün/$d gün',
    '/$d day/$d days': '/$d gün/$d gün',
    '/$d hour/$d hours': '/$d saat/$d saat',
    '/$d minute/$d minutes': '/$d dakika/$d dakika',
    '/$d second/$d seconds': '/$d saniye/$d saniye',
}

#: Where the Turkish sentence already names the unit right after the variable
#: ("<<2[...]>> saniyeliğine", 13 lines), the options drop it, or the line
#: would read "5 saniye saniyeliğine". The bare form is the English game's
#: own "%d/%d/%d", which 680 tooltip lines already carry.
PLURAL_CHOICE_UNITS = {
    '%d seconds/%d second/%d seconds': ('saniye', '%d/%d/%d'),
}

PLURAL_CHOICE_TOKEN = re.compile(r'<<(\d+)(\s*)\[([^\]]*)\]>>')


def turkish_plural_choices(target):
    """The text with every known plural-choice option set in Turkish."""
    def swap(match):
        english = match.group(3)
        turkish = PLURAL_CHOICES.get(english)
        if turkish is None:
            return match.group(0)
        unit = PLURAL_CHOICE_UNITS.get(english)
        if unit is not None:
            word, bare = unit
            after = target[match.end():]
            following = after.lstrip()
            if after[:1].isspace() and following[:len(word)].lower() == word:
                turkish = bare
        return '<<%s%s[%s]>>' % (match.group(1), match.group(2), turkish)
    return PLURAL_CHOICE_TOKEN.sub(swap, target)


def archive_text(path, target):
    """What goes into the archive for one translation: the database's text
    with the build-time layers applied."""
    return turkish_plural_choices(capitalised_label(path, target))


def translations_by_table(db):
    """{(sh, ph): {record key: row}} for every table that has translations.

    The key is the record's own ``(k1, k2, variant, flag)``, which is what
    ``parse_stb`` returns and what the database stores, so the two line up
    without a lookup table in between.
    """
    query = '''SELECT a.sh, a.ph, o.k1, o.k2, o.variant, o.flag,
                      o.text_sha256, t.target_text, a.internal_path
               FROM translations t
               JOIN occurrences o ON o.id = t.occurrence_id
               JOIN assets a ON a.id = o.asset_id'''
    tables = defaultdict(dict)
    for sh, ph, k1, k2, variant, flag, text_sha256, target, path in db.execute(query):
        tables[(sh, ph)][(k1, k2, variant, flag)] = dict(
            source_sha256=text_sha256, target=archive_text(path, target))
    return tables


def body_for_table(records, rows, stale, placeholder_failures, key_name):
    """One table's new STB body, or None when nothing in it changed.

    ``rows`` is trimmed to what the archive actually holds and to what still
    matches: ``build_stb`` treats a leftover key as an error, which is right
    when the caller claims the key exists, and wrong here, where the database
    is wider than any one table.
    """
    usable = {}
    for header, key, source in records:
        row = rows.get(key)
        if row is None:
            continue
        text = source.decode('utf-8')
        if hashlib.sha256(source).hexdigest() != row['source_sha256']:
            # the archive moved on since the translation was made
            stale.append(dict(table=key_name, key=list(key)))
            continue
        usable[key] = dict(source=text, target=row['target'])
    if not usable:
        return None
    try:
        body, changes = build_stb(records, usable)
    except ValueError as error:
        # one table's problem: the other 5,665 are untouched
        placeholder_failures.append(dict(table=key_name, error=str(error)[:200]))
        return None
    return body if changes else None


def build(db_path=DEFAULT_DB, source=SOURCE, candidate=CANDIDATE, limit=None,
          level=19):
    started = time.time()
    db = sqlite3.connect('file:%s?mode=ro' % Path(db_path), uri=True)
    try:
        wanted = translations_by_table(db)
    finally:
        db.close()

    archive = Myp(str(source))
    stale, placeholder_failures = [], []
    replacements, missing_tables = {}, []
    lines_written = 0
    try:
        entries = {(e['sh'], e['ph']): e for e in archive.entries}
        for index, (key, rows) in enumerate(sorted(wanted.items())):
            if limit is not None and len(replacements) >= limit:
                break
            name = '%08x:%08x' % key
            entry = entries.get(key)
            if entry is None:
                missing_tables.append(name)
                continue
            records = parse_stb(read_payload(archive, entry))
            body = body_for_table(records, rows, stale, placeholder_failures, name)
            if body is not None:
                replacements[key] = body
                lines_written += sum(1 for _, k, _ in records if k in rows)
    finally:
        archive.f.close()

    if not replacements:
        raise ValueError('nothing to write: no table changed')

    result = build_archive(source, candidate, replacements, level=level)
    report = dict(
        at=time.strftime('%Y-%m-%d %H:%M:%S'),
        seconds=round(time.time() - started, 1),
        source=str(Path(source).resolve()),
        candidate=str(Path(candidate).resolve()),
        tables_with_translations=len(wanted),
        tables_rewritten=len(replacements),
        lines_written=lines_written,
        stale_lines=len(stale),
        stale_sample=stale[:NAMED],
        tables_refused_for_placeholders=len(placeholder_failures),
        refused_sample=placeholder_failures[:NAMED],
        tables_not_in_archive=missing_tables[:NAMED],
        tables_not_in_archive_count=len(missing_tables),
        archive=dict(sha256=result['sha256'],
                     source_sha256=result['source_sha256'],
                     balance_attempts=result['balance_attempts'],
                     signature_preserved=True,
                     in_game_verified=False))
    return report


def install_plan(live_sha, candidate_sha, source_sha=SOURCE_SHA256):
    """What installing this candidate has to do, given what is in the game now.

    Kept apart from doing it so the decision can be tested without a 37 MB
    file and a closed game. The rule: an install always runs from a state that
    can be named. If something else is installed -- the pilot, or an older
    build of this one -- the untouched English goes back first. That is two
    replaces instead of one, and a failure between them leaves the game in
    English rather than in half a patch.
    """
    if live_sha == candidate_sha:
        return []
    if live_sha == source_sha:
        return [('install', source_sha, candidate_sha)]
    return [('restore', live_sha, source_sha),
            ('install', source_sha, candidate_sha)]


def install(candidate=CANDIDATE, expected_sha=None, live=ARCHIVE, backup=BACKUP):
    """Put the built archive into the game. Reversible: see ``restore``."""
    candidate, live, backup = Path(candidate), Path(live), Path(backup)
    if not candidate.exists():
        raise ValueError('no candidate to install: build it first')
    built = sha256_file(candidate)
    if expected_sha is not None and built != expected_sha:
        # the report on disk describes a different file than the one beside it
        raise ValueError('candidate does not match the build report')
    if sha256_file(backup) != SOURCE_SHA256:
        raise ValueError('the saved English archive is not the known original')
    steps = install_plan(sha256_file(live), built)
    for action, current, result in steps:
        atomic_install(backup if action == 'restore' else candidate,
                       current, result, live)
    return dict(status='already_installed' if not steps else 'installed',
                steps=[action for action, _, _ in steps],
                live_sha256=sha256_file(live),
                candidate=str(candidate.resolve()))


def restore(live=ARCHIVE, backup=BACKUP):
    """Put the untouched English archive back."""
    live, backup = Path(live), Path(backup)
    if sha256_file(backup) != SOURCE_SHA256:
        raise ValueError('the saved English archive is not the known original')
    current = sha256_file(live)
    if current == SOURCE_SHA256:
        return dict(status='already_original', live_sha256=current)
    atomic_install(backup, current, SOURCE_SHA256, live)
    return dict(status='restored', live_sha256=sha256_file(live))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--source', default=str(SOURCE),
                        help='the original English archive, never the live one')
    parser.add_argument('--out', default=str(CANDIDATE))
    parser.add_argument('--limit', type=int,
                        help='stop after this many rewritten tables (a smoke test)')
    parser.add_argument('--level', type=int, default=19, help='zstd level')
    parser.add_argument('--report', default=str(REPORT))
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--apply', action='store_true',
                        help='install the candidate that is already built, with the '
                             'game closed; the English archive goes back first if '
                             'something else is installed')
    action.add_argument('--restore', action='store_true',
                        help='put the untouched English archive back')
    arguments = parser.parse_args()
    if arguments.restore:
        print(json.dumps(restore(), ensure_ascii=False, indent=2))
        return
    if arguments.apply:
        saved = None
        path = Path(arguments.report)
        if path.exists():
            saved = json.loads(path.read_text(encoding='utf-8')).get('archive', {}).get('sha256')
        print(json.dumps(install(Path(arguments.out), saved),
                         ensure_ascii=False, indent=2))
        return
    report = build(arguments.db, Path(arguments.source), Path(arguments.out),
                   arguments.limit, arguments.level)
    Path(arguments.report).parent.mkdir(parents=True, exist_ok=True)
    Path(arguments.report).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    summary = dict(report)
    for noisy in ('stale_sample', 'refused_sample', 'tables_not_in_archive'):
        summary.pop(noisy, None)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
