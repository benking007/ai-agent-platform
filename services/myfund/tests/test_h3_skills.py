# -*- coding: utf-8 -*-
"""H3：skill frontmatter / fin_data_query 白名单 / web_search mock / web_fetch 内网拒绝。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

import httpx

from app import agent_tools as at
from app import agent_tools_web as web_tools
from app.agent_tools import invoke_tool

FAKE_DDG_HTML = """
<html><body>
<a class="result-link" href="https://example.com/a">腾讯控股财报一</a>
<td class="result-snippet">第三季度营收摘要A</td>
<a class="result-link" href="https://example.com/b">腾讯控股财报二</a>
<td class="result-snippet">净利润摘要B</td>
<a class="result-link" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fc">标题C</a>
<td class="result-snippet">摘要C</td>
</body></html>
"""


class TestSkillFrontmatter(unittest.TestCase):
    def test_parse_name_description(self):
        text = """---
name: fin-data-demo
description: 看看 X 的综述入口
---

# body
hello
"""
        meta = at.parse_skill_frontmatter(text)
        self.assertEqual(meta.get("name"), "fin-data-demo")
        self.assertIn("看看 X", meta.get("description", ""))

    def test_list_skills_from_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / "fin-data-demo"
            d.mkdir()
            (d / "SKILL.md").write_text(
                "---\nname: fin-data-demo\ndescription: 测试描述框架\n---\n# x\n",
                encoding="utf-8",
            )
            items = at.list_skill_catalog(skills_dir=root)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["name"], "fin-data-demo")
            self.assertIn("测试描述", items[0]["description"])

    def test_list_skills_cache_ttl(self):
        at.invalidate_skill_cache()
        fake = [{"name": "cached", "description": "x"}]
        with (
            patch.object(at, "_scan_skills", return_value=fake) as scan,
            patch.object(at, "SKILLS_DIR", Path("/tmp/not-used")),
        ):
            first = at.list_skill_catalog()
            second = at.list_skill_catalog()
            self.assertEqual(first, fake)
            self.assertEqual(second, fake)
            self.assertEqual(scan.call_count, 1)
        at.invalidate_skill_cache()


class TestReadSkill(unittest.IsolatedAsyncioTestCase):
    async def test_missing_and_traversal(self):
        missing = await invoke_tool("read_skill", {"name": "not-a-real-skill-xyz"})
        self.assertIn("未找到", missing)
        traversal = await invoke_tool("read_skill", {"name": "../etc"})
        self.assertIn("未找到", traversal)
        empty = await invoke_tool("read_skill", {})
        self.assertIn("缺少 name", empty)


class TestFinDataQueryWhitelist(unittest.IsolatedAsyncioTestCase):
    async def test_reject_non_api_path(self):
        for path in ("/etc/passwd", "api/v1/x", "/admin", "/API/v1/x"):
            text = await invoke_tool("fin_data_query", {"path": path})
            self.assertIn("必须以 /api/ 开头", text, path)

    async def test_reject_non_dict_params(self):
        text = await invoke_tool(
            "fin_data_query",
            {"path": "/api/v1/composite/stock-dossier", "params": "[1,2]"},
        )
        self.assertIn("dict", text)

    async def test_reject_writeish_and_non_v1_prefix(self):
        denied = await invoke_tool("fin_data_query", {"path": "/api/v1/jobs/create"})
        self.assertIn("禁止写操作", denied)
        prefix = await invoke_tool("fin_data_query", {"path": "/api/admin/x"})
        self.assertIn("/api/v1/", prefix)

    async def test_allow_api_path_and_json_params(self):
        fake = {"ok": True, "code": "600519"}
        with patch.object(at, "_proxy_get", new=AsyncMock(return_value=fake)) as mocked:
            text = await invoke_tool(
                "fin_data_query",
                {
                    "path": "/api/v1/composite/stock-dossier",
                    "params": '{"code":"600519"}',
                },
            )
        mocked.assert_awaited()
        args, _kwargs = mocked.call_args
        self.assertEqual(args[0], "/api/v1/composite/stock-dossier")
        self.assertEqual(args[1].get("code"), "600519")
        payload = json.loads(text)
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("code"), "600519")


FAKE_SEARXNG = {
    "query": "茅台 最新公告",
    "results": [
        {
            "title": "贵州茅台：2024年年度报告",
            "url": "https://example.com/moutai-ar",
            "content": "公司发布年度报告，营业收入与净利润摘要。" + ("字" * 260),
            "engine": "google",
        },
        {
            "title": "茅台公告一览",
            "url": "https://example.com/moutai-list",
            "content": "巨潮资讯网公告列表",
            "engine": "bing",
            "engines": ["bing", "baidu"],
        },
        {
            "title": "DeepSeek 相关新闻",
            "url": "https://example.com/deepseek",
            "content": "模型发布与行业评论",
            "engine": "duckduckgo",
        },
    ],
}


class TestWebExtractionContract(unittest.IsolatedAsyncioTestCase):
    def test_legacy_facade_reexports_without_duplicate_throttle_state(self):
        for name in (
            "public_http_url_error",
            "parse_ddg_lite_results",
            "parse_searxng_results",
            "_strip_html",
            "_decode_ddg_href",
            "_format_search_hits",
            "_searxng_search",
            "_throttle_web_search",
        ):
            self.assertIs(getattr(at, name), getattr(web_tools, name), name)
        self.assertNotIn("_WEB_SEARCH_STATE_LOCK", vars(web_tools))
        self.assertNotIn("_WEB_SEARCH_LAST", vars(web_tools))
        self.assertIs(at.TOOL_REGISTRY["web_search"].handler, at._h_web_search)
        self.assertIs(at.TOOL_REGISTRY["web_fetch"].handler, at._h_web_fetch)

    async def test_legacy_patch_paths_reach_extracted_search(self):
        hits = [
            {
                "title": "兼容路径",
                "url": "https://example.com/compat",
                "snippet": "patched",
            }
        ]
        with (
            patch.object(at, "_throttle_web_search", new=AsyncMock()) as throttle,
            patch.object(
                at,
                "_searxng_search",
                new=AsyncMock(return_value=(hits, ["test-engine"])),
            ) as search,
        ):
            text = await at._h_web_search({"query": "patch compatibility"})

        throttle.assert_awaited_once_with()
        search.assert_awaited_once_with(
            "patch compatibility",
            time_range="none",
            category="general",
            language="",
        )
        self.assertIn("https://example.com/compat", text)


class TestWebSearchMock(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        at._WEB_SEARCH_LAST = time.monotonic() - 10

    async def test_parses_searxng_json(self):
        resp = SimpleNamespace(status_code=200, json=lambda: FAKE_SEARXNG, text="")
        with patch.object(httpx.AsyncClient, "get", new=AsyncMock(return_value=resp)) as mocked:
            text = await invoke_tool(
                "web_search",
                {"query": "茅台 最新公告", "time_range": "week", "category": "news"},
            )
        mocked.assert_awaited()
        args, kwargs = mocked.call_args
        self.assertIn("/search", args[0])
        self.assertEqual(kwargs["params"]["q"], "茅台 最新公告")
        self.assertEqual(kwargs["params"]["format"], "json")
        self.assertEqual(kwargs["params"]["time_range"], "week")
        self.assertEqual(kwargs["params"]["categories"], "news")
        self.assertIn("来源: SearXNG", text)
        self.assertIn("来源引擎: google, bing, baidu, duckduckgo", text)
        self.assertIn("贵州茅台：2024年年度报告", text)
        self.assertIn("https://example.com/moutai-ar", text)
        self.assertLessEqual(len(text), at.WEB_SEARCH_MAX_CHARS)
        self.assertLessEqual(
            len([ln for ln in text.splitlines() if "字" in ln][0]),
            at.WEB_SEARCH_SNIPPET_MAX + 8,
        )
        self.assertNotIn("DuckDuckGo", text)

    async def test_searxng_empty_falls_back_to_ddg(self):
        empty = SimpleNamespace(status_code=200, json=lambda: {"results": []}, text="{}")
        ddg = SimpleNamespace(status_code=200, text=FAKE_DDG_HTML)
        with patch.object(
            httpx.AsyncClient, "get", new=AsyncMock(side_effect=[empty, ddg])
        ) as mocked:
            text = await invoke_tool("web_search", {"query": "腾讯控股 最新财报"})
        self.assertEqual(mocked.await_count, 2)
        self.assertIn("来源: DuckDuckGo lite（兜底）", text)
        self.assertIn("腾讯控股财报一", text)
        self.assertIn("https://example.com/a", text)
        self.assertIn("https://example.com/c", text)

    async def test_searxng_5xx_falls_back_to_ddg(self):
        bad = SimpleNamespace(status_code=503, json=lambda: {}, text="unavailable")
        ddg = SimpleNamespace(status_code=200, text=FAKE_DDG_HTML)
        with patch.object(httpx.AsyncClient, "get", new=AsyncMock(side_effect=[bad, ddg])):
            text = await invoke_tool("web_search", {"query": "测试"})
        self.assertIn("DuckDuckGo lite", text)
        self.assertIn("腾讯控股财报一", text)

    async def test_searxng_timeout_falls_back_to_ddg(self):
        ddg = SimpleNamespace(status_code=200, text=FAKE_DDG_HTML)
        with patch.object(
            httpx.AsyncClient,
            "get",
            new=AsyncMock(side_effect=[httpx.TimeoutException("timed out"), ddg]),
        ):
            text = await invoke_tool("web_search", {"query": "测试"})
        self.assertIn("DuckDuckGo lite", text)
        self.assertIn("腾讯控股财报一", text)

    async def test_parses_ddg_lite_html(self):
        resp = SimpleNamespace(status_code=200, text=FAKE_DDG_HTML)
        with patch.object(httpx.AsyncClient, "get", new=AsyncMock(return_value=resp)):
            text = await invoke_tool("web_search", {"query": "腾讯控股 最新财报"})
        self.assertIn("腾讯控股财报一", text)
        self.assertIn("https://example.com/a", text)
        self.assertIn("https://example.com/c", text)
        self.assertGreaterEqual(text.count("\n   "), 4)

    async def test_parses_single_quoted_attrs(self):
        html = (
            "<a rel='nofollow' href='https://example.com/x' class='result-link'>单引号标题</a>"
            "<td class='result-snippet'>单引号摘要</td>"
        )
        resp = SimpleNamespace(status_code=200, text=html)
        with patch.object(httpx.AsyncClient, "get", new=AsyncMock(return_value=resp)):
            text = await invoke_tool("web_search", {"query": "测试"})
        self.assertIn("单引号标题", text)
        self.assertIn("https://example.com/x", text)
        self.assertIn("单引号摘要", text)

    async def test_http_error_is_friendly(self):
        with patch.object(
            httpx.AsyncClient,
            "get",
            new=AsyncMock(side_effect=httpx.ConnectError("boom")),
        ):
            text = await invoke_tool("web_search", {"query": "黄金"})
        self.assertIn("搜索失败", text)
        self.assertNotIn("Traceback", text)


class TestWebFetchIntranet(unittest.IsolatedAsyncioTestCase):
    async def test_reject_private_ips(self):
        mocked = AsyncMock()
        with patch.object(httpx.AsyncClient, "get", new=mocked):
            for url in (
                "http://127.0.0.1/",
                "http://192.168.1.1/x",
                "http://10.0.0.8/",
                "http://172.16.5.1/",
                "https://localhost/",
                "ftp://example.com/",
            ):
                text = await invoke_tool("web_fetch", {"url": url})
                self.assertTrue(
                    "内网" in text or "http/https" in text,
                    f"{url} -> {text}",
                )
        mocked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
