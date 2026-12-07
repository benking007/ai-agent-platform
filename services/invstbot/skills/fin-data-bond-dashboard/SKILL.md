---
name: fin-data-bond-dashboard
description: 债券看板（composite 层 10 端点）——中债/美债收益率曲线、信用利差（中票/城投）、宏观延伸、利差价差、ETF 行情、历史序列、债市新闻情绪。当用户问「债券看板/债市概况」「国债收益率曲线」「10Y 中债/国开/美债」「信用利差/中票 AAA」「资金面/DR007」「债市宏观」「债券 ETF 行情」「债市新闻情绪」时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。数据读库优先（库新鲜 <3 日直接读库），盘中价格走实时三级降级。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-bond-dashboard（债券看板）

## 何时使用

- 用户问**债市概况**：「债券看板」「今天债市怎么样」「债市形势总结」
- 用户问**收益率曲线**：「10Y 中债多少」「国开/美债收益率」「收益率曲线形态」「中美利差」
- 用户问**信用债**：「中票 AAA 收益率/利差」「城投债」「信用利差走势」
- 用户问**债市宏观**：「债券看板里的 CPI/PPI/社融」「债市宏观数据」
- 用户问**债券 ETF/资金面**：「TLT/IEF 行情」「DR007」「资金面」
- 用户问**债市情绪**：「债市新闻情绪」「今天债市有什么消息」

数据源：中债官网（到期口径主源）/ tushare / yfinance-腾讯三级降级 → bond_* 落库。

---

## API（Base URL 以配置为准，默认 http://localhost:8000，前缀 /api/v1/composite）

### `GET /bond-overview` — 债市总览（首查这个）
无参。返回：`anchors`（锚点：10Y 中债/国开/中票AAA/美债/DR007 等最新值）、`points`（曲线点序列）、`spreads`（利差）、`summary`（形势总结文本：利率水平/曲线形态/资金面/实际利率/美元等条目）、`macro`（宏观延伸卡）。

### `GET /bond-summary` — 形势总结
无参。返回结构化总结条目列表（每项：title/level/desc/flag 等），覆盖：利率水平、曲线形态、资金面、实际利率、美元、TLT 等维度。

### `GET /bond-curve` — 收益率曲线
| 参数 | 必填 | 说明 |
|------|------|------|
| `curve` | ❌ | cn / us，默认 cn |
| `days` | ❌ | 1 / 30 / 90（主曲线始终取最新；days>1 返回对比窗口），默认 1 |

cn 口径 = 中债官网**到期收益率**（10Y≈1.68 量级）；us 口径 = 美债收益率。返回 `curve`（最新各期限点）+ 对比窗口 + `note`（数据日期/口径标注）。

### `GET /bond-credit-curve` — 信用债收益率曲线
| 参数 | 必填 | 说明 |
|------|------|------|
| `curve` | ❌ | mtn_aaa / mtn_aaplus / mtn_aa / chengtou_aaa，默认 mtn_aaa |
| `days` | ❌ | 兼容入参；主曲线取官网最新 |

信用债到期收益率曲线（中票 AAA/AA+/AA、城投 AAA）。

### `GET /bond-spreads` — 利差/价差族
| 参数 | 必填 | 说明 |
|------|------|------|
| `days` | ❌ | 回溯日历窗口，默认 90，7-400 |

返回中美利差、信用利差、期限利差等最新值与历史。

### `GET /bond-credit-spread-history` — 信用利差历史
| 参数 | 必填 | 说明 |
|------|------|------|
| `curve` | ❌ | mtn_aaa / mtn_aaplus / mtn_aa / chengtou_aaa / cdb，默认 mtn_aaa |
| `term` | ❌ | 1 / 2 / 5 / 10 / 30，默认 10 |
| `days` | ❌ | 回溯天数，默认 250，≤2000 |

纯库查询（bond_curve_credit 长表），30min 缓存。返回利差序列（如中票AAA 10Y 利差 ≈ 40bp 量级）。

### `GET /bond-macro-ext` — 债市宏观延伸
无参。中国 CPI/PPI/社零/固投/M1/社融 最新值卡（问财受限时读 bond_macro_daily 库，如实标注来源与日期）。

### `GET /bond-macro-history` — 宏观延伸历史
| 参数 | 必填 | 说明 |
|------|------|------|
| `indicator` | ❌ | cpi / ppi / iavg / retail / fai / m1 / loan，默认 cpi |
| `limit` | ❌ | 倒序行数，默认 24，≤240 |

### `GET /bond-etf-history` — 债券 ETF 行情历史
| 参数 | 必填 | 说明 |
|------|------|------|
| `symbol` | ❌ | TLT / IEF / SHY / HYG / LQD，默认 TLT |
| `days` | ❌ | 最近交易日条数，默认 250，≤2000 |

### `GET /bond-news-sentiment` — 债市新闻情绪
| 参数 | 必填 | 说明 |
|------|------|------|
| `limit` | ❌ | 条数，默认 30，≤80 |
| `min_abs_score` | ❌ | 最低 |绝对值| 情绪分，默认 0，≤20 |

返回新闻列表 + 情绪分 + 汇总（偏多/偏空/中性）。

---

## 典型问法 → 端点

| 用户问法 | 端点 |
|---------|------|
| 债市整体怎么样/概况/形势 | bond-overview（或 bond-summary） |
| 10Y 中债/国开收益率 | bond-curve?curve=cn |
| 美债收益率/美债曲线 | bond-curve?curve=us |
| 中票 AAA/城投收益率 | bond-credit-curve?curve=mtn_aaa |
| 信用利差/历史走势 | bond-credit-spread-history |
| 中美利差/期限利差 | bond-spreads |
| 债市 CPI/PPI/社融 | bond-macro-ext / bond-macro-history |
| TLT/IEF 等 ETF 走势 | bond-etf-history |
| DR007/资金面 | bond-overview（anchors）或 fin-data-bond-otc |
| 债市新闻/情绪 | bond-news-sentiment |

---

## 注意事项

- **口径**：cn 曲线 = 中债官网**到期收益率**（不是即期）；周末官网 HTML 空时回退上个交易日 xlsx
- **降级链**：日频数据（曲线/信用/宏观）库新鲜 <3 日直接读库；盘中价格（ETF/USDCNY/DXY）三级降级 Yahoo→腾讯→DB 缓存（realtime_quote_cache），全挂才有空——source 字段会标 db_cache 不伪装新鲜
- **已知缺口**：美债期货（ZN/ZB）tushare 无 CBOT 数据；资金面 DR001/R007/OMO 明细待问财额度恢复（DR007 在 overview anchors 有值）
- 锚点参考（2026-08-21）：10Y 中债 1.6839、国开 1.7593、中票AAA 10Y 2.083（利差 39.91bp）、美债 10Y 4.69、DR007 1.4314——仅供口径校准，以端点实时返回为准
- 与 fin-data-rate-bond（国债收益率 Tushare）/ fin-data-rate-money（货币利率）互补：本技能是看板聚合层，原始数据交叉验证用那两个
