# 中国经济资金流动全景图 — 人工维护数据清单

> 关联数据文件：`data/economy_flow/2025.json`（17 节点 / 41 资金流边 / 2 政策指令 / 5 主体报告）
> 自动化状态：**13 个字段自动打 key**（A 类 7 + B 类 6），**47 条 stats、全部叙事字段需人工维护**
> 更新日期：2026-08-25

---

## 〇、dashboard 人工维护页面（推荐入口）

**入口**：dashboard（0.0.0.0:8001）→ fin-data → 宏观 →「全景·人工维护」（深链 `#economy-flow-manual`）

**功能**（后端 `composite_routes/macro_economy_flow.py` + 前端 `static/findata/page_economy_flow_manual.js`）：
- 年份下拉（读 `availableYears`，多切片可切换）
- 17 主体卡片：stats 表格（自动化字段只读、人工字段可修正）+ 叙事字段（tagline/role 可保存）
- 录入新字段（节点内重名会 confirm「将覆盖已有指标」）
- 已覆盖行显示「恢复原值」（`op:revert` 回滚单条）
- 刷新/保存带 loading、成功/失败 toast；错误为中文提示

**覆盖层机制（铁律）**：
1. 修正/录入**不直接改切片**，写入 `data/economy_flow/manual_overrides_<year>.json`（含 source/updatedAt/kind 审计字段），读取时叠加——可回滚、可审计。
2. **自动化字段（stats 带 `key`）不可人工覆盖**：前端只读 + 后端 POST 双重拦截。
3. 写入原子（mkstemp+fsync+os.replace）+ `fcntl.flock` 文件锁，防并发连点丢更新。
4. 删除覆盖层文件即整体还原；`op:revert` 删除单条。
5. 覆盖后 stats 保留 `key`（`auto=true` 仍只读）；叙事覆盖走 `kind:tagline/role`，GET 的 `overridden` 标记生效。

**维护节奏提示**：人工修订优先走本页面（免手动改 JSON、防口径污染）；大版本定稿（年度 `--force` 刷切片）后如无覆盖需求可清空覆盖层。

## 一、已自动化字段（无需人工，cron 自动快照）

| key | 节点 | 字段 | 数据源 |
|-----|------|------|--------|
| gdp | state-council | 经济总量 GDP | tushare gdp |
| m2_balance | pboc | M2（广义货币） | tushare cn_m |
| sf_stock | pboc | 社融存量 | tushare cn_sf |
| fiscal_revenue | moF | 一般公共预算收入 | 财政部官网（crawl_mof_fiscal.py） |
| fiscal_expense | moF | 一般公共预算支出 | 财政部官网 |
| fiscal_tax | moF | 税收收入 | 财政部官网 |
| land_sale | local-gov | 土地出让收入 | 财政部官网 |
| fx_reserve | external | 外汇储备 | 外管局（crawl_annual_macro.py） |
| trade_surplus | external | 货物贸易顺差 | 海关总署 |
| insurance_premium | insurance | 原保险保费收入 | 金融监管总局 |
| insurance_balance | insurance | 资金运用余额 | 金融监管总局 |
| insurance_bond | insurance | 债券配置 | 金融监管总局 |
| insurance_equity | insurance | 股票+基金配置 | 金融监管总局 |

**半自动提醒**：A/B 类爬虫每年 2-3 月跑完后，需人工执行一次
`python3 scripts/build_economy_flow_year.py --force <year>` 把 B 类值刷入切片，
并核对金额口径（亿元/万亿、流量/存量）。

---

## 二、C 类估算字段（需人工，数据为估算口径）

以下字段官方无单一权威值，为项目作者估算口径，**每年需人工修订**：

| 节点 | 字段 | 当前值（2025） | 修订要点 |
|------|------|---------------|----------|
| state-council | 财政赤字率 | 4% 左右 | 按两会上报预算赤字率更新（2025 为 4%） |
| pboc | 加权平均存准率 | 约 6.2% | 按央行降准后加权估算 |
| pboc | 7 天逆回购利率 | 1.4% | 按央行公开市场操作利率更新 |
| banks | 净息差 | 约 1.4% | 按季度金融数据披露更新 |
| policy-banks | 国开行总资产 | 约 18 万亿 | 按年报更新（2024 末口径） |
| policy-banks | 农发行总资产 | 约 10 万亿 | 按年报更新 |
| capital-market | A 股总市值 | 超 100 万亿 | 年末中登数据 |
| capital-market | 银行理财/公募基金 | 33.3/约 38 万亿 | 按理财登记中心/中基协披露 |
| defense | 占 GDP 比重 | 约 1.3% | 国防支出/GDP 计算 |
| soe | 国企资产总额 | 约 380 万亿 | 国资委年报（2024 末口径） |
| soe | 固定资产投资占比 | 约 40%+ | 估算口径 |
| public-sector | 公务员 | 约 700~800 万 | 估算口径 |
| public-sector | 事业单位人数 | 约 3100~4300 万 | 估算口径 |
| public-sector | 人均工资福利 | 约 12 万/年 | 估算口径 |
| public-sector | 养老金替代率 | 80~90%（企业职工约 40%） | 估算口径 |
| private-firms | 民营经济就业占比 | 80% 以上 | 按统计公报口径 |
| social-security | 公积金缴存余额 | 约 10.9 万亿 | 住建部年报 |
| insurance | 存款配置 | 8.2%（约 3.2 万亿） | 官方未单列，留人工 |

---

## 三、D 类叙事字段（需人工撰写/修订）

数值之外的叙事资产，LLM 仅可辅助起草，最终须人工审校：

| 类别 | 数量 | 内容 | 修订要点 |
|------|------|------|----------|
| 节点 tagline | 17 | 一句话定位（如「国家的钱袋子」） | 每年随结构变化微调 |
| 节点 role | 17 | 职能描述 | 同上 |
| 节点 size | 17 | 布局尺寸 | 一般不动 |
| 资金流 label | 41 | 边名（如「个人所得税」） | 口径变化时改 |
| 资金流 note | 41 | 明细注释（含当年数字+说明） | **每年重点修订**：note 内数字需与当年切片一致 |
| 政策指令 directives | 2 | 财政/货币政策方向描述 | 随政策定调更新 |
| reports.intro | 1 | 报告总述 | 年度更新 |
| reports.subjects | 5 | 五大主体报告（intro/keyPoint/叙事） | 年度更新 |
| reports.residentPain | 1 | 居民痛感分析 | 年度更新 |
| reports.patientCapital | 1 | 耐心资本分析 | 年度更新 |

---

## 四、年度维护流程（时间线）

| 时间 | 动作 | 负责人 |
|------|------|--------|
| 每年 1 月 5 日 | cron `economy_flow_year_snapshot` 自动生成 `<year>.json` 骨架（A 类自动） | 自动 |
| 每年 2 月 1 日 | cron `mof_fiscal_yearly` + `annual_macro_yearly` 爬财政部/外储/顺差/保费 | 自动 |
| 每年 3 月 1 日 | cron `insurance_assets_yearly` 爬险资配置 | 自动 |
| 2-3 月（爬完后） | 人工跑 `--force` 刷 B 类进切片 + 核对口径 | **人工** |
| 2-3 月 | 人工修订 C 类估算字段（Section 二） | **人工** |
| 全年按需 | 修订 D 类叙事（Section 三）：note 数字对齐当年切片 | **人工** |
| 年度发布前 | 全量核对：stats 数值 ↔ note 引用 ↔ reports 叙事一致 | **人工** |

---

## 五、口径红线（不可违反）

1. **税收 17.64 万亿两种视角不可相加**：个税 1.62 万亿（居民→财政部）+ 企税/增值税 16.02 万亿（民企→财政部）是同一笔税收拆分。
2. **流量 vs 存量**：标注「年末存量」者为余额口径（M2/社融/外储/存款等），不得与年度流量混算。
3. **估算法字段须保留「估算/约」标注**，不伪装成官方精确值。
4. **切片一旦定稿默认不覆盖**：脚本无 `--force` 不重写历史年度；人工修订须显式 force。
5. **跨年引用注明口径年份**：如「2024 末」与「2025 末」不可混用。
