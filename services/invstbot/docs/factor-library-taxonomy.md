# myfund 因子库分类与检索

- 版本：v1.0（2026-09-14，阶段 4）
- 目录：`services/invstbot/data/factors/factor_catalog.json`（131 条）
- 代码：`app/factor_catalog.py`（加载 / 检索 / 分组）

因子库自成体系：每条因子有稳定四维分类 + 覆盖标；检索入口统一；工作流按**分组规则**引用，新增因子只要分类正确即自动可达。

---

## 1. 四维分类 + 覆盖标

| 维 | 字段 | 含义 | 取值 |
|---|---|---|---|
| 领域 | `category` | 投资用途大类 | 固定 17 枚举，见下 |
| 细类 | `subcategory` | 领域内分层 | 固定 22 枚举，见下 |
| 语义类型 | `factor_type` | 来源/语义类型（英文） | Value / Growth / Technical / … |
| 档位 | `tier` | 核心程度 | `P0` / `P1` |
| 作用域 | `scope` | 个股或市场 | `stock` / `market`（缺省 `stock`） |
| 覆盖标 | `coverage` | 因子更新频率 | `realtime` / `daily` / `weekly` / `quarterly`（判断不了可空） |

旧字段一律保留：`factor_key` / `display_name` / `display_name_en` / `description` / `description_en` / `aliases` / `aliases_en` / `intent_keywords` / `source` / `sources` / `fallback_source` / `local_fallback` / `enabled` / `as_of_note`。

### 1.1 `category`（17）

技术、动量、资金、股东、质量、价值、成长、热度、黄金、白银、风险、事件、流动性、两融、筹码、预期、规模。

### 1.2 `subcategory`（22）

均线、震荡指标、波动与通道、量价、K线形态类、趋势强度、收益动量、价格位置、资金流、股东行为、估值、质量、成长、市值、情绪与宽度、宏观与商品、风险收益、流动性、两融、筹码、一致预期、事件披露。

### 1.3 `scope`

- `stock`：证券级点查（`factor_insight`）。
- `market`：全市场聚合或商品（黄金/白银/`mkt_*`）。缺省补 `stock`。

### 1.4 `coverage`

按底层数据更新节奏标注，不是「目录文件是否日更」：

- `realtime`：集合竞价等盘中快照。
- `daily`：价量、技术、日频资金/热度、商品。
- `weekly`：质押、调研次数、一致预期等周频披露。
- `quarterly`：财报估值/质量/成长、北向持股、股东户数、业绩预告/快报。

---

## 2. 因子分组

分组定义在 `FACTOR_GROUPS`：`group_key` + 中英文名 + **筛选规则**（`category` / `subcategory` / `tier` / `scope`）。**不写死因子名单**。

引用格式：`factor_group:<group_key>`，例如 `factor_group:tech`。

| group_key | 中文 | 英文 | 筛选规则 |
|---|---|---|---|
| tech | 技术 | Technical | category=技术 |
| momentum | 动量 | Momentum | category=动量 |
| flow | 资金 | Capital Flow | category=资金 |
| holder | 股东 | Holder | category=股东 |
| quality | 质量 | Quality | category=质量 |
| value | 价值 | Value | category=价值 |
| growth | 成长 | Growth | category=成长 |
| heat | 热度 | Heat | category=热度 |
| gold | 黄金 | Gold | category=黄金 |
| silver | 白银 | Silver | category=白银 |
| risk | 风险 | Risk | category=风险 |
| event | 事件 | Event | category=事件 |
| liquidity | 流动性 | Liquidity | category=流动性 |
| margin | 两融 | Margin | category=两融 |
| chips | 筹码 | Chips | category=筹码 |
| consensus | 预期 | Consensus | category=预期 |
| size | 规模 | Size | category=规模 |
| p0 | 核心P0 | Core P0 | tier=P0 |
| fundamental | 基本面 | Fundamental | category∈{价值,质量,成长} |
| commodity | 商品 | Commodity | category∈{黄金,白银} |
| market | 市场级 | Market-wide | scope=market |
| ma | 均线 | Moving Average | subcategory=均线 |
| oscillator | 震荡指标 | Oscillator | subcategory=震荡指标 |
| vol_channel | 波动与通道 | Volatility & Channel | subcategory=波动与通道 |
| price_volume | 量价 | Price-Volume | subcategory=量价 |
| candlestick | K线形态 | Candlestick Pattern | subcategory=K线形态类 |
| breadth | 情绪与宽度 | Breadth & Sentiment | subcategory=情绪与宽度 |
| macro_commodity | 宏观与商品 | Macro & Commodity | subcategory=宏观与商品 |

```python
from app.factor_catalog import resolve_factor_group, list_factor_groups

list_factor_groups()
resolve_factor_group("factor_group:tech")   # 全部 category=技术 的启用因子
resolve_factor_group("p0")                  # 也接受裸 group_key
```

新增一条 `category=技术` 的因子后，`factor_group:tech` 自动包含它，无需改分组名单或工具白名单。

---

## 3. 检索入口

纯函数：`app.factor_catalog.search_factors(...)`。

管理接口：`GET /api/admin/factors` 增加同名 query 参数；旧的 `source` / `type` / `enabled` 行为保留；未知 query 参数忽略。

### 3.1 过滤参数

| 参数 | 作用 |
|---|---|
| `q` | 中英文模糊：key / 中文名 / 英文名 / 别名 / 描述 |
| `factor_key` | 按 key 子串 |
| `display_name` / `display_name_en` | 中/英文名 |
| `alias` / `alias_en` | 中/英文别名 |
| `category` / `subcategory` | 分类 |
| `scope` / `tier` / `coverage` | 作用域 / 档位 / 覆盖标 |
| `enabled` | 启停 |
| `source` | 来源（含 `sources` 数组） |
| `factor_type`（管理接口别名 `type`） | 语义类型；管理接口仍兼容命中 `category` |
| `page` / `page_size` | 分页（未传则返回全量，兼容旧客户端） |

排序（`q` 命中时）：精确 key > 中文名 > 英文名 > 别名 > 描述；同分先 P0 再 `factor_key`。无 `q` 时按档位 + key。

`factor_lookup` / `resolve_factor_requests` / `detect_factor_intent` / `extract_factor_mentions` **行为不变**，仍走精确/意图召回，不走模糊检索。

### 3.2 调用示例

```python
from app.factor_catalog import search_factors

search_factors(q="EP")
search_factors(q="rsi")                          # rsi 精确 key 排在 pro_rsi_* 前
search_factors(category="价值")
search_factors(subcategory="均线", page=1, page_size=10)
```

```http
GET /api/admin/factors?q=EP&category=价值
GET /api/admin/factors?category=技术&page=2&page_size=10
GET /api/admin/factors?source=tushare&type=Risk&enabled=true
```

---

## 4. 工作流引用

在 assignment 的 `objective` / `public_label` / `required_dimensions` / `named_dimensions` / `suggested_tools` 里写 `factor_group:tech`（或其它 group_key）。

- `automation_policy.assignment_factor_group_keys` 抽出分组 key。
- `_child_tools_for_assignment` 见到分组引用后挂上 `factor_insight` / `factor_screen`，**仍受 `factor_reading` 开关与原关键词挂载矩阵约束**：新闻、行情、基金、K 线、资金流等无关 assignment 不会仅因本次改动挂上因子重工具。
- `_child_assignment_directives` 把该组**当前**成员 key 写进子代理提示（按分类动态解析，截断预览）。

`factor_screen` 的 query 也接受 `factor_group:size`：组成员为 1 则直接排序；多于 1 则返回候选让调用方点名。建议列表改为解析 `p0` 组，不再手写因子白名单。

```python
# assignment 示例
{
  "objective": "检查组合",
  "named_dimensions": ["factor_group:fundamental"],
  "suggested_tools": ["factor_insight"]
}
```
