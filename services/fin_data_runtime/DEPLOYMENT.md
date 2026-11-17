# 独立金融数据平台部署说明

更新时间：2026-11-06。适用于 Linux 单机 Docker Compose 部署、外置 MySQL/MariaDB、已有 MyFund/MyBot 登录站点的环境。

本手册以这组已验收代码为基线：

| 仓库 | 发布提交 | 用途 |
|---|---|---|
| `benking007/ai-agent-platform` | `da03c914ea1301a3b9d4442fd8ad07442533828e` | 门户、网关、fin-data、图表、采集执行器、SSO接入 |
| `benking007/ifund` | `800a832145dc2eb1587f5a2626a5ed3c478d6e2d` | 基金只读服务、基金采集、PAT、ETF映射 |

源存储版本为 **6**，接口目录映射版本为 **5**。两个仓库配套更新，不能只替换门户后继续连接旧源服务。本文所有密码、域名、账号示例都需要按服务器实际配置填写，不使用历史聊天中的个人凭证。

## 1. 部署后有哪些服务

| Compose服务 | 作用 | 主机端口 |
|---|---|---|
| `edge` | 内层Nginx入口 | `127.0.0.1:8020`，可配置 |
| `gateway` | 门户静态文件、控制台、API Key、鉴权、配额及公共API | 不发布 |
| `fin-data` / `ifund` | 只读金融数据源 | 不发布 |
| `chart` | 隔离图表渲染 | 不发布 |
| `findata-collector` / `ifund-collector` | 离线采集、依赖调度、检查点、水位 | 不发布 |
| `prometheus` / `alertmanager` | 指标采集、告警规则 | 不发布 |
| `operations-alert-receiver` | 持久告警收件箱 | 不发布 |
| 三个 `*-migrate` 服务 | 显式数据库迁移，执行完退出 | 不发布 |

公网流量依次经过：HTTPS反向代理 → `127.0.0.1:8020` → edge → gateway → 私有源服务。MyFund主站继续提供账号登录，数据门户不另建一套用户密码体系。

本套Compose**不创建MySQL容器**。可以复用现有金融库和基金库；网关使用独立的平台库。源服务不在启动或用户请求时建表，也不在查询时现场抓供应商。

## 2. 服务器与网络准备

建议使用独立Linux主机，至少4核/8GB内存；首次大量报告采集建议预留更多内存、磁盘和数据库容量。该规格是起点，不是全市场全历史数据量的容量保证。本批常驻容器的内存上限合计超过8GiB；同机运行完整冷采时建议按16GB起规划，再按实际压测调整，同机数据库另外预留资源。源码与镜像同时支持AMD64和ARM64。

主机需要：Git、Python 3、Docker Engine、Docker Compose插件、Buildx，以及现有HTTPS反向代理。主机无需为本套容器另装Node或完整Python业务依赖；MyFund主站前端构建仍使用其现有Node环境。

```sh
docker version
docker compose version
docker buildx version
python3 --version
git --version
```

Compose至少2.20，并且要支持 `build.additional_contexts`。Docker服务应设置随主机启动。Ubuntu安装方式见[Docker官方说明](https://docs.docker.com/engine/install/ubuntu/)，已有Docker环境不需要重装。

网络需满足：

- 公网DNS：示例 `api.invstbot.ai` 指向HTTPS入口。
- 入口开放443；80是否开放由现有证书签发和跳转方案决定。
- 容器可以访问数据库**域名**和实际端口；云数据库白名单添加部署服务器的真实出口IP。
- 容器可以解析并访问主站API地址、Tushare及已配置公开数据源。
- 数据库不在本机时，不能把数据库地址填成 `127.0.0.1`；容器内这个地址代表容器本身。
- 主站API不在同一个Compose网络时，不能直接填 `myfund` 这类未注册的容器名。使用容器可达的内网DNS/IP或HTTPS地址。

如果网站反向代理运行在另一个容器或另一台机器上，本文的主机回环入口不能直接跨容器/跨机器访问。应把代理放到同一主机网络路径，或由运维配置受限的私网入口；不要直接公开源服务端口。

## 3. 准备目录与固定版本

以下示例在服务器root运维会话中执行。已有目录应先检查Git状态，不覆盖未提交修改。

```sh
sudo -i
umask 077
install -d -m 0755 /opt
install -d -m 0700 /etc/financial-data
install -d -m 0700 /etc/financial-data/secrets

git clone git@github.com:benking007/ai-agent-platform.git /opt/ai-platform
git clone git@github.com:benking007/ifund.git /opt/ifund

git -C /opt/ai-platform checkout --detach da03c914ea1301a3b9d4442fd8ad07442533828e
git -C /opt/ifund checkout --detach 800a832145dc2eb1587f5a2626a5ed3c478d6e2d

cd /opt/ai-platform/services/fin_data_runtime
```

仓库访问使用服务器已有的GitHub SSH/HTTPS授权。正式发布固定两个提交及一个唯一镜像版本；升级时成对选择新的已验收提交。

建议目录：

```text
/opt/ai-platform/                         平台源码
/opt/ifund/                               独立基金源码
/etc/financial-data/platform.env          常规运行配置，0600
/etc/financial-data/migrate.env           迁移账号配置，0600
/etc/financial-data/secrets/              0700父目录
  ops_token                              0444，容器挂载读取
  tushare_token                          0444，容器挂载读取
  ifund-service.pat                       0600，仅留存与轮换使用
/etc/financial-data/fund-benchmark-roles.json
```

## 4. 数据库与账号

### 4.1 三个数据库

| 配置项 | 示例库名 | 内容 |
|---|---|---|
| `FINDATA_DB_NAME` | `fin-data` | 金融治理主档、行情、公告、财务、宏观及新源事实 |
| `IFUND_DB_NAME` | `ifund` | 基金主档、净值、原文、映射及服务PAT |
| `PLATFORM_DB_NAME` | `financial_open_platform` | 门户用户映射、Key摘要、配额、调用账本、诊断指标 |

支持MySQL 8.0+ / MariaDB 10.11+。部署前完成备份；已有 `fin-data`、`ifund` 库不需要清空、复制成测试库或删除旧表。以下DDL由DBA按实际环境执行：

```sql
CREATE DATABASE IF NOT EXISTS `fin-data`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS `ifund`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS `financial_open_platform`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

### 4.2 权限分离

| 账号用途 | 所需权限 |
|---|---|
| fin-data reader | 金融库 `SELECT` |
| ifund reader | 基金库 `SELECT`，以及 `api_tokens.last_used_at` 列的 `UPDATE` |
| 两个collector | 各自源库 `SELECT/INSERT/UPDATE/DELETE`，不授予业务请求期DDL |
| gateway运行账号 | 仅平台库 `SELECT/INSERT/UPDATE/DELETE` |
| 三个迁移账号 | 对应库查询/DML，以及 `CREATE/ALTER/INDEX/REFERENCES`；ifund另需 `TRIGGER` |

由DBA先创建上述账号，并限制允许的来源Host。账号、Host和密码以实际配置为准，不直接复制 `%` 全网授权。以下仅示范授权语法，用户必须已经存在：

```sql
GRANT SELECT ON `fin-data`.* TO 'fin_data_reader'@'APP_HOST';
GRANT SELECT ON `ifund`.* TO 'ifund_reader'@'APP_HOST';
GRANT SELECT, INSERT, UPDATE, DELETE ON `fin-data`.*
  TO 'fin_data_collector'@'APP_HOST';
GRANT SELECT, INSERT, UPDATE, DELETE ON `ifund`.*
  TO 'ifund_collector'@'APP_HOST';
GRANT SELECT, INSERT, UPDATE, DELETE ON `financial_open_platform`.*
  TO 'financial_gateway'@'APP_HOST';
```

**ifund reader的列UPDATE在第8节迁移建好 `api_tokens` 后再授予**。空库提前授予列权限可能因表不存在而失败。

### 4.3 MySQL触发器条件

ETF共享版本安装两条不可变事实守卫。MySQL开启binlog且 `log_bin_trust_function_creators=0` 时，仅有TRIGGER权限可能返回1419。

DBA先检查：

```sql
SHOW VARIABLES LIKE 'log_bin';
SHOW VARIABLES LIKE 'log_bin_trust_function_creators';
```

按数据库安全策略选择：由DBA允许 `log_bin_trust_function_creators=1`，或由有权限的DBA预先安装已审核守卫，再运行迁移。云数据库通常通过参数管理配置；临时 `SET GLOBAL` 不一定在数据库重启后保留。应用不会自动修改全局参数或提升权限。[MySQL官方说明](https://dev.mysql.com/doc/refman/8.4/en/stored-programs-logging.html)

创建触发器的账号会成为默认DEFINER。迁移结束后，运行配置可以换回collector账号；DBA须保留DEFINER及其执行触发器所需权限，不能直接删除该账号或撤销全部权限。[DEFINER权限说明](https://dev.mysql.com/doc/refman/8.4/en/create-trigger.html)

## 5. 创建私有配置与密钥

### 5.1 首次生成

在 `/opt/ai-platform/services/fin_data_runtime` 下执行。脚本只创建新配置，已有文件会退出，避免重复生成密钥使现有会话失效。

```sh
python3 - <<'PY'
from pathlib import Path
import secrets

env = Path('/etc/financial-data/platform.env')
ops = Path('/etc/financial-data/secrets/ops_token')
roles = Path('/etc/financial-data/fund-benchmark-roles.json')
if any(p.exists() for p in (env, ops, roles)):
    raise SystemExit('配置已存在，请复用或人工核对，不覆盖现有密钥')
values = {
    'FIN_DATA_TOKEN': secrets.token_hex(32),
    'IFUND_SECRET_KEY': secrets.token_hex(32),
    'CHART_SERVICE_TOKEN': secrets.token_hex(32),
    'COMPAT_OPS_TOKEN': secrets.token_hex(32),
    'DATA_PLATFORM_CLIENT_SECRET': secrets.token_hex(32),
    'COMPAT_IFUND_PAT': 'bootstrap-not-for-runtime',
    'RELEASE_VERSION': '20261106-da03c91-800a832',
}
lines = Path('deploy/.env.example').read_text().splitlines()
output = []
for line in lines:
    key, sep, _ = line.partition('=')
    output.append(key + '=' + values[key] if sep and key in values else line)
with env.open('x') as f:
    f.write('\n'.join(output) + '\n')
env.chmod(0o600)
with ops.open('x') as f:
    f.write(values['COMPAT_OPS_TOKEN'] + '\n')
ops.chmod(0o444)
with roles.open('x') as f:
    f.write('{}\n')
roles.chmod(0o444)
print('私有配置已创建；请填写数据库连接与实际域名')
PY
```

`bootstrap-not-for-runtime` 只用于首次构建/迁移时满足Compose配置解析。第9节创建真实PAT前不要启动gateway。

### 5.2 填写platform.env

编辑 `/etc/financial-data/platform.env`，至少核对以下组：

| 配置组 | 填写要点 |
|---|---|
| `IFUND_SOURCE_DIR` | `/opt/ifund`，必须是含 `Dockerfile.open-data` 的仓库根目录 |
| `FINDATA_DB_*`、`IFUND_DB_*` | collector账号及真实数据库域名、端口、库名 |
| `FINDATA_READ_DB_*`、`IFUND_READ_DB_*` | reader账号及各自密码 |
| `PLATFORM_DB_*` | 独立平台库运行账号 |
| `COMPAT_PUBLIC_ORIGIN` | 示例 `https://api.invstbot.ai`，不带路径或查询串 |
| `COMPAT_SSO_ORIGIN` | 实际登录站点，例如 `https://invstbot.ai` |
| `COMPAT_SSO_API_ORIGIN` | 容器可达的主站API源地址，不带 `/api` 路径 |
| `PORTAL_BIND_PORT` | 默认8020，与宿主机其他服务端口错开 |
| `OPS_TOKEN_FILE`、`TUSHARE_TOKEN_FILE` | 指向前述主机绝对路径 |
| `FUND_BENCHMARK_ROLES_FILE` | 初期可使用 `{}`；有来源核验后填真实精确基准角色 |
| `TUSHARE_REQUESTS_PER_MINUTE` | 默认100，为两个collector共享上限，不超过供应商授权 |

平台配置按**字面值**读取：每行 `KEY=value`，不写 `export`、命令替换、变量引用或行尾注释。密码中的 `$` 按原字符保存，不执行 `source platform.env`。

Tushare上限只覆盖本栈共享限流文件的两个collector。其他旧服务或应用若共用同一个token，需要一起安排额度，不能把本栈上限当作整个供应商账号的总量。

基金基准角色不能直接把示例映射当作全基金已验证事实。空对象允许启动，但依赖基准的指标会按实际范围显示未就绪。

### 5.3 写入Tushare token

```sh
python3 - <<'PY'
from pathlib import Path
import getpass, re
token = getpass.getpass('粘贴授权Tushare token（输入不回显）：').strip()
if not re.fullmatch(r'[a-fA-F0-9]{40,80}', token):
    raise SystemExit('需要纯token，不能是RTF、Bearer或带引号的配置行')
p = Path('/etc/financial-data/secrets/tushare_token')
with p.open('x') as f:
    f.write(token + '\n')
p.chmod(0o444)
print('Tushare token文件已创建')
PY
```

secret文件0444是为了让不同非root容器UID读取挂载文件；其主机父目录必须保持0700。完整环境文件和PAT留存文件仍为0600。不要把这些文件提交进Git。

## 6. 配置主站登录授权

这一步在**实际MyFund后端及登录前端的部署环境**完成，不是在独立数据容器里设置。

主站后端注入：

```dotenv
DATA_PLATFORM_CLIENT_ID=api-docs
DATA_PLATFORM_CLIENT_SECRET=与platform.env完全相同的实际密钥
DATA_PLATFORM_REDIRECT_URI=https://api.invstbot.ai/console-api/callback
MYBOT_WEB_PUBLIC_ORIGIN=https://invstbot.ai
```

gateway的client ID在当前Compose中固定为 `api-docs`。回调地址必须与 `COMPAT_PUBLIC_ORIGIN + /console-api/callback` 精确一致，包含正确协议、域名和端口。

主站需要部署本批 `services/invstbot/app/data_platform_sso.py` 及路由；MyBot登录前端需要部署支持 `/data-platform/authorize` 的版本。仅更新数据门户无法补齐主站的登录路由。

主站库需要 `data_platform_authorization_code` 表。使用主站已有DBA运维环境和虚拟环境，先预览、后执行单表迁移。SSH会话不会自动继承systemd的EnvironmentFile，需先通过运维通道注入 `MYFUND_DBA_HOST/PORT/NAME/USER/PASSWORD`：

```sh
cd /opt/ai-platform/services/invstbot
# 通过已有运维通道注入 MYFUND_DBA_HOST/PORT/NAME/USER/PASSWORD。
MYFUND_ALLOW_PROD_DB_NAME=1 .venv/bin/python scripts/migrate_schema.py \
  --table data_platform_authorization_code --dry-run
MYFUND_ALLOW_PROD_DB_NAME=1 .venv/bin/python scripts/migrate_schema.py \
  --table data_platform_authorization_code
```

部署/重启主站后端。登录前端可在已配置Node 24的构建环境执行：

```sh
cd /opt/ai-platform/apps/mybot-web
npm ci
npm run build
```

随后按现有主站发布流程部署该应用的 `dist`，并保持前端历史路由回退，确保 `/data-platform/authorize` 不被静态服务器当成缺失文件。不要用这里的金融源数据库账号替代主站账号；本套Compose不包含主站，也不自动重启主站。

## 7. 预检与构建

回到执行目录：

```sh
cd /opt/ai-platform/services/fin_data_runtime
python3 scripts/deploy.py preflight --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py build --env-file /etc/financial-data/platform.env
```

`preflight`校验配置与Compose结构，不会证明数据库连通、密码或供应商授权有效；这些在迁移和实际验收时检查。

构建包含5个项目镜像：金融源、基金源、门户/网关、图表、运维收件箱。Nginx、Prometheus和Alertmanager使用Compose指定的官方镜像。门户已打入gateway镜像，无需再把前端dist单独上传到另一个静态目录。

以下定义一个后续章节使用的 `dc` 运维函数。它复用部署脚本的字面量配置读取方式，避免密码被Shell或Compose的env文件解析重复展开；新开SSH会话后需要重新定义。

```sh
dc() {
  python3 - "$@" <<'PY'
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, '/opt/ai-platform/services/fin_data_runtime/scripts')
from deploy import DEPLOY, read_env
values = read_env(Path('/etc/financial-data/platform.env'))
argv = ['docker', 'compose', '--project-directory', str(DEPLOY),
        '-f', str(DEPLOY / 'compose.yaml'), *sys.argv[1:]]
raise SystemExit(subprocess.call(argv, env={**os.environ, **values}))
PY
}
```

## 8. 执行显式迁移

复制运行配置，**只在副本里**把三个库的写账号切到各自迁移账号：

```sh
install -m 0600 /etc/financial-data/platform.env /etc/financial-data/migrate.env
```

编辑 `migrate.env` 中的：

```text
FINDATA_DB_USER / FINDATA_DB_PASSWORD
IFUND_DB_USER / IFUND_DB_PASSWORD
PLATFORM_DB_USER / PLATFORM_DB_PASSWORD
```

其他密钥、域名、reader账号和发布镜像版本保持一致。然后执行：

```sh
python3 scripts/deploy.py migrate --env-file /etc/financial-data/migrate.env
```

执行顺序为 fin-data → ifund → gateway。源迁移包含 `--base-schema`，支持空库；ifund会先建立基础/auth表，再建立产品表及守卫。迁移失败时停止后续启动，修正原因后可重跑。

由DBA在迁移后补充ifund reader列权限：

```sql
GRANT UPDATE (last_used_at) ON `ifund`.`api_tokens`
  TO 'ifund_reader'@'APP_HOST';
```

后续启动仍使用 `platform.env` 的常规账号。无需把DDL账号长期注入运行容器；但要保留触发器DEFINER的有效身份和所需权限。

## 9. 创建ifund服务PAT

首次执行，保留容器直到复制完令牌文件：

```sh
dc --profile migrate run --name financial-data-pat-bootstrap --no-deps \
  ifund-migrate python -m app.open_data.service_pat create \
  --create-service-user svc-data-platform --name gateway-source \
  --output /tmp/ifund-service.pat

docker cp financial-data-pat-bootstrap:/tmp/ifund-service.pat \
  /etc/financial-data/secrets/ifund-service.pat
chmod 0600 /etc/financial-data/secrets/ifund-service.pat
docker rm financial-data-pat-bootstrap
```

记录成功输出中的 `user_id` 和 `token_id`，用于轮换/撤销。stdout不包含完整PAT。输出文件必须不存在；服务用户名已存在时改用真实 `--user-id N`，不能重复创建同名服务用户。

把真实PAT写入运行配置，不经过终端输出：

```sh
python3 - <<'PY'
from pathlib import Path
env = Path('/etc/financial-data/platform.env')
token = Path('/etc/financial-data/secrets/ifund-service.pat').read_text().strip()
if not token.startswith('ifd_'):
    raise SystemExit('PAT文件无效')
lines = env.read_text().splitlines()
if sum(line.startswith('COMPAT_IFUND_PAT=') for line in lines) != 1:
    raise SystemExit('需要恰好一条COMPAT_IFUND_PAT配置')
env.write_text('\n'.join('COMPAT_IFUND_PAT='+token if line.startswith('COMPAT_IFUND_PAT=') else line
                         for line in lines)+'\n')
env.chmod(0o600)
print('运行配置已更新PAT')
PY
```

`COMPAT_IFUND_PAT`接收PAT原文，不是文件路径，也不是个人登录JWT。迁移配置副本不用于后续运行；下次迁移时从最新运行配置重建副本。

## 10. 首次基础采集与启动

### 10.1 有限基础预热

先执行有限基础采集，避免首次打开时连最基本的主档/净值都没有。它会写入配置的真实源库，因此应在迁移完成后执行：

```sh
dc run --rm --no-deps findata-collector python scripts/open_base_runtime.py equity
dc run --rm --no-deps findata-collector python scripts/open_base_runtime.py etf

dc run --rm --no-deps ifund-collector python -m app.open_data.product_worker \
  collect --kind base-master
dc run --rm --no-deps ifund-collector python -m app.open_data.product_worker \
  collect --kind base-categories
dc run --rm --no-deps ifund-collector python -m app.open_data.product_worker \
  collect --kind base-nav --bootstrap-days 35 --lookback-days 7
```

交易日历可按需要先预热，日期改为实际验收窗口：

```sh
dc run --rm --no-deps findata-collector python scripts/open_base_runtime.py \
  calendar --market SH --start 2026-11-01 --end 2026-11-30
```

这些命令不代表全历史回填。NAV首次默认最近35天、后续回看7天；其余主档、财务、报告、宏观、完整日期范围等由正式清单继续推进。

### 10.2 启动完整服务

```sh
python3 scripts/deploy.py preflight --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py start --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py status --env-file /etc/financial-data/platform.env
```

`start`会启动两个正式collector和完整任务清单。首次采集可能持续较久，耗时取决于母体规模、供应商权限和限频，不承诺固定分钟数。等待期间查看：

```sh
dc logs --tail 100 findata-collector ifund-collector
dc logs --tail 100 fin-data ifund gateway
curl -fsS http://127.0.0.1:8020/live
```

按正式清单核对旧服务的采集归属，停用已经由本栈替代的重复定时作业；现有业务HTTP服务按原发布流程保留。不要同时再启用 `financial-collection.service` 跑同一批采集。本文选择Docker主管；systemd样例是另一种部署方式。

## 11. 配置HTTPS入口

在现有宿主机Nginx添加独立站点，证书路径替换成实际签发路径：

```nginx
server {
    listen 443 ssl;
    server_name api.invstbot.ai;
    ssl_certificate     /etc/letsencrypt/live/api.invstbot.ai/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/api.invstbot.ai/privkey.pem;

    client_max_body_size 512k;
    location ^~ /ops/ { return 404; }
    location / {
        proxy_pass http://127.0.0.1:8020;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header Connection "";
        proxy_connect_timeout 3s;
        proxy_read_timeout 190s;
        proxy_send_timeout 30s;
    }
}
```

证书按已有站点的ACME/云证书流程准备；80跳转按已有规范配置。修改配置后：

```sh
nginx -t
systemctl reload nginx
curl -fsS https://api.invstbot.ai/live
```

门户需要站点根路径，不按 `/financial-data/` 子路径部署。不要在 `/console-api/` 上缓存响应，也不要剥离Cookie、查询串、`apiKey`或CSRF请求头。新接口基路径为 `/api/compat/v1`。

## 12. 上线验收

### 12.1 三层检查

| 检查 | 命令/入口 | 正确解读 |
|---|---|---|
| 进程存活 | `GET /live` | 网关进程可响应，不代表源数据已准备好 |
| 部署就绪 | 下述 `deploy.py verify` | 校验数据库、schema6、源身份、SSO、图表和两个主管心跳 |
| 数据覆盖 | 返回的 `data_status`、目录 `dataReadiness`、逐接口试调 | 当前范围实际已采集、未过期，不能用容器healthy替代 |

```sh
python3 scripts/deploy.py verify --env-file /etc/financial-data/platform.env
```

空库尚无基础水位或主管未写心跳时，verify可以返回非零；先看返回中的具体依赖，等待或修复对应采集。`status=ready` 与 `data_status=partial` 可以同时出现：服务正常，但尚未齐备全部数据。完整数据判断保留296个有源接口的分母。

`/ops/readiness`和`/ops/metrics`由内网运维使用，edge故意对公网 `/ops/` 返回404，不要为排错把它们公开。

### 12.2 浏览器验收

1. 打开 `https://api.invstbot.ai` 与 `/docs`，确认目录加载。
2. 进入控制台，跳转实际MyBot主站，登录后回到门户；回调不应落到404或重复登录。
3. 创建专用验收API Key；完整Key只展示一次，按控制台提示保存。
4. 对已采集范围试调股票基本信息、基金基本信息/净值、交易日历及图表。
5. 检查HTTP状态、JSON业务码、`X-Trace-ID`及控制台额度变化；HTTP200页面不等于API查询成功。

API Key试调示例，日期选择实际已采集窗口：

```sh
read -rsp '验收API Key: ' FINANCIAL_QA_KEY
export FINANCIAL_QA_KEY
curl -fsS 'https://api.invstbot.ai/api/compat/v1/stock/basic-info' \
  -H "apiKey: $FINANCIAL_QA_KEY" -H 'Content-Type: application/json' \
  --data '{"stockCode":"600519","pageSize":5}'
unset FINANCIAL_QA_KEY
```

额度单位是数据调用额度，不是货币价格。50301表示窗口尚未就绪；50302表示源连接、认证或契约不可用。失败不计成功数据额度，但仍受请求速率等资源限制。

## 13. 日常维护

### 13.1 查看状态、日志和指标

```sh
dc ps
dc logs --since 10m --tail 200 gateway fin-data ifund
dc logs --since 10m --tail 200 findata-collector ifund-collector
python3 scripts/deploy.py verify --env-file /etc/financial-data/platform.env
```

Prometheus已从私网抓取gateway指标，Alertmanager已发送到本栈持久收件箱。当前没有接短信、邮箱或聊天软件的外部通知。需要在gateway容器内查询收件箱时，可以这样读取运维凭证而不输出它：

```sh
dc exec -T gateway python -c 'import os,urllib.request; r=urllib.request.Request("http://operations-alert-receiver:8080/alerts",headers={"Authorization":"Bearer "+os.environ["COMPAT_OPS_TOKEN"]}); print(urllib.request.urlopen(r,timeout=5).read().decode())'
```

原始诊断清理命令：

```sh
dc exec -T gateway python scripts/manage.py prune-diagnostics --days 30
```

可接入现有每日运维调度；累计指标和调用账本不随此命令删除。

### 13.2 Key、额度及产品策略

普通用户通过控制台管理自己的API Key。运维CLI使用平台实际principal ID，而不是直接把MyFund整数用户ID填进去：

```sh
dc exec -T gateway python scripts/manage.py account PRINCIPAL_ID \
  --max-level 3 --daily-units 1000
dc exec -T gateway python scripts/manage.py product-policy api-007 --units 1 --enabled 1
```

变更策略前记录旧值。BIS无额外收费约束不会被运维units覆盖成额外收费。

### 13.3 PAT轮换

用首次返回的真实用户ID发行新PAT，使用新的容器名、文件名和输出路径：

```sh
dc --profile migrate run --name financial-data-pat-rotation --no-deps \
  ifund-migrate python -m app.open_data.service_pat create \
  --user-id OWNER_ID --name gateway-source-rotation --output /tmp/new-service.pat
```

复制新文件并更新私有配置，重建gateway容器加载新PAT，verify成功后再按原owner/token ID撤销旧PAT：

```sh
dc up -d --no-build --force-recreate gateway
dc --profile migrate run --rm --no-deps ifund-migrate \
  python -m app.open_data.service_pat revoke --user-id OWNER_ID --token-id OLD_TOKEN_ID
```

撤销PAT会阻止继续换取JWT，已经签发的源JWT最长仍有效1小时。JWT签名密钥轮换会影响全部此类会话，应另排变更窗口。

## 14. 升级、备份与回滚

升级前记录两个仓库提交、`RELEASE_VERSION`、私有配置版本及数据库备份点。备份至少包含：

- 三个数据库；主站SSO表由主站备份流程覆盖。
- 私有环境和密钥，按现有凭证备份流程加密保存。
- Compose持久卷：`runtime-status`、`ifund-report-cache`、`prometheus-data`、`alertmanager-data`、`alert-inbox`。
- 当前发布的5个项目镜像，保留旧标签或推入组织镜像仓库。

`runtime-status`保存两个主管的SQLite检查点及共享限流文件。复制SQLite文件前短暂停止两个collector再备份整个卷，避免漏掉WAL中的状态；备份后恢复主管。数据库在线备份由DBA使用现有一致性方案，避免在采集中直接复制数据库数据目录。

升级时先按第8节从最新 `platform.env` 重建 `migrate.env`，再换入迁移账号，确保其中 `RELEASE_VERSION` 与新镜像一致。

升级顺序：停止两个collector → 成对更新源码并设置新唯一镜像标签 → build → 用最新配置生成迁移副本并migrate → 使用常规配置start → verify → 实际API验收。新SSH会话先重新定义第7节 `dc`。

```sh
dc stop findata-collector ifund-collector
# 此处由发布流程获取并切换两个已验收的新提交，更新RELEASE_VERSION。
python3 scripts/deploy.py build --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py migrate --env-file /etc/financial-data/migrate.env
python3 scripts/deploy.py start --env-file /etc/financial-data/platform.env
python3 scripts/deploy.py verify --env-file /etc/financial-data/platform.env
```

数据迁移与源码回滚分别处理。回滚只切换已存在且配套兼容的旧镜像：

```sh
python3 scripts/deploy.py rollback --env-file /etc/financial-data/platform.env \
  --previous-version OLD_RELEASE_TAG
```

数据库新增结构和采集检查点保留。早于schema6配套版本的镜像不属于本批保证的回滚组合。**不要运行 `docker compose down -v` 或带卷清理命令**；它们会删除检查点和持久告警等状态。数据库备份恢复须按DBA方案单独审批执行。

## 15. 常见故障

| 现象 | 检查与处理 |
|---|---|
| `preflight`报缺变量或私有文件权限错误 | 检查全部必填项、platform.env为0600、秘密父目录为0700；只填写文件路径的项不能填token内容 |
| 数据库1045 | 核对域名/端口、账号密码及该账号Host；确认云白名单中的出口IP，白名单与数据库认证是两项检查 |
| MySQL 1419 / `MYSQL_TRIGGER_BINLOG_DBA_CONFIGURATION_REQUIRED` | 按第4.3节由DBA配置触发器创建条件，不给运行容器提升全局权限 |
| `migrate`中途失败 | 修复明确原因后重新执行显式迁移；不要跳过报错直接宣布schema就绪 |
| PAT输出文件已存在 / 服务用户名已存在 | 使用新文件路径；轮换使用已记录的owner ID；不要通过反复建同名用户绕过 |
| ifund认证50302 | 检查真实PAT、revoked状态、reader列UPDATE权限和JWT签名密钥；gateway需要重建才加载修改后的env |
| SSO 404、400或反复跳转 | 检查主站前端授权页、后端SSO路由、单表迁移、client secret、回调URI与issuer域名是否完全匹配 |
| 从容器访问主站连接失败 | 不填容器自己的127.0.0.1；确认内网DNS、端口与防火墙；浏览器域名和服务器内网API地址可以不同 |
| healthy但大量50301 | 继续查数据水位、范围、日期和供应商权限；空库/首次回填/未披露/过期不等于进程故障 |
| 某些公开源421、429、拒连 | 查看对应作业与问题记录，遵守限流/恢复检查点；不以旧数据续期或填0替代 |
| 公网 `/ops/metrics` 返回404 | 这是当前入口配置；使用私网Prometheus或容器内运维通道 |
| 容器Exit137、Swap增长 | 查看 `docker stats --no-stream` 和主机资源，按采集规模扩容；并发修改需同时考虑供应商额度，不能靠无限加并发解决 |
| 更换gateway后短暂502 | 内层Nginx使用Docker动态DNS刷新；持续失败时查gateway健康、网络和edge日志，不需要删除数据卷 |

## 16. 本批实际边界与验收依据

300项目录均已有实现绑定，其中3项是完整合同、297项为已核验字段子集。首次部署后的实际全市场/全历史覆盖仍由作业推进；代码可部署与数据已灌满不是同一个状态。

MSCI及完整LME许可字段按授权开放。CFETS全目录测试曾返回421，已保留已验证分页检查点；Eastmoney实时资金流曾对测试出口拒连，完整分页/角色/原子发布通过受控回归，不把该情况描述成真实吞吐已达标。

代码、实数链路、浏览器、双架构镜像及恢复测试的汇总见[交付验收](../fin_data_compat/docs/production-acceptance-20261106.md)；运行边界见[README](README.md)。
