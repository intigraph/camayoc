"""Verified operations moves are read-only dispositions, never replay/drop hints."""
import json
import unittest
from unittest import mock

import test_seed_work_item_sync as fixture
from test_seed_work_items import GRAPH, ID, rows
from test_seed_change_custody import page
import seed_work_items as native
import seed_work_item_sync as sync
import seed_change_custody as custody


def closed_rows(**changes):
    return rows(**{native.SEEDS+'status':'closed',native.SEEDS+'issueType':'ops',
                   native.SCHEMA+'endTime':'2026-10-11T13:00:00Z',**changes})


class Moved(unittest.TestCase):
    setUp = fixture.Tick.setUp
    tearDown = fixture.Tick.tearDown

    def serve(self, *, destination=None, proof=None, projected=True):
        old = native.Reader(lambda *_: {'rows':closed_rows(),'truncated':False},self.reader.board).get(ID)
        self.description = sync.projection.description(old)
        self.calls = []
        def post(endpoint, body, **kwargs):
            self.calls.append((endpoint,body))
            self.assertEqual(endpoint,'/query','a move must never write a projection')
            query=body['query']
            if query.startswith('SELECT ?has_type ?v '):
                return {'truncated':False,'rows':[{'has_type':True,'v':self.description if projected else 'different content'}]}
            if query.startswith('ASK '):
                self.assertIn(self.reader.board.operations_graph,query)
                self.assertIn('FILTER NOT EXISTS { GRAPH <'+GRAPH+'>',query)
                self.assertIn('<'+native.SCHEMA+'version> 3',query)
                return proof if proof is not None else {'result':True,'truncated':False}
            if '<'+self.reader.board.operations_graph+'>' in query:
                return destination if destination is not None else {'rows':closed_rows(),'truncated':False}
            return {'rows':[],'truncated':False}
        return post

    def retain(self, version=3):
        self.j.retain(page())
        if version is not None:
            self.j.db.execute('INSERT INTO verified VALUES(?,?)',(ID,version))

    def tick(self, post):
        return sync.tick(self.reader,self.j,post,changes=None,plane='urn:private:knowledge',actor='fixture')

    def test_verified_move_drains_without_write_or_snapshot_fork(self):
        self.retain()
        with mock.patch.object(self.j,'prepare',side_effect=AssertionError('read-only move cannot prepare an effect')):
            receipt=self.tick(self.serve())
        self.assertEqual((receipt['status'],receipt['verified'],receipt['moved_verified'],receipt['writes'],receipt['indeterminate']),
                         ('OK',1,1,0,0))
        self.assertEqual(receipt['move']['projection'],'retained-exact-snapshot')
        self.assertEqual(receipt['move']['destination_graph'],self.reader.board.operations_graph)
        self.assertEqual(receipt['requests'],4)
        self.assertIsNone(self.j.next())
        self.assertEqual(self.j.db.execute('SELECT version FROM verified WHERE id=?',(ID,)).fetchone(),(3,))
        self.assertEqual(receipt['envelope_witness']['own_write'],'not-attempted')
        self.assertEqual(receipt['envelope_witness']['branch'],'same-version')

    def test_unproved_move_version_content_and_authority_preserve_candidate(self):
        bad=[{'rows':closed_rows(),'truncated':True},
             {'rows':closed_rows(**{native.SEEDS+'status':'open'}),'truncated':False},
             {'rows':closed_rows(**{native.SEEDS+'issueType':'task'}),'truncated':False},
             {'rows':closed_rows(**{native.SCHEMA+'identifier':'demo-other'}),'truncated':False},
             {'rows':closed_rows(**{native.SCHEMA+'endTime':None}),'truncated':False}]
        cases=[dict(destination=d) for d in bad]+[dict(projected=False)]+[
            dict(proof=p) for p in ({'result':False,'truncated':False},{'result':True,'truncated':True},
                                   {'result':'true'},{'rows':[]})]
        for case in cases:
            with self.subTest(case=case):
                self.setUp()
                try:
                    self.retain();receipt=self.tick(self.serve(**case))
                    self.assertEqual((receipt['status'],receipt['writes'],receipt['moved_verified'],receipt['indeterminate']),
                                     ('UNKNOWN',0,0,0))
                    self.assertEqual(self.j.next(),(ID,10,None))
                finally:self.tearDown()
        for previous in (None,2,4):
            with self.subTest(previous=previous):
                self.setUp()
                try:
                    self.retain(previous);receipt=self.tick(self.serve())
                    self.assertEqual(receipt['status'],'UNKNOWN')
                    self.assertEqual(self.j.next(),(ID,10,None))
                finally:self.tearDown()

    def test_prepared_effect_never_consults_move_or_resends_and_survives_restart(self):
        self.retain()
        self.j.prepare(ID,10,{'request':{'graph':'urn:private:knowledge'},'version':4,
                              'description':'pending exact content','write_id':'a'*64})
        before=self.j.next()
        def post(endpoint,body,**kwargs):
            self.assertNotIn('operations-log',body.get('query',''))
            self.assertNotEqual(endpoint,'/knot')
            return {'result':False,'truncated':False} if endpoint=='/query' else {'contract':'quipu.knot-completion/v1','write_id':'a'*64,'state':'unknown'}
        for restart in (False,True):
            if restart:
                self.j.db.close();self.j=custody.Journal(self.path,self.reader.board,server='https://peer-one.example.test')
            result=self.tick(post)
            self.assertEqual((result['status'],result['writes'],result['indeterminate']),('UNKNOWN',0,1))
            self.assertEqual(self.j.next(),before)

    def test_missing_native_read_is_not_an_uncertain_write(self):
        self.retain()
        receipt=self.tick(lambda *_:{'rows':[],'truncated':False})
        self.assertEqual((receipt['status'],receipt['writes'],receipt['indeterminate']),('UNKNOWN',0,0))

    def test_inconsistent_custody_is_unknown_not_zero(self):
        self.retain()
        self.j.db.execute('UPDATE pending SET effect_tx=10 WHERE id=?',(ID,))
        with self.assertRaises(custody.CustodyUnknown):self.j.prepared_count()

    def test_active_retired_body_is_preserved_and_excluded_after_restart(self):
        import hashlib
        self.retain()
        envelope={'request':{'graph':'urn:private:knowledge'},'version':4,'description':'retained exact body','write_id':'a'*64}
        self.j.prepare(ID,10,envelope)
        self.j.retire_effect(ID,write_id='a'*64,
                             request_sha256=hashlib.sha256(json.dumps(envelope['request'],sort_keys=True).encode()).hexdigest(),
                             version=4,effect_tx=10,reason='fixture explicit retirement',now=1000,
                             prove_absent=lambda *_:True)
        original=self.j.db.execute('SELECT * FROM retired_effect').fetchall()
        pending=self.j.db.execute('SELECT * FROM pending').fetchall()
        self.j.db.close();self.j=custody.Journal(self.path,self.reader.board,server='https://peer-one.example.test')
        self.assertEqual((self.j.prepared_count(),self.j.retired_count()),(0,1))
        result=self.tick(lambda *_:self.fail('retired effects are not attempted'))
        self.assertEqual((result['status'],result['indeterminate'],result['retired_effects']),('OK',0,1))
        self.assertEqual(self.j.db.execute('SELECT * FROM retired_effect').fetchall(),original)
        self.assertEqual(self.j.db.execute('SELECT * FROM pending').fetchall(),pending)

    def test_seven_moves_drain_while_unrelated_work_still_delivers(self):
        import re
        ids=[f'demo-moved{i}' for i in range(7)]
        live='demo-live'
        records={}
        for ident in [*ids,live]:
            data=[{**r,'s':native.ITEM+ident} for r in closed_rows(**{native.SCHEMA+'identifier':ident})]
            record=native.Reader(lambda *_:{'rows':data,'truncated':False},self.reader.board).get(ident)
            records[ident]=(data,record)
            self.j.db.execute('INSERT INTO pending(id,tx) VALUES(?,?)',(ident,10))
            if ident!=live:self.j.db.execute('INSERT INTO verified VALUES(?,?)',(ident,3))
        descriptions={ident:sync.projection.description(records[ident][1]) for ident in ids}
        writes=[]
        def post(endpoint,body,**kwargs):
            if endpoint=='/knot':
                ident=body['source'].removeprefix(native.ITEM);writes.append(ident)
                descriptions[ident]=sync.projection.description(records[ident][1])
                return {'replaced':True,'tx_id':99,'conforms':True}
            query=body['query']
            ident=re.search(r'demo-(?:moved[0-6]|live)',query)[0]
            if query.startswith('SELECT ?has_type ?v '):
                return {'rows':[{'has_type':True,'v':descriptions[ident]}],'truncated':False}
            if query.startswith('ASK '):return {'result':True,'truncated':False}
            if query.startswith('SELECT ?v '):return {'rows':[{'v':descriptions[ident]}],'truncated':False}
            return {'rows':records[ident][0] if ident==live or 'operations-log' in query else [],'truncated':False}
        receipt=self.tick(post)
        self.assertEqual((receipt['status'],receipt['moved_verified'],receipt['verified'],receipt['writes'],receipt['indeterminate'],receipt['backlog']),
                         ('OK',7,8,1,0,0))
        self.assertEqual(writes,[live])
        self.assertLessEqual(receipt['requests'],sync.TICK_REQUESTS)

    def test_moved_ack_refuses_changed_candidate_prepared_or_unverified_state(self):
        for change in ['version','tx','prepared','unverified']:
            with self.subTest(change=change):
                self.setUp()
                try:
                    self.retain()
                    if change=='version':self.j.db.execute('UPDATE verified SET version=4 WHERE id=?',(ID,))
                    if change=='tx':self.j.db.execute('UPDATE pending SET tx=11 WHERE id=?',(ID,))
                    if change=='unverified':self.j.db.execute('DELETE FROM verified WHERE id=?',(ID,))
                    if change=='prepared':self.j.prepare(ID,10,{'version':4,'request':{},'description':'exact retained effect'})
                    before=self.j.db.execute('SELECT * FROM pending').fetchall()
                    with self.assertRaises(custody.CustodyUnknown):self.j.acknowledge_moved(ID,10,3)
                    self.assertEqual(self.j.db.execute('SELECT * FROM pending').fetchall(),before)
                finally:self.tearDown()

    def test_real_named_graph_move_control_rejects_live_and_archive_duplicates(self):
        from rdflib import Dataset, Literal, URIRef
        store=Dataset()
        subject=URIRef(native.ITEM+ID)
        destination=store.graph(URIRef(self.reader.board.operations_graph))
        for row in closed_rows():
            pred=row['p'];raw=row['o']
            if pred in {native.RDF+'type',native.SCHEMA+'agent'}:
                value=URIRef(native.iri(raw))
            elif pred in {native.SCHEMA+'version',native.SEEDS+'priority'}:
                value=Literal(int(raw.get('value') if isinstance(raw,dict) else raw))
            else:value=Literal(native.lexical(raw))
            destination.add((subject,URIRef(pred),value))
        def post(endpoint,body):
            result=store.query(body['query'])
            if result.type=='ASK':return {'result':bool(result.askAnswer),'truncated':False}
            data=[{str(k):str(v) for k,v in row.asdict().items()} for row in result]
            return {'rows':data,'truncated':False}
        for graph in [None,self.reader.board.graph,self.reader.board.archive_graph]:
            duplicate=None
            if graph:
                duplicate=store.graph(URIRef(graph))
                duplicate.add((subject,URIRef(native.SCHEMA+'name'),Literal('conflicting authority')))
            reader=native.Reader(post,self.reader.board)
            with self.subTest(duplicate=graph):
                if graph:
                    with self.assertRaises(native.NativeUnknown):reader.get_moved(ID)
                else:self.assertEqual(reader.get_moved(ID).version,3)
            if duplicate is not None:duplicate.remove((None,None,None))

    def test_later_unknown_attempt_does_not_inherit_a_move_disposition(self):
        self.retain()
        self.j.db.execute('INSERT INTO pending(id,tx) VALUES(?,?)',('demo-other',11))
        moved_post=self.serve()
        def post(endpoint,body,**kwargs):
            if 'demo-other' in body.get('query',''):return {'rows':[],'truncated':False}
            return moved_post(endpoint,body,**kwargs)
        receipt=self.tick(post)
        self.assertEqual((receipt['status'],receipt['moved_verified'],receipt['writes'],receipt['indeterminate']),
                         ('UNKNOWN',1,0,0))
        self.assertEqual(receipt['attempted_item'],'demo-other')
        self.assertNotIn('move',receipt)
        self.assertEqual(self.j.next(),('demo-other',11,None))
