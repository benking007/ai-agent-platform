# open_market_record 写入与存储优化

2026-11-16。对应代码分支 codex/fin-data-snapshot-storage。此变更不直接操作生产库，不全表删除，不自动重建 InnoDB 表。

## 用途、写入服务与消费者

open_market_record 存开放接口的已采集业务明细；open_market_snapshot 是批次头，open_market_snapshot_meta 是来源、单位、覆盖窗口与校验元信息。它不是 MyBot 对话表，也不是可随意清空的 HTTP 缓存。部分资金流、概念关系、预测等数据在这里仍是实际事实来源。

写入服务：

- financial-collection.service：独立采集控制器，根据 open-market-runtime.json 等 manifest 启动子进程采集。
- fin-data.service：旧内置 APScheduler 仍保留采集命令；归属迁移未执行时可能与独立采集器重叠。

直接消费者：

- fin-data 的 /api/open-data/v1/market-products/*、market-consensus/*、market-aggregates/*、market-events/*、cls-market/* 及部分日线接口。
- 选股筛选、市场截面、行业/指数聚合、公告提取和一致预期等平台计算。

fin-data-compat 调用这些接口再转换为 /api/compat/v1 对外合同。网站、Bot和第三方客户在使用这些接口时构成间接消费者；不能把所有 Bot 分析都等同于直接查询此表。

## 旧行为与问题

1. 每次采集生成随机批次，整个结果窗口重新保存，即使内容相同也不去重。
2. 全市场实时feed逐标的单独追加，每分钟同时增长record、snapshot、meta。
3. 多个历史任务每6小时重采十年窗口；已经存在的历史行被反复复制。
4. prune_snapshots 被改为空操作，任务保留48小时等参数但删除量始终为0。
5. 读取优先新版本不等于删除旧版本；业务事实、采集版本和实时缓存混合累积。

## 本次实现

### 发布去重与事务

普通批次使用数据集、标的、窗口、来源、单位、存储模式和完整内容多重集确定稳定ID。同窗、同内容、不同分页行顺序重采只复用原批次；重复业务行的数量不被丢弃。

内容A→B→A时，最后一次A仍能成为最新观测；时间统一为UTC微秒，晚到输入不倒退既有观测时间。已有同ID损坏时，完整输入可原子重建明细和元信息，不只刷新一个成功时间。失败全部回滚。

批量发布按稳定顺序获取header行锁；同内容多进程竞争依靠数据库唯一键和排他锁，不依赖Python进程锁。外层事务仍由调用者提交/回滚。

### 实时行情

rt_* 每标的/交易日使用一个固定状态槽；CLS概念行情每概念/采集日也使用固定状态槽，报价与整代feed审计一起原子更新。保留跨交易日数据，不再保留每轮轮询版本；这不是新增逐tick回放功能。

非交易时段，真实行情和覆盖情况未改变时复用已经完整验证的批次，不写库也不假刷新 observed_at；收盘修订仍允许发布。仍保留受控上游取样以发现修订，没有擅自设定停止接收行情的时间。

collect_feed 不再直接绕过公共writer执行INSERT。一次5000标的发布仍使用批量SQL，不退化为每标的多次网络往返。

rt_cls_concept_feed 已加入独立collector归属集合，避免新库默认双调度。已有生产cron_tasks不会被seed悄悄改写，仍需部署人员按归属迁移检查。

### 历史增量

trade_date型长历史先完整回补；之后在物理完整校验已存窗口和所有payload哈希/日期后，只刷新31天修订尾部并补齐新日期。缺历史、损坏、空批次、水位或无法证明连续覆盖时不缩短回补。

只对超过180天的trade_date窗口启用；财报end_date/公告日等合同不擅自截短，避免遗漏旧报告重述。权威主表已有独立writer的五类数据仍只发布水位。

历史读端对大量滚动窗口采用有界分页和覆盖选择，保留行数、字节和扫描预算；不因存在第401份批次就直接拒绝有效历史。

### 有界压缩

prune 不再是空操作，也不是按年龄删除业务数据：

- 只清理已有可信新版本完全覆盖的旧版本。
- 逐行验证替代批次、内容哈希及旧业务日期覆盖。
- 保留唯一历史日期、起点后移后独有的窗口、空新批无法替代的旧数据、损坏/未知版本和水位依赖的旧JSON。
- 新窗口完整包含旧窗口且覆盖全部旧日期时，可移除旧副本；不会因为主表“看起来有数据”就批量删除JSON。
- 小批DELETE在同一旧snapshot事务中提交；不会留下已删半批但header仍声称完整的状态。
- 使用索引和主键游标，行/字节/候选/时间预算受限；不全表COUNT、不扫孤儿、不运行OPTIMIZE。

默认每批500个header候选、5万条“校验＋删除”操作、32MB校验正文、10秒软工作预算。数据库单条调用的等待仍受驱动/锁超时约束，不保证严格10秒墙钟截止。超大或异常候选会输出原因及部分ID，不能当成全部已回收。

## 部署与已有积压

1. 部署本版fin-data与独立collector，避免混跑旧随机追加writer。
2. 既有生产schema已经有(dataset,subject,captured_at)查询索引时不需要新增表。缺索引会阻止压缩并输出blocked_reason；部署人员在维护窗口通过显式migrate核对，不能在满盘时直接给大表盲目建索引。
3. 新writer只阻止今后的重复增长；旧8359万行不会因代码更新立刻消失。
4. 使用同一配置和数据库目标，先小批dry-run检查，再有界压缩，按输出和数据库压力调整批次数。

在 services/fin_data 工作目录执行：

~~~bash
# 仅缺结构且已确认数据库目标/备份/维护窗口时执行；此命令会执行DDL，不是只读检查
python scripts/open_market_runtime.py migrate

# 预览不会删除数据，也不会推进正式cursor
python scripts/open_market_runtime.py prune \
  --dry-run --batch-snapshots 100 --batches 1 \
  --max-records 50000 --max-bytes 32000000 --max-seconds 5

# 实际压缩；每批提交后原子保存cursor，可重复执行接续
python scripts/open_market_runtime.py prune \
  --batch-snapshots 500 --batches 12 \
  --max-records 50000 --max-bytes 32000000 --max-seconds 5 \
  --cursor-file data/open-market-prune-cursor.json
~~~

48小时是旧版本进入压缩候选的默认年龄，不是业务数据TTL。keep-latest参数也不意味着可以删除唯一日期。默认日更任务使用12批、每批5秒预算；积压较大时可在维护安排下重复执行上述有界命令。

输出关注：deleted_records、deleted_snapshots、scanned_snapshots、verified_bytes、skipped、oversized_snapshot_ids、next_cursor、has_more、blocked_reason。has_more为true代表尚有工作，不代表错误；blocked_reason或权限/schema异常需要先修复。dry-run只预览，不能用它的删除量声称已释放空间。

DELETE后的InnoDB空间通常可供表内复用，不等于物理文件立刻归还。现有58.7GB的物理缩减/重建须单独安排数据库维护、备份和可用空间评估，本代码不自动触发这类长DDL。

## 验证边界

相关测试覆盖SQLite、隔离且无TCP的MariaDB、跨进程发布、读写一致性、失败回滚、完整坏批修复、5000标的批量、闭市复用、历史增量和完整性、版本清理以及开放API消费者。

最终统一27个相关测试文件为298 passed、3 skipped、0 failed（10.02秒）。另补CLI缺索引必须退出非零的真实子进程回归1 passed，合计299个不同用例通过。3个跳过分别是2个仅适用于MySQL的合同在SQLite参数下跳过、1个旧TCP MySQL cron seed测试未配置；真实隔离InnoDB并发/事务用例已执行。

本结果是上述相关范围，不声称全仓测试全绿。扩展观察中的旧 test_db_connection_pool.py“所有MySQL连接集中于一个文件”断言，在未改动的三个既有直接连接器上也不满足；另一个data_board用例依赖QA环境未安装的NumPy。这两项不由本次快照代码改造处理，未混入通过数。

验证仅使用临时数据库和固定数据，不连接生产库、不请求金融供应商。生产表各数据集实际占比未在本次代码优化中重新统计。
