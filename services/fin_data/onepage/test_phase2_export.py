"""OnePage 2.0 二期导出按钮 / 打印样式 / 离线 HTML 内联 phase2。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

import onepage.interpret as interpret_module
import onepage.routes as routes_module


def test_template_and_css_have_export_and_print_hooks() -> None:
    onepage_dir = Path(__file__).parent
    template = (onepage_dir / "template.html").read_text(encoding="utf-8")
    css = (onepage_dir / "static" / "onepage.css").read_text(encoding="utf-8")
    javascript = (onepage_dir / "static" / "onepage_phase2.js").read_text(encoding="utf-8")

    assert 'id="export-html"' in template
    assert 'id="export-image"' in template
    assert 'id="export-pdf"' in template
    assert "onepage_phase2.js" in template
    assert "@media print" in css
    assert "window.print" in javascript
    assert "html2canvas" in javascript
    assert "function exportImage" in javascript or "exportImage" in javascript


def test_download_inlines_phase2_script(monkeypatch) -> None:
    aggregate = {
        "code": "600519",
        "as_of": "2026-08-18",
        "name": "测试股票",
        "snapshot": {},
        "score": {"total": 50.0, "rating": "中性"},
        "errors": {},
    }

    async def fake_onepage(code: str, refresh: bool = False, background_tasks=None):
        return aggregate

    async def fake_interpret(code: str, data: dict, **kwargs):
        return {
            "conclusion": "数据不足或 AI 服务暂不可用",
            "bull": [],
            "bear": [],
            "catalysts": [],
            "risks": [],
            "dispute": "",
            "is_fallback": True,
            "source": "rule-fallback",
            "score": 50.0,
            "rating": "中性",
        }

    async def fake_vendor():
        return "window.echarts = window.echarts || {};"

    monkeypatch.setattr(routes_module, "onepage", fake_onepage)
    monkeypatch.setattr(interpret_module, "interpret_for_aggregate", fake_interpret)
    monkeypatch.setattr(routes_module, "_load_echarts_vendor", fake_vendor)

    response = asyncio.run(routes_module.onepage_download(code="600519"))
    body = response.body.decode("utf-8")
    assert response.status_code == 200
    assert "exportImage" in body or "导出图片" in body
    assert "onepage:rendered" in body
    assert '<script src="/onepage/static/onepage_phase2.js"></script>' not in body


def test_page_shell_still_serves_template() -> None:
    app = FastAPI()
    app.include_router(routes_module.page_router)
    client = TestClient(app)
    response = client.get("/onepage", params={"code": "600519"})
    assert response.status_code == 200
    assert "export-image" in response.text
    assert "score-history-section" in response.text
    assert 'id="score-history-details"' in response.text
    assert "open" not in response.text.split('id="score-history-details"', 1)[1].split(">", 1)[0]
    assert "查看明细" in response.text
    assert "peer-modal" in response.text
