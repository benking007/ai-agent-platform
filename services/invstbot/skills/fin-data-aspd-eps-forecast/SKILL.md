---
name: fin-data-aspd-eps-forecast
description: 查询 A 股个股「同花顺机构一致预期 EPS」未来 1-3 年（年度 + 预测机构数 + 最小 / 均值 / 最大 + 行业平均）。数据源 basic.10jqka.com.cn 个股 worth 页面（GBK HTML），免 key。**Tushare 没有同花顺一致预期接口**，本接口是补缺。当用户问「茅台 2026 年一致预期 EPS」「机构对某股的盈利预测」「前向 PE 怎么算」时使用。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-aspd-eps-forecast（A 股同花顺机构一致预期 EPS）

## 何时使用

- 用户问 **某股未来 1-3 年的预期 EPS / 净利**
- 用户算 **前向 PE / PEG / PE 消化时间**（用 `当前股价 / eps_avg`）
- 用户想看 **机构覆盖度**（n_institutions < 3 时要谨慎）
- **不**用于美股 / 港股（仅 A 股）
- **不**用于历史 EPS（用 `fin-data-fina-indicator`）
- 单独研报里的 EPS 预测请用 `fin-data-aspd-research`（带机构名 + 评级）

## API

```
GET /api/v1/aspd/eps-forecast?code=<6位>
```

### 参数

| 参数 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `code` | string | — | A 股代码 6 位 |

### 返回

```json
{
  "code": "688017",
  "count": 3,
  "records": [
    {"year": 2026, "n_institutions": 13,
     "eps_min": 0.94, "eps_avg": 1.06, "eps_max": 1.15,
     "industry_avg": 1.13},
    {"year": 2027, "n_institutions": 13, "eps_avg": 1.54, ...},
    {"year": 2028, "n_institutions": 12, "eps_avg": 2.15, ...}
  ]
}
```

`eps_avg` 即一致预期 EPS。**单位 = 元/股**。

### 字段

| 字段 | 含义 |
|---|---|
| `year` | 预测年度 |
| `n_institutions` | 参与预测的机构数 |
| `eps_min` / `eps_avg` / `eps_max` | 预测最小 / 均值 / 最大 EPS（元/股）|
| `industry_avg` | 行业平均 EPS（同年度） |

### 错误

| HTTP | error | 含义 |
|---|---|---|
| 400 | `bad_code` | code 不是 6 位数字 |
| 503 | `upstream_unavailable` | 同花顺接口失败（HTML 结构变了 / 风控） |

`count=0` 不算错——很多新股 / 偏门股 / 退市股没机构覆盖。

## 步骤

1. 解析用户给的股票代码（6 位）
2. 调本接口拿 1-3 年预期 EPS
3. 如果 `count=0`，告诉用户「该股暂无机构一致预期覆盖」
4. 如果用户问前向 PE：
   - 先用 `fin-data-realtime-quotes` 拿当前股价 `p`（**若环境提供妙想 MCP 且 `mx_data` 工具存在则可用，否则略过**）
   - `forward_pe = p / records[0].eps_avg`
5. **机构数 < 3** 时一定要提示：「机构覆盖较少，预期可信度有限」

## 估值计算公式（参考）

```python
# 前向 PE
forward_pe = current_price / eps_avg

# CAGR（用 records[0] → records[-1]）
cagr = (last_eps / first_eps) ** (1 / years) - 1

# PE 消化时间（当前 PE 消化到目标 PE 30x 需多少年）
import math
if current_pe > 30 and cagr > 0:
    years = math.log(current_pe / 30) / math.log(1 + cagr)
```

## 限制

- 同花顺页面结构偶发改版（HTML 表格列名），fin-data 已尝试容错，找不到目标表则返回空
- 不含 PB / 净利预期（只有 EPS）— 这些需要 iwencai（Week 3 提供）
- GBK 编码，pandas.read_html 解析，每次请求 ~150 KB 网络 IO
