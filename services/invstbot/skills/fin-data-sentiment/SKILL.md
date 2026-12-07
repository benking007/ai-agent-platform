---
name: fin-data-sentiment
description: 查询市场情绪分析结果。提供完整五因子情绪分析、轻量操作建议、因子明细、市场快照、最新可视化报告，以及手动刷新分析。适用于用户询问市场情绪、仓位建议、题材热度、涨跌停结构、情绪报告时。需本机 fin-data 服务已启动。API 根地址默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-sentiment（市场情绪分析）

## 何时使用

当用户有以下类型需求时，优先使用本技能：

- 问 **当前市场情绪怎么样**
- 问 **今天该持有、加仓、减仓还是观望**
- 问 **五因子情绪分析结果**
- 问 **最近一次情绪分析中的市场快照**
- 问 **最新 HTML 情绪报告**
- 问 **刷新一次市场情绪分析**

典型问法：

- 「现在市场情绪如何？」
- 「给我一个今天的操作建议」
- 「五因子情绪评分分别是多少？」
- 「把最新市场情绪报告给我」
- 「帮我刷新一次情绪分析」

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### `GET /api/v1/sentiment/analysis` — 完整情绪分析

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `_none` | - | ❌ | 无参数 |

用途：返回完整结果，包含：
  - 综合评分 `composite_score`
  - 情绪等级 `level`
  - 操作建议 `advice`
  - 五因子明细 `factors`
  - 动态提示 `dynamic_tips`
  - 分布信息 `distribution`
  - 关键词 `keywords`

### `GET /api/v1/sentiment/advice` — 轻量操作建议

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `_none` | - | ❌ | 无参数 |

用途：快速返回“该怎么做”，适合用户只关心结论时使用。

### `GET /api/v1/sentiment/factors` — 五因子明细

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `_none` | - | ❌ | 无参数 |

用途：查看五因子分数与权重。
- 当前已验证的五因子包括：
  - `text_sentiment` 文本/社区情绪
  - `fund_flow` 资金面
  - `market_breadth` 市场面
  - `technical` 技术面
  - `emotion_strength` 情绪强度

### `GET /api/v1/sentiment/market` — 市场快照

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `_none` | - | ❌ | 无参数 |

用途：查看最近一次分析时的大盘与市场结构快照。
- 当前已验证返回包括：
  - 主要指数 `index_quotes`
  - 涨跌停结构 `limit_stats`
  - 北向/上涨下跌家数 `north_fund`

### `GET /api/v1/sentiment/report/latest` — 最新报告信息

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `_none` | - | ❌ | 无参数 |

用途：获取最新 HTML 可视化报告信息。
- 当前已验证返回包括：
  - `report_filename`
  - `download_url`
  - `composite_score`
  - `level`

### `GET /api/v1/sentiment/report/download/{filename}` — 下载 HTML 报告

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `filename` | string | ✅ | path 参数，优先从 `/report/latest` 返回中获取 |

用途：下载具体 HTML 报告文件。
- 注意：`filename` 应优先从 `/report/latest` 的返回中获取。

### `POST /api/v1/sentiment/refresh` — 手动刷新分析

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `_none` | - | ❌ | 无参数 |

用途：手动触发一次新的情绪分析。
- 注意：
  - 该接口耗时约 20–30 秒
  - **无需 Cookie**（社区文本=东方财富股吧/基金吧 + 同花顺快讯）
  - 若用户只是查询结果，优先读现有分析结果，不要默认触发刷新

---

## 已实际验证的响应结构摘要

### `/api/v1/sentiment/analysis`
已实际测试可用，示例字段包括：

- `_meta.cached`
- `_meta.generated_at`
- `_meta.warning`
- `composite_score`
- `level`
- `advice.action`
- `advice.direction`
- `advice.risk`
- `advice.confidence`
- `advice.reasoning`
- `advice.tips`
- `factors.*.score`
- `factors.*.weight`
- `dynamic_tips`
- `distribution`
- `keywords`

### `/api/v1/sentiment/advice`
已实际测试可用，示例字段包括：

- `composite_score`
- `level`
- `action`
- `direction`
- `signal_icon`
- `risk`
- `confidence`
- `reasoning`
- `tips`
- `dynamic_tips`

### `/api/v1/sentiment/factors`
已实际测试可用，返回 `composite_score + factors`。

### `/api/v1/sentiment/market`
已实际测试可用，返回：

- `market_summary.index_quotes`
- `market_summary.limit_stats`
- `market_summary.north_fund`

### `/api/v1/sentiment/report/latest`
已实际测试可用，返回：

- `report_filename`
- `download_url`
- `composite_score`
- `level`

### `/api/v1/sentiment/report/download/{filename}`
已实际测试可用，返回 HTML 内容。

---

## 使用步骤

### 场景 A：用户问“市场情绪怎么样”
1. 调用：`GET /api/v1/sentiment/analysis`
2. 优先摘要以下信息：
   - 综合评分 `composite_score`
   - 情绪等级 `level`
   - 操作建议 `advice.action / direction`
   - 主要原因 `advice.reasoning`
   - 2~4 条 `dynamic_tips`
3. 若 `_meta.warning` 提示缓存过期，应明确告知用户“结果来自最近一次分析，可能不是秒级最新”。

### 场景 B：用户只问“给个建议”
1. 调用：`GET /api/v1/sentiment/advice`
2. 简明返回：
   - 当前等级
   - 建议动作
   - 风险级别
   - 置信度
   - 关键提示

### 场景 C：用户问“为什么是这个判断”
1. 先调：`GET /api/v1/sentiment/factors`
2. 解释五因子中得分较高和较低的部分
3. 若需要补充结论，再结合 `/api/v1/sentiment/analysis`

### 场景 D：用户问“市场快照/盘面结构”
1. 调用：`GET /api/v1/sentiment/market`
2. 摘要：
   - 上证/深成指/创业板等主要指数涨跌幅
   - 涨停/跌停数量
   - 最高连板
   - 上涨/下跌家数

### 场景 E：用户问“最新报告”
1. 先调用：`GET /api/v1/sentiment/report/latest`
2. 将 `report_filename` 与 `download_url` 告知用户
3. 如用户明确需要报告文件，再请求下载接口

### 场景 F：用户明确要求“刷新一次”
1. 调用：`POST /api/v1/sentiment/refresh`（无需 cookie）
2. 提醒用户该操作约 20–30 秒，且属于主动刷新

---

## 输出建议

### 推荐摘要格式 1：完整结论型
- 市场情绪：偏多 / 中性 / 偏空
- 综合评分：0.xx
- 操作建议：持股待涨 / 观望 / 减仓防守 等
- 原因：一句话解释
- 补充：2~3 条动态提示

### 推荐摘要格式 2：因子拆解型
- 文本情绪：x.xx
- 资金面：x.xx
- 市场面：x.xx
- 技术面：x.xx
- 情绪强度：x.xx
- 结论：综合偏多/偏空

### 推荐摘要格式 3：市场快照型
- 上证指数：xxx，涨跌幅 x%
- 深证成指：xxx，涨跌幅 x%
- 创业板指：xxx，涨跌幅 x%
- 涨停/跌停：x / x
- 上涨/下跌家数：x / x
- 市场判断：一句话总结

---

## 注意事项

1. **不要把缓存结果当成实时秒级结果**
   - 如果 `_meta.warning` 提到“缓存已过期”，必须提示用户结果可能滞后。

2. **不要默认触发 refresh**
   - 刷新耗时长；普通查询不应自动刷新。

2.1 **不要再提及雪球 Cookie / mock 社区数据**
   - 雪球依赖与 mock 降级已移除；若 `_meta` 无 `is_mock` 属正常。

3. **下载报告前先拿 filename**
   - 应优先调用 `/report/latest` 获取 `report_filename`，避免猜文件名。

4. **只消费接口，不自行推导不存在的字段**
   - 摘要时只基于实际返回字段。

5. **若服务返回 404/503/超时**
   - 明确告知“市场情绪分析服务当前不可用”，不要编造分析结论。

---

## 与其他 fin-data 技能的关系

- 若用户重点问 **实时指数/个股价格** → 优先用 `fin-data-realtime-quotes`
- 若用户重点问 **选股机会/策略筛选** → 优先用 `fin-data-realtime-conditions` 或 `fin-data-strategies`
- 若用户重点问 **今天市场情绪、风险偏好、仓位建议** → 优先用 `fin-data-sentiment`

---

## 当前验证状态

- `GET /api/v1/sentiment/analysis` ✅ 已测试
- `GET /api/v1/sentiment/advice` ✅ 已测试
- `GET /api/v1/sentiment/factors` ✅ 已测试
- `GET /api/v1/sentiment/market` ✅ 已测试
- `GET /api/v1/sentiment/report/latest` ✅ 已测试
- `GET /api/v1/sentiment/report/download/{filename}` ✅ 已测试
- `POST /api/v1/sentiment/refresh` ✅ 无需 cookie（股吧/基金吧/快讯）
