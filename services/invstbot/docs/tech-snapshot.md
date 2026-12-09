# 技术指标快照（tech_snapshot）

画布「脚本 / 监听源」节点选择 `tech_snapshot`，填入 `symbol`，再选择输出字段、
操作符与阈值。脚本库自动读取同名 JSON 元数据，无需额外注册。

脚本通过 `OpenFinanceDbClient` 读金融库。地址用 `FINANCEDB_BASE_URL`，密钥用
`FINANCEDB_API_KEY`。量化列抄 `equity_tech_indicator`，不在脚本里重算。
`days` 仍可传入，窗口固定 120 根。

现价：A 股 `rt_k`，场内基金 `rt_etf_k`，港股 `rt_hk_k`，读 `close` 和 `pre_close`。
`stale` 或代码出现在 `missing_codes` 时，退回对应日线最新一行的 `close`、`pre_close`。
美股没有实时表，`last`、`prev_close`、`change_percent` 只读 `us_daily` 的
`close`、`pre_close`、`pct_change`。

盘中涨跌幅用 `(close / pre_close − 1) × 100`，结果保持十进制字符串。日线回退读
`pct_chg`，美股读 `pct_change`。

盘中 `price_vs_ma20`、`boll_pos`、`boll_break` 用实时 `close` 对比表里的 `ma20`、
`boll_upper`、`boll_lower`。当天复权因子变了，现价未复权，不覆盖这三列。

名称来自实时行的 `name`，否则 `stock_basic.name`、`etf_basic.csname`、
`hk_basic.name`、`us_basic.name`。时点来自 `source_time` 或 `collected_at`，
日线回退用 `trade_date`。A 股非基金的估值六项读 `daily_basic`。

stdout 仅一行 `{"ok":true,"data":{...}}`。小数保持上游类型，不转成 float。
