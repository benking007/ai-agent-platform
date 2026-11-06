# 独立金融数据平台生产运行

首次部署和完整运维步骤见 [详细部署说明](DEPLOYMENT.md)。

本目录把离线采集、显式迁移、读服务、API 网关、网站、图表和告警组成一个可部署单元。主站继续负责用户登录；门户只保存其自己的账户、API Key 摘要、授权策略和请求账本。ifund 是独立仓库，通过 `IFUND_SOURCE_DIR` 指定。

## 交付的运行边界

- `fin-data` 只挂载开放数据 GET 路由，不启动原爬虫、桌面 UI 或定时线程；`ifund` 只挂载服务 PAT 换 JWT 与开放数据路由。读服务启动和 HTTP 请求均不建表、不回填供应商。
- 两个采集服务使用同一套持久执行器，独立 SQLite 检查点保存在 `runtime-status` 卷。任务有明确证券/日期范围、源版本、完整分页、幂等记录和到期时间；进程组超时/停机取消、租约抢占及迟到结果隔离均生效。
- 库表迁移为单独的 `migrate` profile。运行中不自动 ALTER，源码/镜像回滚不删除新表和已采集事实。
- 仅 `edge` 在主机 `127.0.0.1:8020` 监听；既有网站反向代理负责 HTTPS。源服务、图表、Prometheus、Alertmanager 和告警收件箱不暴露主机端口。
- API 目录的“已实现字段”、源数据水位、适格范围和实际生产覆盖是不同信息。表存在、HTTP 200、历史验收样本和导入工具都不能证明生产全量数据已准备完成。

## 配置与部署

需要 Docker Engine 和 Compose v2.20+，MySQL 8.0+/MariaDB 10.11+。生产建议至少 4 核/8GB；读请求与采集的 CPU/内存分别限制，采集并发可按供应商授权和数据库能力调整。保留外部数据库备份及镜像版本，不把密钥写入仓库。

复制 `deploy/.env.example` 到 `/etc/financial-data/platform.env`，按实际配置填写，权限设为 `0600`。所有路径是主机绝对路径，变量值为字面值。供应商 token 是纯文本文件，不是 macOS RTF；token 文件和运维 token 文件放在 `0700` 父目录内，文件 `0444` 供容器不同非 root UID 读取。父目录阻止主机其他用户遍历。

`FINDATA_READ_DB_USER` 仅需对应金融库 SELECT。`IFUND_READ_DB_USER` 需要基金库 SELECT，以及 `api_tokens.last_used_at` 的 UPDATE（现有 PAT 换 JWT 会记录最后使用时间）；不授予业务表写权限。采集账号仅持有各自源库写权限。迁移按组织流程使用临时 DDL 账号（含新不可变事实守卫所需的 TRIGGER 权限；启用binlog的MySQL还需由DBA预先允许触发器创建，或由DBA安装守卫），迁移完成后恢复采集账号。网关账号仅访问其独立平台库。

主站要安装本批 `data_platform_sso` 代码并配置相同 `DATA_PLATFORM_CLIENT_ID`/`DATA_PLATFORM_CLIENT_SECRET`，注册的 `DATA_PLATFORM_REDIRECT_URI` 精确等于门户 HTTPS 源地址加 `/console-api/callback`。不能把任意 SPA 的 HTTP 200 当授权服务健康。ifund 服务 PAT 由 ifund 运维账号创建并可撤销，不使用个人临时登录 JWT。

基金基准角色文件参考 ifund 的 `config/open-data/fund-benchmark-roles.example.json`：只配置经过来源证明、与原始基准表达式完全一致的映射。未配置的基金会在分母中显示，不冒充零超额收益或自动猜测基准。

在本目录执行：

```sh
python3 scripts/deploy.py preflight --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py build --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py migrate --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py start --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py status --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py verify --env-file /etc/financial-data/platform.env
```

`migrate` 已包含 `--base-schema`，在全新源库显式安装治理基础结构及本批新增表；手工执行同一迁移可使用 `python scripts/migrate_open_platform.py --base-schema` 显式安装基础结构。ifund 的 migrate 命令已包含 `--base-schema`。采集任务清单可在启动前通过 `python -m runtime validate` 组合校验。供应商拒绝、实际源冲突、尚未披露、未核验证券角色或没有授权的数据不会变成成功空数据。

## 探活与数据验收

`/live` 仅用于进程探活。受 `COMPAT_OPS_TOKEN` 保护的 `/ops/readiness` 检查真实迁移、服务身份、授权配置及两个采集主管的新鲜心跳；响应另外提供 `data_status` 和逐接口覆盖；完整状态须覆盖296个有源数据接口，4个搜索/识别/图表计算入口无需独立采集任务，遗漏 manifest 不会缩小该分母。服务可正常运行并不意味着全部证券历史数据已灌满。

每个 API 的 `dataReadiness` 提供真实采集时间、到期时间、覆盖日期和分母。`not_disclosed`/`not_applicable` 是有来源证据且有到期时间的状态，不是零值，不作为数据 ready。仅明确允许适格性解释的聚合作业可用这些凭证继续处理其他已披露对象；抓取失败仍阻塞对应范围。公开查询对未核验窗口返回 50301。

首次全市场/长历史采集可能持续较久。运行器在发现证券范围、执行任务和写心跳时互不阻塞；单个证券失败不会锁死其他证券。真实源 `valid_until` 与 manifest 上限取最小值，旧缓存不能通过重新运行包装命令获得新的有效期。日终、实时、周报和公告分别遵守自身来源的日期/更新频次，休市不生成虚假行情。

`GET /ops/metrics` 只供内网 Prometheus；SQL 持久指标跨网关进程共享。每次 API 请求的 trace ID 可通过 `/ops/requests/{trace_id}` 关联配额预留和最终业务码。失败与取消不计成功数据单位；授权和资源请求限制仍生效。BIS 的无额外收费约束覆盖运维 units 覆盖值。

Alertmanager 已路由到同栈持久收件箱，不向外发送消息。内部 `GET http://operations-alert-receiver:8080/alerts` 需相同运维 Bearer；保留 firing 状态，resolved 记录清理周期30天。缺失主管心跳、上游失败率、未就绪查询和延迟分别告警。

## 压测、恢复和回滚

`services/fin_data_compat/scripts/load_test.py` 对已部署的只读 API 做有限速率测试，Key 只从 `COMPAT_LOAD_API_KEY` 读取。报告包含真实业务码、trace 去重、p95/p99 和并发期间探活延迟，非200或业务错误不能算成功。生产使用独立低权限验收 Key，避免占用用户配额。

容器异常后由 restart 策略恢复，过期租约可以重新领取；持久卷不能删除。执行中的供应商子进程属于整个进程组，停机30秒内完成终止。按原密钥及数据库配置启动同版本即可恢复检查点。

回滚代码：

```sh
python3 scripts/deploy.py rollback --env-file /etc/financial-data/platform.env --previous-version <已有镜像版本>
```

该操作只切换已存在的镜像，不逆向删除表、数据或检查点。数据库结构采用新增/兼容迁移，部署前备份仍必须由现有运维流程保留。停机使用 `stop`，不使用 `down -v`。


## 采集公平性与实时容量

日终、公告、基金和实时任务共享持久租约，作业间按上次领取时间轮转；每个作业有独立的 `max_parallel` 上限，证券母体较大的作业不会占满全部线程。存在实时任务且并发大于1时保留1个实时工作槽。缺失、损坏或删除的 scope 不会缩小原始范围分母；按日期分片的目录合并连续区间，按证券分片的共同时间窗取交集。

fin-data 和 ifund 使用同一挂载文件及相同 Tushare 全局限流协议；某个进程收到限流后，其他已等待的进程也重新预订请求槽。注入环境变量优先于旧工作副本的 `.env`。真实源有效期及尚未披露凭证到期前重新调度，不用完成时间给旧事实续期。


最新源存储版本为6，接口目录映射版本为5，两者独立。网关拒绝把旧源服务当本批新存储语义使用；部署时同时更新 ai-platform 和 ifund 两个仓库，再执行显式迁移。无需删除旧表或回滚数据。

运维可在网关容器执行 `python scripts/manage.py prune-diagnostics --days 30` 清理过期原始诊断记录；累计指标和数据调用账本保留。该命令适合接入现有每日维护调度。
