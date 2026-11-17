# XTick 退役善后记录（2026-09-04）

## 结论

XTick 采集已永久停用：生产库 8 个 `cron_tasks` 均为 `enabled=0`，采集 CLI、两个历史 backfill 包装器均在连接数据库或第三方前失败关闭，`fin-data-xtick-stop-guard.service` 运行中。未新增采集任务、Tushare 调用或其他上游调用。

内部消费方不再调用 XTick 第三方读穿端点。日线与 52 周高低改读本地 `market_daily_kline`；没有非 XTick 替代源的分钟 K 返回结构化 unavailable，不再生成示例走势。历史落库端点明确返回 `data_as_of`、`stale`、`collection_stopped_on` 与停采说明。

## 全仓引用清单

下表覆盖 `services/fin_data`、`services/myfund`、`apps/myfund-web` 与 `/root/workspace/skills` 的大小写不敏感扫描结果。行号为本次收口后的定位；一组实现内部的重复符号引用合并为一个范围。

| 类型 | 文件 / 行 | 上下文与处理 |
|---|---|---|
| 路由/客户端 | `routes/xtick_routes.py:1-47,93-442` | 10 个兼容端点；6 个第三方读穿端点单次、8 秒超时，失败统一结构化 503；3 个停更表端点返回 stale/as-of；`kline-local` 明示实际源为本地日线 |
| 路由挂载 | `app/main.py:401-406` | 注释明确 2026-09-04 停采，保留兼容挂载；无 token 时不影响主服务启动 |
| 兼容客户端 | `clients/xtick_client.py:2-206` | 标为退役兼容实现，不得供新消费方、采集或兜底引用 |
| 采集/guard | `crawl/crawl_xtick.py:2-57,1210-1304` | 历史实现保留；`XTICK_COLLECTION_ENABLED=False`，在 DB/客户端初始化前退出；DB kill-switch 继续保留 |
| cron | `cron/cron_store.py:148-163,403-443` | 命令仅供审计，默认全部 `enabled=0`，管理标签统一标成“已退役/历史任务” |
| 历史脚本 | `scripts/run_xtick_backfill_once.sh:2-5`、`scripts/run_xtick_fundamental_backfill.sh:2-5` | 包装器入口即 `exit 2`；移除历史执行链与内嵌连接信息 |
| 历史 schema | `scripts/apply_xtick_high_freq.py:2-15`、`migrations/20260823_xtick_*.sql` | 仅保留表结构审计/历史迁移，不采集数据、不恢复 cron |
| 港股综述 | `composite_routes/hk_stock_dossier.py:188-238` | `quote_5d` 只读 `market_daily_kline`；空/异常进入字段级结构化降级 |
| 市场综述 | `composite_routes/market_dossier.py:214-257` | `breadth` 读取停更的 `market_amount_stat`，透传 stale/as-of，不把旧值当当前宽度 |
| 个股综述 | `composite_routes/stock_dossier.py:222-269,387` | `shareholders` 读取停更的 4 张 `fundamental_*` 表，透传 stale/as-of |
| myfund 工具 | `services/invstbot/app/agent_tools.py:470-564,2641-2673` | A/HK 日线只读本地表；分钟线直接 structured unavailable；移除第三方读穿与新增兜底 |
| myfund 行情 | `services/invstbot/app/quotes.py:209-323` | A/HK/ETF 52 周高低主路径改为本地日线；ETF 仅保留既有日线兜底；美股路径不变 |
| myfund API | `services/invstbot/app/proxy.py:154-182` | `/api/kline` 不再调用 `kline-market`，返回 `available=false`、reason、as-of、空 items |
| 快照脚本 | `services/invstbot/scripts/fetch_snapshot.py:6-225` | 日线走本地路径并保留既有日线兜底；分钟线显式 unavailable；删除 `kline-market` 调用 |
| 前端 | `apps/myfund-web/src/components/SparkChart.jsx:1-98` | API 无数据/失败时显示降级说明；不再伪造示例 K 线（无 symbol 的纯演示场景仍可生成示例） |
| 测试 | `tests/test_xtick_routes.py`、`tests/test_xtick_dependency_degradation.py`、`services/invstbot/tests/test_agent_tools.py`、`test_quotes.py`、`test_fetch_snapshot_xtick_retirement.py`、`test_fin_data_catalog.py`；另有无 XTick 字符串的 `test_proxy_auth.py` | 覆盖 6 个读穿端点失败、历史元数据、三个 composite 消费方、本地替代、分钟降级与目录一致性 |
| API 目录 | `services/invstbot/FIN_DATA_CATALOG.json:27277-27815`、`scripts/fin_data_openapi_baseline.json:15831-16170` | 从重启后的 OpenAPI 机械再生成；10 个路径说明均标成停更、本地兼容或第三方结构化失败 |
| fin-data 文档 | `README.md:10,138-211,251`、`FIN_DATA_SKILLS_INDEX.md:6-8,84-92,175`、`docs/ARCHITECTURE.md:3-387`、`DATABASE.md:3-12`、`DATA_DICTIONARY.md:3-1071`、`DB-API.md:743-764`、`DEPLOY.md:57-322`、`DEVELOPER-GUIDE.md:526-533`、`endpoint-param-cheatsheet.md:246-261`、`script-layout.md:50-165`、`sync-review-findata.md:71-313` | 活动说明统一为退役、历史、替代或降级；历史架构/表字典保留来源归属，不再宣称持续采集 |
| myfund 文档 | `services/myfund/README.md`、`docs/fin-data-endpoints.md:19,127-129`、`myfund-architecture.md:24`、`myfund-ops.md:14`、`sync-consolidation.md:191` | 删除活动数据源表述；兼容路径明确标注退役 |
| 技能 | `/root/workspace/skills/INDEX.md:223-224`、`fin-data-xtick/SKILL.md`、`fin-data-xtick-live/SKILL.md`、`fin-data-dossier/SKILL.md:177`、`fin-data-stock-quote/SKILL.md:26`，以及 `services/myfund/skills` 镜像 | 两个 XTick 技能改成退役兼容说明；dossier/stock-quote 改为本地日线或显式降级；镜像一致且校验通过 |
| 历史记录 | `CHANGELOG.md:87-95`、三份 `20260823_xtick_*.sql`、`backup/.../08_db_config_keys_and_refs.txt` | 保留原始变更史、表来源与审计快照，不属于活动依赖 |
| 扫描误报 | `apps/myfund-web/src/lib/chatPoll.js:4-13`、`chatPoll.test.js:26-31` | `ticks` 被大小写不敏感的 `xtick` 子串扫描命中，与数据源无关 |
| 本报告 | `docs/xtick-retirement-20260904.md` | 本次扫描、处置和验证的审计记录 |

`STOCK_ANALYSIS_GUIDE.md`、`FUND_ANALYSIS_GUIDE.md`、`GOLD_ANALYSIS_GUIDE.md`、`BOND_ANALYSIS_GUIDE.md`、`MACRO_ANALYSIS_GUIDE.md` 最终扫描无 XTick 引用。活动消费代码中对 `/deep`、`/quote`、`/minute-rt`、`/kline-market`、`/history`、`/indicator` 的调用为 0；保留路径只存在于兼容路由、目录和测试。

## 生产数据截至日

| 数据 | 生产实查结果 |
|---|---|
| `market_minute_kline` | 8,654,197 行；最大交易日 2026-09-04，停采日可能不完整 |
| `market_amount_stat` | 11 行；最大交易日 2026-09-04 |
| `fundamental_shareholder_count` | 49,548 行；最大公开日 2026-08-22 |
| `fundamental_top_holder` | 172,000 行；最大公开日 2026-08-22 |
| `fundamental_top_flow_holder` | 82,421 行；最大公开日 2026-08-21 |
| `fundamental_share_capital` | 3,564 行；最大公开日 2026-08-21 |
| `market_limit_board_daily` | 225 行；最大交易日 2026-08-26 |
| 港股 `market_daily_kline` | 552,087 行；2025-01-02 至 2026-09-03；`00700.HK` 最近 5 日可查 |

## 降级契约

- 第三方读穿失败：HTTP 503，`available=false`、`degraded=true`、`reason=xtick_upstream_unavailable_or_unauthorized`、`data_as_of=null`、`collection_stopped_on=2026-09-04`、`rows=[]`。
- 停更表：HTTP 200 保持兼容，返回 `stale=true`、真实 `data_as_of`、停采日与 note；没有记录时 `available=false`，不补造数据。
- myfund 分钟 K：HTTP 200 保持前端契约，返回 `available=false`、`degraded=true`、`reason=intraday_kline_source_unavailable`、`items=[]`、`data_as_of=2026-09-04`、`partial=true`。
- 本地日线：`source=market_daily_kline`，返回实际最新交易日；无数据时字段级或工具级 structured unavailable。

## 验证与部署

- fin-data XTick/consumer 测试、myfund 工具/行情/API/目录测试、前端 240 项测试与生产构建均通过。
- Python `py_compile` 与 Ruff 高风险规则 `E9,F63,F7,F82` 通过；4 个技能包 quick validation 通过，工作区与 myfund 镜像一致。
- OpenAPI 目录连续生成哈希均为 `123c3779f12b`；JSON 校验通过。
- 23:30 quality gate 按计划完成并创建独立修复任务；该任务因当日日线新鲜度失败，未在本次触发上游补拉。
- fin-data 在允许窗口 23:45 后重启，myfund 随后重启；两服务健康检查通过。
- 最终生产复核：8 个 XTick cron 仍全为 0，stop guard、fin-data、myfund 均为 active。
