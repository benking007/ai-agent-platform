# job181 deterministic screen fixture

- 文档版本：v1.1（2026-09-09，跨文档一致性修订）

`job181_breakout_20d.sql` 是 job 181「20 日平台突破」故障场景的 fin-data
确定性样本层，用于 D 阶段验收和后续 CI 复跑。它只创建临时 SQLite 数据库，不能加载到业务库。

## 固定时间边界

- 请求 `as_of=2026-09-07`，该日已存在于沪深交易日历。
- K 线和复权因子只到 `2026-09-04`，覆盖“凌晨日历已切换、当日行情未落库”的回退路径。
- K 线使用 2026-08-06 至 2026-09-04 的 22 个固定交易日；`adj_factor=1.0`，执行器会走复权路径，但结果不会随外部数据变化。

## 场景矩阵

| 标的 | `close_vs_high >= 1` | `volume_ratio > 1.5` | `amplitude_5d <= 10` | AND 结果 |
| --- | --- | --- | --- | --- |
| `600010.SH` | 通过（`106/105`） | 通过（`1.6`） | 通过（边界值 `10`） | 命中 |
| `000011.SZ` | 通过（`113/112`） | 通过（`2.0`） | 排除（`24`） | 排除 |
| `000012.SZ` | 排除（`102/105`） | 排除（边界值 `1.5`） | 通过（`8`） | 排除 |

## 加载方式

```python
from tests.fixtures.screen import JOB181_FIXTURE_NAME, load_screen_fixture

db_path = load_screen_fixture(tmp_path / "job181.db", JOB181_FIXTURE_NAME)
```

helper 只接受登记过的 fixture 名称，并拒绝写入已有内容的数据库文件。测试随后可用
`ScreenDataStore(db_path)` 创建执行器。当前复跑入口是
`tests/test_screen_fixture_job181.py`。

## 跨服务与 CI 对接

当前 overlay 已有 myfund 消费侧 fixture、barrier 单测和
`services/myfund/scripts/screen_job181_integration.sh` 黑盒联调脚本；验收环境会把
fin-data 指向本 fixture 生成的临时数据库，再比对请求、结果与回执。不要让 fin-data
import myfund，也不要把 fixture 写入任一服务的业务库。仓库仍没有实际的 GitHub Actions
workflow；自动 PR 门禁仍待 CI owner 落地。

## 跨服务契约口径与待同步项

- 主口径固定为 `sort={field_id: volume_ratio, direction: desc}`。myfund 的
  `template.json` 与 `expected_screen_spec.json` 已采用该口径；fin-data 的
  `test_screen_fixture_job181.py` 仍发送 `close_vs_high desc`，测试侧尚未同步。当前只有
  一个命中样本，字段漂移不会改变名单，不能据此认定排序契约已覆盖。
- 输出主口径包含“标签”列，`breakout_20d` 标签为“次日开盘关注”。运行时已有独立的
  sort/labels 用例，但 job181 的 `template.json` 与 `expected_*.json` 尚未携带或断言该
  标签；因此 job181 单测和黑盒联调当前不能作为标签验收证据，fixture/断言待后续代码
  测试变更同步。
