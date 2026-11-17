# 黄金因子研究：阶段 1 数据基建

本目录独立于 fin-data 服务代码。采集六个全历史序列，生成以 518880 行情日期为索引的研究主表、字段质量与折算核验报告。全部输出限定在本目录；不安装依赖、不启动或重启服务、不执行生产库写入、不提交 Git。

## 运行

已验证 `services/fin_data/.venv/bin/python` 中有 pandas、NumPy、requests、PyMySQL、Ruff。HTTP 采集使用标准库 urllib/csv，清洗使用现有 pandas/NumPy，GLD 只读连接使用现有 PyMySQL。无需安装任何包。

```bash
cd /root/workspace/ai-agent-platform

# 第一步：全历史初次采集；再次执行自动补增量及已识别的缺口
services/fin_data/.venv/bin/python -B services/fin_data/gold_factors/scripts/fetch_data.py

# 第二步：重新生成主表、质量报告及机器可读核验结果
services/fin_data/.venv/bin/python -B services/fin_data/gold_factors/scripts/build_clean.py
```

默认截止日期为北京时间今天。可指定截止日期（支持 YYYYMMDD 或 YYYY-MM-DD）、本地服务地址或单一序列：

```bash
services/fin_data/.venv/bin/python -B services/fin_data/gold_factors/scripts/fetch_data.py \
  --end-date 20260911 --base-url http://localhost:8000

services/fin_data/.venv/bin/python -B services/fin_data/gold_factors/scripts/fetch_data.py \
  --only gld --db-env /etc/fin-data-prod.env
```

已有文件不因指定较早的截止日期而截断；历史重建可将对应 CSV 与 meta 文件一起移到本目录内的备份子目录，再执行采集。`--only` 支持 `etf_share_size etf_daily etf_nav gld au9999 xauusd`。行情内部缺口核验依赖已存在的份额文件，首次应运行完整六序列采集。

脚本输出实测耗时。采集失败经过三次重试后保留此前成功的 raw，记录错误并继续其他序列，进程返回 1。清洗在锚点不通过或采集/完整性错误时返回 1，仍尽可能生成报告；普通阈值标记不导致进程失败。空行情无法构建主表时生成失败报告。

## 数据文件

| 路径 | 内容 |
|---|---|
| `scripts/fetch_data.py` | 六序列采集、缺口补取、去重与元信息 |
| `scripts/build_clean.py` | 对齐、清洗、折算与质量检查 |
| `scripts/test_pipeline.py` | 离线回归测试 |
| `data/raw/etf_share_size.csv` | 518880 份额及规模原始数据 |
| `data/raw/etf_daily.csv` | 518880 未复权 OHLCV 原始数据 |
| `data/raw/etf_nav.csv` | 518880 公布净值原始数据 |
| `data/raw/gld.csv` | GLD 持仓全历史只读快照 |
| `data/raw/au9999.csv` | Au99.99 原始行情，包括源异常字段 |
| `data/raw/xauusd.csv` | XAUUSD.FXCM 原始行情 |
| `data/raw/*.meta.json` | 每个 CSV 对应一份：来源、采集时间、请求窗口、重试、去重统计、SHA256、GLD 库统计 |
| `data/clean/panel.csv` | 对齐主表；保留缺失、填充、来源日期与异常标记 |
| `data/clean/quality_report.md` | 全量质量核验报告、锚点、2013—2015 连续性与完整标记清单 |
| `data/clean/quality_summary.json` | 机器可读行数、区间、缺口、标记、锚点结果 |
| `data/clean/anomaly_flags.csv` | 完整原始历史上的异常事件；含上市前折算候选 |
| `data/clean/missing_dates.csv` | 相对 A 股主日历的原始缺失日期与无效主字段日期 |
| `data/fetch_runs.json` | 所有采集运行的状态与耗时，包括已恢复的历史错误 |
| `data/build_runs.json` | 清洗运行耗时和锚点通过数量 |
| `data/validation.json` | 交付时从空 raw 重采及第二轮运行结果、数据文件一致性 SHA256 |

raw 保留 API/数据库返回字段，仅额外增加统一 ISO `date`；`trade_date`/`nav_date` 原日期仍在。按 `date` 排序并去重，同日净值优先修订标志、较新公告和较完整记录，来源重复与冲突日期记录于 meta。CSV 空字段表示源缺失；不填造数据。

## 研究阶段（阶段 2–5，2026-09-11）

阶段 1 之后的研究脚本与报告（只读本目录数据；口径先写死、不按结果调参；报告在 `data/analysis/`，可复跑重生）：

| 阶段 | 脚本 | 报告 | 结论摘要 |
|---|---|---|---|
| 2 GLD 方法论验证（2005-2026） | `scripts/validate_methodology.py` | `data/analysis/stage2_methodology_report.md` | 顶部滞后支持（合格配对中位 21.5 日）；底部领先被推翻（−11.5 日）；C 固定 0.75 不成立（中位 0.36）；B 两版否决；A 事件效应支持（≠择时） |
| 3 境内四构造（518880，2013-2026） | `scripts/validate_cn_factors.py` | `data/analysis/stage3_cn_report.md` | A 支持（36 事件 +3.90% vs 基准 +2.68%、胜率 66.7%，2022-26 集中）；B 否决（残差版动量换皮）；C 新基准中位 −1.49（下跌段份额反增）；D 半衰期 0.27 日（预警定位） |
| 4 宏观增强 E/F/G/H | `scripts/fetch_macro.py`、`scripts/validate_macro.py` | `data/analysis/stage4_macro_report.md` | E×A 描述性支持（央行主导层 +7.11%/胜率 83% vs 利率主导 +2.13%/60%，与年代混叠）；E×C 样本不足；F 高价差偏弱；G 高金银比偏强；H 观察项（CFTC 仅 3 年） |
| 5 组合规则回测（A+C+D+E，不调参） | `scripts/portfolio_rules.py` | `data/analysis/stage5_portfolio_report.md` | R1 基线全期 2.2722（年化 6.63%）；R2/R3/R3b/R4/R5 均未超 R1；所有规则（含 R1）均未超买入持有 3.6991；R3 回撤最小（11.53%）；结论：事件效应≠择时优势 |

阶段 4 数据采集（宏观/汇率/金银/期货持仓）：

```bash
services/fin_data/.venv/bin/python -B services/fin_data/gold_factors/scripts/fetch_macro.py --end-date 20260911 --base-url http://localhost:8000
services/fin_data/.venv/bin/python -B services/fin_data/gold_factors/scripts/validate_macro.py
services/fin_data/.venv/bin/python -B services/fin_data/gold_factors/scripts/portfolio_rules.py
```

阶段 2/3/4 的完整判定口径与全部分布/分层表见各自报告头部与正文；结论均为描述性统计，不做显著性检验，不构成投资建议。

## 采集口径与完整性

全部 HTTP 请求仅访问 `http://localhost:8000` 的 JSON GET 端点，串行执行，相邻 HTTP 请求完成后至少等待 0.4 秒。网络、HTTP 错误和错误 JSON 响应均为首次尝试加三次重试，退避 1、2、4 秒。

| 序列 | 接口/来源 | 历史起点与策略 |
|---|---|---|
| 518880 份额/规模 | `/api/v1/tushare/etf/share-size` | 从 2013-07-01 查询；实有 2013-07-29 起。每批 500 行倒序，下一批 `end_date=最早日期-1天`，即使不足 500 行也继续至空或达到起点 |
| 518880 行情 | `/api/v1/tushare/etf/daily` | 2013-07-29 起；180 自然日窗口，500 行触顶时二分。接口曾只返回局部缓存的 250 行，并在 2025 年窗口漏 68 个日期，已利用份额日历找出内部缺口并重查 |
| 518880 净值 | `/api/v1/tushare/fund/nav` | 2013-07-18 起；180 日窗口；附加 `market=E` 选择场内基金，避开只补镜像首尾、可能遮蔽内部缺口的服务分支 |
| GLD 持仓 | `gold_etf_holdings_history WHERE product='GLD'` | 配置数据库只读事务；2004-11-18 起，交付时 5,484 行。API 只有 `days<=500` 且没有日期游标，无法凭它拉全历史 |
| Au99.99 | `/api/v1/tushare/spot/gold/daily` | 从 2002-10-01 查询；实际 2002-10-31 起；180 日窗口 |
| 伦敦金 | `/api/v1/tushare/fx/daily` | `XAUUSD.FXCM`，从 2001-09-01 查询；实际 2001-09-09 起；180 日窗口 |

GLD 配置位置已通过 `services/fin_data/core/db_config.py`、`db_inventory.md` 和服务配置确认。默认读取项目 `.env` 与 `/etc/fin-data-prod.env`；显式选择的 DB 配置文件优先于 Shell 的旧凭据。解析引号但不执行 Shell、变量替换或命令，密码不写日志/元信息。

MySQL 连接只执行 `SET SESSION TRANSACTION READ ONLY`、`START TRANSACTION READ ONLY` 和两个 SELECT；COUNT/MIN/MAX 与数据在同一事务读取，最后 rollback/close。脚本不导入服务的数据库初始化或持久化代码。若配置为 SQLite，仅以 `mode=ro&immutable=1` 读取无 WAL 的稳定文件；存在 WAL 则拒绝，防止生成数据库旁文件或读取不一致快照。

幂等策略：校验已有 raw 的 SHA256；可信完整文件从最大日期次日开始补取。份额/行情/净值/沪金/伦敦金缺失的核心字段会逐日重查，国内日历的内部缺口也会重查；不能补到的缺口保留在报告。未完成或校验和被改变的文件重新覆盖请求历史。已有非空历史数值的后续修订不主动重查。每序列拉取成功后原子替换 CSV，失败不覆盖成功快照；元信息单独原子替换，意外中断导致校验和不一致时下一轮重采。

## 清洗与后续使用

- `panel.csv` 主索引是 518880 行情日期。该序列自身缺口为 0 是定义结果；同时使用份额日历交叉检查，不把它宣称为独立的交易所交易日历认证。
- `etf_share_size_total_share` 单位万份，`total_size` 万元，`implied_nav=total_size/total_share` 为元/份；ETF 价格与公布单位净值亦为元/份。Au99.99 为元/克，伦敦金为美元/金衡盎司，GLD 为吨。
- 国内序列同日对齐，不前值填充。非正价格/净值/份额/规模转缺失并保留异常标记；异常 OHLC 保留原始数值且标记，供研究者检查。
- 伦敦金采用 `bid_close`；仅当该字段整列不可用才退回 `close`，报告会说明。`xauusd_source_date` 为 GMT 标签，`effective_date=source_date+1自然日`。GLD 也按次日可用作保守假设。日线没有精确结束和发布时间，这不是完整的时点数据库。
- 海外在完整来源日期序列上执行向后 as-of 匹配，然后映射到 A 股日期，以免丢掉 A 股休市时发布的最新值。`*_filled` 表示有效日期早于主表日期；`*_missing` 表示仍缺值；`*_age_days` 为自有效日期起的自然日数。没有种子值时绝不后向填充。
- Au99.99 的 `pct_change` 已知异常，仅留 raw；主表收益率全部由价格 `pct_change(fill_method=None)` 重算。`*_return` 为小数（0.01=1%），不会跨越空值偷算收益。
- 净值折算候选：`abs((NAV_t/NAV_prev)/(Au_t/Au_prev)-1)>0.03`，以完整净值日期序列计算，覆盖上市前；Au 两端必须有同日原值。不是百分比收益相除。
- 份额单次变化绝对值超过 20% 标记；隐含净值单次变化超过 3%、相对 Au 增长倍数偏离超过 3%、与公布净值偏离超过 1% 分别标记。另检查价格/NAV 变化超过 10%、GLD 持仓超过 20%、关键空值和 OHLC 矛盾。
- `*_flagged`、`suspected_conversion`、`share_jump` 不会自动触发折算或删行。海外异常随真实 `source_date` 传递到填充行；原始历史中主表以前的标记见 `anomaly_flags.csv`。
- `complete_case` 检查六序列主值及规模是否齐全；`research_usable` 进一步排除标记和海外填充行。它不要求稀疏 `net_asset` 非空，也不等于“当日盘中可交易”。净值公告日期另列为 `etf_nav_ann_date`，后续回测还需应用公告可用时间与交易执行滞后。

## 本次发现

全部指定锚点通过。2013—2015 国内主序列无日历缺口；伦敦金原始同日口径有日期标签差异，+1 日后每年仅 1 个主日历日期缺原始观测；海外对齐后的缺口均为 0，填充行仍明确标记。

保留以下源问题和研究候选，未推测或修造：

1. `2013-07-24` **份额折算已确认**（用户核对公告，2026-09-11）：折算比例约 **1 : 0.377745**（份额缩并，单位净值反向放大——`unit_nav` 由 1.006 跳至 2.687，×2.671 ≈ 1/0.377745，余差为当日金价变动；累计/复权净值连续，无分红影响）。**使用注意**：份额数据自 2013-07-29 起已是折算后口径；`unit_nav` 序列在折算日断裂，收益率一律用 `adj_nav`（或对折算前 `unit_nav` 按比例还原）。`2013-07-30/31` 份额下降超过 20% 属上市初期赎回潮（待公告进一步确认）。
2. Au99.99 `2022-08-12` 原始缺失，单日接口复查仍为空；`2014-10-22` 存在 OHLC 矛盾。
3. 份额规模 `2025-08-15`、`2026-09-10` 的 `total_size` 为空，重复补取仍未提供。
4. `net_asset` 全历史 3,156 行为空，属源接口稀疏披露；不以份额乘净值代填。
5. 其他价格/规模变化超过阈值可能来自真实行情；完整事件清单见报告。没有根据阈值自动调整原价。

GLD 开发期曾因 Shell 旧密码覆盖服务配置导致只读连接失败，现已修复并成功重采；历史失败保存在采集运行记录和质量报告中。

## 验证

```bash
cd /root/workspace/ai-agent-platform
services/fin_data/.venv/bin/python -B -m unittest discover \
  -s services/fin_data/gold_factors/scripts -p 'test_*.py' -v
services/fin_data/.venv/bin/python -B -m ruff check --no-cache services/fin_data/gold_factors/scripts
services/fin_data/.venv/bin/python -B -m ruff format --no-cache --check services/fin_data/gold_factors/scripts
```

10 个离线测试覆盖短页继续回退、触顶二分、三次退避、HTTP 200 错误响应、无未来值对齐、零黄金收益时的折算判断、配置优先级、增量字节一致性、失败不覆盖和数据库只读事务。

## 服务化（fin-data 产品，供 myfund 消费）

把阶段 3/4 已冻结的六因子写成日频长表与只读 HTTP 端点。计算核只读本目录 `data/raw/*.csv` 与 `data/clean/panel.csv`（仍由既有 `fetch_*.py` / `build_clean.py` 维护）；**不改** `validate_*.py` / `fetch_*.py`。阈值写死，不调参。

| key | 中文名 | 口径 |
|---|---|---|
| `gold_etf_entry` | 黄金ETF进场信号 | 518880 份额 `K=share.shift(1)` 的 MA20 相对此前 60 日 M 区间，**持仓态**（非事件日）：上穿当日起 `state=进场` 直至下一次下穿；下穿当日起 `state=观望` 直至下一次上穿。预热未就绪维持观望。`value=clip(2*(MA20-min)/(max-min)-1,-1,1)`。与阶段 3 A / R1 持仓序列逐日一致（不含回测样本末日强平） |
| `gold_smart_money` | 黄金聪明钱 | 仅在回撤≥10% 的活跃下跌段给 `value=段内实时留存率(份额变化%/价格变化%)`；`< -1.49` 承接强、`> 0` 承接偏弱、否则承接一般。无活跃段 `value=null`、`state=当前无活跃下跌段`，note 给最近完成段 |
| `gold_crowding` | 黄金拥挤度 | `value=(close/unit_nav.shift(1)-1)*100`；`percentile`=此前 250 日分位（最少 60）。`>90` 极端拥挤 / `>80` 偏拥挤 / `<10` 极端折价 / `<20` 偏折价 / 其余正常 |
| `gold_anchoring` | 黄金定价锚 | `value`=XAUUSD 对 TIPS 10Y 的 120 日滚动 beta 的 250 日分位（0–100，最少 120）。`<30` 利率模式 / `>70` 央行模式 / 其余混合 |
| `gold_sge_premium` | 黄金溢价率 | `value=(Au99.99×31.1034768/(XAUUSD×USDCNH)-1)*100`；250 日分位。`>80` 偏高 / `<20` 偏低 / 其余正常 |
| `gold_gsr` | 金银比 | `value=XAUUSD/XAGUSD`；250 日分位。`>80` 偏高 / `<20` 偏低 / 其余正常 |

统一输出：`value` / `percentile`（0–100，无则 null）/ `state` / `note`。

### 表 `gold_factor_daily`

长表 PK(`date`, `factor_key`)，列：`date, factor_key, value, percentile, state, note, updated_at`。

DDL：`services/fin_data/migrations/20260911_gold_factor_daily.sql`。本地/测试库：

```bash
cd /root/workspace/ai-agent-platform/services/fin_data
DB_TYPE=sqlite DB_SQLITE_PATH=/tmp/gold_factor_test.db \
  .venv/bin/python -B scripts/apply_gold_factor_daily.py
```

生产执行由主代理做（本脚本默认拒绝远程生产库；放行需 `FIN_DATA_APPLY_PROD=1`）。

### 每日更新

```bash
cd /root/workspace/ai-agent-platform
DB_TYPE=sqlite DB_SQLITE_PATH=/tmp/gold_factor_test.db \
  services/fin_data/.venv/bin/python -B \
  services/fin_data/gold_factors/scripts/update_factors.py
# 指定日（默认主表最新日）；同日重跑覆盖
DB_TYPE=sqlite DB_SQLITE_PATH=/tmp/gold_factor_test.db \
  services/fin_data/.venv/bin/python -B \
  services/fin_data/gold_factors/scripts/update_factors.py --date 20260910
```

### 端点

`GET /api/v1/composite/gold-factors`：默认最新日全量 6 因子（`key/name/value/percentile/state/note/as_of`）。`?date=YYYYMMDD`、`?factor=<key>`。无数据 404，日期/因子非法 400。

`FIN_DATA_CATALOG` 由 InvstBot `scripts/generate_fin_data_index.py` 从 **重启后的** fin-data OpenAPI 机械生成；本目录不手改 InvstBot 目录。服务加载新路由并重启后执行：

```bash
services/invstbot/.venv/bin/python services/invstbot/scripts/generate_fin_data_index.py
```


交付另实测空 raw 的完整采集/清洗及第二轮运行。具体耗时和六份 raw、panel、异常/缺口 CSV 的 SHA256 一致性记录于 `data/validation.json`；报告和运行日志的采集时间按运行更新，数据 CSV 不变。使用 `-B` 和 Ruff `--no-cache`，避免在研究目录外产生缓存文件。
