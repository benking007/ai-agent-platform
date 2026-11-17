"""Real socket-only disposable MySQL queue and cross-process-role locking."""
from concurrent.futures import ThreadPoolExecutor
import os
import sys
from unittest.mock import patch
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_mybot_research_mysql as mysql  # noqa: E402
from app.service_commands import command_schema,enqueue_http,owned_command,_claim,_finish
from app.control_process import ControlProcessLock


@unittest.skipUnless(os.environ.get("MYBOT_RESEARCH_MYSQL_SOCKET"),"disposable socket-only MySQL not configured")
class ServiceRoleMysqlTests(unittest.TestCase):
    connect=classmethod(mysql.ResearchMysqlTests.connect.__func__)
    tearDownClass=classmethod(mysql.ResearchMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        mysql.ResearchMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:
            conn.execute("CREATE TABLE user(id BIGINT PRIMARY KEY,enabled INTEGER NOT NULL,token_version BIGINT NOT NULL) ENGINE=InnoDB")
            conn.execute("INSERT INTO user VALUES(1,1,0),(2,1,0)")
            conn.executescript_native(command_schema(True))

    def setUp(self):
        with self.connect() as conn: conn.execute("DELETE FROM invstbot_service_command")
        for target in ("app.db.get_conn","app.service_commands.get_conn","app.control_process.get_conn","app.mybot_user_event_store.get_conn"):
            replacement=patch(target,side_effect=self.connect)
            replacement.start(); self.addCleanup(replacement.stop)

    def test_mysql_durable_queue_unique_admission_and_exact_result(self):
        def enqueue(_): return enqueue_http({"id":1,"token_version":0},"POST","/api/mybots/10/research","",{"question":"q"},"same")
        with ThreadPoolExecutor(max_workers=8) as pool:
            commands=list(pool.map(enqueue,range(16)))
        self.assertEqual(len({row["id"] for row in commands}),1)
        row=_claim("worker")
        _finish(row["id"],"worker",{"status":200,"body":{"answer":"q"}})
        self.assertEqual(owned_command(1,row["id"])["result"],{"status":200,"body":{"answer":"q"}})

    def test_mysql_cancel_priority_and_lost_command_never_replayed(self):
        for i in range(5): enqueue_http({"id":1,"token_version":0},"POST","/api/mybots/10/research","",{},f"ordinary-{i}")
        cancel=enqueue_http({"id":1,"token_version":0},"POST","/api/automations/10/cancel","",{},"stop")
        first=_claim("dead",True)
        self.assertEqual(first["id"],cancel["id"])
        with self.connect() as conn: conn.execute("UPDATE invstbot_service_command SET lease_until='2020-01-01' WHERE id=?",(first["id"],))
        self.assertIsNone(_claim("new",True))
        self.assertEqual(owned_command(1,first["id"])["status"],"uncertain")

    def test_mysql_single_control_owner_uses_database_advisory_lock(self):
        first=ControlProcessLock().acquire()
        try:
            self.assertTrue(first.owned())
            with self.assertRaises(RuntimeError): ControlProcessLock().acquire()
        finally: first.close()
        again=ControlProcessLock().acquire(); again.close()

    def test_mysql_user_events_are_monotonic_cross_hub_and_owner_scoped(self):
        from app.mybot_events import SqlUserEventHub
        control,api=SqlUserEventHub(),SqlUserEventHub()
        first=control.publish(1,"run_started",bot_id=10,run_id=100)
        finished=control.publish(1,"run_finished",bot_id=10,run_id=100,status="succeeded")
        self.assertGreater(finished["seq"],first["seq"])
        self.assertEqual(api.events_after(1,first["seq"]),[finished])
        self.assertEqual(api.events_after(2,0),[])
