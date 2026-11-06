# 开放平台采集 第一阶段修复文档（2026-11-06）

- 文档日期：2026-11-06
- 目标环境：东京生产 VM-0-11-ubuntu（内网 10.7.0.11），Asia/Shanghai
- 文档状态：**仅新建文档，未执行任何修复**。本轮对生产只做只读核查与新建本文件。
- 上游计划：`/root/workspace/ai-agent-platform/PROJECTS/fin-data-open-platform-plan.md`（2026-11-05 基线 c27ea08 / ifund f2ddbee）
- 既有审计：`/root/workspace/ai-agent-platform/docs/open-platform-final-review-20261106.md`（54 行，跨仓库交付项与凭证扫描口径）
- 适用范围：fin-data 采集 runtime（`services/fin_data_runtime`）、fin-data 主数据、ifund 采集链；**不含**任何写库回填、行情补采、代码上线、DNS/Caddy 变更。

---

## 0. 执行边界（本轮已遵守）

| 约束 | 状态 |
|---|---|
| 只读核查，禁止启停服务 | 已遵守（full 只读：`systemctl cat/status/show`、`SELECT`、`sqlite ro`） |
| 禁止写业务库、禁止采集回填 | 已遵守（业务库只做 SELECT；checkpoint sqlite 以 `mode=ro` 打开） |
| 禁止改代码/配置/DNS/ROUTING/CUTOVER | 已遵守（本文档只给「变更文件建议」，不落地） |
| 密钥不回显 | 已遵守（只报键名与长度，见附录 C） |
| 结论须源码行号 + 实库核实 | 已遵守（E1–E11 每条均可复核） |
| 生产只创建文档 | 已遵守（本轮唯一写动作＝新建本 md 及其父目录） |

---

## 1. 一句话现状

阶段一 11 个 fin-data base job 中 9 个 ready、`base-indexes` 全败（rows=0，attempts=9）、`base-industry-members` 346 个 scope 中 2 个失败（正是 `850711.SI` 与 `851711.SI`）；ifund 采集链全程失败，子进程 stderr 明确是 `No module named 'app'`，根因是 runtime 用 `--root` 覆盖 `PYTHONPATH` 而 ifund 的 `--root` 传的是仓库根而不是 `backend`；指数任务目前**只有退出码、没有 stderr 正文**，属于日志保全缺陷，先补保全再定位，不预先承诺原因。

---

## 2. 现状证据（E1–E11）

### E1 运行中单元与端口（2026-11-06 15:56 CST 实测）

| 单元 | 状态 | 监听 | 启动方式绝对 signpost |
|---|---|---|---|
| fin-data.service | running | 127.0.0.1:8000 | `/etc/systemd/system/fin-data.service` → `uvicorn app.main:app`，`WorkingDirectory=/root/workspace/ai-agent-platform/services/fin_data`，`PYTHONPATH` 同目录 |
| fin-data-compat.service | running | 127.0.0.1:8020 | 开放网关与门户 |
| ifund.service | running | 127.0.0.1:8003 | `/etc/systemd/system/ifund.service` → `waitress-serve --listen=127.0.0.1:8003 app.main:app`，`WorkingDirectory=/root/workspace/ifund/backend`，`Environment=PYTHONPATH=/root/workspace/ifund/backend` |
| financial-collection.service | running（14:35:47 起） | — | 见 E3、E4 |
| ifund-collector.service | running（14:44:42 起） | — | 见 E3、E5 |

健康探针实测：`http://127.0.0.1:8000/health` = 200；`http://127.0.0.1:8020/health` = 200；`http://127.0.0.1:8003/api/health` = 200。

### E2 ifund 启动路径纠正（核心缺陷，已有确凿根因）

三处路径口径不一致，必须显式纠正：

1. **生产正确入口**（`/etc/systemd/system/ifund.service`）：`WorkingDirectory=/root/workspace/ifund/backend` + `PYTHONPATH=/root/workspace/ifund/backend` + `app.main:app` + 端口 **8003**。
2. **仓库内两个脚本不是生产入口**：
   - `/root/workspace/ifund/start.sh` 第 1–14 行注释与实现均为「后端 :8000 / 前端 dev :9000」，且会 `lsof -ti :8000 | xargs kill -9`。
   - `/root/workspace/ifund/service.sh` 第 2–4 行注明为「macOS launchd」，`PORT=8000`、`PLIST=$HOME/Library/LaunchAgents/...`，在 Linux 上不可用。
   - `deploy/ifund.service`（模板）第 11 行才是 `--listen=127.0.0.1:8003`；`README.md` 第 87/100 行明确「:8000 是本地调试端口，生产用 systemd 托管 waitress 于 :8003」。→ 任何文档/脚本引用 :8000 或 launchd 都属路径错误。
3. **采集侧 `--root` 传错**（本轮失败的直接原因，见 E3）。

### E3 采集子进程环境构造：`PYTHONPATH` 被 `--root` 硬覆盖

源码：`/root/workspace/ai-agent-platform/services/fin_data_runtime/runtime/controller.py`

- 第 84 行 `def environment(root):`
- 第 86 行 `values = dict(os.environ)`
- 第 101 行 `values["PYTHONPATH"] = str(root)` ← **赋值而非追加**，把 systemd 里精心配置的 `PYTHONPATH` 整体丢弃
- 第 106–114 行 `command()`：向量首元素为 `python`/`python3` 时替换成 `env.get("OPEN_COLLECTION_PYTHON")`，否则回退 `root/.venv/bin/python` 或 `root/venv/bin/python`

两个 service 的 `--root` 与模块路径的匹配关系：

| 单元 | `--root` 实参 | 子进程 PYTHONPATH | 子进程命令 | 结果 |
|---|---|---|---|---|
| financial-collection.service | `findata=/root/workspace/ai-agent-platform/services/fin_data` | 同左 | `python scripts/open_base_runtime.py ...` | 正常（`scripts/` 在 fin_data 根下，且 `app` 也在根下） |
| ifund-collector.service | `ifund=/root/workspace/ifund` | `/root/workspace/ifund` | `python -m app.open_data.product_worker collect ...` | **失败**：`app` 包实际位于 `.../ifund/backend/app` |

铁证（`/var/lib/financial-data/ifund-child-stderr.log`，9 行同一条）：

```
/root/workspace/ifund/backend/venv/bin/python: Error while finding module specification
for 'app.open_data.product_worker' (ModuleNotFoundError: No module named 'app')
```

（该日志是临时诊断 wrapper `/var/lib/financial-data/debug-python.sh` 转发出来的，见 E5。）

### E4 正确的 `--root` 写法（生产既有实例，非本文档杜撰）

摘自 `/etc/systemd/system/financial-collection.service` 的 `ExecStart`（原样，不含任何凭据；同单元另有 `EnvironmentFile` 指向 dotenv 路径，本文档不复制其内容）：

```
/root/workspace/ai-agent-platform/services/fin_data/.venv/bin/python3 -m runtime run \
  --manifest /var/lib/financial-data/phase1-findata.json \
  --root findata=/root/workspace/ai-agent-platform/services/fin_data \
  --database /var/lib/financial-data/findata.sqlite3 \
  --snapshot /var/lib/financial-data/findata.json \
  --workers 3
```

结论口径：**`--root` 必须是「子进程 `-m` 模块的父目录」**。
- fin-data：`--root findata=<fin_data 仓库根>`
- ifund：`--root ifund=/root/workspace/ifund/backend`（纠正后；当前误写为 `/root/workspace/ifund`）

同单元注释已声明全量闸门：`# Full set (operator confirmation required before enabling, 151 jobs / 252 products)` —— 即整组启用需审批，禁止默认放开。

### E5 临时诊断 wrapper 仍在位（drop-in 覆盖）

- `/etc/systemd/system/ifund-collector.service.d/debug.conf`：
  `Environment=OPEN_COLLECTION_PYTHON=/var/lib/financial-data/debug-python.sh`
- `/var/lib/financial-data/debug-python.sh`（200 字节）：
  `exec /root/workspace/ifund/backend/venv/bin/python "$@" 2>>/var/lib/financial-data/ifund-child-stderr.log`

影响：这是当前**唯一**能留下子进程 stderr 的通道，但只覆盖 ifund-collector，且是 shell wrapper 而非正式日志机制。阶段一定向诊断应保留它，正式修复应换成 runtime 原生 stderr 落盘（E7）。

### E6 指数任务：`base-indexes` 全败且无 stderr 正文

manifest `/var/lib/financial-data/phase1-findata.json` 共 11 个 job，其中：

```
base-indexes | python scripts/open_base_runtime.py indexes
```

checkpoint `/var/lib/financial-data/findata.sqlite3` → `scope_work`：

| job | scope | attempts | error | result_state | row_count |
|---|---|---|---|---|---|
| base-indexes | `*` | 9 | `collector_exit_1` | failed | NULL |
| base-industry-members | `850711.SI` | 9 | `collector_exit_1` | failed | NULL |
| base-industry-members | `851711.SI` | 9 | `collector_exit_1` | failed | NULL |

快照 `/var/lib/financial-data/findata.json` 同口径：`base-indexes` status=`not_ready`，row_count=0，scope failed=1；`base-industry-members` 346 scope 中 ready=344 / failed=2，row 7848。

**关键缺陷**：`audit` 表 8 条最近记录只有 `collector_exit_1`，无任何 stderr 文本。原因是 `controller.py` 第 121 行 `def run_json(...)`：子进程 stdout / stderr 分别写入两个 `tempfile.TemporaryFile()`（第 124–125 行），stderr 仅用于累计 `output.tell() + errors.tell() > max_output` 的预算判断（第 135 行，`MAX_OUTPUT = 256_000`，第 26 行），失败时只 `raise RuntimeError("collector_exit_" + str(process.returncode))`（第 156 行），**stderr 正文随临时文件关闭即丢弃**。

因此：**指数任务失败原因当前不可知，且不允许在补齐 stderr 保全之前给出任何原因结论。**

### E7 第二处日志保全缺陷（cron 通道）

`/root/workspace/ai-agent-platform/services/fin_data/cron/cron_store.py`：

- 第 966 行 `def run_task_impl(task_id, log_id=None, db_path=None)`，第 985–992 行 `subprocess.run(..., capture_output=True, text=True, timeout=1800)`
- 第 993 行 `out = (result.stdout or "") + (result.stderr or "")` ← **stdout 与 stderr 合并为单一字段，事后无法分离**
- 第 946 行 `_OUTPUT_SUMMARY_LIMIT = 200`
- 第 949–956 行 `_output_summary()`：`return text[: limit - 1] + "…"` ← **只保留开头 199 字符**
- 第 1001 / 1017 行 `error_msg=_error_with_output(...)` → `error_msg` 上限 ≈ 200 字符 + 前缀

第三处（versioned sync 通道）：`/root/workspace/ai-agent-platform/services/fin_data/jobs/sync_runtime.py` 第 867 行
`error = (completed.stderr or completed.stdout or "crawl failed")[-2000:]` ← **只保留尾部 2000 字符**。

实库佐证：`cron_logs` 中 `aspd_f10_daily` 最近 4 次 failed 的 `error_msg` 长度均为 215，正文被截在「执行超时: …」之后；`cron_logs.output` 最大已存 632,076 字符但为 stdout+stderr 混合流。

### E8 主数据缺口：`688827.SH`

`core_instruments`（MySQL `fin-data` 库）实查：

| 查询 | 结果 |
|---|---|
| `symbol in ('688827.SH','T00018.SH','850711.SI','851711.SI')` | 命中 2 条，仅两个 SI |
| `code='688827'` | 0 条 |
| `symbol like '6888%'` | 688800、688801、688802、688805、688806、688807、688808、688809、688811、688813、688816、688818、688819、688820、688825、688826、**（缺 688827）**、688828、688835、688836、688837 |
| `a_stock_basic`（5920 行）中 `688827.SH` | 0 条 |
| `tushare_a_stock_basic`（5837 行）中 `688827.SH` | 0 条 |
| `etf_basic`（1913 行）中 `688827.SH` | 0 条 |
| fin-data 库全部 107 个 `*code*` / `*symbol*` varchar 列的 `like '688827%'` | 全库 0 命中 |
| ifund 库全部 47 个同类列 | 全库 0 命中 |

判定：~~`688827.SH` 是**同批上市序列中被跳过的一只股票**~~（**该判断已于 2026-11-06 17:20 被证伪，见 §11 E12**）。`688827.SH` 实为科创板新股「钶锐锶」，处于 IPO 未发行阶段，主数据与行情缺失属上游未收录，**不是本地采集缺陷**。

### E9 主数据语义：`T00018.SH` 非股票，且 `850711.SI / 851711.SI` 是申万行业指数

| 代码 | `core_instruments` 实况 | 结论 |
|---|---|---|
| `850711.SI` | id=71464，name=机床工具，market=SI，exchange=SW，is_index=1，asset_type=`SW_INDEX`，instrument_type=`index`，list_status=L | 申万行业指数，**非股票** |
| `851711.SI` | id=71571，name=港口，market=SI，exchange=SW，is_index=1，asset_type=`SW_INDEX`，instrument_type=`index` | 申万行业指数，**非股票** |
| `688827.SH` | 不存在（见 E8） | 应为上交所科创板股票（EQUITY） |
| `T00018.SH` | 不存在；`core_instruments` 中全部 1651 个 `T%` 前缀代码均为 `.US` 美股；`market='SH' and code like 'T%'` 返回 0 条 | **非股票**，不得进入 EQUITY 对照路径（实体身份已于 §11 E13 查明：上港集箱(退市)，与 `600018.SH` 同实体并存） |

`core_instruments` 资产类型分布（用于对照判定，实查）：EQUITY/equity 32006、ETF/etf 8137、EQUITY/other 4009、SW_INDEX/index 439、LOF/etf 372、REIT/other 88、ETF/other 79、EQUITY_B/equity 77、INDEX/index 3。

**金融证券篮子 instrument_id 对照源必须按 `asset_type` / `instrument_type` / `is_index` 分流**：
- `688827.SH` → EQUITY 分支（`is_index=0`，`asset_type='EQUITY'`）
- `850711.SI`、`851711.SI` → SW_INDEX 分支（`is_index=1`，`asset_type='SW_INDEX'`，`instrument_type='index'`）
- `T00018.SH` → 既非库存股票也非库存指数，一律拒绝映射并落「未登记代码」审计，不得静默退化为股票

篮子侧源码入口：`/root/workspace/ai-agent-platform/services/fin_data/routes/tushare_extended_routes.py` 第 113–126 行 `EndpointSpec("etf_sh_cons", 471, "每日篮子组合(沪市PCF）"...)` 与 `EndpointSpec("etf_sz_cons", 472, ...)`；产品口径见 `/root/workspace/ai-agent-platform/services/fin_data_compat/docs/fund-products.md` 第 50 行（270/271「官方沪深篮子」）。两个 EndpointSpec 仅做 tushare 透传登记，本地未见按 `instrument_id` 落库的对照实现 —— 故「篮子成分 → instrument_id」的实际对照点列为待核实 U3。

### E10 被人为停止的任务（不计入重跑清单）

checkpoint `findata.sqlite3` → `scope_work` 中不带 `collector_exit_*` 的终止态记录：

| job | scope | attempts | error | result_state |
|---|---|---|---|---|
| financial-bs | 000001.SZ | 1 | 进程组终止（非 `collector_exit_*`） | failed |
| financial-cf | 000001.SZ | 1 | 同上 | failed |
| native-226-sz-fund-realtime | `*` | 1 | 同上 | failed（row_count=1034） |

同时 `ops_sync_definitions`（MySQL 实查，22 行）证据：`financial`（`financial_statement+fina_indicator`）`activation_state=registered, enabled=0`；`a_eod_bundle`（`a_daily+a_daily_basic+adj_factor`）`activation_state=active` 但 `enabled=0`；`us_daily` v1 `enabled=0` 已被 v2（`0 10 * * 1-5`, active）取代。

规则：**`financial-*` 全组、`a_eod_bundle`、`us_daily@1` 属人工停止/显式闸门，阶段一重跑清单中一律排除**；只有用户书面重新授权才可动。

### E11 已意外启动又停止的整组任务（防再全量启动）

`findata.sqlite3.job_config` 现存 **26 个 job**，而当前 manifest `phase1-findata.json` 只有 **11 个** → 证明曾以更大（全量）manifest 启动过采集，之后回落到阶段一 11 项。残留 15 个 job：

```
native-103-broker-rates      native-104-sse-targets      native-174-hk-names
native-175-hk-transfers      native-185-hk-shares        native-031-whole-market-flow
native-226-sz-fund-realtime  financial-income            financial-bs
financial-cf                 financial-indicator         financial-audit
financial-business           market-a_daily              market-market_daily
```

对应 `scope_work` 残留规模（`[scopes, failed, 终止, ready, rows]`）：

```
financial-audit      [6000, 0, 0, 0, 0]
financial-business   [6000, 0, 0, 0, 0]
financial-bs         [5999, 1, 1, 0, 0]
financial-cf         [5999, 1, 1, 0, 0]
financial-income     [5999, 0, 0, 1, 63]
financial-indicator  [5999, 0, 0, 0, 0]
market-a_daily       [6000, 0, 0, 0, 0]
market-market_daily  [1, 0, 0, 0, 0]
native-185-hk-shares [2799, 0, 0, 1, 13]
native-031-whole-market-flow [1, 1, 0, 0, 0]
native-226-sz-fund-realtime  [1, 1, 1, 0, 1034]
```

**风险机制**：`financial-collection.service` 单元注释原文已写明「The checkpoint sqlite is shared, so switching to the full manifest set later resumes the already-discovered scope queue without losing watermarks」。即一旦用全量 manifest 重启，这 ~3.6 万条历史 scope 会被直接 resume，等同于「全量采集被无声重新启动」。这是本阶段最容易复发的误操作，必须列为硬禁止项。

---

## 3. 待核实项（U1–U6，均需只读）

> 2026-11-06 17:20 更新：**U2 / U4 / U5 已核实完毕**，结论见 §11（E12–E14）。仍待核实：U1（`base-indexes`）、U3（已定位到 `bootstrap.indexes()/industry_members()`，细节见 §11）、U6。

| 编号 | 待核实 | 只读手段 | 为何不能预先结论 |
|---|---|---|---|
| U1 | `base-indexes` 真实失败原因 | 先做「stderr 保全」（见 §5 S1），拿到**完整 stderr**后单列前台只读诊断 | 当前仅有 `collector_exit_1`，正文已被 `controller.run_json` 丢弃（E6）。失败可能来自公共函数的冷门分支（如 `command()` 的占位符校验、`environment()` 的 dotenv 解析、`run_json` 的 output 预算），不排除上游权限或代码路径问题 |
| U2 | `850711.SI` / `851711.SI` 成员抓取失败原因 | 同上，先保全 stderr；再核 `open_base_runtime.py industry-members --index-code {index_code}` 的前台只读单条输出 | 两者恰好都 attempts=9 且同一错误码，**不能因此断言是同一原因**；需看 stderr 与单条诊断的实际差异 |
| U3 | 「金融证券篮子」成分 → `instrument_id` 的实际对照点 | 只读核 `open_base_runtime.py indexes` 的 universe 来源与 `core_instruments` 对照分支；核是否存在按 `asset_type` 分流的实现 | 源码中 `etf_sh_cons` / `etf_sz_cons` 仅登记未落库（E9），对照点可能在 runtime 脚本或 DB 驱动 universe 中，未实读前不得断言 |
| U4 | `688827.SH` 的身份与上市日期 | 只读查上游主档（`a_stock_basic` 刷新脚本的上游返回），或 tushare basic 快照 | 本库三处均 0 命中（E8），名称、上市日、板块均无本地依据，禁止按代码段推测 |
| U5 | `T00018.SH` 的真实类型 | 只读核该代码来源清单（哪个 manifest / universe / 篮子清单写出它） | 本库无记录、SH 无 T 前缀（E9）；断言「它是指数」或「它是债券」都缺乏依据 |
| U6 | 阶段一 9 个 ready job 的产物是否已进入公开读路径 | 只读 `SELECT` + 公开 API 探针（§7） | 快照 ready ≠ 已发布，需按 product 表逐项核对 |

---

## 4. 变更文件建议（仅建议，本轮不落地）

| 编号 | 文件（绝对路径） | 建议改动 | 影响面 | 是否需要审批 |
|---|---|---|---|---|
| C1 | `/root/workspace/ai-agent-platform/services/fin_data_runtime/runtime/controller.py` 第 101 行 | `values["PYTHONPATH"] = str(root)` → 改为追加语义：保留既有 `PYTHONPATH`，并把 `str(root)` 前置。避免 `--root` 一味覆盖导致 `-m` 模块不可导入 | 全部 runtime 子进程环境；影响面大，需全量回归 | 是 |
| C2 | `/root/workspace/ai-agent-platform/services/fin_data_runtime/runtime/controller.py` 第 121–160 行 `run_json` | 失败时把 stderr（有界，例如末 64 KB）落盘到 `<database 同级>/stderr/<job>-<timestamp>.log`，并把落盘路径写进 `scope_work.error` / `audit` 摘要 | 仅诊断路径，不改成功路径 | 是 |
| C3 | `/etc/systemd/system/ifund-collector.service` | ~~`--root ifund=/root/workspace/ifund` → `/root/workspace/ifund/backend`~~ **不做：已被 C1 取代**（见 §11.5） | ifund 采集链全部 job | 否 |
| C4 | `/etc/systemd/system/ifund-collector.service.d/debug.conf` + `/var/lib/financial-data/debug-python.sh` | C2 落地后移除临时 wrapper，改由 runtime 原生保全；**在此之前保留**，它是当前唯一 stderr 通道 | ifund 采集诊断 | 是 |
| C5 | `/root/workspace/ai-agent-platform/services/fin_data/cron/cron_store.py` 第 946、949、993 行 | `_OUTPUT_SUMMARY_LIMIT` 提到 ≥ 4000；`stdout` / `stderr` 分列存储（新增列或分文件）；`_output_summary` 改为保留首尾 | 全 cron 任务日志（不影响业务表） | 是 |

不建议本阶段改：`sync_runtime.py:867`（尾部 2000）——先确认 C2/C5 效果，避免一次改三处无法归因。

---

## 5. 分步操作（S1–S7，每步都可单独停止）

> 前置：S1 之后每一步都要用户书面确认。禁止跳步。禁止一次性启用全量 manifest。

**S1（诊断增强，只加保全、不改行为）**
1. 只允许落地 C2 与 C3 中的**一项**，建议先做 C2（保留 stderr），再单独重跑 `base-indexes`。
2. 重跑方式：不重启 service，改用前台只读单条诊断（见 S2）。
3. 验收：`/var/lib/financial-data/` 下出现 `stderr/` 目录与新日志文件，且含完整堆栈。

**S2（指数任务单列前台只读诊断，需审批）**
```
# 在 fin_data 根目录，前台、单条、只读；不写业务库
cd /root/workspace/ai-agent-platform/services/fin_data
PYTHONPATH=/root/workspace/ai-agent-platform/services/fin_data \
  ./.venv/bin/python3 scripts/open_base_runtime.py indexes
```
- 必须**前台**运行以直接看到 stderr，不通过 runtime。
- 若输出为 JSON 质量报告且 exit 0，说明问题在 runtime 包装层而非脚本本体，转 U1 的第二个分支。
- 全程只读：该脚本在本阶段核查中不允许带任何 `--apply` / `--write` 类参数（若存在，先读 `--help` 并记录）。

**S3（ifund 通路纠正）**
1. 先只读确认：`systemctl cat ifund-collector.service` 的 `--root` 是否为 `/root/workspace/ifund`。
2. 审批通过后，仅改 `--root` 为 `/root/workspace/ifund/backend`（C3），**不动 manifest、不动 workers、不动 database**。
3. 重启仅限 `ifund-collector.service`（不重启 `ifund.service`、不重启 `fin-data.service`）。
4. 验收：`/var/lib/financial-data/ifund-child-stderr.log` 不再新增 `No module named 'app'`；`ifund.json` 的 `ifund-base-master` 由 `not_ready` 转出。

**S4（主数据治理，只读准备 + 单项写，需审批）**
1. 只读核实 U4/U5（`688827.SH` 身份、`T00018.SH` 来源）。
2. `688827.SH` 只走「主数据刷新」既有通路（`crawl_a_stock_basic.py --refresh-statuses`，见 `cron/cron_store.py` 第 55 行 `a_stock_basic`），**不做行情回填、不做历史补齐**。§11 E12 已确认该股处于 IPO 未发行阶段，**当前不可执行，须等 `issue_date` 落地且上游 `stock_basic` 收录后再刷新**。
3. `T00018.SH` 只做「拒绝映射 + 审计记录」，不改主数据、不新增 instrument 行。§11 E13 已确认它是 `600018.SH` 的同实体退市别名，新建行会造成重复计数。
4. 篮子对照按 `asset_type` 分流校验（E9），先在只读 SELECT 中验证分流条件，再谈代码。

**S5（日志口径统一）**
C5 落地，回看最近 7 天 `cron_logs` 是否已能区分 stdout/stderr。

**S6（重新评估重跑清单）**
按 §2 E10 明确排除项，生成「阶段一允许重跑清单」，逐条经用户确认后才执行。

**S7（收官）**
公开 API 验收（§7）+ 幂等锁校验（§8）。任一不过即停。

---

## 6. 备份与回滚

| 对象 | 备份方式（执行前必做） | 回滚命令（同源） |
|---|---|---|
| `/etc/systemd/system/ifund-collector.service` | `cp -a` 到 `/etc/systemd/system/ifund-collector.service.bak-20261106`（该目录已有 `ifund.service.bak-20260901` 先例） | `systemctl daemon-reload` 后恢复 .bak 再 `systemctl restart ifund-collector.service` |
| `/etc/systemd/system/ifund-collector.service.d/debug.conf` | 同目录 `.bak-20261106` | 恢复后 `daemon-reload` |
| `controller.py` / `cron_store.py` | `git -C /root/workspace/ai-agent-platform status` 确认工作区干净；改动前 `git stash list` 记录；**禁止强推、禁止 rebase** | `git -C ... checkout -- <file>` 仅限本人改动；有本地他人改动即停 |
| checkpoint `findata.sqlite3` / `ifund.sqlite3` | 只读复制：`sqlite3 <db> ".backup /var/lib/financial-data/<db>.bak-20261106"`（若 sqlite3 CLI 缺失，用 `python3 -c "import sqlite3;...backup()"` 只读源 + 新目标） | 停单元 → 换回 .bak → 启单元。**注意：这会丢失备份后的新 watermark，属破坏性操作，必须单独审批** |
| `phase1-*.json` manifest | `cp -a` 到 `/var/lib/financial-data/*.json.bak-20261106` | 覆盖回滚 |

硬规则：**`findata.sqlite3` 的回滚等同重置采集水位**，只能在用户明确要求时执行；默认动作是「不动 checkpoint」。

---

## 7. 定向测试

| 测试 | 命令/口径 | 通过判据 |
|---|---|---|
| T1 stderr 保全生效 | 触发一次已知失败（用只读诊断命令，非采集） | 落盘日志含完整堆栈，`audit`/`scope_work.error` 里带日志路径 |
| T2 ifund 导入修复 | `--root` 纠正后重启 collector，观察 5 分钟 | `ifund-child-stderr.log` 无新增 `No module named`；`ifund.json` 出现非 `not_ready` 的 job |
| T3 指数任务单条诊断 | S2 前台运行 | 能拿到 exit code + 完整 stderr；结论写入 U1 记录，不写猜测 |
| T4 主数据对照分流 | 只读 SELECT：`select symbol,asset_type,instrument_type,is_index from core_instruments where symbol in (...)` | 688827 落 EQUITY 分支；850711.SI / 851711.SI 落 SW_INDEX 分支；T00018.SH 落「未登记」拒绝分支 |
| T5 cron 日志可分离 | 构造一次 stdout 与 stderr 都有输出的只读任务 | `cron_logs` 两列（或两文件）分别可见 |
| T6 单元隔离性 | `systemctl is-active` 前后对比 | 除目标单元外，`fin-data` / `ifund` / `fin-data-compat` 状态与 PID 不变 |

---

## 8. 幂等与锁校验

| 项 | 校验口径 | 期望 |
|---|---|---|
| scope 幂等 | `scope_work` 主键 `(job, scope)`；同一 job 重跑不得新增 scope 行 | 重跑后 `count(*) group by job` 不变 |
| lease 互斥 | `scope_work.lease` / `lease_until` 与 `job_config.last_claimed` | 单 scope 同时只有一个 lease 持有者 |
| checkpoint 共享 | `financial-collection` / `ifund-collector` 用各自 database（`findata.sqlite3` / `ifund.sqlite3`） | 两单元不得指向同一个 sqlite（现配置已隔离，需复核不被改动） |
| 全局限流状态 | `FIN_DATA_TUSHARE_LIMITER_STATE=/tmp/fin-data-tushare-global-rate.json`（两单元同文件，设计如此） | 改 `--workers` 前先确认该文件存在且单进程写 |
| cron 单实例 | `fin-data-xtick-stop-guard.service`（Keep XTick cron_tasks disabled until next fin-data restart） | 不得被绕过；`cron_tasks` 中 xtick_* 保持 enabled=0 |
| 重跑不放大 | 重跑前记录 `scope_work` 各 job 行数与 `findata.json.generated_at` | 重跑后 scope 数只减不增 |

`cron_tasks` 当前基线：70 项，其中 enabled=59 / disabled=11（disabled 为 `red_k_pick`、`stock_tracker_*`、`xtick_*`）。**任何重跑不得改变这 70 项与 enabled 位。**

---

## 9. 公开 API 验收

路由事实（`/etc/caddy/Caddyfile`）：

| 域名 | 转发 | 约束 |
|---|---|---|
| `api.invstbot.com` | `reverse_proxy 127.0.0.1:8020` | `/ops`、`/ops/*` 显式返回 404 |
| `data-api.invstbot.com` | 仅 `/api/compat/v1/*` → 8020 | 其余路径 404 |

验收顺序（由内到外，任一失败即停）：

1. 本机直连：`http://127.0.0.1:8000/health` = 200；`http://127.0.0.1:8020/health` = 200；`http://127.0.0.1:8003/api/health` = 200。
2. 网关自身：`https://api.invstbot.com/ops/*` 应 404（Caddy `@ops` 规则显式拦截）。**注意**：直连 `http://127.0.0.1:8020/ops/*` 实测返回 200，是 SPA fallback 吐出的 HTML，不是后端运维端点——本机端口是否有该路由没有意义，**以域名层 404 为准**（2026-11-06 实测：`api.invstbot.com/ops/status` 404）。
3. 域名层：`https://data-api.invstbot.com/api/compat/v1/<已发布路由>` 返回结构符合契约；非 `/api/compat/v1/` 路径必须 404。
4. 契约层：只挑**已有发布记录**的 product 路由验证；本阶段未发布的能力（含 `base-indexes` 相关）一律返回未就绪错误码，**不得用 mock 数据冒充**。
5. 鉴权层：验收只使用「已存在的只读 Key 引用路径」，**不在任何命令、日志、文档中写入 Key 明文**；Key 值由执行人从既有安全位置注入。
6. 回归：任一验收请求前后，`fin-data` / `ifund` / `fin-data-compat` 的 PID 不变。

---

## 10. 停止条件（命中任一条立即停手并回报）

1. 出现任何需要「全量重跑」「启用 full manifest」「放开 151 jobs / 252 products」的判断。
2. 需要触碰 `financial-*`、`a_eod_bundle`、`us_daily@1`、`kaipanla_*` 的启用位。
3. `findata.sqlite3` / `ifund.sqlite3` 需要回滚或重建。
4. 需要写业务库、需要补行情、需要回填历史。
5. `git` 出现本地未提交改动或合并冲突。
6. `base-indexes` 的 stderr 与现有假设不一致（即 U1 结论与预期相反）。
7. `cron_tasks` 的 70 项基线或 enabled=59 发生变化。
8. 任何一步需要在文档中记录密钥、token、连接串明文。
9. 公开 API 验收出现 5xx 或契约字段缺失，且无法用「未发布」解释。
10. 单条诊断运行超过 10 分钟未返回（视为需重新评估，转后备方案而非继续等待）。

---

## 11. 复核补充（2026-11-06 17:20）：U2 / U4 / U5 结论与 B2 决定

本节是对 §2 E8/E9、§3 U2/U4/U5 的**实证更正**，全部基于只读操作：MySQL 会话 `SET SESSION TRANSACTION READ ONLY`、tushare `stock_basic` / `index_member_all` / `new_share` 查询。**未执行任何写操作。**

### E12 `688827.SH` = 钶锐锶，IPO 未发行阶段（推翻 E8 原判断）

| 检查 | 结果 |
|---|---|
| `index_member_all`（850711.SI，is_new=Y） | 含 `688827.SH 钶锐锶`，`in_date=20261023` |
| tushare `new_share` | `688827.SH 钶锐锶 ipo_date=20261029`，**`issue_date=None`** |
| tushare `stock_basic`（现存 5579 只按名称全量比对） | 无「钶锐锶」 |
| tushare `daily` / `daily_basic`（2026-10-01 起） | 0 行 |
| 本地 `core_instruments` / `a_stock_basic` / `tushare_a_stock_basic` / `etf_basic` | 0 命中 |

结论：该股尚未完成发行，上游主档与行情自然为空，**本地无缺失**。不得手工补录为 `list_status='L'` 的现存股票。

### E13 `T00018.SH` = 上港集箱(退市)，与 `600018.SH` 同实体并存（补充 E9）

`index_member_all`（851711.SI，is_new=Y，24 只）中同时存在：

```
600018.SH 上港集团         in_date=20000719
T00018.SH 上港集箱(退市)    in_date=20000719
```

两者上市日相同，即上港集箱吸收合并更名为上港集团的历史别名。tushare 退市库的规范编码是 **`T600018.SH` 上港集箱(退)**（`list_status=D`），与申万成分表使用的 `T00018.SH` **口径不一致**。

结论：这是上游成分表的重复计数与编码口径问题，**不是主数据缺口**。不得为 `T00018.SH` 新建 instrument 行（会造成同实体两条记录并被指数重复计入）。

### E14 `850711.SI` / `851711.SI` 失败的确切原因（替换 U2 的"未知"）

按 `core/open_platform_bootstrap.py:industry_members()` 第 307–310 行的匹配条件（`instrument_type='equity' AND is_index=0 AND currency='CNY' AND market IN ('SH','SZ','BJ') AND governance_flag<>'quarantine'`，要求恰好 1 条）逐只比对：

| role | is_new | 成分数 | 本地匹配 | 缺失 |
|---|---|---|---|---|
| 850711.SI 机床工具 | Y（当前） | 21 | 20 | `688827.SH 钶锐锶` |
| 850711.SI | N（历史） | 7 | 7 | 无 |
| 851711.SI 港口 | Y（当前） | 24 | 23 | `T00018.SH 上港集箱(退市)` |
| 851711.SI | N（历史） | 3 | 3 | 无 |

`is_new='Y'` 分支在 `len(masters)!=1` 时执行 `raise LookupError('Current member needs authoritative security-master refresh')`，整条 scope 因此 `collector_exit_1`。历史成分为 0 缺失，说明阻断只发生在"当前成分"路径。

### 决定：B2（保持强校验，不补录、不改代码，等上游）

- `688827.SH`：等待 `new_share.issue_date` 落地、`stock_basic` 收录后，走既有 `crawl_a_stock_basic.py --refresh-statuses` 刷新，不手工插入。
- `T00018.SH`：等待申万修正成分表口径（`T00018.SH` → `T600018.SH` 或直接移除重复项），不新建 instrument 行。
- 期间 `base-industry-members` 保持 344/346 完成度，`850711.SI` / `851711.SI` 两个 scope 保持 failed，**属预期状态，不得用 quarantine 放宽或手工补录绕过**。
- 已被否决的替代方案：B1（把缺失当前成分降级为 partial，削弱主数据完整性校验）、B3（维护别名白名单，引入长期维护负担）。

### 11.5 C1–C5 最终状态（2026-11-06 17:50）

| 编号 | 状态 | 依据 |
|---|---|---|
| C1 | **已闭环** | `226a0142`；ifund 17:37:20 / 17:38:09 两个 job succeeded，此前连续 11 次 `collector_exit_1` |
| C2 | **已闭环** | `226a0142`；18:38 / 18:55 起 `stderr/` 目录产出三份日志，错误码带 `_s<8位指纹>`（`collector_exit_1_s8cc79622`、`collector_exit_1_sdbbf3e09`），权限 0600 |
| C3 | **不做** | 已被 C1 从根上取代：`controller.py` 前置追加 `PYTHONPATH` 保留 systemd 注入值，无需改 `--root`（改 `--root` 还会连带改变 cwd 与 `.env`/venv 探测） |
| C4 | **已完成** | 删除 `debug.conf` 与 `debug-python.sh`，备份于 `backups/ifund-debug-wrapper-20261106/`；17:39:31 重启复核 PID 3314611 |
| C5 第一刀 | 已上线 | `0e23e5aa`；`fin-data` 17:47:08 重启（PID 3317362），`/health`=200、`/ops/status`=404、`cron_tasks` 70 项 / enabled 59 不变 |
| C5 第二刀 | **已完成** | `2a8e12e6` + DDL（见 §13.1）；`fin-data` 18:09:15 重启（PID 3325615），18:12 记录证明新列可写 |
| C6 | **已完成** | `f192228c`（见 §13.2）；`financial-collection` 19:11 重启（PID 3347142），18:38/18:55 三份 `-stdout` 日志验证 |

**C3 关闭理由**：E1/E2 观测到的症状（`ModuleNotFoundError: No module named 'app'`）成因是 `controller.py:101` 用 `str(root)` 整段覆盖了 systemd `Environment=PYTHONPATH=...`，而非 `--root` 取值错误。C1 修正覆盖逻辑后 systemd 声明的兄弟根自然生效，实测已验证。改 `--root` 属于绕开症状且副作用更大，故不做。

### 上游监视口径

| 项目 | 触发条件 | 检查命令（只读） |
|---|---|---|
| 钶锐锶可收录 | `new_share(688827.SH).issue_date` 非空 且 `stock_basic` 命中 | `stock_basic?ts_code=688827.SH` |
| 申万口径修正 | `index_member_all(851711.SI, is_new=Y)` 不再含 `T00018.SH` | 同上接口 |

---

## 12. S6 阶段一允许重跑清单（2026-11-06 17:56）

清单口径：**只有 `phase1-findata.json` 内的 11 个 job 属阶段一范围**；manifest 之外的 job 一律不动（E11：禁止切全量 manifest）。

### 12.1 manifest 内 11 个 job

| job | scope 数 | 状态 | 阶段一是否重跑 |
|---|---|---|---|
| base-equity | 1 | ready | 否，已完成 |
| base-etf | 1 | ready | 否，已完成 |
| base-hk | 1 | ready | 否，已完成 |
| base-calendar-SH / SZ / BJ / HK | 各 1 | ready | 否，已完成 |
| base-industry-SW2014 | 1 | ready | 否，已完成 |
| base-industry-SW2021 | 1 | ready | 否，已完成 |
| **base-indexes** | 1 | failed（attempts≥12） | **是**，已在退避中自动重试（`next_at` 18:12:25），无需人工触发 |
| base-industry-members | 346 | 344 ready / 2 failed | **否**：`850711.SI` 缺钶锐锶（IPO 未发行）、`851711.SI` 缺 `T00018.SH`（同实体退市别名），按 B2 等上游，重跑必然再失败 |

### 12.2 manifest 外 15 个 job（一律排除）

| 分组 | job | scopes | 排除依据 |
|---|---|---|---|
| financial-* 全组 | financial-income / bs / cf / indicator / audit / business | 5999–6000 各 | E10 人工停止，需书面重新授权 |
| 人为停止 | native-226-sz-fund-realtime | 1（failed，row_count=1034） | E10 明确列出 |
| 其它 native | native-103 / 104 / 174 / 175 / 185 / 031 | 1 / 1 / 1 / 1 / 2799 / 1 | 不在 manifest，切换即触发全量，E11 禁止 |
| 行情 | market-a_daily / market-market_daily | 6000 / 1 | 同上 |

另：`a_eod_bundle`、`us_daily@1` 不在 `job_config` 中，已于 `ops_sync_definitions` 层面 `enabled=0`，同样排除。

### 12.3 结论

阶段一允许重跑的对象**只有 `base-indexes` 一条**，且由 runtime 按退避自动重试，不需要人工介入。其余 25 个 job 在本次阶段内不得重跑。

### 12.4 附：C5 第一刀引发的 1406 回归（已修复）

17:47:08 `fin-data` 加载 C5 改动后，`error_msg` 摘要上限提到 4000，而 `cron_logs.error_msg` 是 `varchar(512)`，MySQL 直接抛 `1406 Data too long`，把真实失败原因盖成插入错误（task 72，17:48 与 17:54 两条）。

修复：`cron_store._error_with_output()` 按列宽分配预算（`ERROR_MSG_COLUMN_WIDTH = 512`，先减去前缀长度），摘要首尾保留，完整输出仍在 `output`（longtext）。分支 `hotfix/cron-error-msg-width`，提交 `3ba21181`，17:56:07 重启 `fin-data`（PID 3320954）生效。

教训：**「无 DDL 的第一刀」这个判断当时没有核对目标列宽**，4000 字写进 512 列必然失败。真正的 4000 字摘要依赖 C5 第二刀的 `ALTER TABLE`。

---

## 13. C5 第二刀 / C6 / U1 定因（2026-11-06 19:15）

### 13.1 C5 第二刀：cron_logs 列变更（已执行）

**DDL**（`2a8e12e6` 配套，2026-11-06 18:07 执行，0.7 秒完成，28239 行无损）：

```sql
ALTER TABLE cron_logs MODIFY COLUMN error_msg TEXT NULL,
                  ADD COLUMN stderr_output LONGTEXT NULL AFTER output;
```

**执行前备份**：`backups/cron-logs-ddl-20261106/cron_logs.before.sql`（`SHOW CREATE TABLE` 原文）。执行前基线 `COUNT(*)=28239`、`MAX(LENGTH(error_msg))=514`；执行后行数与最大长度均未变。

**代码配套**：
- `update_log()` 增加 `stderr_output` 参数，`get_log()` / `list_logs()` 查询列表带上新列；
- `run_task_impl()` 把 `result.stderr` 单独传入，`output` 保持 stdout+stderr 合并视图（不破坏既有读取方）；
- `init_cron_tables()` 调用新增的 `_ensure_cron_log_stderr_column()`，对老库幂等补列：MySQL 查 `information_schema.columns`，SQLite 查 `PRAGMA table_info`；
- `error_msg` 摘要**仍限 512 字符**（`ERROR_MSG_COLUMN_WIDTH`）：列虽已扩为 TEXT，但仍有未迁移的库（测试环境、旧副本），超宽会重演 1406；完整内容在 `output` 与 `stderr_output`。

**验证**：`fin-data` 18:09:15 重启（PID 3325615）；18:12 的 task 72 记录 `error_msg` 514 字节、`output` 4070、`stderr_output` 0（该任务不写 stderr），新列可写且未回归。

### 13.2 C6：失败时保全 stdout 尾部（`f192228c`）

**问题**：C2 假定失败信息在 stderr，但 `scripts/open_base_runtime.py` 的异常处理只往 stdout 打印 JSON：

```python
except Exception as exc:
    print(json.dumps({'quality': {'status': 'failed', 'complete': False,
                                 'row_count': 0}, 'error_type': type(exc).__name__}))
    return 1
```

stderr 为空 → `preserve_stderr()` 在 `errors.tell() <= 0` 处直接返回空串 → 错误码没有指纹、磁盘上没有文件，且 `_fail()` 抛出时这段 JSON 被一并丢弃。18:12 的第 13 次失败仍只有裸 `collector_exit_1`，即此原因。

**改动**：

```python
def _fail(code, errors, fallback=None):
    fingerprint = preserve_stderr(errors)
    if not fingerprint and fallback is not None:
        fingerprint = preserve_stderr(fallback, suffix="-stdout")
    raise RuntimeError(code + (("_s" + fingerprint) if fingerprint else ""))
```

`run_json()` 的超时/关闭/输出超预算分支与 `collector_exit_*` 分支都把 stdout 临时文件作为 `fallback` 传入。stderr 有内容时仍优先保 stderr，仅当 stderr 为空才回退，文件名带 `-stdout` 区分；指纹、0600、64KB 上限、200 文件剪枝全部复用。

**验证**：`financial-collection` 19:11 重启（PID 3347142）。18:38 与 18:55 产出三份日志：

```
base-indexes-_-stdout-1793962534-3328072-dbbf3e09.log
  {"quality": {"status": "failed", "complete": false, "row_count": 0}, "error_type": "DataError"}
base-industry-members-850711.SI-stdout-...-8cc79622.log   error_type: LookupError
base-industry-members-851711.SI-stdout-...-8cc79622.log   error_type: LookupError
```

两个 industry scope 同为 `LookupError` 且同一指纹，与 E14 的成分级比对完全一致，再次确认是上游数据问题。

### 13.3 U1 定因：`base-indexes` 的 `DataError`

**根因**：`core/open_platform_bootstrap.py:227` 的 SELECT 列表与参数错位。

```sql
INSERT INTO core_instruments(symbol,code,market,exchange,name,currency,is_index,
                             asset_type,instrument_type,governance_flag,source_priority)
VALUES(..., 'active', 'index_basic')   -- 最后一个参数落进 source_priority
```

`core_instruments.source_priority` 是 `int NOT NULL DEFAULT 1`，而生产 `sql_mode` 含 `STRICT_TRANS_TABLES`，把字符串写进 int 列触发 MySQL **1366 Incorrect integer value**，pymysql 包装为 `DataError`。

这解释了它为何**从未成功过一次**：不是偶发，而是每次都在同一条语句上崩；`open_base_snapshot` 里没有 `index_basic` 数据集、`SW_INDEX` 只有 439 条（源 961）、`INDEX` 只有 3 条（源 9063），全部由此而来。`indexes()` 前半段（分页、market 过滤、正则、去重、existing 查询）此前已用只读会话复现确认无误，问题只在写入这一步。

**修复**（`7b64d871`）：参数改为整数 `1`，与表内 44367 条既有记录取值一致；索引类记录本来就是 1。来源溯源不丢——`save_audit` 的 `dataset` 名即 `index_basic`。

**状态**：`financial-collection` 19:11 重启加载；`base-indexes` 下次尝试 19:38:14（`attempts=14`）。**该修复为静态推理，尚未经真实运行验证**（生产用户 `findata` 无 CREATE 权限，连临时表都建不了，无法离线复现 1366）。验收判据：`result_state=ready`、快照出现 `index_basic`、`SW_INDEX` 439→961、`INDEX` 3→约 9000+。

### 13.4 本轮两次失误

| 失误 | 表现 | 教训 |
|---|---|---|
| C5 第一刀未核对目标列宽 | 4000 字摘要写进 `varchar(512)`，17:47–17:56 期间 task 72 两条日志被 `1406` 覆盖，真实原因丢失 9 分钟 | 判断“无需 DDL”时必须先确认落地列的约束，而不是只看写入侧 |
| C2 假定失败信息在 stderr | `open_base_runtime.py` 只写 stdout，C2 上线后第 13 次失败仍无证据，白盯一轮监控 | 设计保全机制前先读被调用方的错误输出方式，不能只读调用方 |

两次失误的共同点：改动前只读了调用方，没读落地层约束与被调用方行为。

---

## 附录 A：实际写动作清单

### A.1 初始阶段（仅文档，2026-11-06 16:03）

| 路径 | 动作 | 说明 |
|---|---|---|
| `/root/workspace/ai-agent-platform/docs/operations/` | 新建目录（如不存在） | `docs/operations` 当时不存在 |
| `.../docs/operations/open-api-collection-phase1-remediation-20261106.md` | 新建文件 | 本文档生产副本 |

### A.2 执行阶段（2026-11-06 16:10–17:40，分支 `fix/open-collection-phase1`）

代码变更（4 个文件，674 插入 / 14 删除，含测试与文档）：

| 提交 | 内容 |
|---|---|
| `226a0142` | `runtime/controller.py`：PYTHONPATH 前置追加（C1）+ stderr 末 64KB 落盘与 `_s<指纹>` 错误码（C2）；`tests/test_controller.py` 新增 3 个用例 |
| `0e23e5aa` | `cron/cron_store.py`：输出摘要 200→4000、首 60% + 尾 40%（C5 第一刀）；重写 `test_failed_cron_error_msg_includes_output_head` |
| `1118156c` | 本文档 E8/E9 更正 + §11（E12–E14） |

服务与系统变更：

| 对象 | 动作 | 结果 |
|---|---|---|
| `ifund-collector.service` | 16:59:47 重启（加载 C1+C2） | 采集链打通：`ifund-base-master` 17:37:20 succeeded、`ifund-base-categories` 17:38:09 succeeded（此前连续 11 次 `collector_exit_1`） |
| `ifund-collector.service` | 17:39:31 重启（移除 wrapper 后复核） | PID 3314611，NRestarts=0 |
| `/etc/systemd/system/ifund-collector.service.d/debug.conf` | 删除（C4） | 备份于 `backups/ifund-debug-wrapper-20261106/debug.conf` |
| `/var/lib/financial-data/debug-python.sh` | 删除（C4） | 备份于 `backups/ifund-debug-wrapper-20261106/debug-python.sh` |
| `financial-collection.service` | 17:39:39 重启（加载 C2） | PID 3314654，NRestarts=0；`base-indexes` 的 `next_at` 仍为 18:12:25 |

**未执行**（按本文档边界）：`fin-data` 重启（C5 未生效）、主数据写入（按 B2 不补录）、`cron_logs` 加列 DDL、合 main 与部署。

数据库写入：**零**。全部核查走只读会话（`SET SESSION TRANSACTION READ ONLY`）或只读 URI（`mode=ro`）。

## 附录 B：只读复核命令（供他人复现本文档结论）

```bash
# 环境与单元
hostname; systemctl is-active fin-data ifund fin-data-compat financial-collection ifund-collector
systemctl cat fin-data.service ifund.service ifund-collector.service financial-collection.service
cat /etc/systemd/system/ifund-collector.service.d/debug.conf
cat /var/lib/financial-data/debug-python.sh

# 采集快照与失败账
python3 -c "import json;d=json.load(open('/var/lib/financial-data/findata.json'));print({k:v['status'] for k,v in d['jobs'].items()})"
python3 -c "import sqlite3;c=sqlite3.connect('file:/var/lib/financial-data/findata.sqlite3?mode=ro',uri=True);[print(r) for r in c.execute('select job,scope,attempts,error,result_state from scope_work where result_state!=\"ready\"')]"
python3 -c "import sqlite3;c=sqlite3.connect('file:/var/lib/financial-data/ifund.sqlite3?mode=ro',uri=True);[print(r) for r in c.execute('select job,scope,attempts,error,result_state from scope_work')]"

# 源码 signpost
sed -n 84,102p  /root/workspace/ai-agent-platform/services/fin_data_runtime/runtime/controller.py
sed -n 106,160p /root/workspace/ai-agent-platform/services/fin_data_runtime/runtime/controller.py
sed -n 946,1022p /root/workspace/ai-agent-platform/services/fin_data/cron/cron_store.py
sed -n 860,872p  /root/workspace/ai-agent-platform/services/fin_data/jobs/sync_runtime.py

# 主数据（MySQL，只读；连接参数由既有 dotenv 路径注入，命令行不出现口令）
#   select symbol,code,market,name,is_index,asset_type,instrument_type
#     from core_instruments where symbol like '6888%' or symbol in ('850711.SI','851711.SI');
#   select count(*) from a_stock_basic where ts_code='688827.SH';
```

## 附录 C：密钥与凭证处理

本轮只读核查过程中接触到的凭证**仅记录键名，不记录任何值**：

| 来源文件 | 键名 | 长度 |
|---|---|---|
| `/etc/fin-data-prod.env` | `DB_TYPE` / `DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD` / `DB_NAME` / `DB_CHARSET` / `FIN_DATA_ALLOW_PROD_DB_NAME` / `IFUND_PAT` / `FIN_DATA_QUALITY_ALERT_TO` / `FIN_DATA_A_SHARE_QUOTE_DAILY_READ` / `SEC_USER_AGENT` | 依次 5 / 11 / 4 / 7 / 12 / 8 / 7 / 1 / 47 / 20 / 6 / 47 |
| `/etc/ifund-prod.env` | `DB_BACKEND` / `IFUND_DB_HOST` / `IFUND_DB_NAME` / `IFUND_DB_PASSWORD` / `IFUND_DB_PORT` / `IFUND_DB_USER` | 未取值回显 |

本文档全文**不含**任何口令、token、PAT、连接串明文；归档副本同样不含。systemd `ExecStart` 示例只引用 `EnvironmentFile` 路径与 `--root` 目录，不展开其内容。

---

文档结束。任何一步执行前，请按 §10 停止条件复核；`base-indexes` 的原因结论必须在 S1 的 stderr 保全到位之后才成立。
