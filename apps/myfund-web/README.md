# myfund Web — 第一期前端骨架

myfund：自选股 / 自选基金看板 + 个股基金诊断 chat + 登录注册（Vite + React SPA）。

> UI 严格参照视觉规范 `PROJECTS/myfund-ui-visual-analysis.md`：主绿 `#00BD7D`、浅色极简、涨绿跌红、卡片圆角 10px + 淡阴影。

## 启动

```bash
npm install
npm run dev
```

默认地址 `http://localhost:5173`。

- dev 环境 `/api` 由 Vite proxy 转发到 `http://localhost:8010`（后端网关，行情走 fin-data 代理；8002 被 resonance.service 占用，后端已迁移至 8010）。
- 后端地址可用环境变量 `VITE_API_BASE` 覆盖（默认 `/api`）。
- 构建：`npm run build`；预览：`npm run preview`。

## 页面清单

| 路由 | 页面 | 说明 |
|------|------|------|
| `/login` | 登录 | 用户名密码 + 跳转 Google OAuth（`/api/auth/oauth/google`） |
| `/register` | 注册 | 含「使用 Google 登录」按钮 + 用户名密码表单 |
| `/` | 自选看板 | Tab 切换自选股 / 自选基金；行情接 `/api/quote/batch`，失败时显示占位并标注「示例数据」；「+ 添加」弹居中模态 |
| `/chat` | 诊断 | 聊天式诊断界面（气泡 + 输入框 + 标的上下文 chips），调 `POST /api/chat` |
| `/automations` | 自动化 | 第一期占位：空态 + 新建任务（指向后续版本）+ 模板卡预览 |
| `/settings` | 消息渠道 | 微信 / 邮件 / Telegram 三开关，第一期仅前端 UI + 本地 state |

未登录访问上述除登录/注册外的页面会自动跳转 `/login`。

## 目录结构

```
apps/myfund-web/
├── package.json
├── vite.config.js          # /api → http://localhost:8010 代理
├── index.html
├── README.md
└── src/
    ├── main.jsx            # BrowserRouter + 样式引入
    ├── App.jsx             # 路由 + 登录守卫（RequireAuth）
    ├── api/
    │   └── client.js       # fetch 封装：VITE_API_BASE、JWT(localStorage) + Bearer
    ├── styles/
    │   ├── tokens.css      # 设计 Token（颜色/圆角/阴影/涨跌色）
    │   └── components.css  # 组件样式
    ├── components/
    │   ├── Sidebar.jsx     # 左栏：自选/诊断/自动化/消息渠道 + 底部用户块
    │   ├── Topbar.jsx      # logo「myfund」+ 搜索占位 + Pro 徽标
    │   ├── AddSymbolModal.jsx  # 「添加股票」居中模态
    │   ├── QuoteRow.jsx    # 列表行：名称+代码+现价+涨跌幅（涨绿跌红）
    │   ├── ChatPanel.jsx   # 聊天面板 + 标的上下文 chips
    │   └── AuthCard.jsx    # 登录/注册居中卡片
    └── pages/
        ├── Login.jsx
        ├── Register.jsx
        ├── Dashboard.jsx
        ├── Chat.jsx
        ├── Automations.jsx
        └── Settings.jsx
```

## 接口约定（第一期）

- `POST /api/auth/login` `{username, password}` → `{token}`
- `POST /api/auth/register` `{username, email, password}`
- `GET  /api/auth/oauth/google` — OAuth 跳转
- `POST /api/quote/batch` `{symbols: string[]}` → `{items: [{name, code, price, changePct}]}`（失败时前端回退示例数据并标注）
- `POST /api/chat` `{message, context}` → `{reply}`

JWT 存于 `localStorage.myfund_token`，所有请求自动带 `Authorization: Bearer <token>`。

## 风格 Token 摘要

主色 `--primary: #00BD7D`（hover `#00A86F`，浅级 `#38C995/#57CFA1`，侧栏激活 `#50AE80`）；背景 `--bg #FCFCFC`、`--content-bg #FAFAFA`、`--topbar #FEFEFE`、`--sidebar #F7F7F7`；描边 `--border #E7E7E8`；文字 `#141414 / #707070 / #9C9C9C`；输入框 `#F2F2F2 + #E3E3E3`；卡片白底、圆角 10px、淡阴影；涨 `#00BD7D` 跌 `#E5484D`（同饱和度红）。

详见 `src/styles/tokens.css`。
