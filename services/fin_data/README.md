# fin-data · A 股金融数据聚合与智能分析平台

集数据采集、存储查询、策略分析、市场情绪追踪、模拟交易于一体的金融数据服务。

## ✨ 核心能力

| 模块 | 说明 |
|------|------|
| 📰 **多源数据采集** | 同花顺快讯、优品题材、选股通全、东财机构买卖、情绪异动、人气股 |
| 📊 **实时行情** | 腾讯指数行情、海通条件选股、贵金属价格、金十数据 |
| 🧠 **情绪分析** | 五因子模型（社区情绪 + 资金面 + 市场面 + 技术面 + 情绪强度），含操作建议 |
| 📈 **策略引擎** | 机构共识、人气+资金共振、题材龙头、情绪强度、快讯驱动 |
| 💹 **模拟交易** | 自动选股开仓、到期平仓、持仓快照、收益统计 |
| ⏰ **定时任务** | APScheduler + Web 管理面板，可视化配置定时爬虫 |
| 🌐 **REST API** | FastAPI 统一接口，自动生成 Swagger 文档 |

## 🚀 快速开始

### 安装

```bash
git clone https://github.com/benking007/fin-data.git
cd fin-data
pip install -r requirements.txt
```

### 启动服务

```bash
python3 -m uvicorn query_api:app --host 0.0.0.0 --port 8000
```

服务启动后访问：
- 🌐 Web 管理面板: `http://localhost:8000`
- 📖 API 文档: `http://localhost:8000/docs`

### 情绪分析

```bash
# 手动执行一次情绪分析（社区文本=东方财富股吧/基金吧+同花顺快讯，无需 Cookie）
python3 crawl_sentiment.py

# 通过 API 查询结果
curl http://localhost:8000/api/v1/sentiment/advice
```

## 📡 API 接口速览

### 情绪分析

| 接口 | 说明 |
|------|------|
| `GET /api/v1/sentiment/analysis` | 🎯 完整五因子分析（核心） |
| `GET /api/v1/sentiment/advice` | 📌 操作建议（轻量） |
| `GET /api/v1/sentiment/factors` | 📊 五因子评分明细 |
| `GET /api/v1/sentiment/report/latest` | 📄 最新报告 |
| `POST /api/v1/sentiment/refresh` | 🔄 手动刷新 |

### 数据源

| 接口 | 说明 |
|------|------|
| `GET /api/v1/sources` | 列出所有数据源 |
| `GET /api/v1/sources/{id}/latest` | 最新数据 |
| `GET /api/v1/sources/{id}/search?q=` | 关键词搜索 |

### 实时行情

| 接口 | 说明 |
|------|------|
| `GET /api/v1/realtime/quotes` | 指数实时行情 |
| `GET /api/v1/realtime/conditions` | 条件选股 |

### 策略

| 接口 | 说明 |
|------|------|
| `GET /api/v1/strategies/org_consensus?date=` | 机构共识 |
| `GET /api/v1/strategies/emo_strength?date=` | 情绪强度 |

完整接口文档请访问 `/docs`（Swagger UI）。

## 🧠 五因子情绪分析模型

基于逆向投资理论（"别人恐惧时贪婪，别人贪婪时恐惧"），综合五个维度评估市场情绪：

```
综合分数 = 社区情绪×25% + 资金面×20% + 市场面×25% + 技术面×15% + 情绪强度×15%
```

| 因子 | 数据来源 |
|------|---------|
| 🗣️ 社区情绪 | 社区帖子 NLP 情感分析 + 同花顺快讯 |
| 💰 资金面 | 北向资金(AKShare) + 机构龙虎榜(DB) |
| 📊 市场面 | 涨跌停比 + 涨跌家数 + 成交额 + 指数涨幅 |
| 📈 技术面 | 沪深300均线偏离 + 5日动能 + 波动率 |
| 🔥 情绪强度 | 涨停池规模 + 连板高度 + 题材集中度 |

分析结果自动映射为操作建议（极度恐慌→重仓买入，极度乐观→减仓止盈），并生成可视化 HTML 报告。

## ⏰ 定时任务

通过 Web 管理面板或 API 配置定时爬虫任务。情绪分析建议配置：

```
source_id: sentiment_analysis
cron_expr: */15 9-15 * * 1-5
```

即工作日交易时段（9:00-15:00）每 15 分钟自动执行一次分析。

## 📁 项目结构

```
fin-data/
├── query_api.py              # FastAPI 统一入口
├── db.py                     # SQLite 数据库（14 张表）
├── sources.py                # 数据源注册表（9 个数据源）
├── sentiment_routes.py       # 情绪分析 API 路由
├── sentiment/                # 情绪分析子包
│   ├── analyzer.py           #   NLP 情感分析
│   ├── scraper.py            #   社区数据采集
│   ├── multi_factor.py       #   五因子模型
│   ├── report_generator.py   #   HTML 报告
│   └── templates/            #   报告模板
├── strategies/               # 策略算法
├── crawl_*.py                # 数据爬虫（7 个）
├── realtime_*.py             # 实时数据
├── static/                   # Web UI
├── data/                     # SQLite + JSON 归档
├── docs/                     # 架构文档
└── tests/                    # 测试
```

## 🛠 技术栈

- **后端**: Python 3.11+ / FastAPI / SQLite
- **定时任务**: APScheduler
- **NLP**: SnowNLP / jieba
- **金融数据**: AKShare / Tushare
- **前端**: 原生 HTML/CSS/JS

## 📄 License

MIT
