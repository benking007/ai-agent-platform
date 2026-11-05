# Invstbot 金融数据开放平台服务

独立 FastAPI 服务提供开发者会话、API Key、配额统计和公开金融查询。公网请求通过已审阅的固定映射访问 fin-data 与 ifund 的严格只读接口。

完整参照文档的 300 项接口已纳入目录，保留原始顺序和全部分类层级。当前映射版本为4；原生绑定数量和实际字段见自动核对的 [300 项就绪盘点](docs/source-readiness.md)。完整交易日历合同、字段子集与未发布合同分别标注，未发布接口返回 HTTP 404、业务码40401。门户将实际 schema 与完整参照 schema 分开展示，代码实现数量不等于生产数据覆盖或已上线数量。

本轮增加财报及透明计算、市场与行业、基金、宏观、债券、期货和现货的固定本地读源；Tushare 和公开官方数据通过独立离线任务镜像，查询不触发网络回填。采集、迁移、PMI旧字段修复及调度见 [镜像缓存操作说明](docs/mirror-cache-operations.md)。图表使用独立 `services/fin_data_chart` 的隔离 PNG 渲染服务。

## 本地运行

需要 Python 3.11 及以上。以下命令在本目录执行。

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# 编辑 .env，填写隔离环境服务凭证和 SSO 配置。
set -a
. ./.env
set +a
.venv/bin/python scripts/manage.py migrate
.venv/bin/uvicorn compat.main:app --host 127.0.0.1 --port 8020
```

数据接口的浏览器 CORS 白名单默认包含门户与主站源地址，可通过 `COMPAT_CORS_ORIGINS` 配置逗号分隔的精确 origin。预检允许 GET、POST、OPTIONS 以及 apiKey、Content-Type 请求头，支持的来源无需在预检时发送 Key。CORS 不启用 cookie 凭据，控制台仍使用同源会话与 CSRF 校验。

门户位于仓库 `apps/fin-data-api-web`。开发时使用其 Vite 代理，生产构建后设置 `COMPAT_WEB_DIST` 为 `dist` 的绝对路径，即可由本服务提供静态资源和 SPA 回退。也可由同源反向代理提供静态站点。

```sh
npm --prefix ../../apps/fin-data-api-web ci
npm --prefix ../../apps/fin-data-api-web run build
```

本服务自动读取进程环境变量。`.env` 由启动脚本或进程管理器注入。SQLite 开发默认可以初始化自身 schema，MySQL 使用显式迁移。

## 依赖服务

fin-data 与 ifund 需要同时部署本轮新增的 `/api/open-data/v1` 严格查询出口。旧图表净值和带回退的查询接口不在公开适配路径中。

| 配置 | 用途 |
|---|---|
| `COMPAT_FINDATA_URL` | fin-data 内网源地址 |
| `COMPAT_FINDATA_TOKEN` | 服务端 X-Fin-Data-Token |
| `COMPAT_IFUND_URL` | ifund 内网源地址 |
| `COMPAT_IFUND_PAT` | 在 `/api/auth/token/exchange` 换取 JWT，再访问基金数据 |
| `COMPAT_CHART_URL` / `COMPAT_CHART_TOKEN` | 内网图表渲染地址与独立服务凭证 |
| `COMPAT_PUBLIC_ORIGIN` | API 门户正式源地址，本地环回之外要求 HTTPS |
| `COMPAT_SSO_ORIGIN` | 主站登录与授权页面源地址，同时验证返回的 issuer |
| `COMPAT_SSO_API_ORIGIN` | 主站授权码交换 API 的服务地址 |
| `DATA_PLATFORM_CLIENT_ID` | 第一方授权客户端 ID，默认 api-docs |
| `DATA_PLATFORM_CLIENT_SECRET` | 与主站配置相同的至少 32 字符服务端凭据 |

主站的 `DATA_PLATFORM_REDIRECT_URI` 必须精确等于 `COMPAT_PUBLIC_ORIGIN` 加 `/console-api/callback`。主站需要本轮 `data_platform_sso` 后端与授权页面。用户仍通过主站完成已有密码、邮件或 Google 登录。

`GET /console-api/login` 为浏览器建立有效期 10 分钟的 state 与 PKCE 流程。主站签发的授权码有效期独立为 120 秒。本服务在服务器上交换授权码，建立 HttpOnly、Secure、SameSite=Lax 的门户 session。生产配置 HTTPS 后 cookie 自动启用 Secure。

`GET /console-api/session` 返回用户和 CSRF token。Key 创建、轮换、吊销与退出需要 `X-CSRF-Token`。完整 Key 仅在创建或轮换响应中出现一次，持久层只保存摘要，门户试调使用内存中的 Key。

## 数据合同

| 参照能力 | 当前实现 |
|---|---|
| 股票基本信息 | 治理后的 A 股主档，单代码或最多 20 个代码集合，暂不支持参照 listStatus 枚举 |
| 是否为交易日 | `/trade-calender/cn/is-trade-date?tDate=YYYY-MM-DD`，返回布尔 data，缺真实日历记录时返回 50301 |
| 股票未复权行情 | market 权威读模型，单代码及日期窗口，量与额转换为股、元 |
| 基金净值和复权净值 | 已确认类型的非货币基金，独立 nav、acc_nav、adj_nav 字段及真实分页。货币及未核验类型返回 50301，万份收益不会作为单位净值 |
| 基金主档及全市场列表 | 公开字段白名单，保持基金份额代码 |
| 基金分红和拆分 | 已存事件，分红金额税务口径未验证，当前只公开分红代码及除息日期 |
| 基金回报 | 已存区间收益子集，百分数 |
| 股票及债券披露持仓 | 最新已披露报告期，已核验股数及市值单位转换，基金批量参数尚未开放 |
| 现任经理及任职段回报 | 按基金任职段，保留共管名字，回报为百分数。参照 returnAnn 的文字定义为任职收益 |

数据 API 要求请求头 `apiKey`，本机调用也校验。相同账号的多个 Key 共享日限额，轮换后额度连续。参数错误、权威数据未就绪和上游故障不消耗成功调用配额。

账号等级、Key接口作用域、产品开关与整数额度由运维显式维护。参考目录的 x1/x2/x5/x10 作为调用额度单位，不代表货币价格；控制台显示剩余额度。公网请求正文上限512KB，上游 JSON 上限4MB，超限立即中止，失败释放预占。

```sh
curl -sS http://127.0.0.1:8020/api/compat/v1/stock/basic-info \
  -H 'Content-Type: application/json' -H 'apiKey: YOUR_KEY' \
  --data '{"stockCode":"000001","pageNum":1,"pageSize":100}'
curl -sS http://127.0.0.1:8020/api/compat/v1/fund/nav/history \
  -H 'Content-Type: application/json' -H 'apiKey: YOUR_KEY' \
  --data '{"fundCode":"110011","beginDate":"2025-01-01","endDate":"2025-01-31","pageNum":1,"pageSize":100}'
```

目录摘要在 `/catalog`，详情在 `/catalog/{api-NNN}`，重复 operationId 使用各自的稳定 api-NNN 定位，公开 OpenAPI 在 `/openapi.json` 与 `/api/compat/v1/openapi.json`。当前运行 schema、参照 schema、映射说明和原文警告分别保留。未实现接口未注册为可调用操作。

`GET /api/compat/v1/health` 提供免 Key 的精简依赖摘要。真实数据 API 只调用固定配置的上游，不接受任意 URL。返回附带 X-Trace-ID，错误正文仅提供公开业务码和追踪标识。

## 存储与生产配置

本平台自己的数据存储包括账号映射、Key 摘要、门户会话、登录流程和请求记录。SQLite 用于本机开发，MySQL 用于多实例部署。所有同步数据库访问都在工作线程中执行。

MySQL 先由运维创建专用空库与迁移账号，再显式执行迁移命令。

```sh
export COMPAT_DB_ENGINE=mysql
export COMPAT_DB_NAME=fin_data_open
export COMPAT_AUTO_MIGRATE=0
# COMPAT_DB_HOST、COMPAT_DB_PORT、COMPAT_DB_USER、COMPAT_DB_PASSWORD 由秘密管理注入。
.venv/bin/python scripts/manage.py migrate
```

运行账号仅需访问本平台库的读写权限。迁移后可收回建表权限。本服务不持有 fin-data 或 ifund 产品库的写入凭据。

共享限流和额度在数据库事务中检查。MySQL 使用 READ COMMITTED 和账号行锁，SQLite 使用 BEGIN IMMEDIATE。请求开始时预占额度，成功时幂等结算，失败时释放。超过整次请求时限及结算宽限的遗留预占在下一次使用或查询用量时清理。日期以 Asia/Shanghai 计算，账号与 Key 都有分钟请求上限。

Key 吊销事务提交后后续新请求立即拒绝，已开始的请求按实际结果完成。请求记录用于日限额与近 7 日用量。平台运营可通过本地命令维护账号权限和额度。

```sh
.venv/bin/python scripts/manage.py account PRINCIPAL_ID --daily-limit 10000
.venv/bin/python scripts/manage.py account PRINCIPAL_ID --enabled 0
```

Docker 镜像以非 root 账号运行，可挂载可写的开发数据卷或使用 MySQL，并由内网反向代理提供正式 HTTPS。容器内上游地址应使用实际服务 DNS 或宿主可达地址。

## 验证

```sh
.venv/bin/pip install -r requirements-dev.txt
PYTHONPATH=. .venv/bin/python -m pytest -q tests
.venv/bin/python scripts/manage.py export > /tmp/fin-data-open-contracts.json
```

HTTP 测试覆盖会话、state、PKCE、CSRF、Key 隔离、即时吊销、共享额度、并发预占、过期恢复、错误码、精确单位和目录一致性。测试上游为受控 HTTP 夹具，真实预发布联调与数据水位验收单独执行。

第二批加入 type=11 A 股搜索、全市场股票、前复权、估值和换手率、指数/港股主档、原始财务三表，以及基金分类、费率、发行、经理任职、份额和风险收益子集。日期、股/手、元/万元、单位/累计净值和静态/TTM均有独立约束。财务三表同时识别旧代码整数与主档 ID，以原始证券代码验证身份；不同编码下冲突的真实财报拒绝发布。

[第三方实测记录](docs/reference-crosscheck-20261105.md) 包含 19 次真实只读样例及由此修正的交易周、周末回退、周期起点和 PE/PS TTM 口径。`scripts/cross_validate.py` 可在预发布对两个独立数据源做同标的同日比较，Key 仅从环境读取。CI 不消耗第三方额度，使用归档的最小事实夹具；CI 中 MySQL 配额和门户浏览器均运行隔离服务。

全量现有查询能力的去重盘点和完整参照导入工具位于 `scripts/inventory_contracts.py` 与 `scripts/import_reference.py`。导入或盘点只生成待审阅记录，路由发布由 `compat/registry.py` 的显式绑定控制。
