# myfund 验收轮 A — 前端部分（UI 与构建正确性）

> 执行时间：2025-08-26（本地时区）
> 范围：apps/myfund-web 前端仅读验收（发现问题只记录不改；build 失败则修复——本轮未触发）
> 依据：PROJECTS/myfund-acceptance-plan.md（M2 UI 项）与 PROJECTS/portwise-ui-visual-analysis.md（风格 token）
> 结果：**7/7 PASS，0 FAIL**

## 结果总表

| 编号 | 检查项 | 结果 | 证据 |
|---|---|---|---|
| F-01 | 构建 | **PASS** | `npm run build` 成功：vite v5.4.21，48 modules transformed，耗时 1.41s；产物 `dist/index.html`(396B) + `dist/assets/index-DGk3p7q9.css`(12.20kB) + `dist/assets/index-BchXgUpz.js`(184.64kB, gzip 60.63kB)；exit 0 |
| F-02 | dev 代理 | **PASS** | `vite.config.js`：`server.proxy['/api'] → target 'http://localhost:8010'`，changeOrigin: true（与验收计划 X-03 端口基线 8010 一致） |
| F-03 | 路由与守卫 | **PASS** | App.jsx 路由表齐全：`/login`、`/register`、`/`、`/chat`、`/automations`、`/settings` + `*`→`/`；RequireAuth 未登录 `<Navigate to="/login" replace state={{from}}>`；`src/api/client.js` TOKEN_KEY=`myfund_token`，`setToken` 写入 localStorage，`apiFetch` 自动附 `Authorization: Bearer <token>`；Login.jsx 登录成功调 `setToken(token)` 后跳转 |
| F-04 | 页面组件（6） | **PASS** | 见下表 F-04 明细 |
| F-05 | 公共组件（6） | **PASS** | Sidebar/Topbar/AddSymbolModal/QuoteRow/ChatPanel/AuthCard 6 个文件均存在且被引用（grep 命中 13 处 import） |
| F-06 | 风格 token | **PASS** | 见下表 F-06 明细，tokens.css/components.css 逐项核对 11/11 命中规范，无硬编码杂色 |
| F-07 | preview 运行验证 | **PASS** | `npm run preview -- --port 4173 --strictPort` 后台启动；`curl http://127.0.0.1:4173/` → HTTP 200，size 396，返回 index.html（`<title>myfund</title>` + `/assets/index-BchXgUpz.js` + css 引用）；验证后 kill，`ss` 确认端口 4173 已释放 |

## F-04 页面明细

| 页面 | 核对点 | 结果 |
|---|---|---|
| Login.jsx | 用户名+密码表单；Google 按钮 `window.location.href = authApi.oauthGoogleUrl()`（=`/api/auth/oauth/google`）；登录成功 `setToken(token)` 写 localStorage.myfund_token；错误提示 `auth-error` | PASS |
| Register.jsx | Google 按钮同 Login；用户名/邮箱/密码/确认密码表单，前端校验（必填/密码≥6/两次一致）；注册成功跳 /login | PASS |
| Dashboard.jsx | 自选股/自选基金 Tab；「+ 添加」打开 AddSymbolModal；行情走 `marketApi.quoteBatch(symbols)`（POST /api/quote/batch）；失败/空结果回退 DEFAULT_WATCHLIST 示例数据并渲染 `sample-note`「行情接口暂不可用，以下为示例数据」标注 | PASS |
| Chat.jsx | 气泡经 ChatPanel 渲染（msg-user 右、msg-assistant 左）；输入框+发送；`chatApi.send({message, context})` → POST /api/chat；失败 catch 输出「诊断请求失败：…第一期仅为前端骨架」友好提示 | PASS |
| Automations.jsx | 空态「还没有自动化任务」；W1–W6 六张模板卡（盯到某个时点/按我的理由盯/条件触发提醒/组合定期体检/产业链盯梢/我的定时研报），点卡 alert 提示后续版本 | PASS |
| Settings.jsx | wechat/email/telegram 三开关（`enabled` state + `.switch` 组件），注释注明第一期仅前端不持久化 | PASS |

## F-05 组件明细

| 组件 | 核对点 | 结果 |
|---|---|---|
| Sidebar.jsx | 导航 4 项：自选(`/`)/诊断(`/chat`)/自动化(`/automations`)/消息渠道(`/settings`)，NavLink 激活态；底部用户块（头像首字母+name+email+退出×，`clearToken()` 后跳 /login） | PASS |
| Topbar.jsx | logo「myfund」（Link → `/`）；搜索占位「问问股票、趋势或异动…」（前置 + 图标）；右侧「myfund Pro」徽标 | PASS |
| AddSymbolModal.jsx | 居中模态（遮罩+白卡，点击遮罩关闭）；占位「腾讯 /600519 / Apple」；添加/取消按钮；onAdd 回调 | PASS |
| QuoteRow.jsx | 名称+代码+现价+涨跌幅 pill；`pill-up`（涨，绿）/`pill-down`（跌，红），pct≥0 归为涨并显示 + | PASS |
| ChatPanel.jsx | 空态引导、消息气泡列表、输入框+发送按钮（Enter 提交）、右侧标的上下文 chips | PASS |
| AuthCard.jsx | 登录/注册共用居中卡片（myfund logo + title + subtitle + children） | PASS |

## F-06 风格 token 明细（对照 portwise-ui-visual-analysis.md）

| token 规范 | 实际值 | 结果 |
|---|---|---|
| 主强调绿 `#00BD7D` | `--primary: #00BD7D`（+hover #00A86F、浅级 #38C995/#57CFA1） | PASS |
| 页面背景 `#FCFCFC` | `--bg: #FCFCFC` | PASS |
| 主内容 `#FAFAFA` | `--content-bg: #FAFAFA` | PASS |
| 顶栏 `#FEFEFE` | `--topbar: #FEFEFE` | PASS |
| 侧栏 `#F7F7F7` | `--sidebar: #F7F7F7` | PASS |
| 描边 `#E7E7E8` | `--border: #E7E7E8` | PASS |
| 输入框 `#F2F2F2`/`#E3E3E3` | `--input-bg: #F2F2F2`、`--input-border: #E3E3E3` | PASS |
| 圆角 8–12px | `--radius-sm: 8px`、`--radius: 10px`、`--radius-lg: 12px` | PASS |
| 涨绿跌红 | `--up: #00BD7D`（涨）/ `--down: #E5484D`（跌），pill 用 `--up-bg`/`--down-bg` 浅底 | PASS |
| 侧栏 250px 左右 | `--sidebar-w: 250px`（components.css `.sidebar { width: var(--sidebar-w) }`） | PASS |
| 文字层级 | `--text-main: #141414`、`--text-strong: #0A0A0A`、`--text-sub: #707070`、`--text-muted: #9C9C9C`；侧栏激活绿 `--primary-active: #50AE80` | PASS |
| 卡片白底+轻阴影 | `--card-bg: #FFFFFF`、`--shadow-card` 轻阴影、圆角 var(--radius) | PASS |

## FAIL 明细

无（7/7 全 PASS）。

## 备注（观察项，非本轮 FAIL，不改动）

- Dashboard `handleAdd` 第一期仅写入本地 state（extra 列表），未调用后端 watchlist API；示例数据逻辑依赖后端 `/api/quote/batch` 可用性，后端未就绪时页面显示「示例数据」标注——符合验收计划 M2 前端降级预期，待后端验收轮联动确认。
- Chat 失败文案写明「后端 /api/chat 尚未就绪」，与 M3 降级态判定一致（前端骨架先行）。
- 组件内无硬编码色值（除按钮白字 #fff、Google 彩色 SVG 品牌色），颜色全部走 token。
