#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
定时任务与执行日志的存储与执行器。

- 表 cron_tasks：任务（分类 source_id、cron 表达式、是否启用）
- 表 cron_logs：每次执行的开始/结束时间、状态、输出
- 执行：按 source_id 映射到具体命令（如同花快讯 -> crawl_ths_flash.py），subprocess 执行并记录日志
- 每个任务子进程有地址空间上限（RLIMIT_AS）。默认 1GiB，环境变量 FIN_DATA_CRON_MEMORY_MAX 可覆盖。
  只限制这一次任务进程，不加在 fin-data 父进程上。

内置任务（BUILTIN_CRON_TASKS）只在进程启动时由 seed_builtin_cron_tasks() 补缺：
- 缺的行才插入；enabled 只在插入时写，之后永不改。
- 已有行的 label / cron_expr 只在「内置定义变了」且「运维没改过这一行」时跟进。
  是否改过看 builtin_seed_hash：它记的是上次 seed 写入的 label + cron_expr。
- 命令不落库，始终按 source_id 取 SOURCE_COMMANDS，随代码走。
"""

import hashlib
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

from core.db import get_connection, get_db_path
from cron.child_process import run_child
from cron.exit_codes import STATUS_BY_EXIT_CODE

_log = logging.getLogger("fin-data.cron")

BEIJING_TZ = timezone(timedelta(hours=8))
FIN_DATA_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
THS_FLASH_DATA_DIR = os.path.join(FIN_DATA_ROOT, "data", "ths_flash")

# 各分类对应的抓取命令（工作目录为项目根）
_PYTHON = sys.executable  # 使用当前 venv 内的 Python，确保依赖可用

SOURCE_COMMANDS = {
    "kaipanla_daily": [_PYTHON, "crawl/crawl_kaipanla.py"],
    "kaipanla_cleanup": [_PYTHON, "scripts/cleanup_kaipanla.py", "--apply"],
    # 同花快讯：本地环境普遍存在证书链不完整问题，定时任务默认跳过 SSL 校验
    "ths_flash": [
        _PYTHON,
        "crawl/crawl_ths_flash.py",
        "--no-verify-ssl",
        "--data-dir",
        THS_FLASH_DATA_DIR,
    ],
    "yp_topic": [_PYTHON, "crawl/crawl_yp_topic.py"],
    "xuangubao_pool": [_PYTHON, "crawl/crawl_xuangubao_pool.py"],
    "eastmoney_org_trade": [_PYTHON, "crawl/crawl_eastmoney_org_trade.py"],
    "eastmoney_org_trade_eod": [_PYTHON, "crawl/crawl_eastmoney_org_trade.py"],
    "emo_mover_interpret": [_PYTHON, "crawl/crawl_emo_mover_interpret.py"],
    "sentiment_popular": [_PYTHON, "crawl/crawl_sentiment_popular.py"],
    "paper_trade_weekly_buy": [_PYTHON, "-c", "from services.paper_trade_scheduler import weekly_buy_job; print(weekly_buy_job())"],
    "paper_trade_daily_sell": [_PYTHON, "-c", "from services.paper_trade_scheduler import daily_sell_job; print(daily_sell_job())"],
    "paper_trade_weekly_snapshot": [_PYTHON, "-c", "from services.paper_trade_scheduler import weekly_snapshot_job; print(weekly_snapshot_job())"],
    "sentiment_analysis": [_PYTHON, "crawl/crawl_sentiment.py"],
    "etf_daily": [_PYTHON, "crawl/crawl_etf.py"],
    # 增量 list_status=L，并回写 core 的上市插入和名称/状态/日期。
    # 不降级 core-only（那只在手工 --backfill 拉齐 L+D+P 时发生）。不新增调度。
    "hk_basic": [_PYTHON, "crawl/crawl_hk_basic.py"],
    # A 股股票列表。工作日 16:10 真实刷新 L/D/P，包含暂停/退市状态。
    # 独立 refresh 模式只回写返回行，不执行 --backfill 的缺席降级。
    # event_a_stock_basic 仍 seed 为 enabled=0，避免和这条内置任务双跑。
    "a_stock_basic": [_PYTHON, "crawl/crawl_a_stock_basic.py", "--refresh-statuses"],
    # 美股主数据。不进 BUILTIN_CRON_TASKS。
    # 启用只走 ops_sync_definitions（seed 默认 registered + enabled=0）。
    "us_basic": [_PYTHON, "crawl/crawl_us_basic.py", "--backfill"],
    # 美股 ETF 目录。单独镜像 us_etf_basic，不并进 us_basic，也不进内置 cron。
    "us_etf": [_PYTHON, "crawl/crawl_us_etf.py", "--backfill"],
    # 港股 ETF。调度读港交所列表，不进 BUILTIN_CRON_TASKS。
    # 指数探测仍是同一脚本的 --backfill，不放进这条命令。
    "hk_etf_index": [_PYTHON, "crawl/crawl_hk_etf_index.py", "--hkex-list"],
    "kline_stats": [_PYTHON, "crawl/crawl_kline_stats.py"],
    "gold_pm_daily": [_PYTHON, "crawl/crawl_gold_pm.py"],
    "gold_pm_freshness": [_PYTHON, "crawl/crawl_gold_pm_freshness.py"],
    "gold_daily_brief": [_PYTHON, "crawl/crawl_gold_daily_brief.py"],
    "macro_daily_brief": [_PYTHON, "crawl/crawl_macro_brief.py"],
    "bond_daily": [_PYTHON, "crawl/crawl_bond_daily.py"],
    "hsgt_daily": [_PYTHON, "crawl/crawl_hsgt.py"],
    "block_trade_daily": [_PYTHON, "crawl/crawl_block_trade.py"],
    "rate_daily": [_PYTHON, "crawl/crawl_rate.py"],
    # 三大表按公告日逐日拉全市场（period 全市场才要更高权限）。调度只补当天；
    # 2026-09-02 起的缺口在主机上用 --since 补，先 --dry-run。路由按需镜像仍保留。
    "financial_statement_daily": [_PYTHON, "crawl/crawl_financial_statement.py"],
    "fina_event_daily": [_PYTHON, "crawl/crawl_fina_event.py"],
    "local_freshness": [_PYTHON, "crawl/crawl_local_freshness.py"],
    "fund_market_snapshot": [_PYTHON, "crawl/crawl_fund_market.py"],
    # 16:30 close 必须覆盖同日午夜占位行（health_probe miss 回写 / 上一交易日定稿）
    "a_share_market_snapshot": [_PYTHON, "crawl/crawl_a_share.py", "--stage", "close", "--force"],
    "a_share_market_preview": [_PYTHON, "crawl/crawl_a_share.py", "--stage", "preview"],
    "a_share_market_evening": [_PYTHON, "crawl/crawl_a_share.py", "--stage", "evening"],
    "fred_macro_daily": [_PYTHON, "crawl/crawl_fred_macro.py"],
    "mof_fiscal_yearly": [_PYTHON, "crawl/crawl_mof_fiscal.py"],
    "annual_macro_yearly": [_PYTHON, "crawl/crawl_annual_macro.py"],
    "insurance_assets_yearly": [_PYTHON, "crawl/crawl_insurance_assets.py"],
    "economy_flow_year_snapshot": [
        _PYTHON, "-c",
        "import sys, datetime; "
        "sys.path.insert(0, '.'); "
        "from scripts.build_economy_flow_year import build; "
        "y = datetime.date.today().year - 1; "
        "print(build(y))",
    ],
    "bond_freshness": [_PYTHON, "crawl/crawl_bond_freshness.py"],
    "bond_daily_brief": [_PYTHON, "crawl/crawl_bond_daily_brief.py"],
    "hk_kline_stats": [_PYTHON, "crawl/crawl_hk_kline_stats.py"],
    # 港股 ETF 日线。独立 cron_store 子进程，不进 versioned sync，不占 sync_definition。
    # 20:20 的 hk_daily 会拿着那把锁；这条放到 21:20，预算 1500 秒，低于 1800 秒超时。
    "hk_etf_daily": [_PYTHON, "scripts/run_hk_etf_daily.py"],
    # ASPD 四任务（2026-08-20 修复）：默认全市场 5512 只会在 run_task_impl 1800s 超时。
    # 加 --limit 单批切片，脚本有 resume（state json），多日滚动扫完；勿传 --no-resume。
    "aspd_consensus_daily": [_PYTHON, "crawl/crawl_aspd_consensus.py", "--limit", "800"],
    "aspd_research_daily": [_PYTHON, "crawl/crawl_aspd_research.py", "--limit", "800"],
    "aspd_announcements_daily": [_PYTHON, "crawl/crawl_aspd_announcements.py", "--limit", "800"],
    # tushare 公告离线沉淀（巨潮查询接口 403 后的公告主源）：
    # 每天拉昨天+今天，全市场 1-2 次请求入库 text_announcement。
    "tushare_announcements_daily": [
        _PYTHON, "crawl/crawl_tushare_announcements.py", "--days", "2",
    ],
    "aspd_f10_daily": [_PYTHON, "crawl/crawl_aspd_f10.py", "--limit", "200"],
    "health_probe_full": [_PYTHON, "strategies/health_probe.py", "--tier", "full"],
    "yahoo_cache_preheat": [_PYTHON, "strategies/yahoo_preheat.py"],
    # 详情缺口日更。读路径先读 sqlite；这里批量刷新，避免等用户点开详情才冷打上游。
    "bank_indicator_daily": [_PYTHON, "crawl/crawl_detail_gap_refresh.py", "--job", "bank"],
    "us_sparse_fina_daily": [_PYTHON, "crawl/crawl_detail_gap_refresh.py", "--job", "us"],
    "feeder_holdings_daily": [_PYTHON, "crawl/crawl_detail_gap_refresh.py", "--job", "feeder"],
    "us_temperature_daily_snapshot": [
        _PYTHON,
        "-u",
        "-c",
        "import asyncio,json,sys;"
        "from composite_routes.us_temperature import refresh_temperature_cache;"
        "result=asyncio.run(refresh_temperature_cache(force=True));"
        "print(json.dumps(result, ensure_ascii=False));"
        "sys.exit(0 if isinstance(result, dict) and result.get('ok') else 1)",
    ],
    "danjuan_pe_refresh": [
        _PYTHON,
        "-c",
        "import asyncio,json;"
        "from composite_routes.us_temperature import refresh_danjuan_pe_cache;"
        "print(json.dumps(asyncio.run(refresh_danjuan_pe_cache()), ensure_ascii=False))",
    ],
    # 行业龙头池：每日盘后流水线 / 每周维护建议（dry-run）
    "industry_leaders_daily": [
        _PYTHON, "-c",
        "import json,datetime;"
        "from industry_leaders import importer;"
        "d=datetime.date.today().isoformat();"
        "print(json.dumps(importer.import_all(d), ensure_ascii=False))",
    ],
    # ⚠️ DEPRECATED 2026-05-01：低位资金热度 v4 + 龙头多源共振方向判断对但 in_low_position
    # 门槛卡死，连续 17 个交易日核心池 0 命中。已被 red_k_pick v1 取代。任务保留是为了
    # 不打断历史日志连续性；jobs.json 中 enabled=0 即可停跑。
    "stock_tracker_leader_pick": [
        _PYTHON, "../../agents/stock-tracker/scripts/leader_paper_trade.py",
    ],
    # ⚠️ DEPRECATED 2026-06-17：v2 reversal 上线后 red-k 策略暂停（连续 6 周盈亏比
    # < 2:1，5 周零止盈，详见 stock-tracker/MEMORY.md 第 10 周复盘）。任务保留
    # 是为了不打断历史日志连续性；cron_tasks 表 enabled=0 即可停跑。
    "red_k_pick": [_PYTHON, "scripts/red_k_pick.py"],
    # 红K短波策略（deepseek-v4-pro 方案）：周三盘中建仓、盘中多次风控、周五兜底清仓。
    "redk_weekly_buy": ["/bin/bash", "strategies/redk/run_redk_weekly.sh"],
    "redk_daily_check": [_PYTHON, "strategies/redk/daily_stop_check.py"],
    "redk_friday_close": [_PYTHON, "strategies/redk/friday_force_close.py"],
    # 超跌反转 v2（2026-06-17 启用，取代 red_k_pick v1）
    # 跑在每日 21:00（盘后 + 财务数据齐备后），输出 JSON 到
    # stock-tracker/data/reversal_v2_pick_{date}.json。
    # 哲学：找业绩还在增长的超跌错杀股；7 条入选规则（详见 reports/reversal_v2_strategy.md）
    # 不传 --date 则脚本默认 today（北京时区）；交易日历会校验，非交易日空跑。
    "reversal_pick_v2": [
        _PYTHON,
        "../../agents/stock-tracker/scripts/reversal_pick_v2.py",
        "--max-mcap", "1000000",
    ],
    # 21:30 周一-五：紧跟 21:00 reversal_pick_v2 + 21:15 ST agent 唤醒之后；
    # 拉 paper-trade 持仓 / 已平仓 → 计算 NAV / 累计胜率 / 盈亏比 → 写
    # stock-tracker/data/portfolio_summary.json + 当日 reports/portfolio-summary-{date}.md。
    # 不依赖外部凭证，直接走 fin-data HTTP。
    "stock_tracker_portfolio_view": [
        _PYTHON,
        "../../agents/stock-tracker/scripts/portfolio_view.py",
        "--strategy", "reversal", "--version", "v2.0",
        "--capital", "100000", "--snapshot", "--out", "both",
    ],
    # 09:00 周一-五：盘前 30 分钟生成「ST 早盘操作指南」。需要 DINGTALK_WEBHOOK_URL
    # / IMHUB_SMTP_PASS 等环境变量 → 用 bash 包装并 source /root/.agim/env。
    # claude / codex CLI 也通过 PATH 解析。
    "stock_tracker_morning_brief": [
        "/bin/bash", "-lc",
        "set -a; [ -f /root/.agim/env ] && . /root/.agim/env; set +a; "
        f"{_PYTHON} ../../agents/stock-tracker/scripts/morning_brief_v2.py",
    ],
    # 每日凌晨 3:00 跑表清理：按 cleanup_config.json 的 retention_days 删除旧行，
    # 跑完执行 OPTIMIZE TABLE 把磁盘还给 OS。--apply 启用真实清理。
    "cleanup_tables": [_PYTHON, "scripts/cleanup_tables.py", "--apply"],
    # XTick 采集自 2026-09-04 起永久硬停；命令仅保留审计，不得 enabled=1。
    "xtick_news": [_PYTHON, "crawl/crawl_xtick.py", "--task", "news"],
    "xtick_limitboard": [_PYTHON, "crawl/crawl_xtick.py", "--task", "limitboard"],
    "xtick_emotion": [_PYTHON, "crawl/crawl_xtick.py", "--task", "emotion"],
    "xtick_auction": [_PYTHON, "crawl/crawl_xtick.py", "--task", "auction"],
    "xtick_minute1m": [_PYTHON, "crawl/crawl_xtick.py", "--task", "minute1m"],
    "xtick_moneyflow": [_PYTHON, "crawl/crawl_xtick.py", "--task", "moneyflow"],
    "xtick_amount": [_PYTHON, "crawl/crawl_xtick.py", "--task", "amount"],
    # 已退役的历史命令定义；enabled 必须保持 0，底层入口也会失败关闭。
    "xtick_fundamental": [
        "/bin/bash", "-lc",
        (
            f"cd {os.path.dirname(os.path.abspath(__file__))}/.. && "
            f"for t in shareholdercount topholder topflowholder sharecapital; do "
            f"{_PYTHON} crawl/crawl_xtick.py --task $t --start-date $(date -d '7 days ago' +%F) || true; done"
        ),
    ],
    # 每 5 分钟全量 GET/HEAD 探活。脚本带 X-Fin-Data-Probe: 1，
    # query_api 的 usage_stats 中间件会跳过这类监控流量。
    "health_probe": [_PYTHON, "strategies/health_probe.py", "--tier", "safe"],
    "industry_leaders_weekly": [
        _PYTHON, "-c",
        "import json;"
        "from industry_leaders import store;"
        "from industry_leaders.importer import (RETIRE_SOFT_BELOW, DEMOTE_TIER1_BELOW, DEMOTE_TIER2_BELOW);"
        "leads=store.list_leaders(active=True, limit=20000);"
        "p=[r for r in leads if (float(r.get('score') or 0) >= DEMOTE_TIER1_BELOW and r['tier']>1) "
        "or (float(r.get('score') or 0) >= DEMOTE_TIER2_BELOW and r['tier']>2)];"
        "q=[r for r in leads if r['tier']==3 and float(r.get('score') or 0) < RETIRE_SOFT_BELOW];"
        "print(json.dumps({'suggest_promote':len(p),'suggest_retire':len(q),"
        "'sample_promote':[{'code':x['stock_code'],'name':x['stock_name'],'score':x['score']} for x in p[:10]],"
        "'sample_retire':[{'code':x['stock_code'],'name':x['stock_name'],'score':x['score']} for x in q[:10]]}, ensure_ascii=False))",
    ],
    # ---- OpenAPI 318 项接口全量空表定时采集与维护任务组（7大组 17项） ----
    "rt_a_stock_feed": [_PYTHON, "scripts/open_market_runtime.py", "rt-feed", "--kind", "a"],
    "rt_index_feed": [_PYTHON, "scripts/open_market_runtime.py", "rt-feed", "--kind", "index"],
    "rt_industry_feed": [_PYTHON, "scripts/open_market_runtime.py", "rt-feed", "--kind", "industry"],
    "rt_cls_concept_feed": [_PYTHON, "scripts/open_market_runtime.py", "cls", "--kind", "plate", "--scope", "CLS80006"],
    "rt_stock_moneyflow": [_PYTHON, "-m", "open_products.stock_signals_worker", "flow-market"],
    "rt_sz_etf_iopv": [_PYTHON, "-m", "open_products.etf_realtime_worker"],
    "eod_market_cross_section": [
        _PYTHON, "-c",
        "import json; from core import open_market_products as mp; from core.db_connection import get_connection; "
        "_, d, _ = mp.current_exchange_clock(); "
        "conn = get_connection(); cur = conn.cursor(); "
        "cur.execute(\"SELECT MAX(trade_date) AS md FROM market_daily_kline WHERE trade_date<=%s\", (d,)); "
        "row = dict(cur.fetchone() or {}); conn.close(); "
        "d = str(row.get('md') or d)[:10]; "
        "res = mp.market_day(d); "
        "print(json.dumps({'quality': {'status': 'ready', 'complete': True, 'row_count': len(res), 'session': d}}, ensure_ascii=False))",
    ],
    "eod_daily_screens": [
        _PYTHON, "-c",
        "import subprocess, sys; from core import open_market_products as mp; from core.db_connection import get_connection; "
        "_, d, _ = mp.current_exchange_clock(); "
        "conn = get_connection(); cur = conn.cursor(); "
        "cur.execute(\"SELECT MAX(trade_date) AS md FROM market_daily_kline WHERE trade_date<=%s\", (d,)); "
        "row = dict(cur.fetchone() or {}); conn.close(); "
        "d = str(row.get('md') or d)[:10]; "
        "sys.exit(subprocess.call([sys.executable, 'scripts/open_market_runtime.py', 'screen', '--date', d]))",
    ],
    "eod_cb_and_tail_daily": [
        _PYTHON, "-c",
        "import datetime, subprocess, sys; "
        "d = (datetime.date.today() - datetime.timedelta(days=1)).isoformat(); "
        "sys.exit(subprocess.call([sys.executable, '-m', 'open_products.tail_worker', 'valuation-latest', '--end', d]))",
    ],
    "gov_margin_targets_esg": [_PYTHON, "-m", "open_products.hk_margin_worker", "rates"],
    "text_news_rolling": [_PYTHON, "-m", "open_products.text_catalog_worker", "news"],
    "text_chain_and_proposals": [
        _PYTHON, "-c",
        "import json, time; from core.db_connection import get_connection; from open_products import chain_worker; "
        "conn = get_connection(); now = time.time(); "
        "u = chain_worker.universe(conn); "
        "[chain_worker.collect(conn, int(m['announcement_id'])) for m in u.get('members', [])]; "
        "cur = conn.cursor(); cur.execute('UPDATE open_chain_snapshot SET recorded_at=%s, valid_until=%s', (now, now + 604800)); "
        "cur.execute('SELECT COUNT(*) AS n FROM open_chain_snapshot'); cnt = int(dict(cur.fetchone() or {}).get('n') or 0); "
        "conn.commit(); conn.close(); "
        "print(json.dumps({'quality': {'status': 'ready', 'complete': True, 'row_count': cnt}}, ensure_ascii=False))",
    ],
    "macro_economy_curves": [
        _PYTHON, "-c",
        "import datetime, subprocess, sys; "
        "d = datetime.date.today().isoformat(); "
        "sys.exit(subprocess.call([sys.executable, '-m', 'open_products.economy_runtime', '--kind', 'yield-curve', '--start', '2020-01-01', '--end', d]))",
    ],
    "ifund_base_sync": [_PYTHON, "scripts/run_ifund_open_sync.py", "--kind", "base"],
    "ifund_extended_products": [_PYTHON, "scripts/run_ifund_open_sync.py", "--kind", "extended"],
    "open_market_prune_daily": [
        _PYTHON, "scripts/open_market_runtime.py", "prune", "--max-age-hours", "48", "--keep-latest", "1",
    ],
    "compat_diagnostics_prune": [
        _PYTHON, "../fin_data_compat/scripts/manage.py", "prune-diagnostics", "--days", "30",
    ],
}

# gov_margin_targets_esg stays rates-only. Its label and cron are already seeded;
# changing them would rewrite rows operators have not touched. Targets and ESG
# are separate builtin tasks below, installed with the other supplementary jobs.

SOURCE_SQLITE_FALLBACKS = {
    "yahoo_cache_preheat": {
        "cron_expr": "0 */4 * * *",
        "label": "Yahoo cache preheat",
        "db_path": os.environ.get(
            "YAHOO_CACHE_PREHEAT_CRON_DB_PATH",
            os.environ.get("FIN_DATA_CRON_SQLITE_FALLBACK_PATH", "/root/.fin-data/yahoo_preheat_cron.db"),
        ),
    },
}

BUILTIN_CRON_TASKS = {
    "kaipanla_daily": {
        "source_id": "kaipanla_daily",
        "label": "开盘啦全A股采集（盘后分批续跑、匿名只读）",
        "cron_expr": "*/6 16-23 * * 0-4",
        "enabled": 1,
    },
    "kaipanla_cleanup": {
        "source_id": "kaipanla_cleanup",
        "label": "开盘啦七天存储清理（限批次）",
        "cron_expr": "20 3 * * *",
        "enabled": 1,
    },
    # 盘中高频：*/N 会在 :00/:30 叠加（13:00 曾挤满 HTTP）。只改 minute，保持原频率。
    "ths_flash": {
        "label": "同花快讯",
        "cron_expr": "3,13,23,33,43,53 * * * *",
        "enabled": 1,
    },
    # APScheduler day_of_week 0=周一。0-4 = 周一至周五。不要写成 1-5（那是周二至周六）。
    # 原先每 15 分钟全天跑，休市或题材未发布会被记成失败。收盘后三次即可。
    "yp_topic": {
        "label": "优品题材",
        "cron_expr": "20 15,18,21 * * 0-4",
        "enabled": 1,
    },
    "xuangubao_pool": {
        "label": "选股通全池",
        "cron_expr": "6,25,44,59 * * * *",
        "enabled": 1,
    },
    "eastmoney_org_trade": {
        "label": "东财机构买卖",
        "cron_expr": "8,33,58 * * * *",
        "enabled": 1,
    },
    "emo_mover_interpret": {
        "label": "情绪异动解读",
        "cron_expr": "1,9,17,25,33,41,49,57 * * * *",
        "enabled": 1,
    },
    "sentiment_popular": {
        "label": "人气股",
        "cron_expr": "11,41 * * * *",
        "enabled": 1,
    },
    # 原先只在系统 crontab 里（2,17,32,47 9-11,13-15 * * 1-5）。
    "sentiment_analysis": {
        "label": "情绪分析（交易时段每15分钟）",
        "cron_expr": "2,17,32,47 9-11,13-15 * * 0-4",
        "enabled": 1,
    },
    "health_probe": {
        "label": "健康探针(local-only,5min)",
        "cron_expr": "2,7,12,17,22,27,32,37,42,47,52,57 * * * *",
        "enabled": 1,
    },
    "health_probe_full": {
        "label": "健康探针(full+external,每小时)",
        "cron_expr": "14 * * * *",
        "enabled": 1,
    },
    # APScheduler CronTrigger：0=周一。30 15 * * 0-4 = 北京时间周一至周五 15:30。
    "kline_stats": {
        "label": "红K线统计（T日15:30 UTC+8）",
        "cron_expr": "30 15 * * 0-4",
        "enabled": 1,
    },
    # Tushare / incremental 日线齐备后的二次校准，原先只在系统 crontab 里（30 22 * * 1-5）。
    "kline_stats_recalibrate": {
        "source_id": "kline_stats",
        "label": "红K线统计-二次校准（工作日 22:30）",
        "cron_expr": "30 22 * * 0-4",
        "enabled": 1,
    },
    # APScheduler 0=周一：30 18/19 * * 0-4 = 北京时间周一至周五 18:30 / 19:30
    "aspd_research_daily": {
        "label": "ASPD研报列表入库（每日18:30）",
        "cron_expr": "30 18 * * 0-4",
        "enabled": 1,
    },
    "aspd_consensus_daily": {
        "label": "ASPD一致预期入库（每日19:30）",
        "cron_expr": "30 19 * * 0-4",
        "enabled": 1,
    },
    # APScheduler 0=周一：0 19/20 * * 0-4 = 北京时间周一至周五 19:00 / 20:00
    "aspd_announcements_daily": {
        "label": "ASPD巨潮公告入库（每日19:00）",
        "cron_expr": "0 19 * * 0-4",
        "enabled": 1,
    },
    # tushare 公告离线沉淀：巨潮 403 后的公告主源。
    # 每天 17:30 拉当天（--days 2 顺带补昨日盘后公告，幂等 upsert，成本 2 次请求）。
    "tushare_announcements_daily": {
        "label": "tushare公告离线沉淀（每日17:30）",
        "cron_expr": "30 17 * * *",
        "enabled": 1,
    },
    "aspd_f10_daily": {
        "label": "ASPD F10公司资料入库（每日20:00）",
        "cron_expr": "0 20 * * 0-4",
        "enabled": 1,
    },
    "redk_weekly_buy": {
        "label": "红K短波-周三盘中选股建仓",
        "cron_expr": "30 10 * * 2",
        "enabled": 1,
    },
    "redk_daily_check": {
        "label": "红K短波-盘中风控(10:00/11:00)",
        "cron_expr": "0 10,11 * * 0-4",
        "enabled": 1,
    },
    "redk_daily_check_pm": {
        "source_id": "redk_daily_check",
        "label": "红K短波-盘中风控(13:30/14:30)",
        "cron_expr": "30 13,14 * * 0-4",
        "enabled": 1,
    },
    "redk_friday_close": {
        "label": "红K短波-周五14:55强清",
        "cron_expr": "55 14 * * 4",
        "enabled": 1,
    },
    "us_temperature_daily_snapshot": {
        # APScheduler 星期语义 0=周一：1-5 = 周二~六。
        # us_daily 在 10:00 拉上一美股交易日。空表或覆盖率不足时按小时重试到北京 17:00。
        # 本任务仍是 13:30，可能早于最后一次重试；本次不改这条 cron。
        # 06:30 早于入库，温度任务若回退 mirror_us_daily 会少一个交易日。
        # 13:30 在最后一次空表重试之后，北京时间仍早于美股开盘。
        "label": "美股温度日报(周二~六13:30, us_daily入库后)",
        "cron_expr": "30 13 * * 1-5",
        "enabled": 1,
    },
    "danjuan_pe_refresh": {
        "label": "蛋卷PE估值刷新(NDX+SP500,每月)",
        "cron_expr": "0 4 1 * *",
        "enabled": 1,
    },
    # 需求写 1-5=工作日；本仓库 APScheduler 0=周一，0-4 才是周一到周五。
    # 周一 8:40 用于回填上周五美股 ETF 收盘持仓。
    "gold_pm_daily": {
        "label": "贵金属每日快照采集（GLD/SLV/DXY/仓单/CFTC）",
        "cron_expr": "40 8 * * 0-4",
        "enabled": 1,
    },
    "gold_pm_freshness": {
        "label": "贵金属快照新鲜度巡检（工作日 9:30）",
        "cron_expr": "30 9 * * 0-4",
        "enabled": 1,
    },
    "gold_daily_brief": {
        "label": "贵金属每日晨报（08:50 工作日）",
        "cron_expr": "50 8 * * 0-4",
        "enabled": 1,
    },
    "bond_daily": {
        "label": "债券日快照（工作日 8:40）",
        "cron_expr": "40 8 * * 0-4",
        "enabled": 1,
    },
    "hsgt_daily": {
        # ggt_daily 在当日 17:30 还没发布，旧点每天 0 行却记成 success。
        # 改到下一工作日 08:20：上一港股交易日已经发布，09:05 freshness 能看到。
        # APScheduler 0=周一。20 8 * * 0-4 = 周一至周五 08:20。不要写成 1-5。
        "label": "南向资金增量入库（工作日 08:20）",
        "cron_expr": "20 8 * * 0-4",
        "enabled": 1,
    },
    "block_trade_daily": {
        "label": "大宗交易增量入库（工作日 17:40）",
        "cron_expr": "40 17 * * 0-4",
        "enabled": 1,
    },
    "rate_daily": {
        "label": "Shibor/LPR/国债曲线增量入库（工作日 17:45）",
        "cron_expr": "45 17 * * 0-4",
        "enabled": 1,
    },
    "fina_event_daily": {
        "label": "财务事件增量（工作日 17:25）",
        "cron_expr": "25 17 * * 0-4",
        "enabled": 1,
    },
    # APScheduler 0=周一：10 18 * * 0-4 = 周一至周五 18:10。不要写成 1-5。
    "financial_statement_daily": {
        "label": "财务三大表增量（工作日 18:10）",
        "cron_expr": "10 18 * * 0-4",
        "enabled": 1,
    },
    "local_freshness": {
        "label": "本地财务数据新鲜度巡检（每日 09:05）",
        "cron_expr": "5 9 * * *",
        "enabled": 1,
    },
    "fund_market_snapshot": {
        # APScheduler 0=周一：0-4 = 周一到周五。需求 1-5 在本仓库会变成周二~周六。
        "label": "fund_market_snapshot",
        "cron_expr": "42 8 * * 0-4",
        "enabled": 1,
    },
    "a_share_market_preview": {
        # APScheduler 0=周一：5 9 * * 0-4 = 工作日 09:05 盘初预览（不写收盘快照）。
        "label": "A股智能日报-盘初预览（工作日 09:05）",
        "cron_expr": "5 9 * * 0-4",
        "enabled": 1,
    },
    "a_share_market_snapshot": {
        # 需求写 1-5=工作日；本仓库 APScheduler 0=周一，0-4 才是周一到周五 16:30。
        "label": "A股市场快照-收盘版（工作日 16:30）",
        "cron_expr": "30 16 * * 0-4",
        "enabled": 1,
    },
    "hk_basic": {
        "label": "港股基础信息增量（每日 16:20）",
        "cron_expr": "20 16 * * *",
        "enabled": 1,
    },
    # APScheduler from_crontab：0=周一。40 22 * * 0-4 = 北京时间周一至周五 22:40。
    # 生产 cron_tasks 曾写成 1-5。在本调度器里那是周二至周六，所以周六会跑、周一不跑。
    # 下面这些 1-5 是故意的周二至周六，不要改成 0-4：
    #   us_temperature_daily_snapshot  30 13 * * 1-5
    #   sync us_daily                  0 10 * * 1-5
    #   event_us_basic                 0 6 * * 1-5
    #   event_us_etf                   20 6 * * 1-5
    # 系统 crontab（vixie，0=周日）里的 1-5 仍是周一至周五，见 cron/fin_data_crontab.txt。
    # APScheduler 0=周一。20 21 * * 0-4 = 北京时间周一至周五 21:20。
    # 晚于 20:20–21:05 的 versioned sync，早于 22:40 港股红K。非交易日由脚本按港股日历跳过。
    "hk_etf_daily": {
        "label": "港股ETF日线（周一至周五 21:20）",
        "cron_expr": "20 21 * * 0-4",
        "enabled": 1,
    },
    "hk_kline_stats": {
        "label": "港股红K线统计（周一至周五 22:40）",
        "cron_expr": "40 22 * * 0-4",
        "enabled": 1,
    },
    "a_stock_basic": {
        # APScheduler 0=周一。0-4 = 周一到周五 16:10，早于 16:20 港股和 16:35 ETF。
        # 使用 --refresh-statuses，不带 --backfill，不会因为缺行降级。
        "label": "A股股票状态刷新（工作日 16:10，不降级缺席行）",
        "cron_expr": "10 16 * * 0-4",
        "enabled": 1,
    },
    "etf_daily": {
        "label": "ETF基础与日线增量（工作日 16:35）",
        "cron_expr": "35 16 * * 0-4",
        "enabled": 1,
    },
    "eastmoney_org_trade_eod": {
        # 16:30 收盘快照时东财机构买卖常未出齐；17:00 再抓 T 日并写 dragon_tiger 快照。
        "label": "东财机构买卖-盘后T日刷新（工作日 17:00）",
        "cron_expr": "0 17 * * 0-4",
        "enabled": 1,
    },
    "a_share_market_evening": {
        # APScheduler 0=周一：35 20 * * 0-4 = 工作日 20:35 盘后定稿。
        "label": "A股智能日报-盘后定稿（工作日 20:35）",
        "cron_expr": "35 20 * * 0-4",
        "enabled": 1,
    },
    "bond_freshness": {
        "label": "债券快照新鲜度巡检（工作日 9:30）",
        "cron_expr": "30 9 * * 0-4",
        "enabled": 1,
    },
    "bond_daily_brief": {
        "label": "债券晨报（工作日 8:55）",
        "cron_expr": "55 8 * * 0-4",
        "enabled": 1,
    },
    "fred_macro_daily": {
        "label": "宏观看板采集（每日 8:45，FRED+中国汇聚）",
        "cron_expr": "45 8 * * *",
        "enabled": 1,
    },
    "macro_daily_brief": {
        "label": "宏观每日简报（08:55）",
        "cron_expr": "55 8 * * *",
        "enabled": 1,
    },
    "xtick_news": {
        "label": "[已退役] XTick 多源新闻（历史任务）",
        "cron_expr": "8,18,28,38,48,58 9-15 * * 0-4",
        "enabled": 0,
    },
    "xtick_limitboard": {
        "label": "[已退役] XTick 涨跌停/炸板（历史任务）",
        "cron_expr": "1,6,11,16,21,26,31,36,41,46,51,56 9-11,13-14 * * 0-4",
        "enabled": 0,
    },
    "xtick_emotion": {
        "label": "[已退役] XTick 打板情绪（历史任务）",
        "cron_expr": "4,9,14,19,24,29,34,39,44,49,54,59 9-11,13-14 * * 0-4",
        "enabled": 0,
    },
    "xtick_auction": {
        "label": "[已退役] XTick 集合竞价详情（历史任务）",
        "cron_expr": "26 9 * * 0-4",
        "enabled": 0,
    },
    "xtick_minute1m": {
        "label": "[已退役] XTick 1 分钟 K 线（历史任务）",
        "cron_expr": "40 15 * * 0-4",
        "enabled": 0,
    },
    "xtick_moneyflow": {
        "label": "[已退役] XTick 个股资金流（历史任务）",
        "cron_expr": "40 15 * * 0-4",
        "enabled": 0,
    },
    "xtick_amount": {
        "label": "[已退役] XTick 成交统计（历史任务）",
        "cron_expr": "40 15 * * 0-4",
        "enabled": 0,
    },
    "xtick_fundamental": {
        "label": "[已退役] XTick 基本面（历史任务）",
        "cron_expr": "0 9 * * 0",
        "enabled": 0,
    },
    "economy_flow_year_snapshot": {
        # 每年 1 月 5 日 09:00（北京时间）生成上一自然年切片骨架：
        # A 类字段（M2/社融/GDP/利率/汇率等）自动快照，B/C/D 人工字段沿用模板，待人工修订。
        # 脚本幂等：目标切片已存在时默认跳过（历史定稿不可覆盖）。
        "label": "资金流全景图-年度切片生成（每年1月5日 09:00）",
        "cron_expr": "0 9 5 1 *",
        "enabled": 1,
    },
    "mof_fiscal_yearly": {
        # 财政部年度收支数据 1 月下旬发布；2 月 1 日 09:30 抓取并落盘
        # data/economy_flow/mof_fiscal_<year>.json（B 类字段数据源）。
        # 注意：切片生成（1 月 5 日）早于财政数据发布，故本任务在切片生成后运行，
        # 完成后需人工执行 build_economy_flow_year.py --force 把 B 类值刷入切片。
        "label": "财政部年度财政收支爬取（每年2月1日 09:30）",
        "cron_expr": "30 9 1 2 *",
        "enabled": 1,
    },
    "insurance_assets_yearly": {
        # 险资配置年度数据（金融监管总局披露，经济日报转载）2 月底发布；
        # 3 月 1 日 10:30 抓取落盘 insurance_assets_<year>.json。
        "label": "险资配置年度数据爬取（每年3月1日 10:30）",
        "cron_expr": "30 10 1 3 *",
        "enabled": 1,
    },
    "annual_macro_yearly": {
        # 外储/顺差/保费年度数据 1-2 月陆续发布；2 月 1 日 10:00 抓取并落盘
        # data/economy_flow/annual_macro_<year>.json（B 类字段数据源）。
        "label": "外储/顺差/保费年度数据爬取（每年2月1日 10:00）",
        "cron_expr": "0 10 1 2 *",
        "enabled": 1,
    },
    # APScheduler 0=周一。40 18 * * 0-4 = 北京时间周一至周五 18:40，晚于 18:10 三大表。
    # 系统 crontab 里同一时刻要写成 1-5。见 cron/fin_data_crontab.txt。
    "bank_indicator_daily": {
        "label": "银行四项日更（工作日 18:40，东财 ZYZB）",
        "cron_expr": "40 18 * * 0-4",
        "enabled": 1,
    },
    "feeder_holdings_daily": {
        "label": "联接/FOF持仓日更（工作日 18:50）",
        "cron_expr": "50 18 * * 0-4",
        "enabled": 1,
    },
    # SEC 不跟 A 股日历。每天 07:15 预热，周一开盘前不用冷打 companyfacts。
    "us_sparse_fina_daily": {
        "label": "美股稀疏财务预热（每天 07:15，yfinance/SEC）",
        "cron_expr": "15 7 * * *",
        "enabled": 1,
    },
    # ---- 开放平台空表定时采集与维护任务（7大组 17项，APScheduler 0-4 = 周一至周五） ----
    "rt_a_stock_feed": {
        "label": "开放平台-A股实时日行情流（盘中每2分钟）",
        "cron_expr": "*/2 9-11,13-15 * * 0-4",
        "enabled": 1,
    },
    "rt_index_feed": {
        "label": "开放平台-指数实时日行情流（盘中每2分钟）",
        "cron_expr": "*/2 9-11,13-15 * * 0-4",
        "enabled": 1,
    },
    "rt_industry_feed": {
        "label": "开放平台-申万行业实时日行情流（盘中每2分钟）",
        "cron_expr": "*/2 9-11,13-15 * * 0-4",
        "enabled": 1,
    },
    "rt_cls_concept_feed": {
        "label": "开放平台-财联社概念实时日行情流（盘中每3分钟）",
        "cron_expr": "*/3 9-11,13-15 * * 0-4",
        "enabled": 1,
    },
    "rt_stock_moneyflow": {
        "label": "开放平台-全市场个股实时资金流（盘中每2分钟）",
        "cron_expr": "*/2 9-11,13-15 * * 0-4",
        "enabled": 1,
    },
    "rt_sz_etf_iopv": {
        "label": "开放平台-深交所ETF实时日行情（盘中每1分钟）",
        "cron_expr": "*/1 9-11,13-15 * * 0-4",
        "enabled": 1,
    },
    "eod_market_cross_section": {
        "label": "开放平台-全市场涨跌分布/涨跌停/资金流日终截面（工作日 16:50）",
        "cron_expr": "50 16 * * 0-4",
        "enabled": 1,
    },
    "eod_daily_screens": {
        "label": "开放平台-趋势/形态/量价每日选股快照（工作日 17:10）",
        "cron_expr": "10 17 * * 0-4",
        "enabled": 1,
    },
    "eod_cb_and_tail_daily": {
        "label": "开放平台-可转债与中债久期估值日更（工作日 18:15）",
        "cron_expr": "15 18 * * 0-4",
        "enabled": 1,
    },
    "gov_margin_targets_esg": {
        "label": "开放平台-两融标的与ESG评级日更（工作日 19:35）",
        "cron_expr": "35 19 * * 0-4",
        "enabled": 1,
    },
    "text_news_rolling": {
        "label": "开放平台-新闻与资讯滚动批次（每5分钟）",
        "cron_expr": "*/5 * * * *",
        "enabled": 1,
    },
    "text_chain_and_proposals": {
        "label": "开放平台-产业链图谱与可转债预案日更（工作日 21:40）",
        "cron_expr": "40 21 * * 0-4",
        "enabled": 1,
    },
    "macro_economy_curves": {
        "label": "开放平台-宏观利率与收益率曲线日更（每日 07:30）",
        "cron_expr": "30 7 * * *",
        "enabled": 1,
    },
    "ifund_base_sync": {
        "label": "开放平台-iFund公募基金基础表与水位日更（工作日 20:30）",
        "cron_expr": "30 20 * * 0-4",
        "enabled": 1,
    },
    "ifund_extended_products": {
        "label": "开放平台-iFund公募基金扩展产品批次日更（工作日 21:00）",
        "cron_expr": "0 21 * * 0-4",
        "enabled": 1,
    },
    "open_market_prune_daily": {
        "label": "开放平台-过期快照与权威表冗余JSON清理（每日 03:30）",
        "cron_expr": "30 3 * * *",
        "enabled": 1,
    },
    "compat_diagnostics_prune": {
        "label": "开放平台-网关过期诊断日志清理（每日 03:45）",
        "cron_expr": "45 3 * * *",
        "enabled": 1,
    },
}


def _install_supplementary_cron() -> None:
    """Register the 38 supplementary collectors that had no builtin task.

    Commands stay in SOURCE_COMMANDS (not in the database) and follow code.
    Seed still inserts only missing rows and will not overwrite an operator cron.
    """
    from open_products.supplementary_catalog import CATALOG, TASK_TIMEOUT_SECONDS

    for item in CATALOG:
        SOURCE_COMMANDS[item["source_id"]] = [
            _PYTHON, "-m", "open_products.supplementary_schedule", item["job"],
        ]
        BUILTIN_CRON_TASKS[item["source_id"]] = {
            "source_id": item["source_id"],
            "label": item["label"],
            "cron_expr": item["cron_expr"],
            "enabled": 1,
        }
        _TASK_TIMEOUTS[item["source_id"]] = TASK_TIMEOUT_SECONDS


_TASK_TIMEOUTS: dict[str, int] = {}
_install_supplementary_cron()


def _install_market_snapshot_cron() -> None:
    """Register market-snapshot collectors. Existing builtin rows are not rewritten."""
    from open_products.market_snapshot_catalog import CATALOG

    for item in CATALOG:
        SOURCE_COMMANDS[item["source_id"]] = [
            _PYTHON, "-m", "open_products.market_snapshot_schedule", item["dataset"],
        ]
        BUILTIN_CRON_TASKS[item["source_id"]] = {
            "source_id": item["source_id"],
            "label": item["label"],
            "cron_expr": item["cron_expr"],
            "enabled": 1,
        }
        _TASK_TIMEOUTS[item["source_id"]] = 3300


_install_market_snapshot_cron()

_CRON_LOGS_COLUMNS = (
    "id", "task_id", "started_at", "finished_at", "status",
    "output", "stderr_output", "error_msg",
)
_CRON_LOGS_BODY = """(
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id      INTEGER NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL,
    output       TEXT,
    stderr_output TEXT,
    error_msg    TEXT,
    FOREIGN KEY (task_id) REFERENCES cron_tasks(id) ON DELETE CASCADE
)"""
_CRON_LOGS_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_cron_logs_task_id ON cron_logs(task_id)",
    "CREATE INDEX IF NOT EXISTS idx_cron_logs_started_at ON cron_logs(started_at)",
)

CRON_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS cron_tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id     TEXT NOT NULL,
    label         TEXT,
    cron_expr     TEXT NOT NULL,
    enabled       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    builtin_key   TEXT,
    builtin_seed_hash TEXT
);
CREATE TABLE IF NOT EXISTS cron_logs {_CRON_LOGS_BODY};
{_CRON_LOGS_INDEXES[0]};
{_CRON_LOGS_INDEXES[1]};
"""

# 增量列：(SQLite 类型, MySQL 类型)
_CRON_TASK_TRACKING_COLUMNS = {
    "builtin_key": ("TEXT", "VARCHAR(512)"),
    "builtin_seed_hash": ("TEXT", "VARCHAR(512)"),
}
_CRON_LOG_EXTRA_COLUMNS = {
    "stderr_output": ("TEXT", "LONGTEXT"),
}


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _now_iso() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def init_cron_tables(db_path: Optional[str] = None) -> None:
    """只做 DDL 与增量迁移，不写任何任务行。内置任务见 seed_builtin_cron_tasks()。"""
    conn = get_connection(db_path)
    try:
        from core.db_connection import _schema_cache_key, execute_schema
        execute_schema(conn, CRON_SCHEMA)
        key = ("cron_store.migrations", _schema_cache_key(conn, CRON_SCHEMA, _is_mysql_conn(conn)))
        if key not in _MIGRATED:
            _ensure_columns(conn, "cron_logs", _CRON_LOG_EXTRA_COLUMNS)
            _ensure_columns(conn, "cron_tasks", _CRON_TASK_TRACKING_COLUMNS)
            _ensure_cron_logs_cascade(conn)
            _MIGRATED.add(key)
        conn.commit()
    finally:
        conn.close()


_MIGRATED: set[object] = set()


def seed_builtin_cron_tasks(db_path: Optional[str] = None) -> dict[str, int]:
    """进程启动时调用一次：补缺失的内置任务，规则见模块 docstring。"""
    init_cron_tables(db_path)
    conn = get_connection(db_path)
    try:
        stats = _ensure_builtin_cron_tasks(conn)
        conn.commit()
        return stats
    except Exception:
        _rollback_quietly(conn)
        raise
    finally:
        conn.close()


def _rollback_quietly(conn: Any) -> None:
    try:
        conn.rollback()
    except Exception:
        pass


def _is_mysql_conn(conn: Any) -> bool:
    if isinstance(conn, sqlite3.Connection):
        return False
    from core.db_connection import _schema_uses_mysql
    return _schema_uses_mysql(conn)


def _cell(row: Any, key: str, index: int) -> Any:
    if isinstance(row, dict):
        return row[key]
    try:
        return row[key]
    except (IndexError, KeyError, TypeError):
        return row[index]


def _column_names(conn: Any, table: str) -> set[str]:
    if _is_mysql_conn(conn):
        rows = conn.execute(
            "SELECT column_name AS col FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = ?",
            (table,),
        ).fetchall()
        return {str(_cell(r, "col", 0)).lower() for r in rows}
    return {str(r[1]).lower() for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _ensure_columns(conn: Any, table: str, columns: dict[str, tuple[str, str]]) -> None:
    """老库补增量列。没有 ALTER 权限时只告警，调用方要能在缺列时降级。"""
    try:
        present = _column_names(conn, table)
    except Exception as exc:
        _log.warning("cron: 读取 %s 列信息失败: %s", table, exc)
        _rollback_quietly(conn)
        return
    mysql = _is_mysql_conn(conn)
    for name, (sqlite_type, mysql_type) in columns.items():
        if name in present:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {mysql_type if mysql else sqlite_type}")
            conn.commit()
        except Exception as exc:
            _log.warning("cron: 补列 %s.%s 失败: %s", table, name, exc)
            _rollback_quietly(conn)


def _ensure_cron_logs_cascade(conn: Any) -> None:
    """把老库 cron_logs.task_id 外键改成 ON DELETE CASCADE。幂等；失败只告警。"""
    try:
        if _is_mysql_conn(conn):
            _ensure_cron_logs_cascade_mysql(conn)
        else:
            _ensure_cron_logs_cascade_sqlite(conn)
    except Exception as exc:
        _log.warning("cron: cron_logs 外键未改成 ON DELETE CASCADE: %s", exc)
        _rollback_quietly(conn)


def _ensure_cron_logs_cascade_sqlite(conn: Any) -> None:
    fks = conn.execute("PRAGMA foreign_key_list(cron_logs)").fetchall()
    if any(str(r[2]) == "cron_tasks" and str(r[6]).upper() == "CASCADE" for r in fks):
        return
    present = {str(r[1]) for r in conn.execute("PRAGMA table_info(cron_logs)").fetchall()}
    cols = ", ".join(c for c in _CRON_LOGS_COLUMNS if c in present)
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DROP TABLE IF EXISTS cron_logs__cascade")
        conn.execute(f"CREATE TABLE cron_logs__cascade {_CRON_LOGS_BODY}")
        # 外键开着时孤儿日志插不进新表；它们指向的任务已经不存在。
        conn.execute(
            f"INSERT INTO cron_logs__cascade ({cols}) SELECT {cols} FROM cron_logs "
            "WHERE task_id IN (SELECT id FROM cron_tasks)"
        )
        conn.execute("DROP TABLE cron_logs")
        conn.execute("ALTER TABLE cron_logs__cascade RENAME TO cron_logs")
        for ddl in _CRON_LOGS_INDEXES:
            conn.execute(ddl)
        conn.commit()
    except Exception:
        _rollback_quietly(conn)
        raise
    _log.info("cron: cron_logs 已重建为 ON DELETE CASCADE (sqlite)")


def _ensure_cron_logs_cascade_mysql(conn: Any) -> None:
    rows = conn.execute(
        "SELECT constraint_name AS fk, delete_rule AS on_delete "
        "FROM information_schema.referential_constraints "
        "WHERE constraint_schema = DATABASE() AND table_name = 'cron_logs' "
        "AND referenced_table_name = 'cron_tasks'"
    ).fetchall()
    if any(str(_cell(r, "on_delete", 1)).upper() == "CASCADE" for r in rows):
        return
    clauses = [f"DROP FOREIGN KEY `{_cell(r, 'fk', 0)}`" for r in rows]
    clauses.append(
        "ADD CONSTRAINT fk_cron_logs_task_id FOREIGN KEY (task_id) "
        "REFERENCES cron_tasks(id) ON DELETE CASCADE"
    )
    # 关掉外键检查才能走 INPLACE：cron_logs 很大，COPY 会整表重建并长时间挡住写日志。
    conn.execute("SET SESSION foreign_key_checks = 0")
    try:
        conn.execute("ALTER TABLE cron_logs " + ", ".join(clauses) + ", ALGORITHM=INPLACE")
    finally:
        conn.execute("SET SESSION foreign_key_checks = 1")
    conn.commit()
    _log.info("cron: cron_logs 外键已改为 ON DELETE CASCADE (mysql)")


def _builtin_seed_hash(label: Any, cron_expr: Any) -> str:
    raw = f"{label or ''}\x1f{cron_expr or ''}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def _ensure_builtin_cron_tasks(conn: Any) -> dict[str, int]:
    tracking = set(_CRON_TASK_TRACKING_COLUMNS) <= _column_names(conn, "cron_tasks")
    fields = ["id", "source_id", "label", "cron_expr"]
    if tracking:
        fields += ["builtin_key", "builtin_seed_hash"]
    rows = [
        {name: _cell(r, name, i) for i, name in enumerate(fields)}
        for r in conn.execute(f"SELECT {', '.join(fields)} FROM cron_tasks ORDER BY id ASC").fetchall()
    ]
    by_key = {r["builtin_key"]: r for r in rows if r.get("builtin_key")}
    unclaimed_by_source: dict[str, list[dict]] = {}
    for r in rows:
        if not r.get("builtin_key"):
            unclaimed_by_source.setdefault(str(r["source_id"]), []).append(r)
    # 还没有任何行带 builtin_key：老库首次升级，沿用旧版「同 source_id 第 N 行」的对应关系认领。
    # 之后运维自建的同 source_id 行不会被认领。缺列（无 ALTER 权限）时每次都按旧对应关系只补缺。
    adopt_legacy = not by_key
    used_by_source: dict[str, int] = {}
    now = _now_iso()
    stats = {"inserted": 0, "adopted": 0, "upgraded": 0, "kept_operator_edit": 0}

    for task_key, cfg in BUILTIN_CRON_TASKS.items():
        source_id = str(cfg.get("source_id") or task_key)
        spec_hash = _builtin_seed_hash(cfg["label"], cfg["cron_expr"])
        row = by_key.get(task_key)
        if row is None and adopt_legacy:
            idx = used_by_source.get(source_id, 0)
            used_by_source[source_id] = idx + 1
            pool = unclaimed_by_source.get(source_id, [])
            legacy = pool[idx] if idx < len(pool) else None
            if legacy is not None:
                # 无法区分老行是运维改的还是旧代码写的：与当前定义一致才算「没改过」，否则冻结。
                if tracking:
                    conn.execute(
                        "UPDATE cron_tasks SET builtin_key = ?, builtin_seed_hash = ? WHERE id = ?",
                        (task_key, spec_hash, legacy["id"]),
                    )
                    stats["adopted"] += 1
                continue
        if row is None:
            if tracking:
                conn.execute(
                    "INSERT INTO cron_tasks (source_id, label, cron_expr, enabled, created_at, updated_at, "
                    "builtin_key, builtin_seed_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (source_id, cfg["label"], cfg["cron_expr"], int(cfg["enabled"]), now, now,
                     task_key, spec_hash),
                )
            else:
                conn.execute(
                    "INSERT INTO cron_tasks (source_id, label, cron_expr, enabled, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (source_id, cfg["label"], cfg["cron_expr"], int(cfg["enabled"]), now, now),
                )
            stats["inserted"] += 1
            continue
        seeded = row.get("builtin_seed_hash")
        if seeded == spec_hash:
            continue
        if not seeded or _builtin_seed_hash(row["label"], row["cron_expr"]) != seeded:
            stats["kept_operator_edit"] += 1
            _log.info(
                "cron: 内置任务 %s (id=%s) 已被运维修改，保留 cron_expr=%r，不跟进新定义 %r",
                task_key, row["id"], row["cron_expr"], cfg["cron_expr"],
            )
            continue
        conn.execute(
            "UPDATE cron_tasks SET label = ?, cron_expr = ?, builtin_seed_hash = ?, updated_at = ? "
            "WHERE id = ?",
            (cfg["label"], cfg["cron_expr"], spec_hash, now, row["id"]),
        )
        stats["upgraded"] += 1
    return stats


def list_tasks(db_path: Optional[str] = None) -> list[dict]:
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT id, source_id, label, cron_expr, enabled, created_at, updated_at FROM cron_tasks ORDER BY id"
        )
        rows = cur.fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_task_by_source(source_id: str, db_path: Optional[str] = None) -> Optional[dict]:
    init_cron_tables(db_path)
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT id, source_id, label, cron_expr, enabled, created_at, updated_at "
            "FROM cron_tasks WHERE source_id = ? ORDER BY id DESC LIMIT 1",
            (source_id,),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_task(task_id: int, db_path: Optional[str] = None) -> Optional[dict]:
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT id, source_id, label, cron_expr, enabled, created_at, updated_at FROM cron_tasks WHERE id = ?",
            (task_id,),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _sqlite_fallback_config(source_id: str) -> Optional[dict]:
    cfg = SOURCE_SQLITE_FALLBACKS.get(source_id)
    if not cfg:
        return None
    out = dict(cfg)
    db_path = os.path.abspath(os.path.expanduser(str(out["db_path"])))
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    out["db_path"] = db_path
    return out


def ensure_sqlite_fallback_task(source_id: str) -> dict:
    """Ensure a source-specific SQLite fallback task exists and return metadata.

    This is intentionally narrow: it lets maintenance scripts manually trigger
    yahoo_cache_preheat when the primary MySQL cron store is instance-locked or
    read-only, without changing the global scheduler storage.
    """
    cfg = _sqlite_fallback_config(source_id)
    if not cfg:
        raise ValueError(f"no sqlite fallback configured for source_id={source_id}")
    if source_id not in SOURCE_COMMANDS:
        raise ValueError(f"source_id={source_id} has no command mapping")

    db_path = cfg["db_path"]
    task = get_task_by_source(source_id, db_path=db_path)
    created = False
    if not task:
        task = create_task(
            source_id=source_id,
            cron_expr=str(cfg["cron_expr"]),
            label=str(cfg["label"]),
            enabled=True,
            db_path=db_path,
        )
        created = True
    return {"task": task, "db_path": db_path, "created": created}


def create_task(
    source_id: str,
    cron_expr: str,
    label: Optional[str] = None,
    enabled: bool = True,
    db_path: Optional[str] = None,
) -> dict:
    init_cron_tables(db_path)
    now = _now_iso()
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO cron_tasks (source_id, label, cron_expr, enabled, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (source_id, label or "", cron_expr, 1 if enabled else 0, now, now),
        )
        conn.commit()
        task_id = cur.lastrowid
        return get_task(task_id, db_path) or {}
    finally:
        conn.close()


def update_task(
    task_id: int,
    cron_expr: Optional[str] = None,
    enabled: Optional[bool] = None,
    label: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Optional[dict]:
    conn = get_connection(db_path)
    try:
        updates = []
        params = []
        if cron_expr is not None:
            updates.append("cron_expr = ?")
            params.append(cron_expr)
        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)
        if label is not None:
            updates.append("label = ?")
            params.append(label)
        if not updates:
            return get_task(task_id, db_path)
        updates.append("updated_at = ?")
        params.append(_now_iso())
        params.append(task_id)
        conn.execute(
            "UPDATE cron_tasks SET " + ", ".join(updates) + " WHERE id = ?",
            params,
        )
        conn.commit()
        return get_task(task_id, db_path)
    finally:
        conn.close()


def delete_task(task_id: int, db_path: Optional[str] = None) -> bool:
    conn = get_connection(db_path)
    try:
        # 外键已是 ON DELETE CASCADE；运行账号没有 ALTER 权限的老库迁移不了，这里显式先删日志。
        conn.execute("DELETE FROM cron_logs WHERE task_id = ?", (task_id,))
        cur = conn.execute("DELETE FROM cron_tasks WHERE id = ?", (task_id,))
        conn.commit()
        return cur.rowcount > 0
    except Exception:
        _rollback_quietly(conn)
        raise
    finally:
        conn.close()


def add_log(task_id: int, status: str = "running", db_path: Optional[str] = None) -> int:
    init_cron_tables(db_path)
    now = _now_iso()
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO cron_logs (task_id, started_at, status) VALUES (?, ?, ?)",
            (task_id, now, status),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def run_sqlite_fallback_source_impl(source_id: str) -> dict:
    """Synchronously run a source through its SQLite fallback task store."""
    info = ensure_sqlite_fallback_task(source_id)
    task = info["task"]
    log_id = run_task_impl(int(task["id"]), db_path=info["db_path"])
    return {
        "source_id": source_id,
        "task_id": task["id"],
        "log_id": log_id,
        "db_path": info["db_path"],
        "created": info["created"],
    }


ABANDONED_STATUS = "abandoned"
DEFAULT_ABANDON_HOURS = 6


def abandon_stale_running_logs(
    max_age_hours: int = DEFAULT_ABANDON_HOURS,
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> int:
    """把超时仍停在 running 的 cron_logs 标成 abandoned。

    进程在写完 running 之后被杀掉时，行会永远停在 running。调度启动时
    以及之后每小时扫一次。默认 6 小时，远大于单次任务 1800 秒超时。
    """
    hours = int(max_age_hours)
    if hours <= 0:
        raise ValueError("max_age_hours must be positive")
    current = now or datetime.now(BEIJING_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=BEIJING_TZ)
    current = current.astimezone(BEIJING_TZ)
    cutoff = (current - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    finished = current.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    message = f"abandoned: still running after {hours}h (sweeper)"
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "UPDATE cron_logs SET finished_at = ?, status = ?, error_msg = ? "
            "WHERE status = ? AND started_at IS NOT NULL AND started_at < ?",
            (finished, ABANDONED_STATUS, message, "running", cutoff),
        )
        conn.commit()
        return int(cur.rowcount or 0)
    finally:
        conn.close()


def update_log(
    log_id: int,
    status: str,
    output: Optional[str] = None,
    error_msg: Optional[str] = None,
    stderr_output: Optional[str] = None,
    db_path: Optional[str] = None,
) -> None:
    now = _now_iso()
    conn = get_connection(db_path)
    try:
        conn.execute(
            "UPDATE cron_logs SET finished_at = ?, status = ?, output = ?, "
            "stderr_output = ?, error_msg = ? WHERE id = ?",
            (now, status, output or "", stderr_output or "", error_msg or "", log_id),
        )
        conn.commit()
    finally:
        conn.close()


def list_logs(
    task_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
    status: Optional[str] = None,
    db_path: Optional[str] = None,
) -> list[dict]:
    conn = get_connection(db_path)
    try:
        where = []
        params = []
        if task_id is not None:
            where.append("task_id = ?")
            params.append(task_id)
        if status:
            where.append("status = ?")
            params.append(status)
        where_sql = " AND ".join(where) if where else "1=1"
        params.extend([limit, offset])
        cur = conn.execute(
            f"SELECT id, task_id, started_at, finished_at, status, output, stderr_output, error_msg FROM cron_logs WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            params,
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_log(log_id: int, db_path: Optional[str] = None) -> Optional[dict]:
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "SELECT id, task_id, started_at, finished_at, status, output, "
            "stderr_output, error_msg FROM cron_logs WHERE id = ?",
            (log_id,),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


_OUTPUT_SUMMARY_LIMIT = 4000
_SUMMARY_HEAD_RATIO = 0.6
# cron_logs.error_msg 在 MySQL 侧长期是 varchar(512)。列已由 DDL 扩成 TEXT，
# 但仍有未迁移的库（测试环境/旧副本），摘要继续按 512 收敛：完整输出在
# output（合并视图）与 stderr_output（独立 stderr）两列，error_msg 只做一行摘要。
ERROR_MSG_COLUMN_WIDTH = 512
ERROR_MSG_MIN_ROOM = 16


def _output_summary(output: Optional[str], limit: int = _OUTPUT_SUMMARY_LIMIT) -> str:
    """把任务输出收成一行。超长时首尾都保留。

    失败原因既可能打在最前面（参数/口径错误、业务提示），也可能只在最后面
    （Python traceback、被 merge 到末尾的 stderr）。只留开头会把真正的堆栈丢掉，
    历史上 aspd_f10_daily 的 215 字 error_msg 就是这么被截在「执行超时: …」之后的。
    """
    text = " ".join((output or "").split())
    if not text:
        return ""
    if len(text) <= limit:
        return text
    head = max(1, int(limit * _SUMMARY_HEAD_RATIO))
    tail = max(1, limit - head - 1)
    return text[:head] + "…" + text[-tail:]


def _error_with_output(prefix: str, output: Optional[str]) -> str:
    """把失败前缀与输出摘要拼成 error_msg，且保证不超过列宽。

    `error_msg` 是 varchar(512)。历史上摘要上限 200 从未触边；把上限提到 4000
    后必须同时按列宽收敛，否则 MySQL 抛 1406，真实原因反而丢失（见 2026-11-06
    17:48 的 task 72）。完整输出仍在 `output`（longtext）里，不受此限。
    """
    room = ERROR_MSG_COLUMN_WIDTH - len(prefix) - 2
    if room < ERROR_MSG_MIN_ROOM:
        return prefix[:ERROR_MSG_COLUMN_WIDTH]
    summary = _output_summary(output, room)
    if not summary:
        return prefix
    return f"{prefix}: {summary}"


# 单个 cron 子进程的地址空间上限（RLIMIT_AS，不是 RSS）。
# 7.5GB 宿主机上默认 1GiB。单个任务超过这条线就退出，不能靠自己把地址空间堆到数 GB。
# 覆盖：FIN_DATA_CRON_MEMORY_MAX。未设置、空串或无法解析时用默认值，不会变成无限制。
# 形式：十进制字节，或整数加 K/M/G（可写 KB/MB/GB、KiB/MiB/GiB），1024 进制。例如 48M、1536M。
# 施加方式：bash `ulimit -v` 之后 exec 真正的命令。子进程再拉起的孙进程会继承同一上限。
# 子进程在独立进程组里运行（cron/child_process.py），超时向整个进程组发 SIGTERM / SIGKILL，
# 包了一层 python -c / bash -c 的任务，内层进程也一并结束。
# 不用 preexec_fn：调度器在 APScheduler 线程里调用，多线程进程 fork 之后、exec 之前跑 Python 可能死锁。
# 不用 systemd-run --scope 包一层：它要求 PID 1 是 systemd。
DEFAULT_CRON_CHILD_AS_BYTES = 1024 ** 3
CRON_CHILD_MEMORY_ENV = "FIN_DATA_CRON_MEMORY_MAX"
_AS_MIN_BYTES = 1024
_AS_SUFFIX_BYTES = {
    "": 1,
    "K": 1024,
    "KB": 1024,
    "KIB": 1024,
    "M": 1024 ** 2,
    "MB": 1024 ** 2,
    "MIB": 1024 ** 2,
    "G": 1024 ** 3,
    "GB": 1024 ** 3,
    "GIB": 1024 ** 3,
}
# RLIMIT_AS 用尽时，Python 抛 MemoryError 退出；C 运行时可能直接被信号打死。
_AS_KILL_SIGNALS = {signal.SIGKILL, signal.SIGBUS}


def _parse_address_limit(raw: str) -> int:
    text = raw.strip().replace(" ", "")
    if not text or not text[0].isdigit():
        raise ValueError(raw)
    index = 0
    while index < len(text) and text[index].isdigit():
        index += 1
    suffix = text[index:].upper()
    if suffix not in _AS_SUFFIX_BYTES:
        raise ValueError(raw)
    value = int(text[:index]) * _AS_SUFFIX_BYTES[suffix]
    if value < _AS_MIN_BYTES:
        raise ValueError(raw)
    return value


def cron_child_address_limit_bytes() -> int:
    """本次任务子进程要用的 RLIMIT_AS。每次读取环境变量，便于测试和部署覆盖。"""
    raw = os.environ.get(CRON_CHILD_MEMORY_ENV, "").strip()
    if not raw:
        return DEFAULT_CRON_CHILD_AS_BYTES
    try:
        return _parse_address_limit(raw)
    except ValueError:
        _log.warning(
            "忽略无效的 %s=%r，改用默认 %s 字节",
            CRON_CHILD_MEMORY_ENV,
            raw,
            DEFAULT_CRON_CHILD_AS_BYTES,
        )
        return DEFAULT_CRON_CHILD_AS_BYTES


def _command_with_address_limit(cmd: list[str], limit_bytes: int) -> list[str]:
    """返回带 RLIMIT_AS 的 argv。ulimit -v 的单位是 KiB，向下取整，不超过配置的字节数。"""
    kib = limit_bytes // 1024
    if kib < 1:
        kib = 1
    return [
        "/bin/bash",
        "-c",
        'ulimit -v "$1" || exit 125; shift; exec "$@"',
        "cron-as",
        str(kib),
        *cmd,
    ]


def _hit_address_limit(returncode: int, output: str) -> bool:
    if returncode == 0:
        return False
    text = (output or "").lower()
    if (
        "memoryerror" in text
        or "cannot allocate memory" in text
        or "bad_alloc" in text
    ):
        return True
    return returncode < 0 and -returncode in _AS_KILL_SIGNALS


def _address_limit_error_prefix(limit_bytes: int) -> str:
    return (
        f"内存上限: 子进程超过地址空间上限 {limit_bytes} 字节"
        f"（{CRON_CHILD_MEMORY_ENV}，默认 {DEFAULT_CRON_CHILD_AS_BYTES}）"
    )


# 同一 source_id 同时只跑一份。APScheduler 的 max_instances 只管本进程的定时触发，
# 管不到「立即执行」线程、另一个 API 进程，也管不到 API 重启后仍在跑的旧子进程。
# 锁是 flock，fd 通过 pass_fds 交给子进程：父进程退出后锁仍由子进程持有，
# 子进程退出（含被 kill）时内核自动释放，不会留下需要人工清理的陈旧锁。
CRON_LOCK_DIR_ENV = "FIN_DATA_CRON_LOCK_DIR"
SKIPPED_STATUS = "skipped"


class _SourceLockBusy(Exception):
    pass


def _cron_lock_dir() -> str:
    return os.environ.get(CRON_LOCK_DIR_ENV, "").strip() or os.path.join(_project_root(), "data", "cron-locks")


def _acquire_source_lock(source_id: str) -> Optional[int]:
    """返回持锁的 fd；锁被占用时抛 _SourceLockBusy；锁目录不可用时返回 None（不加锁照常跑）。"""
    import fcntl

    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in source_id)
    try:
        directory = _cron_lock_dir()
        os.makedirs(directory, exist_ok=True)
        fd = os.open(os.path.join(directory, f"{safe}.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        _log.warning("cron 锁目录不可用，source_id=%s 不加锁运行: %s", source_id, exc)
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise _SourceLockBusy(source_id)
    except OSError as exc:
        os.close(fd)
        _log.warning("cron 锁不可用，source_id=%s 不加锁运行: %s", source_id, exc)
        return None
    return fd


def run_task_impl(task_id: int, log_id: Optional[int] = None, db_path: Optional[str] = None) -> Optional[int]:
    """同步执行一次任务并写日志（在后台线程中调用）。若传入 log_id 则复用该条日志，否则新建。返回 log_id。

    子进程带 RLIMIT_AS（默认 1GiB，见 FIN_DATA_CRON_MEMORY_MAX）。超限时子进程退出，
    本函数写一条 failed 日志（含 finished_at），不把上限加到父进程上。
    同一 source_id 上一轮仍在运行时不启动子进程，日志记为 skipped。
    """
    task = get_task(task_id, db_path)
    if not task:
        return None
    cmd = SOURCE_COMMANDS.get(task["source_id"])
    if not cmd:
        lid = log_id or add_log(task_id, "running", db_path)
        update_log(
            lid,
            "failed",
            error_msg=f"未配置该分类的抓取命令: {task['source_id']}",
            db_path=db_path,
        )
        return lid
    try:
        lock_fd = _acquire_source_lock(task["source_id"])
    except _SourceLockBusy:
        lid = log_id or add_log(task_id, "running", db_path)
        update_log(
            lid,
            SKIPPED_STATUS,
            error_msg=f"上一轮 {task['source_id']} 仍在运行，本次跳过",
            db_path=db_path,
        )
        return lid
    try:
        return _run_locked_task(task, cmd, task_id, log_id, lock_fd, db_path)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


def _run_locked_task(task: dict, cmd: list[str], task_id: int, log_id: Optional[int], lock_fd: Optional[int], db_path: Optional[str]) -> int:
    if log_id is None:
        log_id = add_log(task_id, "running", db_path)
    cwd = _project_root()
    limit_bytes = cron_child_address_limit_bytes()
    try:
        result = run_child(
            _command_with_address_limit(cmd, limit_bytes),
            cwd=cwd,
            timeout=_TASK_TIMEOUTS.get(task["source_id"], 1800),
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
            pass_fds=(lock_fd,) if lock_fd is not None else (),
        )
        out = (result.stdout or "") + (result.stderr or "")
        if result.returncode == 0:
            update_log(
                log_id,
                "success",
                output=out,
                stderr_output=result.stderr or "",
                db_path=db_path,
            )
        elif result.returncode in STATUS_BY_EXIT_CODE:
            status = STATUS_BY_EXIT_CODE[result.returncode]
            update_log(
                log_id,
                status,
                output=out,
                stderr_output=result.stderr or "",
                error_msg=_error_with_output(status, out),
                db_path=db_path,
            )
        else:
            if _hit_address_limit(result.returncode, out):
                _log.warning(
                    "cron 任务 %s 超过地址空间上限 %s 字节，子进程退出码 %s",
                    task_id,
                    limit_bytes,
                    result.returncode,
                )
                prefix = _address_limit_error_prefix(limit_bytes)
            elif result.returncode == 125 and "ulimit" in out.lower():
                prefix = (
                    f"内存上限: 无法设置子进程地址空间上限 {limit_bytes} 字节"
                    f"（{CRON_CHILD_MEMORY_ENV}）"
                )
            else:
                prefix = f"exit code {result.returncode}"
            update_log(
                log_id,
                "failed",
                output=out,
                stderr_output=result.stderr or "",
                error_msg=_error_with_output(prefix, out),
                db_path=db_path,
            )
    except subprocess.TimeoutExpired as exc:
        chunks: list[str] = []
        stderr_text = ""
        for part in (exc.stdout, exc.stderr):
            if not part:
                continue
            if isinstance(part, bytes):
                part = part.decode("utf-8", errors="replace")
            chunks.append(part)
        if exc.stderr:
            stderr_text = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr
        timeout_output = "".join(chunks)
        update_log(
            log_id,
            "failed",
            output=timeout_output,
            stderr_output=stderr_text,
            error_msg=_error_with_output("执行超时", timeout_output),
            db_path=db_path,
        )
    except Exception as e:
        update_log(log_id, "failed", error_msg=str(e), db_path=db_path)
    return log_id


def run_task_now(task_id: int, db_path: Optional[str] = None) -> int:
    """提交一次立即执行，返回 log_id；实际执行在后台线程。"""
    init_cron_tables(db_path)
    log_id = add_log(task_id, "running", db_path)

    def run():
        run_task_impl(task_id, log_id=log_id, db_path=db_path)

    t = threading.Thread(target=run)
    t.daemon = True
    t.start()
    return log_id
