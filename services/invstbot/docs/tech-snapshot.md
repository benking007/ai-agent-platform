# 技术指标快照（tech_snapshot）

画布「脚本 / 监听源」节点选择 `tech_snapshot`，填入 `symbol`，再选择输出字段、
操作符与阈值。脚本库自动读取同名 JSON 元数据，无需额外注册。

```sh
FIN_DATA_BASE_URL=http://127.0.0.1:8000 python3 templates/task_scripts/tech_snapshot.py \
  --task-id 0 --params '{"symbol":"600519.SH","market":"A","days":120}'
```

参数遵循 `_common.py`：支持 `--params` JSON 和多次 `--param key=value`。
`symbol` 必填；`market` 默认 A，可选 A/HK/US；`days` 默认 120，表示最近交易日根数。
stdout 仅一行 `{"ok":true,"data":{...}}`，data 固定 39 个扁平字段；
参数错误返回 `ok:false`。取数异常仅在 stderr 记录端点与异常类型，不输出凭据。

## 数据时点与降级

- 仅通过 HTTP 读取 fin-data。根地址优先 `MYFUND_FIN_DATA_BASE`，其次
  `FIN_DATA_BASE_URL`，默认 `http://127.0.0.1:8000`；无需 tasksdk、数据库凭据或任务快照。
- 日线：`/api/v1/tushare/{stock|hk|us}/quote/daily`，传 `ts_code` 与 `limit=days`。
  按交易日期去重、升序排序；全部使用不复权价格，`adj=none`，与实时原始报价同口径。
- 实时：A 股 `/api/v1/realtime/quotes?symbols=sh600519`；港美股
  `/api/v1/web/quote?symbol=...&market=HK|US`。正的有限实时报价优先；
  若报价日期早于最新日线日期，则回退日线，防止旧缓存覆盖新收盘。
- `as_of` 是 **last 的数据时点**：实时报价保留 ISO 8601 时间及时区；
  日线仅提供日期时输出 ISO 日期，不捏造时分秒；上游未提供报价时间时为 null。
  技术指标始终来自最新可用日线，不把实时 last 拼成未完成日 K；因此盘中价与日线可能跨日。
- daily-basic：仅 A 股请求 `/api/v1/tushare/stock/daily-basic?ts_code=...&limit=3`，
  按日期取最新记录，原样映射六个字段；其日期与日线日期均在 stderr 标明。
  港美股不请求 A 股 daily-basic，其六个字段均为 null。
- 独立请求并发执行，单请求超时 8 秒；任一源失败不影响其他源。历史不足或窗口遇到缺失/
  非有限值时，相应指标及依赖状态为 null，不以 `none` 冒充已验证的无交叉。
  全部取数失败仍输出固定字段，价格与指标为 null，`price_source=daily` 表示回退路径。

## 指标与实现对应

| 类别 / 字段 | 实现口径 |
|---|---|
| 价格 `last/prev_close/change_percent/price_source` | `snapshot()` 优先实时，失败回退最近日线 close/pre_close/pct_chg；涨幅缺失且昨收非零时算 `(last/prev_close-1)*100`。 |
| MA `ma5/10/20/60` | `indicators()` → `mean()`，最新 N 根 close 的简单平均，包含最近一根。 |
| `ma_align` | 严格 MA5>MA10>MA20 为 golden；严格反向为 bear；相等或交错为 mixed。 |
| `price_vs_ma20` | last>MA20 为 above，否则 below（相等归 below）。 |
| `ma5_cross_ma20` | `cross()` 比较前一根和最近一根 MA5/MA20；前一根≤且当前>为 golden，前一根≥且当前<为 dead，其他为 none；至少 21 根。 |
| 量能 `vol/vol_ma5/vol_ratio_5d/vol_state` | 最新日线 vol；包含最新日线的 5 根均量；二者之比；≥1.5 heavy、≤0.7 light、其余 normal。均量为零时比值和状态 null。A 股上游 vol 为手；港美股上游股数除以 100，统一为 100 股单位，**港股不是交易所规定的每手股数**。 |
| MACD | `ema()` 的 α=2/(N+1)，首个 close 初始化 EMA12/EMA26，DIF=EMA12−EMA26；DEA 为所有 DIF 的 EMA9，初始 DIF=0；hist=2×(DIF−DEA)。DIF 至少 26 根，DEA/hist 至少 34 根，交叉至少 35 根；`cross()` 判最近一根。 |
| KDJ | 连续有效 high/low/close 的 RSV9=`100*(close-LLV9)/(HHV9-LLV9)`；第 9 根开始递推，K、D 初始均 50，K=(2K前+RSV)/3、D=(2D前+K)/3、J=3K−2D；高低相等时 RSV=50。`cross()` 比较 K/D，交叉至少 10 根。 |
| RSI `rsi6/rsi14` | `rsi()` 用前 N 个价格差的平均正涨幅/负跌幅绝对值初始化，再按 Wilder `(前值*(N−1)+当期值)/N` 平滑；RSI=100×平均涨幅/(平均涨幅+平均跌幅)。需 N+1 根；全平为 50、只涨为 100、只跌为 0。 |
| BOLL 三轨 | 最新 20 根 close 的均值±2×**总体标准差**（`statistics.pstdev`，ddof=0），中轨=MA20。 |
| `boll_pos/boll_break` | 使用实时优先的 last。恰在中轨为 mid，≥上轨为 upper，≤下轨为 lower，其余 inside；严格>上轨为 up、严格<下轨为 down、其余 none。break 表示当前轨外状态，不要求刚刚穿越；三轨重合时 last=中轨优先为 mid。 |
| 换手率/量比 `turnover_rate/volume_ratio` | 最新 daily-basic 原值，分别为百分数与倍数，不混用自算 `vol_ratio_5d`。 |
| 估值 `pe_ttm/pe/pb/total_mv` | 最新 daily-basic 原值；市盈率/市净率为倍，总市值为万元。 |
| 元信息 `name/as_of/adj` | 名称来自报价（或日线 name）；价格时点见上；统一不复权 `none`。 |

EMA、KDJ、RSI 的递推从本次请求历史开头初始化，因此改变 days 可能轻微改变结果。
没有安装 TA-Lib、NumPy、pandas 等计算库，脚本为纯 Python 标准库实现。

## 验证

固定 OHLC 样本的数值期望由 45 位 Decimal 加权和/总体方差独立计算后固化，
不调用被测指标函数生成预期。覆盖三类交叉、状态边界、窗口不足、零波动/零量、
日线缺失、旧实时缓存回退、港美股路由，以及隔离环境和真实哨兵子进程协议。

```sh
DB_ENGINE=mysql MYFUND_TEST_REMOTE=0 MYFUND_DB_HOST=127.0.0.1 \
MYFUND_DB_PORT=3306 MYFUND_DB_NAME=myfund_test_local ./run_tests.sh \
  tests/test_tech_snapshot.py app/tests/test_script_library_metadata.py \
  app/tests/test_workflow_sentinels.py
```

真实茅台返回保存于 `examples/tech_snapshot_600519_SH.json`，为原始单行脚本输出。
