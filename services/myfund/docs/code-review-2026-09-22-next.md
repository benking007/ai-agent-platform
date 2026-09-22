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
| 计费 | 主扣点：先看余额、不足不插流水、失败标 `partial`+待补扣 | 「待补扣」没有重放队列；`charge_llm_result` 吞余额不足；`/generate` 与 notify 节点摘要无门；`ref_id` 带 `time_ns`/`uuid4` 会双扣 |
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

账本层已经闭合：`consume_points` 在 `points > available` 时抛 `InsufficientPointsError` 且不插流水（`points.py` 第 207–248 行）。剩余风险全在调用方。

1. `charge_llm_result` 吞掉所有异常（含 `InsufficientPointsError`），注释写明「不影响主流程」（`automation_runner.py` 第 1158–1184 行）。`test_charge_exception_is_swallowed` 钉的就是这个行为。走这条路的有：遗留 IM 摘要 `_summarize_for_push`（`ref_id=sum:{run_id}`）、生成 prompt、build、chat job、prompt-draft。余额不够时客户仍拿到摘要/草稿，账本不扣。

2. 生成任务 prompt 的 `ref_id` 带 `time.time_ns()`（`automation_creator.py` 第 1417 行；`automation_runner.py` 第 2766 行）。prompt-draft 用 `prompt-draft-{uuid4}`（`automation_prompt_draft.py` 第 235 行）。每次调用都是新引用，连点 / 重试会双扣。

3. 这些付费 LLM **没有**开跑前余额门，也不走 `charge_llm_result`：
   - 工作流 notify 节点：`summarize_notification` 直接 `chat_completion`（`workflow_notifications.py` 第 98–110 行）
   - `POST /api/automations/generate`（`automation.py` 第 2085–2099 行）本身不先看余额
   - `POST /api/automations/{id}/fix-script` → `invoke_agent` 不带 `user_id`
   - QQ 监听器：`CHANNEL_ID=12` / `OWNER_ID=15` 写死，回复用 user 15 的模型、不计费（`qq_listener.py` 第 30–31、287–294 行）
   - 对话后记忆蒸馏（`memory.py` 第 257–265 行）

   遗留 IM 的 `_summarize_for_push` **会**调用 `charge_llm_result`，不要和 notify 节点那条未计费摘要混为一谈。

4. 主扣点失败只把 warning 写成「计费失败，待补扣」，**没有表、没有扫描、没有按 `ref_id` 重放**。客户充值后这笔 run 不会自动补上。

**投产要求：** 生成 / draft 的 `ref_id` 用客户端 `request_id`（或 task_id），禁止 `time_ns` / `uuid4`。`charge_llm_result` 遇到 `InsufficientPointsError` 要冒泡或留下可重放标记，不要当成功。notify 摘要、`/generate`、fix-script 要么走已有计费封装并先看余额，要么明确记为平台成本。`partial`+待补扣要有可扫的标记，充值后同一 `run_id` 能补扣一次。QQ 要么配置化，要么启动时对不上就拒绝，不要写死 12/15。

---

## 4. P2：会误导，但有旁路或只在边缘路径出现

- **夏普这个名字。** `sharpe_60d` = 60 个日收益均值 / 样本标准差，rf=0，**不年化**。目录 note 写了不年化；对客标签仍是「夏普」，`factor_insight` 在 ≥ 0.10 时写「风险调整收益较好」（`factor_insight.py` 第 87、621–626 行）。日频 0.10 ≈ 年化 1.6。改名或改成年化，句子里写口径。
- **`nav_change` 在 as-of 早于全部净值点时改用序列最后一点**（`returns.py` 第 206–207 行）。持仓快照只取最近两点、不传 as-of，线上日涨跌多半走不到。按历史日调用会把更晚的净值当成当日。应返回空。
- **基金估算免责没有带到持仓页。** `_pack_fund_estimate` 只留 `est_nav` / `est_change_pct` / `est_time`（`holdings.py` 第 428–437、671–673 行）。`Positions.jsx` 只画估算净值和盈亏；`FundWatchlist.jsx` 才带免责。同一套估算，自选看得到「仅供参考」，持仓看不到。
- **画布不挡金银/股票混选。** `workflowReadiness` 只问 `displayDataValid`（schema/ops），不问 `indicatorFieldAllowed`。`reconcileProductIndicators` 只在改节点/边时跑（`WorkflowDesigner.jsx`）。错误组合能点「就绪」画到保存。
- **持仓「今日」一律 `Asia/Shanghai` 自然日**（`positionsCalc.js` 第 34–83 行）。盯盘 `watch_hours` 已经按美东/黄金时段切日，持仓页没有声明。
- **词表 `drawdown` 仍展示 3y/5y。** 保存期 / 执行期已拒绝（`unsupportedWindows`、`screen_executor.py` 第 1001–1002 行），控件还能看见。
- **两套「250 日分位」。** `xau_percentile_250d`：250 个快照日、**含**现价、`<=` 占比 ×100。`gsr_percentile_250d`：黄金因子交易日滚动 250、**不含**现价、`<` 占比。同一阈值不能互换。
- **条件里的 `%` 不会剥字符。** `_float` / `normalize_screen_scalar` 直接 `float(value)`，`"15%"` 解析失败。分位另走 `>1 → /100`（`data_factor.py` 第 289–310 行），和涨跌幅字段混输入会对不齐。
- **盯盘文案缺字段填空串。** `watch_messages` 缺 path 记 warning 后替换成 `""`（第 76–99 行）。推送可以是「监控命中」加空白，没有「数据缺失」。
- **`metals_snapshot` 附加字段缺失只记 notes，必需现货没有才 `ValueError`。** 成功路径仍 `emit(True)`（第 237 行）。盯盘绑在附加字段上时，比较本身会「缺字段无法判断」，但快照算成功、冷却照走。
- **`pnl_rate` 是小数。** API `_myfunds_round(pnl_cny / cost_cny)`（`agent_tools.py` 第 2491 行）；持仓页 `×100`。`field_guide` 没写这个字段，模型容易把 `0.2` 说成 0.2%。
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
| 3 | 生成 / draft 用稳定 `request_id` 防双扣；`charge_llm_result` 不再吞 `InsufficientPointsError`；notify 摘要与 `/generate` 先看余额或明确记平台成本；`partial`+待补扣能在充值后补扣一次 | 同一 `request_id` 连点两次只扣一笔；辅助调用余额不足不再假装已扣；主扣点失败的 run 充值后能补上 |

做完这三件，再动夏普改名、估算免责上持仓页、画布金银混选、持仓「今日」声明——那些是同一轮可以顺手做的 P2，不是新的主路径。组合归因、适当性问卷、退役旧任务包，仍是下一阶段。
