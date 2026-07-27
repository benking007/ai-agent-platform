"""ASPD routes — 静态能力清单（capabilities manifest）。

`/api/v1/aspd/sources` 返回 ASPD 全部端点的元数据：URL / 上游 source /
是否需要 key / 节流 / 对应 skill / 与 Tushare 的差异。

设计目的：让任意 agent（含未来三方接入）**一次拉**就能知道 ASPD 有什么、
该用哪个 skill、上游会不会被风控。和 `/aspd/health`（观察态）互补：
  - sources = 声明事实（静态、不变）
  - health  = 观察状态（动态、最近一次调用结果）
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


# 端点能力清单。新增端点时**同时**改这里，让外部 agent 自动看到。
# fields:
#   endpoint         — 完整路径
#   source           — 上游 source（与 aspd_health 的 source 名一致，便于交叉查 health）
#   protocol         — http / tcp7709（影响风控策略）
#   auth             — none / api_key（目前 ASPD 9 端点全 none）
#   rate_limit       — 节流约束（agim 节流插件可参考）
#   skill            — 对应的 fin-data-aspd-* skill 名（agent 优先按 skill 调用）
#   purpose          — 一句话功能
#   tushare_gap      — 为什么 Tushare 覆盖不了（解释 ASPD 存在的理由）
#   notes            — 已知坑 / 注意事项
_CAPABILITIES: list[dict] = [
    {
        "endpoint": "/api/v1/aspd/research/reports",
        "source": "eastmoney.reportapi",
        "protocol": "http",
        "auth": "none",
        "rate_limit": "≥1s/请求（aspd_em_client 节流）",
        "skill": "fin-data-aspd-research",
        "purpose": "A 股个股研报列表（券商+评级+EPS+infoCode）",
        "tushare_gap": "Tushare 无个股研报列表接口（report_rc 是宽表，不带 infoCode）",
        "notes": "字段重复 p/pageNum/pageNumber 是历史 API 要求",
    },
    {
        "endpoint": "/api/v1/aspd/research/pdf",
        "source": "eastmoney.pdf",
        "protocol": "http",
        "auth": "none",
        "rate_limit": "≥1s/请求",
        "skill": "fin-data-aspd-research-pdf",
        "purpose": "研报 PDF 全文下载，命中缓存秒回",
        "tushare_gap": "Tushare 不直供 PDF",
        "notes": "本地 LRU 缓存，cap 默认 5 GB（ASPD_PDF_CACHE_MAX_MB 可调）",
    },
    {
        "endpoint": "/api/v1/aspd/news/global",
        "source": "eastmoney.news",
        "protocol": "http",
        "auth": "none",
        "rate_limit": "≥1s/请求",
        "skill": "fin-data-aspd-news-global",
        "purpose": "东财 7×24 全球财经资讯",
        "tushare_gap": "替代已下线的财联社快讯 cls.cn（V3.2 起 cls.cn 全面 404）",
        "notes": "summary 截断到 200 字符；page_size 上限 200",
    },
    {
        "endpoint": "/api/v1/aspd/moneyflow/minute",
        "source": "eastmoney.push2",
        "protocol": "http",
        "auth": "none",
        "rate_limit": "≥1s/请求",
        "skill": "fin-data-aspd-moneyflow",
        "purpose": "盘中分钟级资金流（主力/大单/超大单净流入）",
        "tushare_gap": "Tushare moneyflow 只有日级粗粒度",
        "notes": "大陆住宅 IP 偶发 503，上游问题不是 bug",
    },
    {
        "endpoint": "/api/v1/aspd/moneyflow/daily120",
        "source": "eastmoney.push2his",
        "protocol": "http",
        "auth": "none",
        "rate_limit": "≥1s/请求",
        "skill": "fin-data-aspd-moneyflow",
        "purpose": "日级资金流，最近 120 个交易日",
        "tushare_gap": "Tushare moneyflow 字段稀（无大单/超大单分档）",
        "notes": "同 minute，503 不重试",
    },
    {
        "endpoint": "/api/v1/aspd/announcements",
        "source": "cninfo.hisAnnouncement",
        "protocol": "http",
        "auth": "none",
        "rate_limit": "无显式节流",
        "skill": "fin-data-aspd-announcements",
        "purpose": "巨潮个股公告列表",
        "tushare_gap": "Tushare anns_d 按日期批量，本接口按个股；按真实 orgId 覆盖 601xxx",
        "notes": "首次调拉 6200 只 orgId 映射表，后续 O(1) 模块级缓存",
    },
    {
        "endpoint": "/api/v1/aspd/eps-forecast",
        "source": "ths.10jqka.worth",
        "protocol": "http",
        "auth": "none",
        "rate_limit": "无显式节流",
        "skill": "fin-data-aspd-eps-forecast",
        "purpose": "同花顺机构一致预期 EPS（未来 1-3 年）",
        "tushare_gap": "Tushare 无同花顺一致预期接口",
        "notes": "GBK HTML 解析；count=0 不算错（新股/偏门股没机构覆盖）",
    },
    {
        "endpoint": "/api/v1/aspd/f10",
        "source": "mootdx.tcp7709",
        "protocol": "tcp7709",
        "auth": "none",
        "rate_limit": "进程内单 client 串行（pytdx 线程不安全）",
        "skill": "fin-data-aspd-f10",
        "purpose": "通达信 F10 9 大类公司资料文本",
        "tushare_gap": "Tushare 无 F10 文本面接口",
        "notes": "默认每类 truncate 4000；股东研究单类 16-20 KB",
    },
    {
        "endpoint": "/api/v1/aspd/quote/realtime",
        "source": "mootdx.tcp7709 / tencent.qt.gtimg.quote5",
        "protocol": "tcp7709 + http fallback",
        "auth": "none",
        "rate_limit": "进程内单 client 串行",
        "skill": "fin-data-aspd-quote-realtime",
        "purpose": "A 股五档实时盘口（一次 1-50 只）",
        "tushare_gap": "fin-data-realtime-quotes（腾讯 HTTP）只 1 档",
        "notes": "mootdx 空/异常时 fallback 到腾讯原始五档字段；盘后返回收盘快照",
    },
    {
        "endpoint": "/api/v1/aspd/transaction/recent",
        "source": "mootdx.tcp7709",
        "protocol": "tcp7709",
        "auth": "none",
        "rate_limit": "进程内单 client 串行",
        "skill": None,  # 暂未独立 skill；fin-data-aspd-index 中提及
        "purpose": "通达信最近 N 笔逐笔成交（盘中实时）",
        "tushare_gap": "Tushare 历史 mins 接口需 HTTP 权限",
        "notes": "盘后空数组合法（mootdx/通达信本身只在盘中提供逐笔）",
    },
    {
        "endpoint": "/api/v1/aspd/health",
        "source": "fin-data.aspd",
        "protocol": "http",
        "auth": "none",
        "rate_limit": "无（进程内快照）",
        "skill": None,
        "purpose": "ASPD 各上游最近一次调用状态（observed）",
        "tushare_gap": "—",
        "notes": "被动观察，不主动探活；和 sources 互补",
    },
    {
        "endpoint": "/api/v1/aspd/sources",
        "source": "fin-data.aspd",
        "protocol": "http",
        "auth": "none",
        "rate_limit": "无（静态清单）",
        "skill": None,
        "purpose": "ASPD 静态能力清单（本接口自身）",
        "tushare_gap": "—",
        "notes": "用于 agent 自我发现 ASPD 能力",
    },
]


@router.get("/sources")
def aspd_sources():
    """ASPD 全部端点的静态能力清单。

    每条含：endpoint / source / protocol / auth / rate_limit / skill /
    purpose / tushare_gap / notes。可作为任意 agent **自我发现** ASPD 能力的
    入口——不用 grep skill 目录，不用读 OpenAPI 全文。

    与 `/api/v1/aspd/health` 的关系：
      - sources = 声明事实（静态，不变）
      - health  = 观察状态（动态，最近一次调用结果）
      - 两者用同一套 `source` 命名，可交叉查询：知道 endpoint → 看 source →
        到 health 看实时状态。
    """
    return {
        "service": "fin-data.aspd",
        "purpose": "A 股直连数据源（非 Tushare），覆盖 Tushare 没有的能力",
        "endpoint_count": len(_CAPABILITIES),
        "endpoints": _CAPABILITIES,
        "see_also": {
            "health": "/api/v1/aspd/health",
            "index_skill": "fin-data-aspd-index",
        },
    }
