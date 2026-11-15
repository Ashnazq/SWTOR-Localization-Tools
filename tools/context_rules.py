"""Translation invariants shared by indexing, packets and response validation."""
from collections import Counter
import hashlib
import json
import re


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


# String-table variant letters, established from the shipped data rather than
# assumed: of 50,954 player-choice nodes carrying both letters, 'A' is the
# longer text in 49,961 (mean 56.5 vs 21.0 characters) and 'P' carries the
# bracketed choice markers ("[Flirt]", "[Lie]") 3.4x as often, while 99.998% of
# NPC lines exist only as 'A'. 'A' is therefore the spoken line and 'P' the
# short on-screen label of a player response.
#
# The split is not uniform across conversation types, and assuming it is would
# be the same over-generalisation in reverse. Per conversation type (field
# 0x53812581), player responses carrying both letters: type 1, 50,909 of 61,819;
# type 2, 45 of 6,206; type 3, none of 377. Where no 'P' exists the single 'A'
# text is itself what the choice UI shows, which is why its leading-bracket rate
# rises from 0.5% (type 1, with a separate label) to 15.7% (type 2) and 26.3%
# (type 3), and why its mean length falls to 35.7 characters in type 3. Such a
# text therefore carries the on-screen length budget as well.
VARIANT_ROLES = {
    'A': ('spoken_line', 'The line the character speaks; written as speech.'),
    'P': ('player_choice_label', 'Short on-screen label of a player response; keep it short and '
                                 'keep any bracketed marker such as [Flirt].'),
}
VARIANT_EVIDENCE = ('50,954 player nodes carry both letters: A is longer in 49,961 (mean 56.5 vs 21.0 '
                    'characters), P carries bracketed choice markers 3.4x as often, and 99.998% of NPC '
                    'lines have only A.')
LABEL_PAIRINGS = {
    'separate_label': 'A separate P variant carries the on-screen label, so this text is spoken only.',
    'label_is_this_text': 'No separate P variant exists, so this text is both the on-screen choice label '
                          'and the spoken line: keep it short and keep any bracketed marker.',
    'not_a_player_response': 'Not a player response, so no choice label applies.',
}


def variant_role(variant, dialogue=False):
    """Name what a string-table variant letter is for, or report it as unknown.

    The spoken-line/choice-label meanings were measured on conversation nodes,
    so they are only asserted for a record that a dialogue graph reaches.
    """
    letter = chr(variant) if isinstance(variant, int) else variant
    if not dialogue:
        role = 'primary_variant' if letter == 'A' else 'secondary_variant'
        return dict(letter=letter, role=role,
                    note='Outside a dialogue graph only the row order is known: '
                         "'A' is the key's primary row and another letter is an additional row.",
                    evidence='none')
    role, note = VARIANT_ROLES.get(letter, ('unknown_variant_letter',
                                            'Meaning not established for this letter; treat it as a separate text.'))
    return dict(letter=letter, role=role, note=note,
                evidence=VARIANT_EVIDENCE if role != 'unknown_variant_letter' else 'none')


def label_pairing(letters, is_player_response):
    """Say whether a player response has a separate on-screen label or not."""
    if not is_player_response:
        name = 'not_a_player_response'
    elif 'P' in letters:
        name = 'separate_label'
    else:
        name = 'label_is_this_text'
    return dict(pairing=name, note=LABEL_PAIRINGS[name], letters_present=sorted(letters))


def glossary_matches(entries, text):
    """Entries whose term occurs in this text, as a whole word.

    A substring match fires "Force" on "forced" and "Master" on "Grandmaster",
    which turns the glossary into noise exactly where the term is contested, so
    the term has to stand as its own word.
    """
    found = []
    for entry in entries:
        pattern = r'(?<![A-Za-z])%s(?![A-Za-z])' % re.escape(entry['source'])
        if re.search(pattern, text, re.IGNORECASE):
            found.append(entry)
    return found


def glossary_targets(entry):
    """Every Turkish form an entry offers, with the condition each one needs."""
    if entry.get('variants'):
        return [dict(when=variant.get('when'), target=variant.get('target'),
                     example=variant.get('example')) for variant in entry['variants']]
    return [dict(when=None, target=entry.get('target'), example=None)]


def protected(text):
    variables, spans = [], []
    start, depth, i = None, 0, 0
    while i < len(text) - 1:
        pair = text[i:i + 2]
        if pair == '<<':
            if depth == 0:
                start = i
            depth += 1
            i += 2
        elif pair == '>>' and depth:
            depth -= 1
            i += 2
            if depth == 0:
                variables.append(text[start:i])
                spans.append((start, i))
        else:
            i += 1
    masked = list(text)
    for a, b in spans:
        masked[a:b] = [' '] * (b - a)
    remainder = ''.join(masked)
    return {
        'variables': variables,
        # No space in the flag set. C allows "% d", but in this game's text a
        # space after % is always a literal percent sign followed by a word:
        # "30% and ..." was being read as the token "% a". Measured over every
        # record containing %, dropping the space flag corrects 2,590 records
        # and loses nothing -- all 15 remaining candidates were literal percents
        # after a variable, such as "<<1>>% chance".
        'printf': re.findall(r'%(?:[1-9][0-9]*\$)?[-+#0]*[0-9]*(?:\.[0-9]+)?[sdifuoxXeEgGc]', remainder),
        'markup': re.findall(r'</?[A-Za-z][^<>]*>', remainder),
        'format_fields': re.findall(r'\{(?:[0-9]+|[A-Za-z_]\w*)(?::[^{}]*)?\}', remainder),
        # Client escapes such as "$Q<<1>>$Q" (quoting) and "$Rusage:...$R/bug"
        # (line break) and named fields such as "(%questName)" are substituted
        # by the client, so a translation must repeat them exactly.
        'client_escapes': re.findall(r'\$[A-Z]', remainder),
        'named_fields': re.findall(r'%[A-Za-z_][A-Za-z0-9_]{1,40}%?', remainder),
        # 22 texts put a support address inside a sentence that does need
        # translating, so the address is a token and the sentence is not.
        'urls': re.findall(r"(?:https?://|www\.)[^\s<>\"']+", remainder),
        'newlines': text.count('\n'),
        'unbalanced_variable_markup': bool(depth),
    }


def match_trailing_newlines(source, target):
    """Give the translation the source's trailing newlines, and no others.

    A newline at the end of a string is layout, not language: the game needs
    the line to end the way the English does, and the model reliably drops it.
    Measured 10 November: of 1,574 translations refused for changing the
    newline count, 999 had newlines only at the very end of the source --
    correct Turkish, thrown away over a character that carries no meaning.
    Putting it back is not a guess about content; it is copying the source's
    own ending.

    Newlines inside the text are left exactly as the model wrote them. A
    translation that moved a paragraph break is still refused, because that is
    structure a reader sees.
    """
    if not isinstance(source, str) or not isinstance(target, str):
        return target
    tail = source[len(source.rstrip('\n')):]
    return target.rstrip('\n') + tail


def validate_translation(source, target):
    if not isinstance(target, str):
        return ['target_must_be_string']
    a, b = protected(source), protected(target)
    errors = []
    for category in ('variables', 'printf', 'markup', 'format_fields', 'client_escapes', 'named_fields', 'urls'):
        if Counter(a[category]) != Counter(b[category]):
            errors.append(f'{category}_changed')
    if a['markup'] != b['markup'] and Counter(a['markup']) == Counter(b['markup']):
        errors.append('markup_order_changed')
    if a['newlines'] != b['newlines']:
        errors.append('newlines_changed')
    if b['unbalanced_variable_markup']:
        errors.append('unbalanced_variable_markup')
    if source.strip() and not target.strip():
        errors.append('empty_translation')
    if '\x00' in target:
        errors.append('nul_in_translation')
    if re.search(r'>>\s*[\'’][A-Za-zÇĞİÖŞÜçğıöşü]', target):
        errors.append('dynamic_turkish_suffix_requires_review')
    return errors
