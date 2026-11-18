"""Run state machine, failure taxonomy, stage telemetry and the microapp_build harness surface."""
import ast
import json
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import config, micro_research_generation as generation
from app import micro_research_store as store
from app.agent_harness import AgentSurface
from app.db import get_conn
from app.micro_research_observability import METRICS, StageClock, emit, run_health
from app.micro_research_state import (
    FAILURES, InvalidRunTransition, TRANSITIONS, app_phase, assert_transition, can_transition,
    classify_failure, run_phase,
)
from app.points import reset_reserved_column_cache
from tests.micro_p1_fixtures import browser_check, plan_call

APP_DIR = Path(__file__).resolve().parents[1] / "app"
MANIFEST = {"schema_version": 1, "title": "公开行情", "summary": "行情观察",
            "entry": "index.html", "layout": "adaptive", "permissions": ["quote"]}
HTML = '''<!doctype html><html lang="zh"><head><title>公开行情</title></head><body><main><h1>公开行情</h1>
<p id="price">加载中</p><button id="refresh">刷新</button></main><script>async function refresh(){try{const d=await
invstbotMicro.quote({symbol:'600570',market:'CN'});document.querySelector('#price').textContent=Number(d.quote.price).toFixed(2)}
catch(e){document.querySelector('#price').textContent='暂不可用'}}document.querySelector('#refresh').addEventListener('click',refresh);refresh()</script></body></html>'''
USAGE = {"input_tokens": 2000, "output_tokens": 2000, "cached_input_tokens": 0}


class StateMachineTests(unittest.TestCase):
    def test_transition_table_is_closed_and_forward_only(self):
        self.assertEqual(set(TRANSITIONS), {"queued", "running", "passed", "failed", "stopped", "discarded", "saved", "published"})
        for current, targets in TRANSITIONS.items():
            self.assertTrue(targets <= set(TRANSITIONS), current)
            self.assertTrue(can_transition(current, current))
        self.assertTrue(can_transition("queued", "running"))
        self.assertTrue(can_transition("passed", "saved"))
        self.assertTrue(can_transition("saved", "published"))
        for current, target in (("queued", "passed"), ("failed", "running"), ("published", "saved"),
                                ("discarded", "passed"), ("stopped", "running"), ("saved", "discarded"),
                                ("running", "nonsense")):
            with self.subTest(current=current, target=target):
                self.assertFalse(can_transition(current, target))
                with self.assertRaises(InvalidRunTransition) as raised:
                    assert_transition(current, target)
                self.assertEqual(raised.exception.status_code, 409)

    def test_every_failure_has_an_owner_action(self):
        for code, info in FAILURES.items():
            self.assertEqual(code, info.code)
            self.assertIn(info.action, {"retry", "edit_request", "recharge", "contact_admin", "new_app"})
        self.assertTrue(classify_failure("browser_pool_exhausted").retryable)
        self.assertFalse(classify_failure("insufficient_points").retryable)
        # Free text (stack traces, provider messages) never becomes a public code.
        self.assertEqual(classify_failure("Traceback: secret at /srv/x").code, "generation_failed")

    def test_run_phase_projection(self):
        cases = [
            ({"status": "queued", "progress": [{"stage": "prepare"}]}, "generating"),
            ({"status": "running", "progress": [{"stage": "prepare"}, {"stage": "generating"}]}, "generating"),
            ({"status": "running", "progress": [{"stage": "generating"}, {"stage": "business_acceptance"}]}, "validating"),
            ({"status": "passed"}, "candidate"),
            ({"status": "saved"}, "draft_saved"),
            ({"status": "published"}, "published"),
            ({"status": "failed", "error": "browser_unavailable"}, "failed_retryable"),
            ({"status": "failed", "error": "coding_model_unavailable"}, "failed_terminal"),
            ({"status": "stopped", "error": "generation_stopped"}, "stopped"),
            ({"status": "discarded"}, "discarded"),
        ]
        for run, phase in cases:
            with self.subTest(run=run):
                self.assertEqual(run_phase(run)["phase"], phase)
        interrupted = run_phase({"status": "running", "progress": [{"stage": "testing"}],
                                 "recovery": {"resumable": True}})
        self.assertEqual((interrupted["phase"], interrupted["interrupted"], interrupted["action"]),
                         ("validating", True, "resume"))
        failed = run_phase({"status": "failed", "error": "insufficient_points"})
        self.assertEqual(failed["failure"], {"code": "insufficient_points", "retryable": False,
                                             "action": "recharge", "category": "account"})

    def test_app_phase(self):
        self.assertEqual(app_phase(0, 0, None), "drafting")
        self.assertEqual(app_phase(0, 0, {"status": "running", "progress": []}), "generating")
        self.assertEqual(app_phase(2, 1, {"status": "running", "progress": [{"stage": "testing"}]}), "validating")
        self.assertEqual(app_phase(2, 2, {"status": "failed", "error": "self_test_failed"}), "published")
        self.assertEqual(app_phase(2, 1, {"status": "saved"}), "draft_saved")
        self.assertEqual(app_phase(0, 0, {"status": "failed", "error": "self_test_failed"}), "failed_retryable")
        self.assertEqual(app_phase(1, 1, {"status": "passed"}), "candidate")


class StoreTransitionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.tmp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.tmp.name) / "work", create=True)]
        for item in self.patches:
            item.start()
        with get_conn() as conn:
            conn.executescript("CREATE TABLE user(id INTEGER PRIMARY KEY); INSERT INTO user VALUES(1);"
                               "CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER); INSERT INTO mybot VALUES(10,1);")
        self.app = store.create_app(1, "价格观察", "显示600570的行情", 10)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def test_store_rejects_skipped_and_backward_transitions(self):
        run = store.create_run(1, self.app["id"])
        self.assertEqual(run["lifecycle"]["phase"], "generating")
        with self.assertRaises(InvalidRunTransition):
            store.finish_run(1, self.app["id"], run["id"], "passed", artifact_hash="x")
        with self.assertRaises(HTTPException):
            store.discard_run(1, self.app["id"], run["id"])
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        store.finish_run(1, self.app["id"], run["id"], "failed", error="Traceback (most recent call last): /srv/secret")
        failed = store.get_run(1, self.app["id"], run["id"])
        self.assertEqual(failed["error"], "generation_failed")
        self.assertEqual(failed["lifecycle"]["phase"], "failed_retryable")
        self.assertEqual(failed["lifecycle"]["action"], "edit_request")
        with self.assertRaises(HTTPException):
            store.update_run(1, self.app["id"], run["id"], status="running")
        self.assertEqual(store.get_app(1, self.app["id"])["phase"], "failed_retryable")

    def test_new_app_is_drafting(self):
        self.assertEqual(self.app["phase"], "drafting")


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        METRICS.reset()

    def test_stage_clock_times_stages_and_outcome(self):
        now = [100.0]
        clock = StageClock(app_id="a" * 32, run_id="b" * 32, trace_id="trace-micro-x", clock=lambda: now[0])
        with self.assertLogs("app.micro_research.telemetry", logging.INFO) as logs:
            clock.enter("prepare")
            now[0] += 0.5
            clock.enter("generating")
            clock.enter("generating")
            now[0] += 2
            clock.enter("testing")
            now[0] += 1
            record = clock.finish("failed", error_code="self_test_failed", calls_used=3, repairs=1)
        self.assertEqual(clock.durations, {"prepare": 500, "generating": 2000, "testing": 1000})
        self.assertEqual(record["duration_ms"], 3500)
        self.assertEqual(record["error_code"], "self_test_failed")
        lines = [json.loads(record.getMessage().split(" ", 1)[1]) for record in logs.records]
        self.assertEqual([line["stage"] for line in lines if line["event"] == "stage"], ["prepare", "generating", "testing"])
        self.assertEqual(lines[-1]["event"], "run")
        snapshot = METRICS.snapshot()
        self.assertEqual(snapshot["stages"]["testing"]["failures"], 1)
        self.assertEqual(snapshot["stages"]["generating"]["p50_ms"], 2000)
        self.assertEqual(snapshot["outcomes"], {"self_test_failed": 1})

    def test_emit_drops_unknown_fields(self):
        with self.assertLogs("app.micro_research.telemetry", logging.INFO) as logs:
            payload = emit("stage", app_id="a", stage="x", prompt="secret prompt", html="<html>")
        self.assertNotIn("prompt", payload)
        self.assertNotIn("secret", logs.output[0])


class GenerationHarnessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        METRICS.reset()
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.temp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.temp.name) / "work", create=True),
                        patch("app.micro_research_tools.run_business_acceptance", new=AsyncMock(side_effect=browser_check)),
                        patch("app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)),
                        patch("app.micro_research_quality_config.get_micro_research_quality", return_value={"vision_mode": "off"}),
                        patch.object(generation, "resolve_mybot_model", return_value=SimpleNamespace(key="mybot_flash")),
                        patch("app.micro_research_validation.browser_preflight", return_value={"ok": True}),
                        patch.object(generation, "gate_generation")]
        for item in self.patches:
            item.start()
        reset_reserved_column_cache()
        with get_conn() as conn:
            conn.executescript('''CREATE TABLE user(id INTEGER PRIMARY KEY); INSERT INTO user VALUES(1);
              CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER); INSERT INTO mybot VALUES(1,1);
              CREATE TABLE user_point_account(user_id INTEGER PRIMARY KEY,balance INTEGER NOT NULL,total_granted INTEGER NOT NULL,reserved INTEGER NOT NULL,updated_at TEXT);
              INSERT INTO user_point_account VALUES(1,10000,10000,0,'');
              CREATE TABLE user_point_transaction(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,delta INTEGER,type TEXT,model_key TEXT,tokens_input INTEGER,tokens_output INTEGER,points INTEGER,ref_id TEXT,note TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(user_id,type,ref_id));
              CREATE TABLE model(key TEXT PRIMARY KEY,price_per_1k_input REAL,price_per_1k_output REAL);
              INSERT INTO model VALUES('mybot_flash',0.57,2.30);''')
        self.app = store.create_app(1, "行情", "查看600570价格", 1)
        self.run = store.create_run(1, self.app["id"])
        store.update_run(1, self.app["id"], self.run["id"], progress=[
            {"stage": "prepare", "message": "准备生成", "limits": {**store.LEGACY_RUN_LIMITS.to_dict(), "max_calls": 2}}])

    def tearDown(self):
        reset_reserved_column_cache()
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    async def test_codegen_runs_as_microapp_build_harness_run(self):
        responses = [{"content": "", "usage": USAGE, "tool_calls": [plan_call(), *[
            {"id": str(i), "type": "function", "function": {"name": "invstbot_write_file",
             "arguments": json.dumps({"path": name, "content": value})}}
            for i, (name, value) in enumerate((("manifest.json", json.dumps(MANIFEST)), ("index.html", HTML)))]]},
            {"content": "已完成。", "usage": USAGE, "tool_calls": [
                {"id": f"seal-{index}", "type": "function", "function": {"name": name, "arguments": "{}"}}
                for index, name in enumerate(("invstbot_test", "invstbot_visual_qa", "invstbot_business_acceptance", "invstbot_micro_candidate"))]}]
        dispatched = []
        events = []
        real = generation.execute_async_agent_run

        async def spy(spec, **kwargs):
            dispatched.append(spec)
            sink = kwargs["on_event"]

            def tee(event):
                events.append(event)
                sink(event)
            return await real(spec, **{**kwargs, "on_event": tee})

        with patch.object(generation, "chat_completion", side_effect=lambda *a, **k: responses.pop(0)), \
                patch.object(generation, "execute_async_agent_run", side_effect=spy):
            await generation.generate_app(1, self.app["id"], self.run["id"])
        result = store.get_run(1, self.app["id"], self.run["id"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["lifecycle"]["phase"], "candidate")
        identity = dispatched[0].identity
        self.assertEqual(identity.surface, AgentSurface.MICROAPP_BUILD)
        self.assertEqual((identity.run_id, identity.trace_id, identity.session_id),
                         (f"micro-{self.run['id']}", f"trace-micro-{self.run['id']}", self.run["id"]))
        for event in events:
            self.assertEqual(event["agent_surface"], "microapp_build")
            self.assertEqual(event["trace_id"], identity.trace_id)
        kinds = [event["kind"] for event in events]
        self.assertEqual(kinds.count("model_call"), 2)
        self.assertEqual(kinds[-1], "micro_run_finished")
        self.assertIn("business_acceptance", [event.get("stage") for event in events])
        self.assertTrue(all(isinstance(entry.get("ts"), int) for entry in result["progress"][1:]))
        self.assertEqual(METRICS.snapshot()["outcomes"], {"passed": 1})
        health = run_health(24)
        self.assertEqual((health["runs"], health["success_rate"]), (1, 1.0))

    async def test_failure_records_classified_outcome(self):
        with patch.object(generation, "chat_completion", new=AsyncMock(return_value={"content": "", "usage": {}})):
            await generation.generate_app(1, self.app["id"], self.run["id"])
        result = store.get_run(1, self.app["id"], self.run["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["lifecycle"]["phase"], "failed_retryable")
        self.assertEqual(METRICS.snapshot()["outcomes"], {result["error"]: 1})
        health = run_health(24)
        self.assertEqual(health["success_rate"], 0.0)
        self.assertEqual(health["failures"], {result["error"]: 1})


class CodegenBoundaryLint(unittest.TestCase):
    def test_micro_research_has_one_model_call_site(self):
        """Every model request must pass the session ledger and cancel fence in model_call."""
        sites = []
        for path in sorted(APP_DIR.glob("micro_research*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module in {"agent_runtime", "mybot_local"}:
                    names = {alias.name for alias in node.names}
                    self.assertFalse(names & {"run_agent", "run_mybot_research"}, path.name)
                if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "chat_completion":
                    sites.append(path.name)
        self.assertEqual(sites, ["micro_research_generation.py"])
        source = (APP_DIR / "micro_research_generation.py").read_text(encoding="utf-8")
        model_call = source[source.index("async def model_call("):source.index("async def checkpoint(")]
        self.assertIn("chat_completion(", model_call)
        self.assertIn("reserve_model_call", model_call)


class HealthEndpointTests(unittest.TestCase):
    def test_admin_health_requires_admin_and_reports(self):
        from app import micro_research_admin
        from app.templates import get_admin_user
        api = FastAPI()
        api.include_router(micro_research_admin.health_router)
        with TestClient(api) as client:
            api.dependency_overrides[get_admin_user] = lambda: (_ for _ in ()).throw(HTTPException(403))
            self.assertEqual(client.get("/api/admin/micro-research/health").status_code, 403)
            api.dependency_overrides[get_admin_user] = lambda: {"id": 1}
            with patch("app.micro_research_observability.run_health", return_value={"runs": 0}):
                body = client.get("/api/admin/micro-research/health?hours=6").json()
        self.assertEqual(body["runs"], {"runs": 0})
        self.assertIn("stages", body["process"])
        self.assertEqual(set(body["browser"]), {"ok", "preflight", "playwright", "pool"})
        self.assertIn(body["browser"]["pool"]["circuit"], {"closed", "open", "half_open"})
        self.assertIn("golden", body)

    def test_browser_probe_goes_through_the_pool(self):
        from app import micro_research_admin
        from app.templates import get_admin_user
        api = FastAPI()
        api.include_router(micro_research_admin.health_router)
        runner = AsyncMock(return_value={"ok": True, "errors": []})
        with TestClient(api) as client, patch("app.micro_research_validation._spawn_browser_runner", runner):
            api.dependency_overrides[get_admin_user] = lambda: (_ for _ in ()).throw(HTTPException(403))
            self.assertEqual(client.post("/api/admin/micro-research/browser-probe").status_code, 403)
            api.dependency_overrides[get_admin_user] = lambda: {"id": 1}
            body = client.post("/api/admin/micro-research/browser-probe").json()
        self.assertTrue(body["ok"])
        self.assertEqual(runner.await_args.args[0]["mode"], "test")
        self.assertIn("pool", body["browser"])


if __name__ == "__main__":
    unittest.main()
