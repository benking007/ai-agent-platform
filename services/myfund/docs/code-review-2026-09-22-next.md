# myfund 深度代码审查（第六轮，2026-09-22 晚）

> 视角：可直接对客的资产账户 + 投研自动化。本轮是 [第五轮跟进](https://github.com/benking007/ai-agent-platform/pull/22) §7 三件事合进 `main` 之后的对焦，不重复已闭合项的论证。
> 基线：`main@9169811`（PR #23：余额不足不插已扣流水、扣点失败标待补扣、非法单号 503、行情失败不显示 ¥0、盘中 qfq 同尺度、回撤正幅度、遗留 IM 尾注）。
> 范围：`services/myfund`、`apps/myfund-web` 对客数字 / 计费 / 通知，以及 `services/fin_data` 里被这些数字直接调用的口径。
> 方法：对照当前 `main` 源码逐条核对。未在本文给出文件位置的猜测不进入分级。
> 仍不放行：`/flash/*`、`/onepage`、自定义代码节点、`node_results` 表、未重做 golden 的 `LINKED_RULE_PRECEDENCE`。

---

## 1. 结论

**「钱和失败还会被说成成功」的主路径已经合进 `main`。** 付费 run 0 点开不了、余额不足不占 `ref_id`、主扣点失败不再 `completed`、非法支付单号不再 SUCCESS、无行情不再画 ¥0、盘中现价与前复权均线同尺度、回撤按正幅度、无 notify 节点也有程序尾注。

现在挡投产的东西换了：不再是「任务成功但没扣钱 / 总资产变 0」，而是 **还有几条对客数字会算错**，以及 **主账本之外的钱没有收口**。

| 维度 | PR #23 之后 | 还开着 |
|---|---|---|
| 账户与收益 | 无行情 → `--`；SGE/AUTD 失败只负缓存 5s | 金价昨收可从涨跌幅反推；基金估算免责没带到持仓页；美股/黄金「今日」仍按上海自然日且未声明 |
| 投研信号 | 盘中 `last` 按当日因子缩到 qfq；回撤正幅度 | 场内 ETF/LOF 的 `tech_snapshot` 仍走股票日线 + 股票复权因子 |
| 筛选与因子 | 「回撤 > 10」能筛到回撤 15% | 词表仍列出 3y/5y（保存期 422）；`sharpe_60d` 标签仍是「夏普」且不年化 |
| 计费 | 主扣点：先看余额、不足不插流水、失败标 `partial`+待补扣 | 「待补扣」没有重放队列；辅助 LLM / 生成 prompt / 通知摘要仍可能白嫖或双扣 |
| 合规呈现 | 所有 IM 程序尾注；fallback 不再写「已完成」 | 画布仍允许金银指标画在股票上，要到保存才 422 |

一句话：它已经是一个 **主路径失败会闭嘴、主账本对得上的内部投研工作台**。离对客还差「场内基金和黄金的数字不要算错」和「主扣点以外的钱也要落账」。不要在这批之前加新指标或组合归因。

---

## 2. 第五轮 §7 已合进 main 的核对（不要推倒）

| 原编号 | 结论 | 现在的代码事实 |
|---|---|---|
| §7-1 计费 / 支付 | **CLOSED（主路径）** | `require_paid_run_balance`；`points > available` 抛 `InsufficientPointsError` 且不写流水；工作流/脚本扣失败 → `partial` +「计费失败，待补扣」；非法单号落 `invalid:{sha256}` / HTTP 503；死锁整笔重放最多 4 次 |
| §7-2 行情失败 | **CLOSED** | `computeSummary` 无报价 → `totalCny=null`；`quotesUnavailable` 横幅；SGE/AUTD 失败 TTL=5s |
| §7-3 信号口径 | **CLOSED（声明范围内）** | `scale_last`：无当日因子保留现价，有当日因子按因子比缩放；`drawdown = 1-ratio` 正幅度；`_notify_run_result` 走 `append_notification_footer`；`FALLBACK_SUMMARY` 改为「未能形成完整结论，请查看产物。」 |

这些回归测试应当继续钉住。本轮新开的项不要改 `LINKED_RULE_PRECEDENCE`，不要加 `/flash` `/onepage`，不要加 `node_results` 表。

---

## 3. P1：对客数字还会算错，或主账本之外的钱没落账

### P1-1 场内 ETF / LOF 的技术快照仍走股票日线与股票复权因子

`tech_snapshot` 把 A 股一律映射到 `stock`：

```321:331:services/myfund/templates/task_scripts/tech_snapshot.py
    segment = {"A": "stock", "HK": "hk", "US": "us"}[market]
    ...
            f"/api/v1/tushare/{segment}/quote/daily",
            ...
            f"/api/v1/tushare/{segment}/quote/adj-factor",
```

同一仓库的 agent kline 已经把场内 ETF / 场内基金送到 `/tushare/etf/daily`：

```1031:1035:services/myfund/app/agent_tools.py
    elif identity.asset_kind == "etf" or (
        identity.asset_kind == "fund" and identity.listing_type == "on_exchange"
    ):
        source_path = "/api/v1/tushare/etf/daily"
```

`510300` / `159915` / `161725` 是持仓和盯盘里的高频标的。股票 `adj-factor` 表没有这些代码，或缺行、或错行。PR #23 把现价和均线缩到同一尺度，**前提是日线因子表是对的**；ETF 走错表时，`qfq_daily` 会 fail-closed（缺因子）或用错因子把均线拉歪。客户盯「沪深300ETF 站上 MA20」会得到股票口径或直接失败。

**投产要求：** `tech_snapshot` 对场内 ETF / LOF 走 `/tushare/etf/daily` + ETF 复权，与 `agent_tools` / `quotes.py` 同一路由。510300 钉死一条「用 ETF 因子、不用股票因子」的测试。

### P1-2 上金所昨收可从涨跌幅反推，持仓今日盈亏会吃到脏昨收

东财缺 `last_close` 时，fin-data 用现价和涨跌幅反推：

```340:349:services/fin_data/services/realtime_sge_em.py
    for row in items:
        if row.get("last_close") is not None:
            continue
        ...
        implied = _imply_last_close(float(current), pct)
        if implied is not None:
            _apply_last_close(row, implied, "implied_from_pct")
```

持仓黄金 `prev_close` 读 `settlement` / `last_close` / `prev_close`（`holdings.py` `_gold_quote_item`）。今日盈亏 = `quantity × (price - prev_close)`。上游百分比一脏，日收益就脏，界面看不出来来源是反推。PR #23 只缩短了失败负缓存，没有拒绝反推昨收。

**投产要求：** 持仓金价只接受 `source_value` / 明确结算价。`implied_from_pct` 的昨收不要进今日盈亏；没有昨收就 `todayPnl=null`，不要用反推数装成「今日赚了 2%」。

### P1-3 辅助 LLM 仍白嫖或双扣；「待补扣」只是一句 warning

主扣点已经 fail-closed。旁边三条还没有：

1. `charge_llm_result` 吞掉所有异常（含 `InsufficientPointsError`），注释写明「不影响主流程」：

```1158:1184:services/myfund/app/automation_runner.py
def charge_llm_result(...):
    """对成功产出 answer 的辅助 LLM 调用计费；异常只记日志，不影响主流程。"""
    ...
    except Exception:
        logger.exception(...)
        return None
```

2. 生成任务 prompt 的 `ref_id` 带 `time.time_ns()`。客户端重试或双击会双扣：

```1417:1417:services/myfund/app/automation_creator.py
    request_ref = f"gen:{request_key}:{time.time_ns()}"
```

```2766:2766:services/myfund/app/automation_runner.py
                ref_id=f"gen:{request_key}:{time.time_ns()}",
```

3. 工作流 notify 摘要走未计费的 `chat_completion`（`workflow_notifications.summarize_notification` 第 103–110 行）。QQ 监听器写死 `CHANNEL_ID = 12` / `OWNER_ID = 15`（`qq_listener.py` 第 30–31 行），群聊和私聊都用这个账号额度，且不计费。

4. 主扣点失败只把 warning 写成「计费失败，待补扣」，**没有表、没有扫描、没有按 `ref_id` 重放**。客户充值后这笔 run 不会自动补上。

**投产要求：** 生成 prompt 的 `ref_id` 用客户端 `request_id`（或 task_id），禁止 `time_ns`。辅助调用失败按「平台成本」显式入账或按同一 `ref_id` 可重放，不要静默成功。`partial`+待补扣要有可扫的标记（run warning 或独立队列），充值后同一 `run_id` 能补扣一次。QQ 要么配置化，要么启动时对不上就拒绝，不要写死 12/15。

---

## 4. P2：会误导，但有旁路或只在边缘路径出现

- **夏普这个名字。** `sharpe_60d` = 60 个日收益均值 / 样本标准差，rf=0，**不年化**。目录 note 写了不年化；对客标签仍是「夏普」，`factor_insight` 在 ≥ 0.10 时写「风险调整收益较好」（`factor_insight.py` 第 87、621–626 行）。日频 0.10 ≈ 年化 1.6。改名或改成年化，句子里写口径。
- **`nav_change` 在 as-of 早于全部净值点时改用序列最后一点**（`returns.py` 第 206–207 行）。持仓快照只取最近两点、不传 as-of，线上日涨跌多半走不到。按历史日调用会把更晚的净值当成当日。应返回空。
- **基金估算免责没有带到持仓页。** `_pack_fund_estimate` 只留 `est_nav` / `est_change_pct` / `est_time`，丢掉 `disclaimer` / `confidence`（`holdings.py` 第 428–437 行）。估算净值会进列表，客户看不见「仅供参考」。
- **画布不挡金银/股票混选。** `reconcileProductIndicators` 在改产品时会改写指标；`displayDataValid` 不调用 `indicatorFieldAllowed`（`workflowSimpleChain.js` 第 59–74 行）。错误组合能画到点保存才 422。
- **持仓「今日」一律 `Asia/Shanghai` 自然日**（`positionsCalc.js` 第 34–68 行）。盯盘 `watch_hours` 已经把美股凌晨算到前一个美东交易日、黄金按周一 06:00–周六 06:00。持仓今日收益没有声明。页脚写一句，或按品种对齐。
- **词表 `drawdown` 仍展示 3y/5y。** `unsupportedWindows` 已让保存期 422，控件还能看见。去掉选项，不要只靠保存报错。
- **两套「250 日分位」。** `xau_percentile_250d` 与 `gsr_percentile_250d` 窗口和单位不同，同名阈值不能互换。
- **条件里的 `%` 只删字符。** 涨跌幅碰巧一致；已经归一到 0–1 的分位字段会比错。
- **`metals_snapshot` 附加字段缺失只记 notes，必需现货没有才失败。** 盯盘若绑在附加字段上，缺字段应 fail-closed，不要用空当 0。
- **金额仍走 `php_intval`：`50.99` 截成 `50`。** 测试钉的是截断。改 `Decimal` 要同步支付文档和网关契约，不要偷偷改入账金额。

---

## 5. 硬化留下的、需要写进契约的缝

这些不是新需求。改之前先改文档和测试，否则下一轮又会当回归缺口打回来。

1. **基金市值继续用单位净值。** 除息日总资产按赎回可得现金变小，列表日收益按累计净值不假亏。不要 silently 改 `price`。
2. **盯盘不喂熔断，到期任务喂。** 一个用户的 due 超时会打开熔断并跳过其 watch。
3. **`breaker_is_open()` 在冷却到期时清零计数。** 已有测试；不要改成「查询无副作用」除非先改测试。
4. **主扣点失败标 `partial` 而不是独立 `billing_failed`。** 调度 / 通知契约继续用现有 status 枚举；补扣队列挂在 warning 或新列上，不要先扩 CHECK。

---

## 6. 离「可对客的投研能力」还缺什么

上面是算错或钱没落账。下面是就算全算对，也还不是一套资产管理系统。按对客价值排序，**不要本轮当 P1 做**。

1. **会计账，而不是行情乘份额。** 没有现金、在途、费用、分红再投资、拆分、货基万份收益入账。
2. **适当性在发送之前。** 创建向导默认 `enabled=true`；程序尾注代替不了开启前的确认。
3. **组合层。** `fund_lookthrough.concentration()` 没有接到持仓页。不要把单票结论加成「你的账户怎么样」。
4. **双轨收口。** 旧任务包、工作流图、产品链降级仍同时可跑。

---

## 7. 建议的下一批次

不要加指标种类，直到下面三件事有回归测试。

| 顺序 | 做什么 | 验收 |
|---|---|---|
| 1 | 场内 ETF/LOF 的 `tech_snapshot` 走 ETF 日线与复权，与 agent kline 同一路由 | `510300` 请求 `/tushare/etf/daily` + ETF 复权；股票 `adj-factor` 缺行时 ETF 不得被拖死或用错因子 |
| 2 | 持仓金价拒绝 `implied_from_pct` 昨收；没有结算价则今日盈亏为 `--` | 只有涨跌幅、没有昨收时，黄金 `todayPnl` 不是反推数 |
| 3 | 生成 prompt 用稳定 `request_id` 防双扣；辅助 LLM 失败可按 `ref_id` 重放；`partial`+待补扣能在充值后补扣一次 | 同一 `request_id` 连点两次只扣一笔；主扣点失败的 run 充值后能补上，不会变成第二次 `completed` 白嫖 |

做完这三件，再动夏普改名、估算免责上持仓页、画布金银混选、持仓「今日」声明——那些是同一轮可以顺手做的 P2，不是新的主路径。组合归因、适当性问卷、退役旧任务包，仍是下一阶段。
