# myfund 时间口径规范（Timezone Convention）

> 建立：2026-09-01。全系统默认时间口径 = **北京时间（UTC+8, Asia/Shanghai）**。
> 覆盖：存储、API 出口、前端展示、日期筛选、调度。违反本规范的改动视为缺陷。

## 1. 存储口径

- 生产库：阿里云 RDS MySQL，会话/全局时区 `+08:00`（`NOW()` = 北京时间）。
- 时间列统一为无时区字符串 `YYYY-MM-DD HH:MM:SS`（VARCHAR(32)），语义 = 北京时间。
  - DDL 默认值：`schema_mysql.py` 的 `TS = DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s')`。
  - 业务写入：`datetime('now')` 经 `db_engine.adapt_sql` 翻译为 `NOW()`（MySQL）→ 北京时间。
  - Python 侧 `datetime.now().strftime(...)` 落库 → 服务器本地（Asia/Shanghai）= 北京时间，与库一致。
- sqlite 回滚路径（`DB_ENGINE=sqlite`，仅开发/测试）：`datetime('now')` 为 **UTC**，与生产差 8 小时；
  仅作本地调试，**禁止**作为数据口径依据。测试统一走 `./run_tests.sh`（本机 MariaDB，`+08:00`）。

## 2. API 出口

- `main.py` 的 `CNJSONResponse`（`default_response_class`）在序列化时对 JSON 响应中
  白名单键（`created_at/updated_at/started_at/finished_at/completed_at/sent_at/approved_at/
  last_run_at/build_started_at/occurred_at/created/updated`）且值为无时区
  `YYYY-MM-DD HH:MM:SS` 的字符串统一附加 `+08:00`。
- 效果：API 时间字段自含时区标注（如 `2026-09-01 09:16:00+08:00`），语义自洽。
- 已带时区/ISO/纯日期/非白名单字段不受影响；显式 `JSONResponse`/`FileResponse` 不受影响。
- 新增路由无需特殊处理，默认继承。

## 3. 前端展示

- 统一入口：`apps/myfund-web/src/lib/time.js` 的 `formatBeijingTime(value, {language, style})`。
  - 无时区字符串按 `+08:00` 解析；展示固定 `timeZone: 'Asia/Shanghai'`，任何浏览器时区一致。
  - `style`：`medium`（账户积分记录）/ `compact`（管理后台用户列表）/ `full`（chat 提案，UTC+8 文案）/ `runtime`（自动化执行记录 MM-DD HH:mm）。
- **禁止**在页面中手写 `new Date(无时区字符串)` 或给无时区字符串追加 `Z`（曾致积分记录、chat 提案时间显示快 8 小时，2026-09-01 修复）。
- 日期筛选控件（`<input type="date">`）值按北京时间字符串直接传后端比较，勿做本地时区换算。

## 4. 日期筛选 / 统计

- `/api/user/points/transactions` 的 `date_from/date_to`：字符串比较 `created_at >= 'YYYY-MM-DD'`，存储即北京时间 → 天然北京口径，勿改。
- 管理后台统计 `date('now')`：MySQL 下 `adapt_sql` 翻译为 `CURDATE()`（会话时区 = 北京）；sqlite 下为 UTC 日历日（仅本地注意）。

## 6. 用户级时区（2026-09-01 已实施）

- 用户可设 `preferences.timezone`（IANA 名）：注册时前端自动带浏览器时区；`PATCH /user` 校验合法性（非法 422，空=清空回退）。
- 展示：前端 `lib/time.js` `formatUserTime(value, { timezone, language, style })` 按用户时区展示；未设置/非法一律回退 `Asia/Shanghai`。管理员后台（UsersAdmin）按**查看者（管理员）**时区。
- 筛选：`/api/user/points/transactions` 日期边界按用户时区换算为北京时间后再比较（zoneinfo，DST 正确）。
- 调度：`automation_task.timezone` 参与触发计算（`scheduler.next_run_for` 把任务时区的 HH:MM 换算为服务器本地判断到期）；创建任务默认取用户时区，显式传值优先。
- 设计文档：`docs/myfund-timezone-user.md`（含分阶段与开放问题）。


- 交易日期判断（fund_estimate / agent_tools / tasksdk / fund_lookthrough）显式 `_CN_TZ`/`Asia/Shanghai`，保持。
- 自动化任务 `timezone` 字段默认 `Asia/Shanghai`（前端 `DEFAULT_TZ`），调度展示含时区，保持。
- 例外（不落库、不展示，不改）：JWT `iat/exp`（UTC ISO）、artifacts mtime（UTC ISO）、chat job 内部日志时间。
