# myfund 深度代码审查（第五轮，2026-09-22 硬化后）

> 视角：可直接对客的资产账户 + 投研自动化。本轮是 [第四轮（同日上午）](code-review-2026-09-22.md) 落地之后的跟进，不重复已闭合项的论证。
> 基线：`main@b33cf01`（PR #21：熔断、累计净值日收益、前复权 fail-closed、金银昨收、程序尾注、材料失败不发结论）。
> 范围：`services/myfund`、`apps/myfund-web` 对客数字 / 计费 / 通知，以及 `services/fin_data` 里被这些数字直接调用的口径。
> 方法：对照源码逐条核对。未在本文给出文件位置的猜测不进入分级。

---

## 1. 结论

**上一轮挡投产的「三类对客数字会算错、全站熔断停摆、推送主动删免责」已经合进 `main`。** 现在还不能按「直接对客的投顾 / 资管产品」投产，但挡门的东西换了：不再是每天盯着的净值、涨跌、均线会系统性算反，而是**钱和失败还会被说成成功**，以及硬化之后留下的几条口径缝。

| 维度 | 第四轮（硬化前） | 现在 |
|---|---|---|
| 账户与收益 | 不合格（分红日假亏、建仓日 UTC） | **列表日收益可用**；市值仍是单位净值（有意留下）；美股/黄金的「今日」仍按上海自然日，未声明 |
| 投研信号 | 不合格（不复权、金价相对今开） | **日线前复权、缺因子失败**；现价仍可能拿未复权实时价去比前复权均线 |
| 筛选与因子 | 窗口静默改短、分位单位不透明 | **不支持窗口保存期拒绝、分位 30→0.3**；回撤仍是带符号负数，界面写「回撤」 |
| 自动化稳定性 | 全站熔断不复位 | **按用户隔离、认 `completed`、盯盘/成稿分池、skipped 还冷却** |
| 合规呈现 | 摘要删免责、发明买点 | **工作流 notify / 盯盘直推有程序尾注**；无 notify 节点的旧路径仍可能说「任务已完成」且无尾注 |
| 计费与入账 | 当时未升到本轮 P0 | **仍是投产缺口**：余额不足当扣成功、扣点异常当任务成功、验签过但单号非法的支付回 200 |

一句话：它已经是一个**数字大体可信的内部投研工作台**。离对客还差「失败不许装成功」（钱、行情、通知）和把硬化留下的口径缝钉死。不要在这批之前加新指标或组合归因。

---

## 2. 第四轮已合进 main 的核对（不要推倒）

对照源码复检，不是抄合并说明。

| 原编号 | 结论 | 现在的代码事实 |
|---|---|---|
| P0-1 熔断 | **CLOSED** | `_SUCCESS_STATUSES` 含 `completed`；`_breaker_fails` / `_breaker_open_until` 按用户；冷却到期才清零；due / watch 分信号量。盯盘结果**不**回写熔断（due 失败仍会挡住该用户的 watch） |
| P0-2 基金盈亏 | **PARTIAL（有意）** | 过夜基金 `todayPnl` 走累计净值差；市值 / 累计盈亏仍 `份额 × unit_nav`。除息日列表日收益不再假亏，总资产不会因为分红「变大」 |
| P0-3 复权 | **CLOSED** | `tech_snapshot` 缺日线或复权因子不完整 → `ValueError`；`screen_executor._adjusted_values` 因子不全返回 `None`，不再静默不复权 |
| P0-4 金价涨跌 | **CLOSED** | `change` / `change_percent` 相对 `last_close`；相对今开留在 `change_from_open` |
| P0-5 免责 | **PARTIAL** | `notify` 节点和盯盘直推走 `append_notification_footer`；摘要提示词禁止发明买点、禁止删免责。无 notify 节点的 `_notify_run_result` **没有**尾注 |
| P1-1 材料失败 | **CLOSED** | `blocking_data_failures()` → `send_conclusion=False`，状态 `partial` |
| P1-2 claim | **CLOSED** | `skipped` 调 `release_signal_claim`；evaluate 异常 `restore_poll_claim` |
| P1-3 金银改写标的 | **CLOSED（后端）/ PARTIAL（前端）** | lowering 保存期 `ValueError`；画布 `displayDataValid` 不校验家族，要到保存才 422 |
| P1-4 `_as_frac` | **CLOSED** | 一律 `/100`；官方仓位不再用重仓股 ×1.15 外推。若上游哪天改存 0–1，`0.8` 会被当成 0.8% |
| P1-5 窗口 / 分位 | **CLOSED** | 显式不支持窗口（如 drawdown `3y`）保存期拒绝；`normalize_percentile_input`：`30 → 0.3` |
| P1-6 建仓日 | **CLOSED（A 股日历）** | `created_at` 无时区按 UTC 解析，再比 `Asia/Shanghai` 日历。美股 / 黄金交易日未声明 |

这些回归测试应当继续钉住。本轮新开的项不要改 `LINKED_RULE_PRECEDENCE`，不要加 `/flash` `/onepage`，不要加 `node_results` 表。

---

## 3. P1：钱或对客状态还会被说成成功

### P1-1 余额不足也当扣成功；同一 `ref_id` 以后补不回来

聊天入口余额 ≤ 0 直接 402：

```1863:1864:services/myfund/app/chat.py
    if get_balance(user["id"]) <= 0:
        raise HTTPException(status_code=402, detail="点数不足，请联系管理员或稍后再试")
```

自动化没有这道门。跑完之后 `consume_points` 把应扣点数截成当前余额，**包括截成 0**，仍然插入一条 `consume` 流水：

```231:246:services/myfund/app/points.py
        available = max(0, _balance_from_conn(conn, user_id))
        deduct = min(max(0, points), available)
        cur = conn.execute(
            "INSERT OR IGNORE INTO user_point_transaction "
            "(user_id, delta, type, model_key, tokens_input, tokens_output, points, ref_id) "
            "VALUES (?, ?, 'consume', ?, ?, ?, ?, ?)",
            (
                user_id,
                -deduct,
                ...
                deduct,
                ref,
            ),
        )
```

同一 `ref_id` 再次进入直接返回（幂等）。工作流用 `run_id` 当 `ref_id`。客户余额为 0 时：报告照出、状态 `completed`/`partial`、账本记一笔 0 点消耗；客户后来充值，**这笔 run 再也扣不了**。

工作流 notify 摘要另走一条不扣点的 `chat_completion`（`workflow_notifications.summarize_notification`）。QQ 监听器同样直接 `chat_completion`，绑定死 `notification_channel.id = 12` / `user_id = 15`。

**投产要求：** 付费 run 开始前余额不够就拒绝或进入 `payment_required`。`consume_points` 在 `points > available` 时不要插入「已扣」流水，应失败并允许按 `ref_id` 重放。通知摘要和 QQ 回复要么走已有计费封装，要么明确记为平台成本。

### P1-2 扣点异常被吞；任务已经是成功

产物落盘、状态写完之后才计费。异常只打日志：

```205:215:services/myfund/app/workflow_runner.py
        try:
            charge_automation_run(...)
        except Exception:
            logger.exception("workflow billing failed run_id=%s", run_id)
```

`charge_automation_run` 自己也吞掉所有异常，注释写明「计费不应把已经完成的自动化任务改写成失败」（`automation_runner.py` 约 1156–1169 行）。脚本轨道同样在 `success`/`partial` 之后调用，失败不影响通知。

客户拿到报告和推送，积分账本少一笔，调度器认为这次成功。没有待补扣队列，也没有按 `run_id` 的重放。

**投产要求：** 计费是终态的一部分。扣失败 → 状态带 `billing_failed`，入待补扣，按 `ref_id` 幂等重放。不要在「已经 completed」之后才第一次碰账本还允许静默失败。

### P1-3 验签通过但订单号非法的支付回调回「操作成功」

```279:281:services/myfund/app/payment.py
        if not _valid_order_ref(payload):
            status = "invalid_payload" if verified else "sign_failed"
            return PlainTextResponse(SUCCESS if verified else SIGN_FAILED)
```

文档把这写成契约（`docs/payment-callback.md`：已验签、无法安全标识的订单号 → HTTP 200 `操作成功`，不入账、不落 `payment_order`）。网关按成功不再重试。正常单号走不到这里；异常单号或编码损坏的单号会变成「客户已付款、账本没有、审计表也没有」。

金额仍走 PHP 兼容的 `php_intval`：`50.99` 截成 `50`。测试钉的是截断。

**投产要求：** 验签过但无法入账 → 5xx 或网关约定的失败文案，让对方重试；先落一笔 `invalid_payload` 审计行再响应。元/分的单位写死，拒绝模糊小数或改用 `Decimal` 按文档策略取整。

### P1-4 行情全挂时总资产显示 ¥0.00

首屏行情失败被吃成空对象，页面不报错：

```1119:1121:apps/myfund-web/src/pages/Positions.jsx
        const [list, quoteData] = await Promise.all([
          positionsApi.list(),
          positionsApi.quotes().catch(() => ({ items: {} })),
        ]);
```

`computeSummary` 在没有任何 `marketValue` 时 `hasQuoted` 仍为假，但 `fxMissing` 也是假，`totalCny` 算出来是 `0`，不是 `null`：

```231:235:apps/myfund-web/src/lib/positionsCalc.js
  const totalCny = fxMissing
    ? null
    : byCurrency.CNY
      + (hasCurrency.USD ? byCurrency.USD * (toNumber(fx?.USDCNY) || 0) : 0)
      + (hasCurrency.HKD ? byCurrency.HKD * (toNumber(fx?.HKDCNY) || 0) : 0);
```

总览只判断 `totalCny == null` 才画 `--`，于是持仓还在、行情没来，客户看见 **¥0.00**。汇率缺失已经会显示 `--`；行情缺失没有走同一条路。1 秒轮询失败继续静默保留上一轮，没有「行情中断」状态。

同一次上游失败还会把 `None` 写入 60 秒 TTL（`holdings.py` `_SGE_QUOTE_CACHE` / `_AUTD_QUOTE_CACHE`），金价接口抖动一次，持仓金价空一分钟。

**投产要求：** 有持仓但没有任何报价 → `totalCny = null`，横幅「行情不可用」。轮询连续失败要露出来。失败不要按成功报价缓存。

### P1-5 前复权均线仍可能和未复权现价比

`tech_snapshot` 日线已经 `qfq_daily`。实时 `last` 来自行情接口，**不乘复权因子**：

```347:374:services/myfund/templates/task_scripts/tech_snapshot.py
    last = number(quote.get("last", quote.get("price")))
    ...
    data = indicators(daily, last)
```

`price_vs_ma20`、布林位置、金叉死叉用的是「当天未复权现价 vs 前复权均线」。除权日均线被因子抬高或压低，现价还在除权后的尺度上，条件单会把缺口当成突破。`price_source=daily` 时现价取复权后收盘，口径一致；盘中走 realtime 时不一致。

ETF / LOF（`510*` / `159*` / `16*`）仍走股票 `daily` + 股票 `adj-factor`。同一仓库的 agent kline 已经把场内 ETF 送到 `/tushare/etf/daily`。

**投产要求：** 盘中现价按与日线相同的复权基准缩放，或盘中比较改用未复权日线，二选一，产出里写清。场内 ETF / LOF 走基金/ETF 日线与复权，不要混股票因子表。

### P1-6 没有 notify 节点的推送仍可能写「任务已完成」，且没有程序尾注

工作流若图里没有 notify 节点，收尾走 `_notify_run_result`。这条路径**不**调用 `append_notification_footer`。摘要失败时的落句是「任务已完成，详见产物」：

```2322:2327:services/myfund/app/automation_runner.py
    else:
        content = _read_output_content(...)
        body = (
            _summarize_for_push(...)
            or "任务已完成，详见产物"
        )
```

`workflow_notifications.FALLBACK_SUMMARY` 同一句。材料缺失时 `send_conclusion` 为假，这条被挡住；脚本轨道的 `success`+预警、以及「有 warning 但不是 blocking material」仍会推送，标题和正文可以同时像一次完整结论。

**投产要求：** 所有对外 IM 只从一处追加尾注。fallback 写成「未能形成完整结论，请看产物」，不要用「已完成」。`partial` / 预警不要走结论语气。

### P1-7 回撤是带符号负数，界面按「回撤 > 10%」理解

执行器：

```1591:1596:services/fin_data/services/screen_executor.py
        def drawdown(window):
            ratio = _ratio(window[-1], max(window))
            ...
            value = ratio - 1.0
            return value * 100.0 if predicate.unit == "percent" else value
```

自高点跌 15% 得到 **-15**。词表标签是「回撤」，操作符含 `gt` / `gte`（`screenable_fields.json`，`dataFactors.js`）。客户填「回撤大于 10」会去和 +10 比，条件几乎永不命中；填「回撤小于 10」会把深回撤（-20）当成命中。词表仍列出执行器不支持的 `3y` / `5y`（保存期已 422，但控件还能看见）。

**投产要求：** 对外输出正的「自高点回撤幅度」，或在控件上写死「填写负数，-15 表示回撤 15%」。词表窗口与执行器对齐，不要再展示 3y/5y。

---

## 4. P2：会误导，但有旁路或只在失败 / 边缘路径出现

- **夏普这个名字。** `sharpe_60d` = 60 个日收益的均值 / 样本标准差，无风险利率 0，**不年化**。目录 `local_fallback.note` 写了不年化；对客标签仍是「夏普」，解读在 ≥ 0.10 时写「风险调整收益较好」。日频 0.10 ≈ 年化 1.6。改名或改成年化，句子里写口径。
- **`nav_change` 在 as-of 早于全部净值点时改用序列最后一点**（`returns.py` 206–207 行）。持仓快照只取最近两点、不传 as-of，线上日涨跌多半走不到。按历史日调用会把更晚的净值当成当日。应返回空。
- **条件里的 `%` 只删字符。** `"20%"` → `20`。涨跌幅字段碰巧一致；0–1 的分位字段上，`"20%"` 会去和 20 比，或和已经归一的 0.2 比错。解析要读字段单位，与 `normalize_percentile_input` 对齐。
- **两套「250 日分位」。** `xau_percentile_250d`：实时价 vs 最近 250 个快照日（含周末），现价入窗。`gsr_percentile_250d`：黄金因子交易日、0–100。同名阈值不能互换。字段名或脚注必须分开。
- **QQ 助手写死渠道。** `CHANNEL_ID = 12`，`OWNER_ID = 15`。对不上就启动失败空转；对上了则群聊和私聊都用这个账号的模型额度，且不计费。
- **`pnl_rate` 是小数。** 前端乘 100。agent `field_guide` 没写。模型容易把 `0.2` 说成 0.2%。金额汇总仍用 `float`。
- **基金估算免责没有带到持仓页。** `_pack_fund_estimate` 只留 `est_nav` / `est_change_pct` / `est_time`，丢掉 `disclaimer` / `confidence`。
- **上金所昨收可从涨跌幅反推。** `realtime_sge_em.py` 在缺 `last_close` 时 `implied_from_pct`。持仓今日盈亏会吃到反推的昨收，上游百分比一脏，日收益就脏，界面看不出来。
- **盯盘模板缺字段填空串。** 数值比较本身缺字段会 fail-closed；文案里的 `{path}` 仍可能变成「监控命中」加空白。
- **画布不挡金银/股票混选。** `reconcileProductIndicators` 在改产品时会改写指标；`displayDataValid` 不调用 `indicatorFieldAllowed`，错误组合能画到点保存。
- **生成任务提示词的扣点 `ref_id` 带 `time.time_ns()`。** 重复提交会双扣。
- **词表 `drawdown` 仍展示 3y/5y。** 运行期已拒绝，属于控件漂移。

---

## 5. 硬化本身留下的、需要写进契约的缝

这些不是新需求，是 PR #21 修完之后必须说清楚、否则下一轮又会当回归缺口打回来的行为。

1. **基金市值继续用单位净值。** 除息日总资产按赎回可得现金变小，列表日收益按累计净值不假亏。如果产品以后要把「含分红的财富」画进总资产，那是新口径，不要 silently 改 `price`。
2. **盯盘不喂熔断，到期任务喂。** 一个用户的 due 超时会打开熔断并跳过其 watch；纯盯盘上游失败不会打开熔断。这是分池的后果，要写进调度说明。
3. **`metals_snapshot` 必需现货没有就失败；附加字段缺失只记 notes 仍 `emit(True)`。** 和 `tech_snapshot` 的 fail-closed 不是同一标准。盯盘用到的若是附加字段，条件应 fail-closed，不要用空当 0。
4. **`breaker_is_open()` 在冷却到期时清零计数。** 已有测试；不要改成「查询无副作用」除非先改测试。

---

## 6. 离「可对客的投研能力」还缺什么

上面是算错或装成功。下面是就算全算对，也还不是一套资产管理系统。按对客价值排序，**不要本轮当 P1 做**。

1. **会计账，而不是行情乘份额。** 没有现金、在途、费用、分红再投资、拆分、货基万份收益入账。费用只在 `account` 备注里。持仓 CRUD 不消费分红接口。LLM 不参与这些数字。
2. **「今日」按品种声明交易日。** 盯盘 `watch_hours` 已经会把美股凌晨算到前一个美东交易日、黄金按周一 06:00–周六 06:00。持仓今日收益仍一律 `Asia/Shanghai` 自然日。要对齐，或者在持仓页写「今日 = 北京自然日」。
3. **适当性在发送之前。** 创建向导默认 `enabled=true`；构建成功直接 `enabled=1`。程序尾注代替不了开启前的确认。
4. **组合层。** `fund_lookthrough.concentration()` 有 HHI / CR5，没有接到持仓页。不要把单票结论加成「你的账户怎么样」。
5. **双轨收口。** 旧任务包、工作流图、产品链降级仍同时可跑。`/flash/*`、`/onepage` 画布侧继续拒绝，不要放行。

---

## 7. 建议的下一批次

不要加指标种类，直到下面三件事有回归测试。

| 顺序 | 做什么 | 验收 |
|---|---|---|
| 1 | 付费 run 先看余额；`points > available` 不插「已扣」流水；扣点失败进入待补扣；支付验签过但无法入账不回成功 | 余额 0 的工作流不能 `completed`；非法单号回调有审计行且网关会重试；同一 `run_id` 在充值后能补扣 |
| 2 | 有持仓无行情 → `--` + 横幅，不是 ¥0；SGE/AUTD 失败不按成功缓存 | 行情接口 500 时总资产不是 0；金价失败恢复后下一秒能再拉 |
| 3 | 盘中现价与 qfq 均线同一尺度；回撤对外用正幅度或控件写死符号；所有 IM 走同一尾注，fallback 禁止「已完成」 | 除权日 `price_vs_ma20` 有钉死数字的测试；「回撤 > 10」能筛到自高点回撤 15% 的票；无 notify 节点的推送也带免责 |

做完这三件，第四轮加本轮的「数字对、失败闭嘴、钱对得上」才齐。组合归因、适当性问卷、退役旧任务包，仍是下一阶段，不是靠再加节点能补上的。
