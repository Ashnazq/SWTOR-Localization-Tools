import copy
import hashlib
import unittest

from context_build import DEFAULT_DB
from context_query import connect, packet
from context_expand import prepare
from myp import Myp
from conversation_graph import decode


class ExpansionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db=connect(DEFAULT_DB)
        try:
            cls.entity=dict(db.execute('''SELECT e.*,a.sh,a.ph,s.path,s.sha256 AS archive_sha256 FROM entities e
                JOIN assets a ON a.id=e.asset_id JOIN sources s ON s.id=a.source_id
                WHERE e.fqn='cnv.location.tython.class.jedi_knight_new.derrin_weller' ''').fetchone())
            archive=Myp(cls.entity['path'])
            try:
                entry=next(e for e in archive.entries if (e['sh'],e['ph'])==(cls.entity['sh'],cls.entity['ph']))
                cls.body=archive.read(entry)
            finally:archive.f.close()
            cls.refs={}
            for r in db.execute('''SELECT r.*,l.occurrence_id FROM string_refs r LEFT JOIN ref_occurrences l ON l.ref_id=r.id WHERE entity_id=?''',(cls.entity['id'],)):
                key=r['payload_offset'],r['k1'],r['k2'],r['table_fqn']
                value=cls.refs.setdefault(key,{'id':r['id'],'status':r['status'],'occurrences':[]})
                if r['occurrence_id'] is not None:value['occurrences'].append(r['occurrence_id'])
        finally:db.close()

    def test_real_graph_matches_independently_indexed_references(self):
        graph=prepare(self.entity,self.body,self.refs,{})
        self.assertEqual(len(graph['nodes']),104)
        self.assertEqual(len(graph['edges']),110)
        self.assertEqual(graph['unresolved'],0)
        self.assertTrue(all(r[-1]=='resolved' for r in graph['refs']))

    def test_unresolved_text_remains_explicit_without_dropping_graph(self):
        refs=copy.deepcopy(self.refs)
        first=next(iter(refs))
        refs[first].update(status='missing_table',occurrences=[])
        graph=prepare(self.entity,self.body,refs,{})
        self.assertEqual(len(graph['nodes']),104)
        self.assertGreater(graph['unresolved'],0)
        self.assertTrue(any(r[-1]=='missing_table' for r in graph['refs']))

    def test_wrong_reference_or_payload_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'independently indexed'):
            prepare(self.entity,self.body,{}, {})
        with self.assertRaisesRegex(ValueError,'payload differs'):
            prepare(self.entity,self.body+b'\0',self.refs,{})

    def test_empty_graph_is_not_fabricated_dialogue(self):
        db=connect(DEFAULT_DB)
        try:
            row=db.execute('''SELECT a.sh,a.ph,s.path FROM entities e JOIN assets a ON a.id=e.asset_id
                JOIN sources s ON s.id=a.source_id WHERE e.fqn='cnv.location.coruscant.advanced_class.smuggler.mon_cal_crewmate' ''').fetchone()
            archive=Myp(row['path'])
            try:
                entry=next(e for e in archive.entries if (e['sh'],e['ph'])==(row['sh'],row['ph']))
                body=archive.read(entry)
                root,roots,nodes=decode(body)
                self.assertEqual(root.end,len(body))
                self.assertEqual(roots,[])
                self.assertEqual(nodes,{})
            finally:archive.f.close()
        finally:db.close()

    def test_a_stale_child_reference_holds_only_the_lines_that_reach_it(self):
        db=connect(DEFAULT_DB)
        try:
            rows=db.execute('''SELECT t.occurrence_id,
                  EXISTS(SELECT 1 FROM conversation_dangling_impact i
                         WHERE i.entity_id=t.entity_id AND i.node_id=t.node_id) AS affected
                FROM conversation_scan_status s
                JOIN conversation_node_texts t ON t.entity_id=s.entity_id
                JOIN occurrences o ON o.id=t.occurrence_id
                WHERE s.status='parsed_with_dangling_edges' AND o.byte_length>0
                ORDER BY affected DESC,s.entity_id,t.node_id''').fetchall()
            self.assertTrue(rows)
            first={}
            for row in rows:
                first.setdefault(bool(row['affected']),row['occurrence_id'])
            for affected,occurrence_id in first.items():
                gate=packet(db,occurrence_id,max_chars=100000)['production_context_gate']
                if affected:
                    self.assertIn('dialogue_graph_incomplete',gate['reasons'])
                else:
                    self.assertNotIn('dialogue_graph_incomplete',gate['reasons'])
                    self.assertIn('stale_child_reference_elsewhere_in_this_conversation',gate['advisories'])
        finally:db.close()

    def test_a_redirect_node_is_not_attributed_to_the_default_actor(self):
        graph=prepare(self.entity,self.body,self.refs,{})
        roles={row[4] for row in graph['nodes']}
        self.assertNotIn('unknown',roles)
        for row in graph['nodes']:
            if row[4]=='link':
                self.assertIsNone(row[5])
        evidence={row[3] for row in graph['details']}
        self.assertNotIn('typed_root_default',evidence)


if __name__=='__main__':unittest.main()
