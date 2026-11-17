"""Share page HTML meta injection for IM unfurling (/share/{token})."""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test_local")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.main import SHARE_PAGE_DEFAULT_TITLE, share_page, spa_fallback  # noqa: E402
from app.main import app as real_app  # noqa: E402
from app.schema_sqlite import SCHEMA  # noqa: E402

SAMPLE_INDEX = """<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
    <title>麦复 myfund · AI 理财助手</title>
    <meta name="description" content="站点描述" />
    <meta name="keywords" content="麦复,迈富,myfund" />
    <meta property="og:site_name" content="麦复 myfund" />
    <meta property="og:type" content="website" />
    <meta property="og:title" content="麦复 myfund · AI 理财助手" />
    <meta property="og:description" content="站点描述" />
    <meta property="og:image" content="/og-default.png" />
    <meta name="twitter:card" content="summary" />
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>
"""

NO_TITLE_INDEX = """<!doctype html>
<html>
  <head>
    <meta charset="UTF-8" />
  </head>
  <body><div id="root"></div></body>
</html>
"""

ACTIVE_TOKEN = "shareActiveTok01"
CLOSED_TOKEN = "shareClosedTok01"
MISSING_TOKEN = "shareMissingTok1"
ACTIVE_TITLE = "宁德时代成长性复盘"
CLOSED_TITLE = "CLOSED_SHARE_TITLE_UNIQUE_XYZ"
XSS_TOKEN = "shareXssToken001"
LONG_TOKEN = "shareLongToken01"


class ShareMetaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT INTO user (id, username, password_hash, display_name, email) "
            "VALUES (1, 'share_meta_owner', 'x', '分享者', 'owner@example.com')"
        )
        self._insert_share(ACTIVE_TOKEN, ACTIVE_TITLE, "active")
        self._insert_share(CLOSED_TOKEN, CLOSED_TITLE, "closed")
        self.conn.commit()

        self.temp_dir = tempfile.TemporaryDirectory(prefix="myfund-share-meta-")
        self.dist = Path(self.temp_dir.name)
        (self.dist / "assets").mkdir()
        (self.dist / "assets" / "app.js").write_text(
            "console.log(1)\n", encoding="utf-8"
        )
        self._write_index(SAMPLE_INDEX)

        self.patches = [
            patch("app.share_routes.get_conn", return_value=self.conn),
            patch("app.main.FRONTEND_DIST", self.dist),
            patch("app.main._INDEX_HTML_CACHE", None),
        ]
        for item in self.patches:
            item.start()

        test_app = FastAPI()
        test_app.add_api_route(
            "/share/{token}", share_page, methods=["GET"], include_in_schema=False
        )
        test_app.add_api_route(
            "/{full_path:path}", spa_fallback, methods=["GET"], include_in_schema=False
        )
        self.client = TestClient(test_app)

    def tearDown(self) -> None:
        self.client.close()
        for item in reversed(self.patches):
            item.stop()
        self.conn.close()
        self.temp_dir.cleanup()

    def _write_index(self, text: str) -> None:
        (self.dist / "index.html").write_text(text, encoding="utf-8")

    def _insert_share(self, token: str, title: str, status: str) -> None:
        self.conn.execute(
            "INSERT INTO chat_share "
            "(token, user_id, session_id, title, message_ids, status) "
            "VALUES (?, 1, 'sess-meta', ?, '[]', ?)",
            (token, title, status),
        )

    def _get_share(self, token: str, **kwargs):
        return self.client.get(f"/share/{token}", **kwargs)

    def _assert_unique_share_metas(self, html: str) -> None:
        self.assertEqual(html.count('<meta property="og:title"'), 1)
        self.assertEqual(html.count('<meta property="og:description"'), 1)
        self.assertEqual(html.count('<meta name="description"'), 1)
        self.assertEqual(html.count('<meta name="twitter:card"'), 1)
        self.assertEqual(html.count('<meta property="og:url"'), 1)
        self.assertEqual(html.count('<meta property="og:site_name"'), 1)
        self.assertEqual(html.count('<meta property="og:type"'), 1)

    def _assert_baseline_kept(self, html: str) -> None:
        self.assertIn('<meta name="keywords"', html)
        self.assertIn("<meta charset", html)
        self.assertIn('name="viewport"', html)
        self.assertIn('rel="icon"', html)
        self.assertEqual(html.count('<meta property="og:image"'), 1)

    def test_active_token_injects_title_and_og_tags(self) -> None:
        response = self._get_share(
            ACTIVE_TOKEN,
            headers={
                "Host": "myfund.work",
                "X-Forwarded-Proto": "https",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        html = response.text
        self.assertIn(f"<title>{ACTIVE_TITLE} · 麦复 myfund</title>", html)
        self.assertIn(f'<meta property="og:title" content="{ACTIVE_TITLE}">', html)
        self.assertIn(f'<meta name="description" content="{ACTIVE_TITLE}">', html)
        self.assertIn('<meta property="og:site_name" content="麦复 myfund">', html)
        self.assertIn('<meta property="og:type" content="article">', html)
        self.assertIn(
            f'<meta property="og:description" content="{ACTIVE_TITLE}">', html
        )
        self.assertIn(
            f'<meta property="og:url" content="https://myfund.work/share/{ACTIVE_TOKEN}">',
            html,
        )
        self.assertIn('<meta name="twitter:card" content="summary">', html)
        self.assertNotIn('content="站点描述"', html)
        self.assertNotIn('content="website"', html)
        self.assertNotIn("麦复 myfund · AI 理财助手", html)
        self._assert_unique_share_metas(html)
        self._assert_baseline_kept(html)

    def test_missing_or_closed_token_uses_default_and_hides_real_title(self) -> None:
        closed = self._get_share(CLOSED_TOKEN)
        missing = self._get_share(MISSING_TOKEN)
        for response in (closed, missing):
            self.assertEqual(response.status_code, 200, response.text)
            html = response.text
            self.assertNotIn(CLOSED_TITLE, html)
            self.assertNotIn(ACTIVE_TITLE, html)
            self.assertIn(
                f"<title>{SHARE_PAGE_DEFAULT_TITLE} · 麦复 myfund</title>",
                html,
            )
            self.assertIn(
                f'<meta property="og:title" content="{SHARE_PAGE_DEFAULT_TITLE}">',
                html,
            )
            self.assertIn(
                f'<meta name="description" content="{SHARE_PAGE_DEFAULT_TITLE}">',
                html,
            )
            self.assertNotIn("麦复 myfund · AI 理财助手", html)
            self._assert_unique_share_metas(html)
            self._assert_baseline_kept(html)

    def test_title_special_chars_are_escaped_and_newlines_removed(self) -> None:
        raw = '<script>alert(1)</script>\nHe said "A & B"\r\nend'
        self._insert_share(XSS_TOKEN, raw, "active")
        self.conn.commit()
        response = self._get_share(XSS_TOKEN)
        self.assertEqual(response.status_code, 200, response.text)
        html = response.text
        escaped_script = "&lt;script&gt;alert(1)&lt;/script&gt;"
        self.assertNotIn("<script>", html)
        self.assertNotIn("alert(1)", html.replace(escaped_script, ""))
        self.assertIn(escaped_script, html)
        self.assertIn("&quot;A &amp; B&quot;", html)
        og_title = re.search(r'property="og:title" content="([^"]*)"', html)
        self.assertIsNotNone(og_title)
        self.assertNotIn("\n", og_title.group(1))
        self.assertNotIn("\r", og_title.group(1))
        page_title = re.search(r"<title>(.*?)</title>", html)
        self.assertIsNotNone(page_title)
        self.assertNotIn("\n", page_title.group(1))

    def test_title_with_backslashes_and_group_refs_is_literal(self) -> None:
        """P2-4：标题含 \\U、\\d、\\g<0> 不得被 re.sub 当转义解析（曾 500）。"""
        raw = r"C:\Users\me 的估值 \d+ \g<0> \1 结束"
        self._insert_share("shareBackslash01", raw, "active")
        self.conn.commit()
        response = self._get_share("shareBackslash01")
        self.assertEqual(response.status_code, 200, response.text)
        html = response.text
        expected = raw.replace("<", "&lt;").replace(">", "&gt;")
        self.assertIn(f"<title>{expected} · 麦复 myfund</title>", html)
        self.assertIn(f'<meta property="og:title" content="{expected}">', html)
        self.assertIn("</head>", html)
        self._assert_unique_share_metas(html)

    def test_overlong_title_is_truncated(self) -> None:
        raw = "测" * 200
        self._insert_share(LONG_TOKEN, raw, "active")
        self.conn.commit()
        response = self._get_share(LONG_TOKEN)
        self.assertEqual(response.status_code, 200, response.text)
        expected = "测" * 120
        self.assertIn(f"<title>{expected} · 麦复 myfund</title>", response.text)
        self.assertNotIn("测" * 121, response.text)

    def test_response_has_no_cache_headers(self) -> None:
        response = self._get_share(ACTIVE_TOKEN)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.headers.get("cache-control"),
            "no-cache, no-store, must-revalidate",
        )

    def test_lookup_error_uses_default_title(self) -> None:
        with patch(
            "app.share_routes.get_conn",
            side_effect=RuntimeError("db down"),
        ):
            response = self._get_share(ACTIVE_TOKEN)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(ACTIVE_TITLE, response.text)
        self.assertIn(SHARE_PAGE_DEFAULT_TITLE, response.text)

    def test_missing_title_anchor_returns_original_html(self) -> None:
        self._write_index(NO_TITLE_INDEX)
        with patch("app.main._INDEX_HTML_CACHE", None):
            response = self._get_share(ACTIVE_TOKEN)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.text, NO_TITLE_INDEX)
        self.assertNotIn("og:title", response.text)

    def test_assets_api_and_spa_fallback_unchanged(self) -> None:
        asset = self.client.get("/assets/app.js")
        self.assertEqual(asset.status_code, 200, asset.text)
        self.assertEqual(asset.text, "console.log(1)\n")
        self.assertEqual(
            asset.headers.get("cache-control"),
            "public, max-age=31536000, immutable",
        )

        missing_api = self.client.get("/api/not-a-real-share-meta-route")
        self.assertEqual(missing_api.status_code, 404)
        self.assertEqual(missing_api.json(), {"detail": "Not Found"})

        spa = self.client.get("/chat")
        self.assertEqual(spa.status_code, 200, spa.text)
        self.assertIn("<title>麦复 myfund · AI 理财助手</title>", spa.text)
        self.assertNotIn(f"{ACTIVE_TITLE} · 麦复 myfund", spa.text)
        self.assertNotIn('property="og:type" content="article"', spa.text)
        self.assertEqual(
            spa.headers.get("cache-control"),
            "no-cache, no-store, must-revalidate",
        )

    def test_conflicting_baseline_meta_replaced_not_duplicated(self) -> None:
        variant = """<!doctype html>
<html>
  <head>
    <meta charset="UTF-8">
    <meta content="old-desc" name="description">
    <meta content="old-og" property='og:title' />
    <title>old</title>
    <meta name="keywords" content="keep-me">
    <link rel="icon" href="/favicon.svg">
    <meta name="viewport" content="width=device-width">
    <meta property="og:image" content="/keep-image.png">
  </head>
  <body></body>
</html>
"""
        self._write_index(variant)
        with patch("app.main._INDEX_HTML_CACHE", None):
            response = self._get_share(ACTIVE_TOKEN)
        self.assertEqual(response.status_code, 200, response.text)
        html = response.text
        self.assertEqual(html.count('<meta property="og:title"'), 1)
        self.assertEqual(html.count('<meta name="description"'), 1)
        self.assertIn(f'<meta property="og:title" content="{ACTIVE_TITLE}">', html)
        self.assertIn('<meta name="keywords" content="keep-me">', html)
        self.assertIn("<meta charset", html)
        self.assertIn('name="viewport"', html)
        self.assertIn('rel="icon"', html)
        self.assertIn('property="og:image" content="/keep-image.png"', html)
        self.assertNotIn("old-og", html)
        self.assertNotIn("old-desc", html)

    def test_real_app_registers_share_route_before_spa_catchall(self) -> None:
        paths = [
            getattr(route, "path", "")
            for route in real_app.routes
            if getattr(route, "path", "") in {"/share/{token}", "/{full_path:path}"}
        ]
        self.assertEqual(paths, ["/share/{token}", "/{full_path:path}"])
        health = next(
            (
                route
                for route in real_app.routes
                if getattr(route, "path", "") == "/api/health"
            ),
            None,
        )
        self.assertIsNotNone(health)


if __name__ == "__main__":
    unittest.main()
