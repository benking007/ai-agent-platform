# 港股产品主数据：一次性对账

任务总表见 [`product-master.md`](./product-master.md)。本 runbook 在已经部署含 `core/hk_product_master.py` 的版本之后使用。云端 agent 不连生产库。本变更不删除 `core_instruments` 的行，也不新增股票 cron。港股 ETF 不在这次对账里，见 [`hk-etf-index.md`](./hk-etf-index.md)。

前置：`migrations/20261001_instrument_type_governance.sql` 已在目标库执行（对账时港股已有 `instrument_type`）。`hk_basic` 表已存在。

## 2026-10-01 对账（只读，部署前）

| 项 | 数 |
|---|---|
| `core_instruments` market=HK | 2789 |
| 其中 equity / index / ETF | 2786 / 3 / 0 |
| `hk_basic` | 2793 |
| 两边都有 | 2783 |
| 只在镜像、且 `list_status=L` | 10：`02041` `03228` `03231` `03757` `06727` `06731` `06802` `09607` `09856` `09976` |
| 只在主表的股票 | 3：`00195` `01143` `08603` |
| 名称漂移 | 31（主表滞后，含 `(新)` / `(五百)` 后缀） |
| `list_status` 漂移 | 0 |
| `industry_l1/l2/l3` | 2789 行都空 |

指数 3 行是 `HSI` / `HKTECH` / `HKAH`（`hk_index_basic` 种子）。不要当成 `hk_basic` 缺口。这次只读时 ETF 是 0；后来的港交所列表另写 ETF，本 runbook 仍然不补、不从名称猜。

Tushare `hk_basic` 省略 `list_status` 时默认只有上市（L）。这三个 core-only 不在当前镜像里，不能据此当成退市或脏数据。

## 1. 部署后立刻对账一次（不访问 Tushare）

在 fin-data 服务账号、生产环境变量已经注入的主机上：

```bash
cd /path/to/services/fin_data
python3 crawl/crawl_hk_basic.py --apply-only
```

成功时退出码 0，最后一行 JSON：

- `ok=true`
- `mode=apply-only`
- `deleted=0`
- `reconcile_applied=false`
- `reconcile_blocked=not_complete_snapshot`
- `master.inserted=10`，`master.inserted_symbols` 就是上面 10 个 `*.HK`
- `master.name_updates=31`（若镜像在对账之后又变过，以当时镜像为准，对齐后名称漂移应为 0）
- `master.core_only_symbols` 含 `00195.HK`、`01143.HK`、`08603.HK`，且 `action=keep`
- `master.index_preserved=3`

镜像为空时退出码 1，主表不应被改写。

这一步不降级、不删除。三个 core-only 的 `governance_flag` 与 `list_status` 保持原值。

## 2. 验收 SQL

```sql
SELECT instrument_type, COUNT(*) AS n
FROM core_instruments
WHERE market='HK'
GROUP BY instrument_type;
-- 期望：equity 2796，index 3，没有 etf。合计 2799（2789 + 10）。合计不得小于 2789。

SELECT hb.ts_code
FROM hk_basic hb
LEFT JOIN core_instruments ci
  ON ci.market='HK' AND ci.symbol=hb.ts_code
WHERE hb.list_status='L' AND ci.id IS NULL;
-- 期望：0 行。这 10 个代码都已插入。

SELECT ci.symbol, ci.name, hb.name, ci.name_en, hb.enname
FROM core_instruments ci
JOIN hk_basic hb ON hb.ts_code=ci.symbol
WHERE ci.market='HK'
  AND (
    (hb.name IS NOT NULL AND hb.name<>'' AND IFNULL(ci.name,'')<>LEFT(hb.name,64))
    OR (hb.enname IS NOT NULL AND hb.enname<>'' AND IFNULL(ci.name_en,'')<>LEFT(hb.enname,64))
  );
-- 期望：0 行。31 个名称漂移被镜像覆盖，含 (新)/(五百)。

SELECT symbol, name, list_status, governance_flag, instrument_type
FROM core_instruments
WHERE market='HK' AND code IN ('00195','01143','08603');
-- 期望：3 行仍在，governance_flag 与跑之前相同（apply-only 不降级）。

SELECT symbol, name, instrument_type, is_index, governance_flag
FROM core_instruments
WHERE market='HK' AND code IN ('HSI','HKTECH','HKAH');
-- 期望：3 行名称和类型都与跑之前相同。

SELECT COUNT(*) AS industry_filled
FROM core_instruments
WHERE market='HK'
  AND (
    IFNULL(industry_l1,'')<>''
    OR IFNULL(industry_l2,'')<>''
    OR IFNULL(industry_l3,'')<>''
  );
-- 期望：0。本轮不发明行业。
```

`list_status` 在 2026-10-01 没有漂移。若镜像与主表状态不同，以镜像的 L/D/P 为准，这是预期更新，不是误删。

## 3. 可选：拉齐 L+D+P 后再判断三个 core-only

每日 16:20 的任务只拉 L。要判断 `00195` / `01143` / `08603`，在同一台主机手工执行：

```bash
python3 crawl/crawl_hk_basic.py --backfill
```

相邻状态之间默认等待 61 秒（`hk_basic` 可能 1 次/分钟）。最后一行 JSON 里 `statuses_covered` 应为 `["L","D","P"]`，`deleted=0`。

| 结果 | 含义 |
|---|---|
| 三个代码出现在 D 或 P | 更新 `list_status`（以及镜像里的退市日）。行保留，不降级 |
| 三个代码仍不在 L+D+P 里，且 `reconcile_applied=true` | `governance_flag` 改为 `unclassified`，`instrument_type` 仍是 equity。不删除 |
| `reconcile_blocked=below_min_rows` | 上市行少于 2000。不降级。先查上游是不是被截断 |
| `fetched=0` | 上游空响应。不要把主表缺席行当成脏数据 |

`unclassified` 不会被日线加载排除（排除的是 quarantine 和 `is_index=1`）。若要让这三只退出行情宇宙，另开变更，不要在本步骤里改成删除。

## 4. 调度

- 不新增 cron，不修改 `hk_basic` 的 `enabled`。
- `event_hk_basic` 仍由 seed 写成 `registered + enabled=0`。不要为了对账把它开起来。
- 已有命令 `python3 crawl/crawl_hk_basic.py` 在本版本之后会顺带做上市范围回写：插入新上市、覆盖名称和状态。它不会降级 core-only。
- 只想刷新镜像时加 `--no-apply-master`。

## 5. 行业（后续，本轮不做）

`hk_basic` 没有行业字段。仓库里的 `industry_leaders` 港股种子只覆盖少数龙头，不能填满 2700 行的 `industry_l1/l2/l3`。有可靠全量来源之前保持空白。
