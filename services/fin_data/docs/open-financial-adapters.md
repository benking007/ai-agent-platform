# 开放平台财务报表的身份和原始口径

`GET /api/open-data/v1/stock/financial-statements` 供独立网关的参考接口 033/034/035 使用，只读 `fundamental_financial_statement` 中可核验的原始合并累计报表。它不会调用供应商、不写库、不补采，也不会以归一化列替代不同含义的原始字段。

现存表的 `instrument_id` 有两种编码来源，必须同时识别：

- `crawl/crawl_financial_statement.py::_instrument_id(ts_code)` 将股票代码数字部分转为 `int(code)`，`_normalise_statement` 使用这个 legacy 编码；原有 `routes/tushare_fina_routes.py::_local_instrument_id` 同样读取它。
- `sync/canonical_sink.py` 将报表关联到治理主档的 `core_instruments.id`。这个 ID 通常不等于股票代码。

因此，不能把报表表的 `instrument_id` 无条件当作主档外键，也不能只查股票代码的整数。本接口在只读事务中解析目标治理 A 股主档，查询 `{core_instruments.id, int(code)}` 两个候选编码，并逐行解析 `items_json.ts_code` 确认实际证券。数字编码相撞而属于其他 A 股、港股或美股的原始记录先过滤，不影响本股总数、分页或质量结论。缺失或不可解析的原始身份不作为可靠证据；只有相同报告期/类型存在另一份独立核验的原始副本时才能忽略该无身份候选，否则整窗失败。已知canonical回补的schema_version=1/source=tushare/endpoint=a_income等包装只读取其中原始selected，仍逐行核验ts_code。

对本股记录，先核验报告类型、原始报告期、披露日和有限数值，再以 `(报告期, report_type)` 去重。两个编码下的共同非空已发布字段和披露日等值时可合并；原始采集未请求的非默认字段为未知，可由另一份独立核验原始副本补足，不能当零或矛盾。双方非空数值或披露日冲突返回 `503 product_window_incomplete`，包括当前页之外或稍后将被调整报表覆盖的冲突。数值比较先用 Decimal，避免大整数经浮点舍入后被误判相等。随后才按同报告期调整合并报表 4 优先原始合并报表 1，并计算真实总数、排序和分页。

筛选日期表示报告期末，不是历史公告时点。来源会覆盖修订版，本接口不是 PIT 回测数据；单季度、母公司单体以及由累计数相减的单季数未开放。金额保持原始人民币元，每股收益保持元/股，不把股本股数改名为股本金额。

本轮没有迁移历史编码或修改采集器。若未来统一编码，应先在独立迁移任务中逐行以原始证券代码核验，处理两个域的 ID 碰撞与报告版本冲突，不能执行简单的数值 ID 替换。

回归命令（在 `services/fin_data`）：

```bash
DB_TYPE=sqlite PYTHONPATH=. python -m pytest tests/test_open_financial_routes.py -q
```

隔离测试覆盖 legacy-only、canonical-only、主档 ID 与代码不等、双向 ID 碰撞、相同报表去重、冲突报表拒绝、修改报表优先、先核验后分页，以及零、负数、布尔、NaN 和巨大数值的处理。

2026-11-05实库只读复核：600519.SH治理ID=3511，600570.SH治理ID=3555，与代码整数不同；600519 2026H1同一披露日原始副本仅存在EBIT/EBITDA缺字段差异，已通过互补合并恢复。三表接口均返回6期真实记录；无远程写入。
