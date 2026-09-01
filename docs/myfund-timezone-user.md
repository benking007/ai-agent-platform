# myfund 用户级时区（User Timezone）设计文档 v0.1

> 状态：**已实施（M1–M3，2026-09-01）**；M4（IP 探测）延后。配套口径规范：`docs/myfund-timezone.md`（系统默认北京时间）。
> 用户拍板：①注册自动写浏览器时区 ②管理员后台按管理员时区 ③调度改造本期做 ④IP 探测延后。
> 已交付：`user.preferences.timezone`（注册写入/PATCH 校验）、`formatUserTime` 展示、积分流水日期边界换算、自动化任务默认取用户时区、`scheduler.next_run_for` 按任务时区触发。
> 本文回答：能否开放用户级时区设置 + 感应用户所在地区推荐 + 全局以用户设置为准。结论：**可行**，采用分层设计。

## 1. 背景与目标

- 现状：系统时间口径已统一为北京时间（存储/API/展示/筛选），展示固定 `Asia/Shanghai`（`lib/time.js`）。
- 诉求：用户可能身处其他时区（海外、跨区差旅），希望：
  1. 用户后台可设置自己的时区；
  2. 系统感应用户所在地区并推荐时区；
  3. 全局（展示、筛选、调度触发）以用户设置为准。
- 约束：不能推翻「存储单一口径」——多用户场景下存储若按用户时区写入，筛选/对账/跨用户比较将无法进行。

## 2. 设计原则（核心决策）

**存储永远固定北京时间（现状不变）；用户时区只作用于两个边界：展示换算、筛选边界换算；调度触发可选按任务时区。**

- 存储：`YYYY-MM-DD HH:MM:SS`（北京时间，无时区）——不变。
- API：`CNJSONResponse` 仍标注 `+08:00`（存储口径）——不变。**不**按用户时区改写 API 值（避免缓存/一致性分裂）。
- 展示：前端取用户时区，把 API 时间换算成用户时区显示。
- 筛选：用户传入的日期边界按「用户时区」换算成北京时间后再与存储比较。
- 调度：任务 `timezone` 字段参与触发计算（现状未参与，见 §6.4），属可选阶段。
- 未设置时区 / 非法时区：一律回退 `Asia/Shanghai`（零行为变化，兼容全部存量用户与数据）。

## 3. 数据模型（零 DDL）

- 存 `user.preferences` JSON（现为 VARCHAR(8192)，已含 theme/language/agent_persona），新增键 `timezone`：
  ```json
  { "theme": "light", "language": "zh", "timezone": "America/New_York" }
  ```
- 取值：IANA 时区名（`zoneinfo` 可加载）。空/缺省 = 未设置。
- 理由：preferences 已是用户级偏好容器，不加列、不动 schema_mysql.py / db.py 建表；PATCH /user 校验时区合法性即可。
- 自动化任务 `timezone` 列（已有，默认 Asia/Shanghai）保持不变；创建任务时默认值改为「取用户 preferences.timezone，缺省回退 Asia/Shanghai」（§6.4）。

## 4. 感应用户所在地区（推荐时区）

| 途径 | 实现 | 优点 | 缺点 | 结论 |
|---|---|---|---|---|
| 浏览器时区 | `Intl.DateTimeFormat().resolvedOptions().timeZone` | 零成本、隐私友好、无外部依赖 | 挂代理/远程桌面时非真实所在地 | **主方案**：设置页默认项「自动检测（浏览器时区）」 |
| IP 地理探测 | 免费 GeoIP API（ip-api.com / ipapi.co）或自建 fin-data 代理接口 | 覆盖代理/跳板场景 | 依赖外部服务、隐私、需后端代理防滥用 | **可选阶段**：后端 `GET /api/geo/timezone` 兜底；前端仅在浏览器时区缺失/无效时调用 |

- 推荐交互：设置页时区下拉，首项「自动检测」，标注当前检测值；用户可改选常用时区（Asia/Shanghai、UTC、America/New_York、Europe/London、Asia/Tokyo、Australia/Sydney 等）+ 输入框手动填 IANA 名（校验合法性）。
- 不强行绑定 IP：以「浏览器时区为推荐、用户可覆盖」为准，避免隐私争议。

## 5. 后端改动

| 模块 | 改动 | 风险 |
|---|---|---|
| `auth.py` PATCH /user | `preferences` 合并写；`timezone` 字段校验：空/缺省允许；非空必须能被 `zoneinfo.ZoneInfo()` 加载，否则 422 | 低 |
| `auth.py` GET /user/me & profile | 透传 `preferences`（已透传，无需改，前端自行取 timezone） | 无 |
| `auth.py` GET /user/points/transactions | 日期筛选换算：接收 `timezone`（Query，缺省从用户 preferences 读，再缺省 Asia/Shanghai）；`date_from` → `zoneinfo(tz)` 00:00 边界 → 转北京时间字符串；`date_to` 同理 +1 天（含 DST 正确性由 zoneinfo 保证）；继续字符串比较 | 中（筛选语义变化，需测试） |
| `automation.py` 创建/更新任务 | `timezone` 字段默认值：`Field(default=None)` → 服务端取用户 preferences.timezone 兜底 'Asia/Shanghai'（现状前端 DEFAULT_TZ='Asia/Shanghai' 也改为取用户设置） | 低 |
| `scheduler.py` | **现状**：`next_run_for` 用 `datetime.now()`（服务器本地=北京），`timezone` 未参与计算。**可选改造**：`next_run_for` 增加 tz 参数——把任务时区的 HH:MM 换算为服务器本地时刻判断到期；`collect_due_task_ids` 读每任务 timezone | 中（调度语义变化，独立阶段） |
| `main.py` | 无需改（CNJSONResponse 不动） | — |

## 6. 前端改动

| 文件 | 改动 |
|---|---|
| `lib/time.js` | 新增 `formatUserTime(value, { timezone, language, style })`：解析逻辑复用现有（无时区=北京时间 / 带+08:00），展示 `timeZone: timezone || 'Asia/Shanghai'`；`formatBeijingTime` 保留为内部快捷（等效 timezone=Asia/Shanghai），或改为薄封装 |
| `Settings.jsx` / `Account.jsx` | 新增「时区」设置项：下拉（自动检测 + 常用 + 手动输入），写 `userApi.patch({ preferences: { timezone } })`；语言切换处同页展示 |
| 展示调用点 | 4 处（Account/UsersAdmin/ChatStream/automationUtils）从 `formatBeijingTime(..., style)` 改为 `formatUserTime(..., { timezone: userPrefs.timezone, style })`；读取 `readCachedUser().preferences?.timezone` + 网络 profile 兜底 |
| `api/client.js` | 无需改（patch 已支持 preferences） |

## 7. 边界与回退

- 老用户：无 `preferences.timezone` → 回退 Asia/Shanghai，与现行为**完全一致**（零回归面）。
- 非法/无法加载的时区名：PATCH 422 拒绝写入；展示层 `timeZone` 非法时 Intl 抛异常 → 统一 catch 回退 Asia/Shanghai。
- DST：所有换算走 `zoneinfo`（Python）/ `Intl`（JS），禁止固定 UTC 偏移。
- 筛选边界：用户时区 `2026-09-01`（00:00–24:00）在 UTC-5 时区对应北京时间 `2026-09-01 13:00` – `2026-09-02 13:00`，字符串比较必须用换算后的北京时间区间。
- API 标注不变：外部调用方继续按 +08:00 理解，无破坏。

## 8. 测试计划

- 后端：`test_tz_user.py`——PATCH 时区合法性（合法/非法/清空）；transactions 日期换算（北京时区不变、UTC-5、UTC+10、含夏令时边界如 America/New_York 3 月/11 月）；automation 创建默认时区继承；scheduler（若做）`next_run_for` 跨时区到期用例。跑 `./run_tests.sh` 全量。
- 前端：`time.test.js` 扩展——formatUserTime 各 style + 时区换算 + 非法时区回退；`npm test` + `npm run build`。

## 9. 分阶段实施

| 阶段 | 内容 | 工作量 | 价值 |
|---|---|---|---|
| M1（最小可用） | 用户设置 + 浏览器时区推荐 + 展示按用户时区（`formatUserTime` 替换 4 处调用点）+ 回退策略 | 中 | 展示即达诉求主体 |
| M2（筛选准确） | points transactions 日期边界换算（后端 zoneinfo） | 小 | 筛选与展示一致 |
| M3（调度对齐） | 任务创建默认取用户时区 + scheduler `next_run_for` 按任务时区触发 | 中 | 定时任务触发时间与用户预期一致 |
| M4（可选） | IP 地理探测兜底接口 + 前端自动检测增强 | 小-中 | 覆盖代理场景 |

- 建议顺序：M1 → M2 → M3 → M4，每阶段独立可交付、可回退。

## 10. 开放问题（待拍板）

1. 时区默认策略：用户首次注册时是否自动写入浏览器时区（推荐），还是保持「未设置=Asia/Shanghai」由用户主动选？（建议：不自动写，设置页推荐即可，保持零回归）
2. 管理员视角：管理后台（UsersAdmin 用户列表）时间列按**管理员自己时区**还是**该用户时区**展示？（建议：按查看者=管理员时区）
3. 调度改造是否本期做（M3）：涉及调度语义变化，建议先 M1+M2 上线观察。
4. IP 探测（M4）是否做：若用户群体基本国内，可不做。

## 11. 风险清单

| 风险 | 缓解 |
|---|---|
| 展示层时区切换引入回归 | 统一 `formatUserTime` 单一入口 + 回退 Asia/Shanghai + 前端单测 |
| 筛选换算错误（DST） | 仅用 zoneinfo/Intl，禁止固定偏移；边界测试覆盖 DST 月份 |
| scheduler 改造影响触发 | 独立阶段 + `next_run_for` 纯函数单测先行 |
| 外部 API 调用方误解 +08:00 变更 | API 标注不变，无破坏；文档明示 |
