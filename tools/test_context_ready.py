import copy
import unittest

from context_ready import assess


class ContextReadyTests(unittest.TestCase):
    def base(self):
        return {'verified':{'binary_references':[{'namespace':'cnv'}], 'reviewed_facts':{},
                            'conversation_graph':[{'speaker_role':'npc','speaker_entities':['npc.test.alice'],'is_reachable':True}]},
                'conflicts':[], 'available_reference_count':1}

    def test_resolved_actor_graph_is_eligible_but_not_language_approved(self):
        result=assess(self.base())
        self.assertTrue(result['eligible'])
        self.assertTrue(result['language_review_required'])
        self.assertFalse(result['runtime_branch_selected'])

    def test_nearby_npc_does_not_resolve_unknown_actor(self):
        context=self.base()
        context['verified']['conversation_graph'][0].update(speaker_role='unknown',speaker_entities=[])
        context['candidate_observations']={'npc_references_near_text':[{'fqn':'npc.test.alice'}]}
        self.assertIn('speaker_unknown',assess(context)['reasons'])

    def test_unresolved_and_ambiguous_speaker_are_held(self):
        for identities in ([],['npc.one','npc.two']):
            context=self.base()
            context['verified']['conversation_graph'][0]['speaker_entities']=identities
            self.assertFalse(assess(context)['eligible'])

    def test_missing_graph_and_disconnected_node_are_held(self):
        context=self.base()
        context['verified']['conversation_graph']=[]
        self.assertFalse(assess(context)['eligible'])
        context=self.base()
        context['verified']['conversation_graph'][0]['is_reachable']=False
        self.assertIn('node_not_reachable_from_declared_roots',assess(context)['reasons'])
        context=self.base()
        context['verified']['conversation_graph'][0]['graph_integrity']='parsed_with_dangling_edges'
        self.assertIn('dialogue_graph_incomplete',assess(context)['reasons'])

    def test_omitted_references_and_conflicts_are_held(self):
        context=self.base()
        context['available_reference_count']=2
        context['conflicts']=[{'field':'speaker'}]
        self.assertEqual(len(assess(context)['reasons']),2)

    def test_ui_context_does_not_require_an_npc_speaker(self):
        context={'verified':{'binary_references':[], 'reviewed_facts':{'ui_surface':{'value':'inventory'}}}}
        self.assertTrue(assess(context)['eligible'])
        self.assertFalse(assess({'verified':{}})['eligible'])

    def test_an_omitted_reference_of_the_same_kind_is_stated_not_blocked(self):
        # "Lore" is referenced by 369 codex entries; a packet lists a bounded
        # number. Every reference is the same kind of usage, so nothing is
        # hidden and the omission is an advisory.
        context = {'verified': {'binary_references': [{'namespace': 'cdx'}]},
                   'available_reference_count': 369,
                   'reference_namespaces': {'included': ['cdx'], 'across_all_references': ['cdx']}}
        verdict = assess(context)
        self.assertTrue(verdict['eligible'])
        self.assertIn('further_references_omitted_but_all_usage_is_the_same_kind', verdict['advisories'])

    def test_an_omitted_reference_of_another_kind_still_blocks(self):
        context = {'verified': {'binary_references': [{'namespace': 'cdx'}]},
                   'available_reference_count': 369,
                   'reference_namespaces': {'included': ['cdx'],
                                            'across_all_references': ['cdx', 'qst']}}
        verdict = assess(context)
        self.assertIn('binary_references_omitted_from_packet', verdict['reasons'])

    def test_an_omission_with_no_namespace_evidence_blocks(self):
        # no evidence about what was left out -> the old, strict answer
        context = {'verified': {'binary_references': [{'namespace': 'cdx'}]},
                   'available_reference_count': 369}
        self.assertIn('binary_references_omitted_from_packet', assess(context)['reasons'])

    def test_missing_predecessor_cannot_be_treated_as_silent(self):
        context=self.base()
        context['verified']['conversation_graph'][0]['possible_previous_lines']=[
            {'node_id':20,'variants':[],'unresolved_text_references':[{'resolution_status':'missing_table'}]}]
        self.assertIn('adjacent_dialogue_text_missing',assess(context)['reasons'])

    def test_an_absent_adjacent_line_stops_blocking_once_another_neighbour_resolves(self):
        # The absent line does not exist in the shipped game (proven across all
        # 102 archives), so a record that still has a resolved neighbour keeps
        # its flow context: it is told about the absence instead of being held.
        context=self.base()
        node=context['verified']['conversation_graph'][0]
        node['possible_previous_lines']=[
            {'node_id':20,'variants':[],'unresolved_text_references':[{'resolution_status':'table_found_missing_key'}]}]
        node['possible_next_lines']=[
            {'node_id':21,'variants':[{'text':'We are the last Talz.','variant':65}],
             'speaker_role':'npc','speaker_entities':['npc.alliance.alderaan.broonmark.broonmark']}]
        verdict=assess(context)
        self.assertNotIn('adjacent_dialogue_text_missing',verdict['reasons'])
        self.assertIn('an_adjacent_line_is_absent_from_the_shipped_data',verdict['advisories'])

    def test_an_absent_adjacent_line_still_blocks_when_nothing_else_resolves(self):
        context=self.base()
        node=context['verified']['conversation_graph'][0]
        node['possible_previous_lines']=[
            {'node_id':20,'variants':[],'unresolved_text_references':[{'resolution_status':'table_found_missing_key'}]}]
        node['possible_next_lines']=[]
        verdict=assess(context)
        self.assertIn('adjacent_dialogue_text_missing',verdict['reasons'])
        self.assertNotIn('an_adjacent_line_is_absent_from_the_shipped_data',verdict['advisories'])

    def test_a_developer_marked_record_is_held_even_with_usage_context(self):
        for marker in ('[DNT] no text','[CUT] Right Leg','[HIDDEN]Hands Cleared'):
            context={'target':{'source_text':marker},'verified':{'binary_references':[{'namespace':'abl'}]},
                     'available_reference_count':1}
            result=assess(context)
            self.assertFalse(result['eligible'],marker)
            self.assertTrue(any(r.startswith('developer_marker_') for r in result['reasons']),marker)
        ordinary={'target':{'source_text':'Ion Backlash'},'verified':{'binary_references':[{'namespace':'abl'}]},
                  'available_reference_count':1}
        self.assertTrue(assess(ordinary)['eligible'])

    def test_a_placeable_speaker_is_a_resolved_identity(self):
        context=self.base()
        context['verified']['conversation_graph'][0]['speaker_entities']=['plc.exp.uprisings.makeb.destroyer_of_worlds.terminal']
        result=assess(context)
        self.assertTrue(result['eligible'])
        self.assertNotIn('npc_speaker_identity_unresolved_or_ambiguous',result['reasons'])

    def test_manifest_elimination_identity_is_eligible_but_marked_as_weaker(self):
        context=self.base()
        context['verified']['conversation_graph'][0]['speaker_identity_source']='declared_manifest_elimination'
        result=assess(context)
        self.assertTrue(result['eligible'])
        self.assertIn('speaker_named_by_declared_manifest_elimination',result['advisories'])

    def test_stale_child_reference_elsewhere_does_not_hold_an_unaffected_line(self):
        context=self.base()
        node=context['verified']['conversation_graph'][0]
        node.update(graph_integrity='parsed_with_dangling_edges',affected_by_dangling_edge=False)
        result=assess(context)
        self.assertTrue(result['eligible'])
        self.assertIn('stale_child_reference_elsewhere_in_this_conversation',result['advisories'])
        node['affected_by_dangling_edge']=True
        self.assertIn('dialogue_graph_incomplete',assess(context)['reasons'])

    def test_a_dropped_sibling_variant_holds_a_dialogue_line(self):
        context=self.base()
        context['verified']['sibling_variants']=[]
        context['available_sibling_variant_count']=1
        result=assess(context)
        self.assertFalse(result['eligible'])
        self.assertIn('sibling_variants_omitted_from_packet',result['reasons'])
        ui={'verified':{'binary_references':[],'reviewed_facts':{'ui_surface':{'value':'inventory'}},
                        'sibling_variants':[]},'available_sibling_variant_count':1}
        self.assertTrue(assess(ui)['eligible'])
        self.assertIn('sibling_variants_omitted_from_packet',assess(ui)['advisories'])

    def test_unknown_previous_speaker_is_not_approved_for_a_player_reply(self):
        context=self.base()
        node=context['verified']['conversation_graph'][0]
        node.update(speaker_role='player',speaker_entities=[])
        node['possible_previous_lines']=[{'node_id':20,'variants':[{'text':'You owe me.'}],'speaker_role':'unknown'}]
        self.assertIn('adjacent_dialogue_speaker_unresolved',assess(context)['reasons'])


if __name__=='__main__':unittest.main()
