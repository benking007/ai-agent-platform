# Tushare 金融数据接入说明

## 位置

- Skill 安装目录：`/root/.openclaw/workspace/skills/tushare-finance`
- fin-data 桥接器：`/root/.openclaw/extensions/fin-data/tushare_handler.py`
- CLI 入口：`/root/.openclaw/extensions/fin-data/query_tushare_finance.py`
- 快捷命令：`/root/.local/bin/fin-tushare`

---

## 能力概述

当前已将 `tushare-finance` 通过 Skillhub 安装，并纳入 `fin-data` 统一数据源索引，数据源 ID 为：

- `tushare_finance`

支持两类能力：

### 1. 文档索引检索
无需 Token 即可使用：
- 接口文档列表
- 关键词搜索
- 文档详情读取

### 2. 实时金融数据查询
需要 Tushare Token：
- 股票基础信息
- 股票日线
- 指数日线
- 财务指标
- 利润表

---

## 环境要求

### 1. 配置 Token

```bash
export TUSHARE_TOKEN="你的token"
```

建议写入 `~/.bashrc`：

```bash
echo 'export TUSHARE_TOKEN="你的token"' >> ~/.bashrc
source ~/.bashrc
```

### 2. 安装依赖

```bash
pip install tushare pandas
```

---

## CLI 用法

### 原始命令

```bash
python3 /root/.openclaw/extensions/fin-data/query_tushare_finance.py docs --limit 20
python3 /root/.openclaw/extensions/fin-data/query_tushare_finance.py search GDP --limit 5
python3 /root/.openclaw/extensions/fin-data/query_tushare_finance.py stock-info 000001.SZ
python3 /root/.openclaw/extensions/fin-data/query_tushare_finance.py stock-daily 000001.SZ 2024-01-01 2024-01-31
python3 /root/.openclaw/extensions/fin-data/query_tushare_finance.py index-daily 000300.SH 2024-01-01 2024-01-31
python3 /root/.openclaw/extensions/fin-data/query_tushare_finance.py fina 000001.SZ 2023-01-01 2024-12-31
python3 /root/.openclaw/extensions/fin-data/query_tushare_finance.py income 000001.SZ 2023-01-01 2024-12-31
```

### 快捷命令

```bash
fin-tushare docs --limit 20
fin-tushare search GDP --limit 5
fin-tushare stock-info 000001.SZ
fin-tushare stock-daily 000001.SZ 2024-01-01 2024-01-31
fin-tushare index-daily 000300.SH 2024-01-01 2024-01-31
fin-tushare fina 000001.SZ 2023-01-01 2024-12-31
fin-tushare income 000001.SZ 2023-01-01 2024-12-31
```

---

## HTTP API

fin-data 服务重启后可使用以下接口：

### 1. 股票基础信息
```http
GET /api/v1/sources/tushare_finance/stock-info?ts_code=000001.SZ
```

### 2. 股票日线
```http
GET /api/v1/sources/tushare_finance/stock-daily?ts_code=000001.SZ&start_date=2024-01-01&end_date=2024-01-31
```

### 3. 指数日线
```http
GET /api/v1/sources/tushare_finance/index-daily?ts_code=000300.SH&start_date=2024-01-01&end_date=2024-01-31
```

### 4. 财务指标
```http
GET /api/v1/sources/tushare_finance/financial-indicator?ts_code=000001.SZ&start_date=2023-01-01&end_date=2024-12-31
```

### 5. 利润表
```http
GET /api/v1/sources/tushare_finance/income?ts_code=000001.SZ&start_date=2023-01-01&end_date=2024-12-31
```

---

## 通用数据源接口

同时 `tushare_finance` 也已进入统一数据源索引，可被这些通用接口识别：

```http
GET /api/v1/sources
GET /api/v1/sources/tushare_finance/dates
GET /api/v1/sources/tushare_finance/search?q=GDP&limit=10
GET /api/v1/sources/tushare_finance/latest?limit=10
```

---

## 注意事项

1. 没有 `TUSHARE_TOKEN` 时：
   - 文档搜索可用
   - 实时数据接口不可用

2. 没有安装 `tushare/pandas` 时：
   - 需要先执行：
   ```bash
   pip install tushare pandas
   ```

3. `dates` 当前对 `tushare_finance` 返回的是“接口文档名称列表”，不是交易日列表。
   这是因为当前接入方式是：
   - 文档索引 + 按需实时查询
   - 还未做本地落库

---

## 建议后续增强

可进一步扩展：

1. 增加本地缓存 / SQLite 落库
2. 增加更多 Tushare API 路由
3. 提供统一股票代码自动补全
4. 增加图表输出能力
