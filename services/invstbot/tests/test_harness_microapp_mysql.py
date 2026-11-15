"""Micro-app actor/mapping/epoch locks on a disposable socket-only InnoDB."""
from concurrent.futures import ThreadPoolExecutor
import os
import tempfile
import unittest
from unittest.mock import patch
from fastapi import HTTPException

import test_agim_model_ledger_mysql as base
from app import micro_research_store as product
from app.db import transaction_scope,_TRANSACTION_CONNECTION
from app.micro_research_schema import schema as product_schema
from app.mybot_turn_store import claim_turn
from app.mybot_turn_controller import TurnController
from invstbot_api.agent_gateway.ledger import _transaction_retry
from invstbot_api.harness.client import HarnessEndpoint
from invstbot_api.harness.microapp_store import MicroAppStore,microapp_schema,guard_micro_domain
from invstbot_api.harness.store import EngineConflict
from invstbot_api.harness.settings import HarnessSettings
from invstbot_api.harness.microapp_store import install_microapp_admission


@unittest.skipUnless(os.environ.get('MYBOT_RESEARCH_MYSQL_SOCKET'),'requires authorized disposable socket-only MariaDB')
class MicroappMysqlTests(unittest.TestCase):
    connect=classmethod(base.ModelLedgerMysqlTests.connect.__func__)
    tearDownClass=classmethod(base.ModelLedgerMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        base.ModelLedgerMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:
            conn.execute('ALTER TABLE mybot MODIFY id BIGINT NOT NULL AUTO_INCREMENT')
            for name,sql in {'name':"VARCHAR(64) NOT NULL DEFAULT ''",'persona':'TEXT','expert_mounted':'INT NOT NULL DEFAULT 0','icon':'VARCHAR(191)'}.items():conn.execute('ALTER TABLE mybot ADD '+name+' '+sql)
            conn.execute('ALTER TABLE mybot_run MODIFY id BIGINT NOT NULL AUTO_INCREMENT')
            conn.execute("ALTER TABLE mybot_run ADD origin VARCHAR(32) NOT NULL DEFAULT 'message'")
            conn.execute('CREATE TABLE app_settings(k VARCHAR(128) PRIMARY KEY,v TEXT,updated_at VARCHAR(40)) ENGINE=InnoDB')
            conn.executescript_native(product_schema(True)+microapp_schema(True))

    def setUp(self):
        base.ModelLedgerMysqlTests.setUp(self)
        self.directory=tempfile.TemporaryDirectory(prefix='microapp-native-inno-');self.addCleanup(self.directory.cleanup)
        def connected():return _TRANSACTION_CONNECTION.get() or self.connect()
        for target in ('app.micro_research_store.get_conn','app.micro_research_session.get_conn','invstbot_api.harness.microapp_store.get_conn'):
            p=patch(target,side_effect=connected);p.start();self.addCleanup(p.stop)
        p=patch.object(product,'_workspace_base',lambda:__import__('pathlib').Path(self.directory.name).resolve());p.start();self.addCleanup(p.stop)
        with self.connect() as conn:
            for table in ('invstbot_microapp_run','invstbot_microapp_actor','micro_research_candidate','micro_research_version','micro_research_session','micro_research_run','micro_research_app'):conn.execute('DELETE FROM '+table)
        self.owner=MicroAppStore()
        self.endpoint=HarnessEndpoint(base_url='https://unused.test',ca_file='unused',cert_file='unused',key_file='unused',instance_id='micro-native',runtime_version='test',build_sha='micro')
        self.app=product.create_app(1,'Micro actor','Build local content',10)
        self.run=product.create_run(1,self.app['id'],queued_for_control=True)

    @_transaction_retry
    def admit(self):
        with transaction_scope() as conn:
            self.owner.lock_actor(conn,1,self.app['id'])
            return self.owner.admit(conn,user_id=1,app_id=self.app['id'],micro_run_id=self.run['id'],endpoint=self.endpoint,runtime_pin='test:micro')

    def claim(self,row):
        lease=claim_turn(1,row['execution_bot_id'],row['root_run_id'],runtime_backend='agim')
        self.assertIsNotNone(lease)
        ctrl=TurnController.from_lease(1,row['execution_bot_id'],row['root_run_id'],lease)
        return self.owner.claim_domain(ctrl)

    def test_two_replicas_admit_one_private_root_and_actor_while_source_chat_runs(self):
        with ThreadPoolExecutor(max_workers=6) as pool:rows=list(pool.map(lambda _:self.admit(),range(12)))
        self.assertEqual(len({row['root_run_id'] for row in rows}),1)
        self.assertEqual(len({row['execution_bot_id'] for row in rows}),1)
        row=self.claim(rows[0]);self.assertTrue(row['active'])
        self.assertEqual(row['source_bot_id'],10);self.assertNotEqual(row['execution_bot_id'],10)
        self.controllers[0].assert_active()
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM micro_research_app').fetchone()['n'],1)
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_microapp_actor').fetchone()['n'],1)
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_microapp_run').fetchone()['n'],1)

    def test_current_read_guard_rejects_stale_epoch_and_stopped_domain(self):
        row=self.claim(self.admit())
        with self.connect() as conn:
            conn.execute('START TRANSACTION')
            self.assertTrue(guard_micro_domain(conn,row['root_run_id'],locking=False)['active'])
            with self.connect() as other:other.execute('UPDATE micro_research_session SET epoch=epoch+1 WHERE run_id=?',(row['micro_run_id'],))
            try:guard_micro_domain(conn,row['root_run_id'])
            except Exception as exc:
                if getattr(exc,'args',[None])[0]==1020:
                    conn.rollback()
                    with self.assertRaises(EngineConflict):guard_micro_domain(conn,row['root_run_id'])
                else:self.assertIsInstance(exc,EngineConflict)
            else:self.fail('stale epoch admitted')

    def test_domain_cancel_keeps_root_attempt_exposure_and_fences_epoch(self):
        row=self.claim(self.admit())
        with self.connect() as conn:
            conn.execute('UPDATE user_point_account SET reserved=7 WHERE user_id=1')
            conn.execute("UPDATE micro_research_run SET status='stopped' WHERE id=?",(row['micro_run_id'],))
            self.assertFalse(guard_micro_domain(conn,row['root_run_id'],locking=False,require_active=False)['active'])
        self.owner.revoke(row['root_run_id'])
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT reserved FROM user_point_account WHERE user_id=1').fetchone()['reserved'],7)
            self.assertEqual(conn.execute('SELECT phase FROM mybot_turn_state WHERE run_id=?',(row['root_run_id'],)).fetchone()['phase'],'cancelled')
            self.assertFalse(guard_micro_domain(conn,row['root_run_id'],require_active=False)['active'])

    def test_replicas_create_and_admit_one_active_product_run_despite_rr_snapshot(self):
        from app import service_role
        import invstbot_api.harness.microapp_store as module
        with self.connect() as conn:conn.execute("UPDATE micro_research_run SET status='failed' WHERE id=?",(self.run['id'],))
        for target,value in (('app.service_role._MICROAPP_ADMISSION_HOOK',None),('invstbot_api.harness.microapp_store._ROLLOUT',(False,frozenset()))):
            p=patch(target,value);p.start();self.addCleanup(p.stop)
        install_microapp_admission(HarnessSettings({'primary':self.endpoint},'primary'),{'INVSTBOT_MICROAPP_HARNESS_ENABLED':'1','INVSTBOT_MICROAPP_USER_IDS':'1'})
        def admit(_):
            try:return service_role.admit_microapp({'id':1},self.app['id'])
            except HTTPException as exc:
                self.assertEqual(exc.status_code,409);return None
        with ThreadPoolExecutor(max_workers=6) as pool:results=list(pool.map(admit,range(12)))
        self.assertEqual(sum(value is not None for value in results),1)
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM micro_research_run WHERE status IN ('queued','running')").fetchone()['n'],1)
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_microapp_run').fetchone()['n'],1)
