# SkillHubs 菜单与「来自 Agent 的任务」可见性设计

| 项 | 值 |
|---|---|
| 文档状态 | 设计稿（待评审，不含实现） |
| 日期 | 2026-09-24 |
| 关联 | 渠道身份 Step B（认领）已上线；生产 `MYFUND_CHANNEL_IDENTITY=on` |
| 影响面 | 只读投影（不写库、不改 schema、不动渠道引擎）；渠道任务以**独立一类「渠道自动化」**呈现，不与站内任务混排 |
| 导航落点 | 左侧新增独立菜单**「SkillHubs」**（`components/Sidebar.jsx`）；页内两个 Tab：① 首页＝三段式引导 +「进入 Skill 商店」按钮 ② 来自 Agent 的任务＝渠道任务只读列表 |
| 代码基线 | 工作区 `services/invstbot`、`apps/myfund-web` 当前分支 |

本文所有事实均给出 `文件:行` 或 `文件·函数名` 来源；无法从代码确认的写入第 14 章。

---

## 1 问题与目标

### 1.1 现状缺口

用户在 agent 侧（盯盘宝，SkillPay 技能）创建的盯盘任务，在 myfund 站内「自动化」页面完全看不到。

原因在代码层面很直接：两条链路各自成一摊，彼此不感知。

- 站内列表只查 `automation_task`，条件只有 `user_id`：`SELECT * FROM automation_task WHERE user_id = ?`（`app/automation.py:1356`·`list_automations`）。
- 渠道任务写在 `ext_watch`，归属锚在 `ext_install`（`app/schema_mysql.py:1020`），站内接口从未读过这两张表；渠道侧 API 走 HMAC 鉴权、前缀 `/ext/v1`（`app/ext_watch.py:16`），与站内 JWT 面（`app/automation.py:54` 导入 `get_current_user`）完全隔离，两条路由分别挂载（`app/main.py:469`、`app/main.py:478`）。

缺口的另一端是身份。渠道侧 `client_ref` 只是盯盘幂等键、不是身份锚（`app/channel_identity.py` 模块 docstring），站内没有把 install 关联到站内账号的能力。Step B 落地后，`ext_install_claim`（install_id → owner_user_id）成为唯一归属来源（`app/channel_claim.py` docstring、`app/schema_mysql.py:1099`），真机已跑通：`ins_942f1f03e0eec5f1 → owner_user_id=15`（`services/myfund/docs/skillpay-integration.md:303`）。归属关系具备，可见性才具备前提。

### 1.2 目标

1. **可见且入口独立**：已认领 install 名下的盯盘任务，出现在左侧「SkillHubs」页的「来自 Agent 的任务」Tab（只读列表 + 详情），与站内自动化完全分开——用户不需要靠徽标去分辨「哪条不是我在这里建的」。
2. **可辨识来源**：入口与 Tab 即是来源表达；Tab 内仍保留轻量来源标记（接口字段 + 徽标），字段取值固定为「渠道」，并带 install（设备）维度。
3. **可解释**：详情能说明它是什么（标的、触发条件、检查频率、通知方式、最近检查/命中情况）、为什么只能看不能改（引导回原对话操作）。
4. **不破坏隔离**：站内自动化引擎与渠道盯盘引擎继续各自独立运行，配额、通知、执行记录口径不混用。

### 1.3 非目标（本期明确不做）

| 非目标 | 说明 |
|---|---|
| 双向同步 | 不做站内改动回写渠道、也不做渠道改动回写站内 |
| 数据迁移 | 不把 `ext_watch` 搬进 `automation_task`（那是第 3 章方案 C） |
| 站内编辑渠道任务 | 本期站内对渠道项零写操作 |
| 改渠道引擎/渠道 API | `ext_watch_engine.py`、`ext_watch.py`、`ext_watch_store.py` 不改行为 |
| 统一配额与计费 | 不合并"站内任务配额"与"每安装 10 条"，只做口径说明 |
| 解绑/换绑 | 沿用 Step B 现状（已归属其他账号拒绝换绑，本期不支持解绑，`skills/myfund-watch/SKILL.md:64`） |

---

## 2 两套体系对照

### 2.1 表结构对照（字段级）

| 维度 | 站内 `automation_task`（`schema_mysql.py:425`） | 渠道 `ext_watch`（`schema_mysql.py:1020`） | 语义差异与影响 |
|---|---|---|---|
| 主键 | `id BIGINT AUTO_INCREMENT` | `watch_id VARCHAR(40)`（`w_` + 12 字节 hex，`ext_watch_store.py:378`） | ID 类型不同，站内路径参数是 `int`（`automation.py:2277`），渠道项不能直接塞进 `/{task_id}` |
| 归属 | `user_id BIGINT NOT NULL` + FK 到 `user` | `install_id VARCHAR(40) NOT NULL`（`ext_watch` 无 user_id） | 渠道项归属必须先经 `ext_install_claim` 解析（`schema_mysql.py:1099`） |
| 名称 | `name`、`description` 均有 | 只有 `condition_text`、`note` | 渠道项需要服务端合成展示名（待确认，见 14 章） |
| 标的 | `symbols`（JSON 数组字符串，可多标的） | `symbol` + `market`（单标的，market ∈ A/HK/US，`ext_watch_store.py:353`） | 站内 `symbols` 无市场字段；渠道项需额外带 `market` |
| 触发语义 | `task_type` + `definition`（LONGTEXT，条件/工作流体系） | `condition_json` + `condition_text`（价格阈值/区间/1d 涨跌幅，`ext_watch_store.py:219`） | 语义族只有部分交集，无法无损互译 |
| 调度 | `schedule_type ∈ cron/interval/daily`（`schema_mysql.py:431`，代码另接受 `none`：`automation.py:77`）+ `schedule_value` 文本 | `interval_sec INT`（60–86400，`ext_watch_store.py:297`） | 站内是"计划表达"，渠道是"轮询秒数"，不能直接填 `schedule_value` |
| 状态 | `status ∈ draft/pending_approval/active/paused/rejected/completed/building/failed` + `enabled`（`schema_mysql.py:435-438`） | `status ∈ enabled/paused/deleted`（默认 `enabled`，`schema_mysql.py:1029`；更新仅接受 enabled/paused，删除置 deleted，`ext_watch_store.py:432-434`） | 取值域不同，需映射；`deleted` 不进站内列表 |
| 通知 | `notify_channel` 平台字符串（`wechat/feishu/dingtalk/email/qq/telegram`，`app/notify.py:1843`·`coerce_notify_channel`），实际投递走站内 `notification_*` 系列 | `notify_json`：`type ∈ dingtalk/feishu/qq`；dingtalk/feishu 带 `webhook`（含 access_token）与 `secret`，qq 带 `user_id`/`channel_id`（`ext_watch_store.py:246-294`） | 通道模型不同；渠道 webhook/secret 属机密，绝不能出境到站内接口 |
| 时间 | `created_at` = `%Y-%m-%d %H:%i:%s`（空格分隔，本地时区语义，`schema_mysql.py:3` 的 `TS`） | `now_text()` → ISO8601 带 `T` 与 `+08:00`（`ext_watch_store.py:121`） | **字符串直接比较会排错序**，混排必须解析成时间再排 |
| 运行记录 | `automation_run`（`schema_mysql.py:546`），有 `task_name` 快照；`miss` 也是显式状态 `no_hit`（`schema_mysql.py:6`） | `ext_watch_event`（`schema_mysql.py:1044`），只落 `hit`/`error`，`miss` 直接 return 不落事件（`ext_watch_store.py:565`） | 站内"执行记录"tab 天然不含渠道项；渠道的"检查频率感"只能靠 `last_checked_at` |
| 配额 | 站内任务无条数上限（代码未见配额校验，`automation.py:1385`·`create_automation` 直接落库） | 每安装 `quota_watch` 默认 10（`schema_mysql.py:1005`），`create_watch` 计数 `status != 'deleted'` 后拒绝（`ext_watch_store.py:346-351`，错误码 `WATCH_QUOTA_EXCEEDED` 403） | 两套口径，UI 必须说清 |
| 通知频控 | 站内未在任务层做每日频控（投递走 `notification_outbox` 重试） | 每 watch 每日最多 5 次 + 两次通知间隔 ≥1800s（`ext_watch_store.py:545-548`），计数落 `notify_count_today`/`notify_date` | 渠道项的"今天已提醒 N 次"是渠道口径 |
| 版本/审计 | `automation_task_version`（`schema_mysql.py:463`）、`automation_run`、`automation_task_feedback` | 无版本概念 | 渠道项详情不能挂版本历史/反馈 UI |
| 渠道身份 | 无 | `ext_install_claim`（owner）、`ext_channel_identity`（`PK(install_id, client_ref)`，`UNIQUE(user_id)`，`schema_mysql.py:1082`）、`ext_claim_code`、`ext_claim_rate` | 只有 `ext_install_claim` 能当归属来源 |

### 2.2 为什么"简单双写"是坏方案

1. **归属双写冲突**：`ext_watch` 的归属是 install 级、可变（认领前不存在归属）；`automation_task.user_id` 非空且有外键。认领之前渠道任务根本不知道该写哪个 user_id。
2. **状态双源**：渠道侧可以随时 `paused`/`deleted`（`ext_watch_store.py:416`·`update_watch`），站内也有一套 status 机（含 `building`、`pending_approval`）。双写必然面对"谁是真源、冲突怎么合"。
3. **两个调度器都活着**：站内调度是 `app.scheduler` 的 asyncio 循环（`automation.py:33` 模块 docstring），渠道是 60 秒 tick + MySQL 命名锁（`ext_watch_engine.py:22`、`ext_watch_engine.py:105-110`）。同一语义任务被两个引擎各跑一遍，会重复通知。
4. **配额口径互相污染**：渠道每条任务都受"每安装 10 条"约束（`ext_watch_store.py:350`），一旦写进 `automation_task` 而站内又按自己的列表计数，就会出现"渠道拒绝创建的额度，站内却认为没超"的错位。
5. **机密字段过境**：`notify_json.webhook`/`secret`（`ext_watch_store.py:246-294`）若双写进 `automation_task.notify_channel` 或 `definition`，等于把第三方机器人令牌复制进站内表，脱敏面爆炸。

---

## 3 方案取舍

| 方案 | 做法 | 优点 | 缺点/风险 | 结论 |
|---|---|---|---|---|
| A 只读投影（独立菜单 + Tab 2） | 按 owner 汇总渠道任务，作为左侧「SkillHubs」页「来自 Agent 的任务」Tab 的只读列表（见 3.1、3.2） | 零写副作用；不改 schema、不动引擎；开关可秒级回滚；实现面最小（一个读路径 + 一个分类视图） | 站内不能操作渠道任务；两处仍有两套真相 | **推荐（M1）** |
| B 双写同步表 | 渠道 `create_watch`/`update_watch` 时同步写 `automation_task` | 站内列表天然同源，可复用全部既有 UI | 第 2.2 章的 5 个问题全中：归属在认领前不可知、双引擎重复推送、配额错乱、状态回写竞态、机密字段过境；且需要给渠道引擎加事务耦合 | 不推荐（若要演进，须先统一调度与配额，属 M3 范畴） |
| C 迁移接管 | 把 `ext_watch` 迁成 `automation_task`，废弃渠道表 | 终局只有一套真相，配额/通知/UI 统一 | 改动面最大：条件语义翻译、通知模型统一、渠道 API 兼容层、双跑与回滚窗口、SkillPay 客户端零升级风险；一次性风险高 | 不推荐本期做 |

### 3.1 呈现形态：左侧独立菜单 还是 页内分类 / 混排

本轮明确取**左侧新增独立菜单「SkillHubs」**，页内两个 Tab。三种形态对比：

| 形态 | 做法 | 优点 | 代价/风险 | 结论 |
|---|---|---|---|---|
| 混排 + 徽标 | 渠道项并入站内自动化同一列表，靠徽标区分来源 | 一屏看全 | 配额口径、状态语义、可操作性三种差异同压一张卡片，容易被误读为「站内任务出问题了」 | 不采用 |
| 自动化页内分类 | 站内「自动化」页加分段控件/Tab，第二类为「渠道自动化」 | 不动导航；复用自动化页壳 | 用户得先想到去「自动化」页找 Agent 建的任务；而「Agent 来的东西」在用户心智里是另一类入口，不是自动化的子类 | 次选 |
| **左侧独立菜单（采用）** | 左侧导航新增「SkillHubs」，页内 Tab：① 首页（三段式引导 + 进入 Skill 商店）②「来自 Agent 的任务」（渠道任务只读列表） | 入口位置与用户心智一致（技能/Agent 是一条独立产品线）；首页承担「这是什么、怎么用」的解释职责；将来接更多技能或渠道时，扩展点天然在这里 | 多一个导航项；需要新页面壳与 i18n 命名空间 | **采用（M1）** |

实现上仍属本章方案 A 的数据来源：只读投影，不写库、不改 schema、不动渠道引擎；变的是入口位置与页面编排，不是数据方案。

### 3.2 页面结构与信息架构（「SkillHubs」）

**导航落点。** 左侧导航项定义在 `apps/myfund-web/src/components/Sidebar.jsx:138` 一带（数组项形如 `{ to, labelKey, icon, section }`，`section: 'business'`）；新增一项 `{ to: '/skillpubs', labelKey: 'nav.skillpubs', icon: <IconSkill />, section: 'business' }`，路由注册在 `App.jsx`（与现有 `/automations`、`/artifacts` 同层），页面壳沿用懒加载模式（`App.jsx:30`）。注意与既有 `/admin/skills`（管理端 `SkillsAdmin.jsx`，`App.jsx:265`）区分：新菜单是**面向普通用户的技能入口**，不是管理后台，路由与权限都不同。

**Tab 1 · 首页：三段式引导。** 用三步图讲清「技能从哪来、怎么到你手里、在哪里用」：

页面标题为 **SkillHubs**，标题下方一行说明文案「在你的常用 Agent 中植入 myfund，让它为你的 Agent 服务」（i18n 键 `skillpubs.subtitle`）；该标题与说明只在首页 Tab 显示，切到「来自 Agent 的任务」时隐藏。

| 步骤 | 文案（草案） | 视觉元素建议 | 交互 |
|---|---|---|---|
| ① 从 SkillPay 选择 Skill | 「在 SkillPay 商店挑选技能，按月订阅」 | 商店卡片/订阅图标 + 序号 1 | 无跳转（或跳商店，见第 14 章） |
| ② 发给你的 Agent | 「把技能发给你的 Agent」 | 对话气泡 + 传递箭头 + 序号 2 | 无跳转 |
| ③ 在第三方 Agent 使用 myfund | 「Agent 在对话里直接调用 myfund 的能力」 | 箭头汇入 myfund 标识 + 序号 3 | 无跳转 |

三步横向等分并用连接线/箭头串联，窄屏转纵向堆叠。图示下方放主按钮 **「进入 Skill 商店」**，指向 `https://skillpay.alipay.com/public/myfund`（`<a href=… target="_blank" rel="noopener noreferrer">`，地址以常量形式声明，便于将来换链）；按钮下方一行次要说明，链到设置页「配对码」区块（`settings.claimCode.*`，`lib/i18n.js:1168`），用于首次绑定设备。第 ① 步按决定**不做跳转**，商店入口只由这一个按钮承担。

**视觉约定（轻量）。** 不引入插画库：三步用同一套线性图标 + 序号圆点表达；卡片圆角、描边、间距沿用现有 `styles/` 的卡片与徽标变量；连接线用 1px 描边 + 小箭头（CSS 伪元素即可，不上图片）。主按钮沿用站内主按钮样式（可参考 `ChannelClaimCode.jsx` 附近的按钮类），外链图标用小号 `↗`。颜色只用在「渠道来源」徽标与三步序号上，避免整页花哨。窄屏（<640px）三步纵向排布，连接线改竖直。

**Tab 2 · 来自 Agent 的任务。** 即第 4–9 章的渠道任务只读列表与详情：按 owner 投影 `ext_watch`，默认 `created_at DESC` 排序，卡片与详情均只读，操作引导回原对话。

**加载与空态。** 两个 Tab 互不阻塞：Tab 1 是纯静态文案（零接口），只有切到 Tab 2 才请求 `GET /api/automations/channel`。

Tab 2 的空态以「用户从未在其他 Agent 用过」为主场景设计，分三支：

| 情境 | 判定 | 展示 |
|---|---|---|
| A 从未在其他 Agent 使用（主场景） | 列表为空，且该 owner 名下没有任何设备记录 | 引导型空态：「还没有来自 Agent 的任务」+ 三步提示（去商店装技能 → 把技能发给你的 Agent → 在对话里让助手建任务，对齐 Tab 1 的 ①②③）+ 主按钮「进入 Skill 商店」（同一商店地址）+ 次要点链「已有设备？去绑定」→ 设置页配对码 |
| B 有设备但未绑定 | 列表为空，且存在未认领 install | 「有设备尚未绑定到本站内账号」+ 跳配对码区块；说明绑定后该设备的任务会出现在这里 |
| C 已绑定但暂无任务 | 列表为空，且有已认领 install | 中性空态「这个 Agent 还没有创建任务」+ 一行命令示例（在原对话里让助手执行 `create …`） |

空态判定的计数来源：M1 在 `GET /api/automations/channel` 响应里附带 `meta.claimed_installs`（当前 owner 在 `ext_install_claim` 中的记录数，包含停用或暂无任务的 install）与 `meta.unclaimed_installs`（全局未认领 install 数，沿用既有口径）；两者仅为计数，不含设备标识。列表为空时：B 支为 `meta.unclaimed_installs > 0`；C 支为 `meta.unclaimed_installs == 0` 且 `meta.claimed_installs > 0`；A 支为两者皆为 0。加载失败时只降级该 Tab（局部错误态 + 重试），不影响 Tab 1 与站内其它页面。


## 4 归属与可见性规则

### 4.1 归属解析路径

```
站内 JWT user.id
  → SELECT install_id FROM ext_install_claim WHERE owner_user_id = ?   -- 走 idx_install_claim_owner
  → SELECT * FROM ext_watch WHERE install_id IN (...) AND status <> 'deleted'
  → JOIN ext_install ON install_id 取 display_name / status / quota_watch
```

- 唯一锚是 `ext_install_claim.owner_user_id`（`app/channel_claim.py` docstring 明确"ext_install_claim is the single source of ownership for every client_ref"）。
- `ext_channel_identity` 可选用于补充渠道用户映射（`install_id` + `client_ref → user_id`），但**不作为归属判据**；`client_ref` 只是盯盘幂等键（`app/channel_identity.py:45`·`identity_for`，`ext_watch_store.py:326-338`）。
- 归属判据必须与认领写入口径一致：认领时校验 owner 为 `enabled=1` 且 `account_kind='local'`（`app/channel_claim.py:82-90`·`_owner`）。

### 4.2 可见性规则

| 场景 | 规则 |
|---|---|
| 未认领 install | **一律不展示**（不做"孤儿任务"展示，避免把别人的设备数据泄给任意登录用户） |
| install 状态非 `active` | 不展示（`ext_install.status` 默认 `active`，`schema_mysql.py:1004`；停用安装连渠道引擎都不再检查，见 `ext_watch_store.py:510`·`due_watches` 的 `i.status='active'` 条件） |
| 同一 owner 多 install | 在 Tab 2 列表内合并展示，每条带 `install` 维度（掩码 install 标识 + 安装昵称），支持按 install 过滤 |
| 渠道任务 `status='deleted'` | 不展示（与渠道 `list_watches` 默认口径一致，`ext_watch_store.py:400`） |
| owner 账号被禁用 | 列表返回空 + 不抛错（避免登录态可用但页面报错）；详情接口返回 403 `OWNER_UNAVAILABLE`（复用现有码语义，`app/channel_claim.py:88`）。具体取哪种见第 14 章 |
| 越权 | 任何情况下只按当前 `user.id` 解析出的 install 集合查询；不接受前端传入 install_id / watch_id 作为归属依据 |

可选增强（非本期必做，见 14 章）：页面上给"有设备未认领"的提示，引导到设置页配对码入口（`settings.claimCode.*`，`apps/myfund-web/src/lib/i18n.js:1168`；组件 `components/ChannelClaimCode.jsx`）。该提示需要额外查询"存在 install 但无 claim 行"，属额外读路径。

---

## 5 数据映射表（ext_watch → 站内展示模型）

服务端输出建议**与站内项同形**（顶层字段名保持一致），使前端卡片渲染、`scheduleText`、`taskStatusLabel` 等工具函数可复用，另加 `source`/`readonly`/`channel` 扩展块。

| 站内输出字段 | 来源 | 转换/文案规则 |
|---|---|---|
| `id` | `ext_watch.watch_id` | 组装为 `ext:<watch_id>`，例如 `ext:w_71bd916b9a66439cb52a4afe`；与站内自增数字 id 不冲突 |
| `source` | 常量 | 固定 `"channel"`（站内现有取值 `custom`/`template`/`proposal`/`auto`/`workflow`，见 `automation.py:919-922`、`automation.py:1256`、`automation.py:772`、`chat_auto_command.py:113`）。**仅投影，不写回 `automation_task.source`** |
| `readonly` | 常量 | `true`（前端唯一判据，勿用 id 前缀判断） |
| `name` | `symbol` + `condition_text` | 例如「03330 价格低于 20」；生成规则待确认（14 章） |
| `description` | `note` | 空则填「由盯盘宝创建」类固定文案（i18n） |
| `symbols` | `symbol` 单值数组 | 与站内 `symbols`（JSON 数组）同形 |
| `schedule_type` | 常量 | `"interval"`（渠道只有轮询语义） |
| `schedule_value` | `interval_sec` | 输出 `"<n>s"` 明确单位（不要复用站内 `30m`/`1h` 字面量，避免 `scheduleText` 误判，`automationUtils.js:190-198`） |
| `timezone` | 常量 | `"Asia/Shanghai"`（渠道引擎 TZ = Asia/Shanghai，`ext_watch_store.py:24`） |
| `enabled` | `status` | `enabled → true`；`paused → false` |
| `status` | `status` | `enabled → "active"`；`paused → "paused"`（与站内 `isPaused`/`taskStatusLabel` 语义对齐，`automationUtils.js:259`、`automationUtils.js:266`） |
| `notify_channel` | `notify_json.type` | 只回类型（`dingtalk/feishu/qq`）；补齐 `notify_configured: true` |
| `prompt` | 常量 `""` | 渠道任务无 prompt 概念；详情降级展示（`automationUtils.js:240`·`displayPromptText` 会回落到 description） |
| `executing` | — | 恒 `false`（无 `automation_run` 概念） |
| `channel.watch_id` | `watch_id` | 原值（用于回原对话核对） |
| `channel.market` | `market` | `A/HK/US` |
| `channel.condition_text` | `condition_text` | 触发条件主文案（如「价格低于 20」） |
| `channel.condition_kind` | `condition_json.type` | `price_below`/`price_above`/`price_between`/`change_pct`（枚举见 `ext_watch_store.py:219-243`），供前端图标/文案分支 |
| `channel.interval_sec` | `interval_sec` | 数值原样，前端渲染为「每 N 分钟/秒」 |
| `channel.notify_type` | `notify_json.type` | 同 `notify_channel` |
| `channel.last_checked_at` | `last_checked_at` | 站内展示需去掉 `T`/`+08:00`（`formatRunTime` 只吃站内格式，`automationUtils.js:255`） |
| `channel.last_hit_at` | `last_hit_at` | 同上；`null` 时前端显示"—" |
| `channel.hit_count` | `hit_count` | 累计命中次数 |
| `channel.notify_count_today` | `notify_count_today` + `notify_date` | 只在 `notify_date` 等于当天时显示，否则按 0（对照 `ext_watch_store.py:542` 的计数口径） |
| `channel.install` | `ext_install` | `{install_masked, display_name, status}`；`install_masked` 用哈希前缀掩码风格（参照 `channel_identity.py:65` 的 `ins#xxxxxx…`） |
| `channel.quota` | `ext_install.quota_watch` + 计数 | `{used, limit}`，`used` 只数非 deleted |
| `channel.created_at` | `created_at` | 归一化时间 |

### 5.1 UI 上必须隐藏的项

| 字段 | 位置 | 理由 |
|---|---|---|
| `notify_json.webhook` | `ext_watch.notify_json` | 含机器人 access_token（`ext_watch_store.py:276-288`） |
| `notify_json.secret` | 同上 | 机器人签名密钥 |
| `notify_json.user_id` / `channel_id` | qq 分支 | 第三方账号标识，`validate_notify` 校验其为正整数（`ext_watch_store.py:258-267`） |
| `ext_install.secret_hash` | `schema_mysql.py:1001` | HMAC 密钥材料 |
| `qq_secret_enc`/`fs_secret_enc`、`qq_user_openid`/`fs_user_openid`、`qq_bind_key` | `schema_mysql.py:1008-1016` | 渠道绑定凭据（已加密，仍不外发） |
| `install_id` 原值 | 各处 | 出站只给掩码；`ext_install_claim.install_id` 为 `VARBINARY(160)`（`schema_mysql.py:1100`），不入 JSON |
| `client_ref` | `ext_watch.client_ref` | 幂等键，非身份信息，但无展示价值且可用于关联侧信道，默认不出站 |
| `ext_watch_event.payload_json` | 事件表 | 行情快照，M1 不展示（若 M2 展示，需单独脱敏设计） |

---

## 6 接口设计

### 6.1 列表：渠道自动化独立端点（站内端点保持原样）

既然入口独立（独立菜单 + Tab 2），推荐**新增专用端点**，而不是给站内端点加合并开关——`GET /api/automations`（`app/automation.py:1356`）的签名与行为保持完全不变，既有调用方零感知；渠道分类单独取数：

| 端点 | 参数 | 语义 |
|---|---|---|
| `GET /api/automations/channel` | `install` 可选 | 返回 `{items, meta:{unclaimed_installs, claimed_installs}}`；`items` 为当前 owner 名下渠道任务数组；开关关闭时 `items` 为空且两个计数均为 0，未认领时 `items` 为空且 `claimed_installs` 为 0 |
| `GET /api/automations/channel/{watch_id}` | 无 | 单条渠道任务详情（见 6.2） |
| `GET /api/automations`（不变） | 原有参数 | 站内任务，行为与现状一致 |

若评审倾向「一个入口取两类」，可退而给 `GET /api/automations` 加 `source=channel` 参数；**不推荐** `include_channel=1` 的合并模式——那正是本轮否掉的「混排」形态。`install` 参数只用于多设备场景下按掩码过滤，权限仍由服务端 owner 校验保证。

| 参数 | 默认 | 语义 |
|---|---|---|

渠道列表新端点返回 **`{items, meta:{unclaimed_installs, claimed_installs}}`** 对象，其中 `items` 为渠道任务数组、`meta.unclaimed_installs` 为全局未认领安装计数、`meta.claimed_installs` 为当前 owner 在 `ext_install_claim` 中的记录数；两个计数均不含 install 标识，且不受 `install` 列表过滤影响。开关关闭时返回 `{"items": [], "meta": {"unclaimed_installs": 0, "claimed_installs": 0}}`，渠道读路径零查询；站内端点仍返回数组，既有调用方零感知。

渠道项形状（示例字段，均为第 5 章映射产出）：

```json
{
  "id": "ext:w_71bd916b9a66439cb52a4afe",
  "source": "channel",
  "readonly": true,
  "name": "03330 价格低于 20",
  "symbols": ["03330"],
  "schedule_type": "interval",
  "schedule_value": "60s",
  "enabled": true,
  "status": "active",
  "notify_channel": "dingtalk",
  "notify_configured": true,
  "channel": {
    "watch_id": "w_71bd916b9a66439cb52a4afe",
    "market": "HK",
    "condition_kind": "price_below",
    "condition_text": "价格低于 20",
    "interval_sec": 60,
    "last_checked_at": "2026-09-24 16:52:53",
    "last_hit_at": null,
    "hit_count": 0,
    "notify_count_today": 0,
    "install": {"install_masked": "ins#942f1f…", "display_name": "…", "status": "active"},
    "quota": {"used": 1, "limit": 10},
    "created_at": "2026-09-24 13:42:11"
  }
}
```

### 6.2 详情：新增静态路径端点

站内详情是 `GET /api/automations/{task_id}` 且 `task_id: int`（`app/automation.py:2277`），`ext:...` 字符串会直接 422。因此新增：

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/automations/channel/{watch_id}` | 单条渠道项详情；404 语义与站内一致（找不到/非本人/未认领统一 404，避免探测） |

**路由注册顺序**：必须放在 `/{task_id}`（`automation.py:2277`）之前，参照仓库既有约定（`ext_watch.py:130` 注释 "Static route must precede /watch/{watch_id}"；站内 `/script-library`、`/templates`、`/runs` 亦在 `/{task_id}` 之前）。

详情是否附带最近事件（`ext_watch_event` 最近 N 条 `hit`/`error`）留作待确认项；若要带，建议独立端点，避免列表聚合变重。

### 6.3 分页 / 排序 / 筛选

- 站内列表当前**无分页**（`automation.py:1361` 直接 `ORDER BY id DESC` 全量）。渠道项并入后总量仍为个位数级（见 11 章），M1 维持无分页。
- 排序：Tab 2 内按 `created_at DESC`（渠道无自增 id）；站内自动化页仍按 `id DESC`，两者互不影响。渠道 `created_at` 是带 `T` 与 `+08:00` 的 ISO 串、站内是空格分隔的本地时间串，各自归一化即可；跨入口混排的场景不存在。
- 筛选：`source`/`install` 仅作用于返回集合；未认领 install 永不出现（第 4 章）。

### 6.4 错误码与语义

| 场景 | 码 | HTTP | 说明 |
|---|---|---|---|
| 开关关闭（`MYFUND_CHANNEL_TASK_VISIBILITY=off`） | 列表无渠道项 | 200 | 静默降级，不报错 |
| 用户无任何 claim 行 | 列表无渠道项 | 200 | 静默 |
| 详情：watch 不存在 / 不属于该 owner / 未认领 | `CHANNEL_WATCH_NOT_FOUND` | 404 | 三者同一响应，防探测 |
| 详情：owner 账号被禁用或非 local | `OWNER_UNAVAILABLE` | 403 | 复用现有码语义（`app/channel_claim.py:88`） |
| 渠道身份能力未开启（`MYFUND_CHANNEL_IDENTITY=off`） | `CHANNEL_IDENTITY_DISABLED` | 503 | 复用（`app/channel_claim.py:28`） |

### 6.5 写接口：一律拒绝渠道项

站内写路径概览（均要求 JWT）：`POST /api/automations`（1356 区块）、`PATCH /{task_id}`（`automation.py:2561`）、`DELETE /{task_id}`（`automation.py:2731`）、`POST /{task_id}/run`（`automation.py:2108`）、`/{task_id}/approve|reject|rebuild|rollback` 等。

本期约定：

1. 前端对 `source === 'channel'` 的项**全部隐藏/禁用**写操作（第 7 章）。
2. 后端**不新增**写路由；客户端若仍把 `ext:w_xxx` 发到 `/{task_id}`，FastAPI 的 `int` 路径参数校验会返回 422（现有行为，非新增逻辑）。
3. 若要服务端返回明确拒绝码（推荐 M2 前补），在 `/api/automations/channel/{watch_id}` 下显式注册 `PATCH`/`DELETE` 并返回 `409 CHANNEL_ITEM_READONLY` + 文案「渠道任务请在原对话中操作」。**这是新增行为，M1 不做**，避免扩大改动面。

---

## 7 前端设计

### 7.1 Tab 2 的列表实现（复用自动化卡片样式）

- Tab 切换：页面壳提供两个 Tab（首页 / 来自 Agent 的任务），默认落在首页；Tab 状态可放 URL query（`/skills?tab=tasks`）以便刷新后保持，也可纯本地状态（见第 14 章）。
- 取数：新增 `automationsApi.listChannel()` 打 `GET /api/automations/channel`，**切到 Tab 2 才请求**，失败只影响该 Tab；站内自动化页的 `loadTasks`（`Automations.jsx:78-95`）与 `automationsApi.list`（`client.js:929`）完全不改。
- 分组：现有分组逻辑是 `building / active / paused`（`Automations.jsx:322-326`）。渠道项映射后 status 只为 `active`/`paused`，天然归入后两组，无需改分组。
- 徽标：卡片标题区（`Automations.jsx:344-352`）在 `${row.name}` 后追加来源徽标，复用现有徽标样式类（`auto-tpl-badge`，`styles/automations.css:253`）或新增 `auto-src-badge is-channel`。徽标文案：中文「渠道」，英文待定（14 章）。
- 状态徽标：`taskStatusLabel(row, t)` 直接可用；渠道项 `executing=false`，不会出现"执行中"误导。
- 计划文案：`scheduleText(row, t)` 对 `interval` + `"60s"` 会落到 `automations.everySchedule` 分支（`automationUtils.js:190-194`），文案是「每 60s · Asia/Shanghai」，中文下略生硬。建议新增 `channelIntervalText(interval_sec, t)`（`automationUtils.js`），渠道项走专用文案（「每 1 分钟」/「每 5 分钟」/「每 2 小时」）。
- 操作按钮（`Automations.jsx:377-430` 区块）：渠道项 —— 「调度」隐藏（`TaskSchedulerModal` 用 `rows.find(Number(r.id) === Number(selectedTaskId))` 定位，字符串 id 会解析成 NaN，必然取不到任务，`Automations.jsx:632-636`）；「编辑」「执行」「重建」隐藏；「详情」保留。
- 详情打开：`openDetail(row)` 对渠道项改走新端点取数；`onRan`、`onUpdated` 等回调不适用，传空实现。
- 空态：现有空态引导是"新建自动化"（`Automations.jsx:312-318`）。渠道任务存在但站内任务为空时，空态文案应改为中性（如「暂无站内自动化；渠道任务见下方」），避免用户误以为任务丢了。

### 7.2 详情弹窗（`components/AutomationDetailModal.jsx`）

降级策略（渠道项走只读视图）：

| 区块 | 站内项 | 渠道项 |
|---|---|---|
| 头部 | 名称 + 状态徽标 + 模板徽标（`:127-146`） | 名称 + 状态徽标 + 「渠道」徽标 |
| Prompt 视图 | `displayPromptText`（`:296-306`） | 隐藏，改为「触发条件 / 检查频率 / 通知方式 / 最近检查」字段块 |
| 计划 | `scheduleText`（`:311-314`） | `channelIntervalText` |
| 版本历史 | `automationsApi.versions`（`:88-108`） | **不请求、不渲染**（渠道无版本概念） |
| 反馈偏好 | `automationsApi.feedback`（`:110-125`） | **不请求、不渲染** |
| 哨兵面板 | `<WorkflowSentinelPanel taskId={row.id}>`（`:405-407`） | **不挂载**（会打 `/{task_id}/signals`，字符串 id 无效） |
| 底部操作 | 运行/暂停/编辑/删除（`:461-505`） | 全部替换为一条只读提示 + 「回原对话操作」说明 |

只读提示文案（示例，i18n）：

- 标题：`automations.channelReadonlyTitle` = 「渠道任务仅可查看」
- 说明：`automations.channelReadonlyHint` = 「此任务由盯盘宝在你的设备上创建，站内不支持修改或删除。」
- 引导：`automations.channelActionHint` = 「需要暂停、修改条件或删除，请在原对话中让助手执行：」+ 代码块 `list --json` / `claim --code <六位配对码>`（命令名取自 `skills/myfund-watch/SKILL.md:41`、`skills/myfund-watch/SKILL.md:60`）
- 未认领引导（可选）：`automations.channelUnclaimedHint` = 「有设备尚未绑定到本站内账号，认领后其任务会出现在这里。」+ 跳转设置页配对码区块（`settings.claimCode.*`，`lib/i18n.js:1168`）

实现上建议：在 `AutomationDetailModal` 增加 `isChannelRow(row)` 判定（对齐既有 `isWorkflowAutomation` 按 `row.source` 分支的写法，`AutomationDetailModal.jsx:39-44`），所有副作用 effect 用 `if (isChannelRow(row)) return;` 短路。

### 7.3 i18n 键命名

沿用现有前缀式扁平键（zh 字典 `lib/i18n.js:8`，en 字典 `lib/i18n.js:2527`；`automations.*` 现有键分布在 `:820-937` 与 `:3012-3044`）。建议新增：

```
automations.channelBadge
automations.channelSourceLabel
automations.channelReadonlyTitle
automations.channelReadonlyHint
automations.channelActionHint
automations.channelUnclaimedHint
automations.channelQuotaNote
automations.channelNotifyQuota
automations.channelEmptyHint
automations.channelInstallLabel
```

页面壳与首页另需一组新命名空间（与 `automations.*` 分开，便于以后复用）：

```
nav.skillpubs
skillpubs.title
skillpubs.tab.home
skillpubs.tab.tasks
skillpubs.intro.step1Title / skillpubs.intro.step1Desc
skillpubs.intro.step2Title / skillpubs.intro.step2Desc
skillpubs.intro.step3Title / skillpubs.intro.step3Desc
skillpubs.intro.storeCta
skillpubs.intro.bindHint
skillpubs.tasks.empty
skillpubs.tasks.emptyUnclaimed
skillpubs.tasks.emptyNoTask
```

Tab 2 内部仍用 `automations.channel*` 那组键（上面列出的部分），避免两套文案漂移。

命名风格对齐 `settings.claimCode.*`（`lib/i18n.js:1168-1187`）：标题/说明/错误分键，变量用 `{time}` 式占位。

### 7.4 无障碍与移动端

- 徽标必须是文本或带 `aria-label`，不只用颜色区分来源（现状状态徽标已含文本，沿用）。
- 只读按钮若隐藏而非禁用，需保证键盘 Tab 顺序不留空位；若选择"禁用态展示"，须带 `title`/`aria-describedby` 说明原因（参照现有 `lockTitle` 写法，`Automations.jsx:335`）。
- 详情只读提示使用 `role="note"`，命令块用 `<code>`（对齐 `ChannelClaimCode.jsx:130` 的写法）。
- Tab 语义：容器 `role="tablist"`，每个 Tab `role="tab"` + `aria-selected` + `aria-controls`，面板 `role="tabpanel"`；键盘支持左右方向键切换，焦点可见（对齐 `Settings.jsx` 现有分区切换的交互习惯）。
- 移动端：卡片网格（`auto-grid`）在窄屏堆叠；新增徽标与只读提示不得撑破卡片，命令代码块需可横向滚动。

---

## 8 计数与配额口径

1. **两套配额互不相干**：站内任务无条数限制（`automation.py:1385`·`create_automation` 未见配额校验）；渠道是每安装 10 条（`schema_mysql.py:1005` 默认值，随 `register` 返回，`ext_watch_store.py:171`）。
2. **UI 必须显式声明**：在渠道项区块或详情页加一行 `automations.channelQuotaNote` = 「渠道任务不计入站内任务数量，受安装 10 条上限约束（当前 3/10）」。
3. **配额用量计算口径**：`used = COUNT(*) FROM ext_watch WHERE install_id = ? AND status <> 'deleted'`，与 `create_watch` 的校验口径完全一致（`ext_watch_store.py:346-351`），否则会出现"显示还能建、实际被拒"。
4. **通知频控展示**：渠道每 watch 每日最多 5 次提醒、间隔至少 30 分钟（`ext_watch_store.py:545-548`）。展示为「今日已提醒 N/5」，仅在 `notify_date` 为当天时按实际值显示，跨天显示 0/5。不要把它与站内的投递重试（`notification_outbox.max_attempts`，`schema_mysql.py:730` 区块）混为一谈。
5. **列表计数文案**：若列表页展示"共 N 个任务"，需拆分「站内 N1 / 渠道 N2」，不要相加成一个数。

---

## 9 安全与审计

| 项 | 要求 |
|---|---|
| 归属校验 | 服务端只信任 JWT `user.id` → `ext_install_claim` 的解析结果；不接受前端传入 owner/install/watch 作为越权依据 |
| 越权保护 | 渠道项查询必须带 owner 过滤；详情 404 与 403 不要泄露"任务存在但非你所有"（统一 404） |
| 脱敏 | 出站字段白名单（第 5.1 章）：webhook、secret、install secret、openid、install_id 原值、client_ref、事件 payload 一律不出站；install 只给哈希掩码前缀 |
| 日志 | 结构化日志字段：`route`、`action(list/detail)`、`owner_user_id`、`install_masked`、`watch_id`、`result(ok/404/403)`、`channel_enabled`、时间戳。**禁止**记录 webhook/secret/配对码/install_id 原值（对齐仓库既有约定：渠道侧"DB/HTTP 异常文本不回显不落日志"，`app/ext_watch.py:88-92`） |
| 审计落库 | M1 **不新增审计表**（避免引入 schema 变更与回滚成本），只走结构化日志；若要做落库审计，需单独立项（14 章） |
| 只读保证 | M1 服务端**零写**：不写 `ext_watch`、不写 `ext_install_claim`、不写 `automation_task`；开关关闭时不查询渠道表 |
| 开关依赖 | 仅当 `MYFUND_CHANNEL_IDENTITY=on`（`app/channel_identity.py:36`）且本设计新开关为 on 时才投影 |

---

## 10 灰度与回滚

| 项 | 建议 |
|---|---|
| 开关名 | `MYFUND_CHANNEL_TASK_VISIBILITY`（沿用 `MYFUND_*` 环境变量风格，参照 `MYFUND_CHANNEL_IDENTITY`、`MYFUND_EXT_WATCH_ENGINE`） |
| 默认值 | `off`。关闭时：`GET /api/automations/channel` 返回空数组、前端隐藏 Tab 2，不查 `ext_install_claim`/`ext_watch`（零额外读、零写） |
| 二级开关（可选） | `MYFUND_CHANNEL_TASK_SUGGEST_CLAIM`（未认领提示），默认 `off`，独立于主开关 |
| 灰度顺序 | 开发环境 → 生产单账号（owner 15 `benking` 的真机数据，`services/myfund/docs/skillpay-integration.md:303`）→ 全量 |
| 回滚 | 置 `off` 并重启即可；因 M1 无 schema 变更、无数据写入、无迁移，回滚无残留、无脏数据 |
| 回滚验证 | 关开关后列表恢复为纯站内任务；无 5xx；渠道侧 `ext_watch` 数据行未变（`hit_count`/`last_checked_at` 的推进只由渠道引擎负责，不受本设计影响） |

---

## 11 性能

**数据量级**：每 install ≤ 10 条渠道任务（`ext_watch_store.py:346-351`）；每个 owner 的 install 数量无硬上限（`ext_install_claim` 每 install 一行，`ext_claim_code` 未限制安装数），实际为个位数；全表 `ext_watch` 预期为数十至数百行。结论：投影查询是轻量操作，M1 无需分页与缓存。

**查询形态（避免跨类型 JOIN）**：

- `ext_install_claim.install_id` 是 `VARBINARY(160)`（`schema_mysql.py:1100`），`ext_watch.install_id` 是 `VARCHAR(40)`（`schema_mysql.py:1022`）。两列直接 JOIN 会触发隐式类型转换，可能使 `ext_watch` 侧的索引失效，且比较语义与渠道侧既有的大小写敏感/不敏感行为不一致（仓库里已因 `ext_install` 的历史大小写不敏感匹配而专门做过处理：`app/channel_claim.py:63-65`、`ext_watch_store.py:328-335`）。
- 推荐两步查询：
  1. `SELECT install_id FROM ext_install_claim WHERE owner_user_id = ?`（走 `idx_install_claim_owner`）；
  2. 用上一步得到的 1..N 个 install_id 做 `WHERE install_id IN (...) AND status <> 'deleted'`（字符串绑定，避免跨类型比较）。
- 再按需一次批量取 `ext_install`（`display_name`/`status`/`quota_watch`）与计数，避免 N+1。

**索引评估（对任务书假设的修正）**：目前**不需要新增索引**。

| 需要的访问路径 | 现有索引 | 是否够用 |
|---|---|---|
| owner → install 列表 | `KEY idx_install_claim_owner (owner_user_id)`（`schema_mysql.py:1104`） | 够 |
| install → watch 列表 | `UNIQUE KEY uk_install_client (install_id, client_ref)`（`schema_mysql.py:1040`）可作 `install_id` 最左前缀 | 够 |
| status 过滤 | `KEY idx_status (status)`（`schema_mysql.py:1041`） | 够（数据量小，用不上也无妨） |
| install 详情 | `ext_install` 主键 `install_id`（`schema_mysql.py:1018`） | 够 |

可选优化（数据量增长后再评估）：`owner_user_id` 与 `status` 的复合索引、或读缓存。

---

## 12 分期计划

| 期 | 范围 | 验收标准 |
|---|---|---|
| **M1 SkillHubs 菜单：首页引导 + 来自 Agent 的任务（只读）**（本期设计） | 左侧新菜单与页面壳、首页三段式引导与「进入 Skill 商店」按钮、Tab 2 渠道任务只读列表与详情、来源标记、配额与频控说明、开关默认 off | ① owner 15（`benking`）打开左侧「SkillHubs」→ Tab 2，能看到 `w_71bd916b9a66439cb52a4afe`（03330 港股、价格低于 20、60s，来源见 `services/myfund/docs/skillpay-integration.md:303`）；② 该条目只读，编辑/执行/删除/调度全部不可用；③ 未认领 install 的任务不出现；④ 首页 Tab 不发起任何数据请求，关开关后 Tab 2 为空、首页引导仍可见；⑤ 详情响应体不含 webhook/secret/install_id 原值（用响应字段白名单单测断言）；⑥ 站内「自动化」页内容与行为完全不变 |
| **M2 站内有限操作（暂停/恢复）** | 站内对渠道项下发 status 变更，回写 `ext_watch`；补服务端显式只读拒绝码与审计 | ① 站内暂停后，渠道引擎不再检查（`due_watches` 只取 `status='enabled'`，`ext_watch_store.py:510`）；② 恢复后继续按 `interval_sec` 检查；③ 变更写结构化审计（含 owner、install 掩码、watch_id、前后状态）；④ 全部写操作经 owner 校验，越权返回 404；⑤ 站内写不得绕过渠道侧的连接校验副作用（`update_watch` 会调用 `require_connection`，`ext_watch_store.py:454-460`，需确认暂停/恢复是否也要渠道连通——见 14 章） |
| **M3 迁移接管** | `ext_watch` → `automation_task`（可含兼容层）、配额与通知统一、双跑与回滚窗口 | ① 渠道客户端零改动仍可用（`/ext/v1/watch*` 语义保持，`skills/myfund-watch/SKILL.md` 命令不变）；② 迁移后站内可见且**可操作**；③ 条件语义翻译无损或有明确降级规则；④ 双跑期无重复通知；⑤ 迁移回滚脚本可用 |

明确：**M1 是 M3 的前置形态**——第 5 章映射表与第 4 章归属规则在 M3 中直接复用为翻译规则与迁移归属判据。

---

## 13 测试清单

后端（pytest；现有同族用例 `tests/test_channel_claim.py`、`tests/test_channel_identity.py`、`tests/test_ext_watch.py`，建议新增 `tests/test_channel_task_visibility.py`）：

1. 归属解析：为 owner 建 claim + watch → 列表含该 watch 且 `source='channel'`。
2. 未认领不展示：有 install + watch 但无 claim → 列表不含。
3. 多 install 合并：同 owner 两个 install 各有 watch → 两条都返回且 `install` 掩码可区分。
4. install 停用：`ext_install.status='disabled'` → 不展示。
5. 越权：owner A 不见 owner B 的 watch；传 B 的 watch_id 到详情 → 404。
6. owner 被禁用：`user.enabled=0` 时列表为空、详情 403 `OWNER_UNAVAILABLE`。
7. 只读拒绝：写接口对 `ext:...` id 返回 422（现状）或 409 `CHANNEL_ITEM_READONLY`（M2 后），且不产生任何数据库写入（断言 watch 行未变）。
8. 映射正确：`condition_text`/`interval_sec`/`notify_json.type` → 对应输出；`status=enabled → enabled=true,status='active'`；`deleted` 被过滤。
9. 排序与时间格式：Tab 2 内按 `created_at DESC` 排序且 ISO 串解析正确；站内自动化页仍按 `id DESC` 不受影响。
10. 脱敏白名单：响应 JSON 序列化后断言不含 `webhook`/`secret`/`secret_hash`/`openid`/`install_id` 原值/`client_ref`。
11. 开关：`MYFUND_CHANNEL_TASK_VISIBILITY=off` → 返回不含渠道项且**未发起渠道表查询**（可用查询计数/打桩断言）。
12. 配额口径：`used` 排除 `deleted`，与 `create_watch` 校验口径一致（构造 9 条 + 1 条 deleted 的边界）。

前端（node:test，参照 `lib/automationUtils.test.js`、`lib/automationCreateWizard.test.js`）：

13. 徽标渲染：`source==='channel'` 的项渲染来源徽标。
14. 只读按钮：渠道项的编辑/执行/删除/调度不可用，且不触发对应 API（打桩断言零调用）。
15. 详情短路：渠道项不调用 `versions`/`feedback`/`signals`。
16. i18n：新增 `automations.channel*` 键在 zh 与 en 字典均存在（可写一个键覆盖测试，参照既有 i18n 测试模式）。
17. 空态：站内空 + 渠道非空时展示中性空态文案。

手工验收（生产或预发，只读操作）：

18. 用 `benking`（user.id=15）登录站内「自动化」，核对 `w_71bd916b9a66439cb52a4afe` 是否可见、标记是否正确、详情字段是否与渠道 `list` 输出一致（03330 / HK / 价格低于 20 / 60 秒）。
19. 用另一个站内账号登录，确认看不到该条。
20. 关开关验证列表回退，且 `ext_watch` 行未被修改。

---

## 14 待确认问题

### 14.1 需要产品/用户拍板

1. Tab 名与来源标记措辞：Tab 名用「来自 Agent 的任务」（当前草案）还是「渠道自动化」；Tab 内的来源标记用「渠道」「盯盘宝」还是「来自 Agent」，以及英文对应词。
2. 是否允许站内在 M2 暂停/恢复渠道任务？若允许，暂停时是否需要通知渠道侧用户（避免用户以为还在盯盘）。
3. 未认领设备提示：是否在SkillHubs 页展示"有 N 台设备未绑定"，以及引导位置（设置页配对码区块 vs 弹窗）。
4. 配额文案口径：「渠道任务不计入站内配额」是否连同渠道 10 条用量一起展示。
5. 渠道项展示名生成规则：`symbol + condition_text` / 仅 `condition_text` / 允许渠道侧下发名称。
6. owner 账号被禁用时：列表静默隐藏，还是返回错误提示。
7. 详情是否展示渠道触发记录（`ext_watch_event` 最近命中/异常），若展示需要单列脱敏设计。
8. 是否需要把渠道项并入"执行记录"tab（涉及新查询与新的记录语义）。
9. 是否要求审计落库（需要新表，M1 暂定只走日志）。
**已确认（2026-09-24 本轮拍板）：**

- **商店地址**：`https://skillpay.alipay.com/public/myfund`；第 ① 步不跳转，商店入口只由底部按钮承担。
- **命名**：用户可见的名称统一为 **SkillHubs**（菜单名、页面标题、标签组名）；代码侧的路由 `/skillpubs` 与 i18n 命名空间 `nav.skillpubs` / `skillpubs.*` 保持不变，不用 skills 前缀是为了与既有 `/admin/skills` 及将来「用户自己的技能」区分开。
- **菜单徽标**：SkillHubs 菜单项名称右上角带一个红色小号「new」徽标（装饰性，`aria-hidden`，不占行高、不影响折叠态与移动端布局）。
- **视觉**：需要轻量视觉设计，不做夸张插画，复用现有 design token 与线性图标。
- **首页不做状态展示**：不显示已绑定设备数、已订阅技能等任何状态信息。
- **Tab 2 空态**：以「用户从未在其他 Agent 使用过」为主场景设计（见 3.2 的三支空态）。

**仍待确认：**

1. 菜单图标：从现有 `Sidebar.jsx` 图标集里选一个线性图标（插件/魔方类）即可，是否指定。
2. Tab 状态是否进 URL（`/skillpubs?tab=tasks`）。
3. 未登录状态下点商店按钮是否改变文案或先引导登录。
4. 轻量视觉的交付形态：`SkillPubsIntro` 组件内联 SVG + CSS，还是先出静态图再实现。

### 14.2 我标注"待确认"的技术条目（代码/数据未能完全确认）

1. 生产 `ext_watch`、`ext_install_claim` 实表结构与 `schema_mysql.py` 是否完全一致（DDL 为 `CREATE TABLE IF NOT EXISTS`，历史迁移可能造成差异；例如 `ext_watch.status` 在本仓 DDL 中无 CHECK 约束，取值域靠应用层维护）。本次遵守边界未连生产库核对。
2. 生产 `ext_watch.created_at` 是否全部为带 `+08:00` 的 ISO 串（早期版本写入的行可能格式不同），影响排序归一化的健壮性。
3. 生产现有数据量级（未查库，仅按配额推算）。
4. `/api/automations` 是否存在仓库外的消费方（仓内 `automationsApi.list` 仅 `pages/Automations.jsx:82` 一处，但未做全量前端代码穷尽检索）。
5. 网关/反向代理层是否对 `/api/automations` 做了响应缓存或字段白名单（若有，新增字段需同步放行）。
6. 站内是否已有"渠道任务"相关的运营统计（如 `automation_admin` 的 source 维度报表）需要同步口径，未逐一核对。
7. `ext_channel_identity` 的 `UNIQUE KEY uk_channel_identity_user (user_id)`（`schema_mysql.py:1090`）意味着一个渠道用户只能映射一个 install —— 该约束是否影响"一个站内 owner 对应多个渠道用户"的展示需求，需确认（当前归属走 claim，不受此约束影响）。
8. **已核实：owner 账号被禁用时，共享 JWT 依赖会在进入渠道读路径之前直接返回 403**（`app/auth.py` 的 `get_current_user` → `_user_from_token`，`detail="账号已禁用"`）。因此 14.1 中「列表静默隐藏 vs 报错提示」这一待确认项在现有实现下实际表现为 403；渠道读路径内仍保留 owner 二次校验，用于防御认证后账号状态变化等情况。

---

## 附录 关键事实来源

| 事实 | 来源 |
|---|---|
| 站内任务表与 `source` 列 | `app/schema_mysql.py:425-461`（`source` 在 `:449`） |
| 站内列表接口 | `app/automation.py:1356`·`list_automations` |
| 站内详情与 404 语义 | `app/automation.py:2277`、`app/automation.py:1114`·`_get_task_or_404` |
| `source` 出站与既有取值 | `app/automation.py:919-922`、`:1256`、`:772`、`app/chat_auto_command.py:113` |
| 渠道表 DDL | `app/schema_mysql.py:998-1056` |
| 认领表与索引 | `app/schema_mysql.py:1099-1127`（`idx_install_claim_owner` 在 `:1104`） |
| 渠道身份映射 | `app/schema_mysql.py:1082-1091`、`app/channel_identity.py:36-94` |
| 认领流程与 owner 校验 | `app/channel_claim.py:26`、`:82-90`、`:139` |
| 渠道配额与通知频控 | `app/ext_watch_store.py:346-351`、`:542-548` |
| 渠道时间格式 | `app/ext_watch_store.py:121`·`now_text` |
| 渠道引擎 tick 与命名锁 | `app/ext_watch_engine.py:22`、`:96`、`:105-110` |
| 前端列表与工具函数 | `apps/myfund-web/src/pages/Automations.jsx:78-95`、`:322-430`；`src/lib/automationUtils.js:61/182/259/266/532/553` |
| 前端详情弹窗与 source 分支先例 | `src/components/AutomationDetailModal.jsx:39-44`、`:88-125`、`:461-505` |
| i18n 结构与既有键 | `src/lib/i18n.js:8`、`:2527`、`:820-937`、`:1168-1187` |
| 真机认领数据 | `services/myfund/docs/skillpay-integration.md:303` |
| 渠道命令名 | `skills/myfund-watch/SKILL.md:41`、`:60` |
