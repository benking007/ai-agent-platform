# -*- coding: utf-8 -*-
# pylint: disable=import-outside-toplevel,missing-function-docstring,consider-using-with,unused-argument,too-many-arguments,too-many-positional-arguments,missing-class-docstring,wrong-import-position,too-few-public-methods,invalid-name
"""TaskRunner / 脚本协议 / run_automation_task 任务包分支。"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-scripts-art-")
_tasks = tempfile.mkdtemp(prefix="myfund-tasks-")
_prev_db = os.environ.get("DB_PATH")
_prev_art = os.environ.get("MYFUND_ARTIFACTS_ROOT")
_prev_tasks = os.environ.get("MYFUND_TASKS_ROOT")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
_orchestrator_patch = None
_balance_patch = None
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
os.environ["MYFUND_TASKS_ROOT"] = _tasks
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    global _orchestrator_patch
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
    os.environ["MYFUND_TASKS_ROOT"] = _tasks
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
    _orchestrator_patch = patch(
        "app.automation_orchestrator.run_orchestrated_agent_phase",
        side_effect=_test_orchestrated_phase,
    )
    _orchestrator_patch.start()
    global _balance_patch
    _balance_patch = patch("app.points.get_balance", return_value=1000)
    _balance_patch.start()


def tearDownModule():
    _orchestrator_patch.stop()
    _balance_patch.stop()
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_art is None:
        os.environ.pop("MYFUND_ARTIFACTS_ROOT", None)
    else:
        os.environ["MYFUND_ARTIFACTS_ROOT"] = _prev_art
    if _prev_tasks is None:
        os.environ.pop("MYFUND_TASKS_ROOT", None)
    else:
        os.environ["MYFUND_TASKS_ROOT"] = _prev_tasks
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from app import config as app_config  # noqa: E402
from app.automation_runner import run_automation_task  # noqa: E402
from app.db import ensure_automation_run_warning_column, init_db  # noqa: E402
from app.scripts_runner import (  # noqa: E402
    _SCRIPT_IMPORT_ALLOW,
    SNAPSHOT_ENV_MAX_BYTES,
    _fetch_fallback_quotes,
    _is_data_stage,
    _sanitize_script_env,
    _script_base_env,
    execution_asset_manifest,
    freeze_execution_package,
    load_task_package,
    notify_enabled,
    run_script,
    run_task_with_scripts,
    snapshot_env,
    task_definition_for_run,
    validate_fixed_script,
)


class _Proc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _task(tid=42, name="阈值监控", prompt="## 目标\n盯价格", task_type="W3_CONDITION"):
    return {
        "id": tid,
        "user_id": 1,
        "name": name,
        "description": "demo",
        "prompt": prompt,
        "task_type": task_type,
        "symbols": '["000426.SZ"]',
        "notify_channel": None,
    }


def _pkg(tmpdir, **extra):
    body = {
        "pipeline": ["fetch_quote.py", "compute_threshold.py"],
        "judge": extra.pop("judge", None),
        "needs_harness": extra.pop("needs_harness", False),
        "harness_role": "executor",
        "timeout_sec": 60,
        "retry": 1,
        "on_no_trigger": "silent",
        "params": {
            "symbol": "000426.SZ",
            "market": "A",
            "field": "last",
            "operator": "below",
            "threshold": 38.6,
        },
    }
    body.update(extra)
    body["_dir"] = str(tmpdir)
    return body


def _test_orchestrated_phase(
    task, pkg, _run_root, prompt, user_id, context, *, invoke, **_kwargs
):
    """Explicit orchestrator double; test fixtures never trigger legacy fallback."""
    from app.scripts_runner import _executor_allowlist

    result = invoke(
        prompt,
        role=str(pkg.get("harness_role") or "executor"),
        user_id=user_id,
        context=context,
        tools_allowlist=_executor_allowlist(pkg, task),
    )
    if isinstance(result, dict):
        result = dict(result)
        result.setdefault("final_action", "accept" if result.get("ok") else "fail")
        result.setdefault("orchestration", {"state": "test_double"})
    return result


class LoadTaskPackageTests(unittest.TestCase):
    def test_missing_returns_none(self):
        self.assertIsNone(load_task_package(404404))

    def test_execution_asset_manifest_fingerprints_package_code(self):
        with tempfile.TemporaryDirectory(prefix="strategy-assets-") as tmp:
            root = Path(tmp)
            scripts = root / "scripts"
            scripts.mkdir()
            target = scripts / "fetch.py"
            target.write_text("print('v1')\n", encoding="utf-8")
            (scripts / "README.txt").write_text("not executable", encoding="utf-8")
            first = execution_asset_manifest({"_dir": str(root)})
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0]["path"], "scripts/fetch.py")
            self.assertEqual(len(first[0]["sha256"]), 64)
            target.write_text("print('v2')\n", encoding="utf-8")
            second = execution_asset_manifest({"_dir": str(root)})
            self.assertNotEqual(first[0]["sha256"], second[0]["sha256"])

    def test_execution_package_is_frozen_per_run(self):
        with tempfile.TemporaryDirectory(prefix="strategy-source-") as source_tmp:
            with tempfile.TemporaryDirectory(prefix="strategy-run-") as run_tmp:
                source_root = Path(source_tmp)
                scripts = source_root / "scripts"
                scripts.mkdir()
                source = scripts / "fetch.py"
                source.write_text("print('v1')\n", encoding="utf-8")
                frozen = freeze_execution_package(
                    {"_dir": str(source_root), "pipeline": ["fetch.py"]},
                    run_tmp,
                )
                frozen_path = Path(frozen["_dir"]) / "scripts" / "fetch.py"
                self.assertEqual(frozen_path.read_text(encoding="utf-8"), "print('v1')\n")
                source.write_text("print('v2')\n", encoding="utf-8")
                recovered = freeze_execution_package(
                    {"_dir": str(source_root), "pipeline": ["fetch.py"]},
                    run_tmp,
                )
                self.assertEqual(
                    (Path(recovered["_dir"]) / "scripts" / "fetch.py").read_text(
                        encoding="utf-8"
                    ),
                    "print('v1')\n",
                )

    def test_execution_package_freezes_required_template_fallback(self):
        with tempfile.TemporaryDirectory(prefix="strategy-source-") as source_tmp:
            with tempfile.TemporaryDirectory(prefix="strategy-template-") as tmpl_tmp:
                with tempfile.TemporaryDirectory(prefix="strategy-run-") as run_tmp:
                    source_root = Path(source_tmp)
                    (source_root / "scripts").mkdir()
                    template_root = Path(tmpl_tmp)
                    fallback = template_root / "judge.py"
                    fallback.write_text("print('judge-v1')\n", encoding="utf-8")
                    with patch(
                        "app.scripts_runner.template_scripts_dir",
                        return_value=template_root,
                    ):
                        frozen = freeze_execution_package(
                            {
                                "_dir": str(source_root),
                                "pipeline": [],
                                "judge": "judge.py",
                            },
                            run_tmp,
                        )
                    copied = Path(frozen["_dir"]) / "scripts" / "judge.py"
                    self.assertEqual(copied.read_text(encoding="utf-8"), "print('judge-v1')\n")
                    fallback.write_text("print('judge-v2')\n", encoding="utf-8")
                    self.assertEqual(copied.read_text(encoding="utf-8"), "print('judge-v1')\n")

    def test_parses_task_json(self):
        dest = Path(_tasks) / "7"
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "task.json").write_text(
            json.dumps(
                {
                    "pipeline": ["fetch_quote.py"],
                    "needs_harness": False,
                    "timeout_sec": 30,
                    "retry": 2,
                }
            ),
            encoding="utf-8",
        )
        pkg = load_task_package(7)
        self.assertIsNotNone(pkg)
        self.assertEqual(pkg["pipeline"], ["fetch_quote.py"])
        self.assertFalse(pkg["needs_harness"])
        self.assertNotIn("timeout_sec", pkg)
        self.assertEqual(pkg["_ignored_fields"]["timeout_sec"], 30)
        self.assertEqual(pkg["retry"], 2)

    def test_invalid_json_returns_none(self):
        dest = Path(_tasks) / "8"
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "task.json").write_text("{not-json", encoding="utf-8")
        self.assertIsNone(load_task_package(8))


class SyntheticNotifyDefinitionTests(unittest.TestCase):
    """无磁盘包合成 definition 的 notify 优先级（281db2d 合成路径）。"""

    def test_params_notify_false_survives_synthesis(self):
        task = _task(tid=9010)
        task["params"] = {"notify": {"enabled": False}}
        definition = task_definition_for_run(9010, task, None)
        self.assertTrue(definition.get("_synthetic"))
        self.assertEqual(definition["notify"]["enabled"], False)
        self.assertFalse(notify_enabled(task, definition))
        self.assertFalse(notify_enabled(task, None))

    def test_no_notify_config_defaults_false(self):
        task = _task(tid=9011)
        definition = task_definition_for_run(9011, task, None)
        self.assertTrue(definition.get("_synthetic"))
        self.assertEqual(definition["notify"]["enabled"], False)
        self.assertFalse(notify_enabled(task, definition))
        self.assertFalse(notify_enabled(task, None))

    def test_params_notify_true_survives_synthesis(self):
        task = _task(tid=9012)
        task["params"] = {"notify": {"enabled": True}}
        definition = task_definition_for_run(9012, task, None)
        self.assertTrue(definition.get("_synthetic"))
        self.assertEqual(definition["notify"]["enabled"], True)
        self.assertTrue(notify_enabled(task, definition))
        self.assertTrue(notify_enabled(task, None))

    def test_synthetic_true_cannot_override_params_false(self):
        task = _task(tid=9013)
        task["params"] = {"notify": {"enabled": False}}
        leaked = {
            "notify": {"enabled": True},
            "_synthetic": True,
        }
        self.assertFalse(notify_enabled(task, leaked))

    def test_disk_package_without_notify_keeps_schema_default_true(self):
        task = _task(tid=9014)
        pkg = {"pipeline": ["fetch_quote.py"], "_dir": "/tmp"}
        self.assertTrue(notify_enabled(task, pkg))

    def test_notify_channel_without_enabled_is_explicit_on(self):
        task = _task(tid=9015)
        task["notify_channel"] = "email"
        definition = task_definition_for_run(9015, task, None)
        self.assertTrue(definition["notify"]["enabled"])
        self.assertEqual(definition["notify"].get("channel"), "email")
        self.assertTrue(notify_enabled(task, definition))

    def test_params_false_overrides_notify_channel(self):
        task = _task(tid=9016)
        task["notify_channel"] = "email"
        task["params"] = {"notify": {"enabled": False}}
        definition = task_definition_for_run(9016, task, None)
        self.assertEqual(definition["notify"]["enabled"], False)
        self.assertFalse(notify_enabled(task, definition))


class RunScriptTests(unittest.TestCase):
    def test_cancel_stops_real_script_process_without_retry(self):
        event = threading.Event()
        processes = []
        popen = subprocess.Popen

        def capture_process(*args, **kwargs):
            process = popen(*args, **kwargs)
            processes.append(process)
            return process

        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "wait.py"
            started = script.with_suffix(".started")
            script.write_text(
                "from pathlib import Path\nimport subprocess, sys, time\n"
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                "Path(__file__).with_suffix('.started').touch()\n"
                "time.sleep(30)\n",
                encoding="utf-8",
            )
            with (
                patch(
                    "app.scripts_runner.subprocess.Popen", side_effect=capture_process
                ),
                ThreadPoolExecutor(max_workers=1) as pool,
            ):
                future = pool.submit(
                    run_script, str(script), {"_cancel_event": event, "retry": 2}
                )
                try:
                    deadline = time.monotonic() + 3
                    while not started.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(started.exists())
                    event.set()
                    with self.assertRaises(asyncio.CancelledError):
                        future.result(timeout=2)
                    self.assertEqual(len(processes), 1)
                    self.assertIsNotNone(processes[0].poll())
                finally:
                    event.set()

    def test_script_with_cancel_event_still_returns_normal_result(self):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "ok.py"
            script.write_text(
                'print(\'{"ok":true,"data":{"value":42}}\')\n', encoding="utf-8"
            )
            result = run_script(str(script), {"_cancel_event": threading.Event()})
        self.assertTrue(result["ok"])
        self.assertEqual(result["data"]["value"], 42)

    @patch("app.scripts_runner.subprocess.run")
    def test_success_parses_single_line_json(self, mock_run):
        mock_run.return_value = _Proc('{"ok":true,"data":{"last":10}}\n')
        out = run_script("/tmp/fetch.py", {"task_id": 1, "date": "2026-08-27"})
        self.assertTrue(out["ok"])
        self.assertEqual(out["data"]["last"], 10)
        argv = mock_run.call_args[0][0]
        self.assertEqual(argv[1], "/tmp/fetch.py")
        self.assertIn("--task-id", argv)
        self.assertIn("1", argv)
        self.assertIn("--date", argv)
        self.assertIn("2026-08-27", argv)

    @patch("app.scripts_runner.subprocess.run")
    def test_nonzero_exit_fails(self, mock_run):
        mock_run.return_value = _Proc(stderr="boom", returncode=2)
        out = run_script("/tmp/x.py", {"task_id": 1, "date": "2026-08-27", "retry": 0})
        self.assertFalse(out["ok"])
        self.assertIn("boom", out["error"])

    @patch("app.scripts_runner.subprocess.run")
    def test_timeout_fails(self, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="x", timeout=60)
        out = run_script(
            "/tmp/x.py", {"task_id": 1, "date": "2026-08-27", "retry": 0}
        )
        self.assertFalse(out["ok"])
        self.assertIn("超时", out["error"])

    @patch("app.scripts_runner.subprocess.run")
    def test_invalid_json_fails(self, mock_run):
        mock_run.return_value = _Proc("not-json\n")
        out = run_script("/tmp/x.py", {"task_id": 1, "date": "2026-08-27", "retry": 0})
        self.assertFalse(out["ok"])
        self.assertIn("JSON", out["error"])

    @patch("app.scripts_runner.subprocess.run")
    def test_retry_then_success(self, mock_run):
        mock_run.side_effect = [
            _Proc(stderr="flaky", returncode=1),
            _Proc('{"ok":true,"data":{"x":1}}\n'),
        ]
        out = run_script("/tmp/x.py", {"task_id": 1, "date": "2026-08-27", "retry": 1})
        self.assertTrue(out["ok"])
        self.assertEqual(out["data"]["x"], 1)
        self.assertEqual(mock_run.call_count, 2)

    def test_sanitize_script_env_drops_loader_keys(self):
        cleaned = _sanitize_script_env(
            {
                "PYTHONPATH": "/tmp/evil",
                "LD_PRELOAD": "libevil.so",
                "FOO": "bar",
                "PATH": "/tmp/bin",
                "pythonhome": "/tmp/home",
            }
        )
        self.assertEqual(cleaned, {"FOO": "bar"})

    def test_script_base_env_does_not_inherit_service_secrets(self):
        cleaned = _script_base_env(
            {
                "PATH": "/usr/bin",
                "LANG": "zh_CN.UTF-8",
                "JWT_SECRET": "must-not-leak",
                "MYFUND_DB_PASSWORD": "must-not-leak",
                "OPENAI_API_KEY": "must-not-leak",
                "MYFUND_FIN_DATA_BASE": "http://fin-data:8000",
                "MYFUND_IFUND_TOKEN": "task-scoped-token",
            }
        )
        self.assertEqual(
            cleaned,
            {
                "PATH": "/usr/bin",
                "LANG": "zh_CN.UTF-8",
                "MYFUND_FIN_DATA_BASE": "http://fin-data:8000",
                "MYFUND_IFUND_TOKEN": "task-scoped-token",
            },
        )

    @patch("app.scripts_runner.subprocess.run")
    def test_routine_script_env_drops_legacy_bases(self, mock_run):
        mock_run.return_value = _Proc('{"ok":true,"data":{}}\n')
        with patch.dict(
            os.environ,
            {
                "FIN_DATA_BASE_URL": "http://legacy:8000",
                "MYFUND_FIN_DATA_BASE": "http://legacy:8000",
                "FINANCEDB_BASE_URL": "https://api.open.invstbot.com",
            },
        ):
            run_script(
                "/tmp/tech_snapshot.py",
                {
                    "task_id": 1,
                    "date": "2026-09-18",
                    "retry": 0,
                    "env": {"FIN_DATA_BASE_URL": "http://injected"},
                },
            )
            routine = mock_run.call_args.kwargs["env"]
            run_script(
                "/srv/data/scripts/metals_snapshot/main.py",
                {"task_id": 1, "date": "2026-09-18", "retry": 0},
            )
            copied = mock_run.call_args.kwargs["env"]
            run_script(
                "/tmp/trend_scan.py",
                {"task_id": 1, "date": "2026-09-18", "retry": 0},
            )
            other = mock_run.call_args.kwargs["env"]
        self.assertNotIn("FIN_DATA_BASE_URL", routine)
        self.assertNotIn("MYFUND_FIN_DATA_BASE", routine)
        self.assertEqual(routine["FINANCEDB_BASE_URL"], "https://api.open.invstbot.com")
        self.assertNotIn("FIN_DATA_BASE_URL", copied)
        self.assertNotIn("MYFUND_FIN_DATA_BASE", copied)
        self.assertEqual(other["FIN_DATA_BASE_URL"], "http://legacy:8000")
        self.assertEqual(other["MYFUND_FIN_DATA_BASE"], "http://legacy:8000")

    @patch("app.scripts_runner.subprocess.run")
    def test_extra_env_cannot_override_pythonpath(self, mock_run):
        mock_run.return_value = _Proc('{"ok":true,"data":{}}\n')
        run_script(
            "/tmp/x.py",
            {
                "task_id": 1,
                "date": "2026-08-27",
                "retry": 0,
                "env": {"PYTHONPATH": "/tmp/evil", "MY_FLAG": "1"},
            },
        )
        env = mock_run.call_args.kwargs["env"]
        expected = os.pathsep.join(
            [str(app_config.SERVICE_DIR), str(app_config.SERVICE_DIR / "app")]
        )
        self.assertEqual(env["PYTHONPATH"], expected)
        self.assertEqual(env["MY_FLAG"], "1")

    @patch("app.scripts_runner.subprocess.run")
    def test_run_script_does_not_pass_unrelated_parent_secrets(self, mock_run):
        mock_run.return_value = _Proc('{"ok":true,"data":{}}\n')
        with patch.dict(
            os.environ,
            {
                "JWT_SECRET": "secret",
                "MYFUND_DB_PASSWORD": "password",
                "OPENAI_API_KEY": "key",
                "PATH": "/usr/bin",
            },
            clear=False,
        ):
            run_script("/tmp/x.py", {"task_id": 1, "date": "2026-08-27", "retry": 0})

        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertNotIn("JWT_SECRET", env)
        self.assertNotIn("MYFUND_DB_PASSWORD", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertEqual(env["MYFUND_DISABLE_DOTENV"], "1")

    @patch("app.scripts_runner.subprocess.run")
    def test_extra_env_cannot_reenable_dotenv(self, mock_run):
        mock_run.return_value = _Proc('{"ok":true,"data":{}}\n')
        run_script(
            "/tmp/x.py",
            {
                "task_id": 1,
                "date": "2026-08-27",
                "retry": 0,
                "env": {"MYFUND_DISABLE_DOTENV": "0"},
            },
        )
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["MYFUND_DISABLE_DOTENV"], "1")

    def test_fixed_script_cannot_import_app(self):
        self.assertNotIn("app", _SCRIPT_IMPORT_ALLOW)
        self.assertIsNotNone(validate_fixed_script("import app\nprint(1)\n"))
        self.assertIsNotNone(validate_fixed_script("from app.db import get_conn\n"))
        self.assertIsNone(validate_fixed_script("import json\nprint(1)\n"))

    def test_run_script_import_app_config_does_not_load_dotenv_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "probe_dotenv.py"
            script.write_text(
                "import json, os\n"
                "from app.config import _load_env_file\n"
                "from pathlib import Path\n"
                "probe = Path(%r)\n"
                "probe.write_text('JWT_SECRET=leaked-from-dotenv\\n', encoding='utf-8')\n"
                "_load_env_file(probe)\n"
                "print(json.dumps({"
                "'ok': True, "
                "'data': {"
                "'jwt': os.environ.get('JWT_SECRET', ''), "
                "'disabled': os.environ.get('MYFUND_DISABLE_DOTENV', '')"
                "}}))\n"
                % str(Path(tmp) / "fake.env"),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JWT_SECRET": "parent-secret"}, clear=False):
                out = run_script(
                    str(script),
                    {
                        "task_id": 1,
                        "date": "2026-09-06",
                        "retry": 0,
                        "env": {
                            "MYFUND_DB_NAME": "myfund_test_hardening",
                            "MYFUND_DB_HOST": "127.0.0.1",
                            "DB_ENGINE": "sqlite",
                        },
                    },
                )
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(out["data"]["disabled"], "1")
        self.assertNotEqual(out["data"]["jwt"], "leaked-from-dotenv")
        self.assertNotEqual(out["data"]["jwt"], "parent-secret")


class SnapshotEnvTests(unittest.TestCase):
    """P2-2：snapshot 超过单条环境变量上限时改走文件，不再触发 E2BIG。"""

    _TEMPLATES = ROOT / "templates" / "task_scripts"

    def test_small_snapshot_keeps_env_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = snapshot_env({"a": 1, "中": "文"}, tmp, tmp)
        self.assertEqual(env, {"MYFUND_TASK_SNAPSHOT": '{"a": 1, "中": "文"}'})

    def test_oversize_snapshot_spills_to_last_output_and_env_is_empty(self):
        big = {"kline": [{"c": i, "pad": "x" * 100} for i in range(2000)]}
        self.assertGreater(len(json.dumps(big)), SNAPSHOT_ENV_MAX_BYTES)
        with tempfile.TemporaryDirectory() as tmp:
            env = snapshot_env(big, tmp, Path(tmp) / "run")
            self.assertEqual(env["MYFUND_TASK_SNAPSHOT"], "")
            spilled = Path(env["MYFUND_TASK_SNAPSHOT_FILE"])
            self.assertEqual(spilled, Path(tmp) / ".last_output.json")
            self.assertEqual(json.loads(spilled.read_text("utf-8")), big)

    def test_oversize_without_pkg_dir_falls_back_to_run_root(self):
        big = {"rows": ["y" * 1000] * 100}
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp) / "run"
            env = snapshot_env(big, "", run_root)
            self.assertEqual(env["MYFUND_TASK_SNAPSHOT"], "")
            self.assertEqual(
                Path(env["MYFUND_TASK_SNAPSHOT_FILE"]), run_root / "snapshot.json"
            )
            self.assertEqual(
                json.loads((run_root / "snapshot.json").read_text("utf-8")), big
            )

    def _run_probe(self, tmp: Path, extra_env: dict) -> dict:
        probe = tmp / "probe.py"
        probe.write_text(
            "import json, sys\n"
            f"sys.path.insert(0, {str(self._TEMPLATES)!r})\n"
            "from _common import load_snapshot\n"
            "print(json.dumps(load_snapshot(), ensure_ascii=False))\n",
            encoding="utf-8",
        )
        env = {"PATH": os.environ.get("PATH", ""), **extra_env}
        proc = subprocess.run(
            [sys.executable, str(probe)],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_common_load_snapshot_reads_spilled_file_and_keeps_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp)
            (pkg / ".last_output.json").write_text(
                json.dumps({"from": "last_output", "only_last": 1}), encoding="utf-8"
            )
            spill = pkg / "snapshot.json"
            spill.write_text(
                json.dumps({"from": "file", "only_file": 2}), encoding="utf-8"
            )
            # 超限路径：env 为空，读文件并保留 .last_output.json 兜底键。
            got = self._run_probe(
                pkg,
                {
                    "MYFUND_TASK_DIR": str(pkg),
                    "MYFUND_TASK_SNAPSHOT": "",
                    "MYFUND_TASK_SNAPSHOT_FILE": str(spill),
                },
            )
            self.assertEqual(got, {"from": "file", "only_last": 1, "only_file": 2})
            # 常规路径：环境变量仍然最高优先级，与旧契约一致。
            got = self._run_probe(
                pkg,
                {
                    "MYFUND_TASK_DIR": str(pkg),
                    "MYFUND_TASK_SNAPSHOT": json.dumps({"from": "env"}),
                    "MYFUND_TASK_SNAPSHOT_FILE": str(spill),
                },
            )
            self.assertEqual(got["from"], "env")
            self.assertEqual(got["only_last"], 1)
            self.assertEqual(got["only_file"], 2)

    def test_oversize_snapshot_reaches_real_script_process(self):
        """端到端：runner 构造的 env 能让 _common.load_snapshot() 拿回完整快照。"""
        big = {"kline": [{"c": i} for i in range(20000)], "symbol": "600519.SH"}
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp)
            env = snapshot_env(big, str(pkg), pkg / "run")
            got = self._run_probe(pkg, {"MYFUND_TASK_DIR": str(pkg), **env})
        self.assertEqual(got, big)


class RunTaskWithScriptsTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.mkdtemp(prefix="pkg-")

    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=121)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_html_report_delivery_uses_real_workspace_and_artifact_writers(
        self, mock_script, mock_pkg, mock_task, mock_ask, mock_ins, mock_notify
    ):
        from app.automation_admin import _orchestration_detail
        from app.run_workspace import read_manifest

        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(
            self._tmpdir, output_contract={"format": "html"}
        )
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": True, "detail": "30.0 低于 38.6"}},
        ]
        report = "<!doctype html><html><body><h1>条件监控报告</h1><p>结论：30.0 低于 38.6，条件已触发。</p></body></html>"
        mock_ask.return_value = {"ok": True, "answer": report, "error": ""}
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            app_config, "ARTIFACTS_ROOT", tmp
        ):
            from app.html_report import is_complete_html_report

            out = run_task_with_scripts(42, "manual")
            self.assertEqual(out["status"], "success")
            self.assertTrue(out["output_name"].endswith(".html"))
            self.assertTrue(out["output_path"].endswith(".html"))
            copied = (Path(tmp) / "1/artifacts" / out["output_path"]).read_text(
                encoding="utf-8"
            )
            root = Path(out["manifest_path"]).parent
            persisted = (root / "final/report.html").read_text(encoding="utf-8")
            self.assertEqual(copied, persisted)
            self.assertTrue(is_complete_html_report(persisted), persisted[:400])
            self.assertIn("条件监控报告", persisted)
            self.assertIn("条件已触发", persisted)
            self.assertFalse((root / "final/report.md").exists())
            self.assertEqual(read_manifest(root)["output_contract"]["format"], "html")
            detail = _orchestration_detail(root)
            self.assertEqual(detail["report"]["path"], "final/report.html")
            self.assertTrue(detail["report"]["exists"])
            self.assertIn("条件监控报告", detail["report"]["excerpt"])
            self.assertIn("final/report.html", [item["path"] for item in detail["artifacts"]])
            self.assertEqual(
                mock_ask.call_args.kwargs["context"]["_automation_output_contract"]["format"],
                "html",
            )

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=19)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_empty_pipeline_without_contract_fails_closed(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        _mock_ins,
        mock_notify,
        _mock_art,
    ):
        blank = _task(prompt="   ")
        blank["description"] = ""
        blank["name"] = ""
        mock_task.return_value = blank
        mock_pkg.return_value = _pkg(self._tmpdir, pipeline=[], needs_harness=True)
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "failed")
        self.assertIn("空 pipeline", out["error"] or "")
        mock_script.assert_not_called()
        mock_notify.assert_called_once()

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=10)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_runtime_injects_task_owner_into_script_params(
        self, mock_script, mock_pkg, mock_task, _mock_ins, _mock_notify, _mock_art
    ):
        mock_task.return_value = _task()
        pkg = _pkg(self._tmpdir)
        pkg["params"]["user_id"] = 999
        mock_pkg.return_value = pkg
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 40.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": False, "detail": "未命中"}},
        ]

        out = run_task_with_scripts(42, "schedule")

        self.assertEqual(out["status"], "silent")
        for script_call in mock_script.call_args_list:
            raw = script_call.args[1]["env"]["MYFUND_TASK_PARAMS"]
            self.assertEqual(json.loads(raw)["user_id"], 1)

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=11)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_miss_is_silent_no_artifact_no_notify(
        self, mock_script, mock_pkg, mock_task, mock_ins, mock_notify, mock_art
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 40.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": False, "detail": "40.0 未低于 38.6"}},
        ]
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "silent")
        self.assertIsNone(out["output_name"])
        mock_notify.assert_not_called()
        mock_art.assert_not_called()
        mock_ins.assert_called_once()
        kwargs = mock_ins.call_args.kwargs
        self.assertEqual(kwargs["status"], "running")
        self.assertIsNone(kwargs["output_name"])
        snap = Path(self._tmpdir) / ".last_output.json"
        self.assertTrue(snap.is_file())

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=12)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_hit_without_harness_writes_and_notifies(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, needs_harness=False)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": True, "detail": "30.0 低于 38.6"}},
        ]
        mock_ask.return_value = {
            "ok": True,
            "answer": "# 条件监控报告\n结论：30.0 低于 38.6，条件已触发。",
            "error": "",
        }
        mock_art.return_value = {"name": "hit.md", "path": "hit.md"}
        out = run_task_with_scripts(42, "manual")
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["output_name"], "hit.md")
        mock_ask.assert_called_once()
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "executor")
        mock_art.assert_called_once()
        mock_notify.assert_called_once()
        self.assertEqual(mock_notify.call_args[0][1], "success")

    @patch(
        "app.scripts_runner.evaluate_report_quality_safely",
        side_effect=RuntimeError("quality boom"),
    )
    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=120)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_quality_exception_is_null_and_does_not_gate_success(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        _mock_ins,
        mock_notify,
        mock_art,
        mock_quality,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, needs_harness=False)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": True, "detail": "30.0 低于 38.6"}},
        ]
        report = "# 条件监控报告\n结论：30.0 低于 38.6，条件已触发。"
        mock_ask.return_value = {"ok": True, "answer": report, "error": ""}
        mock_art.return_value = {"name": "hit.md", "path": "hit.md"}

        out = run_task_with_scripts(42, "manual")

        self.assertEqual(out["status"], "success")
        self.assertIsNone(out["error"])
        root = Path(out["manifest_path"]).parent
        quality = json.loads(
            (root / "derived/orchestration/report_quality.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIsNone(quality["quality_score"])
        self.assertEqual(quality["warning_reasons"], ["evaluation_failed"])
        self.assertEqual(out["outcome_status"], "partial")
        self.assertEqual(out["report_quality_band"], "observe")
        self.assertEqual((root / "final/report.md").read_text(encoding="utf-8"), report)
        mock_quality.assert_called_once()
        mock_notify.assert_called_once()

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=13)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_hit_harness_injects_snapshot_role_executor(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, needs_harness=True)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": True, "detail": "命中"}},
        ]
        mock_ask.return_value = {
            "ok": True,
            "answer": "# 结论\n" + ("基于快照的分析正文。\n" * 20),
            "error": "",
        }
        mock_art.return_value = {"name": "h.md", "path": "h.md"}
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "success")
        mock_ask.assert_called()
        kwargs = mock_ask.call_args.kwargs
        prompt = mock_ask.call_args[0][0] if mock_ask.call_args[0] else kwargs.get("prompt")
        role = kwargs.get("role")
        if role is None and "role" in (mock_ask.call_args[1] or {}):
            role = mock_ask.call_args[1]["role"]
        self.assertEqual(role, "executor")
        allow = kwargs.get("tools_allowlist") or []
        self.assertIn("quote_a_realtime", allow)
        self.assertIn("read_run_file", allow)
        self.assertIn("read_snapshot_file", allow)
        self.assertIn("fin_data_query", allow)
        self.assertIn("web_search", allow)
        self.assertNotIn("propose_task", allow)
        self.assertIn("manifest:", prompt)
        self.assertIn("read_run_file", prompt)
        self.assertNotIn("已提供数据快照(JSON)：", prompt)
        manifest_path = Path(out["manifest_path"])
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertTrue(manifest["files"]["inputs"])

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=15)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_harness_invalid_answer_is_distilled_before_write(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task(
            task_type="W6_SCHEDULED_REPORT",
            prompt="## 目标\n生成自选股盘前报告",
        )
        mock_pkg.return_value = _pkg(self._tmpdir, needs_harness=True)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": True, "detail": "命中"}},
        ]
        raw = "现在我需要继续核对数据，稍后再给结论。"
        distilled = "# 盘前报告\n结论：基于快照给出风险与建议。"
        mock_ask.side_effect = [
            {"ok": True, "answer": raw, "error": ""},
            {"ok": True, "answer": distilled, "error": ""},
        ]
        mock_art.return_value = {"name": "h6.md", "path": "h6.md"}

        out = run_task_with_scripts(42, "schedule")

        self.assertEqual(out["status"], "success")
        self.assertEqual(
            [c.kwargs.get("role") for c in mock_ask.call_args_list],
            ["executor", "distill"],
        )
        executor_context = mock_ask.call_args_list[0].kwargs["context"]
        distill_context = mock_ask.call_args_list[1].kwargs["context"]
        self.assertEqual(
            executor_context["_automation_deadline_monotonic"],
            distill_context["_automation_deadline_monotonic"],
        )
        self.assertEqual(distill_context["task_id"], 42)
        self.assertEqual(distill_context["run_id"], 15)
        final = Path(out["manifest_path"]).parent / "final" / "report.md"
        self.assertEqual(final.read_text(encoding="utf-8"), distilled)
        mock_art.assert_called_once()
        mock_notify.assert_called_once()

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=16)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_harness_invalid_distill_writes_truthful_emergency_report(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task(
            task_type="W6_SCHEDULED_REPORT",
            prompt="## 目标\n生成自选股盘前报告",
        )
        mock_pkg.return_value = _pkg(self._tmpdir, needs_harness=True)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": True, "detail": "命中"}},
        ]
        mock_ask.side_effect = [
            {"ok": True, "answer": "让我继续获取数据后再给结论。", "error": ""},
            {"ok": True, "answer": "待补充", "error": ""},
        ]
        mock_art.return_value = {"name": "partial.md", "path": "partial.md"}

        out = run_task_with_scripts(42, "schedule")

        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["outcome_status"], "emergency")
        self.assertIsNone(out["error"])
        self.assertIn("产物无效", out["warning"] or "")
        self.assertEqual(
            [c.kwargs.get("role") for c in mock_ask.call_args_list],
            ["executor", "distill"],
        )
        report = Path(out["manifest_path"]).parent / "final" / "report.md"
        self.assertIn("emergency/partial", report.read_text(encoding="utf-8"))
        mock_art.assert_called_once()
        mock_notify.assert_called_once()
        self.assertEqual(
            mock_notify.call_args.kwargs["outcome_status"], "emergency"
        )

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=162)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_html_emergency_report_is_converted_before_persist(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        from app.html_report import is_complete_html_report

        mock_task.return_value = _task(
            task_type="W6_SCHEDULED_REPORT",
            prompt="## 目标\n生成自选股盘前报告",
        )
        mock_pkg.return_value = _pkg(
            self._tmpdir, needs_harness=True, output_contract={"format": "html"}
        )
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0, "symbol": "000426.SZ"}},
            {"ok": True, "data": {"hit": True, "detail": "命中"}},
        ]
        mock_ask.side_effect = [
            {"ok": True, "answer": "让我继续获取数据后再给结论。", "error": ""},
            {"ok": True, "answer": "待补充", "error": ""},
        ]
        mock_art.return_value = {"name": "partial.html", "path": "partial.html"}

        out = run_task_with_scripts(42, "schedule")

        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["outcome_status"], "emergency")
        root = Path(out["manifest_path"]).parent
        persisted = (root / "final" / "report.html").read_text(encoding="utf-8")
        self.assertTrue(is_complete_html_report(persisted), persisted[:400])
        self.assertIn("部分结果", persisted)
        self.assertNotIn("# 自动化分析报告", persisted)
        self.assertFalse((root / "final" / "report.md").exists())
        mock_art.assert_called_once()
        self.assertTrue(is_complete_html_report(mock_art.call_args.args[2]))

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=161)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_old_news_report_is_marked_with_data_as_of_and_partial_outcome(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        _mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task(
            name="金银新闻",
            prompt="第一手关于金银的新闻",
            task_type="W6_SCHEDULED_REPORT",
        )
        mock_pkg.return_value = _pkg(self._tmpdir, pipeline=[], needs_harness=True)
        mock_script.return_value = {"ok": True, "data": {}}
        mock_ask.return_value = {
            "ok": True,
            "answer": (
                "# 金银第一手新闻\n\n据路透报道，发布时间 2026-09-05，"
                "金价出现波动，作为今日最新结论。"
            ),
            "error": "",
        }
        mock_art.return_value = {"name": "news.md", "path": "news.md"}

        out = run_task_with_scripts(
            42, "schedule", started=datetime(2026, 9, 6, 18, 0, 0)
        )

        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["outcome_status"], "partial")
        self.assertTrue(out["freshness"]["requires_partial"])
        self.assertIn("数据截至 2026-09-05", out["warning"])
        report = Path(out["manifest_path"]).parent / "final" / "report.md"
        self.assertIn("当日无可核验相关新闻", report.read_text(encoding="utf-8"))
        self.assertEqual(mock_notify.call_args.kwargs["outcome_status"], "partial")

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=14)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_judge_miss_is_silent(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, judge="judge.py", needs_harness=True)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0}},
            {"ok": True, "data": {"hit": False, "detail": "确定性条件未命中"}},
        ]
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "silent")
        self.assertIsNone(out["output_name"])
        mock_notify.assert_not_called()

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=18)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_unparseable_judge_contract_writes_emergency_partial_report(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        _mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, judge=True)
        mock_script.return_value = {"ok": True, "data": {"last": 30.0}}
        mock_art.return_value = {"name": "judge-partial.md", "path": "judge-partial.md"}

        out = run_task_with_scripts(42, "schedule")

        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["outcome_status"], "emergency")
        self.assertIn("判定结果无法解析", out["warning"] or "")
        report = Path(out["manifest_path"]).parent / "final" / "report.md"
        self.assertIn("部分结果", report.read_text(encoding="utf-8"))
        mock_ask.assert_not_called()
        mock_art.assert_called_once()
        mock_notify.assert_called_once()

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=141)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_explicit_judge_script_is_pipeline_stage_and_short_circuits(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_agent,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        scripts_dir = Path(self._tmpdir) / "scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "judge.py").write_text("# test fixture\n", encoding="utf-8")
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(
            self._tmpdir, judge="judge.py", needs_harness=True
        )
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 30.0}},
            {"ok": True, "data": {"detail": "等待显式 judge"}},
            {
                "ok": True,
                "data": {
                    "continue": False,
                    "reason": "事件未发生",
                    "evidence": {"event": False},
                },
            },
        ]

        out = run_task_with_scripts(42, "schedule")

        self.assertEqual(out["status"], "silent")
        self.assertEqual(mock_script.call_count, 3)
        self.assertTrue(str(mock_script.call_args.args[0]).endswith("judge.py"))
        self.assertEqual(
            mock_script.call_args.args[1]["_runtime_timeout_sec"], 30.0
        )
        mock_agent.assert_not_called()
        mock_notify.assert_not_called()
        mock_art.assert_not_called()
        judge = json.loads(
            (
                Path(out["manifest_path"]).parent / "derived" / "judge.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(
            judge,
            {
                "continue": False,
                "reason": "事件未发生",
                "evidence": {"event": False},
            },
        )


class MigrateWarningColumnTests(unittest.TestCase):
    """automation_run.warning 补列幂等。"""
    def test_ensure_warning_column_idempotent_sqlite(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE automation_run ("
            "id INTEGER PRIMARY KEY, task_id INTEGER, status TEXT, error TEXT)"
        )
        self.assertTrue(ensure_automation_run_warning_column(conn))
        cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_run)").fetchall()}
        self.assertIn("warning", cols)
        self.assertFalse(ensure_automation_run_warning_column(conn))
        conn.close()


class ScriptWarningFlowTests(unittest.TestCase):
    """脚本失败默认 failed；仅 ai_explain_on_fail 才走预警流。"""

    def setUp(self):
        self._tmpdir = tempfile.mkdtemp(prefix="pkg-warn-")

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=21)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_script_fail_warning_success_writes_artifact(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, needs_harness=True)
        mock_script.return_value = {"ok": False, "error": "行情接口超时"}
        mock_ask.return_value = {
            "ok": True,
            "answer": "# 结论\n" + ("预警流分析正文足够长，用于通过产物有效性检查。\n" * 20),
            "error": "",
        }
        mock_art.return_value = {"name": "warn.md", "path": "warn.md"}
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "failed")
        self.assertIsNone(out.get("output_name"))
        self.assertIn("数据源不可用", out.get("error") or "")
        self.assertIn("行情接口超时", out.get("error") or "")
        mock_art.assert_not_called()
        mock_ask.assert_not_called()
        kwargs = mock_ins.call_args.kwargs
        self.assertEqual(kwargs["status"], "running")
        snap = Path(self._tmpdir) / ".last_output.json"
        self.assertTrue(snap.is_file())
        self.assertIn("error", snap.read_text(encoding="utf-8"))
        mock_notify.assert_called_once()

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=22)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_script_fail_executor_fail_is_failed(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = _pkg(self._tmpdir, needs_harness=True)
        mock_script.return_value = {"ok": False, "error": "行情接口超时"}
        mock_ask.return_value = {"ok": False, "answer": "", "error": "llm down"}
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "failed")
        self.assertIsNone(out.get("warning"))
        mock_art.assert_not_called()
        mock_ask.assert_not_called()
        kwargs = mock_ins.call_args.kwargs
        self.assertEqual(kwargs["status"], "running")
        mock_notify.assert_called_once()

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=23)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_script_fail_ai_explain_writes_artifact(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        pkg = _pkg(self._tmpdir, needs_harness=True)
        pkg["params"]["ai_explain_on_fail"] = True
        mock_pkg.return_value = pkg
        mock_script.return_value = {"ok": False, "error": "行情接口超时"}
        mock_ask.return_value = {
            "ok": True,
            "answer": "# 结论\n" + ("预警流分析正文足够长，用于通过产物有效性检查。\n" * 20),
            "error": "",
        }
        mock_art.return_value = {"name": "warn.md", "path": "warn.md"}
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["output_name"], "warn.md")
        self.assertIn("行情接口超时", out.get("warning") or "")
        mock_ask.assert_called()
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "executor")
        mock_art.assert_called_once()
        mock_notify.assert_called_once()


class RunAutomationTaskBranchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        # 9001-9003 是纯分支测试 ID，不存在真实 automation_task 行；生产租约
        # 对缺失行必须 fail-closed，因此夹具显式声明已取得租约。
        lease = patch("app.automation_runner.try_acquire_task", return_value=True)
        lease.start()
        self.addCleanup(lease.stop)

    @patch("app.scripts_runner.run_task_with_scripts")
    def test_package_exists_uses_new_path(self, mock_new):
        mock_new.return_value = {
            "skipped": False,
            "run_id": 99,
            "status": "success",
            "output_name": None,
            "output_path": None,
            "error": None,
        }
        out = run_automation_task(9001, "manual")
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["run_id"], 99)
        mock_new.assert_called_once()
        self.assertEqual(mock_new.call_args[0][0], 9001)
        self.assertEqual(mock_new.call_args[0][1], "manual")

    @patch("app.automation_runner.release_task")
    @patch("app.automation_runner._finalize_run_safely", return_value=88)
    @patch(
        "app.automation_runner.settle_stale_runs",
        side_effect=RuntimeError("db disconnected after lease"),
    )
    def test_post_lease_db_disconnect_finalizes_without_secondary_raise(
        self, _settle, finalize, release
    ):
        out = run_automation_task(9004, "manual")

        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["run_id"], 88)
        self.assertIn("db disconnected", out["error"])
        finalize.assert_called_once()
        release.assert_called_once_with(9004)

    def test_cancelled_unified_run_is_finalized_and_releases_lock(self):
        with (
            patch(
                "app.scripts_runner.run_task_with_scripts",
                side_effect=asyncio.CancelledError(),
            ),
            patch("app.automation_runner._load_task", return_value=None),
            patch("app.automation_runner._insert_run", return_value=88),
            patch(
                "app.automation_runner._finalize_running_task_run_safely",
                return_value=88,
            ) as finalize,
            patch("app.automation_runner.release_task") as release,
        ):
            out = run_automation_task(9007, "manual")

        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["run_id"], 88)
        self.assertIn("执行取消", out["error"])
        finalize.assert_called_once_with(
            9007,
            run_id=88,
            error=out["error"],
            trigger="manual",
            fallback_user_id=0,
            stage_failed="runner",
        )
        release.assert_called_once_with(9007)

    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=77)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package", return_value=None)
    def test_no_package_uses_explicit_orchestrator_double(
        self, _pkg, mock_task, mock_ins, mock_notify, mock_ask
    ):
        mock_task.return_value = _task(tid=9002, task_type="W2_WATCH_REASON")
        long_answer = "# 结论\n" + (
            "统一编排测试正文足够长，用于通过产物有效性检查。\n" * 20
        )
        mock_ask.return_value = {
            "ok": True,
            "answer": long_answer,
            "error": "",
        }
        out = run_automation_task(9002, "manual")
        self.assertEqual(out["status"], "success")
        mock_ask.assert_called()
        # 无磁盘包也进入统一管线；有效报告无需额外 distill。
        roles = [c.kwargs.get("role") for c in mock_ask.call_args_list]
        self.assertEqual(roles, ["executor"])
        prompt = mock_ask.call_args_list[0][0][0]
        self.assertNotIn("已提供数据快照(JSON)：", prompt)
        self.assertIn("manifest:", prompt)
        mock_ins.assert_called()

    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=79)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package", return_value=None)
    def test_retired_screen_kind_terminal_is_not_rewritten_as_contract_partial(
        self, _pkg, mock_task, mock_ins, _mock_notify
    ):
        mock_task.return_value = _task(tid=9012, task_type="W2_WATCH_REASON")
        terminal = {
            "ok": False,
            "answer": "",
            "error": "screen_only retired",
            "terminal_kind": "unsupported",
            "error_code": "execution_kind_screen_retired",
            "retryable": False,
            "details": {"execution_kind": "screen_only"},
            "final_action": "fail",
            "orchestration": {"state": "failed"},
        }
        with (
            patch(
                "app.automation_orchestrator.run_orchestrated_agent_phase",
                return_value=terminal,
            ),
            patch("app.automation_runner.invoke_agent") as invoke,
        ):
            out = run_automation_task(9012, "manual")

        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["terminal_kind"], "unsupported")
        self.assertEqual(out["error_code"], "execution_kind_screen_retired")
        self.assertFalse(out["retryable"])
        self.assertEqual(out["details"]["execution_kind"], "screen_only")
        self.assertIsNone(out["output_path"])
        self.assertIn("execution_kind_screen_retired", out["error"])
        invoke.assert_not_called()
        mock_ins.assert_called()

    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=78)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package", return_value=None)
    @patch("app.automation_runner.invoke_agent")
    def test_no_package_type_spec_uses_unified_agent(
        self, mock_ask, _pkg, mock_task, mock_ins, mock_notify
    ):
        mock_task.return_value = _task(tid=9003, task_type="W3_CONDITION")
        mock_ask.return_value = {
            "ok": True,
            "answer": "# 条件报告\n结论：未配置前置 pipeline，已完成通用分析。",
            "error": "",
        }
        out = run_automation_task(9003, "manual")
        self.assertEqual(out["status"], "success")
        mock_ask.assert_called_once()
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "executor")
        # 无磁盘包且无显式 notify 配置：合成 definition 默认不通知。
        mock_notify.assert_not_called()

    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=79)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package", return_value=None)
    @patch("app.automation_runner.invoke_agent")
    def test_no_package_params_notify_false_does_not_notify(
        self, mock_ask, _pkg, mock_task, mock_ins, mock_notify
    ):
        task = _task(tid=9005, task_type="W3_CONDITION")
        task["params"] = {"notify": {"enabled": False}}
        mock_task.return_value = task
        mock_ask.return_value = {
            "ok": True,
            "answer": "# 条件报告\n结论：params.notify.enabled=false 不得被合成 true 覆盖。",
            "error": "",
        }
        out = run_automation_task(9005, "manual")
        self.assertEqual(out["status"], "success")
        mock_notify.assert_not_called()

    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=80)
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package", return_value=None)
    @patch("app.automation_runner.invoke_agent")
    def test_no_package_params_notify_true_notifies(
        self, mock_ask, _pkg, mock_task, mock_ins, mock_notify
    ):
        task = _task(tid=9006, task_type="W3_CONDITION")
        task["params"] = {"notify": {"enabled": True}}
        mock_task.return_value = task
        mock_ask.return_value = {
            "ok": True,
            "answer": "# 条件报告\n结论：显式 notify.enabled=true 仍应发送通知。",
            "error": "",
        }
        out = run_automation_task(9006, "manual")
        self.assertEqual(out["status"], "success")
        mock_notify.assert_called_once()


class FixScriptApiTests(unittest.TestCase):
    """POST /api/automations/tasks/{id}/fix-script：mock LLM，备份+写回。"""

    @classmethod
    def setUpClass(cls):
        init_db()
        from fastapi.testclient import TestClient

        from app.main import app

        cls.client = TestClient(app)
        cls.owner_name = "fix_owner"
        cls.other_name = "fix_other"
        a = cls.client.post(
            "/api/auth/register",
            json={"username": cls.owner_name, "password": "pass1234"},
        )
        if a.status_code >= 400 or "token" not in (a.json() or {}):
            from app.db import get_conn

            with get_conn() as conn:
                conn.execute(
                    "UPDATE user SET email = 'fix_owner@example.com' "
                    "WHERE username = ?",
                    (cls.owner_name,),
                )
            a = cls.client.post(
                "/api/auth/login",
                json={"email": "fix_owner@example.com", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}
        b = cls.client.post(
            "/api/auth/register",
            json={"username": cls.other_name, "password": "pass1234"},
        )
        if b.status_code >= 400 or "token" not in (b.json() or {}):
            from app.db import get_conn

            with get_conn() as conn:
                conn.execute(
                    "UPDATE user SET email = 'fix_other@example.com' "
                    "WHERE username = ?",
                    (cls.other_name,),
                )
            b = cls.client.post(
                "/api/auth/login",
                json={"email": "fix_other@example.com", "password": "pass1234"},
            )
        cls.other = {"Authorization": f"Bearer {b.json()['token']}"}

    def _user_id(self):
        from app.db import get_conn

        me = self.client.get("/api/user/me", headers=self.headers)
        if me.status_code == 200:
            return me.json()["id"]
        with get_conn() as conn:
            return conn.execute(
                "SELECT id FROM user WHERE username = ?", (self.owner_name,)
            ).fetchone()["id"]

    def _create_task(self, name="修复脚本"):
        from app.tests import activate_created, post_automation_ready

        res = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": name,
                "description": "fix-script",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "symbols": ["600519"],
                "enabled": True,
                "prompt": "## 目标\nfix\n## 任务内容\nx\n## 自检方式\ny\n## 输出约束\nz",
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        return activate_created(res.json())

    def test_fix_script_401(self):
        res = self.client.post("/api/automations/tasks/1/fix-script", json={})
        self.assertEqual(res.status_code, 401)

    def test_fix_script_no_warning_404(self):
        task = self._create_task(name="无预警")
        res = self.client.post(
            f"/api/automations/tasks/{task['id']}/fix-script",
            headers=self.headers,
            json={},
        )
        self.assertEqual(res.status_code, 404, res.text)
        self.assertIn("无预警可修复", res.text)

    def test_fix_script_other_user_404(self):
        task = self._create_task(name="他人不可修")
        res = self.client.post(
            f"/api/automations/tasks/{task['id']}/fix-script",
            headers=self.other,
            json={},
        )
        self.assertEqual(res.status_code, 404)

    @patch("app.automation_runner.invoke_agent")
    def test_fix_script_backup_and_write(self, mock_ask):
        from app.db import get_conn

        task = self._create_task(name="有预警可修")
        tid = int(task["id"])
        dest = Path(_tasks) / str(tid) / "scripts"
        dest.mkdir(parents=True, exist_ok=True)
        script_path = dest / "fetch_quote.py"
        script_path.write_text("print('old')\n", encoding="utf-8")
        (Path(_tasks) / str(tid) / "task.json").write_text(
            json.dumps(
                {
                    "pipeline": ["fetch_quote.py"],
                    "needs_harness": True,
                    "allowed_params": ["symbol", "custom_window"],
                }
            ),
            encoding="utf-8",
        )
        uid = self._user_id()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, status, trigger, warning) "
                "VALUES (?, ?, 'success', 'manual', ?)",
                (tid, uid, "脚本超时：行情接口"),
            )
        mock_ask.return_value = {
            "ok": True,
            "answer": json.dumps(
                {
                    "params": {
                        "symbol": "600519",
                        "custom_window": 12,
                        "threshold": 1800,
                    }
                },
                ensure_ascii=False,
            ),
            "error": "",
        }
        res = self.client.post(
            f"/api/automations/tasks/{tid}/fix-script",
            headers=self.headers,
            json={},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["fixed"])
        self.assertEqual(body["script"], "task.json")
        self.assertTrue(body["backup"])
        self.assertEqual(script_path.read_text(encoding="utf-8"), "print('old')\n")
        backup = Path(body["backup"])
        self.assertTrue(backup.is_file())
        self.assertIn("task.json.bak.", backup.name)
        updated = json.loads(
            (Path(_tasks) / str(tid) / "task.json").read_text(encoding="utf-8")
        )
        self.assertEqual(updated["params"]["symbol"], "600519")
        self.assertEqual(updated["params"]["custom_window"], 12)
        self.assertNotIn("threshold", updated["params"])
        mock_ask.assert_called()
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "creator")


class DataStageFallbackTests(unittest.TestCase):
    """数据阶段降级 + judge 失败预警。"""

    def setUp(self):
        self._tmpdir = tempfile.mkdtemp(prefix="pkg-fb-")

    def _pkg_with_symbols(self, **extra):
        return _pkg(
            self._tmpdir,
            pipeline=extra.pop("pipeline", ["fetch_multi.py", "render_report.py"]),
            judge=extra.pop("judge", True),
            needs_harness=extra.pop("needs_harness", False),
            params=extra.pop(
                "params",
                {"symbols": ["02268", "02269"], "market": "HK"},
            ),
            **extra,
        )

    def test_is_data_stage_keywords(self):
        self.assertTrue(_is_data_stage("fetch_multi.py"))
        self.assertTrue(_is_data_stage("FETCH_QUOTE.PY"))
        self.assertTrue(_is_data_stage("market_open.py"))
        self.assertTrue(_is_data_stage("daily_data.py"))
        self.assertTrue(_is_data_stage("snapshot_x.py"))
        self.assertFalse(_is_data_stage("render_report.py"))
        self.assertFalse(_is_data_stage("compute_threshold.py"))

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=31)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner._fetch_fallback_quotes")
    @patch("app.scripts_runner.run_script")
    def test_fetch_fail_fallback_success_continues(
        self,
        mock_script,
        mock_fb,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = self._pkg_with_symbols()
        mock_script.side_effect = [
            {"ok": False, "error": "行情接口超时"},
            {"ok": True, "data": {"hit": True, "detail": "渲染完成"}},
        ]
        mock_fb.return_value = {
            "02268": {"price": 20.1, "name": "药明生物", "change_pct": 1.2},
            "02269": {"price": 8.5, "name": "药明康德", "change_pct": -0.3},
        }
        def _ask(_prompt, **kwargs):
            return {
                "ok": True,
                "answer": "# 降级行情报告\n结论：备用行情已支持本次分析。",
                "error": "",
            }

        mock_ask.side_effect = _ask
        mock_art.return_value = {"name": "fb.md", "path": "fb.md"}
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "success")
        self.assertIn("降级备用源", out.get("warning") or "")
        self.assertIn("fetch_multi.py", out.get("warning") or "")
        mock_fb.assert_called_once()
        self.assertEqual(mock_script.call_count, 2)
        self.assertEqual(
            [call.kwargs.get("role") for call in mock_ask.call_args_list],
            ["executor"],
        )
        snap = json.loads(
            (Path(self._tmpdir) / ".last_output.json").read_text(encoding="utf-8")
        )
        self.assertIn("quotes_fallback", snap)
        self.assertEqual(snap["quotes_fallback"]["02268"]["price"], 20.1)
        self.assertIn("降级备用源", snap.get("data_warning") or "")
        kwargs = mock_ins.call_args.kwargs
        self.assertEqual(kwargs["status"], "running")
        mock_notify.assert_called_once()
        self.assertIn(
            "降级备用源", mock_notify.call_args.kwargs.get("warning") or ""
        )

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=32)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner._fetch_fallback_quotes")
    @patch("app.scripts_runner.run_script")
    def test_fallback_fail_goes_warning_flow(
        self,
        mock_script,
        mock_fb,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = self._pkg_with_symbols(judge=None)
        mock_script.return_value = {"ok": False, "error": "行情接口超时"}
        mock_fb.return_value = {}
        mock_ask.return_value = {
            "ok": True,
            "answer": "# 结论\n" + ("备用源也失败后的预警报告正文。\n" * 20),
            "error": "",
        }
        mock_art.return_value = {"name": "fb-fail.md", "path": "fb-fail.md"}
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "failed")
        self.assertIn("数据源不可用", out.get("error") or "")
        self.assertIn("备用源降级也失败", out.get("error") or "")
        mock_fb.assert_called_once()
        mock_ask.assert_not_called()
        mock_art.assert_not_called()
        kwargs = mock_ins.call_args.kwargs
        self.assertEqual(kwargs["status"], "running")
        mock_notify.assert_called_once()

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=33)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_judge_hit_continues_without_judge_agent(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = self._pkg_with_symbols(needs_harness=True)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 20.0}},
            {"ok": True, "data": {"hit": True, "detail": "硬条件命中"}},
        ]

        mock_ask.return_value = {
            "ok": True,
            "answer": "# 结论\n" + ("确定性判定命中，基于快照产出报告。\n" * 20),
            "error": "",
        }
        mock_art.return_value = {"name": "judge-fail.md", "path": "judge-fail.md"}
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "success")
        roles = [c.kwargs.get("role") for c in mock_ask.call_args_list]
        self.assertEqual(roles, ["executor"])
        mock_art.assert_called_once()
        kwargs = mock_ins.call_args.kwargs
        self.assertEqual(kwargs["status"], "running")
        mock_notify.assert_called_once()

    @patch("app.scripts_runner.write_artifact")
    @patch("app.automation_runner._notify_run_result")
    @patch("app.automation_runner._insert_run", return_value=34)
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner._load_task")
    @patch("app.scripts_runner.load_task_package")
    @patch("app.scripts_runner.run_script")
    def test_judge_miss_remains_silent(
        self,
        mock_script,
        mock_pkg,
        mock_task,
        mock_ask,
        mock_ins,
        mock_notify,
        mock_art,
    ):
        mock_task.return_value = _task()
        mock_pkg.return_value = self._pkg_with_symbols(needs_harness=True)
        mock_script.side_effect = [
            {"ok": True, "data": {"last": 20.0}},
            {"ok": True, "data": {"hit": False, "detail": "条件未命中"}},
        ]
        out = run_task_with_scripts(42, "schedule")
        self.assertEqual(out["status"], "silent")
        self.assertIsNone(out.get("warning"))
        self.assertIsNone(out["output_name"])
        mock_notify.assert_not_called()
        mock_art.assert_not_called()
        mock_ask.assert_not_called()
        self.assertEqual(mock_ins.call_args.kwargs["status"], "running")

    @patch("app.scripts_runner.urllib.request.urlopen")
    def test_fetch_fallback_quotes_url_prefixes(self, mock_open):
        class _Resp:
            def __init__(self, data):
                self._data = data

            def read(self):
                return self._data

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _qt_line(code, name, price, prev, pct):
            fields = [""] * 33
            fields[1] = name
            fields[2] = code
            fields[3] = str(price)
            fields[4] = str(prev)
            fields[32] = str(pct)
            return f'v_{code}="{"~".join(fields)}";'

        body = "".join(
            [
                _qt_line("sh600570", "恒生电子", 21.5, 21.0, 2.38),
                _qt_line("sz000426", "兴业矿业", 10.0, 9.5, 5.26),
                _qt_line("hk02268", "药明生物", 20.0, 19.0, 5.26),
                _qt_line("usAAPL", "苹果", 190.0, 188.0, 1.06),
            ]
        )
        mock_open.return_value = _Resp(body.encode("gbk"))

        out_a = _fetch_fallback_quotes(["600570", "000426"], "A")
        req_a = mock_open.call_args[0][0]
        url_a = req_a.full_url if hasattr(req_a, "full_url") else str(req_a)
        self.assertIn("https://qt.gtimg.cn/q=", url_a)
        self.assertIn("sh600570", url_a)
        self.assertIn("sz000426", url_a)
        self.assertEqual(mock_open.call_args.kwargs.get("timeout"), 8)
        self.assertEqual(out_a["600570"]["name"], "恒生电子")
        self.assertEqual(out_a["600570"]["price"], 21.5)
        self.assertEqual(out_a["000426"]["name"], "兴业矿业")

        out_hk = _fetch_fallback_quotes(["02268"], "HK")
        req_hk = mock_open.call_args[0][0]
        url_hk = req_hk.full_url if hasattr(req_hk, "full_url") else str(req_hk)
        self.assertIn("hk02268", url_hk)
        self.assertEqual(out_hk["02268"]["name"], "药明生物")

        out_us = _fetch_fallback_quotes(["AAPL"], "US")
        req_us = mock_open.call_args[0][0]
        url_us = req_us.full_url if hasattr(req_us, "full_url") else str(req_us)
        self.assertIn("usAAPL", url_us)
        self.assertEqual(out_us["AAPL"]["name"], "苹果")
        self.assertEqual(out_us["AAPL"]["change_pct"], 1.06)


if __name__ == "__main__":
    unittest.main()
