"""Global search must be account-scoped, bounded, read-only and actionable."""
from __future__ import annotations

import inspect
import json
import unittest
import uuid
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.db import get_conn, init_db
from app.mybot_search import _where_match, analysis, analysis_match_tier, router, search, search_collections
from app import product_catalog


class MybotSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        def index():
            with get_conn() as conn:
                return product_catalog.ProductIndex(product_catalog.local_products(conn)), False
        mock = patch.object(product_catalog, "catalogue", side_effect=index)
        mock.start()
        self.addCleanup(mock.stop)
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES (?, 'unused')", ("search_" + uuid.uuid4().hex,)).lastrowid)
            self.other = int(conn.execute("INSERT INTO user(username,password_hash) VALUES (?, 'unused')", ("search_other_" + uuid.uuid4().hex,)).lastrowid)
            self.bot = int(conn.execute("INSERT INTO mybot(user_id,name,persona) VALUES (?, '黄金研究员', '研究黄金、基金')", (self.uid,)).lastrowid)
            self.other_bot = int(conn.execute("INSERT INTO mybot(user_id,name,persona) VALUES (?, '黄金私密机器人', '')", (self.other,)).lastrowid)
            self.group = int(conn.execute("INSERT INTO watchlist_group(user_id,name,is_default,sort) VALUES (?, '自选', 1, 0)", (self.uid,)).lastrowid)
            self.stock = int(conn.execute("INSERT INTO watchlist_item(user_id,name,symbol,type,market,exchange,group_id) VALUES (?, '黄金ETF', '518880', 'fund', 'CN', 'XSHG', ?)", (self.uid, self.group)).lastrowid)

    def _run(self, title="分析黄金走势", answer="黄金短期承压，若利率回落则重新评估。", *, uid=None, bot=None, status="succeeded"):
        with get_conn() as conn:
            return int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,answer) VALUES (?, ?, ?, ?, ?)", (uid or self.uid, bot or self.bot, status, title, answer)).lastrowid)

    def _page(self, title="黄金报告.md", summary="黄金分析", *, uid=None, bot=None, source="bot"):
        with get_conn() as conn:
            return int(conn.execute("INSERT INTO library_item(user_id,bot_id,kind,title,summary,source,source_ref) VALUES (?, ?, 'file', ?, ?, ?, ?)", (uid or self.uid, bot or self.bot, title, summary, source, uuid.uuid4().hex)).lastrowid)

    def _search(self, q="", kind="all", offset=0, limit=12):
        with get_conn() as conn:
            return search_collections(conn, self.uid, query=q, kind=kind, offset=offset, limit=limit)

    def test_all_four_collections_are_owner_scoped_and_have_real_identities(self):
        run = self._run()
        page = self._page()
        self._run(uid=self.other, bot=self.other_bot)
        self._page(uid=self.other, bot=self.other_bot)
        with get_conn() as conn:
            conn.execute("INSERT INTO watchlist_item(user_id,name,symbol,type) VALUES (?, '黄金机密', 'PRIVATE', 'stock')", (self.other,))
        data = self._search("黄金")["groups"]
        self.assertEqual([r["id"] for r in data["bot"]["items"]], [self.bot])
        self.assertEqual([r["id"] for r in data["analysis"]["items"]], [run])
        self.assertEqual([r["id"] for r in data["library"]["items"]], [page])
        self.assertEqual([r["id"] for r in data["product"]["items"]], [self.stock])
        self.assertEqual(data["product"]["items"][0]["group_id"], self.group)

    def test_search_reads_persisted_history_older_than_first_30_and_pages(self):
        old = self._run(title="历史独有关键词", answer="投资纪律")
        for index in range(36):
            self._run(title=f"新研究 {index}", answer="现金流")
        result = self._search("独有关键词", "analysis")["groups"]["analysis"]
        self.assertEqual([r["id"] for r in result["items"]], [old])
        first = self._search("", "analysis", limit=12)["groups"]["analysis"]
        second = self._search("", "analysis", offset=first["next_offset"], limit=12)["groups"]["analysis"]
        self.assertTrue(first["has_more"])
        self.assertFalse({r["id"] for r in first["items"]} & {r["id"] for r in second["items"]})
        self.assertEqual(len(second["items"]), 12)

    def test_chinese_multi_word_code_and_case_insensitive_name_search(self):
        self.assertEqual(len(self._search("518", "product")["groups"]["product"]["items"]), 1)
        self.assertEqual(len(self._search("黄金 etf", "product")["groups"]["product"]["items"]), 1)
        self.assertEqual(len(self._search("黄金 不存在", "product")["groups"]["product"]["items"]), 0)

    def test_public_product_search_includes_non_watchlist_codes_and_keeps_private_data_scoped(self):
        with get_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO security_catalog(code,name,type,market,exchange,kw) VALUES ('02268','药明合联','hk','HK','HKEX','药明合联')")
            conn.execute("INSERT OR REPLACE INTO security_catalog(code,name,type,market,exchange,kw) VALUES ('BRK.B','Berkshire Hathaway','us','US','NYSE','Berkshire Hathaway')")
        for query, code in (("02268", "02268"), ("02268.HK", "02268"), ("药明合联", "02268"), ("BRK.B", "BRK.B")):
            found = self._search(query, "product")["groups"]["product"]["items"]
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["symbol"], code)
            self.assertTrue(found[0]["id"].startswith("product:"))
            self.assertNotIn("user_id", found[0])
        self.assertEqual(self._search("PRIVATE", "product")["groups"]["product"]["items"], [])

    def test_analysis_skips_greeting_examples_and_ranks_the_question_first(self):
        asked = self._run(title="600519 今天怎么样", answer="贵州茅台收在 1439。")
        discussed = self._run(title="食品饮料里看哪只", answer="贵州茅台 600519 的估值还在行业上沿。")
        self._run(title="你好", answer="例如你可以问 600519 的行情。我是选股专家。")
        self._run(title="你有什么技能?", answer="比如 600519、贵州茅台、中国海油。")
        self._run(title="帮我选股", answer="例如 600519 只是举例。真正要看的是银行。")
        found = [row["id"] for row in self._search("600519", "analysis")["groups"]["analysis"]["items"]]
        self.assertEqual(found, [asked, discussed])
        self.assertIsNone(analysis_match_tier("你好", "例如 600519 的估值", "600519"))
        self.assertEqual(analysis_match_tier("600519 今天怎么样", "收到", "600519"), 0)

    def test_like_wildcards_are_literal_and_sql_injection_is_not_executed(self):
        self._page(title="利润_同比100%!.md", summary="经营分析")
        self._page(title="利润X同比1000.md", summary="经营分析")
        for query in ("_", "%", "!"):
            self.assertEqual(len(self._search(query, "library")["groups"]["library"]["items"]), 1)
        self.assertEqual(self._search("' OR 1=1 --", "library")["groups"]["library"]["items"], [])
        clause, params = _where_match(("l.title",), "_%!")
        self.assertIn("ESCAPE '!'", clause)
        self.assertEqual(params, ["%!_!%!!%"])

    def test_us_watchlist_without_venue_does_not_duplicate_known_catalogue_product(self):
        with get_conn() as conn:
            conn.execute("INSERT INTO watchlist_item(user_id,name,symbol,type,market) VALUES (?, '苹果', 'AAPL', 'us', 'US')", (self.uid,))
            conn.execute("INSERT OR REPLACE INTO security_catalog(code,name,type,market,exchange,kw) VALUES ('AAPL','Apple Inc.','us','US','NASDAQ','Apple Inc.')")
        found = self._search("AAPL", "product")["groups"]["product"]["items"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["exchange"], "NASDAQ")

    def test_generated_diagnostics_not_returned_but_uploaded_text_kept(self):
        self._run(answer="本次分析存在数据缺口，无法判断公司基本面。\n\n公司利润增速放缓，保持观望。")
        self._page(title="普通分析.md", summary="本次研究存在证据缺口。\n\n利润增速放缓。")
        uploaded = self._page(title="接口异常排查手册.txt", summary="用户上传的接口异常说明", source="upload")
        data = self._search()["groups"]
        report = data["analysis"]["items"][0]
        self.assertNotIn("数据缺口", report["summary"])
        self.assertIn("利润增速放缓", report["summary"])
        bot_page = next(r for r in data["library"]["items"] if r["source"] == "bot")
        self.assertNotIn("证据缺口", bot_page["summary"])
        upload = next(r for r in data["library"]["items"] if r["id"] == uploaded)
        self.assertEqual(upload["summary"], "用户上传的接口异常说明")

    def test_analysis_opens_actual_owned_page_and_rejects_cross_owner_marker(self):
        page = self._page()
        marker = '<!--library_page ' + json.dumps({"id": page, "title": "黄金报告", "toc": ["结论"]}, ensure_ascii=False) + '-->'
        run = self._run(answer="黄金短期承压。\n\n" + marker)
        detail = analysis(run, user={"id": self.uid})
        self.assertEqual(detail["reader"]["libraryItemId"], page)
        self.assertEqual(detail["bot_id"], self.bot)
        foreign = self._page(uid=self.other, bot=self.other_bot)
        forged = self._run(answer='合法正文\n<!--library_page {"id":' + str(foreign) + ',"title":"机密"}-->')
        safe = analysis(forged, user={"id": self.uid})["reader"]
        self.assertNotIn("libraryItemId", safe)
        self.assertEqual(safe["markdown"], "合法正文")

    def test_analysis_detail_keeps_conditions_hides_platform_fault_and_denies_other_owner(self):
        run = self._run(answer="接口异常，请稍后重试。\n\n若收入下滑，则下调估值。")
        self.assertEqual(analysis(run, user={"id": self.uid})["reader"]["markdown"], "若收入下滑，则下调估值。")
        with self.assertRaises(HTTPException) as error:
            analysis(run, user={"id": self.other})
        self.assertEqual(error.exception.status_code, 404)

    def test_running_empty_or_deleted_bot_rows_not_exposed(self):
        self._run(status="running")
        self._run(answer="")
        deleted = self._run(bot=999999)
        self.assertEqual(self._search("", "analysis")["groups"]["analysis"]["items"], [])
        with self.assertRaises(HTTPException):
            analysis(deleted, user={"id": self.uid})

    def test_malformed_legacy_page_ids_fall_back_to_inline_without_500(self):
        for page_id in ("bad-id", {}, [], True, 1.5, -1, "9" * 100):
            marker = '<!--library_page ' + json.dumps({"id": page_id, "title": "旧报告"}) + '-->'
            run = self._run(answer="保留真实结论。\n\n" + marker)
            reader = analysis(run, user={"id": self.uid})["reader"]
            self.assertNotIn("libraryItemId", reader)
            self.assertEqual(reader["markdown"], "保留真实结论。")

    def test_diagnostic_crossing_bounded_sql_excerpt_never_leaks_partial_sentence(self):
        body = "本次研究" + "正在尝试核对" * 2600 + "，由于数据接口异常，分析不完整。"
        run = self._run(answer=body)
        item = self._search("", "analysis")["groups"]["analysis"]["items"][0]
        self.assertEqual(item["id"], run)
        self.assertEqual(item["summary"], "")
        supported = "公司利润增速放缓，保持观望。\n\n"
        self._run(answer=supported + body)
        item = self._search("", "analysis")["groups"]["analysis"]["items"][0]
        self.assertEqual(item["summary"], supported.strip())

    def test_library_summary_and_inline_reader_also_drop_truncated_giant_diagnostics(self):
        page = self._page(summary="本次研究" + "正在尝试核对" * 300 + "，由于数据接口异常，分析不完整。")
        item = next(r for r in self._search("", "library")["groups"]["library"]["items"] if r["id"] == page)
        self.assertEqual(item["summary"], "")
        run = self._run(answer="本次研究" + "正在尝试核对" * 35000 + "，由于数据接口异常，分析不完整。")
        self.assertEqual(analysis(run, user={"id": self.uid})["reader"]["markdown"], "")

    def test_endpoints_validate_bounds_and_stay_in_threadpool(self):
        self.assertFalse(inspect.iscoroutinefunction(search))
        self.assertFalse(inspect.iscoroutinefunction(analysis))
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: {"id": self.uid}
        with TestClient(app) as client:
            for suffix in ("q=" + "x" * 121, "kind=unknown", "limit=21", "offset=-1", "offset=10001"):
                self.assertEqual(client.get("/api/mybot-search?" + suffix).status_code, 422)
            response = client.get("/api/mybot-search?q=518880&kind=product")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["groups"]["product"]["items"][0]["id"], self.stock)


if __name__ == "__main__":
    unittest.main()
