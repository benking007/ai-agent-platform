# myfund 知识沉淀系统（知识图谱）— 详细设计

日期：2026-09-08
状态：已确认决策，待 codex 实施
前置调研：`PROJECTS/myfund-knowledge-graph.md`（可行性分析）

## 0. 已确认决策（用户拍板）

1. **触发方式**：产物落盘即增量触发抽取（run 完成写入 artifacts 后异步入库）
2. **图谱范围**：仅当前登录用户自己的文档，不跨用户（所有表按 user_id 隔离）
3. **落地位置**：myfund-web 左侧菜单新增「知识图谱」页签
4. **排期**：独立排期（不并入 2026-09-05 统一验收流程）
5. **配色**：不用黑色/固定深蓝底，跟随 myfund-web tokens.css 主题色（:root 浅色 + html[data-theme='dark'] 深色两套），可随用户主题切换
6. **截图仅作交互参考**（缩放/平移/悬停/点击深钻），**不得照搬截图内文字**（「资金流动全景」的节点文案与关系是宏观资金流语义，与个人知识图谱无关）

## 1. 目标与非目标

### 目标
- 把用户自动化任务产出的 markdown（535 份实测，artifacts + analyses 目录）沉淀为个人知识库
- 抽取实体（股票/基金/自选/行业/日期等）与关系，以**力导向知识图谱**呈现
- 交互：滚轮缩放、拖拽平移、悬停看明细、点击节点查看详情与来源文档
- 点击文档节点/实体可回跳产物阅读

### 非目标（本期不做）
- 不做跨用户共享图谱
- 不做 LLM 语义级关系抽取（如"评级上调/催化/对比"），本期用规则+词典+共现；LLM 增强留扩展点（后文 §8）
- 不做报告间跨文档引用检测（发现存在但本期不做，避免范围膨胀）
- 不做图谱快照导出

## 2. 架构总览

```
[myfund 后端 :8010]
  automation_runner.py / scripts_runner.py（run 收尾落产物）
        │  write_artifact() 落盘后调用
        ▼
  app/knowledge.py  ← 增量触发入口 ingest_markdown_doc(user_id, path, ...)
        │  正则收割实体候选 → security_catalog/watchlist/task.symbols 校验回填
        │  共现建边 → 写 knowledge_* 表
        ▼
  app/knowledge_routes.py  ← GET /api/knowledge/graph?user_id= 等（按用户隔离）
        │
        ▼
[myfund-web :5173/dev, dist 静态]
  pages/KnowledgeGraph.jsx（新页签 /knowledge-graph）
        │  api/client.js 拉 nodes/links
        ▼
  components/KnowledgeGraph.jsx（ECharts graph，力导向）
        配色全部取自 tokens.css CSS 变量（getComputedStyle 读取 → 随主题切换）
```

## 3. 数据模型（新增 3 张表，MySQL schema_mysql.py 注册 + db.py 建表/迁移）

现有表可复用：`automation_task.symbols`(JSON)、`automation_run.output_path/output_name/status`、`watchlist_item/group`、`security_catalog`(code/name/type/market/kw，15952 条)。

### 3.1 knowledge_doc — 已入库文档

```sql
CREATE TABLE IF NOT EXISTS knowledge_doc (
    id          BIGINT NOT NULL AUTO_INCREMENT,
    user_id     BIGINT NOT NULL,
    rel_path    VARCHAR(1024) NOT NULL,      -- 相对 ARTIFACTS_ROOT 的路径，如 "15/artifacts/xxx.md"
    kind        VARCHAR(16) NOT NULL DEFAULT 'automation',  -- automation | analysis
    title       TEXT NULL,
    task_id     BIGINT NULL,                 -- 对应 automation_task.id（可空：手动产物）
    run_id      BIGINT NULL,                 -- 对应 automation_run.id
    doc_date    VARCHAR(16) NULL,            -- 报告基准日期 YYYY-MM-DD（从标题/文件名解析）
    sha256      CHAR(64) NOT NULL,           -- 内容指纹，幂等去重
    status      VARCHAR(16) NOT NULL DEFAULT 'pending',  -- pending | done | failed
    error       TEXT NULL,
    entity_count INT NOT NULL DEFAULT 0,
    created_at  VARCHAR(32) NOT NULL DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s')),
    updated_at  VARCHAR(32) NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_knowledge_doc_user_path (user_id, rel_path),
    KEY idx_knowledge_doc_user_task (user_id, task_id),
    KEY idx_knowledge_doc_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

说明：rel_path 唯一键按 user 隔离；task/run 关联用于"点文档看来源任务"。sha256 用于 run 重复执行同一产物内容不变时跳过重抽。

### 3.2 knowledge_entity — 实体（图谱节点）

```sql
CREATE TABLE IF NOT EXISTS knowledge_entity (
    id          BIGINT NOT NULL AUTO_INCREMENT,
    user_id     BIGINT NOT NULL,
    entity_type VARCHAR(16) NOT NULL,        -- stock | hk | us | fund | industry | concept | date | keyword
    code        VARCHAR(64) NULL,            -- 证券代码归一形式，如 600570.SH / 00700.HK / AAPL / 510300
    name        VARCHAR(256) NOT NULL,       -- 展示名（中文名或代码）
    meta        TEXT NULL,                   -- JSON：{market, exchange, matched_watchlist_ids:[], source_codes:[原样出现形式]}
    doc_count   INT NOT NULL DEFAULT 0,      -- 出现文档数（含自身）
    mention_total INT NOT NULL DEFAULT 0,    -- 累计提及次数
    first_seen  VARCHAR(32) NULL,
    last_seen   VARCHAR(32) NULL,
    created_at  VARCHAR(32) NOT NULL DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s')),
    updated_at  VARCHAR(32) NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_knowledge_entity_user_type_key (user_id, entity_type, code, name),
    KEY idx_knowledge_entity_user_type (user_id, entity_type),
    KEY idx_knowledge_entity_user_doc_count (user_id, doc_count)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

实体键规则（同 user 下唯一）：
- 证券类：`(entity_type, code)` 唯一，name 取中文名（security_catalog/watchlist 回填），code 为空则用 name（无码公司名，entity_type=stock 但 code NULL 允许）
- 行业/概念类：entity_type=industry/concept，name=词，code=NULL
- 日期类：entity_type=date，code=NULL，name=YYYY-MM-DD（若启用时间线）
- 全部证券实体尽量归一：600570 → `600570.SH`（security_catalog 的 code 已带后缀），港股 5 位 → `00700.HK`，美股大写 ticker 原样，基金 6 位 → `510300` + type=fund（fund 代码不带后缀，Tushare 规则 .OF 仅后端用；图谱展示用裸码）

### 3.3 knowledge_edge — 关系（图谱边）

```sql
CREATE TABLE IF NOT EXISTS knowledge_edge (
    id          BIGINT NOT NULL AUTO_INCREMENT,
    user_id     BIGINT NOT NULL,
    source_id   BIGINT NOT NULL,             -- knowledge_entity.id 或 knowledge_doc.id
    target_id   BIGINT NOT NULL,
    source_kind VARCHAR(8) NOT NULL,         -- entity | doc
    target_kind VARCHAR(8) NOT NULL,
    rel_type    VARCHAR(24) NOT NULL,        -- mentions | co_occur | watchlist | task_symbol
    weight      INT NOT NULL DEFAULT 1,      -- 共现文档数/提及次数等
    doc_ids     TEXT NULL,                   -- JSON 数组：支撑该边的文档 id（供下钻）
    created_at  VARCHAR(32) NOT NULL DEFAULT (DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i:%s')),
    PRIMARY KEY (id),
    UNIQUE KEY uq_knowledge_edge_pair (user_id, source_kind, source_id, target_kind, target_id, rel_type),
    KEY idx_knowledge_edge_user_rel (user_id, rel_type),
    KEY idx_knowledge_edge_user_source (user_id, source_kind, source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

边类型设计：
| rel_type | 语义 | 方向 | 示例 |
|---|---|---|---|
| mentions | 文档→实体（文档提到实体，weight=提及次数） | doc → entity | 研报.md → 600570.SH |
| co_occur | 实体间共现（同一文档正文出现，weight=共现文档数） | entity ↔ entity | 湖南黄金 ↔ 山东黄金 |
| watchlist | 实体↔自选分组（该实体出现在用户某个自选组） | entity → group(存 entity_type=concept? 不，单独存 watchlist_group 语义) | 见下 |
| task_symbol | 文档→实体（task.symbols 声明，强锚） | doc → entity | run 报告 → 任务声明标的 |

**watchlist 关系实现**：不建 group 表。改为在实体 `meta.matched_watchlist_ids` 记录该实体命中的自选条目；图谱展示时前端对"在自选中"的实体加徽标/描边（meta.watchlisted=true）。因为 watchlist 只有 32 条且是用户主动关注，是"个人知识库"核心维度。用户筛选"只看自选相关"时：图谱查询过滤 source/target 为 watchlisted 实体的边。

（如需 group 级节点，后续 phase 再加；本期避免 group 与 item 双节点语义复杂化。）

## 4. 抽取管线（app/knowledge.py，规则优先）

### 4.1 触发入口
- **增量**：`write_artifact()`（app/artifacts.py）落盘成功后调用 `ingest_markdown_doc(user_id, rel_path, abs_path)`（**异步**：提交线程池/或简单 threading.Thread + 失败仅记日志不阻断产物写入——参考 automation_runner 已有线程模式，避免慢数据源卡请求）。
- **存量回填**：管理端点 POST /api/knowledge/reindex（扫描该用户 artifacts 目录全部 .md，幂等，sha256 相同跳过）。
- 入口函数签名：`def ingest_markdown_doc(user_id, rel_path, abs_path, task_id=None, run_id=None) -> dict`

### 4.2 抽取步骤（单文档）
1. **元数据**：kind（rel_path 含 /analyses/ 则 analysis）、title（文件名或首个 # 标题）、doc_date（文件名 YYYY-MM-DD 或标题括号日期正则 `(\d{4}-\d{2}-\d{2})` / `\d{4}年\d{1,2}月\d{1,2}日`）、task_id/run_id（调用方传入或由 rel_path 反查 automation_run.output_path/output_name 匹配）。
2. **sha256** 计算，查 knowledge_doc 已存在且 done → 直接返回（幂等）。
3. **实体收割（正则 + 词典）**，按优先级：
   - 全码 A 股/港/美：`\b(\d{6})\.(SH|SZ|BJ)\b` → stock；`\b(\d{5})\.(HK)\b` → hk；`\b([A-Z]{1,5})\b`(大写 ticker，须过 security_catalog type=us 或 watchlist) → us
   - 裸 6 位 `\b\d{6}\b`：查 security_catalog（type=stock/fund）与 watchlist_item —— 命中则按 catalog type 归类；**000001 歧义**：security_catalog 里 stock 与 fund 都可能有 → 用 watchlist_item.type 优先，其次上下文词（"基金/ETF/净值"→fund，"股价/涨停"→stock），仍歧义且 catalog 有 type=stock 默认 stock
   - 括号注记 `（([0-9A-Z.]+)）`：取括号内候选再走上述校验
   - 中文名回填：扫描 security_catalog.name 全表太慢（1.6 万行）——**只在 watchlist_item.name + security_catalog 小表（先 LIMIT 加载 kw 索引）**。实现：把 security_catalog 常驻进程内 dict（name→[code,type]，首查载入 + 30min TTL 刷新），正文中做「最长名匹配」（≤10 字），命中即 entity
   - 行业/概念：正则收集中文双引号/书名号内词或常见概念后缀词（"概念""产业链""板块"前词），或**从标题/章节名提取**（如"## 行业分析"）。保守起见：industry/concept 先只收 `X概念/X板块/产业链` 模式与标题中的行业词，避免误抽
4. **实体入库**（INSERT IGNORE 语义 + doc_count/mention_total 累加 UPDATE）。
5. **建边**：
   - mentions：doc→entity（该 doc 内每个实体一条，weight=提及次数）
   - co_occur：同一 doc 中出现的实体两两（**只统计、边入库用 upsert weight+1**；去重键带 rel_type）
   - task_symbol：若该 doc 关联 task 且 task.symbols 有值 → 把 task.symbols 中实体与该 doc 建边（强锚，weight=10 权重加成或独立 rel_type）
6. 更新 knowledge_doc（status=done, entity_count）。
7. 全程 try/except：失败置 status=failed + error（不阻断主流程），留重试端点。

### 4.3 图谱查询
`GET /api/knowledge/graph?user_id=X&limit=300`：
- nodes：该用户 knowledge_entity 按 doc_count/mention_total 倒序取前 N（≥1 doc 的实体；单文档提及 1 次的 keyword 可能淹没，limit 内按权重取）
- links：取两端都在 nodes 集合内的边（co_occur/watchlist/task_symbol），mentions 边转成"文档节点"会太多 → 图谱默认**不含 doc 节点**，doc 关系通过点击实体右侧面板展示；文档作为节点仅在用户勾选"显示文档"时加入（nodes 里 kind=doc 的少量，如 ≤50 最近）
- 返回体：`{nodes:[{id, entity_type, name, code, watchlisted, size}], links:[{source_id, target_id, rel_type, weight}]}`

## 5. 后端 API（app/knowledge_routes.py，全部需 JWT + user 隔离）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/knowledge/graph` | 图谱 nodes/links（仅本人）；query: `limit`(默认 300), `entity_type`(可选过滤), `watchlisted`(1 只看自选) |
| GET | `/api/knowledge/stats` | 本人知识库统计：doc 数/entity 数/edge 数/最近抽取时间 |
| GET | `/api/knowledge/entities/{id}` | 实体详情：基础信息 + 关联文档列表 + 关联实体（degree≥1） |
| GET | `/api/knowledge/docs` | 本人已入库文档列表（分页，含 status） |
| GET | `/api/knowledge/docs/{id}` | 文档详情 + 从中抽出的实体（mentions 边） |
| POST | `/api/knowledge/reindex` | 触发本人 artifacts 目录存量扫描回填（幂等；返回 {started, scanned, added} 或异步 job） |
| POST | `/api/knowledge/retry-failed` | 重试 status=failed 的文档 |

新增文件：`app/knowledge.py`（抽取核心，纯函数+DB）、`app/knowledge_routes.py`（路由）；main.py include_router；schema_mysql.py 注册 3 表（加进 MYSQL_TABLES + DDL 段）；artifacts.py write_artifact 末尾加异步触发（import 防循环：knowledge 不依赖 artifacts，artifacts 里 try import knowledge）。

## 6. 前端（myfund-web）

### 6.1 接入点
- `src/App.jsx`：`const KnowledgeGraph = lazy(...)`；路由 `/knowledge-graph`（RequireAuth）
- `src/components/Sidebar.jsx`：NAV_ITEMS business 区新增 `{ to: '/knowledge-graph', labelKey: 'nav.knowledgeGraph', icon: <IconGraph />, section: 'business' }`（新增图标组件，仿现有 IconPen 简单 SVG；**位置放在 /artifacts 之后**）
- `src/lib/i18n.js`：zh `'nav.knowledgeGraph': '知识图谱'`，en `'nav.knowledgeGraph': 'Knowledge graph'`；页面用到的文案（图谱/节点/边/文档数/实体数/共现/暂无数据/重新索引 等）走 useTranslation，zh/en 双语
- `src/api/client.js`：新增 `knowledgeApi = { graph, stats, entity, docs, doc, reindex }`，沿用现有 api() 封装与 token

### 6.2 页面结构 pages/KnowledgeGraph.jsx
- 顶部：标题 + stats（文档数/实体/关系）+ 操作（重新索引按钮 + 类型筛选 select：全部/股票/港股/美股/基金/行业概念/只看自选 + 文档开关）
- 中部：图谱容器（**占满剩余高度，区域可滚轮缩放**，手机端高度不低于 55vh）
- 右侧/底部侧栏：选中节点详情（实体：名称/代码/类型/出现在 N 份文档/在自选；来源文档列表每行可点 → 跳转产物阅读页或打开文档详情；关联实体 chips 可点击跳转高亮）。实现参照现有 AutomationDetailModal/Artifacts 的阅读跳转：产物阅读已有页面/组件可复用（AppShell 布局内），新页面点文档跳 `/artifacts` 携带 path 参数（复用 Artifacts 页已有 read 能力，核实其 URL 参数约定后接）
- 空态：无产物/未抽取 → 引导文案 + 「重新索引」按钮（参考现有 empty-state 样式类）

### 6.3 图谱组件 KnowledgeGraphCanvas.jsx（可并入页面）
- 引入 ECharts：myfund-web 目前无 echarts 依赖（SparkChart 是手写 SVG）。**方案：新增 npm 依赖 echarts ^5.6.0**（按需 import：`echarts/core` + GraphChart + TooltipComponent + CanvasRenderer + echarts.use）。package.json 需更新 + npm install（由实施者在本地执行，build 产物会随 dist 重建）
- 配置要点（option）：
  - `series: [{ type: 'graph', layout: 'force', roam: true, draggable: true, force: { repulsion, edgeLength }, data: nodes, links, categories（按 entity_type 分组） }]`
  - **配色（核心约束）**：禁止硬编码深蓝/黑色。用 JS 读取 tokens：`getComputedStyle(document.documentElement).getPropertyValue('--primary')` 等；类别色板从 tokens 派生：stock=`--up`，fund=`--gold`，hk/us=`--primary-lighter`，industry/concept=`--success`，date=`--text-sub`，keyword=`--text-muted`；节点文字=`--text-main`，边=`--border`，hover 高亮=`--primary`。主题切换（Sidebar 切换 light/dark 走 useTranslation().theme）后监听变化 → chart.setOption 重设色板
  - tooltip：节点显示 name/类型/文档数/提及数；边显示关系类型与支撑文档数
  - 点击节点 → 调 knowledgeApi.entity(id)（或本地 nodes 缓存）渲染右侧详情；再点空白取消
  - 悬停高亮邻接（graph 默认 emphasis 可用）；缩放/平移用 roam:true（ECharts 内置）
- 容器：init/dispose 生命周期 + ResizeObserver（或窗口 resize）自适应；页面卸载 dispose

### 6.4 样式
- `src/styles/knowledge-graph.css`：全部用 tokens.css 变量（背景 --content-bg、卡片 --card-bg、描边 --border、文字 --text-*）；不得引入黑色 #000 或固定深色背景
- 紧凑布局、移动端适配（复用现有 media query 习惯，聊天区/侧栏收起规则与其它页一致）

## 7. 实施清单与验收（交给 codex 的任务范围）

### 后端（本次实施核心）
1. schema_mysql.py：3 张表 DDL + MYSQL_TABLES 注册
2. app/knowledge.py：抽取核心（§4）
3. app/knowledge_routes.py：路由（§5）
4. main.py include_router
5. artifacts.py write_artifact 末尾异步触发 ingest（只对 .md；sqlite 兼容路径也要跑——db.py get_conn 已抽象，测试用 MYFUND_TEST_LOCAL_*）
6. 测试：tests/test_knowledge.py（fixture 用 tests/fixtures 下已有产物样本或新建 2-3 个迷你 md fixture：含 A 股全码/裸码/港股/美股 ticker/基金/中文名/概念词），覆盖抽取归类、歧义 000001、幂等（同内容两次 ingest 不重复）、权限（跨用户 404/空）
7. 存量回填脚本化端点 + 手工 curl 验证（本机 sqlite 或 test_local 库）

### 前端（同一 codex 任务内可并行完成）
8. package.json 加 echarts ^5.6.0（如 npm install 失败/受限则记录，由父代理补装）
9. 路由/菜单/i18n/api client（§6.1）
10. pages/KnowledgeGraph.jsx + 图谱 canvas（§6.2/6.3）+ css（§6.4）
11. 前端测试：src/lib 下若有可测纯函数（如 graphOption 构建、色板解析）加 .test.js；`npm test` 全绿

### 验收标准（用户既定：改完跑验证，codex 不重启服务不 commit/push）
- 后端：`./run_tests.sh` 全绿（含新增 test_knowledge）
- 前端：`npm test` 全绿；`npm run build` 成功；dist 重建完成
- 手工：POST /api/knowledge/reindex 触发（对真实测试用户 data/workspaces 目录）→ 图谱 API 返回非空 → 前端页签出现且渲染力导向图；切浅/深主题色板跟随
- 无回归：现有 run_tests 与 npm test 不新增失败

## 8. 扩展点（后续 Phase，不在本次实现）
- LLM 语义关系（评级/催化/对比/替代）：knowledge.py 预留 `extract_semantic_relations(doc_text) -> list` 空实现，后续接 executor/chat 通道
- 文档→文档引用检测、实体时间线（date 节点）、图谱快照导出、跨文档 diff
- watchlist group 级节点（若用户自选分组增多）
- 图谱节点上"自选分组"聚合视图（自选→标的→文档 三层）

## 9. 风险与对策
| 风险 | 对策 |
|---|---|
| 实体误抽（英文单词当 ticker、行业词泛化） | ticker 必须过 security_catalog/watchlist；概念词保守正则 |
| 000001 股票/基金歧义 | watchlist.type > 上下文词 > catalog 默认 stock |
| 共现边爆炸 | 只存实体两两共现（同 doc），图谱 limit 截断 + 默认过滤 keyword 单次提及 |
| 抽取性能 | 纯规则 + 进程内词典缓存；ingest 异步不卡 write_artifact |
| 主题切换后图色不跟 | 统一色板解析函数，theme change 重 setOption |
| myfund-web 无 echarts 依赖 | 新增 echarts ^5.6.0（同 economy_flow_src 已用 5.6.0）；若不装依赖则回退方案：自绘 canvas（不推荐，工作量 3 倍） |
| 产物历史 535 份回填耗时 | reindex 幂等分批；单文档抽取 <50ms（规则）估算 30s 内全量 |
| 生产 MySQL 建表 | schema 走 schema_mysql.py（db.py init_db 自动执行），生产凭据在 /etc/myfund-prod.env；测试勿打生产库 |

## 10. 参考代码位置
- 图谱交互参照：`apps/dashboard/static/findata/economy_flow_src/src/components/graph/`（option.ts/visual.ts/tooltip.ts 思路，**仅交互与 ECharts 用法，不复制数据与文案**）
- tokens 色板：`apps/myfund-web/src/styles/tokens.css`
- 产物写入：`services/invstbot/app/artifacts.py`（write_artifact）
- 任务/run 元数据：`services/invstbot/app/schema_mysql.py`（automation_task.symbols、automation_run.output_path）
- 词典：DB `security_catalog`、`watchlist_item`
- 产物目录：`services/invstbot/data/workspaces/{user_id}/artifacts/`
