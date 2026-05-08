# 财经数据存储目录

本目录存放从 WzSLinker 相关数据源抓取的结构化数据，按数据源分子目录，按日期或规则存为 JSON。

## 目录结构

```
data/
├── README.md           # 本说明
├── fin_data.db         # SQLite 数据库（同花快讯/优品题材/选股通全等）
├── ths_flash/          # 同花快讯（同花顺财经快讯）JSON
│   ├── state.json
│   └── YYYY-MM-DD.json
└── xuangubao_pool/     # 选股通全（选股宝池子）JSON
    └── YYYY-MM-DD.json # 单日 7 池：涨停/炸板/昨涨停/强势股/跌停/新股/次新
```

## 同花快讯 (ths_flash)

- **数据源**：同花顺 `news.10jqka.com.cn`，与站内「同花快讯」一致。
- **爬虫脚本**：项目根目录 `crawl_ths_flash.py`。
- **单日文件格式**：`YYYY-MM-DD.json`，内容示例：

```json
{
  "date": "2026-03-11",
  "source": "10jqka_flash",
  "updated_at": "2026-03-11T10:35:14+08:00",
  "count": 35,
  "items": [
    {
      "id": 4072827,
      "seq": 675201999,
      "title": "标题",
      "summary": "摘要",
      "createTime": 1773158636,
      "url": "https://news.10jqka.com.cn/...",
      "stocks": [],
      "tags": [{"id": 21103, "name": "A股"}]
    }
  ]
}
```

- **增量与去重**：每次运行从上一次记录的 `last_crawl_date` 起抓取，新数据按日期合并到对应 JSON，同一日内按 `id` 去重，无重复条目。

## 选股通全 (xuangubao_pool)

- **数据源**：选股宝 flash-api（`flash-api.xuangubao.cn`），对应 WzSLinker「盘中实时 → 选股通全」。
- **爬虫脚本**：`crawl_xuangubao_pool.py`，参数 `--date YYYY-MM-DD`（默认当日）。
- **单日文件**：`data/xuangubao_pool/YYYY-MM-DD.json`，内含 `date`、`crawl_ts`、`pools`（7 个池：limit_up / limit_up_broken / yesterday_limit_up / super_stock / limit_down / new_stock / nearly_new），每池为股票对象数组。
- **数据库**：表 `xuangubao_pool`，抓取时同步写入；可按日、按池、关键词检索。

## 数据库 (fin_data.db)

- **用途**：将 `ths_flash` 等 JSON 数据导入 SQLite，便于按日期、关键词、盘前等条件查询。
- **初始化与同步**（项目根目录执行）：
  ```bash
  python3 sync_to_db.py --init        # 建表并同步所有日期
  python3 sync_to_db.py               # 仅同步（表已存在时）
  python3 sync_to_db.py --date 2026-03-11  # 只同步指定日期
  python3 sync_to_db.py --db /path/to/custom.db  # 指定数据库路径
  ```
- **查询方式**：见项目根目录 `wzslinker-data-guide.md` 第 7 节。
