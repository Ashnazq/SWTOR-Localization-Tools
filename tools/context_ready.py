"""Conservative context eligibility for production translation batches.

Eligibility is not language approval or proof that all runtime paths were seen.
Unknown actors are never promoted from proximity candidates to speakers.

Two rules were corrected after auditing the extracted data against the source:

* An actor identity may be a placeable (plc) as well as an NPC, so identity is
  judged on the resolved identity list, not on the npc namespace alone.
* A stale child reference anywhere in a conversation used to hold every line of
  that conversation. It now holds only the lines that can reach it; the rest
  carry an advisory.

Reasons block a record. Advisories travel with an eligible record so a reviewer
sees which evidence is weaker.
"""
import re

# Developer annotations on strings the player is not meant to read. All 111
# occurrences carry a GOM usage reference, so without this rule they satisfy
# the usage test and go out for translation; "[DNT]" is the localization
# convention for do-not-translate and the texts are internal placeholder names
# such as "[DNT] no text".
DEVELOPER_MARKER = re.compile(r'\[(DNT|CUT|HIDDEN)\]')
# Alien speech the game itself keeps untranslated: the string table says so in
# its own path. 282 shipped records sit in cnv/alien_vo, and a translation pass
# over Huttese produces noise, not Turkish.
ALIEN_SPEECH = '/alien_vo/'


def assess(context):
    verified = context.get('verified', {})
    facts = verified.get('reviewed_facts', {})
    refs = verified.get('binary_references', [])
    graph = verified.get('conversation_graph', [])
    ui_refs = verified.get('ui_localization_references', [])
    gamedata_refs = verified.get('gamedata_references', [])
    ui_surfaces = verified.get('ui_surface_tables', [])
    siblings = verified.get('sibling_variants', [])
    dialogue = bool(graph) or any(r.get('namespace') == 'cnv' for r in refs)
    reasons, advisories = [], []
    if context.get('conflicts'):
        reasons.append('conflicting_reviewed_context')
    marker = DEVELOPER_MARKER.match((context.get('target') or {}).get('source_text') or '')
    if marker:
        reasons.append('developer_marker_%s_requires_review' % marker.group(1).lower())
    if ALIEN_SPEECH in ((context.get('source') or {}).get('internal_path') or ''):
        reasons.append('alien_speech_is_not_translated')
    if not refs and not facts and not ui_refs and not gamedata_refs and not ui_surfaces:
        reasons.append('no_verified_usage_context')
    elif not refs and not facts and not ui_refs and not gamedata_refs:
        advisories.append('ui_usage_is_table_level_not_key_level')
    if context.get('available_reference_count', len(refs)) > len(refs):
        # An omitted reference matters when it could be a different kind of
        # usage. The packet names every namespace that references this text, so
        # that is decidable rather than assumed: if the omitted ones add no new
        # namespace, the picture does not change and the omission is stated
        # instead of blocking. Measured on 2026-11-05: exactly 102 records in
        # the game carry more references than a packet holds, and all 102 are
        # referenced from a single namespace.
        spaces = context.get('reference_namespaces') or {}
        included, everywhere = spaces.get('included'), spaces.get('across_all_references')
        if included and everywhere and set(everywhere) <= set(included):
            advisories.append('further_references_omitted_but_all_usage_is_the_same_kind')
        else:
            reasons.append('binary_references_omitted_from_packet')
    if context.get('available_ui_reference_count',len(ui_refs))>len(ui_refs):
        reasons.append('ui_references_omitted_from_packet')
    if context.get('available_gamedata_reference_count',len(gamedata_refs))>len(gamedata_refs):
        reasons.append('gamedata_references_omitted_from_packet')
    if context.get('available_ui_surface_count',len(ui_surfaces))>len(ui_surfaces):
        advisories.append('ui_surface_tables_omitted_from_packet')
    # A label family is the root table's own identity: qst.stb holds quest
    # names, npc.stb holds NPC names. The family is established by a signed
    # review of a hash-verified table; which screen draws each record is not,
    # because the client resolves these in code rather than through a data
    # reference. Translatable, and the limit is stated rather than hidden.
    if 'client_label_family' in facts:
        advisories.append('usage_is_a_reviewed_label_family_not_a_screen_reference')
    # A player response exists twice: the spoken line and its short on-screen
    # label. Translating one without the other loses the pairing, so a dialogue
    # packet that dropped a sibling variant is not ready.
    if context.get('available_sibling_variant_count', len(siblings)) > len(siblings):
        (reasons if dialogue else advisories).append('sibling_variants_omitted_from_packet')
    if dialogue:
        if not graph:
            if not all(name in facts for name in ('speaker','scene_summary','previous_lines','next_lines')):
                reasons.append('dialogue_graph_or_reviewed_sequence_missing')
        else:
            for node in graph:
                role = node.get('speaker_role')
                if role == 'unknown' and 'speaker' not in facts:
                    reasons.append('speaker_unknown')
                if role == 'npc' and len(node.get('speaker_entities', [])) != 1 and 'speaker' not in facts:
                    reasons.append('npc_speaker_identity_unresolved_or_ambiguous')
                if (context.get('target') or {}).get('player_response_label', {}).get('pairing') == 'label_is_this_text':
                    advisories.append('player_response_text_is_also_the_on_screen_label')
                if node.get('speaker_identity_source') == 'declared_manifest_elimination':
                    advisories.append('speaker_named_by_declared_manifest_elimination')
                if node.get('is_reachable') is False:
                    reasons.append('node_not_reachable_from_declared_roots')
                if node.get('graph_integrity') not in (None,'parsed'):
                    if node.get('affected_by_dangling_edge') is False:
                        advisories.append('stale_child_reference_elsewhere_in_this_conversation')
                    else:
                        reasons.append('dialogue_graph_incomplete')
                if not node.get('node_quest_references') and 'quest' not in facts:
                    advisories.append('no_declared_quest_reference_on_this_node')
                # A neighbour whose text reference cannot be resolved is not a line
                # whose text we failed to find: it is a line the shipped game does
                # not contain. Every such reference measured on 2026-11-04 was
                # table_found_missing_key in a table that is present and parsed, and
                # the whole installation (102 archives, three locale path forms) was
                # searched without a hit. So the hold applies only when it leaves the
                # record with no resolved neighbour at all; otherwise the flow context
                # stands on the neighbours that do exist and the absence is stated.
                directions = ('possible_previous_lines', 'possible_next_lines')
                neighbours = [n for direction in directions for n in node.get(direction, [])]
                if any(n.get('unresolved_text_references') for n in neighbours):
                    if any(n.get('variants') for n in neighbours):
                        advisories.append('an_adjacent_line_is_absent_from_the_shipped_data')
                    else:
                        reasons.append('adjacent_dialogue_text_missing')
                for direction in ('possible_previous_lines','possible_next_lines'):
                    for neighbour in node.get(direction,[]):
                        if neighbour.get('speaker_role')=='unknown' or (neighbour.get('speaker_role')=='npc' and len(neighbour.get('speaker_entities',[]))!=1):
                            reasons.append('adjacent_dialogue_speaker_unresolved')
    return {'eligible':not reasons, 'reasons':sorted(set(reasons)), 'advisories':sorted(set(advisories)),
            'policy':'verified_usage_and_dialogue_identity_required',
            'runtime_branch_selected':False, 'language_review_required':True}
