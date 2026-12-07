---
name: fin-data-aspd-quote-realtime
description: 查询 A 股个股实时盘口（五档买卖 + 成交量 + servertime），通达信 TCP 7709 协议（mootdx 客户端，免 key、免 IP 限频，**不**走 HTTP 风控）。**一次可查 1-50 只**。同类技能有 fin-data-realtime-quotes（腾讯 HTTP）；**若环境提供妙想 MCP 且 `mx_data` 工具存在则可用，否则略过**。只有本接口提供**五档**。当用户问「茅台现在五档买卖」「688017 当前买一价 / 卖一量」「批量看 10 只股的当前盘口」时使用。盘后返回最后一个交易日的收盘快照。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-aspd-quote-realtime（A 股实时盘口，含五档）

## 何时使用

- 用户问 **现在某股的买卖五档**（其它实时行情 skill 只给现价 + 1 档）
- 用户要 **同时看一批股**（10-50 只）的实时盘口
- 用户做 **集合竞价 / 撮合分析**（盘前盘后看 bid/ask 堆积）
- **不**用于 K 线（用 `fin-data-stock-quote` / `fin-data-stock-factor`）
- **不**用于历史复权（用 `fin-data-stock-quote`）

## API

```
GET /v1/realtime/rt_k?codes=600519,000001,...
```

### 参数

| 参数 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `codes` | string | — | 逗号分隔的 6 位代码，1-50 只 |

### 返回

```json
{
  "count": 3,
  "records": [
    {
      "code": "600519", "price": 1272.86, "last_close": 1268.0,
      "open": 1278.0, "high": 1283.0, "low": 1267.74,
      "vol": 31303.0, "amount": 3984002.0,
      "bid1": 1271.0, "bid2": 1270.94, "bid3": 1270.0, "bid4": 1269.99, "bid5": 1269.38,
      "ask1": 1272.86, "ask2": 1272.9, "ask3": 1272.95, "ask4": 1272.96, "ask5": 1272.97,
      "bid_vol1": 1.0, "bid_vol2": 1.0, "bid_vol3": 10.0, "bid_vol4": 1.0, "bid_vol5": 1.0,
      "ask_vol1": 7.0, "ask_vol2": 2.0, "ask_vol3": 1.0, "ask_vol4": 1.0, "ask_vol5": 1.0,
      "servertime": "14:52:22.494"
    }
  ]
}
```

### 字段

| 字段 | 含义 |
|---|---|
| `price` | 最新成交价 |
| `last_close` | 昨收 |
| `open` / `high` / `low` | 今日开 / 高 / 低 |
| `vol` | 成交量（手） |
| `cur_vol` | 现量（本次成交手数） |
| `amount` | 成交额（元） |
| `bid1..bid5` | 买一 ~ 买五 价 |
| `ask1..ask5` | 卖一 ~ 卖五 价 |
| `bid_vol1..5` / `ask_vol1..5` | 对应档位手数 |
| `servertime` | 通达信服务器时间（盘后 = 收盘时刻） |

### 错误

| HTTP | error | 含义 |
|---|---|---|
| 400 | `bad_codes` | codes 为空 |
| 400 | `bad_code` | 含非 6 位 code |
| 400 | `too_many_codes` | > 50 只 |
| 503 | `upstream_unavailable` | mootdx TCP 全失败 |

## 步骤

1. 解析用户给的代码（1-50 只）
2. 调本接口一次拉完，**不要**循环单股调
3. 给用户展示时挑关键字段：`price` + `bid1/ask1` + `bid_vol1/ask_vol1`
4. 用户做撮合分析 → 把 5 档 bid/ask 堆积展示成小柱状图
5. 注意 `servertime` —— 盘后是最后一个交易日的收盘时刻，不是 "now"

## 限制

- 通达信 TCP 7709 走单 connection 串行，本机 fin-data 进程级锁，
  高并发会排队（盘中 100 QPS 没问题，超过 200 QPS 要降并发）
- 部分通达信服务器节假日会换 IP，偶发 503 时让用户重试
- mootdx 内置 100+ 服务器，但本机网络下平均只有 30-40% 可用
