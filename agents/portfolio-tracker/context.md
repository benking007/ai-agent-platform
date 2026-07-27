# Portfolio Tracker 当前状态

**最后更新**: 2026-06-09 17:30
**最后操作**: QDII top10 真实持仓接入（mx_data → holdings.yaml top10_static 退避链）
**跟踪周期**: 第 1 周（开始于 2026-06-09）
**总体仓位**: 待人工核对（核心 + AI 卫星 + 贵金属杠杆 + 现金）

## 当前持仓清单（详见 holdings.yaml）

### 核心
| 代码 | 名称 | 角色 | 备注 |
|------|------|------|------|
| 014156.OF | 国泰海通中证500指数增强 | A股β+α核心 | 经理 胡崇海 |
| 实物金/518880/积存金 | 黄金 | 大类配置 10-15% | 成本 ~$4350/oz |

### AI 卫星
| 代码 | 名称 | 论点 |
|------|------|------|
| 00700.HK | 腾讯控股 | AI 应用 (微信生态)，memo 41-43 |
| 02722.HK | 重庆机电 | AI 电力 (柴发) + 国资改革，memo 44-47 |
| 016665.OF | 天弘全球高端制造 QDII | AI 算力中游硬件，memo 55，经理 刘冬 |
| 021277.OF | 广发全球精选股票 QDII C | 全球 AI 科技龙头 + 智谱独家，memo 56，经理 李耀柱 |

### 贵金属杠杆
| 代码 | 名称 | 论点 |
|------|------|------|
| 001302.OF | 前海开源金银珠宝 | 贵金属 β=1.5-2x 杠杆代理，memo 53/54，经理 吴国清 |
| 000426.SZ | 兴业银锡 | 白银周期 + 全球资源争夺，memo 49/50，small position，H 股待定 |

### 观察池
| 代码 | 名称 | 备注 |
|------|------|------|
| 00285.HK | 比亚迪电子 | 已清仓，仍跟踪 AI 算力布局 |

## 论点档案索引

- memo 41-43：腾讯 AI 应用 + 微信生态
- memo 44-47：重庆机电 柴发 + 国资改革
- memo 49-50：兴业银锡 白银周期
- memo 53-54：001302 贵金属杠杆论点（净值减仓阶梯 2.55/2.69/2.85）
- memo 55：天弘全球高端制造 QDII 持仓主题匹配
- memo 56：广发全球精选 QDII 智谱独家

（memo 正文在老板自有 memo 库，本 agent 只缓存核心论点摘要到 theses.md）

## 关键触发位汇总

| 标的 | 类型 | 数值 | 动作 |
|------|------|------|------|
| 黄金 (USD/oz) | 加仓区 | < 4000 (cost -8%) | 加仓 |
| 黄金 (USD/oz) | 激进减仓 | < 3700 (cost -15%) | 大幅减仓 |
| 001302.OF | 减仓 1/3 | 净值 ≥ 2.55 | 修复一半止盈 |
| 001302.OF | 再减 1/3 | 净值 ≥ 2.69 | 回到起跌位 |
| 001302.OF | 清剩余 | 净值 ≥ 2.85 | 创新高了结 |
| 00700.HK | PE 下限 | PE-TTM < 12 | 重新评估论点 |
| 00700.HK | 收入 yoy | 季度 < 5% | 论点偏离 |
| 02722.HK | 毛利率下限 | < 14% | 论点偏离 |
| 016665.OF | 主题匹配度 | < 60% | 论点偏离 |

（详见 holdings.yaml 完整 trigger 字段）

## 上次分析要点

骨架首次初始化，尚无历史分析。

### 2026-06-09 QDII top10 接入

- Tushare `/api/v1/tushare/fund/portfolio` 对 016665 / 021277 全部 period 返回 count=0；fund-dossier 同样返回 no_portfolio（对工作基准 A 股基金 519066 验证接口本身 OK，QDII 覆盖缺失是 Tushare 数据集本身）。
- 妙想 mx_data 可以拿到 QDII top10（latest 报告期 2025-12-31），但今天 MX_APIKEY 配额已达每日 10 次上限（status=113，账户休眠），后续调用回退到 holdings.yaml 的 `top10_static` 字段（季度披露后手动更新）。
- common.py 新增：
  - `_fetch_qdii_top10_mx(code)`：调用 mx API，解析嵌套 envelope，按市场标签（us/a/hk/intl）分类
  - `_top10_contribution(holding, ...)`：路由——us → `us/quote/daily` (6/8 收盘)；a → `realtime/quotes` (6/9 实时)；hk/intl 跳过
  - `estimate_fund_nav_today` 的 QDII 路径：mx_data → top10_static → none
- holdings.yaml 新增 `qdii: true` 触发标记和 `top10_static`（2025-12-31 持仓快照）
- closing_brief.py：PROMPT_MAX_DOSSIER_CHARS 从 3500 → 6000，避免 021277 被截断；`estimate_today` 增加 top10_count/source/report_period 字段
- 验收：016665 估算 +2.19%（top10+QQQ 残余）vs 之前纯 QQQ +1.56%；021277 估算 +1.29%（AAPL/GOOG/MSFT 拖累）vs 之前 +1.56%；两只 top10_resolved=10/10。
- caveat：截图持仓与 mx 返回略有差异（mx Q4'25：博通 5.8% / 英伟达 5.21% vs 截图 Q1'26：英伟达 3.65% / 博通 3.07%），mx 是更新版本，但持仓占比 ≤ 40% 时残余仍由 QQQ 代理主导。

## 待办

- [ ] morning_brief.py 跑批联调（首跑验证拿数据 + claude 生成 + 邮件投递）
- [ ] evening_brief.py 编写（参考 morning_brief 复用 common.py）
- [ ] weekly_review.py 编写（论点 review + 三色 flag）
- [ ] 老板 review 后挂 cron（注意：cron 必须由人工挂 + dry-run 一遍）
- [ ] 各基金 top10 重仓股缓存（用于净值预估的加权计算，避免 MEMORY 中 2026-06-04 教训）
