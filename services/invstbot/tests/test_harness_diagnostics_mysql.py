"""Read-only diagnostics against actual InnoDB and indexed metadata windows."""
import os
import unittest

import test_mybot_research_mysql as mysql

from app.mybot_harness_binding import harness_binding_schema
from invstbot_api.agent_gateway.ledger_schema import mysql_ledger_schema
from invstbot_api.agent_gateway.schema import gateway_schema
from invstbot_api.harness.children import child_schema
from invstbot_api.harness.child_runtime_store import child_runtime_schema
from invstbot_api.harness.microapp_store import microapp_schema
from invstbot_api.harness.store import engine_schema
from invstbot_api.harness.diagnostics import collect_snapshot


@unittest.skipUnless(os.environ.get('MYBOT_RESEARCH_MYSQL_SOCKET'),'disposable socket-only MySQL not configured')
class DiagnosticsMysqlTests(unittest.TestCase):
    connect=classmethod(mysql.ResearchMysqlTests.connect.__func__)
    tearDownClass=classmethod(mysql.ResearchMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        mysql.ResearchMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:
            conn.executescript_native(harness_binding_schema(True)+engine_schema(True)+gateway_schema(True)+mysql_ledger_schema()+child_schema(True)+child_runtime_schema(True)+microapp_schema(True))
            conn.execute('CREATE TABLE user_point_account(user_id BIGINT PRIMARY KEY,balance BIGINT,reserved BIGINT) ENGINE=InnoDB')

    def setUp(self):
        with self.connect() as conn:
            conn.execute('DELETE FROM invstbot_model_attempt');conn.execute('DELETE FROM invstbot_model_root_hold')
            conn.execute('DELETE FROM user_point_account')
            conn.execute('INSERT INTO user_point_account VALUES(1,10000,70),(2,10000,100)')
            conn.execute("INSERT INTO invstbot_model_root_hold VALUES(100,1,10,'synthetic','{}',40,40,'held','now')")
            columns=('http_attempt_id,user_id,bot_id,run_id,execution_id,fencing_token,model_step_id,model_call_id,request_sha256,model_key,budget_phase,stage,requested_input,requested_output,final_projection_input,budget_attempt_id,reserved_input,reserved_output,held_points,pricing_json,price_version,status,created_at,updated_at')
            values=('attempt-1',1,10,100,'execution-1',1,'step-1','call-1','0'*64,'test','running','primary',10,10,10,'budget-1',10,10,40,'{}','test-v1','unknown','now','now')
            conn.execute('INSERT INTO invstbot_model_attempt('+columns+') VALUES('+','.join('?' for _ in values)+')',values)

    def test_actual_mysql_statement_conservation_capacity_and_no_writes(self):
        with self.connect() as conn:
            before=conn.execute('SELECT reserved FROM user_point_account WHERE user_id=1').fetchone()[0]
            snapshot=collect_snapshot(conn,limit=10)
            self.assertEqual(snapshot['database_engine'],'mysql')
            self.assertEqual(snapshot['schema']['invstbot_harness_child'],'ready')
            self.assertEqual(snapshot['schema']['invstbot_retention_session'],'not_installed')
            self.assertEqual(snapshot['accounts']['shortfall_points'],10)
            self.assertEqual(snapshot['accounts']['unknown_held_points_sampled'],40)
            self.assertIn('invstbot_model_attempt',snapshot['capacity']['tables'])
            self.assertEqual(snapshot['capacity']['source'],'information_schema_estimates')
            self.assertFalse(snapshot['control_ownership']['present'])
            self.assertEqual(conn.execute('SELECT reserved FROM user_point_account WHERE user_id=1').fetchone()[0],before)

    def test_advisory_control_owner_is_observed_without_stealing_lease(self):
        import hashlib
        lock='invstbot-control:'+hashlib.sha256(self.database.encode()).hexdigest()[:40]
        with self.connect() as owner,self.connect() as observer:
            self.assertEqual(owner.execute('SELECT GET_LOCK(?,0)',(lock,)).fetchone()[0],1)
            self.assertTrue(collect_snapshot(observer,limit=2)['control_ownership']['present'])
            self.assertEqual(owner.execute('SELECT IS_USED_LOCK(?)=CONNECTION_ID()',(lock,)).fetchone()[0],1)
            owner.execute('SELECT RELEASE_LOCK(?)',(lock,))
