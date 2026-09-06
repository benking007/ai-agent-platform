# -*- coding: utf-8 -*-
"""数据快照落盘 / 路径安全 / 注入文本 / 清理策略。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# 赶在 import app.agent_tools / config 之前改库名，避免撞生产库硬闸。
os.environ["MYFUND_DB_NAME"] = "myfund_test_snapshot"
os.environ["MYFUND_DB_HOST"] = "127.0.0.1"
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

_prev_root = os.environ.get("MYFUND_SNAPSHOTS_ROOT")
_tmp_root = tempfile.mkdtemp(prefix="myfund-snapshots-")
os.environ["MYFUND_SNAPSHOTS_ROOT"] = _tmp_root
_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name


def setUpModule():
    os.environ["MYFUND_SNAPSHOTS_ROOT"] = _tmp_root


def tearDownModule():
    if _prev_root is None:
        os.environ.pop("MYFUND_SNAPSHOTS_ROOT", None)
    else:
        os.environ["MYFUND_SNAPSHOTS_ROOT"] = _prev_root


from app.snapshot import (  # noqa: E402
    SnapshotError,
    SnapshotPathError,
    assert_snapshot_readable,
    build_kline_technical_summary,
    build_snapshot_injection,
    cleanup_snapshots,
    format_snapshot_for_agent,
    list_task_snapshots,
    prepare_kline_payload,
    read_snapshot,
    resolve_snapshot_path,
    snapshots_root,
    write_snapshot,
)


class SnapshotIOTests(unittest.TestCase):
    def setUp(self):
        os.environ["MYFUND_SNAPSHOTS_ROOT"] = _tmp_root
        self.task_id = "t55"
        self.run_id = "r101"
        self.kind = "kline_daily"

    def test_write_then_read_roundtrip(self):
        payload = {"symbol": "002155", "rows": [{"trade_date": "2026-09-01", "close": 19.2}]}
        path = write_snapshot(self.task_id, self.run_id, self.kind, payload)
        self.assertTrue(path.is_file())
        self.assertEqual(path, resolve_snapshot_path(self.task_id, self.run_id, self.kind))
        self.assertTrue(str(path).startswith(str(snapshots_root())))
        data = read_snapshot(path)
        self.assertEqual(data["task_id"], self.task_id)
        self.assertEqual(data["run_id"], self.run_id)
        self.assertEqual(data["kind"], self.kind)
        self.assertNotIn("user_id", data)
        self.assertIn("written_at", data)
        self.assertEqual(data["payload"]["symbol"], "002155")
        self.assertEqual(data["payload"]["rows"][0]["close"], 19.2)
        raw = path.read_text(encoding="utf-8")
        self.assertIn("002155", raw)

    def test_write_snapshot_persists_owner(self):
        path = write_snapshot(
            self.task_id, self.run_id, "owned", {"ok": True}, user_id=12
        )
        data = read_snapshot(path)
        self.assertEqual(data["user_id"], 12)
        assert_snapshot_readable(data, 12)

    def test_write_chinese_not_escaped(self):
        path = write_snapshot(self.task_id, self.run_id, "note", {"name": "湖南黄金"})
        text = path.read_text(encoding="utf-8")
        self.assertIn("湖南黄金", text)

    def test_atomic_write_replaces_previous(self):
        write_snapshot(self.task_id, self.run_id, self.kind, {"n": 1})
        path = write_snapshot(self.task_id, self.run_id, self.kind, {"n": 2})
        self.assertEqual(read_snapshot(path)["payload"]["n"], 2)
        leftovers = list(path.parent.glob("*.tmp"))
        self.assertEqual(leftovers, [])

    def test_prepare_kline_payload_compacts_window_and_calculates_ma_pair(self):
        rows = [
            {"trade_date": f"2026-{index // 28 + 1:02d}-{index % 28 + 1:02d}", "close": index}
            for index in range(1, 81)
        ]
        prepared = prepare_kline_payload(
            {"symbol": "600570", "count": len(rows), "rows": list(reversed(rows))},
            requested_rows=60,
            moving_average_periods=(20, 60),
        )
        self.assertEqual(prepared["source_count"], 80)
        self.assertEqual(prepared["requested_rows"], 60)
        self.assertEqual(prepared["analysis_rows"], 61)
        self.assertEqual(prepared["count"], 61)
        self.assertEqual(prepared["rows"][0]["close"], 20)
        summary = prepared["technical_summary"]
        self.assertEqual(summary["as_of"], "2026-03-25")
        self.assertEqual(summary["latest_close"], 80.0)
        self.assertEqual(summary["moving_averages"]["MA20"]["current"], 70.5)
        self.assertEqual(summary["moving_averages"]["MA60"]["current"], 50.5)
        self.assertEqual(summary["moving_averages"]["MA60"]["previous"], 49.5)
        self.assertEqual(summary["ma_pair"]["current_relation"], "above")
        self.assertEqual(summary["ma_pair"]["previous_relation"], "above")
        self.assertEqual(summary["ma_pair"]["cross"], "none")

    def test_kline_summary_marks_cross_unknown_without_previous_window(self):
        payload = {
            "symbol": "600570",
            "rows": [
                {"trade_date": f"2026-01-{index:02d}", "close": index}
                for index in range(1, 21)
            ],
        }
        summary = build_kline_technical_summary(payload, (5, 20))
        self.assertTrue(summary["moving_averages"]["MA20"]["sufficient_for_current"])
        self.assertFalse(summary["moving_averages"]["MA20"]["sufficient_for_cross"])
        self.assertEqual(summary["ma_pair"]["cross"], "unknown")

    def test_reject_path_traversal_on_read(self):
        outside = Path(tempfile.gettempdir()) / "not-a-snapshot.json"
        outside.write_text("{}", encoding="utf-8")
        with self.assertRaises(SnapshotPathError):
            read_snapshot(outside)
        with self.assertRaises(SnapshotPathError):
            read_snapshot(snapshots_root() / ".." / ".." / "etc" / "passwd")
        with self.assertRaises(SnapshotPathError):
            read_snapshot(str(snapshots_root()) + "/../../etc/passwd")

    def test_reject_unsafe_ids_on_write(self):
        for bad in ("../x", "a/b", "a\\b", "", "..", "x" * 200):
            with self.assertRaises(SnapshotPathError):
                write_snapshot(bad, self.run_id, self.kind, {})
            with self.assertRaises(SnapshotPathError):
                write_snapshot(self.task_id, bad, self.kind, {})
            with self.assertRaises(SnapshotPathError):
                write_snapshot(self.task_id, self.run_id, bad, {})

    def test_read_missing_file(self):
        path = resolve_snapshot_path(self.task_id, self.run_id, "missing")
        with self.assertRaises(FileNotFoundError):
            read_snapshot(path)

    def test_read_accepts_root_relative(self):
        write_snapshot(self.task_id, self.run_id, "rel", {"ok": 1})
        data = read_snapshot(f"{self.task_id}/{self.run_id}/rel.json")
        self.assertEqual(data["payload"]["ok"], 1)


class SnapshotInjectionTests(unittest.TestCase):
    def test_injection_lists_paths_and_forbids_refetch(self):
        path = write_snapshot("55", "9", "kline_daily", {"rows": [1, 2, 3]})
        text = build_snapshot_injection({"id": 55, "run_id": 9})
        self.assertIn("read_snapshot_file", text)
        self.assertIn(str(path), text)
        self.assertIn("kline_daily", text)
        self.assertIn("有快照以快照为主", text)
        self.assertIn("read_snapshot_file", text)
        self.assertIn("不要重复拉取", text)
        self.assertIn("只读行情/基本面", text)
        self.assertIn("max_chars", text)

    def test_injection_empty_when_no_task_id(self):
        self.assertEqual(build_snapshot_injection({}), "")
        self.assertEqual(build_snapshot_injection({"name": "x"}), "")

    def test_injection_no_files_still_guides(self):
        text = build_snapshot_injection({"task_id": "no_such_task", "run_id": "1"})
        self.assertIn("尚无快照文件", text)
        self.assertIn("只读行情/基本面", text)
        self.assertIn("以快照为主", text)

    def test_runner_injection_empty_until_files_exist(self):
        from app.automation_runner import _try_snapshot_injection

        fake_fs = MagicMock()
        task = {"id": "inj-empty", "symbols": ["000001.SZ"]}
        with patch.dict(sys.modules, {"fetch_snapshot": fake_fs}):
            self.assertEqual(_try_snapshot_injection(task, "r1"), "")
            path = write_snapshot("inj-empty", "r1", "kline_daily", {"rows": [1]})
            text = _try_snapshot_injection(task, "r1")
        self.assertIn("read_snapshot_file", text)
        self.assertIn(str(path), text)

    def test_runner_passes_data_plan_window_and_ma_periods_to_snapshot_fetch(self):
        from app.automation_runner import _try_snapshot_injection

        fake_fs = MagicMock()
        task = {
            "id": "inj-ma-window",
            "symbols": ["600570"],
            "name": "MA20/MA60 监控",
        }
        plan = {
            "quotes": {
                "symbols": ["600570"],
                "markets": {"600570": "A"},
            },
            "kline": {"enabled": True, "window": "60d"},
        }
        with patch.dict(sys.modules, {"fetch_snapshot": fake_fs}):
            self.assertEqual(
                _try_snapshot_injection(task, "r-ma", data_plan=plan), ""
            )
        fake_fs.run_fetch.assert_called_once_with(
            symbol="600570",
            task_id="inj-ma-window",
            run_id="r-ma",
            market="a",
            requested_rows=60,
            moving_average_periods=(20, 60),
            user_id=None,
        )

    def test_list_task_snapshots_prefers_run(self):
        a = write_snapshot("77", "1", "kline_daily", {"a": 1})
        b = write_snapshot("77", "2", "kline_daily", {"b": 1})
        only_run2 = list_task_snapshots("77", "2")
        self.assertEqual(only_run2, [b])
        all_runs = list_task_snapshots("77")
        self.assertEqual(set(all_runs), {a, b})


class SnapshotCleanupTests(unittest.TestCase):
    def test_cleanup_keeps_recent_deletes_old(self):
        old = write_snapshot("c1", "old", "kline_daily", {"old": True})
        new = write_snapshot("c1", "new", "kline_daily", {"new": True})
        old_mtime = time.time() - 10 * 86400
        os.utime(old, (old_mtime, old_mtime))
        result = cleanup_snapshots("c1", keep_days=7)
        self.assertEqual(result["deleted"], 1)
        self.assertGreaterEqual(result["kept"], 1)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertFalse(old.parent.exists())

    def test_cleanup_keep_days_zero_deletes_all(self):
        write_snapshot("c2", "r", "kline_daily", {"x": 1})
        result = cleanup_snapshots("c2", keep_days=0)
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(list_task_snapshots("c2"), [])

    def test_cleanup_missing_task_is_noop(self):
        result = cleanup_snapshots("does_not_exist", keep_days=7)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["kept"], 0)

    def test_cleanup_rejects_negative_days(self):
        with self.assertRaises(ValueError):
            cleanup_snapshots("c1", keep_days=-1)


class SnapshotFormatTests(unittest.TestCase):
    def test_format_truncates_with_hint(self):
        data = {"payload": {"rows": list(range(2000))}}
        text = format_snapshot_for_agent(data, max_chars=80)
        self.assertIn("已截断", text)
        self.assertLessEqual(len(text), 80 + 80)

    def test_format_no_truncate_when_short(self):
        data = {"payload": {"ok": True}}
        text = format_snapshot_for_agent(data, max_chars=4000)
        self.assertNotIn("已截断", text)
        self.assertIn("ok", text)


class ReadSnapshotFileToolTests(unittest.TestCase):
    def test_tool_registered_and_reads_by_path(self):
        from app.agent_tools import TOOL_REGISTRY, invoke_tool

        self.assertIn("read_snapshot_file", TOOL_REGISTRY)
        path = write_snapshot(
            "tool1", "r", "kline_daily", {"symbol": "002155", "rows": [1]}, user_id=7
        )
        text = asyncio.run(
            invoke_tool(
                "read_snapshot_file",
                {"path": str(path)},
                context={"user_id": 7},
            )
        )
        payload = json.loads(text)
        self.assertEqual(payload["payload"]["symbol"], "002155")

    def test_tool_reads_by_task_run_kind(self):
        from app.agent_tools import invoke_tool

        write_snapshot("tool2", "r9", "kline_daily", {"n": 3}, user_id=7)
        text = asyncio.run(
            invoke_tool(
                "read_snapshot_file",
                {"task_id": "tool2", "run_id": "r9", "kind": "kline_daily"},
                context={"user_id": 7},
            )
        )
        self.assertEqual(json.loads(text)["payload"]["n"], 3)

    def test_tool_rejects_cross_tenant_and_missing_identity(self):
        from app.agent_tools import invoke_tool

        path = write_snapshot("tool-own", "r", "kline_daily", {"n": 1}, user_id=7)
        denied = asyncio.run(
            invoke_tool(
                "read_snapshot_file",
                {"path": str(path)},
                context={"user_id": 8},
            )
        )
        self.assertIn("无权", denied)
        missing = asyncio.run(invoke_tool("read_snapshot_file", {"path": str(path)}))
        self.assertIn("用户身份", missing)
        with self.assertRaises(SnapshotError):
            assert_snapshot_readable(read_snapshot(path), 8)

    def test_tool_rejects_traversal_as_text(self):
        from app.agent_tools import invoke_tool

        text = asyncio.run(
            invoke_tool("read_snapshot_file", {"path": "/etc/passwd"})
        )
        self.assertIn("路径", text)
        self.assertNotIn("root:", text)

    def test_tool_max_chars_hint(self):
        from app.agent_tools import invoke_tool

        path = write_snapshot(
            "tool3", "r", "kline_daily", {"rows": ["x" * 50] * 40}, user_id=7
        )
        text = asyncio.run(
            invoke_tool(
                "read_snapshot_file",
                {"path": str(path), "max_chars": 120},
                context={"user_id": 7},
            )
        )
        self.assertIn("已截断", text)


if __name__ == "__main__":
    unittest.main()
