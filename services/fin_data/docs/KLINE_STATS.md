# 红 K 线统计模块部署指南

## 功能概述

统计全 A 股市场每只股票的三个指标：

| 指标 | 说明 |
|------|------|
| **连续红K线天数** | 截至最新交易日，连续 close > open 的天数 |
| **30日红K天数** | 最近 30 个交易日中 close > open 的总天数 |
| **30日涨跌幅** | 最近 30 个交易日的区间涨跌幅 (%) |

输出示例：

```
股票名称   代码      连红天数  红K天数   30日涨幅
--------------------------------------------------------
  元创股份   001325    10 天 🔥   19 天    +17.34%
  咸亨国际   605056     7 天       16 天    +21.71%
  恒逸石化   000703     6 天       15 天    +24.70%
  长芯博创   300548     6 天       18 天    +47.70% 🚀
```

---

## 前置条件

### 1. Tushare Token

需要 Tushare Pro 账号，且积分 ≥ **120 分**（用于访问 `daily` 日线行情接口）。

```bash
# 设置环境变量
export TUSHARE_TOKEN="你的token"

# 建议写入 ~/.bashrc
echo 'export TUSHARE_TOKEN="你的token"' >> ~/.bashrc
source ~/.bashrc
```

### 2. 安装依赖

```bash
cd /root/.openclaw/extensions/fin-data
pip install tushare pandas
```

---

## 首次初始化

首次运行需要获取 30 个交易日的全市场日线数据（约 30 次 Tushare API 调用）。由于 Tushare 有频率限制，提供了专用的延迟初始化脚本：

```bash
cd /root/.openclaw/extensions/fin-data
python3 scripts/init_kline_stats.py
```

**预计耗时：** 3-5 分钟（每次请求间隔 3 秒，避免触发限频）

脚本会：
1. 从昨天开始往回获取 35 个交易日的全市场日线
2. 获取全 A 股股票名称
3. 计算三个统计指标
4. 写入 SQLite `kline_stats` 表
5. 同时保存 JSON 到 `data/kline_stats/YYYY-MM-DD.json`

初始化成功后，通过 API 查询验证：

```bash
curl http://localhost:8000/api/v1/sources/kline_stats/latest?limit=5
```

---

## 日常定时任务

初始化完成后，日常更新只需每天收盘后跑一次。已在 `fin_data_crontab.txt` 中配置：

```cron
# 红K线统计 — 工作日收盘后 16:10 执行
10 16 * * 1-5 cd /root/.openclaw/extensions/fin-data && python3 crawl_kline_stats.py >> logs/kline_stats.log 2>&1
```

部署定时任务：

```bash
crontab fin_data_crontab.txt
```

或通过 Web 管理面板添加：
- source_id: `kline_stats`
- cron_expr: `10 16 * * 1-5`

---

## API 查询

数据写入 DB 后，自动通过通用数据源 API 提供查询：

```bash
# 最新数据（按连红天数排序）
curl http://localhost:8000/api/v1/sources/kline_stats/latest?limit=20

# 按日期查询
curl http://localhost:8000/api/v1/sources/kline_stats/list?date=2026-04-10

# 搜索某只股票
curl http://localhost:8000/api/v1/sources/kline_stats/search?q=600519

# 查看有数据的日期
curl http://localhost:8000/api/v1/sources/kline_stats/dates
```

### 返回字段

| 字段 | 类型 | 说明 |
|------|------|------|
| `code` | str | 股票代码 |
| `name` | str | 股票名称 |
| `consecutive_red_days` | int | 连续红K线天数 |
| `red_days_in_period` | int | 30日内红K天数 |
| `period_days` | int | 统计周期天数 |
| `period_change_pct` | float | 区间涨跌幅 (%) |
| `latest_close` | float | 最新收盘价 |
| `latest_pct_chg` | float | 最新日涨跌幅 |

---

## 文件清单

| 文件 | 说明 |
|------|------|
| `crawl_kline_stats.py` | 爬虫主脚本（日常定时运行） |
| `scripts/init_kline_stats.py` | 首次初始化脚本（延迟调用，只跑一次） |
| `db.py` (增量) | `kline_stats` 表定义 + CRUD 函数 |
| `sources.py` (增量) | 注册 `kline_stats` 数据源 |
| `cron_store.py` (增量) | 注册爬虫命令 |
| `data/kline_stats/` | JSON 归档目录（运行时生成） |

---

## 故障排查

| 问题 | 原因 | 解决 |
|------|------|------|
| `IP数量超限` | Token 在多台机器使用 | 确保只在一台服务器上运行 |
| `没有接口访问权限` | 积分不足 120 | Tushare 签到攒积分 |
| `daily 返回 0 条` | 今天还没收盘 | 等 15:00 收盘后再跑 |
| 数据量偏少 | 部分新股上市不足 30 天 | 正常现象，会自动跳过 |
