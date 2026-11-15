"""Build a sign-ready term list from the records that are actually translatable.

An unapproved glossary is the largest remaining source of wrong output: the
eligible dialogue alone uses 10,775 distinct capitalised terms and 928 of them
appear twenty times or more, while the glossary holds 26 draft entries and
nothing approved. Without decisions, a translation pass renders the same faction,
planet or rank differently every time it meets it.

Terms are counted, never invented, and each candidate carries where it came
from: how often it occurs, how many distinct records, and which objects name it.
The classification is a grouping aid taken from evidence in the index -- a term
that is also an npc, plc, qst or stg object name is reported as such -- not a
claim about meaning. The Turkish side is left empty on purpose: that is the
reviewer's decision, and this tool does not guess it.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from context_build import DEFAULT_DB, ROOT
from context_query import connect

REPORT = ROOT / 'out/glossary_candidates.json'
PROPOSAL = ROOT / 'out/glossary_proposal.json'

GLOSSARY = ROOT / 'context/glossary.json'
# Sentence-initial words and bare pronouns are capitalised by grammar, not
# because they are terms.
GRAMMAR = frozenset(
    'you your yours the and but for not with that this these those they them their there here when what '
    'who why how its his her hers our ours from have has had was were are been will would could should '
    'can may might must now then than also into over under about after before while because'.split())
# A Star Wars proper noun may continue after a hyphen or an apostrophe, in lower
# case: Esh-kha, Twi'lek, Nem'ro. Cutting it at the punctuation reports a term
# that is not in the text, and drops the real one. A trailing "'s" is possessive
# and is excluded so that "Heta's" does not become a term of its own.
WORD = r"[A-Z][a-z]{2,}(?:[-'’](?!(?:s|re|ve|ll|d|m|t)(?![a-z]))[a-z]{2,})?"
# A hyphenated proper noun may continue in lower case, as "Esh-kha" does.
# Cutting it at the hyphen reports a term that is not in the text.
# A multi-word name may be joined by a lower-case connective, as in "Feast of
# Prosperity" or "Knights of the Eternal Throne". Stopping at the connective
# reports "Feast" and loses the name, so connectives are allowed between the
# capitalised words but never at either end.
JOIN = r'(?:[ -]|[ ](?:of|the|and|for|to|in)(?:[ ]the)?[ ])'
TERM = re.compile(r'\b(%s(?:%s%s){0,3})\b' % (WORD, JOIN, WORD))


# A proposal for the most used terms, to be reacted to rather than produced from
# nothing. Three kinds of entry, and the kind matters more than the wording:
#
#   preserve   a proper noun that stays as it is;
#   translate  a term with one Turkish form that is right everywhere it occurs;
#   decide     a term where a single global form would be wrong, with the reason.
#
# A "decide" entry is the valuable part: fixing one of these globally is how a
# glossary starts producing wrong lines instead of preventing them.
PROPOSALS = {
    # preserved proper nouns: planets, people, species, organisations
    'Jedi': ('preserve', 'Jedi', 'Established in Turkish Star Wars usage.'),
    'Sith': ('preserve', 'Sith', 'Established in Turkish Star Wars usage.'),
    'Voss': ('preserve', 'Voss', 'Planet and the people of it; named by npc, plc and stg objects.'),
    'Gormak': ('preserve', 'Gormak', 'Species on Voss; named by npc, plc and stg objects.'),
    'Esh-kha': ('preserve', 'Esh-kha', 'Species name; keep the hyphen.'),
    'Corellia': ('preserve', 'Corellia', 'Planet.'),
    'Coruscant': ('preserve', 'Coruscant', 'Planet.'),
    'Balmorra': ('preserve', 'Balmorra', 'Planet.'),
    'Nar Shaddaa': ('preserve', 'Nar Shaddaa', 'Planet; two words.'),
    'Taris': ('preserve', 'Taris', 'Planet.'),
    'Alderaan': ('preserve', 'Alderaan', 'Planet.'),
    'Makeb': ('preserve', 'Makeb', 'Planet.'),
    'Hoth': ('preserve', 'Hoth', 'Planet.'),
    'Tatooine': ('preserve', 'Tatooine', 'Planet.'),
    'Belsavis': ('preserve', 'Belsavis', 'Planet.'),
    'Zakuul': ('preserve', 'Zakuul', 'Planet.'),
    'Dromund Kaas': ('preserve', 'Dromund Kaas', 'Planet; two words.'),
    'Malgus': ('preserve', 'Malgus', 'Person.'),
    'Arcann': ('preserve', 'Arcann', 'Person.'),
    'Revan': ('preserve', 'Revan', 'Person.'),
    'Blizz': ('preserve', 'Blizz', 'Companion.'),
    'Baras': ('preserve', 'Baras', 'Person.'),
    'Theron': ('preserve', 'Theron', 'Person.'),
    'Czerka': ('preserve', 'Czerka', 'Corporation.'),
    'Padawan': ('preserve', 'Padawan', 'Established Star Wars term.'),
    # one Turkish form that holds everywhere
    'Republic': ('translate', 'Cumhuriyet', 'Faction name; already a draft entry.'),
    'Empire': ('translate', 'İmparatorluk', 'Faction name; already a draft entry.'),
    'Emperor': ('translate', 'İmparator', 'Title of the Sith Emperor.'),
    'Alliance': ('translate', 'İttifak', 'The player organisation of the expansion arc.'),
    'Dark Council': ('translate', 'Karanlık Konsey', 'Institution; both words translate.'),
    'Lieutenant': ('translate', 'Teğmen', 'Military rank only in this corpus.'),
    'Major': ('translate', 'Binbaşı', 'Military rank only in this corpus.'),
    'Sergeant': ('translate', 'Çavuş', 'Military rank only in this corpus.'),
    'General': ('translate', 'General', 'Rank; Turkish uses the same word.'),
    'Commander': ('translate', 'Komutan', 'Works both as rank and as the player title.'),
    # a single form would be wrong: the reason is the point
    'Imperial': ('decide', None, 'Adjective and noun in the same corpus: "Imperial fleet" wants '
                                 'İmparatorluk as a modifier, "the Imperials" wants a noun. One '
                                 'global form makes one of the two wrong.'),
    'Imperials': ('decide', None, 'Plural noun; decide together with Imperial, and with the Turkish '
                                  'plural suffix.'),
    'Force': ('decide', None, 'The Star Wars concept is Güç, but the same word occurs as an ordinary '
                              'noun and verb ("the force of the blast", "forced"). Only the concept '
                              'may be fixed.'),
    'Master': ('decide', None, 'Three different things: a Jedi title, an apprentice\'s master, and a '
                               'literal owner. A single Turkish word mistranslates two of them.'),
    'Master Jedi': ('decide', None, 'A form of address ("Master Jedi, I owe you my life!"), not the '
                                    'Jedi Master rank. Decide the address form separately.'),
    'Captain': ('decide', None, 'Military rank (Yüzbaşı) and ship captain (Kaptan) both occur. '
                                'Fixing one form breaks the other.'),
    'Imps': ('decide', None, 'Soldier slang for Imperials. Needs a register decision, not a literal one.'),
    'Hutt': ('decide', None, 'Species name; keep Hutt, but decide how the Turkish plural and case '
                             'suffixes attach (Hutt\'lar, Hutt\'un).'),
    'Hutts': ('decide', None, 'Plural of Hutt; decide together with it.'),
    'Mandalorian': ('decide', None, 'Both Mandalorian and Mandaloryalı are in Turkish use. Pick one '
                                    'and apply it to the plural too.'),
    'Mandalorians': ('decide', None, 'Plural; decide together with Mandalorian.'),
    'Havoc Squad': ('decide', None, 'A unit name: preserve it or translate it (Havoc Takımı). Either '
                                    'is defensible, so it is a decision.'),
    'Flirt': ('decide', None, 'Occurs both as the bracketed choice marker [Flirt], already drafted, '
                              'and as an ordinary word ("Flirting"). Decide the two separately.'),
    'Refuse': ('decide', None, 'Same as Flirt: a choice marker and an ordinary verb.'),
    'Attack': ('decide', None, 'A game term ("Melee Attack") and an ordinary noun. Decide the game '
                               'term first.'),
}


def candidates(db_path=DEFAULT_DB, min_uses=20, out=None):
    db = connect(db_path)
    try:
        db.execute('PRAGMA cache_size=-262144')
        db.execute('PRAGMA mmap_size=4294967296')
        db.execute("""CREATE TEMP TABLE eligible AS
            SELECT DISTINCT o.id, o.text_sha256 FROM occurrences o
            JOIN ref_occurrences l ON l.occurrence_id=o.id JOIN string_refs r ON r.id=l.ref_id
            JOIN entities e ON e.id=r.entity_id WHERE o.byte_length>0 AND e.namespace='cnv'""")
        uses, records = Counter(), defaultdict(set)
        for row in db.execute('SELECT e.id,t.text FROM eligible e JOIN texts t ON t.sha256=e.text_sha256'):
            # a substituted variable is not a term
            body = re.sub(r'<<[^>]*>>', ' ', row['text'])
            # drop the first word of each sentence: its capital is grammatical
            body = re.sub(r'(^|[.!?]\s+)([A-Z])', lambda m: m.group(1) + m.group(2).lower(), body)
            for match in TERM.finditer(body):
                term = match.group(1)
                if term.lower() in GRAMMAR:
                    continue
                uses[term] += 1
                records[term].add(row['id'])
        # an object of the same name is evidence of what kind of thing it is
        kinds = defaultdict(set)
        for row in db.execute("SELECT fqn,namespace FROM entities WHERE namespace IN ('npc','plc','qst','stg')"):
            leaf = row['fqn'].rsplit('.', 1)[-1].replace('_', ' ')
            kinds[leaf.title()].add(row['namespace'])
        existing = json.loads(GLOSSARY.read_text(encoding='utf-8'))
        known = {entry['source'] for entry in existing['entries']}
        rows = []
        for term, count in uses.most_common():
            if count < min_uses:
                continue
            rows.append(dict(source=term, target=None, status='needs_decision',
                             uses=count, distinct_records=len(records[term]),
                             named_by_object_namespaces=sorted(kinds.get(term, ())),
                             already_in_glossary=term in known,
                             evidence='Counted in the eligible dialogue records of this index'))
        document = dict(schema='glossary_decisions', reviewer=None, date=None,
                        min_uses=min_uses,
                        instructions=['Set reviewer and date, then fill target for each term you decide.',
                                      'Leave target empty and status needs_decision for anything you are not '
                                      'deciding yet; only entries with a target are imported.',
                                      'status becomes approved for a decision you want enforced, or draft for '
                                      'a proposal that context may override.',
                                      'A term that should stay in English is a decision too: write it '
                                      'unchanged as the target.',
                                      'Then run: python tools/glossary_candidates.py --import <this file>'],
                        terms=len(rows),
                        distinct_capitalised_terms_seen=len(uses),
                        glossary_now=dict(entries=len(existing['entries']),
                                          approved=sum(1 for e in existing['entries']
                                                       if e['status'] == 'approved')),
                        note='The Turkish side is deliberately empty. Counting a term is evidence; choosing '
                             'its Turkish is a decision this tool does not make.',
                        decisions=rows)
        Path(out or REPORT).write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n',
                                       encoding='utf-8')
        print(json.dumps({k: v for k, v in document.items() if k != 'decisions'}, indent=2, ensure_ascii=True))
        for row in rows[:30]:
            print('  %-26s %6d uses  %5d records  %s' % (row['source'], row['uses'], row['distinct_records'],
                                                         ','.join(row['named_by_object_namespaces'])))
        return document
    finally:
        db.close()


def propose_top(db_path=DEFAULT_DB, count=50, out=None):
    """Attach the proposal to the measured terms, unsigned, for a reviewer."""
    import tempfile
    scratch = Path(tempfile.gettempdir()) / 'swtor_glossary_ranking.json'
    try:
        measured = candidates(db_path=db_path, min_uses=1, out=scratch)
    finally:
        scratch.unlink(missing_ok=True)
    decided = {entry['source']: entry
                for entry in json.loads(GLOSSARY.read_text(encoding='utf-8'))['entries']}
    rows = []
    for decision in measured['decisions'][:count]:
        entry = decided.get(decision['source'])
        if entry is not None:
            kind = ('conditional' if entry.get('variants')
                    else 'not_a_term' if entry['status'] == 'not_a_glossary_term'
                    else 'preserve' if entry.get('target') == entry['source'] else 'translate')
            rows.append(dict(decision, proposed_kind=kind,
                             target=entry.get('target'),
                             variants=entry.get('variants'),
                             status='already_decided',
                             reason='%s (karar: %s, %s)' % (entry['note'], entry.get('decided_by', '?'),
                                                            entry.get('decided_on', '?'))))
            continue
        kind, target, why = PROPOSALS.get(
            decision['source'],
            ('decide', None, 'Bu terim için henüz öneri yazılmadı; kullanım sayısı ve nesne kanıtı '
                             'listede duruyor, karar verilmedi.'))
        rows.append(dict(decision, proposed_kind=kind, target=target,
                         status='draft' if target else 'needs_decision', reason=why))
    document = dict(measured, decisions=rows, terms=len(rows),
                    proposal_note='Each entry is a proposal to react to, not a decision. Entries of kind '
                                  '"decide" carry no target on purpose: one global form would be wrong, and '
                                  'the reason says why. Nothing is imported until reviewer and date are set.',
                    proposed_kinds={kind: sum(1 for r in rows if r['proposed_kind'] == kind)
                                    for kind in ('preserve', 'translate', 'decide')},
                    share_among_recurring_terms=round(
                        100 * sum(r['uses'] for r in rows)
                        / max(1, sum(d['uses'] for d in measured['decisions'] if d['uses'] >= 20)), 1),
                    share_among_all_capitalised_words=round(
                        100 * sum(r['uses'] for r in rows)
                        / max(1, sum(d['uses'] for d in measured['decisions'])), 1),
                    denominator_note='share_among_recurring_terms counts only terms used at least 20 times, '
                                     'which is the reviewable set; share_among_all_capitalised_words also '
                                     'counts the one-off tail and is therefore always the smaller number.')
    Path(out or PROPOSAL).write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in document.items() if k != 'decisions'}, indent=2, ensure_ascii=True))
    for row in rows:
        print('  %-9s %-22s %6d  %s' % (row['proposed_kind'], row['source'], row['uses'],
                                        row['target'] or row['reason'][:62]))
    return document


def import_decisions(decision_file, apply=False):
    document = json.loads(open(decision_file, encoding='utf-8').read())
    reviewer = (document.get('reviewer') or '').strip()
    date = (document.get('date') or '').strip()
    if not reviewer or reviewer.casefold() in ('todo', 'reviewer', 'none'):
        raise ValueError('Fill in reviewer before importing: a glossary decision records who made it')
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', date):
        raise ValueError('date must be an ISO day, for example 2026-11-04')
    decided = [d for d in document.get('decisions', []) if (d.get('target') or '').strip()]
    if not decided:
        raise ValueError('No decision carries a target; nothing to import')
    glossary = json.loads(GLOSSARY.read_text(encoding='utf-8'))
    by_source = {entry['source']: entry for entry in glossary['entries']}
    for decision in decided:
        status = decision.get('status', 'draft')
        if status not in ('approved', 'draft'):
            raise ValueError('status must be approved or draft for ' + decision['source'])
        entry = by_source.setdefault(decision['source'], dict(source=decision['source']))
        entry.update(target=decision['target'].strip(), status=status,
                     note='Decided by %s on %s; %d uses in the eligible dialogue of this index.'
                          % (reviewer, date, decision.get('uses', 0)))
    glossary['entries'] = sorted(by_source.values(), key=lambda e: e['source'].casefold())
    glossary['version'] = glossary.get('version', 1) + 1
    if apply:
        GLOSSARY.write_text(json.dumps(glossary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(dict(applied=apply, decisions_imported=len(decided),
                          glossary_entries=len(glossary['entries']),
                          approved=sum(1 for e in glossary['entries'] if e['status'] == 'approved')),
                     indent=2, ensure_ascii=True))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--min-uses', type=int, default=20)
    parser.add_argument('--propose-top', type=int, metavar='N')
    parser.add_argument('--import', dest='decisions')
    parser.add_argument('--apply', action='store_true')
    arguments = parser.parse_args()
    if arguments.decisions:
        import_decisions(arguments.decisions, apply=arguments.apply)
    elif arguments.propose_top:
        propose_top(count=arguments.propose_top)
    else:
        candidates(min_uses=arguments.min_uses)
