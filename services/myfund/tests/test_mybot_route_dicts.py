# -*- coding: utf-8 -*-
"""route_keyword / route_trigger：DB 为真源，空表种子一次，在线不回退常量。"""
from __future__ import annotations

import unittest

from app.db import get_conn, init_db
from app.mybot_decision import load_online_question_bank
from app.mybot_route import classify_mybot_intent
from app.mybot_route_bank import invalidate_route_bank_cache, load_published_route_bank
from app.mybot_route_correction import detect_route_correction
from app.mybot_route_dicts import (
    SEED_ROUTE_KEYWORDS,
    SEED_ROUTE_TRIGGERS,
    _mysql_ci_key,
    create_route_keyword,
    create_route_trigger,
    ensure_route_dicts_schema,
    invalidate_route_dict_cache,
    list_route_keywords,
    list_route_triggers,
    set_route_keyword_enabled,
)
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA


class RouteDictSchemaTests(unittest.TestCase):
    def test_schema_registered(self):
        self.assertIn("route_keyword", MYSQL_TABLES)
        self.assertIn("route_trigger", MYSQL_TABLES)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_keyword", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_trigger", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_keyword", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS route_trigger", SCHEMA)

    def test_seed_omits_maifang(self):
        self.assertFalse(any("麦放" in item["pattern"] for item in SEED_ROUTE_KEYWORDS))
        self.assertFalse(any("麦放" in item["pattern"] for item in SEED_ROUTE_TRIGGERS))

    def test_seed_unique_under_mysql_ci_padspace(self):
        seen: set[tuple[str, str]] = set()
        for item in (*SEED_ROUTE_KEYWORDS, *SEED_ROUTE_TRIGGERS):
            key = _mysql_ci_key(item["group_name"], item["pattern"])
            self.assertNotIn(key, seen, key)
            seen.add(key)
        kline_patterns = {
            item["pattern"]
            for item in SEED_ROUTE_KEYWORDS
            if item["group_name"] == "kline"
        }
        self.assertEqual(kline_patterns, {"日线", "日k", "k线", "kline"})
        self.assertIn(("daily_basic", "估值"), {(i["group_name"], i["pattern"]) for i in SEED_ROUTE_KEYWORDS})
        self.assertIn(("index", "上证"), {(i["group_name"], i["pattern"]) for i in SEED_ROUTE_KEYWORDS})


class RouteDictLoaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        invalidate_route_dict_cache()

    def test_ensure_seeds_once_and_classify_reads_db(self):
        ensure_route_dicts_schema()
        keywords = list_route_keywords()["items"]
        triggers = list_route_triggers()["items"]
        self.assertGreater(len(keywords), 10)
        self.assertGreater(len(triggers), 5)
        self.assertEqual(classify_mybot_intent("看仓位").intent, "holdings")
        self.assertEqual(classify_mybot_intent("帮我写一份茅台研报").destination, "expert")
        self.assertEqual(classify_mybot_intent("上证").intent, "quote")
        self.assertEqual(classify_mybot_intent("创业板指").intent, "quote")
        self.assertEqual(classify_mybot_intent("600519 估值").intent, "daily_basic")
        self.assertEqual(detect_route_correction("找专家")[0], "expert_research")
        self.assertIsNone(detect_route_correction("这该麦放"))
        self.assertIsNone(detect_route_correction("别拉麦放"))

    def test_seed_repairs_missing_groups(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM route_keyword WHERE group_name IN ('index', 'daily_basic')")
        invalidate_route_dict_cache()
        ensure_route_dicts_schema()
        self.assertEqual(classify_mybot_intent("上证").intent, "quote")
        self.assertEqual(classify_mybot_intent("600519 估值").intent, "daily_basic")

    def test_disable_keyword_changes_live_classify(self):
        created = create_route_keyword(
            {
                "group_name": "expert_explicit",
                "pattern": f"请立刻出深度专报_{self.id()}",
                "match_type": "contains",
                "destination": "expert",
                "intent": "expert",
                "reason": "explicit_expert",
            }
        )
        text = created["pattern"]
        self.assertEqual(classify_mybot_intent(text).reason, "explicit_expert")
        set_route_keyword_enabled(created["id"], False)
        self.assertEqual(classify_mybot_intent(text).reason, "unclassified")

    def test_reject_maifang_on_write(self):
        with self.assertRaises(ValueError):
            create_route_trigger(
                {
                    "group_name": "correction_research",
                    "pattern": "这该麦放",
                    "gold_route": "expert_research",
                    "source": "user_correct",
                }
            )

    def test_online_bank_fail_closed_when_unpublished(self):
        with get_conn() as conn:
            previous = conn.execute(
                "SELECT version, status FROM route_question_bank"
            ).fetchall()
            conn.execute("UPDATE route_question_bank SET status = 'draft'")
        invalidate_route_bank_cache()
        try:
            self.assertIsNone(load_published_route_bank())
            self.assertIsNone(load_online_question_bank())
        finally:
            with get_conn() as conn:
                for row in previous:
                    conn.execute(
                        "UPDATE route_question_bank SET status = ? WHERE version = ?",
                        (row["status"], row["version"]),
                    )
            invalidate_route_bank_cache()
            self.assertIsNotNone(load_online_question_bank())


if __name__ == "__main__":
    unittest.main()
