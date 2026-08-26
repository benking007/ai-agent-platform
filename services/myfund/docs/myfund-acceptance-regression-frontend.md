# myfund 前端接线遗留修复 — 验收回归记录

日期：2026-08-28（本会话）
范围：仅 `apps/myfund-web/`（后端 / fin_data / agim 未触碰；未启动后端；未真实调用 chat，后端线在测）
验证方式：`npm run build` + `vite preview` + curl + 静态 grep 自查

## 修复清单

| # | 修复项 | 改动文件 | 验证结果 |
|---|--------|----------|----------|
| 1 | Dashboard 接入真实后端：自选列表按 Tab 从 `GET /api/watchlist?type=stock\|fund` 加载；「添加」模态提交 `POST /api/watchlist`（字段与后端 WatchlistIn 一致：type/symbol/name）；列表行删除 `DELETE /api/watchlist/{id}`；请求失败友好错误 + 示例数据回退（标注） | `src/pages/Dashboard.jsx`（重写：loadList/loadError/actionError/enrichQuotes/handleAdd/handleDelete）、`src/components/AddSymbolModal.jsx`（改双字段 symbol+name、异步提交、模态内错误显示、submitting 态）、`src/components/QuoteRow.jsx`（新增可选 onDelete 删除按钮，仅后端条目带 id 时渲染）、`src/api/client.js`（新增 watchlistApi.list/add/remove）、`src/styles/components.css`（新增 .quote-del） | build 通过；grep 确认 watchlistApi 三方法就位；加载失败回退 DEFAULT_WATCHLIST 并显示「示例数据」标注；行情富化（marketApi.quoteBatch）尽力而为、失败不阻塞 |
| 2 | authApi.logout：删除对不存在端点 `/auth/logout` 的调用，改为前端清理（清 localStorage myfund_*）+ 跳 /login | `src/api/client.js`（logout 改为同步清理所有 myfund_* 前缀 key）、`src/components/Sidebar.jsx`（handleLogout 改调 authApi.logout() + navigate('/login')，移除 clearToken 依赖） | grep `/auth/logout` 仅剩注释说明，无任何调用残留 |
| 3 | 注册表单对齐后端 RegisterIn（仅 username/password）：移除 email 字段，保留确认密码校验 | `src/pages/Register.jsx`（删除 email state/字段/校验，提交体仅 {username, password}，新增用户名 ≥2 位校验） | build 通过；grep email 无残留（仅注释）；确认密码校验保留 |
| 4 | chat 轮询：POST /api/chat 拿 {job_id} → 每 5s GET /api/chat/jobs/{job_id} → 终态（done/failed）后展示结果；优先从日志尾部提取 `{"ok":true,"answer":...}` 展示 answer，提取不到显示原始状态/日志尾部；轮询期显示「诊断中…」；错误友好提示（503 熔断 / 422 / 401 / 501 / 超时 5 分钟） | `src/pages/Chat.jsx`（重写 handleSend：submit→poll→formatResult；extractAnswer 倒序扫日志 JSON 行；friendlyChatError 按 status 映射文案；MAX_POLL_TICKS=60、5s 间隔；组件卸载清理定时器）、`src/components/ChatPanel.jsx`（新增 diagnosing prop，轮询期间渲染「诊断中…」气泡）、`src/api/client.js`（chatApi.status 新增） | build 通过；轮询/终态/提取/错误分支静态自查 OK；未真实调用 chat（后端线在测） |
| 5 | 顶部搜索框：保持占位（不做搜索） | `src/components/Topbar.jsx`（未改动） | 确认仍为占位输入框，无搜索逻辑 |

## 验证结果

- `npm run build`（vite build）：通过，48 modules transformed，`dist/assets/index-*.js` 187.37 kB（gzip 61.79 kB）。
- `npm run preview -- --port 4173 --strictPort` 后台启动 → `curl http://127.0.0.1:4173/` 返回 **HTTP 200**，页面含 `<title>myfund</title>` → 已 kill（再次探测 connection refused，确认进程退出）。
- 静态自查：`/auth/logout` 调用无残留；`clearToken` 不再被引用（保留为公共导出，无害）；Register 无 email 残留；watchlistApi / chatApi.status 就位。

## 遗留 / 说明

- 「添加」模态改为「代码（必填）+ 名称（可选）」双字段，最小区改动对齐后端字段（type 由当前 Tab 决定，前端注入）。
- Dashboard 行情价格走原 marketApi.quoteBatch 尽力富化：后端 watchlist 只存 symbol/name，行情接口不可用时价格显示 `—`，不阻塞列表。
- 未启动后端，watchlist/chat 的真实联调留待后端线（chat 在测）恢复后执行。
- chat 未真实调用（任务约束）；轮询最多 60 次 ≈ 5 分钟，超时给友好提示。
- 注册成功仍跳 /login（未利用 register 响应中已返回的 token 做自动登录——不在本次范围）。
