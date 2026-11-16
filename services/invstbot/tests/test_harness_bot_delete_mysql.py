"""Hard deletion and model exposure in real disposable InnoDB transactions."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

import test_agim_model_ledger_mysql as fixture
from test_agim_model_ledger import reserve,settle
from app import config,mybot_delete
from app.mybot_turn_store import control_turn
from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
from invstbot_api.agent_gateway.schema import gateway_schema
from invstbot_api.harness.store import engine_schema
from invstbot_api.harness.children import child_schema
from invstbot_api.harness.child_runtime_store import child_runtime_schema


@unittest.skipUnless(os.environ.get('MYBOT_RESEARCH_MYSQL_SOCKET'),'disposable socket-only MySQL not configured')
class BotDeleteMysqlTests(unittest.TestCase):
    connect=classmethod(fixture.ModelLedgerMysqlTests.connect.__func__)
    tearDownClass=classmethod(fixture.ModelLedgerMysqlTests.tearDownClass.__func__)
    account=fixture.ModelLedgerMysqlTests.account

    @classmethod
    def setUpClass(cls):
        fixture.ModelLedgerMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:conn.executescript_native(gateway_schema(True)+engine_schema(True)+child_schema(True)+child_runtime_schema(True))

    def setUp(self):
        fixture.ModelLedgerMysqlTests.setUp(self)
        directory=tempfile.TemporaryDirectory(prefix='w7-bot-delete-');self.addCleanup(directory.cleanup)
        p=patch.multiple(config,ARTIFACTS_ROOT=Path(directory.name)/'artifacts',UPLOAD_DIR=str(Path(directory.name)/'uploads'))
        p.start();self.addCleanup(p.stop)

    def cancel(self):
        control_turn(1,10,100,'cancel',expected_plan_version=1,client_request_id='delete-native')
        with self.connect() as conn:conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE run_id=100")

    def test_final_and_never_sent_release_and_late_delete_failure_rolls_back_atomically(self):
        reserve(self.ctrl);self.cancel();before=self.account()
        with self.connect() as conn:
            conn.executescript_native("CREATE TRIGGER reject_native_delete BEFORE DELETE ON mybot FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='injected failure';")
        try:
            with self.assertRaises(Exception):mybot_delete.delete_owned_bot(1,10)
            self.assertEqual(self.account(),before)
            with self.connect() as conn:
                self.assertEqual(conn.execute('SELECT status FROM invstbot_model_attempt').fetchone()[0],'reserved')
                self.assertEqual(conn.execute('SELECT held_points FROM invstbot_model_root_hold').fetchone()[0],100)
        finally:
            with self.connect() as conn:conn.executescript_native('DROP TRIGGER reject_native_delete;')
        mybot_delete.delete_owned_bot(1,10)
        self.assertEqual(self.account(),(1000,0))
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT status FROM invstbot_model_attempt').fetchone()[0],'released')
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM mybot_run WHERE id=100').fetchone()[0],0)

    def test_unknown_keeps_subject_until_late_usage_is_settled(self):
        reserve(self.ctrl);ledger=ModelAttemptLedger();ledger.begin_send(self.ctrl,'http-1');ledger.mark_unknown('http-1');self.cancel()
        with self.assertRaises(HTTPException) as error:mybot_delete.delete_owned_bot(1,10)
        self.assertEqual(error.exception.status_code,409);self.assertEqual(self.account(),(1000,200))
        settle();charged=self.account()
        mybot_delete.delete_owned_bot(1,10)
        self.assertEqual(self.account(),charged)
        with self.connect() as conn:self.assertEqual(conn.execute('SELECT COUNT(*) FROM invstbot_model_settlement').fetchone()[0],1)

    def test_repeatable_read_snapshot_cannot_hide_newly_cancelled_unknown_attempt(self):
        original=mybot_delete.lock_owned_bot
        injected=False
        def commit_unknown():
            reserve(self.ctrl);ledger=ModelAttemptLedger();ledger.begin_send(self.ctrl,'http-1');ledger.mark_unknown('http-1');self.cancel()
        def stale_snapshot(conn,*args):
            nonlocal injected
            # The transaction's old consistent view predates the provider send.
            conn.execute('SELECT status FROM mybot_run WHERE id=100').fetchone()
            if not injected:
                injected=True
                with ThreadPoolExecutor(max_workers=1) as pool:pool.submit(commit_unknown).result(timeout=10)
            return original(conn,*args)
        with patch.object(mybot_delete,'lock_owned_bot',side_effect=stale_snapshot):
            with self.assertRaises(HTTPException) as error:mybot_delete.delete_owned_bot(1,10)
        self.assertEqual(error.exception.status_code,409);self.assertEqual(self.account(),(1000,200))
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM mybot_turn_state WHERE run_id=100').fetchone()[0],1)
            self.assertEqual(conn.execute('SELECT status FROM invstbot_model_attempt').fetchone()[0],'unknown')
