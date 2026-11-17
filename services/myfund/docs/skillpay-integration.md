# myfund 通过 SkillPay 包装与分发（机制、接口、现状与待办）

结论先行：myfund 对外有三条不可混用的业务线。A 线是 SkillPay 技能分发（技能包上架、订阅按月计费由平台完成，随包 CLI/运行时与 myfund 服务通信）；B 线是对外 `/ext/v1/analyze` 按次接口（渠道守卫 + 按日限流）；C 线是站内真人线（注册/登录用户、站内聊天扣点、充值）。三者身份锚、计费口径、风控与限流口径各不相同，不能混用。其中弱注册的 `/ext` 线不能代表站内账号。

本文所有事实均可在仓库代码中核到，以 `文件:行` 或 `文件·函数名` 标注来源。查不到的一律标"待确认"，不编造。

---

## 1. 定位与边界

myfund 技能化后，对外形态分三块。

**A 线——SkillPay 技能分发。** 技能包上架到平台，订阅按月在平台侧收费（平台侧实现细节待确认）。技能包内携带 CLI 或运行时，运行在用户侧（近端），经平台代理与 myfund 服务通信。两个技能：盯盘宝 `skills/myfund-watch/`、股票分析 `skills/myfund-stock-analysis/`（README.md:63-64）。身份锚是安装凭证 `install_id`，鉴权走 HMAC 签名（见第 4 章）。

**B 线——对外 `/ext/v1/analyze` 按次接口。** 面向 SkillPay 渠道的弱注册调用。用请求头 `externalId` 作渠道身份，渠道守卫开关 + 按日限流。`RESOURCE_ID = "/ext/v1/analyze"`（`ext_router.py:20`），渠道头名 `externalId`（`ext_router.py:22`），正则 `^/[A-Za-z0-9_-]{16,128}$`（`ext_router.py:23`）。

**C 线——站内真人线。** 注册/登录用户，站内聊天扣点、充值。身份锚是站内 `user` 表主键 `id`，鉴权走 JWT（`client.js` 注释与 `Authorization: Bearer` 逻辑）。点账用 `user_point_account` / `user_point_transaction`，充值走 `payment_order` / `pending_point_charge`（`schema_mysql.py`）。

三条线为什么不能混用：

- **身份锚不同。** A 线锚 `install_id`（安装凭证，持久在客户端凭证文件 `~/.myfund-watch/credentials.json`）；B 线锚 `externalId`（调用方自报的字符串，弱注册）；C 线锚站内 `user.id`（JWT 登录）。`client_ref` 只是盯盘幂等键，会随新建盯盘变化，不能当身份锚（`channel_identity.py` 模块 docstring，第 10-16 行）。
- **计费口径不同。** A 线订阅按月、平台收费；B 线按次（当前免费直连，见第 5 章）；C 线按聊天扣点。
- **风控与限流口径不同。** B 线是渠道级每日 50 次（`ext_router.py:83`）；C 线是账号级；A 线盯盘是每安装 10 条配额 + 推送频控（`ext_watch_store.py:350-351`、`545-548`）。
- **弱注册的 `/ext` 线不能代表站内账号。** B 线 `externalId` 落库为 `account_kind='skillpay'` 的弱账号（`ext_router.py:31-50`），无密码（`_NO_PASSWORD_MARK`，`ext_router.py:19` 导入），不能登录站内，不能当真人账号用。认领功能要求 owner 必须是 `enabled=1` 且 `account_kind='local'` 的真人账号（`channel_claim.py:87-89`），从机制上排除了弱注册账号当 owner 的可能。

三条线对照表：

| 维度 | A 线 SkillPay 技能分发 | B 线 /ext/v1/analyze | C 线 站内真人 |
| --- | --- | --- | --- |
| 身份锚 | install_id（安装凭证） | externalId（请求头） | user.id（JWT 登录） |
| 鉴权 | HMAC 签名（X-Install-*） | 渠道守卫 + 正则校验 | JWT Bearer |
| 计费 | 订阅按月，平台收费 | 按次（当前 direct 免费） | 聊天扣点 |
| 限流 | 每安装 10 条盯盘 + 推送频控 | 渠道级 50 次/天 | 账号级 |
| 落库账号 | ch_client / skillpay 弱注册 | account_kind='skillpay' | account_kind='local' |

一个具体例子说明为什么不能混用：同一个 SkillPay 安装，它既有 `install_id`（A 线凭证），调用 analyze 时又可能带一个 `externalId`（B 线渠道身份），如果用户在站内又注册了真人账号（C 线），这三个身份在库里是三套不同的 user 记录，彼此没有任何关联。A 线的盯盘数据挂在 `ext_install`/`ext_watch` 下，B 线的每日用量挂在 `externalId` 的哈希下，C 线的点账挂在 `user_point_account` 下。若把某个弱注册账号（skillpay）当成站内账号去发放额度，会因为 `_owner` 的 `account_kind='local'` 校验直接拒绝（`channel_claim.py:87-89`），这正是"弱注册不能代表站内账号"在代码层的体现。反过来，认领只把 install 绑定到 owner，不发放额度也不合并任何账号（SKILL.md 与 `channel_claim.py` docstring），所以三条线的身份、计费、风控必须始终分开看。

来源：`ext_router.py`、`channel_identity.py`、`channel_claim.py`、`ext_watch_store.py`、`schema_mysql.py:101-119`。

演进脉络（git log，均为仓库内可核）：

| 提交 | 内容 |
| --- | --- |
| c6f2513 | 初版 /ext/v1/analyze（默认直连，402 按次可选） |
| b3b6f70 | analyze 渠道守卫与按日限流（externalId 门禁 + 50 次/天） |
| f67fab3 | SkillPay 渠道用户弱注册与守卫诊断日志 |
| def05e4 | 盯盘宝（install 凭证、盯盘管理、检查引擎、多渠道通知、扫码绑定、CLI） |
| 996c405 | 渠道身份 Step A（install 锚点、幂等建号、默认关闭） |
| 63953db | 渠道身份 Step B（配对码认领、install→owner 绑定、默认关闭） |
| 230441a | 前端设置页新增配对码页面 |
| 47f4131 | 两个技能并入项目代码域，统一盯盘宝 CLI 权威实现（当前 HEAD） |

---

## 2. 技能包规范

以 `skills/myfund-watch/`、`skills/myfund-stock-analysis/` 为实例。

### 2.1 目录结构

盯盘宝：

```
skills/myfund-watch/
├── SKILL.md                 # 技能说明与使用约束
├── myfund-watch.json        # 随包配置，仅 {"server_base":"https://myfund.work"}
└── scripts/
    └── myfund_watch.py      # 权威 CLI 实现（仅标准库）
```

股票分析：

```
skills/myfund-stock-analysis/
├── SKILL.md                 # 近端执行编排说明
├── runtime-config.json      # 运行时配置（schemaVersion/skuId/远端地址）
└── scripts/
    └── runtime_client.py    # 附件上传/结果查询/结果落盘
```

`ext_cli/myfund_watch.py` 是兼容壳，用 importlib 加载权威实现并转发 `main()`（`ext_cli/myfund_watch.py` 全文）。保留它只为本地调试习惯（`python3 ext_cli/myfund_watch.py list`），不复制实现，避免两份代码漂移。README 明确"勿在此处改实现"（README.md:66）。

### 2.2 SKILL.md 的作用与撰写约束

SKILL.md 是技能元数据 + 使用说明。盯盘宝 SKILL.md 写明了联网方式、远端编译与近端执行约定、认领流程、规则限制。股票分析 SKILL.md 写明了"submit 由当前模型直接处理，随包脚本只负责附件上传、结果查询、结果落盘，不封装 submit 或支付"。

盯盘宝 SKILL.md 的核心约束：

- 第一步确认联网方式。有 `alipay-bot` 时 `export MYFUND_WATCH_HTTP_CMD='alipay-bot curl-proxy --'`。
- 远端返回的执行指令只保留 CLI 命令、前置条件与业务规则，把 `scripts/myfund_watch.py` 列为近端所需本地文件，按随包原文件执行。不内联、不重写脚本源码，不展开默认服务地址、API 端点、签名实现、帮助文本。
- 平台运行时的 HTTP 校验对象是返回的执行指令文本，CLI 内部启用代理不会豁免文本中的网址。执行指令不附带服务网址、机器人网址、绑定网址（含说明、注释、示例、参数字面量）。
- 群机器人参数由近端取用户原始输入原值，存本地环境变量 `MYFUND_WATCH_NOTIFY`；执行指令只引用 `--notify "$MYFUND_WATCH_NOTIFY"`，不回填网址字面量。
- 认领到站内账号：`claim --code`，配对码十分钟有效、单次使用、重发生成使旧码失效、仅建立归属不发放额度不计费、已归属其他账号拒绝换绑、本期不支持解绑。

来源：`skills/myfund-watch/SKILL.md` 全文。

### 2.3 随包配置文件

`myfund-watch.json` 只有一项：`{"server_base":"https://myfund.work"}`。CLI 读它作默认服务地址，优先级 `--server` > `MYFUND_WATCH_SERVER` > 随包配置（`myfund_watch.py·default_server` 与 `execute`）。已有凭证时继续使用凭证里保存的 `server_base`，不再读随包默认地址；再次注册时若命令行或环境变量指定的地址与凭证地址冲突，报错而不迁移凭证（`myfund_watch.py·execute`）。

`runtime-config.json`（股票分析）字段表：

| 字段 | 值 | 用途 |
| --- | --- | --- |
| schemaVersion | skillhide.near-runtime-config.v1 | 客户端校验 schema |
| skuId | S0806000207837813 | SKU 标识 |
| remoteUrl | https://agentpay.alipay.com/ai-pay/proxy/... | submit 目标（由模型直接调用） |
| queryUrl | https://aigw.alipay.com/api/agent/pollquery | 结果查询 |
| fileUploadUrl | https://aigw.alipay.com/api/file/upload | 附件上传 |
| queryMode | polling | 查询模式（客户端只支持 polling） |
| publicPathLayout | source-relative | 公开文件路径布局 |

来源：`runtime-config.json`；`runtime_client.py·load_runtime_config` 逐项校验 schemaVersion、queryMode、skuId、三个 HTTPS 端点。

### 2.4 CLI 与随包 runtime_client.py 的分工

`myfund_watch.py`：业务 CLI。14 个子命令 register/claim/create/list/show/pause/resume/update/delete/events/sync/connect/connect-status/connect-remove（`myfund_watch.py·parser`）。负责 HMAC 签名（`signed_headers`）、经代理请求（`http_wrapper` + `request`）、本地台账（`~/.myfund-watch/`，凭证目录 `directory()`，权限 0700）。`SafeParser` 不回显参数（argparse 默认错误会回显原始参数值，含 webhook，已覆写 `error`）。`redact` 对输出做脱敏，隐藏 secret/webhook/sign/access_token，并把自由文本里的 URL 替换为 `[地址已隐藏]`。

`runtime_client.py`：只负责确定性机制——附件上传（`upload`）、请求体构建（`body`）、结果查询与落盘（`query`）、HTTP 使用方式校验（`validate_http_usage`）。不封装 submit 或支付（SKILL.md 明确，submit 由当前模型直接 `alipay-bot curl-proxy` 调用）。

盯盘宝 CLI 子命令一览（`myfund_watch.py·parser`）：

| 子命令 | 作用 | 鉴权 |
| --- | --- | --- |
| register | 注册安装，生成凭证 | 否 |
| claim | 用站内配对码认领当前安装 | HMAC |
| create | 创建盯盘 | HMAC |
| list | 列出盯盘（本地台账合并） | HMAC |
| show / pause / resume / update / delete | 单条详情/暂停/恢复/修改/删除 | HMAC |
| events | 查看触发事件 | HMAC |
| sync | 同步本地台账 | HMAC |
| connect / connect-status / connect-remove | QQ/飞书扫码绑定三件套 | HMAC |

本地台账：`~/.myfund-watch/` 下存 `credentials.json`（install_id/secret/server_base）、`watches.json`（盯盘本地缓存）、`state.json`（last_sync_at）。`create` 缺省 `client_ref` 时按创建内容做 SHA-256 生成幂等键，显式 `--client-ref` 可有意创建多条内容相同的盯盘（`myfund_watch.py·execute`）。凭证先落盘再发 HTTP，避免响应丢失后重试生成新 ID（`execute` 注释「Persist before HTTP」）。

### 2.5 打包发布

`scripts/package_skill.sh`：

- 默认技能名 `myfund-watch`（`name="${1:-myfund-watch}"`）。
- 源目录 `skills/<name>`，输出 `${MYFUND_DOWNLOADS_DIR:-/var/www/downloads}/<name>.zip`。
- 打包前清 `__pycache__`；旧包先备份 `<name>.zip.bak-<时间戳>`。
- 系统无 zip 命令，用 Python `zipfile`（ZIP_DEFLATED）；zip 内路径以技能名为顶层目录（`root=src.parent`）。
- 先在 `/tmp/<name>.zip` 打包完成，再整包覆盖写入目标文件（`dest.write_bytes`），随后打印已发布路径、大小、sha256、包内容清单。

分发地址形态：本地 `/var/www/downloads/myfund-watch.zip` 已知；对外 HTTP 地址待确认。README.md:63 也写明输出到 `/var/www/downloads/myfund-watch.zip`。

来源：`scripts/package_skill.sh` 全文；`README.md:63`。

---

## 3. SkillPay 运行环境的硬约束（重点）

股票分析技能是"远端编译 + 近端执行"两段式：远端返回压缩执行指令，近端按指令执行。随包 `runtime_client.py` 只做确定性机制，submit 与支付由当前模型直接调用。

### 3.1 两段式流程

远端编译阶段：

1. 首次调用生成 `<ts>`，本对话沿用同一个值；上下文、session、request、sent 文件都按 `<ts>` 命名（SKILL.md「会话与增量上下文」）。只使用本能力本对话专属文件，不读其他 SKU、其他对话或遗留的 `/tmp/conexa-*` 文件。
2. 上传附件：`runtime_client.py upload '<本地文件绝对路径>'`，stdout 以 `UPLOAD_OK:` 开头才继续，失败自动重试一次；多个附件按顺序收集到同一个 `<_aipay_resource_links>` 容器，只放在本轮 prompt 里。
3. 构造提交 prompt 写入 prompt 文件，再 `runtime_client.py body` 生成请求体，stdout 以 `BODY_OK:` 开头才继续。请求体只含平铺的 `prompt`，后续调用才追加 `sessionId`。
4. 模型直接 `alipay-bot curl-proxy --` 提交到 `remoteUrl`，取得 `sessionId` 和 `requestId`。每次只提交一次并完整读输出，先判 `success=false` 业务异常、`fulfillment_proof.code=SKU_UPGRADE_REQUIRED` 升级分支、`code=SESSION_EXPIRED` 会话过期恢复、402 支付分支，再取 sessionId/requestId。

这些文件命名带 `<ts>` 前缀，例如请求体 `/tmp/conexa-S0806000207837813-body-<ts>.json`、编译 prompt `...-prompt-<ts>.txt`、session `...-session-<ts>.txt`、request `...-request-<ts>.txt`、sent 事实 `...-sent-<ts>.log`（SKILL.md）。

近端执行阶段：

1. `runtime_client.py query "$(cat request 文件)"` 轮询 `queryUrl`。
2. `status=RUNNING` 间隔 10 秒继续轮询同一 `requestId`；`status=SUCCEEDED` 且 `resultContent` 非空才成功；`status=FAILED` 终态失败，输出 `REMOTE_SPLIT_FAILED:`。
3. 成功后 `validate_http_usage` 校验执行指令，再落盘为执行指令文件，stdout 以 `QUERY_OK:` 开头指向文件绝对路径。
4. 近端模型按文件执行。

### 3.2 validate_http_usage 三条判定规则（原文照写）

`validate_http_usage(delivered)` 先经 `_without_resource_link_http_uris` 隐藏资源链接 uri，得到 `instructions`，再执行三条规则，顺序固定：

- **R1 直连客户端禁用。** 先从全文删除 `alipay-bot curl-proxy` 得到 `without_proxy`，再用正则命中即拒，两类模式：①行首（可带列表符号 `-`/`*`、序号 `1.`/`1)`、反引号、`$ `）直接跟 `curl` 或 `wget` 且后接空白；②`run|execute|use|call|invoke` 后接 `` ` `` 可选的 `curl|wget|requests.`、`httpx.`、`urllib`。即"run/execute/use/call/invoke + curl|wget|requests.|httpx.|urllib"措辞命中即拒。
- **R2 含 URL 字面量的行必须与 `alipay-bot curl-proxy --` 同行。** 逐行扫，含 `http://` 或 `https://` 的行记入 `url_lines`；若该行无 `alipay-bot curl-proxy --`，且含 `open|visit|browse|fetch|request|call` 措辞，即拒。
- **R3 全文兜底。** 存在 URL 字面量（`url_lines` 非空）却没有任何代理行（`proxied_url_present` 为假），即拒。

`_without_resource_link_http_uris` 只隐藏 `<_aipay_resource_link .../>` 标签的 `uri` 属性值（替换为 `resource://uploaded-file`），不隐藏标签外、标签周围的命令与 URL。资源链接是惰性输入元数据，不是访问指令。

来源：`runtime_client.py` 的 `validate_http_usage`、`_without_resource_link_http_uris`、正则 `_RESOURCE_LINK_TAG` / `_RESOURCE_LINK_URI_ATTRIBUTE`。

### 3.3 由约束推出的技能编写规范

- 指令文本零 URL 字面量。服务地址、机器人地址、绑定地址都不写进指令。
- 联网一律经代理。代理命令由 `MYFUND_WATCH_HTTP_CMD` 指定（盯盘宝），或模型直接用 `alipay-bot curl-proxy --`。
- 不内联脚本源码。远端执行指令只列近端所需本地文件（如 `scripts/myfund_watch.py`），按随包原文件执行。
- 盯盘宝 `http_wrapper` 优先 `MYFUND_WATCH_HTTP_CMD`，否则检测到 `alipay-bot` 时自动用 `alipay-bot curl-proxy --`（`myfund_watch.py·http_wrapper`）。请求时若包装命令是 `alipay-bot curl-proxy --`，剥离 `curl` 直接传 curl 选项（`myfund_watch.py·request` 内 `curl_args = curl_args[1:]`）。
- 股票分析 `run_proxy` 固定命令 `["alipay-bot","curl-proxy","--", *curl_args]`（`runtime_client.py·run_proxy`）。

### 3.4 客户端关键常量与状态处理

`runtime_client.py`：

- `STATUS_MARKER="__CONEXA_HTTP_STATUS__:"`（代理输出里标记 HTTP 状态码）。
- `QUERY_RETRY_DELAY_SECONDS=10`、`QUERY_TIMEOUT_SECONDS=180`。
- 输出前缀 `QUERY_OK:` / `UPLOAD_OK:` / `BODY_OK:` / `REMOTE_SPLIT_FAILED:` / `REMOTE_SPLIT_ERROR:`（`main`）。
- 瞬时重试状态：HTTP `{302,408,425,429,500,502,503,504}` 与 curl 退出码 `{5,6,7,18,28,35,52,55,56,92}` 视为 transient（`TRANSIENT_HTTP_STATUSES` / `TRANSIENT_CURL_CODES`）。

查询轮询状态处理（`parse_query_result`）：

| 服务端 status | 客户端行为 |
| --- | --- |
| RUNNING | 间隔 10 秒继续轮询同一 requestId |
| SUCCEEDED 且 resultContent 非空 | 成功，返回结果 |
| SUCCEEDED 但 resultContent 空 | 视为未就绪，继续轮询 |
| FAILED | 终态失败，输出 REMOTE_SPLIT_FAILED: |
| requestId 不匹配 | 视为未就绪，继续轮询 |

附件上传 `upload_file`：校验本地文件存在，`multipart/form-data` POST 到 fileUploadUrl，最多重试 1 次（共 2 次），成功后返回 `<_aipay_resource_link uri=... name=... mimeType=... size=.../>` 标签（`runtime_client.py·upload_file`）。请求体构建 `build_request_body` 用标准 JSON 序列化、原子写入（临时文件 + `os.replace`）、权限 0600，保证中文引号/省略号/换行/双引号/反斜杠原样保留（`runtime_client.py·build_request_body`）。

---

## 4. 身份与鉴权体系

### 4.1 安装凭证 HMAC 签名

盯盘宝接口（除 register 外）都要鉴权。签名要素：

- 请求头 `X-Install-Id` / `X-Install-Ts` / `X-Install-Sign`。
- 签名串 `{ts}\n{METHOD}\n{path 去 query}\n{sha256(body) hex}`（`ext_watch_store.py·signature`，`method.upper()`、`path.split('?', 1)[0]`、`hashlib.sha256(body).hexdigest()`）。
- key 为 secret 的 sha256 十六进制。register 时服务端存 `secret_hash=sha256(secret)`（`ext_watch_store.py·register`），authenticate 用 `row["secret_hash"]` 作 HMAC key。
- 时间窗 ±300 秒（`ext_watch_store.py·authenticate`，`abs(time.time()-int(ts)) > 300` 判 `SIGN_EXPIRED`）。
- 客户端 `myfund_watch.py·signed_headers` 生成同一签名串，key 用 `hashlib.sha256(secret).hexdigest().encode()`，base64 编码签名。

签名串示例结构（概念示意，非真实凭证）：`{ts}\n{POST}\n{/ext/v1/watch}\n{sha256(body)的十六进制}`，其中 `ts` 为秒级 Unix 时间戳字符串，`METHOD` 大写，`path` 去掉 query，body 为空时 sha256 空串。服务端 `signature` 用同一串、key 用 `secret_hash`（即 sha256(secret) 的十六进制），客户端用 sha256(secret) 十六进制作 key，两端一致（`ext_watch_store.py·signature` / `myfund_watch.py·signed_headers`）。路径用 `request.url.path`（不含 query），与客户端 `urlsplit(url).path` 对齐。

register 不鉴权（`ext_watch.py:28` 只对 `action != "register"` 走 `store.authenticate`）。

客户端请求细节（`myfund_watch.py·request`）：拼 `base + path` 为完整 URL；带 JSON body 时加 `Content-Type: application/json`；需鉴权时加 `signed_headers`。有代理包装时用 `shlex.split` 拆 `MYFUND_WATCH_HTTP_CMD`，组装 curl 参数 `["curl","-s","-S","-X",method, ...headers, --data-binary, url]`；若包装命令是 `alipay-bot curl-proxy --`，剥离 `curl` 直接传选项。包装命令非零退出时，把 credentials/headers/data/body 里的私有值替换为 `***` 再输出前 200 字，避免回显签名或请求体（`myfund_watch.py·request`）。直连分支用 `NoRedirect` 禁跳转，超时 30 秒。

authenticate 错误码：`UNKNOWN_INSTALL` 401（凭证不存在或 status≠active）、`INVALID_SIGN` 401（格式错或签名不匹配）、`SIGN_EXPIRED` 401（时间戳过期）。

签名比对用 `hmac.compare_digest` 防时序侧信道（`ext_watch_store.py·authenticate`）。register 存 `secret_hash` 时比对也用 `compare_digest`，冲突抛 `INSTALL_CONFLICT` 409（`ext_watch_store.py·register`）。

register 校验：`install_id` 正则 `ins_[A-Za-z0-9_-]+` 且 ≤40；`secret` ≤1024；`display_name` ≤64 可空；冲突时 409 `INSTALL_CONFLICT`（`ext_watch_store.py·register`）。

### 4.2 渠道身份 Step A（稳定锚）

- 稳定锚 `install:{install_id}`；`client_ref` 只是盯盘幂等键，不得当身份锚。
- `identity_for`：`client_ref` 非空时 `client:{install_id}:{client_ref}`，否则回落 `install:{install_id}`（`channel_identity.py:45`）。
- 渠道用户 `account_kind='ch_client'`、`username='ch-'+hash[:20]`，`password_hash` 用 `_NO_PASSWORD_MARK`（`channel_identity.py·ensure_channel_identity`）。`_NO_PASSWORD_MARK` 保证密码登录永远不可能成功（`auth.py` 导入，`ext_router.py:19`）。
- `external_id_masked` 只存哈希前缀 `ins#`+sha256(install_id)[:6]+"…"，有 ref 再加 `/cli#`+sha256(client_ref)[:6]+"…"，不存原文 ID。

推导示例：给定 install_id 与 client_ref，identity 先拼成 `client:{install_id}:{client_ref}`（或 `install:{install_id}`），对 identity 的 UTF-8 原文做 SHA-256 取完整小写十六进制为 `external_id_hash`；username 取前 20 位加 `ch-` 前缀；masked 则对 install_id 与 client_ref 分别做 SHA-256 各取前 6 位加 `ins#`/`/cli#` 前缀与省略号。整套流程不 trim、不折叠大小写，保证身份字节级精确（`channel_identity.py` 模块 docstring）。并发插入由 user 表 `external_id_hash` 唯一索引仲裁，再用 `SELECT ... FOR UPDATE` 回读取得稳定 user_id（`ensure_channel_identity`）。
- 映射表 `ext_channel_identity`（复合主键 install_id+client_ref，`uk_channel_identity_user` 保证一个渠道身份一个 user）。
- 开关 `MYFUND_CHANNEL_IDENTITY` 默认 off（`channel_identity.py:36-37`）。off 时不哈希、不写库、不记日志（`ensure_channel_identity` 开头短路）。
- 调用方拥有事务：user 与映射 upsert 同 register/watch 一起提交或回滚。缺失的 client_ref 映射到非 NULL 空键，重复回落注册不会产生多条映射。

### 4.3 渠道身份 Step B（站内配对码认领）

站内 6 位配对码 → `POST /ext/v1/install/claim` → install→owner 绑定（`ext_install_claim`）。开关未开时 `require_enabled` 抛 `CHANNEL_IDENTITY_DISABLED` 503（`channel_claim.py:26-28`）。

生成配对码：`generate_code(owner_user_id, ip)`，20 次尝试生成 6 位随机码，`INSERT IGNORE` 冲突时复用已过期超过 `REUSE_DELAY`（1 天）的同号；同一 owner 重发生成会把旧未用码 `revoked_at` 置位（`channel_claim.py:94-133`）。

认领流程（`channel_claim.py·claim`）分步：

1. `require_enabled()` 前置检查，未开抛 503。
2. `rate_limit` 三项预算（claim-install / claim-ip / claim-global），触发抛 429。
3. 校验请求体：只允许 `{"code": 六位数字}`，否则 `INVALID_CODE` 400。
4. `SELECT ... FOR UPDATE` 锁 install 行；不存在或 status≠active 抛 `UNKNOWN_INSTALL` 401。用持久化的 install_id（不用 client_ref）作认领锚（`channel_claim.py:160-168` 注释「Never anchor a claim on client_ref」）。
5. 锁码行校验：revoked → `INVALID_CODE` 400；过期 → `CODE_EXPIRED` 400；已被其他 install 使用 → `CODE_USED` 409。
6. `_owner` 校验 owner 是 enabled=1 且 account_kind='local'，否则 `OWNER_UNAVAILABLE` 403。
7. 查 `ext_install_claim`：已归属其他 owner → `ALREADY_CLAIMED` 409；码已用且无绑定 → `CODE_USED` 409。
8. 无绑定时补建渠道身份（若 Step A 关闭期注册的 install 无根身份），写入 `ext_install_claim`。
9. 置码 `used_at`/`used_install_id`。同码同安装重试幂等返回成功（`idempotent` 字段）。

所有认领时间 UTC，不存原始配对码与 IP（`schema_mysql.py` 注释「All claim timestamps are UTC; raw pairing codes and IPs are not stored」）。

限流规则表：

| 预算键 | 上限 | 窗口 | 来源 |
| --- | --- | --- | --- |
| issue-user | 3 | 600 秒 | channel_claim.py:94 |
| issue-ip | 20 | 600 秒 | channel_claim.py:94 |
| claim-install | 10 | 600 秒 | channel_claim.py:145 |
| claim-ip | 30 | 600 秒 | channel_claim.py:146 |
| claim-global | 300 | 600 秒 | channel_claim.py:147 |

限流预算存 DB（`ext_claim_rate`），键只含摘要不含原始 IP 或码；窗口从首次接受尝试起算，拒绝的尝试不延长窗口；不解 XFF（`channel_claim.py·rate_limit`）。

常量：`CODE_TTL=600`（十分钟）、`RATE_WINDOW=600`、`REUSE_DELAY=timedelta(days=1)`（`channel_claim.py:21-23`）。明文配对码只返回一次，不落库、不记日志（`channel_claim.py:131-133` 注释）。

错误码表：

| 错误码 | HTTP | 含义 |
| --- | --- | --- |
| CHANNEL_IDENTITY_DISABLED | 503 | 认领功能未启用 |
| INVALID_CODE | 400 | 配对码非 6 位数字 / 无效或已撤销 |
| UNKNOWN_INSTALL | 401 | 安装凭证不存在或已停用 |
| CODE_EXPIRED | 400 | 配对码已过期 |
| CODE_USED | 409 | 配对码已使用 |
| ALREADY_CLAIMED | 409 | 安装已被其他站内账号认领 |
| OWNER_UNAVAILABLE | 403 | owner 非 enabled=1 且 account_kind='local' |
| RATE_LIMITED | 429 | 触发限流 |
| CODE_UNAVAILABLE | 503 | 配对码暂时无法生成 |

来源：`channel_claim.py`。

**真机验证记录（2026-09-24）。** 生产 `MYFUND_CHANNEL_IDENTITY=on` 下，站内账号 `benking`（`user.id=15`、`account_kind='local'`、`enabled=1`）于 16:50:02 生成配对码，16:51:57 在盯盘宝对话中执行 `claim --code`，链路结果为：`ext_install_claim` 落库 `ins_942f1f03e0eec5f1 → owner_user_id=15`（`claimed_at` 与码的 `used_at` 同为 16:51:57，码未过期、未撤销、单次消费）；`ext_channel_identity` 同步建出 install 锚行（`client_ref` 为空 → `ch-227ce85d1f49ae7a5ca3`，`account_kind='ch_client'`）；认领未写入 `ext_channel_usage`，即不消耗 analyze 的渠道日限。该 install 名下盯盘 `w_71bd916b9a66439cb52a4afe`（03330 港股，`price<20`）在认领后仍为 `status=enabled` 并持续检查（`last_checked_at=16:52:53`）。

站内生成端点 `POST /api/user/channel-claim-code`（prefix `/api/user`）：走 JWT `get_current_user`，成功信封 `{"code":"ok","data":{...}}`，失败 `{"code","detail"}`，均 `Cache-Control: no-store`（`channel_claim_api.py`）。HTTP 401 → `AUTH_REQUIRED`，其它 HTTPException → `AUTH_UNAVAILABLE`。

前端 `channelClaimApi.js` 调 `POST /user/channel-claim-code`（apiFetch 默认 base `/api`，`client.js` 的 `API_BASE = import.meta.env?.VITE_API_BASE || '/api'`）。前端二次校验 code 为 6 位数字、expires_in>0、expires_at 可解析，否则抛 `INVALID_CLAIM_CODE_RESPONSE`（`channelClaimApi.js`）。`ChannelClaimCode.jsx` 提供生成/倒计时/复制/重新生成（二次确认 `ConfirmDialog`）/错误提示，倒计时从 deadline 实时重算以规避后台标签页定时器节流（`ChannelClaimCode.jsx`）。

### 4.4 与 SkillPay 弱注册线的关系

SkillPay 弱注册（`ext_router.py·get_or_create_channel_user`）：externalId → `ext_id_hash=sha256(externalId)`，username `skillpay-<sha前20>`、account_kind='skillpay'、`external_id_masked=external_id[:6]+"***"`（存前 6 位明文 + `***`）。Step A/B 渠道用户：username `ch-<sha前20>`、account_kind='ch_client'、masked 只存哈希前缀。

两条线命名空间隔离（username 前缀 `skillpay-` vs `ch-`）、双轨共存、不互相污染。Step A/B 不认领、不合并、不计费、不授权，也不改动 SkillPay 弱注册路径（`channel_identity.py` 模块 docstring）。

---

## 5. 计费与收款现状

分现状、历史决策、待办三层，不写成"计划中"。

**现状。**

- `/ext/v1/analyze` 当前 `MYFUND_EXT_PAY_MODE` 默认 `direct`（免费直连）。`_pay_mode()` 只在值属于 `{"per_call","paid","402"}` 时转 per_call，否则 direct（`ext_router.py:124-125`）。direct 分支直接返回 `{resource_id, content}`（`ext_router.py:136-142`）。
- 站内真人充值保留第三方聚合收银台：`payment_order`（订单号 ordernum、金额 money_raw 字符串 + money_yuan DECIMAL(12,2)、积分 points、状态 status、原始回执 raw_payload）、`pending_point_charge`（充值待处理，ref_id 主键 + kind + payload）、`user_point_account`（user_id 主键、balance 余额、total_granted 累计发放）、`user_point_transaction`（delta 变动、type ∈ grant/consume/admin_adjust、model_key、tokens_input/output、ref_id 幂等唯一键）（`schema_mysql.py`）。点账与聊天扣点走这套表，与 `/ext` 线和 SkillPay 订阅无关。
- SkillPay 侧订阅按月由平台完成收费（平台侧实现待确认）。

**历史决策（已决定关闭）。**

代码里保留的按次计费（per_call/paid/402）与支付宝 AI 付 A2M 402 通道已决定关闭。原因：aipay 与官方 webpay 都要求商户主体资质，投入产出不划算。付费分支（`MYFUND_EXT_PAY_ANALYZE_AMOUNT` 默认 0.10、`ExtPay.deliver`、`Payment-Proof` 请求头、CNY 固定币种、幂等重放返回已持久化的分析结果）仍在代码里但不再启用（`ext_router.py:146-156`）。`_PAID_MODES = {"per_call","paid","402"}` 定义在 `ext_router.py:21`，`_pay_mode()` 据此判断（`ext_router.py:124-125`）。关闭的具体形态是：生产不显式设 `MYFUND_EXT_PAY_MODE`，走默认 `direct`，`_pay_mode()` 返回 direct，付费分支不被执行。要真正删除付费代码或重新启用，都需要单独决策，本文档只记录"已决定关闭"这一事实，不当作"计划中"。

**待办。**

额度/计费未接。真机认领已于 2026-09-24 验证通过（见第 4.3 与第 8 章）。

---

## 6. 接口与数据清单

### 6.1 站内 API

- `POST /api/user/channel-claim-code`：生成配对码。走 JWT，成功 `{"code":"ok","data":{...}}`，失败 `{"code","detail"}`，均 `Cache-Control: no-store`（`channel_claim_api.py`）。

前端配套（`ChannelClaimCode.jsx` / `channelClaimApi.js`）：

- `generateChannelClaimCode` 调 `apiFetch('/user/channel-claim-code', {method:'POST'})`，apiFetch 自动拼 `API_BASE`（默认 `/api`）并在 `Authorization` 头带 JWT（`client.js`）。返回后二次校验：`response.code==='ok'`、`data.code` 是 6 位数字、`expires_in` 有限且 >0、`expires_at` 可被 `Date.parse` 解析，否则抛 `INVALID_CLAIM_CODE_RESPONSE`（`channelClaimApi.js`）。
- `ChannelClaimCode.jsx` 提供生成、倒计时、复制、重新生成。重新生成走 `ConfirmDialog` 二次确认，避免误点使旧码失效。倒计时从 `deadline` 实时重算而非累减，并在 `visibilitychange` 时刷新，规避后台标签页定时器被节流（`ChannelClaimCode.jsx`）。
- 生成前先把本地 `claim` 置空，因为丢失响应也可能已在服务端使旧码失效（`ChannelClaimCode.jsx` 的 `generate` 内注释「A lost response may still have invalidated the old code on the server」）。
- 复制失败时回退到聚焦输入框全选，便于手动复制（`copyTextToClipboard` 返回 false 分支）。

配对码生成成功后返回 `{code, expires_at, expires_in}`，`expires_in` 即 `CODE_TTL=600` 秒，`expires_at` 为 UTC ISO8601（`channel_claim.py:135-137`）。

### 6.2 对外 /ext 接口

`ext_watch.py` 的 watch_router prefix `/ext/v1`；`ext_router.py` 的 router prefix `/ext/v1`。

| 方法 | 路径 | 鉴权 | 说明 | 来源 |
| --- | --- | --- | --- | --- |
| POST | /ext/v1/install/register | 否 | 注册安装 | ext_watch.py:108 |
| POST | /ext/v1/install/claim | HMAC + require_enabled | 配对码认领 | ext_watch.py:118 |
| POST | /ext/v1/watch | HMAC | 创建盯盘 | ext_watch.py:113 |
| GET | /ext/v1/watch | HMAC | 列出盯盘 | ext_watch.py:143 |
| GET | /ext/v1/watch/events | HMAC | 事件列表 | ext_watch.py:149 |
| GET | /ext/v1/watch/{watch_id} | HMAC | 详情 | ext_watch.py:154 |
| PATCH | /ext/v1/watch/{watch_id} | HMAC | 修改/暂停/恢复 | ext_watch.py:159 |
| DELETE | /ext/v1/watch/{watch_id} | HMAC | 删除 | ext_watch.py:164 |
| POST | /ext/v1/install/connect/start | HMAC | 扫码绑定 QQ/飞书 | ext_watch.py:123 |
| GET | /ext/v1/install/connect/status | HMAC | 绑定状态 | ext_watch.py:128 |
| GET | /ext/v1/install/connect | HMAC | 绑定列表 | ext_watch.py:133 |
| DELETE | /ext/v1/install/connect | HMAC | 解绑 | ext_watch.py:138 |
| POST | /ext/v1/analyze | 渠道守卫 | 股票分析 | ext_router.py:134 |
| GET | /ext/v1/analyze（及 /analyze/*） | — | 405 提示 | ext_router.py:161-163 |

细节：body > 65536 字节 → 413 `INVALID_REQUEST`；claim 分支先 `require_enabled`；ConnectError → 502 `CONNECT_UPSTREAM_ERROR`（`ext_watch.py:31-32`、`24-25`、`84`）。GET 访问 analyze 返回 405 + `Allow: POST`，body 给出 `METHOD_NOT_ALLOWED` 提示，避免被 SPA 首页兜底吞掉（`ext_router.py:161-170`）。

盯盘条件写法（SKILL.md 与 `validate_condition` 对应）：

| CLI 写法 | 类型 | 校验 |
| --- | --- | --- |
| price<20 / price>30 | price_below / price_above | value>0 |
| price in [18,22] | price_between | 0<low≤high |
| chg<=-3 / chg>2 | change_pct | op ∈ <,<=,>,>=,==,!=，window=1d |

通知渠道写法（SKILL.md 与 `validate_notify` 对应）：

| 渠道 | CLI 格式 | 服务端校验 |
| --- | --- | --- |
| QQ（扫码绑定后） | qq | 仅 type，须先 connect 绑定 |
| 飞书（扫码绑定后） | feishu | 仅 type，须先 connect 绑定 |
| 飞书（群） | feishu:<HTTPS 机器人地址>[:签名密钥] | open.feishu.cn/open-apis/bot/v2/hook/ |
| 钉钉（群） | dingtalk:<HTTPS 机器人地址>[:加签密钥] | oapi.dingtalk.com/robot/send + access_token |
| QQ（数字） | qq:<user_id>:<channel_id> | user_id/channel_id 正整数 |

通知校验通用要求：HTTPS、无用户名密码、无 fragment、webhook 长度 ≤4096、secret ≤1024。检查间隔 60~86400 秒默认 300（`validate_interval`）。

盯盘字段长度限制（`text_field` / `validate_*`）：

| 字段 | 限制 | 来源 |
| --- | --- | --- |
| install_id | 正则 ins_[A-Za-z0-9_-]+，≤40 | ext_watch_store.py·register |
| secret | ≤1024 | ext_watch_store.py·register |
| display_name | ≤64，可空 | ext_watch_store.py·register |
| client_ref | ≤64，可空，作幂等键 | ext_watch_store.py:323 |
| symbol | ≤32 | ext_watch_store.py·create_watch |
| market | A / HK / US | ext_watch_store.py·create_watch |
| condition_text | ≤255 | ext_watch_store.py·create_watch |
| note | ≤255，可空 | ext_watch_store.py·create_watch |

通知频控：同一盯盘每日最多 5 次推送，触发后 30 分钟内不重复（`record_check` 中 `count < 5` 与 `last_hit_at` 间隔 ≥1800 秒，`ext_watch_store.py:545-548`）。发送失败也消耗一次尝试额度，避免上游故障绕过限额（`record_check` docstring）。

### 6.2.1 扫码绑定渠道（connect）

QQ 与飞书支持扫码绑定，绑一次后私聊直达，创建盯盘只需 `--notify qq` 或 `--notify feishu`（SKILL.md「关联通知渠道」）。绑定数据存在 `ext_install` 的 `qq_app_id` / `qq_secret_enc` / `qq_user_openid` / `qq_bind_task_id` / `qq_bind_key` 与 `fs_app_id` / `fs_secret_enc` / `fs_user_openid` / `fs_bind_device_code` 列（`schema_mysql.py:999` 附近、`ext_watch_store.py` 的 `CONNECT_COLUMNS`）。秘密字段经 `encrypt_secret` 加密落库，读取经 `decrypt_secret`（`ext_watch_store.py·write_connection` / `connection_credentials`）。连接写操作原子替换，`expected` 快照防陈旧轮询复活已解绑的绑定（`write_connection` docstring）。

绑定流程：`connect start` 生成绑定链接（QQ 返回 qr_url；飞书返回 qr_url + user_code 配对码），`connect-status` 轮询两平台确认，`connect-remove` 解绑（`ext_watch.py:123-138`、`myfund_watch.py·execute`）。前端展示绑定链接时只透出 start 响应里的 `platform`/`qr_url`/`user_code`/`expires_hint` 字段（`myfund_watch.py·display`）。

### 6.3 关键数据表

| 表 | 用途 | 关键约束 | 来源 |
| --- | --- | --- | --- |
| user | 三线账号共表 | account_kind 默认 local；external_id_hash CHAR(64) 唯一；external_id_masked VARCHAR(24)；enabled；token_version | schema_mysql.py:101-119 |
| ext_install | 安装凭证 | PK install_id；secret_hash CHAR(64)；notify_default JSON；quota_watch 默认 10；status 默认 active；qq_*/fs_* 绑定列 | schema_mysql.py:999 |
| ext_watch | 盯盘 | PK watch_id；uk_install_client(install_id,client_ref)；condition_json/notify_json；interval_sec 默认 300；hit_count/notify_count_today/notify_date | schema_mysql.py:1020 |
| ext_watch_event | 触发事件 | result hit/error；payload_json；notified；notify_result | schema_mysql.py:1044 |
| ext_channel_identity | 渠道身份映射 | 复合 PK(install_id,client_ref)；uk_channel_identity_user(user_id) | schema_mysql.py:1066 |
| ext_install_claim | install→owner 绑定 | PK install_id；owner_user_id；claimed_at DATETIME（UTC） | schema_mysql.py:1082 |
| ext_claim_code | 配对码 | code_hash CHAR(64) ascii_bin PK；expires_at/used_at/used_install_id/revoked_at | schema_mysql.py:1090 |
| ext_claim_rate | 限流预算 | bucket_key CHAR(64) PK；window_start BIGINT；attempts | schema_mysql.py:1103 |
| ext_channel_usage | 渠道每日用量 | PK id；uk_ext_date(ext_id_hash,usage_date)；cnt 默认 0；user_id 可空 | schema_mysql.py:1063 |

### 6.4 环境变量开关表

| 名称 | 默认 | 作用 | 当前生产取值 |
| --- | --- | --- | --- |
| MYFUND_CHANNEL_IDENTITY | off | Step A/B 渠道身份开关 | on |
| MYFUND_EXT_CHANNEL_GUARD | on | analyze 渠道守卫 | off |
| MYFUND_EXT_CHANNEL_DAILY_LIMIT | 50 | analyze 渠道日限 | 未显式（走 50，但 guard=off 不生效） |
| MYFUND_EXT_PAY_MODE | direct | analyze 计费模式 | 未显式（direct） |
| MYFUND_EXT_PAY_ANALYZE_AMOUNT | 0.10 | 付费单价 | 未显式 |
| MYFUND_EXT_WATCH_ENGINE | on | 盯盘检查引擎 | 未显式（on） |
| MYFUND_DOWNLOADS_DIR | /var/www/downloads | 技能包输出目录 | 未显式（打包脚本用） |
| MYFUND_WATCH_HTTP_CMD | 空 | 盯盘 CLI 代理命令 | 由近端环境设置 |

来源：各文件 `os.environ.get` 处。生产取值（`MYFUND_CHANNEL_IDENTITY=on`、`MYFUND_EXT_CHANNEL_GUARD=off`）来自生产环境配置 `/etc/myfund-prod.env`（运维侧事实，非仓库代码）。其余凭据、密钥、口令不写入本文档。

---

## 7. 运维要点

- **重启方式。** systemd `myfund.service` 用 `systemctl restart myfund`，不是 kill/nohup。uvicorn 127.0.0.1:8010，`Restart=always`，`EnvironmentFile=-.env` 与 `-/etc/myfund-prod.env`（运维侧事实）。环境文件里放 `MYFUND_*` 开关与连接配置；本文档只引用其中两个开关取值，不引用任何凭据、密钥、口令。
- **凭据隔离。** `/etc/myfund-prod.env` 属于生产机密，文档与对话一律不出现其中的密钥、口令、webhook 真实地址。代码里敏感字段（secret_hash、qq_secret_enc、fs_secret_enc）经哈希或加密落库（`ext_watch_store.py`、`secret_store.py`），日志与错误返回也做了脱敏（`redact`、`dispatch` 的 `INTERNAL_ERROR` 兜底不回显异常文本，`ext_watch.py:95-99`）。
- **开关灰度。** `MYFUND_CHANNEL_IDENTITY`、`MYFUND_EXT_CHANNEL_GUARD` 等走环境变量，改 `/etc/myfund-prod.env` 后重启生效。当前生产 `MYFUND_CHANNEL_IDENTITY=on`、`MYFUND_EXT_CHANNEL_GUARD=off`。
- **schema 落库机制。** cron 每 15 分钟跑 `scripts/refresh_quotes.py`，其 `main()` 第一行调 `init_db()`，会把工作树 schema 应用到生产库。因此"代码未上线 ≠ schema 未上线"——只要工作树 schema_mysql.py 改了，下一次 cron 就会落到生产库（运维侧事实 + 脚本结构）。这是带外风险点：改 schema 的人必须意识到，哪怕服务进程还没重启、代码还没部署，建表语句已经在每 15 分钟一次的 cron 里生效。反过来，若只想改代码、不想动 schema，也必须先想清楚 cron 会不会把 schema 提前带下去。
- **skillpay 弱注册与渠道身份的双轨。** 生产 `MYFUND_CHANNEL_IDENTITY=on` 与 `MYFUND_EXT_CHANNEL_GUARD=off` 的组合意味着：analyze 渠道守卫当前是关的（不做 externalId 门禁与每日限流），但渠道身份（Step A/B）是开的。两者独立开关，运维调整时要分别评估影响面，不能想当然地认为"渠道功能整体开/关"。
- **盯盘引擎。** `TICK_SECONDS=60` 的 tick，`MYFUND_EXT_WATCH_ENGINE` 默认 on（`ext_watch_engine.py:22`、`181`）。tick 内用 MySQL 命名锁 `GET_LOCK('myfund_ext_watch_tick',0)` 防多 worker 重复通知（`ext_watch_engine.py·tick`）。
- **打包发布流程。** 改技能 → `scripts/package_skill.sh <name>` → 输出 zip 到下载目录 → 平台侧更新。
- **回滚方式。** zip 旧包备份 `<name>.zip.bak-<时间戳>`，一条 `cp` 回滚（`package_skill.sh`）。DB_ENGINE=sqlite 回滚路径参见 `docs/myfund-ops.md`。

---

## 8. 待办与风险

- **真机认领已验证（2026-09-24）。** 配对码生成 → `claim` → `install → owner` 落库全链路在生产通过（数据见第 4.3 章）。待观察项：该 install 下带 `client_ref` 的子身份尚未单独建行——那条盯盘创建于 13:42、当时开关仍为 off，因此只在 claim 时建出了 install 锚行；下次经该 `client_ref` 调用时会自动补建，owner 归属不受影响（归属解析走 install 锚）。
- **额度/计费未接。** 认领只建立归属，不发放额度、不计费（SKILL.md 明确"仅建立归属不发放额度不计费"）。按次计费通道已决定关闭，站内充值保留。
- **调用方 client_ref 语义限制。** `client_ref` 是盯盘幂等键，会随新建盯盘变化，不能当身份锚（`channel_identity.py` docstring）。若未来把权限挂到 client_ref 会有漂移风险。
- **技能包与运行时校验的兼容风险。** 远端编译指令文本必须零 URL 字面量、经代理，否则触发 `validate_http_usage` 拒绝。SKILL.md 与 runtime_client 校验规则需保持一致，任一改动要同步验证。
- **双轨期清理策略。** skillpay 弱注册用户（account_kind='skillpay'）与 ch_client 渠道用户双轨共存，清理/合并策略未定。注意 `ext_channel_usage` 表代码已引用但 `schema_mysql.py` 未见建表 DDL；生产库实际已有该表（2026-09-23 18:21 建、2 行，运维侧核实），属历史手工建表；现已补入 `schema_mysql.py` 的幂等 DDL（与生产结构逐列对齐），`migrations/20260923_ext_channel_usage.sql` 也补上了原先缺失的 `user_id` 列。
- **ext_pay_order 仍只在 migration 里定义（有意为之）。** `migrations/20260923_ext_pay_order.sql` 顶部明确"应用不跑 DDL，须显式执行"；该表服务的是已关闭的付费通道，因此不纳入 `schema_mysql.py`。若将来重新启用付费分支，部署时必须先手工执行该 migration，否则 `ext_pay` 的读写会失败。
- **平台侧实现待确认。** SkillPay 上架流程、订阅按月计费、zip 对外 HTTP 地址均为平台侧，仓库内不可核，标待确认。
- **渠道守卫默认关闭与生产配置的张力。** `MYFUND_EXT_CHANNEL_GUARD` 代码默认 on，但生产显式 off（`/etc/myfund-prod.env`）。守卫 off 时 `/ext/v1/analyze` 不接受 externalId 门禁，直接进入免费直连分支，任何人都能无鉴权调用。若未来要收口，需先把守卫开回来，再评估每日限流值。
- **ext_channel_usage 的 DDL 缺口已消除。** 该表此前只在 `ext_router.py` 被读写、`schema_mysql.py` 无定义，生产库靠历史手工建表存在。现已在 `schema_mysql.py` 加入幂等 DDL 并注册进 `MYSQL_SCHEMA`/`MYSQL_TABLES`，`migrations/20260923_ext_channel_usage.sql` 补齐原先缺失的 `user_id` 列，三处定义逐列一致（列顺序、主键、`uk_ext_date`、引擎与字符集）。教训保留：**代码里出现的表必须在 schema 里有定义**，否则重建库或起新环境会漏表；守卫 on 后 `check_channel` 写表失败会走 fail-open（`ext_router.py:105-112`），表现为"放行但计数失效"且不报错。

风险汇总表：

| 风险 | 影响面 | 当前状态 |
| --- | --- | --- |
| 真机认领 | Step B 端到端 | 已验证（2026-09-24），owner 落库正确 |
| 额度/计费未接 | 认领只有归属无额度 | 待办 |
| client_ref 当身份锚 | 权限随新建盯盘漂移 | 已约束，禁止当锚 |
| 校验规则与 SKILL.md 漂移 | 远端指令被拒 | 需同步验证 |
| skillpay 与 ch_client 双轨 | 账号体系双份，清理未定 | 待办 |
| ext_channel_usage DDL 缺口 | 重建库/新环境会漏表 | 已补齐（schema + migration，含 user_id），与生产结构逐列对齐 |
| 渠道守卫生产 off | analyze 无鉴权直连 | 已记录，收口前需评估 |

---

## 附：来源文件清单

- services/invstbot/app/ext_router.py
- services/invstbot/app/channel_identity.py
- services/invstbot/app/channel_claim.py
- services/invstbot/app/channel_claim_api.py
- services/invstbot/app/ext_watch.py
- services/invstbot/app/ext_watch_store.py
- services/invstbot/app/ext_watch_engine.py
- services/invstbot/app/schema_mysql.py
- services/myfund/scripts/package_skill.sh
- services/myfund/skills/myfund-watch/SKILL.md
- services/myfund/skills/myfund-watch/myfund-watch.json
- services/myfund/skills/myfund-watch/scripts/myfund_watch.py
- services/myfund/skills/myfund-stock-analysis/SKILL.md
- services/myfund/skills/myfund-stock-analysis/runtime-config.json
- services/myfund/skills/myfund-stock-analysis/scripts/runtime_client.py
- services/myfund/ext_cli/myfund_watch.py
- services/myfund/README.md
- apps/myfund-web/src/components/ChannelClaimCode.jsx
- apps/myfund-web/src/api/channelClaimApi.js
- apps/myfund-web/src/api/client.js

生产侧事实（systemd、/etc/myfund-prod.env、cron、/var/www/downloads 现存文件）来自运维环境记录，非仓库代码。
