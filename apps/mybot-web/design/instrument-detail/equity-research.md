# 股票分类与详情页研究体系

调研日期：2026-11-02。以下是基于公开一手资料形成的产品设计建议，不是对某只股票的实际评级，也不等同于复制某个商业指数。

## 调研结论

风格不能只凭一个估值指标定义。MSCI 用价值与成长两个维度、多项基本面变量；FTSE Russell 也允许一家公司同时拥有成长和价值特征。[MSCI 风格说明](https://www.msci.com/indexes/group/value-and-growth-indexes)、[FTSE Russell 方法比较，2025-06](https://www.lseg.com/content/dam/ftse-russell/en_us/documents/research/your-index-matters-paper-russell-us.pdf)。

行业分类与投资风格应分开。GICS 用于识别公司业务与行业；“成长/价值”等研究视角不能代替行业。[MSCI GICS](https://www.msci.com/indexes/index-resources/gics)。

PE 要区分历史与预测口径；EPS 不为正时，不应展示负 PE 来暗示便宜。不同倍数必须关联盈利能力、增长与资本结构，而非只按绝对大小排序。[CFA Institute 估值倍数](https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/market-based-valuation-price-enterprise-value-multiples)。

PB 在银行有较强解释力，但需与 ROE、资本充足程度和资产质量结合；这不意味着所有“价值股”都应优先 PB。[Damodaran：银行估值，2023](https://pages.stern.nyu.edu/~adamodar/pdfiles/blog/BanksInvestments2023.pdf)。研发和其他无形投入会影响账面资产与利润的可比性，轻资产公司不宜机械套用 PB。[CFA Institute：无形资产](https://rpc.cfainstitute.org/sites/default/files/docs/surveys/intangibles-report_online.pdf)。

周期企业需要考虑跨周期正常化盈利；低 PE 可能只是周期高点利润的结果。[Damodaran：盈利正常化](https://pages.stern.nyu.edu/~adamodar/New_Home_Page/valquestions/normearn.htm)。早期企业需要把收入、利润率、资金需要与未来情景连起来，而不能仅凭一个销售倍数下结论。[Damodaran：年轻与成长公司估值，2009](https://pages.stern.nyu.edu/~adamodar/pdfiles/papers/younggrowth.pdf)。

权益 REIT 可补充 FFO 等指标，但不能替代财报；AFFO 没有统一定义，跨公司比较必须核对调节项。[Nareit FFO](https://www.reit.com/glossary/funds-operation-ffo)、[Nareit AFFO](https://www.reit.com/glossary/adjusted-funds-operations-affo)。

## 产品建议：四层识别，不做二选一

以下四层与八套模板是本产品的设计推导，不是上述机构的官方分类。

1. **市场与证券身份**：CN/HK/US、交易所、币种、股份类别/ADR 比例、财务币种。
2. **业务与行业**：银行、消费、软件、制造、资源、地产等；多业务公司需分部。
3. **生命周期与盈利状态**：未商业化、未盈利扩张、盈利成长、成熟现金流、周期波动、困境修复。
4. **研究视角**：成长、价值、质量、收益可重叠；带数据依据和更新时间。

不因“科技行业”自动判成长，不因“低 PB”自动判低估；没有足够数据时显示“待识别”，使用通用框架。正式自动识别需后端确定性数据、规则版本与历史验证，不在 Demo 中虚构置信度。

## 八套研究模板 / 详情页映射

| 模板 | 优先指标 | 核心研究问题 | 必须防范的误读 |
| --- | --- | --- | --- |
| 盈利成长 | 前瞻 PE（明确 NTM/FY1）、收入/EPS 增速、利润率、FCF | 增长可持续多久？利润和现金是否跟上？ | 预测修订、会计口径、股权激励；PEG 只作辅助，不设“低于 1 必然便宜” |
| 未盈利成长 | EV/Sales（有收入时）、毛利率、现金消耗/跑道、稀释 | 单位经济何时改善？下一次融资前能否验证商业化？ | PE 不适用；无收入时 Sales 倍数也不适用；现金跑道不机械外推 |
| 质量复利 | PE、FCF 收益率、ROIC、现金转换、再投资 | 护城河与高回报能否持续？增长需要多少资本？ | 高 ROE 可能受杠杆/回购影响；PB 不宜单独主导轻资产研究 |
| 银行与资产型金融 | PB/P-TBV、ROE/ROTE、资本充足率、资产质量 | 账面价值是否可靠？股东回报是否覆盖资本成本？ | 低 PB 不等于低估；不同金融子行业另设模板，不把保险硬套银行 |
| 分红现金流 | 股息率、派息/FCF 覆盖、债务、资本开支 | 分红可否持续？维持资产后的现金是否足够？ | 特别分红与常规分红分开；高股息可能含盈利下滑风险 |
| 周期与资源 | 正常化盈利、跨周期 EV/EBITDA、产能利用率、库存/商品价、成本 | 位于周期哪一段？盈利中枢与资本开支如何变化？ | 高点低 PE；EBITDA 不包含维持性资本开支，不能视作自由现金流 |
| 权益 REIT / 物业资产 | P/FFO、P/AFFO、NAV 折溢价、出租率、债务期限 | 租金与出租率能否覆盖分派、融资和维护支出？ | AFFO 定义差异；该模板不直接套用于抵押 REIT 或一般地产开发商 |
| 特殊情形 / 多元业务 | 分部估值 SOTP、净债务、资产处置、里程碑与情景 | 哪个事件改变价值？现金和偿债能否支持等到验证？ | 情景不确定性高；不显示伪精确目标价或无依据胜率 |

## 页面呈现

- 行情是共同底座；在图表后增加“研究视角”模块，将匹配的 4 个主指标置顶，再展开估值、经营验证与风险。
- 默认展示一套有依据的视角，可查看其他模板；“调整视角”不改写公司行业事实。Demo 用明确的“模板预览”标识。
- 展示指标选择理由、解释和适用边界；不提供黑箱总分或“低估/高估”自动标签。
- 每项预测绑定截至日期、目标财年/未来 12 个月、覆盖家数、来源、GAAP/调整后口径。预测不足显示“暂无足够预测数据”，回退可用的历史与经营指标。
- 历史分位使用同口径、可追溯的样本；同业比较限定合理可比组，避免跨行业、跨币种直接排名。
- PB 的分母非正时显示不适用；亏损 PE 显示不适用；缺失值显示“—”。单季度同比、CAGR、TTM、FY1、NTM 均明确区分。
- 研究视角独立于市场：A/H/美股都可能是成长、金融、周期或分红公司；市场只增加交易制度和披露口径模块。

## 后续给 Bot 的一致性

正式接入后，同一研究配置可作为只读标的上下文，返回身份、建议模板 ID/版本、适用指标、证据日期、缺失字段与风险。Bot 当前用户明确要求优先，其次遵守角色约定；推荐模板仅作默认建议。Skill 承载具体分析步骤和报告结构，不让行情标签扩展工具权限。本期只有设计稿，不改 Agent 的运行行为。
