# 开放平台源数据查询

`routes/open_data_routes.py` 提供固定的本地产品读接口，挂载在 `/api/open-data/v1`。鉴权继续使用 fin-data 的服务端 Token 中间件。独立开放网关负责最终用户的 `apiKey`、配额与对外契约。

| GET 路径 | 参数与来源 |
|---|---|
| `/stock/basic-info` | 可选 `stock_code` 或互斥 `stock_codes` 逗号列表，最多 20 个；可选 `list_status=L/D/P`。代码通过 core_instruments 的沪深京 active equity 记录消歧，指数不参与 |
| `/calendar` | `start_date/end_date`、`market=SH/SZ/BJ`，只读 core_trade_calendar，保留真实休市与假日记录 |
| `/stock/daily` | `stock_code/start_date/end_date`，固定使用 market 日线投影 |
| `/stock/adj-factors` | 同上，固定 market 复权因子投影 |
| `/stock/daily-basic` | 同上，固定 market 每日估值指标投影 |

日期为 `YYYY-MM-DD`，包含起止日。日期窗口上限 3660 天，单代码历史序列以有界窗口取得完整列表后验证既有最新可比交易日质量，再按页切片。`page` 从 1 开始，`page_size` 为 1–500。响应包括 `items/total/page/page_size/source`。总数是相同过滤条件下的真实条数。

股票代码可用六位裸码或 `.SH/.SZ/.BJ` 后缀，裸码只依据主档消歧。未知代码、非股票代码和歧义代码返回 400。业务源不可用返回 503 `data_source_unavailable`。market 质量门槛未通过返回 503 `product_window_incomplete`，网关对应 `50301`。

market 序列复用现有 canonical/mirror 只读投影及质量比较规则，忽略旧路由的 cutover 选择。没有 mirror get_or_fetch、上游请求、缓存回补或审计写入。原有 `/api/v1/findata` 与 `/api/v1/tushare` 处理函数继续沿用原来的合同。

日线成交量 `vol` 以手为单位，每手 100 股，成交额 `amount` 为千元。源响应 `units` 标注供网关显式转换，最终外部单位由每条公开接口契约确定。

本机验证使用独立 SQLite 产品夹具与受控投影，命令在 `services/fin_data` 中执行。

```sh
PYTHONPATH=. DB_TYPE=sqlite python -m pytest -q tests/test_open_data_routes.py
```

部署随 fin-data 原服务发布，通过现有 `X-Fin-Data-Token` 读取。开放网关不应导入 fin-data 的主应用或启动生命周期。上线前需核对对应产品表、日历覆盖及 market/mirror 质量窗口。
