"""Anonymous artifact pages, idempotency, owner revocation and path boundaries."""

import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.artifact_charts import STATIC_ROOT, render_chart_block
from app.auth import get_current_user
from app.html_report import render_html_report
from app.schema_sqlite import SCHEMA
from app.share_routes import ensure_artifact_share, router


class ArtifactShareTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.addCleanup(self.conn.close)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.artifacts = self.root / "1" / "artifacts"
        self.artifacts.mkdir(parents=True)
        (self.artifacts / "报告.md").write_text(
            "# 产物标题\n\n完整分析正文。", encoding="utf-8"
        )
        for patcher in [
            patch("app.share_routes.get_conn", return_value=self.conn),
            patch("app.config.ARTIFACTS_ROOT", self.root),
            patch.dict(
                "os.environ", {"MYFUND_PUBLIC_BASE_URL": "https://myfund.work/"}
            ),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = FastAPI()
        self.app.include_router(router)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def share(self, path="报告.md"):
        return ensure_artifact_share(1, 10, 20, path)

    def test_anonymous_markdown_page_and_idempotency(self):
        url = self.share()
        self.assertRegex(url, r"^https://myfund.work/share/artifact/[A-Za-z0-9_-]{32}$")
        self.assertEqual(url, self.share("./报告.md"))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("<h1>产物标题</h1>", response.text)
        self.assertIn("<!DOCTYPE html>", response.text)
        self.assertIn('name="viewport"', response.text)
        self.assertNotIn("<script", response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM artifact_share").fetchone()[0], 1
        )

    def test_invalid_missing_and_revoked(self):
        self.assertEqual(self.client.get("/share/artifact/missing").status_code, 404)
        url = self.share()
        token = url.rsplit("/", 1)[-1]
        close = f"/api/shares/artifact/{token}/close"
        self.assertIn(self.client.post(close).status_code, (401, 403))
        self.app.dependency_overrides[get_current_user] = lambda: {"id": 2}
        self.assertEqual(self.client.post(close).status_code, 404)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        self.assertEqual(self.client.post(close).status_code, 200)
        self.assertEqual(self.client.post(close).status_code, 200)
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get(url).status_code, 410)
        with self.assertRaisesRegex(ValueError, "已撤销"):
            self.share()
        self.assertEqual(self.client.get(url).status_code, 410)

    def test_deleted_file_is_404(self):
        url = self.share()
        (self.artifacts / "报告.md").unlink()
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_html_unchanged_and_other_files_plain_text(self):
        for filename, content, media in [
            (
                "report.html",
                "<!doctype html><html><body><h1>产物标题</h1></body></html>",
                "text/html",
            ),
            ("report.txt", "产物标题\n<p>普通文本</p>", "text/plain"),
        ]:
            with self.subTest(filename=filename):
                (self.artifacts / filename).write_text(content, encoding="utf-8")
                response = self.client.get(self.share(filename))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, content.encode())
                self.assertIn(media, response.headers["content-type"])

    def test_traversal_and_symlink_escape_rejected(self):
        outside = self.root / "private.txt"
        outside.write_text("private")
        (self.artifacts / "escape.txt").symlink_to(outside)
        for path in ["../../private.txt", "escape.txt"]:
            with self.subTest(path=path), self.assertRaises(HTTPException):
                self.share(path)

    def test_replaced_symlink_not_read_publicly(self):
        url = self.share()
        file = self.artifacts / "报告.md"
        file.unlink()
        outside = self.root / "private.txt"
        outside.write_text("private")
        file.symlink_to(outside)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_anonymous_charts_and_hashed_script_policy(self):
        payload = '{"type":"bar","title":"对比","unit":"元","categories":["甲","乙"],"series":[{"name":"金额","data":[1,2]}],"source":"公开材料"}'
        for filename, text in (
            ("chart.md", "# 结论\n\n正文。\n```chart\n" + payload + "\n```"),
            (
                "chart.html",
                "<html><body><h1>结论</h1>"
                + render_chart_block(payload)
                + '<script>alert("untrusted")</script></body></html>',
            ),
        ):
            with self.subTest(filename=filename):
                (self.artifacts / filename).write_text(text, encoding="utf-8")
                response = self.client.get(self.share(filename))
                self.assertEqual(response.status_code, 200)
                self.assertIn('class="mf-chart"', response.text)
                self.assertIn('data-chart="{&quot;type&quot;', response.text)
                self.assertIn('id="mf-echarts-runtime"', response.text)
                self.assertIn('id="mf-chart-renderer"', response.text)
                self.assertIn("<noscript>", response.text)
                self.assertNotIn("<script src=", response.text)
                csp = response.headers["content-security-policy"]
                self.assertIn("sandbox allow-scripts;", csp)
                self.assertNotIn("allow-same-origin", csp)
                script_policy = csp.split("script-src ")[1].split(";")[0]
                self.assertNotIn("unsafe-inline", script_policy)
                scripts = re.findall(
                    r'<script id="mf-[^"]+">(.*?)</script>', response.text, re.DOTALL
                )
                self.assertEqual(len(scripts), 2)
                for script in scripts:
                    digest = base64.b64encode(
                        hashlib.sha256(script.encode()).digest()
                    ).decode()
                    self.assertIn("'sha256-" + digest + "'", script_policy)
                bad_hash = base64.b64encode(
                    hashlib.sha256(b'alert("untrusted")').digest()
                ).decode()
                self.assertNotIn(bad_hash, csp)

    def test_chart_static_routes_are_public_and_exact(self):
        for url, file in (
            (
                "/share/static/vendor/echarts.min.js",
                STATIC_ROOT / "vendor" / "echarts.min.js",
            ),
            ("/share/static/artifact-charts.js", STATIC_ROOT / "artifact-charts.js"),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, file.read_bytes())
                self.assertIn("javascript", response.headers["content-type"])
        self.assertEqual(
            self.client.get("/share/static/%2e%2e/app/config.py").status_code, 404
        )

    def test_invalid_chart_has_code_no_scripts(self):
        (self.artifacts / "报告.md").write_text(
            '# 正文\n\n```chart\n{"title":"<script>"}\n```'
        )
        response = self.client.get(self.share())
        self.assertIn("<pre><code>", response.text)
        self.assertIn("&lt;script&gt;", response.text)
        self.assertNotIn("<script", response.text)
        self.assertNotIn("allow-scripts", response.headers["content-security-policy"])

    def test_missing_runtime_keeps_shared_body_readable(self):
        payload = '{"type":"pie","series":[{"name":"构成","data":[1,2]}]}'
        (self.artifacts / "报告.md").write_text(
            "# 正文\n\n内容可读。\n```chart\n" + payload + "\n```"
        )
        with patch("app.artifact_charts.chart_scripts", side_effect=OSError):
            response = self.client.get(self.share())
        self.assertEqual(response.status_code, 200)
        self.assertIn("内容可读", response.text)
        self.assertIn("图表暂未显示", response.text)
        self.assertIn("script-src 'none'", response.headers["content-security-policy"])

    def test_invalid_chart_in_html_also_degrades_to_escaped_code(self):
        text = "<html><body><h1>正文</h1>\n```chart\n<script>bad</script>\n```\n</body></html>"
        (self.artifacts / "invalid.html").write_text(text)
        response = self.client.get(self.share("invalid.html"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "<pre><code>&lt;script&gt;bad&lt;/script&gt;</code></pre>", response.text
        )
        self.assertNotIn("<script", response.text)
        self.assertNotIn("allow-scripts", response.headers["content-security-policy"])

    @unittest.skipUnless(
        os.getenv("MYFUND_CHART_BROWSER_SMOKE") == "1",
        "set MYFUND_CHART_BROWSER_SMOKE=1 with host Playwright/Chromium installed",
    )
    def test_browser_renders_all_types_under_share_csp(self):
        blocks = []
        for kind in ("line", "bar", "pie", "candlestick"):
            value = {
                "type": kind,
                "title": "价格对比",
                "unit": "元",
                "categories": ["甲", "乙"],
                "series": [
                    {
                        "name": "价格",
                        "data": [[1, 2, 0, 3], [2, 3, 1, 4]]
                        if kind == "candlestick"
                        else [1, 2],
                    }
                ],
                "source": "公开材料",
                "note": "两个读数",
            }
            blocks.append(
                "```chart\n" + json.dumps(value, ensure_ascii=False) + "\n```"
            )
        document = render_html_report(
            "# 图表正文\n\n解释文字。\n\n" + "\n\n".join(blocks)
        )
        document = document.replace(
            "</body>", "<script>window.untrustedExecuted = true</script></body>"
        )
        (self.artifacts / "browser.html").write_text(document)
        response = self.client.get(self.share("browser.html"))
        self.assertEqual(response.status_code, 200)
        probe = STATIC_ROOT.parent / "tests" / "chart_browser_smoke.py"
        result = subprocess.run(
            ["python3", str(probe)],
            input=json.dumps(
                {"body": response.text, "headers": dict(response.headers)}
            ),
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
