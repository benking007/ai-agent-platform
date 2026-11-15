# 独立 Agim 链路部署与回退

更新：2026-11-15。对应版本合同为 `contracts/harness/v1`。本说明针对预生产部署；生产切换须通过[验收矩阵](agim-harness-migration-and-acceptance.md)，不能把本机合成模型联调当作真实模型质量验收。

## 进程与凭证边界

| 进程 | 入口 | 数据与权限 | 网络 |
| --- | --- | --- | --- |
| Web / App | 现有产品构建 | 用户登录态；无服务签名或模型 key | 仅公开 InvstBot API |
| API | `invstbot_api.asgi:app`，role=`api` | 产品数据库；持久 admission / control / 查询 | 公开 HTTP；不启动 agent、调度、MCP 或 IM |
| Control | `python -m invstbot_api.control`，role=`control` | 平台数据库；服务与执行授权签名私钥 | 只出站连接指定 Agim 池，不监听公开 HTTP |
| Gateway | `python -m invstbot_api.gateway`，role=`gateway` | 平台数据库、模型密钥解密权限、平台工具/MCP | 私网 HTTPS/mTLS；访问批准的数据源及模型提供方 |
| Agim | `node dist-runtime/runtime-service/cli.js --config /absolute/service.json` | 独立 stateDir、原生 JSONL session；仅自己的服务签名私钥 | 私网 HTTPS/mTLS；出站仅 Gateway 和进程内随机认证 loopback relay |

Agim 不读取平台数据库、产品 JWT 密钥、供应商密钥或个人 Agim 配置。不要给 Agim systemd 单元加载平台 `.env`。不同服务使用不同 Unix 用户、TLS 叶证书、服务签名私钥；execution capability 的签名私钥只留在 Control。按接收端本地 ACL 限制 scope，服务自报 scope 不能扩权。

同一数据库允许多个只做持久请求的 API，但只允许一个 Control 拥有数据库控制锁。Gateway 持久调用状态支持副本间幂等和配额竞争；Agim 的 session 固定到 instance/runtime，不把同一个 stateDir 同时挂给两个写进程。`combined` 是旧部署模式，不能与新的 Control 并行运行。

现有平台上传及工具工作区仍使用文件存储。API、Control、Gateway 必须访问同一份 `UPLOAD_DIR` 和 `ARTIFACTS_ROOT`（同机目录或按相同平台布局挂载的受控共享卷）。数据库中的 blob/grant 不会自动复制所有旧 Domain 工作区文件。首批部署使用单 Gateway；多个 Gateway 的业务文件、并发 manifest 和故障接续须在 W7 分布式验收后开放，不能只凭 SQL 并发测试就宣称完成多节点部署。

## 安装与构建

平台和 Agim 分别构建、分别发布，避免用 Portal 的构建链启动服务。平台使用 Python 3.11 或更新的兼容版本（需要 `asyncio.timeout`）；本机验证为 Python 3.14.3、Node 24.14.0。

```bash
# 平台仓库；创建 InvstBot 自己的环境
cd services/invstbot
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

`requirements.txt` 复用共享库依赖声明，但运行环境属于 InvstBot，不依赖 `services/myfund/.venv`。将产品数据库配置、`INVSTBOT_ENV_FILE`、必要平台设置放到本服务配置中。示例中的文件路径均须替换为实际绝对路径。

```bash
# 单独的 Agim 仓库，Node 24.14 或更新的兼容版本
npm ci
AGIM_HARNESS_CONTRACT_FILE=/opt/invstbot/contracts/harness/v1/schema.json npm run build:runtime
cat dist-runtime/contracts/build.json
```

记录该文件中的 `runtime_version` 和 `build_sha`，再填写平台池配置。`build_sha` 是实际编译服务代码及合同的构建摘要，不是上游 Git 基线 SHA。打包内容包含 `dist-runtime`、生产 Node 依赖和服务配置；无需构建 Web SPA。Agim 仓库的 `docs/invstbot-headless-runtime.md` 描述其独立运行配置。

## 迁移先于启用

先备份数据库并确认原有平台 schema 已升级。新服务启动不执行 DDL，也不自动修补已有表。

```bash
cd /opt/invstbot/services/invstbot
INVSTBOT_SERVICE_ROLE=gateway .venv/bin/python -m invstbot_api.migrate --check
# 明确的部署步骤，核对数据库指向后执行
INVSTBOT_SERVICE_ROLE=gateway .venv/bin/python -m invstbot_api.migrate --apply
INVSTBOT_SERVICE_ROLE=gateway .venv/bin/python -m invstbot_api.migrate --check
```

迁移只创建 Harness 归属、模型 attempt 账务、Gateway 对象/调用、Control outbox/inbox/session/public stream、服务命令/用户事件，以及 W5 子执行的新表。W5 新增第六份 `20261115_agim_children.sql`，包含子执行权威表和私有 runtime、delivery、event 三表，仍须明确运行 `--apply`。MySQL DDL 会自动提交；中途失败应检查错误后重跑相同包，不应手工删除运行数据。迁移校验使用真实列查询与索引检查，权限错误不能当作“表不存在”。

## TLS 与签名配置

使用内部 CA 签发叶证书。服务端证书包含实际 DNS/IP 的 SAN，服务间连接的叶证书需具备对应 serverAuth/clientAuth 用途。接收端除验证 CA，还校验真实叶证书 DER 的 SHA-256 指纹与服务 JWT subject 的绑定；代理传入的证书头不参与授权。

生成 Control、Agim 各自的服务签名密钥，以及独立的 execution 签名密钥。例如先生成仅由 Control 持有的两把：

```bash
openssl genpkey -algorithm Ed25519 -out control-signing.key
openssl pkey -in control-signing.key -pubout -out control-signing.pub
openssl genpkey -algorithm Ed25519 -out execution-signing.key
openssl pkey -in execution-signing.key -pubout -out execution-signing.pub
chmod 600 control-signing.key execution-signing.key
```

再单独生成 Agim 服务签名 key，不能复用以上两把。当前 Gateway 作为接收端只配置公共信任，不需要持有服务 JWT 签名私钥；未来若作为其它私有服务的调用方，再分配它自己的签名身份。私钥不要提交仓库、放入浏览器配置、写入 SQL payload 或日志。

Control 的 `INVSTBOT_CONTROL_SIGNING_FILE` 指向：

```json
{
  "service": {
    "issuer": "invstbot-services",
    "kid": "control-202611",
    "private_key_file": "/etc/invstbot/control-signing.key"
  },
  "execution": {
    "issuer": "invstbot-executions",
    "kid": "execution-202611",
    "private_key_file": "/etc/invstbot/execution-signing.key"
  }
}
```

Gateway 的 `INVSTBOT_GATEWAY_TRUST_FILE` 为只含公钥的 JSON：

```json
{
  "audience": "gateway",
  "service_issuer": "invstbot-services",
  "execution_issuer": "invstbot-executions",
  "services": {
    "agim-harness": {
      "keys": {"agim-202611": "-----BEGIN PUBLIC KEY-----\n...\n-----END PUBLIC KEY-----\n"},
      "certificate_sha256": ["替换为64位小写十六进制叶证书DER摘要"],
      "scopes": ["gateway:read", "gateway:write", "models:call", "tools:call"]
    },
    "invstbot-control": {
      "keys": {"control-202611": "-----BEGIN PUBLIC KEY-----\n...\n-----END PUBLIC KEY-----\n"},
      "certificate_sha256": ["替换为Control叶证书摘要"],
      "scopes": ["gateway:read"]
    }
  },
  "execution_keys": {"execution-202611": "-----BEGIN PUBLIC KEY-----\n...\n-----END PUBLIC KEY-----\n"}
}
```

占位内容会校验失败，必须替换。Agim 的 trust 使用同一公共身份，但只接受 `invstbot-control` 的 `harness:read`、`harness:write`、`harness:control`，命名遵循其独立配置的 camelCase 字段。执行 cap 按 harness/gateway 分别签发，不能跨 audience 使用。私钥轮换时先发布接收方新公钥，再切发送方 kid，等待最长有效期及在途操作结束后移除旧公钥/证书指纹。

## 平台池与灰度

API、Control，以及允许派生 peer/wake 任务的 Gateway 加载相同的公开池与 Bot rollout 配置。Gateway 只安装持久 admission 策略，不读取 Control 签名私钥或启动消费者；缺少明确路由配置时不能默默让派生任务落入旧引擎。`INVSTBOT_AGIM_POOLS` 是一个 JSON 对象，每个值符合以下结构：

```json
{
  "shard-a": {
    "base_url": "https://agim-a.internal:8443",
    "ca_file": "/etc/invstbot/internal-ca.pem",
    "cert_file": "/etc/invstbot/control-tls.pem",
    "key_file": "/etc/invstbot/control-tls.key",
    "instance_id": "agim-a",
    "runtime_version": "从build.json填写",
    "build_sha": "从build.json填写"
  }
}
```

```dotenv
INVSTBOT_HARNESS_BACKEND=agim
INVSTBOT_AGIM_PRIMARY_POOL=shard-a
# 初始为空，不接收任何新Agim Bot；只在验收后填测试Bot ID
INVSTBOT_AGIM_BOT_IDS=
INVSTBOT_AGIM_MAX_PARALLEL=2
INVSTBOT_CONTROL_SIGNING_FILE=/etc/invstbot/control-signing.json
```

`INVSTBOT_AGIM_BOT_IDS=14,23` 只接指定 Bot；`*` 才是全量。不要仅因配置了服务地址就打开全量。单个 run 的引擎、runtime pin 和 billing owner 一经保存不能改写，切换池只影响新 run。升级时同时保留旧池条目，直到该版本的任务、session 和未知副作用已完成处理。

## W5 子任务协作

W5 需要双端同版合同、具有 `child-executions` feature 的 Agim 构建及上述第六份迁移。Node 的 SQLite 执行身份迁移保留根 `(run_id,fence)` 唯一性，另建 child 身份域；不要将旧二进制直接指向已迁移的 stateDir。先完成状态备份，在测试池核对 `build.json`，再给新 run 固定对应 runtime/build。

平台对新建 run 默认冻结：最大深度 1、全程最多 4 个 child、同时最多 2 个。Control 可显式调整：

```dotenv
INVSTBOT_AGIM_MAX_CHILDREN=4
INVSTBOT_AGIM_MAX_PARALLEL_CHILDREN=2
```

任一配置为 0 只关闭新建 run 的派发权限，不更改已冻结的 limits，不卸载旧 child 的恢复、撤权或费用核对。Control 始终启动 ChildSupervisor。它使用私有 inbox/outbox 收集子报告，不创建产品会话或 Page，也不调用根 finalizer。

child 仅可执行根计划中已就绪的 research/evidence/calculate/verify 切片，使用独立 session、执行身份和受限只读工具。默认局部上限为 180 秒活动时间、300 秒绝对有效期、累计输入 64,000 token、累计输出 8,192 token、8 个 model step、12 个 API attempt、16 次工具调用；均不能超过根限制，全部用量仍合并消耗同一根预算和点数。子任务不能抬高或使用根 final 保留。

`dispatch_child` 立即返回持久 receipt；主代理通过 `join_children` / `read_child_result` 获取平台验收的材料。派发成功、原生执行 closed 或自行声称完成都不能推进根 TODO。主任务停止、暂停、失租、切换计划或进入 finalizing 会撤销活动子任务；未知费用继续保留占额。重启只能恢复已持久化的收件、ACK 和终态，不自动重新发送未知模型请求。

运行容量须覆盖父任务和子任务：若允许两个根任务同时各执行两个 child，Agim `maxExecutions` 至少需要 6，并结合 Gateway 的并发及机器资源设置；仅增加 child 数不增加根预算。生产负载和真实模型质量仍须通过发布门。

## 启动顺序与健康检查

1. 明确迁移并通过 `migrate --check`。
2. 启动 Gateway，再启动 Agim。Agim 对外只开放内部 mTLS listener，防火墙拒绝公网入站。
3. 停止旧 combined 服务，再启动 Control；确认数据库排他控制锁及关键组件就绪。
4. 启动一个或多个 API，前端继续只请求 API，不连接 Agim/Gateway。
5. 灰度 Bot 完成问候、工具读取、排队、停止、审批、断线恢复及点数对账后，才扩大白名单。

Gateway 环境：

```dotenv
INVSTBOT_SERVICE_ROLE=gateway
INVSTBOT_GATEWAY_HOST=127.0.0.1
INVSTBOT_GATEWAY_PORT=8092
INVSTBOT_GATEWAY_TLS_CERT=/etc/invstbot/gateway-tls.pem
INVSTBOT_GATEWAY_TLS_KEY=/etc/invstbot/gateway-tls.key
INVSTBOT_GATEWAY_TLS_CLIENT_CA=/etc/invstbot/internal-ca.pem
INVSTBOT_GATEWAY_TRUST_FILE=/etc/invstbot/gateway-trust.json
INVSTBOT_GATEWAY_CHECK_CA=/etc/invstbot/internal-ca.pem
INVSTBOT_GATEWAY_CHECK_CERT=/etc/invstbot/health-client.pem
INVSTBOT_GATEWAY_CHECK_KEY=/etc/invstbot/health-client.key
```

```bash
INVSTBOT_SERVICE_ROLE=gateway bash deploy.sh systemd-install
INVSTBOT_SERVICE_ROLE=control bash deploy.sh systemd-install
INVSTBOT_SERVICE_ROLE=api bash deploy.sh systemd-install
INVSTBOT_SERVICE_ROLE=gateway .venv/bin/python -m invstbot_api.gateway --check
```

Gateway `--check` 真实通过 TLS 访问 `/health/ready` 并检查数据库就绪，不把端口监听或 SPA HTML 当健康。Control 的 ready 文件仅表示其 lifespan 就绪；部署脚本同时核对进程与关键组件，进程死亡或组件退出后文件撤销。API 检查 `/api/health`。Agim 的能力握手必须精确匹配协议、codec、功能集和实际 runtime/build pin。

Agim systemd 单元建议使用独立用户、`WorkingDirectory` 为不可写构建目录、`ReadWritePaths` 仅 stateDir、`NoNewPrivileges=true`、`ProtectSystem=strict`，`HOME` 指向专用空目录。配置 `Restart=on-failure`，允许 SIGTERM 有限时间保存检查点。容器/主机出站策略只放行 Gateway；不要依赖提示词限制直连模型或公网。

## 恢复、观测与回退

SQL 是产品权威。Control outbox 的 create/control 使用稳定 ID；超时不能另建 execution。私有事件通过同事务 inbox 去重、产品验收、结果落库和公共投影后才 ACK；过期游标通过带摘要的完整快照恢复。Agim 原生 session 使用单写者锁与 revision CAS，未知写结果查询持久 receipt，不自动重做。取消先提交平台 fence，旧 token 即使签名未过期也不能开始新调用。

观察 run/execution/session/fence、outbox 未确认数量及年龄、事件投影游标、lease 续约、Gateway 调用 unknown、model attempt reserved/settled/unknown、final hold 与账户 reserved 守恒。记录安全错误码、耗时及相关 ID，不记录服务 JWT、执行 capability、密钥或完整原始模型 reasoning。

回退先将 `INVSTBOT_AGIM_BOT_IDS` 设为空并保留 `INVSTBOT_HARNESS_BACKEND=agim` 与旧池，停止新 Agim admission；让已有任务完成或显式取消并核查未知调用。不要把已固定 Agim 的运行中任务交给 legacy 重试。确认旧任务已收口后再停 Control/Gateway/Agim，最后切回旧 combined 配置。**不要删除账务、对象、审批、outbox/inbox 或 session 记录作为回退手段。**

## 本机可重复验收

```bash
DB_ENGINE=sqlite PYTHONPATH=services/myfund:services/invstbot \
  .artifacts/qa-venv/bin/python -m pytest -q services/invstbot/tests

DB_ENGINE=sqlite PYTHONPATH=services/myfund:services/invstbot \
AGIM_RUNTIME_DIR=/absolute/agim-checkout AGIM_NODE_BIN=/absolute/node \
  .artifacts/qa-venv/bin/python -m pytest -q services/invstbot/tests/test_harness_process_e2e.py
```

第二项启动真实 Node 服务和 HTTPS Gateway，使用临时 SQLite、临时 CA/私钥及合成提供方响应；原生 AgentHarness、平台工具 handler、任务验收和账务是实际实现。真实模型研究质量、真实业务数据和生产负载仍须按验收矩阵另行记录，不能用这项测试的合成输出替代。
