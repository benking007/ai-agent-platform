"""Bounded chart contracts and fail-open rendering for persisted reports."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import math
import re
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

MAX_CHART_CHARS = 65_536
MAX_POINTS = 120
MAX_SERIES = 6
STATIC_ROOT = Path(__file__).resolve().parents[1] / "static"
CHART_TYPES = frozenset({"line", "bar", "pie", "candlestick"})
CHART_OUTPUT_INSTRUCTIONS = """图表输出规范：
仅在材料有可靠读数、且图表有助于说明趋势、对比或构成时使用。数据不足或不确定就不出图。
数值必须来自材料，不得猜测、补齐或编造；source 写可读的公开材料出处，不写内部路径或接口名。
单篇建议 0–3 张，不得用图表替代结论文字。编辑成稿时保留图表读数及出处。
正文图表使用独立的 chart 代码块，内容为 JSON；不得自行输出脚本、图表 HTML 或外部资源。
HTML 成稿也允许这种独立成行的图表块，放在正文标签之间；其余正文仍须遵循 HTML 格式。
type 仅限 line、bar、pie、candlestick；title ≤60 字，note 可选且 ≤200 字。
series 为 1–6 条，name ≤30 字。line/bar/candlestick 必须有 1–120 项字符串 categories，
每条 series.data 长度须与 categories 一致。line/bar 的 data 为有限数值数组。
pie 仅用第 1 条 series，data 为非负数值数组且至少一项为正；categories 为类目名，可省略并按序号展示。
candlestick 的 series[0].data 为 [[open,close,low,high], ...]，最低价不得高于开收盘，最高价不得低于开收盘；
额外 series 为同长度数值数组，显示为叠加折线。unit 写材料的计量单位；source 写材料出处。
格式示例（仅展示格式，实际数值必须替换成材料读数）：
```chart
{"type":"line","title":"收盘价变化","unit":"元","categories":["2026-08-20","2026-08-21"],"series":[{"name":"收盘价","data":[1275.16,1285.13]}],"source":"材料中的收盘价记录","note":"同一口径的两个交易日"}
```
"""
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\r\n]*)$")
CHART_CSS = """
.mf-chart{width:100%;min-width:0;margin:1em 0;break-inside:avoid}
.mf-chart-canvas{width:100%;height:360px}
.mf-chart-caption{font-size:.85em;color:inherit;overflow-wrap:anywhere}
.mf-chart-fallback{font-size:.9em}
""".strip()


def validate_material_values(chart: dict[str, Any]) -> bool:
    """Future provenance hook; basic validation does not compare source materials."""
    return True


def _finite_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def parse_chart(
    payload: str,
    *,
    material_validator: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any] | None:
    """Return fresh normalized JSON data, or None for any invalid/failed check.

    Optional display metadata defaults to empty strings; unknown keys are dropped.
    Pie uses the first series. All supplied series are checked before truncation.
    The provenance hook may reject a chart; hook failures also degrade safely.
    """
    try:
        if not isinstance(payload, str) or len(payload) > MAX_CHART_CHARS:
            return None
        raw = json.loads(payload)
        if not isinstance(raw, dict) or raw.get("type") not in CHART_TYPES:
            return None
        kind = raw["type"]
        result: dict[str, Any] = {"type": kind}
        for key, limit in (
            ("title", 60),
            ("unit", MAX_CHART_CHARS),
            ("source", MAX_CHART_CHARS),
            ("note", 200),
        ):
            value = raw.get(key, "")
            if not isinstance(value, str) or len(value) > limit:
                return None
            if key != "note" or key in raw:
                result[key] = value
        series = raw.get("series")
        if not isinstance(series, list) or not 1 <= len(series) <= MAX_SERIES:
            return None
        categories = raw.get("categories")
        if ("categories" in raw or kind != "pie") and (
            not isinstance(categories, list)
            or not 1 <= len(categories) <= MAX_POINTS
            or any(not isinstance(item, str) for item in categories)
        ):
            return None
        normalized = []
        for index, item in enumerate(series):
            if not isinstance(item, dict):
                return None
            name, data = item.get("name"), item.get("data")
            if not isinstance(name, str) or len(name) > 30:
                return None
            if not isinstance(data, list) or not 1 <= len(data) <= MAX_POINTS:
                return None
            if categories is not None and len(data) != len(categories):
                return None
            if kind == "candlestick" and index == 0:
                for point in data:
                    if (
                        not isinstance(point, list)
                        or len(point) != 4
                        or not all(_finite_number(value) for value in point)
                    ):
                        return None
                    opening, closing, low, high = point
                    if (
                        not low
                        <= min(opening, closing)
                        <= max(opening, closing)
                        <= high
                    ):
                        return None
            elif not all(_finite_number(value) for value in data):
                return None
            if kind == "pie" and (any(value < 0 for value in data) or not any(data)):
                return None
            normalized.append({"name": name, "data": data})
        result["categories"] = (
            categories
            if categories is not None
            else [str(index + 1) for index in range(len(normalized[0]["data"]))]
        )
        result["series"] = normalized[:1] if kind == "pie" else normalized
        if not (material_validator or validate_material_values)(result):
            return None
        # JSON escapes can decode to lone surrogates. Reject them here so a
        # later HTMLResponse / artifact UTF-8 encode cannot fail on chart data.
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if len(encoded) > MAX_CHART_CHARS:
            return None
        encoded.encode("utf-8")
        return result
    except Exception:  # noqa: BLE001 - chart failures must never block persistence
        # Bad JSON, extreme numbers/nesting and future material lookups cannot
        # prevent a report from being persisted or shared.
        return None


def render_chart_block(payload: str, *, closed: bool = True) -> str:
    """Render one fence body, retaining the existing escaped code fallback."""
    fallback = f"<pre><code>{html.escape(payload)}</code></pre>"
    try:
        chart = parse_chart(payload) if closed else None
        if chart is None:
            return fallback
        encoded = html.escape(
            json.dumps(
                chart, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ),
            quote=True,
        )
        title = html.escape(chart["title"] or "数据图表")
        caption = html.escape(
            " · ".join(filter(None, [chart["source"], chart.get("note")]))
        )
        return (
            f'<div class="mf-chart" data-chart="{encoded}">'
            f'<p class="mf-chart-fallback">{title}：图表暂未显示，请参阅正文。</p>'
            f'<p class="mf-chart-caption">{caption}</p>'
            "<noscript>启用 JavaScript 后可查看图表，正文仍可阅读。</noscript></div>"
        )
    except Exception:  # noqa: BLE001 - preserve escaped code on renderer failures
        return fallback


def fenced_blocks(markdown: str) -> Iterator[tuple[int, int, str, str, bool]]:
    """Yield offset spans for top-level fences, including an unclosed last fence."""
    lines = markdown.splitlines(keepends=True)
    offset = 0
    start = None
    fence = language = ""
    content: list[str] = []
    for line in lines:
        bare = line.rstrip("\r\n")
        if start is None:
            match = FENCE_RE.fullmatch(bare)
            if match:
                start = offset
                fence, language = match.groups()
                language = language.strip()
                content = []
        elif re.fullmatch(
            r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", bare
        ):
            yield (
                start,
                offset + len(line),
                language,
                "".join(content).removesuffix("\n").removesuffix("\r"),
                True,
            )
            start = None
        else:
            content.append(line)
        offset += len(line)
    if start is not None:
        yield start, offset, language, "".join(content).rstrip("\r\n"), False


def markdown_charts_to_html(markdown: str) -> str:
    """Replace chart fences in mixed HTML/Markdown; leave other text untouched.

    The normal Markdown converter uses render_chart_block directly so generated
    containers never pass through its HTML-escaping paragraph renderer.
    """
    output = []
    previous = 0
    for start, end, language, payload, closed in fenced_blocks(markdown):
        if language == "chart":
            output.extend(
                (
                    markdown[previous:start],
                    render_chart_block(payload, closed=closed),
                    "\n",
                )
            )
            previous = end
    output.append(markdown[previous:])
    return "".join(output)


def without_fenced_code(markdown: str) -> str:
    """Avoid treating HTML-looking strings inside JSON/code as an HTML report."""
    output = []
    previous = 0
    for start, end, _language, _payload, _closed in fenced_blocks(markdown):
        output.append(markdown[previous:start])
        previous = end
    output.append(markdown[previous:])
    return "".join(output)


@lru_cache(maxsize=1)
def chart_scripts() -> tuple[str, str]:
    """Trusted local assets, inlined once per document for fully offline viewing."""
    return (
        (STATIC_ROOT / "vendor" / "echarts.min.js").read_text(encoding="utf-8"),
        (STATIC_ROOT / "artifact-charts.js").read_text(encoding="utf-8"),
    )


def chart_script_csp() -> str:
    """Permit only the two exact vendored scripts, keeping the opaque sandbox."""
    try:
        hashes = [
            "'sha256-"
            + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
            + "'"
            for script in chart_scripts()
        ]
        return "script-src " + " ".join(hashes) + ";"
    except Exception:  # noqa: BLE001 - fail closed if trusted assets are unavailable
        return "script-src 'none';"


def inject_chart_assets(document: str) -> str:
    """Chart-free pages are byte-identical; missing assets leave readable fallback."""
    if 'class="mf-chart"' not in document:
        return document
    try:
        runtime, renderer = chart_scripts()
        bundle = (
            f"<style>{CHART_CSS}</style>"
            f'<script id="mf-echarts-runtime">{runtime}</script>'
            f'<script id="mf-chart-renderer">{renderer}</script>'
        )
        if bundle in document:
            return document
        closing = list(re.finditer(r"</body\s*>", document, re.IGNORECASE))
        pos = closing[-1].start() if closing else len(document)
        return document[:pos] + bundle + document[pos:]
    except Exception:  # noqa: BLE001 - missing assets must leave prose readable
        return document
