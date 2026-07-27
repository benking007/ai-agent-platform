# fin-data 修复记录与增强路线图
# 生成日期：2026-07-21
# 基于：2026-07-21 fin-data 全面巡检报告

## 🔴 已完成修复

### P0: kline_stats Tushare token（已修复）
- 文件：fin_data_crontab.txt
- 根因：cron 工作目录为旧路径 /root/.openclaw/extensions/fin-data，.env 不可达
- 修复：所有 cron 条目统一改到 workspace 路径 + source .env
- 状态：✅ 已写入，下次 cron 触发时生效

### P1: aspd/moneyflow 503（已加固）
- 文件：aspd_routes/em.py
- 根因：东财 push2his 对住宅 IP 偶发限流（已知设计约束）
- 修复：moneyflow/minute 和 moneyflow/daily120 均加 3 次渐进式重试（2s/4s/8s）
- 状态：✅ 已写入，重启服务后生效

### P1: ripgrep（待手动操作）
- 命令：apt-get update && apt-get install -y ripgrep
- 或：curl -LO https://github.com/BurntSushi/ripgrep/releases/download/14.1.0/ripgrep_14.1.0-1_amd64.deb && dpkg -i ripgrep*.deb
- 影响：agim_grep 工具目前不可用，安装后恢复全文搜索能力
- 状态：⏳ 需系统管理员执行

### P2: xuangubao 4 坏池（已修复）
- 文件：crawl_xuangubao_pool.py
- 根因：
  - limit_up_broken/super_stock：timeout 30s 不足
  - yesterday_limit_up/limit_down：API 返回 60210 "参数不能填空"
- 修复：
  - 脆池（FRAGILE_POOLS）走 3 次渐进重试，timeout 30→60s
  - 每次重试尝试不同参数组合（默认 / 补sort字段 / 仅补date）
  - 失败不再阻塞，输出明细到 stderr
- 状态：✅ 已写入

---

## 🟡 待执行

### P2: 统一日志输出
现状：离线任务日志文件停在 4 月（可能写到旧路径），API 日志在 uvicorn.log 正常
方案：
  1. 所有 cron 脚本加 `--log-dir` 参数，统一写到 workspace/logs/
  2. 或改用 Python logging.handlers.RotatingFileHandler + 统一 log 目录
  3. 在 health_routes.py 加 /api/v1/health/logs 端点，返回各日志文件最后 N 行
优先级：中（不影响功能，影响可观测性）

---

## 🟢 功能增强路线图

### 1. 港股红 K 统计（kline_stats for HK）
- 价值：填充策略信号源 "kline_red" 的港股维度，覆盖腾讯/美图/联想控股等观察池
- 数据源：Tushare hk_daily（已有接口，但 hsl_daily 限频 1次/分钟）
- 工作量：~2天（新建 crawl_hk_kline_stats.py，复用 calc_stats_from_db 逻辑）
- 优先级：⭐⭐⭐（直接增强投资分析的港股维度）

### 2. 美股情绪因子
- 价值：你的 QDII 持仓受美股影响大（华夏全球科技先锋近周 -13.7%），提前预警
- 方案：在 sentiment/multi_factor.py 加 US 因子（VIX / 纳指波动率 / Fear&Greed Index）
- 数据源：Finnhub（已有 skill）+ Yahoo Finance（已有 yf web_quote）
- 工作量：~3天
- 优先级：⭐⭐（降低 QDII 持仓的"信息黑箱"）

### 3. 基金持仓穿透分析（fund-overlap）
- 价值：你持 10+ 只基金，不知道底层到底买了什么、有没有重复暴露
- 方案：新建 composite_routes/fund_overlap.py 端点
  - 输入：多只基金代码列表
  - 输出：底层持仓合并去重 + 行业分布 + 个股重合度矩阵
- 已有基础：fund-dossier 的 portfolio 字段已返回 top 持仓
- 工作量：~2天
- 优先级：⭐⭐⭐（直接解决你的碎片化持仓问题）

### 4. 健康看板 API（health/dashboard）
- 价值：一键诊断所有数据源状态，不再需要 agent 手动巡检
- 方案：扩展 health_routes.py，返回结构化 JSON：
  ```json
  {
    "service": {"uptime": "...", "version": "..."},
    "data_sources": {
      "ths_flash": {"latest_date": "2026-07-21", "status": "ok"},
      "kline_stats": {"latest_date": "2026-04-24", "status": "stale", "stale_days": 88},
      ...
    },
    "cron_jobs": [{"name": "kline_stats", "last_run": "...", "last_status": "fail"}],
    "endpoint_health": {"aspd/moneyflow": "degraded", ...}
  }
  ```
- 工作量：~1天
- 优先级：⭐⭐⭐（运维必备，减少重复巡检）

### 5. 金银比+金矿股价差监控
- 价值：此前海开源金银珠宝（金矿股）与金价背离 -7.2%，提前预警可避免损失
- 方案：新建 composite_routes/gold_miner_spread.py
  - 计算：伦敦金涨跌幅 vs 中证黄金指数涨跌幅 的滚动相关系数
  - 当背离超过阈值（如 5日相关系数 < 0.5）时报警
- 已有基础：precious-metals + index-quote
- 工作量：~1.5天
- 优先级：⭐⭐（直接服务于你 23.5% 的黄金敞口管理）

---

## 📋 建议执行顺序

| # | 项目 | 类型 | 预估 | 依赖 |
|---|---|---|---|---|
| 1 | 安装 ripgrep | 运维 | 5min | root 权限 |
| 2 | 健康看板 API | 新建 | 1天 | — |
| 3 | 基金穿透分析 | 新建 | 2天 | fund-dossier portfolio |
| 4 | 港股红 K 统计 | 新建 | 2天 | Tushare hk_daily |
| 5 | 金银比监控 | 新建 | 1.5天 | precious-metals |
| 6 | 美股情绪因子 | 扩建 | 3天 | Finnhub/YF |

总计开发量 ~10 天。
