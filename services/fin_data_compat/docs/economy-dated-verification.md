# 基础宏观真实日期和水位校验

离线 `open_products.economy_runtime` 使用 `official-base-economy-v2`。中债 XLS 仅含曲线名称、标准期限、收益率，没有日期列，不能凭下载 URL 的日期标记数据。采集先请求官方 `/yc/searchYc`（固定曲线ID，`xyzSelect=txy,yqqxN=N,yqqxK=K`），验证响应 `worktime`、`ycDefId`、`ycDefName`，再逐个核对 `/yc/downBzqxDetail` XLS 的标准期限和收益率。期限只允许显示精度一致的唯一点（如0.08年对应实际0.083333年），不插值、不选近似的另一期限。保留实际期限，收益率为原始百分数。日期、身份或任一标准点不符均拒绝发布。

旧无日期证明的国债、信用债、国开债快照拒绝读取，需重采；不回退旧值。尚未建立新缓存表的存量数据库仅在真正 missing-table 时允许读既有已证明旧字段；计数、哈希、权限和其他查询错误不能回退。API 不执行 DDL。

worker质量中的 `coverage_start/end` 是实际返回观察期最小/最大日期，不是请求起止。每个指标分别验证距请求结束日的发布期滞后：日频10日，货币供应60日，CPI/PPI45日，PMI40日，核心PCE75日。FRED较长窗口必须包含三条指标；核心PCE以实际月份末观察期表达，信用利差保留实际日。`observed_at` 使用缓存采集时点，`valid_until=observed_at+7d`，不会因结束作业而续期。历史窗口可以真实回填，不能把旧观察期刷新成当前期就绪。

`economy-dated-source-verification-20261106.json` 为官方有限真实采集→隔离SQLite→源HTTP验收：11项（SHIBOR、美国曲线、FRED、国债曲线/摘要、AA+票据、国开债、M1/M2、CPI、PPI、PMI）全部HTTP200。曲线实际观察日2026-11-05；三条曲线每点匹配17/21/9个标准期限。原始无密钥 JSON/XLS 固定样本保留于源测试 `fixtures/economy_public/`，用于错日期、错身份、错数值回归。未写远程数据库。
