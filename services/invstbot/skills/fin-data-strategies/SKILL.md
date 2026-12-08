---
name: fin-data-strategies
description: 查询本地金融数据库的策略层观察池（机构共识、人气+资金共振、题材龙头、情绪强度、快讯驱动、行业龙头多源共振）。当用户问某日策略、观察池、机构净买前N、人气与资金共振、题材龙头、涨停异动解读池、快讯驱动标的、行业龙头综合评分时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。策略结果仅作观察池，不构成投资建议。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-strategies（策略观察池）

## 何时使用

- 用户提到 **策略 / 观察池 / 机构共识 / 机构净买入前N / 人气+资金共振 / 题材龙头 / 情绪强度 / 涨停异动池 / 快讯驱动 / 行业龙头多源共振**，并希望：按某日获取组合筛选后的标的列表（非单数据源原始列表）。

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### `GET /api/v1/strategies` — 策略列表

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `_none` | - | ❌ | 无参数 |

返回 **6 个策略**的 id、name、desc。

### `GET /api/v1/strategies/org_consensus` — 机构共识

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` | string | ✅ | 日期，格式 YYYY-MM-DD |
| `top` | int | ❌ | 返回前 N 条，默认 50 |

### `GET /api/v1/strategies/popular_org` — 人气+资金共振

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` | string | ✅ | 日期，格式 YYYY-MM-DD |
| `top_popular` | int | ❌ | 人气池前 N，默认 50 |
| `top_org` | int | ❌ | 机构池前 N，默认 100 |

### `GET /api/v1/strategies/topic_leaders` — 题材龙头

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` | string | ✅ | 日期，格式 YYYY-MM-DD |
| `max_topics` | int | ❌ | 最大题材数，默认 30 |
| `stocks_per_topic` | int | ❌ | 每题材股票数，默认 5 |

### `GET /api/v1/strategies/emo_strength` — 情绪强度

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` | string | ✅ | 日期，格式 YYYY-MM-DD |
| `limit` | int | ❌ | 返回条数上限 |

### `GET /api/v1/strategies/flash_driven` — 快讯驱动

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` | string | ✅ | 日期，格式 YYYY-MM-DD |
| `keywords` | string | ❌ | 关键词，逗号分隔，如 `利好,涨停` |
| `max_flashes` | int | ❌ | 最大快讯数 |
| `max_stocks_per_topic` | int | ❌ | 每题材最大股票数 |

### `GET /api/v1/strategies/industry_leader_consensus` — 行业龙头多源共振

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` | string | ✅ | 日期，格式 YYYY-MM-DD |
| `industry` | string | ❌ | 行业 code，如 `IND_XXX` |
| `listing` | string | ❌ | CN / HK / US |
| `top_org` / `top_kline` | int | ❌ | 机构净买 / 红K排行取前 N |
| `limit` | int | ❌ | 返回条数上限，默认 100 |

逻辑：在 **industry_leaders 池**（见 **fin-data-industry-leaders**）基础上叠加机构净买 / 红K线 / 涨停池三路信号，输出综合评分排序。

---

## 步骤

1. 解析日期 → `date`（必填，YYYY-MM-DD）；若用户指定「前N条/前几名」→ 对应策略的 `top` 或 `max_topics` 等参数。
2. 若用户未指定具体策略：先调用 `GET /api/v1/strategies` 列出策略，再按用户措辞选择 1 个策略调用：
   - 「机构在买什么」→ `org_consensus`
   - 「人气高且机构也在买」→ `popular_org`
   - 「题材龙头」→ `topic_leaders`
   - 「涨停且有解读」→ `emo_strength`
   - 「快讯/消息驱动」→ `flash_driven`
   - 「行业龙头 + 多源共振 / 龙头综合评分」→ `industry_leader_consensus`（先确认 fin-data-industry-leaders 池里相关行业有数据）
3. 用 HTTP 工具请求对应策略接口，对返回的 `items` 做摘要（日期、策略名、条数、前几条标的）；无数据时明确告知，禁止编造。
4. 若接口返回 `{"error": ...}`，检查日期格式是否为 YYYY-MM-DD，并确认 fin-data 服务运行正常。

---

## 与其他技能协作

- `industry_leader_consensus` 需要 **fin-data-industry-leaders** 池已有对应行业条目，否则结果为空。
- 策略结果若需落入**模拟盘**持仓追踪，请走 **fin-data-paper-trade**（当前仅 `low-position-pick v3.2.1` 挂入，其他策略暂未接入模拟盘）。
