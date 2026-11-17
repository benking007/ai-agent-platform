# 金融数据开放平台联调与发布

开放平台涉及主站、fin-data、独立 ifund 项目和门户。一次发布需核对它们的代码与配置版本。公开目录采用完整参考文档的 19 个一级分类及 300 项接口，目录 ID 为 api-NNN，保留所有子目录和顺序。当前可调用接口以 `/catalog` 的 available 状态和实际 OpenAPI 为准，字段子集在详情中明确列出。

## 代码位置

| 组件 | 位置 |
|---|---|
| 网关及 Key 控制面 | `services/fin_data_compat` |
| 门户 | `apps/fin-data-api-web` |
| 主站授权码接口 | `services/invstbot/app/data_platform_sso.py` |
| 主站授权页面 | `apps/shared/data-platform`，由 MyBot 和 MyFund 页面路由复用 |
| fin-data 严格查询 | `services/fin_data/routes/open_data_routes.py` |
| 原生产品读源与离线采集 | `services/fin_data/routes/open_*`、`financial_products`、`open_products` 与 `crawl_open_market_products.py` |
| ifund 严格查询 | 独立项目 `backend/app/open_data/router.py` |
| 隔离图表渲染 | `services/fin_data_chart` |

ifund 基线为 `f2ddbeeaf5b4a9f3ce94cdabd7d4d98f818974ce`。本轮对应源码补丁见 `patches/ifund-open-data.patch`，包含查询蓝图、只读快照事务、测试和集成说明。目标 ifund 项目先执行 `git apply --check` 核对，出现冲突时按当前源码合并并重跑测试。

## 契约更新

完整参考导入工具在开放服务目录运行。

当前映射版本为4，实际原生绑定及未发布项从 `compat/registry.py` 自动核对到 `docs/source-readiness.md`，不将完整目录草案计为已实现。真实第三方核验及可重复的双源比较工具见 `docs/reference-crosscheck-20261105.md`；本轮各域 `*-verification-*.json` 与 `*-audit-*.json` 分别列实际测试样本和边界。发布条件仍包含目标环境同标的、日期、披露期和数据水位验收。

```sh
python scripts/import_reference.py /path/to/invetbot-api-reference-complete-20261105.md \
  --output contracts/reference_catalog.json
```

导入保留原始字段、示例、operationId 和目录。运行时绑定在 `compat/registry.py` 中审阅，新增绑定必须同时验证请求、返回、单位、来源和分页。目录导入自身不会发布数据接口。原始示例包含同时填写互斥字段的情况，在线试调使用运行时验证通过的示例。重复枚举、重复 operationId 及互斥示例的问题在详情中保留独立说明。

`scripts/inventory_contracts.py` 可读取 fin-data、ifund 的运行时 OpenAPI 快照，生成按 method/path 去重的待审阅清单。ifund 使用 Flask，运行版本可能需要先从路由和 schema 导出对应快照。品牌别名归并，管理和未分类操作单独保留，禁止批量自动公开。

## 配置与启动顺序

1. 对目标环境固定主站、fin-data、ifund 和门户版本，备份各服务配置。
2. ifund 部署严格只读蓝图，验证 JWT 保护和 `/api/open-data/v1/fund/nav` 的原始单位、累计、复权净值及分页。对货币及未核验类型确认整批拒绝，保持 50301，不用万份收益冒充单位净值。fin-data 部署严格查询路由，核对股票主档、日历和 market 权威读取。
   按 [镜像缓存操作说明](mirror-cache-operations.md) 显式执行新表迁移与有限窗口采集。旧PMI未核验映射被阻断，使用新 `pmi-v2` 镜像；旧共享表修复默认dry-run，运维核对后再单独执行apply。代码上线本身不在生产自动迁移或回填。
3. 主站执行 `20261105_data_platform_sso.sql` 对应的显式迁移，或使用现有 `scripts/migrate_schema.py --table data_platform_authorization_code` 运维流程，再按项目规范登记迁移。
4. 主站配置 `DATA_PLATFORM_CLIENT_ID`、至少 32 字符的 `DATA_PLATFORM_CLIENT_SECRET`、精确 `DATA_PLATFORM_REDIRECT_URI`。授权入口为 `/data-platform/authorize`，服务端交换入口为 `/api/auth/data-platform/exchange`。
5. 网关从 `.env.example` 配置自己的数据库、上游地址、服务凭证和共享 SSO 密钥。生产 MySQL 使用专用库，执行 `scripts/manage.py migrate`，运行时 `COMPAT_AUTO_MIGRATE=0`。
6. `COMPAT_PUBLIC_ORIGIN` 为正式 API 门户源地址。`COMPAT_SSO_ORIGIN` 必须与主站 `MYBOT_WEB_PUBLIC_ORIGIN` 一致，`COMPAT_SSO_API_ORIGIN` 指向主站服务端 API。回调精确等于门户源加 `/console-api/callback`。
7. 独立构建 API 门户以及提供主站授权页面的 MyBot/MyFund 前端。网关可通过 `COMPAT_WEB_DIST` 提供门户构建目录，也可由同源代理托管静态资源。
8. TLS 与反向代理仅公开门户、控制台和已发布数据 API。内部服务凭证保持服务器端，正式 Key 从真实登录后的控制台创建。
9. 如启用图表接口，部署内网图表服务，配置独立 `COMPAT_CHART_TOKEN`。核对worker内存/时限、中文字体与实际PNG输出，禁止远程资源配置。

本机开发时可使用环回 HTTP。需显式让主站的 issuer、门户 SSO 源和实际浏览器使用的主机名称一致，避免把 localhost 与 127.0.0.1 混用。主站授权码 120 秒，门户发起的登录流程 10 分钟，SSO 数据持久化且支持多进程消费。

## 验收

| 流程 | 验证 |
|---|---|
| 文档 | 19 个一级分类和 300 项完整条目，原始子目录、顺序、方法和路径保持一致 |
| 账号 | 主站实际登录、授权、回调、门户会话。错误 state、错误 PKCE、过期与重复 code 均拒绝 |
| Key | 创建一次性明文，列表只有掩码，轮换后账号配额连续，宽限到期和吊销即时拒绝新调用 |
| 数据 | 股票主档、是否交易日和基金净值分别完成真实请求，额外核对日线及持仓单位 |
| 配额 | 多 Key 共享日额度，并发预占、失败释放和服务重启后状态可核对 |
| 来源 | NAV 来自 ifund 的严格原始字段，产品质量失败保持 50301，上游故障为 50302 |
| 页面 | PC 与手机下目录、详情、试调、Key 和用量可操作，浏览器无脚本错误 |

后端测试命令分别在对应服务目录执行。主站 SSO 与网关联调用例运行真实的两个 ASGI 应用，只有市场源 HTTP 使用隔离数据。门户浏览器全栈用例运行真实网关和数据库，外部身份源与行情源使用明确隔离的测试响应。

```sh
# services/fin_data_compat
PYTHONPATH=. python -m pytest -q tests
# services/invstbot
PYTHONPATH=. DB_ENGINE=sqlite MYFUND_DB_ENGINE=sqlite MYFUND_DB_NAME=myfund_test_data_platform python -m pytest -q tests/test_data_platform_sso.py tests/test_data_platform_integration.py
# services/fin_data
PYTHONPATH=. DB_TYPE=sqlite python -m pytest -q tests/test_open*.py tests/test_supplementary_native.py tests/test_db_sql_adaptation.py tests/test_tushare_macro_routes.py tests/test_macro_leading_ingest.py
# ifund/backend
python -m pytest -q tests/test_open_data.py
# apps/fin-data-api-web
npm test
npm run build
python scripts/check-fullstack.py
```

MySQL 并发测试通过 `COMPAT_TEST_MYSQL_HOST/PORT/DATABASE/USER/PASSWORD` 显式指定独立测试库，库名必须以 `_test` 结尾。上线前再以真实隔离账号、服务凭证及同基金同日期样本验证数据覆盖与水位。

发布时记录各服务 SHA、契约源 SHA256、门户构建版本、迁移和运行配置。按测试 Key、小范围正式 Key、门户自助开放推进。单项能力可以从显式运行绑定撤下，目录保留未开放状态，回滚新入口时保留平台 Key、配额和审计记录。
