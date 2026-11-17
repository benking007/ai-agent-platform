# MyBot 微投研 TestSprite 安装与验收手册

核对日期为 2026 年 11 月 4 日。手册以 MyBot 微投研为目标，CLI 固定为 0.16.0。

## 部署结构

| 组件 | 部署位置 | 作用 |
|---|---|---|
| TestSprite CLI | 自有云上的验收机，或现有 CI Runner | 提交用例、等待结果、获取失败证据 |
| TestSprite 执行服务 | TestSprite 云 | 访问预发布应用，执行浏览器和 API 测试 |
| MyBot 预发布 | 单独的 HTTPS 站点和测试后端 | 接收验收流量，使用独立测试库、测试账号和模型配额 |
| 微投研自测 Chromium | MyBot 预发布后端可访问的专用浏览器进程 | 执行生成和修改后的应用内自测 |

公开仓库交付 CLI。若要求浏览器、执行平台和报告全部留在自有云，使用自有 Playwright 执行发布验收，或与厂商确认私有交付和数据留存条款。TestSprite 云执行可能产生截图、DOM 和失败详情，验收站使用合成业务数据和专用测试账号。 [TestSprite 仓库](https://github.com/TestSprite/testsprite-cli#what-is-it) · [数据访问说明](https://www.testsprite.com/blog/is-testsprite-safe-to-use-with-private-codebases-or-internal-applications)

试点可复用现有 CI。若单独开 Linux 验收机，可从 2 vCPU、4 GB 内存起步，该规格仅用于运行 CLI 和调度。预发布后端和 Chromium 的容量独立估算。

## 1. 准备 MyBot 预发布

1. 分配专用 HTTPS 域名，例如 **mybot-staging.example.com**。下文用 **STAGING_ORIGIN** 表示实际源地址，末尾不带斜杠。
2. 从同一个待验收提交构建 **apps/mybot-web/dist**，发布到预发布静态站点。为 **/login** 和 **/micro-share/** 配置 SPA 回退，把同源 **/api/** 转发到预发布的 MyFund API。本地 Vite 默认 5174，代理到 8010。云端以实际反向代理配置为准。
3. 给后端配置独立数据库和存储、测试模型及配额、平台数据服务地址。若需要验证 MCP，单独登记测试用的只读工具。准备作者和另一个普通账号，以及可重复打开的测试分享。
4. 确认微投研生成所需 Chromium 已安装。仓库文档要求 Playwright 1.58.0、非 root Chromium 和启用系统沙箱。若后端连接独立 Playwright worker，按仓库说明配置 **MYBOT_MICRO_BROWSER_WS**。跨主机用受保护网络上的 **wss://**，浏览器控制端口限后端访问。
5. 发布完成后跑一次实际生成。确认后端能完成自测并保存测试应用，再用该应用建立第一条分享用例。健康接口用于确认 API 可达，实际生成用于确认模型、存储和 Chromium 可用。

~~~bash
export STAGING_ORIGIN=https://mybot-staging.example.com

curl -fsS "$STAGING_ORIGIN/api/health" | jq -e '.status == "ok"'
curl -fsS -o /dev/null "$STAGING_ORIGIN/login"
~~~

准备账号时优先试跑真实登录。MyBot 的账号密码表单带图形验证码，TestSprite 保存账号密码后是否能通过验证码要实测。若卡在验证码，先验收公开分享。需要作者态时，可在固定预发布域名试用 TestSprite Portal 的手动会话模式，前提是工作区开通该模式并能成功捕获会话。若无法稳定登录，作者态用例继续由受控 Playwright 跑，真实登录单独验收。记录式会话有有效期并绑定域名，预览域名变化时要重新评估登录方式。 [MyBot 登录页](../../../apps/mybot-web/src/pages/Login.jsx) · [浏览器部署](mybot-micro-research.md#非-root-运行浏览器) · [TestSprite 登录模式](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#project-sign-in-get--set)

构建标识可由预发布流水线在待验收提交的工作树中生成。以下命令在仓库根目录执行，随后将构建目录和对应 API 部署一起交付预发布。

~~~bash
npm --prefix apps/mybot-web ci
npm --prefix apps/mybot-web run build
git rev-parse HEAD > apps/mybot-web/dist/qa-build.txt
~~~

## 2. 安装 CLI

验收机使用专用普通用户，安装 Node.js 24 LTS 和 npm。Linux 可由平台团队安装官方 Node.js 发行版，或在现有 CI 中使用 Node 24 镜像。CLI 支持的 Node 版本以发行包声明为准。验收机只调度 TestSprite 时，CLI 本身无需本机 Chromium。 [Node.js 下载](https://nodejs.org/en/download) · [官方安装说明](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#install--verify)

~~~bash
set -eu
node --version
npm --version

QA_DIR="$HOME/mybot-qa"
mkdir -p "$QA_DIR/tools" "$QA_DIR/plans" "$QA_DIR/results"

npm install --prefix "$QA_DIR/tools" --save-exact --no-audit --no-fund \
  @testsprite/testsprite-cli@0.16.0

TS="$QA_DIR/tools/node_modules/.bin/testsprite"
"$TS" --version
"$TS" project list --dry-run --output json
~~~

版本预期为 **0.16.0**。预演使用样例响应。初始化后保留工具目录的 package.json 和 package-lock.json，其他 Runner 可用 **npm ci --prefix "$QA_DIR/tools"** 重建。升级时更新锁文件，再跑一轮预发布用例。CLI 返回 **CLIENT_TOO_OLD** 时，核对厂商要求的最低版本。 [0.16.0 发布记录](https://github.com/TestSprite/testsprite-cli/releases/tag/v0.16.0)

## 3. 认证、建项目和配置环境

在 TestSprite Portal 创建项目维护 Key 和 CI Key。维护 Key 用于创建项目与用例，授予 **write:projects**、**write:tests** 及所需读取和执行权限。CI 从 **read:projects**、**read:tests**、**run:tests** 起配。运行诊断需要 **read:me**，环回隧道需要 **run:tunnel**。遇到权限错误，按返回的 **requiredScope** 检查实际调用。 [权限表](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#scopes)

在专用验收机交互录入维护 Key，或由密钥管理器注入 **TESTSPRITE_API_KEY**。CI 直接使用环境变量。TestSprite API Key、MyBot 登录密码、MyBot Bearer Token 分开管理。

~~~bash
cd "$QA_DIR"
"$TS" setup --no-agent
"$TS" auth status
"$TS" doctor
"$TS" usage --output json

"$TS" project create --type frontend --name "MyBot 微投研预发布验收" \
  --url "$STAGING_ORIGIN" --output json

export TESTSPRITE_PROJECT_ID=REPLACE_WITH_PROJECT_ID
"$TS" project env list "$TESTSPRITE_PROJECT_ID"
export TESTSPRITE_ENV=REPLACE_WITH_ACTUAL_ENV_NAME
"$TS" project env get "$TESTSPRITE_PROJECT_ID" "$TESTSPRITE_ENV"
~~~

项目创建后记下真实项目 ID 和默认环境名。只需要一个环境时复用默认环境。首条用例用公开分享时选择 public。若实测确认账号登录可用，可用下面的方式配置同一个环境。密码文件由密钥管理器写入私有临时目录并设为 0600，配置完成后清理该文件。

~~~bash
"$TS" project sign-in set "$TESTSPRITE_PROJECT_ID" --env "$TESTSPRITE_ENV" \
  --mode account --username "$QA_USERNAME" --password-file "$QA_PASSWORD_FILE"

"$TS" project sign-in get "$TESTSPRITE_PROJECT_ID" --env "$TESTSPRITE_ENV"
~~~

需要同时保留访客与作者环境时，确认账号套餐允许多个环境。用户身份隔离和并行状态验证也可以继续在自有 Playwright 中实现。 [项目与环境命令](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#project-env-list--get--create--update--delete--set-default)

### 私有预发布的环回隧道

TestSprite 浏览器无法直接访问私网地址时，在能访问预发布的同一台机器上准备一个只绑定环回地址的测试入口，使用平台已批准的反向代理路径。CLI 和环回入口运行在同一网络命名空间。以下示例假设入口已经监听 **127.0.0.1:5174**。

~~~bash
"$TS" project create --type frontend --name "MyBot 微投研环回试点" \
  --url http://127.0.0.1:5174
~~~

用该项目 ID 手工创建用例，然后 **test run** 会根据保存的环回环境开启临时隧道。环回模式用于前端用例，登录模式限公开或账号密码，项目自动探索需要可达的已部署目标。试点优先选 HTTPS 预发布。若使用隧道，要在真实云端浏览器中验证微投研的 HTTPS 或安全上下文要求和分享链接。 [官方隧道文档](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#local-frontend-testing-and-tunnels)

## 4. 创建首条用例并验证

先准备一个已保存且已分享的测试应用，标题约定为 **QA 行情面板**，并确认面板有可识别的刷新控件。把示例中的项目 ID 和分享令牌替换为预发布专用值。计划中使用当前测试目标的相对路径，避免跑到生产域名。下面的 JSON 可保存为 **public-share.plan.json**。

~~~json
{
  "$schema": "https://raw.githubusercontent.com/TestSprite/testsprite-cli/v0.16.0/schemas/plan.schema.json",
  "projectId": "prj_REPLACE_WITH_QA_PROJECT",
  "type": "frontend",
  "name": "micro-gate / 公开分享可打开并刷新",
  "planSteps": [
    {
      "type": "action",
      "description": "以未登录访客身份打开当前预发布目标的 /micro-share/REPLACE_WITH_QA_SHARE_TOKEN。"
    },
    {
      "type": "assertion",
      "description": "确认 QA 行情面板在嵌套 iframe 中显示，行情已结束加载，页面没有跳转到登录页。"
    },
    {
      "type": "action",
      "description": "点击行情面板内的刷新控件。"
    },
    {
      "type": "assertion",
      "description": "确认刷新完成，行情区显示有效的价格和更新时间，没有一直停在加载中。价格不要求等于固定数值。"
    }
  ]
}
~~~

~~~bash
"$TS" test lint --plan-from "$QA_DIR/plans/public-share.plan.json"
"$TS" test create --plan-from "$QA_DIR/plans/public-share.plan.json" \
  --dry-run --output json

"$TS" test create --plan-from "$QA_DIR/plans/public-share.plan.json" --output json
export QA_TEST_ID=REPLACE_WITH_TEST_ID

"$TS" test run "$QA_TEST_ID" --env "$TESTSPRITE_ENV" \
  --wait --timeout 900 --output json
~~~

创建只做一次。后续使用已记录的用例 ID 重跑。检查第一次生成的测试脚本和结果步骤，确认实际进入面板 iframe 并点击刷新，断言有命中。可在独立测试分享上暂时关闭分享后重跑，确认同一用例确实失败，然后创建有效的测试分享，并更新用例中的分享令牌。 [计划格式与创建命令](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#plan-file-format)

## 5. 首批验收用例

| 用例 | 通过标准 | 建议入口 |
|---|---|---|
| 公开分享和刷新 | 未登录可打开。实际点击刷新，加载结束，行情字段有合法结构 | TestSprite 首条 |
| 作者生成与保存 | 看到生成进度。两项自测通过后可手动保存。打开的是刚保存的版本 | TestSprite 作者态或自有 Playwright |
| 先排查再修改 | 进度中先出现检查结论和有序方案，随后进入修改。保存后同一个应用版本增加 | TestSprite 作者态加后端回归 |
| 历史和跨账号 | 作者看到原始提示词和变更文件。非作者访问私有历史受拒绝 | 自有 Playwright 或 API 回归 |
| 分享升级和停用 | 草稿期间访客仍看上一个已保存版本。保存后访客打开新版。停用后原链接不可用 | 双浏览器上下文回归 |
| 手机和异常 | 360 或 390 像素宽度下内容可见，关键控件可点。加载失败时有明确提示 | TestSprite 窄屏或自有 Playwright |
| 后端自测门槛 | 未通过的产物无法保存。无改动或失败的任务按账单规则处理 | 仓库现有 pytest |

每次写入用唯一的 QA 名称，记录应用、任务、运行 ID 和部署提交。清理只操作本次测试账号创建的应用与分享。真实行情验证有限数值、结构和时间字段，收市、延时或上游返回部分数据按实际产品规则处理。生成任务的耗时单独设置观察窗口，避免把等待时限误判为产品失败。 [现有微投研回归与验收口径](mybot-micro-research.md#验证与上线验收)

## 6. 接入 CI 和发布门禁

把阶段顺序设为 **仓库回归 → 部署候选版本到预发布 → 确认候选版本 → TestSprite 验收 → 生产发布审批**。共享预发布一次只验证一个部署，避免其他提交覆盖测试目标。部署任务应提供可核对的 Git SHA，例如部署记录，或由流水线生成的预发布静态构建标识。当前健康接口的 **frontend_build** 默认对应 `apps/mybot-web/dist` 资源指纹（可用 `FRONTEND_DIST` 覆盖）。

先把经过人工审阅的门禁用例命名为 **micro-gate / …**。在验收 Job 中从 CI Secret 注入 **TESTSPRITE_API_KEY**，从 CI Variable 注入项目 ID、实际环境名、预发布源地址和期望用例数。从部署 Job 传入候选 **QA_EXPECTED_SHA**。让 **QA_DIR** 指向本 Job 的独立工作目录，执行第 2 节的安装或从锁文件恢复工具。固定预发布环境的步骤可用以下脚本。

~~~bash
set -eu
: "$TESTSPRITE_API_KEY" "$TESTSPRITE_PROJECT_ID" "$TESTSPRITE_ENV"
: "$QA_DIR" "$QA_EXPECTED_TESTS" "$STAGING_ORIGIN" "$QA_EXPECTED_SHA"
TS="$QA_DIR/tools/node_modules/.bin/testsprite"

export TESTSPRITE_NO_UPDATE_NOTIFIER=1
export TESTSPRITE_NO_TELEMETRY=1

test "$QA_EXPECTED_TESTS" -gt 0
curl -fsS "$STAGING_ORIGIN/api/health" | jq -e '.status == "ok"'
test "$(curl -fsS "$STAGING_ORIGIN/qa-build.txt")" = "$QA_EXPECTED_SHA"

mkdir -p "$QA_DIR/results"

"$TS" ci run --project "$TESTSPRITE_PROJECT_ID" --env "$TESTSPRITE_ENV" \
  --target-url "$STAGING_ORIGIN" --filter 'micro-gate /' \
  --fail-on-skipped --no-execution-report \
  --timeout 900 --output json \
  --summary-file "$QA_DIR/results/summary.json" \
  --report junit --report-file "$QA_DIR/results/junit.xml"

jq -e --argjson expected "$QA_EXPECTED_TESTS" \
  '.total == $expected and .passed == $expected and .failed == 0
   and .skipped == 0 and .timedOut == 0' "$QA_DIR/results/summary.json"
~~~

命令显式传入已核对构建版本的 **STAGING_ORIGIN** 作为前端测试目标。通过 Portal 或 **project env get** 检查保存的环境与登录模式。保存报告的 Job 步骤在失败时也执行，归档经过审阅的摘要和 JUnit，失败截图与 DOM 放在受限位置。第三方额度耗尽、用例未调度、超时或用例数不符时，验收状态为未通过。V2 的前端批量执行可能跳过，试点先确认 V3 工作区行为。

需要每个 PR 单独预览时，在可信分支上使用 **testsprite ci init github --project "$TESTSPRITE_PROJECT_ID" --env "$TESTSPRITE_ENV"** 生成草案，接入实际部署步骤，并把生成的安装命令固定到试点通过的 CLI 版本。工作流从成功的预览部署记录取得 URL 和 SHA，通过环境名与域名白名单核对目标，再传 **--target-url "$PREVIEW_URL"**。Fork PR 无 CI Secret，安排可信分支上的独立验收。后端 TestSprite 用例按其测试代码的基址运行，必须独立确认指向预发布。先跑通连续的通过和故意失败，再把对应 Job 设为必需检查。 [CI 门禁和报告](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#ci-gate-ci-run) · [GitHub 工作流生成](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#ci-integration-ci-init)

关键流程的发布硬门禁保留自有 Playwright 和 API 回归。TestSprite 先辅助探索和记录证据。若工作区支持固定代码回放，可用 **test run <id> --wait --no-auto-heal** 检查已审阅的脚本。首次运行先生成或保存脚本，工作区是否支持回放要实测。 [回放选项](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#run-commands)

## 7. 故障处理、费用和交付

| 现象 | 检查 |
|---|---|
| 命令退出 3 | 核对 Key 是否注入、工作区归属与缺失 scope |
| 云端打不开页面 | 验证 HTTPS、DNS、预发布访问策略和反向代理。隧道模式检查本机端口与 scope |
| 作者登录失败 | 核对图形验证码、会话过期、登录模式和域名。先单独重现登录 |
| API 健康，应用生成失败 | 核对后台 Chromium、模型配额、点数、测试库和平台数据服务 |
| 批量退出 5 或用例被跳过 | 检查过滤前缀、环境、用例数量、V2/V3、并发冲突与额度。按实际执行数判断 |
| 验收超时 | 用运行 ID 查 Portal 状态，先确认旧任务是否仍在运行，再决定重试 |
| 发布后可打开，但按钮失效 | 获取该次运行的截图、DOM 与步骤，核对 iframe 和点击后的断言，补入固定回归 |

~~~bash
"$TS" usage --output json
"$TS" test result "$QA_TEST_ID" --history --output json
"$TS" test failure get "$QA_TEST_ID" --out "$QA_DIR/results/latest-failure"
~~~

需要归因到指定运行时，从 CI 摘要记录其 **runId**，使用 **test artifact get <run-id>** 获取相应证据。日志和制品限验收团队访问。公开定价页列出免费档每月 150 credits、1 个环境和 30 天运行历史。先用一条用例测实际消耗，按预计运行次数设预算和并发。模型与数据服务的预发布消耗另行统计。 [失败制品](https://github.com/TestSprite/testsprite-cli/blob/main/DOCUMENTATION.md#test-failure-get-test-id) · [官方定价](https://www.testsprite.com/pricing)

交付时记录验收机或 Runner、CLI 版本及锁文件、预发布地址和部署标识、项目与环境 ID、固定用例清单、账号与 Secret 的保管位置、一次通过和一次故意失败的证据。先接入手动预发布验收，稳定后再开启 CI 必需检查。

本手册已通过 CLI 0.16.0 的本地安装、帮助和离线预演核对。真实预发布执行需要实际站点、项目和测试 Key。
