---
name: fin-data-pm-dashboard
description: 贵金属看板（composite 层 12 端点）——比价（金铜/金油/金银）、矿股背离、内外盘价差、市场全览（GLD/SLV/DXY/库存）、多空背景、新闻情绪、异动归因、ETF/CFTC/快照历史。当用户问「贵金属看板」「金银比/金铜比/金油比」「金矿股 vs 金价背离」「沪金 vs 伦敦金价差/溢价」「GLD 持仓/白银库存/美元指数」「黄金多空背景」「贵金属新闻情绪/异动归因」「黄金 ETF/CFTC/快照历史」时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。实时价格走三级降级（Yahoo→腾讯→DB 缓存）。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-pm-dashboard（贵金属看板）

## 何时使用

- 用户问**贵金属多维度概况**：「贵金属看板」「黄金白银整体情况」
- 用户问**比价关系**：「金银比」「金铜比」「金油比」
- 用户问**矿股与金价背离**：「金矿股表现」「GDX 相对金价」「矿股背离」
- 用户问**内外盘价差**：「沪金 vs 伦敦金」「溢价」「内外盘套利」
- 用户问**持仓/库存/美元**：「GLD 持仓」「白银库存」「美元指数 DXY」
- 用户问**黄金背景/情绪**：「黄金多空背景」「贵金属新闻」「金价异动原因」

实时价格端点（伦敦金/银等）用 fin-data-precious-metals / gold 技能；本技能聚焦 composite 聚合层。

---

## API（Base URL 以配置为准，默认 http://localhost:8000，前缀 /api/v1/composite）

### `GET /gold-cross-ratios` — 比价族（金铜/金油/金铂）
无参。返回：`ratios`（`gold_copper` / `gold_oil` / `gold_platinum` 各含当前值 + 90 日分位 + interpretation 文本）、`miners`（矿股 GDX/GDXJ/SIL/SILJ 现价与涨跌）、`interpretation`（解读数组）、`success/as_of/source`。
**注意**：金银比不在此端点——请用 `gold-context`（其返回金银比、金价分位、TIPS 实际利率）。

### `GET /gold-miner-spread` — 矿股 vs 金价背离
| 参数 | 必填 | 说明 |
|------|------|------|
| `window` | ❌ | 历史窗口天数，默认 90，30-365 |

返回分层结构：`index_divergence`（GDX/GDXJ 与金价的滚动相关性/累积背离，历史拉取超时时降级为腾讯现价 + available:false + note）、`stock_divergence`（A 股 6 只矿股 corr_5d/背离，DANGER 等告警）、`fund_tracking`（001302.OF 跟踪偏差）、`xau_spot_usd_per_oz`、`alert`/`thresholds`。
**矿股 ETF 池 = GDX/GDXJ**（SIL/SILJ 现价在 gold-cross-ratios 的 miners 里）。

### `GET /gold-spread` — 内外盘价差
| 参数 | 必填 | 说明 |
|------|------|------|
| `trade_date` | ❌ | **YYYYMMDD**（代码严格校验 `^\d{8}$`，传 YYYY-MM-DD 会 400 bad_trade_date），默认最新交易日 |

返回沪金主力 vs 伦敦金/COMEX 金价差（元/克或美元口径）、内外盘溢价、持仓 top20 汇总。

### `GET /gold-market-extra` — 市场全览（GLD/SLV/DXY/库存）
| 参数 | 必填 | 说明 |
|------|------|------|
| `trade_date` | ❌ | YYYYMMDD（仓单日期，代码 docstring 口径；默认沪金主力最新交易日） |

返回 GLD 持仓（吨/份额）、SLV 持仓、DXY 美元指数、上金所库存/仓库数据、伦敦金银现价、interpretation 解读列表。

### `GET /gold-context` — 多空背景（gold-trend-score 依赖）
| 参数 | 必填 | 说明 |
|------|------|------|
| `window_years` | ❌ | 历史窗口（年），默认 3，≤10 |
| `fund_code` | ❌ | 对标基金 ts_code，默认 001302.OF |

返回金银比、金价分位、实际利率（TIPS）、CFTC 持仓等背景指标——**gold-trend-score 技能的数据底座**。

### `GET /gold-news-sentiment` — 新闻情绪
| 参数 | 必填 | 说明 |
|------|------|------|
| `limit` | ❌ | 条数，默认 20，≤50 |
| `min_abs_score` | ❌ | 最低情绪分绝对值，默认 0，≤20 |

### `GET /gold-move-attribution` — 异动归因
| 参数 | 必填 | 说明 |
|------|------|------|
| `move_pct` | ❌ | 触发异动的涨跌幅绝对值（%），默认 0.5 |
| `direction` | ❌ | up / down，默认 up |
| `minutes` | ❌ | 回溯分钟，默认 60，≤1440 |

返回近期金价异动时段的新闻/事件归因。

### 历史类（纯库/缓存）

#### `GET /gold-etf-history` — GLD/SLV 持仓历史
| 参数 | 必填 | 说明 |
|------|------|------|
| `product` | ❌ | GLD / SLV，默认 GLD |
| `days` | ❌ | 天数，默认 90，≤500 |

#### `GET /gold-extra-history` — 市场全览历史
| 参数 | 必填 | 说明 |
|------|------|------|
| `metric` | ❌ | 指标，默认 `gld`；可选：gld/slv/dxy/au_wh/ag_wh/gsr/xau_usd/xag_usd/tips_10y/cftc_gold_net |
| `days` | ❌ | 天数，默认 90，≤365 |

#### `GET /gold-cot-history` — CFTC 持仓历史
| 参数 | 必填 | 说明 |
|------|------|------|
| `days` | ❌ | 天数，默认 156，≤500 |

#### `GET /gold-snapshot` — 快照历史（按日期区间）
| 参数 | 必填 | 说明 |
|------|------|------|
| `start_date` | ❌ | YYYY-MM-DD，默认 end-30 天 |
| `end_date` | ❌ | YYYY-MM-DD，默认今天 |
| `limit` | ❌ | 条数，默认 100，≤500 |

---

## 典型问法 → 端点

| 用户问法 | 端点 |
|---------|------|
| 贵金属整体/看板 | gold-market-extra（全览）+ gold-cross-ratios（比价） |
| 金银比/金铜比/金油比 | gold-cross-ratios |
| 金矿股/矿股背离/补涨 | gold-miner-spread |
| 沪金内外盘价差/溢价 | gold-spread |
| GLD 持仓/白银库存/DXY | gold-market-extra / gold-etf-history |
| 黄金多空背景/实际利率/CFTC | gold-context |
| 贵金属新闻/情绪 | gold-news-sentiment |
| 金价为什么涨/异动归因 | gold-move-attribution |
| 历史持仓/CFTC/快照 | gold-etf-history / gold-cot-history / gold-snapshot |
| 伦敦金银实时价 | fin-data-precious-metals（本技能之外） |

---

## 注意事项

- **降级链**：矿股/ETF 现价走 Yahoo → 腾讯 → realtime_quote_cache DB 缓存；全挂才空，source 标 db_cache 不伪装新鲜（实测锚点 GDX 102.83、GDXJ 132.59、SIL 99.55、SILJ 31.93、伦敦金 4604.53、金银比 66.76）
- **分位**：cross-ratios 的分位/解读基于历史窗口（≥30 样本才出），样本不足如实 null
- 腾讯行情返回 GBK 需解码（服务端已处理）；DXY 无腾讯源走 gold-extra 兜底
- 历史端点（etf/extra/cot/snapshot）依赖库内数据积累，新指标可能窗口不足
- 与 gold（伦敦金实时）/ gold-trend-score（多空评分）/ gold-short-term（短线择时）/ fin-data-spot-gold（上金所现货）互补，本技能是看板聚合层
