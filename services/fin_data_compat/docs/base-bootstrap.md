# 新空库基础建设与行情源

基础建表只通过离线显式命令执行：

```sh
python scripts/migrate_open_platform.py --base-schema
```

在 fin-data 工作目录执行，先配置既有 `DB_TYPE` 与连接凭证；SQLite 使用独立 `DB_SQLITE_PATH`。不向 API 服务账户授予 DDL 或写权限。迁移重用固定 phase1 的八张 core/market 表、镜像表、影子写审计及基础源审计/隔离表；`CREATE IF NOT EXISTS` 保留已有治理角色，不执行历史全量重分类、删除或猜测补字段。已有非兼容旧表应先以备份库验证，迁移不会擅自改写它们。MySQL 8 DDL 与 MariaDB 语法兼容；本轮实测 MariaDB 13.0.2 的全新隔离 schema，SQLite 全空库统一迁移也通过。

控制器加载 `services/fin_data/config/open-base-runtime.json` 的 11 项作业，基础 master、日历、SW 字典先运行，再放开依赖它们的行情和成员采集。Tushare token 通过 `FIN_DATA_TUSHARE_TOKEN_FILE` 传文件路径，不能填 token 到命令行。每个 worker 最后一行输出实际 `observed_at`、`valid_until` 与质量计数；控制器不得以任务结束时间续期旧事实。

- `open_base_runtime.py equity`：stock_basic 按 SSE/SZSE/BSE、L/D/P 九个真实集合读取；有限额/身份/状态/交易所核验及上市行数下限。已有 ETF、指数及隔离角色不覆盖。新的退市/暂停 canonical 股票仅归档为 `unclassified`，供历史披露身份映射，不进入 active 行情 universe。
- `etf`、`hk`：复用现有平台身份治理；ETF 是官方 ETF 名录的角色，不以证券代码前缀推测。特殊 `T600018.SH`、待上市 `.OF` 等不剥前缀或猜交易所，原样入隔离表并留证。
- `indexes`：SSE/SZSE/CSI/SW 官方分页名录；明确 index 角色与来源；CSI 九千余条需真实分页，不能把单页 8000 当全量。
- `calendar --market SH|SZ|BJ|HK --start YYYY-MM-DD --end YYYY-MM-DD`：必须包含每个实际日历日期及明确 0/1 开市标记，不填周一至周五。北京复用上交所日历按 Tushare 官方关于沪深京一致的规则明确标记 `trade_cal:SSE-policy-BJ`，不是伪造 BSE 返回；北京历史最早为真实开市日 2021-11-15，命令行回看窗口会在此截定，不给尚未成立的北交所填交易日。
- `industry --version SW2014|SW2021`：两个独立版本、真实三级父子键；`industry-members --index-code ...` 只采 SW2021 官方 L3 成员的实际 in/out 日期，不把一级/二级首次日期强塞成相同日期。`is_new=Y` 代表最新分类记录，并不代表股票仍上市。

行情采集 `crawl_open_market_products.collect(...,sync_mirrors=True)` 同时落新不可变快照与已有 canonical/mirror。旧 `/stock/daily`、`daily-basic`、`adj-factors` 优先读真实存在的新快照，验证完整窗口/计数/内容哈希并分页，不能在损坏新权威存在时回退旧行情。没有新快照的存量部署保留原 canonical/mirror 一致性策略。

真实证据见同目录四份 `base-*-verification-20261106.json` 与 `base-real-verification-20261106.json`。真实 API 仅有限读取，数据落本地隔离 SQLite/随机本地 MariaDB schema，未修改远程生产库。

官方依据：[Tushare trade_cal](https://tushare.pro/document/2?doc_id=26) 明确沪深京日历规则；[北交所本所简介](https://www.bse.cn/company/introduce.html) 明确 2021-11-15 开市。

SW2021 当前归属与历史归属分开处理：`current_industry.py` 从经批次校验的三级分类沿真实 `parent_id` 解析一级、二级。三级原始 in/out 日期仅属于三级，父级不落推测生效日。旧 `SW` 表中有真实历史日期的映射优先；当前 SW2021 观察不能用于历史 as-of 查询。分类展示、财务行业分母及指数 158 复用这个解析器。财务比较明确返回 `population_as_of`、`membership_basis=current-SW2021-observation`、`historical_point_in_time=false`，表示当前成员的历史财务比较。

一级/二级财务分母必须验证其全部三级后代的最新成员批次（包括官方确认空集合）。少采一个叶子、成员批次过期或篡改均不能缩小分母求排名；合法新空批次会覆盖旧物理映射，旧成员不复活。指数暴露必须覆盖所有真实权重成员。混合批量股票按每股独立 native→不可变快照回退，Tushare 的 `801780.SI` 等指数代码必须经字典精确翻译为 `480000` 等行业代码，不能剥后缀混用。真实本地只读证明见 `sw2021-current-source-verification-20261106.json`：茅台三级上溯成功、字典511条、完整白酒叶子19只 active 治理成员；这不表示所有行业成员都已回填。

ETF源存在真实上市记录 `158008.OF`，该原行明确 `exchange=SZ`、`list_status=L`、`list_date=20260828`。仅同时满足明确SH/SZ交易所与真实非未来上市日时允许规范为交易所证券代码；没有交易所、待上市或未知日期仍隔离，不从名称/数字前缀推断。若原源同时含 `.SZ` 和 `.OF`，仅全部其他字段一致才合并为一个治理角色，原始两行均保留在审计；冲突时拒绝。离线重放真实1913原始行已验证 `158008.SZ` 正确角色，见 `etf-of-listing-alias-verification-20261106.json`。
