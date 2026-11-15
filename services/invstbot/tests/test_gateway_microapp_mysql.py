"""Workspace CAS and private SQL recovery on disposable socket-only InnoDB."""
import asyncio
import copy
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_gateway_mysql as gateway_base
from invstbot_api.agent_gateway.contract import GatewayError,decode
from invstbot_api.agent_gateway.microapp_tools import MicroappTools,microapp_schema
from app.micro_research_config import MicroResearchLimits


@unittest.skipUnless(os.environ.get('MYBOT_RESEARCH_MYSQL_SOCKET'),'requires isolated socket-only QA MariaDB')
class MicroWorkspaceMysqlTests(unittest.TestCase):
    connect=classmethod(gateway_base.GatewayMysqlTests.connect.__func__)
    tearDownClass=classmethod(gateway_base.GatewayMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        gateway_base.GatewayMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:conn.executescript_native(microapp_schema(True))

    def setUp(self):
        gateway_base.GatewayMysqlTests.setUp(self)
        with self.connect() as conn:
            for table in ('invstbot_micro_action','invstbot_micro_workspace'):conn.execute('DELETE FROM '+table)
        p=patch('invstbot_api.agent_gateway.microapp_tools.get_conn',side_effect=self.connect);p.start();self.addCleanup(p.stop)
        self.domain={'user_id':1,'execution_bot_id':10,'app_id':'a'*32,'micro_run_id':'b'*32,'domain_epoch':1,'domain_workspace':'/not-mounted/control-private-700',
            'mode':'create','base_run_id':None,'base_version':None,'base_hash':None,'app':{'prompt':'Show Ready'},'session':{'files':'{}'},
            'micro':{'prompt':'Show Ready','progress':json.dumps([{'limits':MicroResearchLimits().to_dict(),'quality':{'vision_mode':'off'}}])},'active':True}
        def guard(conn,claims):
            if not self.domain['active']:raise GatewayError('MICRO_DOMAIN_REVOKED',403)
            return copy.deepcopy(self.domain)
        self.guard=guard;self.tools=MicroappTools(self.store,domain_guard=guard)

    def invoke(self,action='read',step='step'):
        return asyncio.run(self.tools.execute(self.claims,{'tool':'invstbot_session_state','arguments':{'section':'files'},'model_step_id':step,'action_id':action},{'profile':'microapp_build'},None,{}))[0]

    def test_sql_only_first_load_replay_and_epoch_recovery(self):
        first=self.invoke();self.assertEqual(first,self.invoke())
        self.domain['domain_epoch']=2
        with self.assertRaises(GatewayError):self.invoke()
        self.assertTrue(decode(self.invoke('new_epoch','fresh'))['ok'])
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_micro_action').fetchone()['n'],2)
            self.assertEqual(conn.execute('SELECT domain_epoch FROM invstbot_micro_workspace').fetchone()['domain_epoch'],2)

    def test_two_replicas_do_not_overwrite_a_newer_workspace_revision(self):
        domain,row=self.tools._load(self.claims)
        files={'index.html':'original'};state=decode(row['state_json']);reports={};control=decode(row['control_json'])
        def save(n):
            call={'action_id':'concurrent_'+str(n)}
            try:
                raw,_=self.tools._commit(self.claims,call,str(n)*64,domain,row,{**files,'index.html':'writer_'+str(n)},state,reports,control,{'ok':True})
                return decode(raw)['ok']
            except GatewayError as exc:return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(save,(1,2)))
        self.assertEqual(results.count(True),1)
        self.assertIn('MICRO_WORKSPACE_CHANGED',results)
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT revision FROM invstbot_micro_workspace').fetchone()['revision'],1)
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_micro_action').fetchone()['n'],1)

    def test_revoked_domain_does_not_commit_staged_files(self):
        domain,row=self.tools._load(self.claims);self.domain['active']=False
        with self.assertRaises(GatewayError):self.tools._commit(self.claims,{'action_id':'after_stop'},'a'*64,domain,row,{'index.html':'must not commit'},decode(row['state_json']),{},decode(row['control_json']),{'ok':True})
        with self.connect() as conn:
            self.assertEqual(decode(conn.execute('SELECT files_json FROM invstbot_micro_workspace').fetchone()['files_json']),{})
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_micro_action').fetchone()['n'],0)
