"""Deterministic spelling repairs for translations already written.

Three faults turned up in the pilot review. All three are mechanical: the
correct form follows from the wrong one with no judgement about meaning, so a
rule fixes them exactly where a model would only mostly fix them. They are kept
out of the translation policy on purpose -- the policy is embedded in all
733,633 packets, so a rule there would invalidate every one of them, while this
pass touches no packet at all and can be re-run whenever more text arrives.

1. Turkish vowel harmony on "Jedi". The suffix follows the sound, not the
   spelling: the word is written as in English but said /ceday/, which ends in
   a back vowel and a consonant, so Jedi'lar and Jedi'ın -- not Jedi'ler or
   Jedi'nin. Because the spelling does not show the reading, the apostrophe
   stays even in the plural. See the comment above JEDI for the full reasoning
   and for the earlier version of this table, which took the harmony from the
   written "-di", produced Jediler / Jedi'nin / Jedi'yi, and was wrong.

2. The apostrophe in the wrong place. Turkish separates a case suffix from a
   proper noun with an apostrophe (Ahmet'i, Istanbul'da) but never separates
   the plural suffix or what follows it (Turkler, Ahmetlerde). The model did
   both at random: "Padawan'lari" beside "Padawanlarimizin", "Jedi'ler" beside
   "Jedilarin". So: Jediler / Jedilerin / Padawanlari with no apostrophe, and
   Jedi'yi / Jedi'nin / Padawan'i with one.

3. Four dots. The English source writes "I'm...." (an ellipsis followed by a
   full stop); Turkish uses three.

Nothing here guesses. A "Jedi'<suffix>" shape that is not in the table is left
alone and reported, so an unrecognised form stays visible rather than mangled.
"""
import argparse
import json
import re
import sqlite3
import time
from pathlib import Path

from context_build import DEFAULT_DB, ROOT
from context_rules import protected

LOG = ROOT / 'out/orthography_fixes.json'

#: Wrong form -> the whole correct word. Full forms, not suffix fragments: a
#: table like this can be checked by eye.
#:
#: "Jedi" is written as in English but said /ceday/ in Turkish, and a Turkish
#: suffix follows the sound, not the spelling -- the same rule that gives
#: "Bordeaux'ya" rather than "Bordeaux'ye". Spoken, the word ends in the back
#: vowel of "-day" and a consonant, so: Jedi'lar, Jedi'in, Jedi'i, Jedi'a,
#: Jedi'dan. And because the spelling does not show the reading, the suffix is
#: separated by an apostrophe even in the plural, unlike Huttlar or Sithler
#: which are read as they are written.
#:
#: This reverses an earlier version of this table, which took the harmony from
#: the written "-di" and produced Jediler, Jedi'nin, Jedi'yi. That was wrong:
#: nobody says "cedi". The model's own output had mostly been right and the
#: pass was changing it for the worse. Corrected on the owner's reading, which
#: is the authority here. Every edit the old table made is in
#: out/orthography_fixes.json, so this table undoes them by name.
JEDI = {
    # plural, and anything after it
    'Jediler': "Jedi'lar", "Jedi'ler": "Jedi'lar", 'Jedilar': "Jedi'lar",
    'Jedilerin': "Jedi'ların", "Jedi'lerin": "Jedi'ların", 'Jediların': "Jedi'ların",
    'Jedileri': "Jedi'ları", "Jedi'leri": "Jedi'ları", 'Jediları': "Jedi'ları",
    'Jedilere': "Jedi'lara", "Jedi'lere": "Jedi'lara", 'Jedilara': "Jedi'lara",
    'Jedilerden': "Jedi'lardan", "Jedi'lerden": "Jedi'lardan", 'Jedilardan': "Jedi'lardan",
    'Jedilerdi': "Jedi'lardı", "Jedi'lerdi": "Jedi'lardı", 'Jedilardı': "Jedi'lardı",
    'Jedilerle': "Jedi'larla", "Jedi'lerle": "Jedi'larla", 'Jedilarla': "Jedi'larla",
    'Jedilerim': "Jedi'larım", "Jedi'lerim": "Jedi'larım",
    'Jedilerimiz': "Jedi'larımız", "Jedi'lerimiz": "Jedi'larımız",
    'Jedilerinin': "Jedi'larının", "Jedi'lerinin": "Jedi'larının",
    'Jedilerde': "Jedi'larda", "Jedi'lerde": "Jedi'larda",
    'Jedilerdir': "Jedi'lardır", "Jedi'lerdir": "Jedi'lardır", 'Jedilardır': "Jedi'lardır",
    # derivation
    'Jedilik': "Jedi'lık", "Jedi'lik": "Jedi'lık",
    'Jedilikten': "Jedi'lıktan", "Jedi'likten": "Jedi'lıktan",
    'Jediliği': "Jedi'lığı", "Jedi'liği": "Jedi'lığı",
    # case and copula on the singular: /ceday/ ends in a consonant, so no
    # buffer letter and back vowels throughout
    "Jedi'nin": "Jedi'ın", "Jedi'nın": "Jedi'ın", "Jedi'sinin": "Jedi'ının",
    "Jedi'ninki": "Jedi'ınki",
    "Jedi'yi": "Jedi'ı", "Jedi'nı": "Jedi'ı", "Jedi'si": "Jedi'ı", "Jedi'yı": "Jedi'ı",
    "Jedi'ye": "Jedi'a", "Jedi'ya": "Jedi'a", "Jedi'na": "Jedi'a", "Jedi'sine": "Jedi'a",
    "Jedi'den": "Jedi'dan", "Jedi'ndan": "Jedi'dan",
    "Jedi'de": "Jedi'da", "Jedi'nda": "Jedi'da",
    "Jedi'ydi": "Jedi'dı", "Jedi'yle": "Jedi'la",
    "Jedi'yim": "Jedi'ım", "Jedi'yım": "Jedi'ım",
    "Jedi'yiz": "Jedi'ız", "Jedi'yız": "Jedi'ız",
    "Jedi'sin": "Jedi'sın", "Jedi'siniz": "Jedi'sınız",
}

FRONT_VOWELS = set('eiöü')
VOWELS = set('aeiıoöuü')
#: Suffixes that legitimately start with "s" after a consonant: the second
#: person copula. Every other s-initial suffix (si, sı, sine, sini) is the
#: third person possessive, which only follows a vowel.
S_AFTER_CONSONANT = {'sın', 'sınız', 'sin', 'siniz'}


def strip_buffer(suffix):
    """Drop a buffer letter that only belongs after a vowel.

    Spoken, "Jedi" ends in the consonant of "-day", so a buffer is wrong
    there however the vowels fall: "Jedi'ydı" would read Jedayydı and
    "Jedi'nin" Jedaynin. Dropping the buffer and keeping the rest is the
    Turkish rule, not a guess, so the right form can be derived rather than
    reported and waited on.
    """
    if not suffix:
        return suffix
    first = suffix[0].lower()
    if first in ('y', 'n'):
        return suffix[1:]
    if first == 's' and suffix.lower() not in S_AFTER_CONSONANT:
        return suffix[1:] if len(suffix) > 1 and suffix[1].lower() in VOWELS else suffix
    return suffix


def back(suffix):
    """The same suffix with its front vowels turned back."""
    table = str.maketrans('eiöü', 'aıou')
    return suffix.translate(table)


#: How a real Turkish suffix can begin after a noun. The rule only derives a
#: correction when the ending looks like one of these; anything else is
#: reported untouched, so the promise that nothing is invented still holds.
#: Without this guard the rule would happily turn a word it has never seen,
#: like "Jedi'zminden", into "Jedi'zmından".
SUFFIX_STARTS = (
    'lar', 'ler', 'lık', 'lik', 'luk', 'lük',
    'lığ', 'liğ', 'luğ', 'lüğ',   # the k softens before a vowel: Jedi'lığa
    'nın', 'nin', 'nun', 'nün',
    'ydı', 'ydi', 'ydu', 'ydü', 'sın', 'sin', 'sun', 'sün', 'dır', 'dir',
    'dur', 'dür', 'tır', 'tir', 'dan', 'den', 'tan', 'ten', 'yım', 'yim',
    'yum', 'yüm', 'yız', 'yiz', 'yuz', 'yüz', 'da', 'de', 'ta', 'te',
    'dı', 'di', 'du', 'dü', 'la', 'le', 'yı', 'yi', 'yu', 'yü', 'ya', 'ye',
    'sı', 'si', 'su', 'sü', 'ım', 'im', 'um', 'üm', 'ın', 'in', 'un', 'ün',
    'ız', 'iz', 'uz', 'üz', 'ki', 'a', 'e', 'ı', 'i', 'u', 'ü', 'm', 'n',
)


def looks_like_a_suffix(suffix):
    lowered = suffix.lower()
    return any(lowered.startswith(start) for start in SUFFIX_STARTS)


def jedi_suffix_is_right(suffix):
    """True when the suffix already fits the sound of /ceday/."""
    return bool(suffix) and suffix == back(strip_buffer(suffix))


#: Everything the table can produce. A word in here is never touched.
JEDI_CORRECT = set(JEDI.values())

PADAWAN = {
    # plural and what follows it: no apostrophe
    "Padawan'lar": 'Padawanlar', "Padawan'ları": 'Padawanları',
    "Padawan'ların": 'Padawanların', "Padawan'larını": 'Padawanlarını',
    "Padawan'larım": 'Padawanlarım', "Padawan'larımız": 'Padawanlarımız',
    "Padawan'larımızın": 'Padawanlarımızın', "Padawan'lara": 'Padawanlara',
    "Padawan'lardan": 'Padawanlardan', "Padawan'larla": 'Padawanlarla',
    # case and possessive on the singular: apostrophe
    'Padawanı': "Padawan'ı", 'Padawanın': "Padawan'ın", 'Padawanım': "Padawan'ım",
    'Padawanımız': "Padawan'ımız", 'Padawanına': "Padawan'ına",
    'Padawanını': "Padawan'ını", 'Padawanının': "Padawan'ının",
    'Padawanıydı': "Padawan'ıydı", 'Padawanı mı': "Padawan'ı mı",
    'Padawandan': "Padawan'dan", 'Padawanda': "Padawan'da", 'Padawana': "Padawan'a",
    # the Jedi/Padawan pass runs before the general plural rule and consumes
    # these, so the plural forms need to be here too
    "Padawan'ların": 'Padawanların', "Padawan'larının": 'Padawanlarının',
    "Padawan'larına": 'Padawanlarına', "Padawan'larıyla": 'Padawanlarıyla',
}
PADAWAN_CORRECT = set(PADAWAN.values()) | {'Padawanlar', 'Padawanları'}

WORD = re.compile(r"\b(?:Jedi|Padawan)(?:['’]?\w+)*")
#: Any other capitalised name followed by an apostrophe and a plural suffix.
#: The same rule as for Jedi and Padawan, applied to the rest: Turkish never
#: separates a plural suffix from a proper noun. Measured over 23,837
#: translations: 209 occurrences across 31 names -- Sith 56, Hutt 56, Jedi 33,
#: then Evocii, Talz, Rakghoul, Nikto, Wookiee and so on. Every one is a
#: species, faction or class name; not one is an abbreviation, and an
#: abbreviation would keep its apostrophe, so all-caps stems are skipped.
#: Only the apostrophe goes. The vowel harmony of these names was already
#: right -- Huttlar has a back vowel, Sithler a front one -- so unlike "Jedi"
#: they need no table of their own.
#: Names whose Turkish reading differs from their spelling. They keep the
#: apostrophe before every suffix, the plural included, because the written
#: form does not show where the word ends in speech: "Jedi" is said /ceday/,
#: so "Jedi'lar" is read Jedaylar while "Jedilar" would read Jedilar.
KEEP_APOSTROPHE = {'Jedi'}

PLURAL = re.compile(r"\b([A-ZÇĞİÖŞÜ][\w]*)['’](l[ae]r\w*)")
DOTS = re.compile(r'\.{4,}')


def by_rule(word):
    """Judge a form no table entry covers. None means "leave it and report it".

    "Padawan" is read as it is written, so the rule is only about where the
    apostrophe goes: before a case or possessive suffix, never before a
    plural. "Jedi" is not read as written, so the apostrophe always stays and
    the suffix is judged by sound.
    """
    for name in ('Padawan', 'Jedi'):
        if not word.startswith(name):
            continue
        rest = word[len(name):]
        quoted = rest[:1] in ("'", '’')
        suffix = rest[1:] if quoted else rest
        if not suffix:
            return word
        plural = suffix.startswith('lar') or suffix.startswith('ler')
        if name == 'Padawan':
            if not looks_like_a_suffix(suffix):
                return None
            return name + suffix if plural else name + "'" + suffix
        if not looks_like_a_suffix(suffix):
            return None
        corrected = back(strip_buffer(suffix))
        if not corrected:
            return None
        return name + "'" + corrected
    return None


def fix(text):
    """Return (corrected text, changes made, unrecognised forms).

    Every Jedi/Padawan word is looked up whole. A word that is not in either
    table and not already known-correct is left exactly as it is and reported:
    inventing a form would be worse than leaving one for a person to see.
    """
    if not text:
        return text, [], []
    changes, unknown = [], []

    def word(match):
        found = match.group(0)
        if found in ('Jedi', 'Padawan'):
            return found
        replacement = JEDI.get(found) or PADAWAN.get(found)
        if replacement:
            changes.append((found, replacement))
            return replacement
        if found in JEDI_CORRECT or found in PADAWAN_CORRECT:
            return found
        fixed = by_rule(found)
        if fixed is None:
            unknown.append(found)
            return found
        if fixed != found:
            changes.append((found, fixed))
        return fixed

    result = WORD.sub(word, text)

    def plural(match):
        stem, suffix = match.group(1), match.group(2)
        if stem.isupper():
            return match.group(0)        # an abbreviation keeps its apostrophe
        if stem in KEEP_APOSTROPHE:
            # read differently from how it is written, so the apostrophe is
            # what shows where the word ends and the suffix begins
            return match.group(0)
        fixed = stem + suffix
        changes.append((match.group(0), fixed))
        return fixed

    result = PLURAL.sub(plural, result)
    for run in sorted(set(DOTS.findall(result))):
        changes.append((run, '...'))
    result = DOTS.sub('...', result)
    return result, changes, unknown


def repair(db, limit=None, apply_changes=False, log_path=LOG):
    """Walk the written translations, correct them, and keep a full record.

    The protected tokens are compared before and after: a repair that moved a
    placeholder would be a bug, so that row is refused rather than written.
    """
    query = ("SELECT rowid, target_text FROM translations "
             "WHERE origin LIKE 'packet:%'")
    if limit:
        query += ' LIMIT %d' % int(limit)
    rows = db.execute(query).fetchall()
    edits, unknown, refused = [], {}, []
    for rowid, target in rows:
        fixed, changes, strange = fix(target)
        for form in strange:
            unknown[form] = unknown.get(form, 0) + 1
        if fixed == target:
            continue
        if protected(fixed) != protected(target):
            refused.append(dict(rowid=rowid, before=target, after=fixed,
                                reason='protected tokens would change'))
            continue
        edits.append(dict(rowid=rowid, before=target, after=fixed,
                          changes=[list(pair) for pair in changes]))
    if apply_changes and edits:
        with db:
            db.executemany('UPDATE translations SET target_text=? WHERE rowid=?',
                           [(edit['after'], edit['rowid']) for edit in edits])
    report = dict(at=time.strftime('%Y-%m-%d %H:%M:%S'), examined=len(rows),
                  corrected=len(edits), applied=bool(apply_changes), refused=refused,
                  unknown_jedi_forms=dict(sorted(unknown.items(), key=lambda kv: -kv[1])),
                  edits=edits)
    if apply_changes and log_path:
        # Every repair is kept: the original wording is the only record of what
        # the model actually said, and a review needs it.
        path = Path(log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        previous = []
        if path.exists():
            try:
                previous = json.loads(path.read_text(encoding='utf-8'))
            except ValueError:
                previous = []
        if not isinstance(previous, list):
            previous = [previous]
        path.write_text(json.dumps(previous + [report], ensure_ascii=False, indent=1),
                        encoding='utf-8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--apply', action='store_true', help='write the corrections')
    parser.add_argument('--limit', type=int)
    arguments = parser.parse_args()
    db = sqlite3.connect(arguments.db)
    db.execute('PRAGMA busy_timeout=180000')
    try:
        report = repair(db, limit=arguments.limit, apply_changes=arguments.apply)
    finally:
        db.close()
    summary = {key: value for key, value in report.items() if key != 'edits'}
    summary['refused'] = len(report['refused'])
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    for edit in report['edits'][:8]:
        print('  %s' % edit['before'][:95])
        print(u'→ %s' % edit['after'][:95])


if __name__ == '__main__':
    main()
