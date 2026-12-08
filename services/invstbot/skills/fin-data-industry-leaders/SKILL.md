---
name: fin-data-industry-leaders
description: 维护与查询「行业龙头池」。支持行业大类（IND_*）与个股龙头条目（tier/tag/score）的 CRUD、按股票反查所属行业池、导入导出、变更差异与历史轨迹、自动候选池推荐与龙头共识回测。适用于用户问「某行业的龙头有哪些」「某只股票是谁家的龙头」「龙头池最近怎么变的」「近期自动候选有哪些」「指定区间龙头池的共识/回测」等。需本机 fin-data 服务已启动。API 根地址默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-industry-leaders（行业龙头池）

## 何时使用

当用户的提问涉及「行业 → 龙头股」体系时，优先使用本技能：

- 问 **某行业的龙头股有哪些**、想看某个 `IND_*` 大类/子类下登记了哪些 leader
- 问 **某只股票属于哪些行业龙头池**（一股多池）
- 问 **龙头池最近有哪些新增/剔除/降级**（diff / history）
- 需要 **导出/备份龙头池** 或 **从数据源快照批量导入**
- 想跑 **自动候选池推荐**（根据事件累计评分筛选）
- 想跑 **龙头共识回测**（指定日期区间对龙头池表现打分）
- 维护侧：**新增行业大类 / 新增一只龙头 / 修改 tier/tag/score / 软下线**

典型问法：

- 「半导体行业的龙头都有谁？」
- 「002092（中泰化学）现在在哪些龙头池里？」
- 「这周龙头池加了哪些、剔了哪些？」
- 「最近自动候选池里有什么股票？」
- 「把光伏龙头池导出来给我看看」
- 「2026-04-01 到 2026-04-21 龙头池的共识表现怎么样？」

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### `GET /api/v1/industry-leaders/categories` — 列出行业大类

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `level` | int | ❌ | 1 只看一级大类；2 看子类 |
| `parent_code` | string | ❌ | 父级行业 code，如 `IND_AE` |

返回：`{ "industries": [ { "id","code","name","parent_code","level","source","description","created_at","updated_at" }, ... ] }`。目前全库 **约 290 个行业分类**，代码前缀统一用 `IND_*`。

### `GET /api/v1/industry-leaders/categories/{code}` — 获取单个行业详情

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `code` | string | ✅ | path 参数，行业 code，如 `IND_AI` |
| `recursive` | int | ❌ | 是否递归返回子类 |
| `listing` | string | ❌ | CN / HK / US |

### `POST /api/v1/industry-leaders/categories` — 新增行业大类

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `code` | string | ✅ | body 字段，形如 `IND_XXX` |
| `name` | string | ✅ | body 字段，中文名 |
| `parent_code` | string | ❌ | 父级 code |
| `level` / `source` / `description` | int/string | ❌ | `level` 默认 1；`source` 默认 manual |

### `GET /api/v1/industry-leaders/leaders` — 列出龙头

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `industry` | string | ❌ | 行业 code，如 `IND_SEMI` |
| `tier` | int | ❌ | 1 绝对龙头 / 2 主力 / 3 候选 |
| `tag` | string | ❌ | absolute / candidate / 自定义 |
| `listing` | string | ❌ | CN / HK / US |
| `active` | int | ❌ | 默认 1；传 0 可看已软删除 |
| `limit` / `offset` | int | ❌ | 分页；`limit` 默认 200 |
返回：`{ "count", "items": [ { "id","industry_code","stock_code","stock_name","listing","tier","tag","source","reason","score","start_date","end_date","extra_json","created_at","updated_at" } ] }`

### `GET /api/v1/industry-leaders/by-stock/{stock_code}` — 按股票反查（一股多池）

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `stock_code` | string | ✅ | path 参数，股票代码 |
| `active` | int | ❌ | 默认 1 |
| `listing` | string | ❌ | 默认 CN |
返回：`{ "stock_code", "count", "items":[...] }`，每条附加 `industry_name` / `industry_level`

### `POST /api/v1/industry-leaders/leaders` — 新增龙头条目

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `industry_code` / `stock_code` / `stock_name` | string | ✅ | body 字段 |
| `listing` | string | ❌ | 默认 CN |
| `tier` | int | ❌ | 默认 3 |
| `tag` / `source` | string | ❌ | 默认 candidate / manual |
| `reason` / `score` / `start_date` / `end_date` / `extra_json` | string/number/object | ❌ | 可选补充字段 |

#### 4）更新 / 下线
- `PATCH /api/v1/industry-leaders/leaders/{leader_id}`：部分字段更新（tier/tag/score/reason/end_date 等）
- `DELETE /api/v1/industry-leaders/leaders/{leader_id}`：软删除（写 `end_date`）

#### 5）变更历史
- `GET /api/v1/industry-leaders/leaders/{leader_id}/history?limit=100`
- 返回每一次 `added / updated / removed` 的前后值（`from_value` / `to_value` 为 JSON 字符串）

#### 6）两期差异
- `GET /api/v1/industry-leaders/leaders/diff?from=2026-04-10&to=2026-04-21`
- 可加 `industry` / `listing` 过滤
- 返回两个日期之间「新增 / 剔除 / 变更」的三段列表

---

### C. 运维：导入导出

#### 导出
- `GET /api/v1/industry-leaders/export`
- 参数：
  - `fmt=json`（默认；可扩展其他格式）
  - `active=1`（默认只导出未下线）
- 返回：`{ "industries":[...], "leaders":[...], "active_only": true/false }`

#### 批量导入（从某个数据源/日期的快照）
- `POST /api/v1/industry-leaders/import?source=all&date=YYYY-MM-DD`
- `source=all` 时导入所有对齐来源；指定具体 source 则只导该源
- `date` 必填

---

### D. 自动候选池与回测

#### 1）自动候选池建议
- `GET /api/v1/industry-leaders/auto-pool/suggest`
- 参数：
  - `min_score=60.0`（默认）：最低评分门槛
  - `min_events=3`（默认）：最少触发事件数
- 返回：`{ "total_in_auto_pool", "suggested", "items":[...] }`
- 用途：系统根据事件累计评分筛出"可能适合晋升/纳入龙头池"的股票，供人工审核

#### 2）龙头共识回测
- `GET /api/v1/industry-leaders/backtest/consensus`
- 参数：
  - `start=YYYY-MM-DD`（必填）、`end=YYYY-MM-DD`（必填）
  - `industry`（可选）：限定行业
  - `listing`（可选）
  - `top=20`（默认）：保留排名前 N
  - `watch`（可选）：观察池标签
  - `summary=0|1`：是否只返回汇总
- 用途：对指定区间内的龙头池做共识强度/表现回测

---

## 操作步骤（Agent 使用）

1. **意图识别**：
   - 问某只股票 → `by-stock/{code}`
   - 问某行业龙头清单 → `leaders?industry=IND_XXX`
   - 问近期变化 → `leaders/diff?from=...&to=...` 或单条 `history`
   - 问"有什么可以加入龙头池的" → `auto-pool/suggest`
   - 问区间表现 → `backtest/consensus`
2. **过滤建议**：默认 `active=1` + `listing=CN`（A 股场景），港/美股再切 listing。
3. **展示**：返回清单时**优先列出** `stock_code / stock_name / industry_code / tier / tag / reason / score`；大量条目时按 `tier` 升序 + `score` 降序排列。
4. **数据声明**：industry_leaders 池为**人工维护+自动候选**的混合结果，回答时注明 `source / updated_at / tier`。
5. **不编造**：池中没有的行业/个股，直接说明"未在龙头池登记"；不要臆造 code。

---

## 与其他 fin-data-* 技能的关系

- 本技能是「**基础数据层**」。**策略层**的 `industry_leader_consensus`（在 **fin-data-strategies**）会基于本池叠加机构净买 / 红K线 / 涨停池信号做综合评分。
- 当用户问"龙头里谁今天/这周最强"时，应该**先用本技能取池**，再切到 **fin-data-strategies** 的 `industry_leader_consensus` 做叠加打分，不要用本技能单独作价量分析。

---

## 已知问题 / 注意事项

- `industry_leader_consensus` 策略接口在 2026-04-21 探测时存在 SQL 语法异常（`date` 参数被截断）。在修复前，若该策略返回 `error`，请回退到：手工拉 `leaders` 清单 + 分别查 `fin-data-org-trade` / `fin-data-kline` 做人工叠加。
- 导入接口 `import` 目前以 `date` 必填，注意日期格式 `YYYY-MM-DD`。
- `leaders/diff` 的参数名 `from` 在部分客户端需转义，建议 URL 直写 `?from=...&to=...`。

---

## 前置条件

- fin-data 服务运行（`http://localhost:8000/health` 返回 `ok`）。
- API 根地址默认 `http://localhost:8000`，可通过环境变量 `FIN_DATA_BASE_URL` 配置。

---

**技能版本**: v1.0  
**创建日期**: 2026-04-21  
**数据状态（探测时）**: 行业大类约 290 个，leaders 池首批条目已录入（以 IND_CYC_* / IND_SEMI / IND_AI 等为主）。
