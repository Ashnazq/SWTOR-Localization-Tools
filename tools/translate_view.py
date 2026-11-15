"""Turn packets into the compact request a translator actually needs.

A packet is self-contained on purpose: it carries the policy, the glossary, the
forensic evidence and the neighbour lines, and ``context_sha256`` covers all of
it. That makes it the right provenance record and the wrong thing to send to an
API. Measured on 2026-11-05:

* the policy block is 21.8% of every packet and byte-identical in all 733,633;
* ``verified`` is 64% of a packet and most of it is hashes, byte offsets and
  hex evidence, which a translator has no use for;
* the packets of one conversation repeat each other **189 times over** -- the
  pilot conversation is 4.19 MB on disk and 22.7 KB of unique content.

So a request is built once per group: the policy goes in the system part (shared
and identical, so a provider's prompt cache can hold it), the scene is stated
once, and each line appears once with its speaker and its protected tokens.
Sending every packet as-is would cost about 2,530 M input tokens; this brings it
to roughly a tenth of that.

Nothing here contacts a network, and nothing is written. The functions are pure
so the shape of a request can be tested without a key.
"""
import json

from context_rules import match_trailing_newlines

# Fields that exist to prove where the text came from. They belong in the
# archived packet, never in a translation request.
FORENSIC = frozenset((
    'evidence_hex', 'payload_sha256', 'source_sha256', 'archive_sha256', 'payload_offset',
    'physical_ordinal', 'object_offset', 'payload_scope', 'reference_id', 'entity_id',
    'sh', 'ph', 'source_start', 'source_end', 'text_sha256', 'speaker_guid', 'listener_guid',
    'guid', 'evidence_offset', 'quest_guid', 'target_guid', 'confidence', 'content_sha256'))

RESPONSE_SHAPE = (
    'Return ONLY a JSON array, one object per numbered line, no prose around it:\n'
    '[{"n": 1, "translation": "...", "uncertainties": []}]\n'
    'Use the same n as the line. uncertainties is a list of short strings: name anything you '
    'had to guess, and leave it empty when nothing was guessed. Do not add, merge, reorder or '
    'drop lines.')


def group_key(packet):
    """Which request a packet belongs in.

    Dialogue groups by conversation, because that is where the repetition is:
    the lines of one conversation are each other's context. Everything else
    groups by its table, so an item's siblings are translated together.
    """
    graph = (packet.get('verified') or {}).get('conversation_graph') or []
    if graph and graph[0].get('fqn'):
        return 'cnv:' + graph[0]['fqn']
    refs = (packet.get('verified') or {}).get('binary_references') or []
    if refs and refs[0].get('table_fqn'):
        return 'tbl:' + refs[0]['table_fqn']
    return 'src:' + str((packet.get('source') or {}).get('internal_path') or 'unknown')


def speaker_of(packet):
    """Who says this line, in words, or None when it is not dialogue."""
    graph = (packet.get('verified') or {}).get('conversation_graph') or []
    if not graph:
        return None
    node = graph[0]
    role = node.get('speaker_role')
    if role == 'player':
        return 'the player character'
    names = node.get('speaker_entities') or []
    if names:
        return names[0]
    return role or None


def protected_summary(packet):
    """The tokens that must survive translation unchanged, as a flat list."""
    protected = (packet.get('target') or {}).get('protected') or {}
    out = []
    for key in ('variables', 'printf', 'markup', 'format_fields', 'client_escapes',
                'named_fields', 'urls'):
        out.extend(protected.get(key) or ())
    return out


def scene_of(packet):
    """The scene, stated once per group rather than once per line."""
    graph = (packet.get('verified') or {}).get('conversation_graph') or []
    if not graph:
        return None
    node = graph[0]
    cast = [p.get('fqn') for p in (node.get('declared_participants') or ()) if p.get('fqn')]
    scene = {}
    if node.get('fqn'):
        scene['conversation'] = node['fqn']
    if cast:
        scene['declared_cast'] = cast[:12]
    if node.get('stage_references'):
        scene['stages'] = node['stage_references'][:6]
    if node.get('node_quest_references'):
        scene['declared_quests'] = [q.get('quest_fqn') for q in node['node_quest_references']][:6]
    staging = node.get('node_staging') or {}
    if staging.get('alien_voice_over'):
        scene['alien_voice'] = staging['alien_voice_over'].get('species')
    return scene or None


def neighbour_lines(packet, limit=6):
    """The lines around this one, as plain text, without their evidence."""
    graph = (packet.get('verified') or {}).get('conversation_graph') or []
    if not graph:
        return {}
    node = graph[0]
    out = {}
    for direction, label in (('possible_previous_lines', 'may_follow'),
                             ('possible_next_lines', 'may_lead_to')):
        texts = []
        for neighbour in (node.get(direction) or ())[:limit]:
            who = (neighbour.get('speaker_entities') or [neighbour.get('speaker_role') or '?'])[0]
            for variant in (neighbour.get('variants') or ())[:2]:
                if variant.get('text'):
                    texts.append('%s: %s' % (who, variant['text']))
        if texts:
            out[label] = texts
    return out


def line_view(packet, number):
    """One line of a request: what to translate and what is known about it."""
    target = packet.get('target') or {}
    view = {'n': number, 'english': target.get('source_text')}
    role = (target.get('variant_role') or {}).get('role')
    if role:
        view['kind'] = role
    speaker = speaker_of(packet)
    if speaker:
        view['speaker'] = speaker
    tokens = protected_summary(packet)
    if tokens:
        view['keep_exactly'] = tokens
    pairing = (target.get('player_response_label') or {}).get('pairing')
    if pairing and pairing != 'not_a_player_response':
        view['label_pairing'] = pairing
    gate = packet.get('production_context_gate') or {}
    advisories = [a for a in (gate.get('advisories') or ())
                  if a != 'no_declared_quest_reference_on_this_node']
    if advisories:
        view['notes'] = advisories
    unknown = packet.get('unknown')
    if unknown:
        view['unknown'] = unknown
    neighbours = neighbour_lines(packet)
    if neighbours:
        view['around'] = neighbours
    return view


def glossary_for(packets):
    """The approved glossary entries any line in this group actually touches."""
    seen, out = set(), []
    for packet in packets:
        for entry in (packet.get('glossary_approved') or ()):
            key = entry.get('source')
            if key and key not in seen:
                seen.add(key)
                out.append({k: v for k, v in entry.items() if k in ('source', 'turkish', 'target',
                                                                    'status', 'variants', 'note')})
    return out


def system_prompt(packet):
    """The shared part: identical for every group, so a prompt cache can hold it."""
    policy = packet.get('policy') or {}
    lines = ['You translate Star Wars: The Old Republic game text into Turkish.',
             'Target language: ' + str(policy.get('target_language', 'tr-TR')), '', 'Rules:']
    lines += ['- ' + rule for rule in (policy.get('rules') or ())]
    roles = policy.get('variant_roles') or {}
    if roles:
        lines += ['', 'Variant roles: A = %s, P = %s.' % (roles.get('A'), roles.get('P'))]
    lines += ['', RESPONSE_SHAPE]
    return '\n'.join(lines)


def build_request(packets):
    """One request for one group of packets. Returns (system, user, uids)."""
    if not packets:
        raise ValueError('no packets in this group')
    system = system_prompt(packets[0])
    body = {}
    scene = scene_of(packets[0])
    if scene:
        body['scene'] = scene
    glossary = glossary_for(packets)
    if glossary:
        body['glossary'] = glossary
    body['lines'] = [line_view(packet, index + 1) for index, packet in enumerate(packets)]
    uids = [(packet.get('target') or {}).get('uid') for packet in packets]
    user = json.dumps(body, ensure_ascii=False, indent=1)
    return system, user, uids


def parse_reply(text, uids):
    """Map a model reply back onto the group's uids.

    Refuses anything it cannot place: a missing, extra, duplicated or
    unnumbered entry is an error, not something to paper over, because a
    silently shifted line would attach a translation to the wrong record.
    """
    body = text.strip()
    if body.startswith('```'):
        body = body.split('\n', 1)[1] if '\n' in body else body
        if body.rstrip().endswith('```'):
            body = body.rstrip()[:-3]
    start, end = body.find('['), body.rfind(']')
    if start < 0 or end < start:
        raise ValueError('reply is not a JSON array')
    rows = json.loads(body[start:end + 1])
    if not isinstance(rows, list):
        raise ValueError('reply is not a JSON array')
    out = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('reply entry is not an object')
        try:
            number = int(row['n'])
        except (KeyError, TypeError, ValueError):
            raise ValueError('reply entry has no usable n')
        if not 1 <= number <= len(uids):
            raise ValueError('reply entry n=%r is outside the group' % (number,))
        if number in out:
            raise ValueError('reply repeats n=%d' % number)
        translation = row.get('translation')
        if not isinstance(translation, str):
            raise ValueError('reply entry n=%d has no translation string' % number)
        uncertainties = row.get('uncertainties')
        if uncertainties is None:
            uncertainties = []
        if not isinstance(uncertainties, list):
            raise ValueError('reply entry n=%d has non-list uncertainties' % number)
        out[number] = dict(uid=uids[number - 1], translation=translation,
                           uncertainties=[str(u) for u in uncertainties])
    missing = [n for n in range(1, len(uids) + 1) if n not in out]
    if missing:
        raise ValueError('reply is missing lines: %s' % missing[:10])
    return [out[n] for n in range(1, len(uids) + 1)]


def response_for(packet, answer):
    """The response object accept_response expects.

    The hashes come from the packet, not from the model: asking a model to copy
    a 64-character hash invites a typo, and the runner already knows which
    packet it built the request from. accept_response still regenerates the
    packet and compares, so a stale context is still caught.
    """
    target = packet.get('target') or {}
    source = target.get('source_text')
    translation = answer['translation']
    if source is not None:
        # the model drops the line's trailing newline; the game needs it, and
        # it is the source's own, not a guess. See match_trailing_newlines.
        translation = match_trailing_newlines(source, translation)
    return dict(uid=target.get('uid'),
                source_text_sha256=target.get('source_text_sha256'),
                context_sha256=packet.get('context_sha256'),
                translation=translation,
                uncertainties=answer['uncertainties'])
