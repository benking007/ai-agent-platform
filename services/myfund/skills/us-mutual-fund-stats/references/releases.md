# ICI 免费统计系列

全部走公开 HTML（或 Fact Book Excel/PDF）。`/statistical-report/*.xls` 及 Trends 历史 zip 要会员登录，本 skill 不取。

月度/季度公开页只保留最新一期：旧 `YYYY-MM` / `YYYY-Qn` path 会 HTTP 200 并跳到当前稿（例如 `etfs_03_26` 实际是 July 2026）。`release --period` 必须与页面标题稿期一致，对不上视为失败，不能当时间序列用。`plan529` 多年年末页仍可按年取。

| type | 频次 | --period | 内容 |
|---|---|---|---|
| trends | 月 | YYYY-MM | 共同基金规模、净申赎、只数（不含 ETF） |
| etf | 月 | YYYY-MM | ETF 规模、发行赎回、只数 |
| combined | 月 | YYYY-MM | 长期共同基金+ETF，主动 vs 指数 |
| uit | 月 | YYYY-MM | UIT 申购额与新设信托 |
| mmf_holdings | 月 | YYYY-MM | 应税货基持仓：流动性、WAM/WAL、区域 |
| mmf | 周，最新页 | 无 | 货基规模（零售/机构、政府/优质） |
| flows | 周，最新页 | 无 | 长期共同基金估计申赎 |
| etf_flows | 周，最新页 | 无 | ETF 估计净发行 |
| combined_flows | 周，最新页 | 无 | 共同基金申赎 + ETF 净发行 |
| cef | 季 | YYYY-Qn | 封闭式基金规模、净发行、只数 |
| retirement | 季 | YYYY-Qn | 美国退休市场资产 |
| worldwide | 季 | YYYY-Qn | 全球受监管开放式基金规模与净销售 |
| plan529 | 年 | YYYY | 529 计划年末规模与账户数 |
| defs | 最新页 | 无 | 投资目标分类定义 |

Fact Book：全书 / Quick Facts / ch1–ch8 / app-a / app-b，另有 69 张年频 Excel。
