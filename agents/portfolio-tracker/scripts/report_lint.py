"""report_lint — 报告语言质量扫描

防 LLM 偶尔违反"不要露接口名 / 不要写'数据不可用'占位"。

用法：
  from scripts.report_lint import lint_report
  issues = lint_report(brief_text)
  if issues:
      # 邮件 / 钉钉 header 加 "⚠️ N 个语言违规" warning

被各 cron 报告脚本在 LLM 输出后调用一次。
"""
from __future__ import annotations
import re

# ── 黑名单：接口 / 字段路径 / 数据源代号 ──
_BLACKLIST_TECH = [
    # 大类数据源代号
    r"\btushare\b",
    r"\bmoneyflow_[a-z_]+",
    r"\bcapital_flow\.[a-z_]+",
    r"\bdossier\.[a-z_]+",
    r"\baspd\b",
    r"\bpush2\b",
    r"\bpush2his\b",
    r"\bdaily120\b",
    r"\bem_status\b",
    r"\b_em_status\b",
    r"\b_source_used\b",
    r"\bifind\b",
    r"\bpingzhongdata\b",
    r"\bpingzhong\b",
    r"\bem_pingzhong\b",
    r"\bmootdx\b",
    # 常见字段路径
    r"\btop5_main_inflow\b",
    r"\btop5_concept_inflow\b",
    r"\bconsensus_inflow_industries\b",
    r"\bconsensus_inflow_concepts\b",
    r"\bmkt_dc\b",
    r"\bmoneyflow_ind_dc\b",
    r"\bmoneyflow_ind_ths\b",
    r"\bmoneyflow_hsgt\b",
    r"\bnet_today\b",
    r"\bnet_amount_yi\b",
    r"\bcumulative_net_yi\b",
    r"\btrigger_status\b",
    r"\bquote_5d\b",
    r"\brealtime_snapshot\b",
    r"\bhsgt\b",
    r"\bmoneyflow_dc\b",
    r"\bmoneyflow_ths\b",
    r"\bmoneyflow_cnt_ths\b",
]

# ── 黑名单：占位词 ──
_BLACKLIST_PLACEHOLDER = [
    r"数据不可用",
    r"数据待补",
    r"数据待补充",
    r"暂无数据",
    r"待补充",
    r"\bN/?A\b",
    r"\bempty\b",
    r"\bnull\b",
    r"\bundefined\b",
    r"待补\b",
    r"未公布",  # OK 如果是经济数据日历，但通常报告不该出现
    r"未查询到",
    r"\bUnknown\b",
]

_TECH_RE = re.compile("|".join(_BLACKLIST_TECH), re.IGNORECASE)
_PH_RE = re.compile("|".join(_BLACKLIST_PLACEHOLDER), re.IGNORECASE)


_APPENDIX_HEADERS = (
    "## 数据采集元信息",
    "## 附录·数据采集",
    "## 附录",
)


def _strip_appendix_and_code(text: str) -> str:
    """正文 lint 不扫附录段 + 代码块（这两处允许出现技术性元信息）。"""
    lines = text.splitlines()
    out = []
    in_code = False
    in_appendix = False
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_code = not in_code
            out.append(line)
            continue
        if not in_code and any(stripped.startswith(h) for h in _APPENDIX_HEADERS):
            in_appendix = True
        if in_code or in_appendix:
            out.append("")  # 保持行号
        else:
            out.append(line)
    return "\n".join(out)


def lint_report(text: str) -> dict:
    """扫描报告正文，返回违规列表。

    Returns:
        {
            "tech_hits": [{"keyword": str, "line": int, "context": str}],
            "placeholder_hits": [...],
            "total": int,
        }
    """
    text = _strip_appendix_and_code(text)
    tech_hits = []
    ph_hits = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for m in _TECH_RE.finditer(line):
            tech_hits.append({
                "keyword": m.group(0),
                "line": lineno,
                "context": line.strip()[:120],
            })
        for m in _PH_RE.finditer(line):
            ph_hits.append({
                "keyword": m.group(0),
                "line": lineno,
                "context": line.strip()[:120],
            })

    return {
        "tech_hits": tech_hits,
        "placeholder_hits": ph_hits,
        "total": len(tech_hits) + len(ph_hits),
    }


def format_warning(issues: dict, max_show: int = 5) -> str | None:
    """把 lint 结果格式化为人类可读的 warning。空时返回 None。"""
    if issues["total"] == 0:
        return None
    parts = [f"⚠️ 报告语言 lint 命中 {issues['total']} 项"]
    if issues["tech_hits"]:
        parts.append(f"接口/字段名 {len(issues['tech_hits'])} 处:")
        for h in issues["tech_hits"][:max_show]:
            parts.append(f"  L{h['line']}: {h['keyword']} → {h['context']}")
    if issues["placeholder_hits"]:
        parts.append(f"占位词 {len(issues['placeholder_hits'])} 处:")
        for h in issues["placeholder_hits"][:max_show]:
            parts.append(f"  L{h['line']}: {h['keyword']} → {h['context']}")
    return "\n".join(parts)


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: report_lint.py <report.md>")
        sys.exit(0)
    with open(sys.argv[1], encoding="utf-8") as f:
        txt = f.read()
    issues = lint_report(txt)
    warn = format_warning(issues)
    print(warn or "✅ 通过 lint，无违规")
