# Yahoo v8 反爬分析与客户端策略

更新时间：2026-07-30

## 结论摘要

Yahoo Finance v8 chart 端点不是完全不可用，而是对连续冷请求非常敏感。本 Loop 的实测结论是：同一出口、同一核心指数连续打冷请求时，约第 5 次开始出现 429；等待退避窗口后可以恢复，退避区间实测覆盖 5-120 秒。

yfinance 1.5.2 在本轮短测里表现为 0/10 次 429，但它依赖 crumb/cookie 维护路径，链路比直接 v8 chart JSON 更复杂。对本项目的美股指数价格、10 年历史、VIX 温度因子这类服务端数据，当前更适合维护一个自研 v8 chart 客户端：直接访问 chart JSON、浏览器指纹伪装、全局节流、429 指数退避、SQLite/MySQL cache-aside、session 复用和 stale cache fallback。

## 1. Yahoo v8 API rate limiting behavior

本轮针对 Yahoo Finance v8 chart API 的压测关注的是“清缓存后的连续冷请求”，因为缓存命中不会触发真实 Yahoo 上游访问，无法暴露反爬行为。

实测行为：

- 同一服务端出口连续冷请求核心指数（如 `^GSPC` / `.INX`）时，前几次通常返回 200。
- 连续约 5 次后，Yahoo v8 chart 端点开始返回 HTTP 429。
- 429 不是永久封禁：暂停一段时间后可恢复，实际恢复窗口落在 5-120 秒量级。
- 单纯切 `query1.finance.yahoo.com` / `query2.finance.yahoo.com` 不能彻底绕过限流，因为限制更像是出口/IP/session 维度的行为约束。
- 命中 429 后继续高频冷请求，会把恢复时间拉长；因此服务端必须主动退避，而不是把失败直接暴露给用户。

对业务的影响：

- 温度指数 snapshot 会并发依赖 SPX/NDX/VIX 的 1d、5y、10y 数据；没有缓存时容易形成突发冷请求。
- 普通用户刷新页面时不应直接穿透到 Yahoo。所有 Yahoo 请求必须经过 fin-data 服务端缓存层，浏览器不直接打 Yahoo。
- 对实时性要求较低的历史序列应使用更长 TTL；1d 快照需要较短 TTL，但仍应靠预热任务平滑流量。

## 2. yfinance 1.5.2 评估结论

本轮 yfinance 1.5.2 的短测结果是 10 次请求中 0 次触发 429，短期可用性看起来好于直接裸打 Yahoo v8。

但它不适合作为当前温度指数核心链路的第一选择：

- yfinance 仍依赖 Yahoo 的 crumb/cookie 获取、刷新和复用路径，链路状态更多，失败形态也更多。
- crumb/cookie 一旦失效，错误经常表现为授权、空数据、HTML/JSON 结构变化，而不只是清晰的 HTTP 429。
- yfinance 面向通用行情和基本面封装，字段很全，但对本项目只需要 v8 chart 的价格、previous close、历史 OHLCV 来说引入面偏大。
- yfinance 的内部行为不可控：版本升级可能调整 crumb/cookie 策略、端点选择和缓存逻辑，生产问题定位成本更高。
- 对指数 `.INX` / `.NDX` / `.VIX` 这类符号，项目已经在自研客户端里明确映射到 Yahoo chart 符号 `^GSPC` / `^NDX` / `^VIX`，行为更可审计。

结论：yfinance 1.5.2 可以保留为普通 web quote 的 fallback，尤其用于目标价、评级、forward PE、beta 等 yfinance 独有字段；但美股温度指数和指数行情主链路应优先走自研 Yahoo v8 chart 客户端。

## 3. 自研 v8 chart 客户端反爬策略矩阵

当前客户端位于 `services/fin_data/yahoo_finance_client.py`，核心策略如下。

| 策略 | 当前实现 | 解决的问题 | 备注 |
|------|----------|------------|------|
| curl_cffi Chrome impersonation | 优先使用 `curl_cffi.requests.AsyncSession(impersonate=\"chrome\")` | 降低裸 HTTP 客户端被识别概率 | `curl_cffi` 不可用时回退 `httpx` browser-like headers |
| session 复用 | 模块级 `_yahoo_session`，按 event loop 复用 | 减少重复 TLS/连接/会话初始化 | 比每次新建 client 更接近稳定浏览器会话 |
| 2s throttle | `_throttle()` 使用全局 asyncio lock 和 `YAHOO_V8_MIN_INTERVAL_SEC` | 避免本服务内并发打穿 Yahoo 限流 | 默认 2 秒，可用环境变量调整 |
| 429 指数退避 + jitter | `_handle_429()` 从 `YAHOO_V8_BACKOFF_BASE_SEC=5` 起指数增长，最大 `YAHOO_V8_MAX_BACKOFF_SEC=120`，附加随机抖动 | 命中 429 后主动让出恢复窗口 | 成功 200 后重置连续 429 计数 |
| query1/query2 双域名 | 依次尝试 `query1` 和 `query2` chart API | 降低单域临时 5xx 影响 | 不把它当作反爬绕过主手段 |
| 5xx 快速重试 | 对 500/502/503/504 做短间隔重试 | 覆盖临时上游波动 | 与 429 的长退避分开处理 |
| DB cache-aside | `yahoo_cdn` 按 symbol/range/interval/data_type 唯一缓存 | 热请求不穿透上游，降低 429 概率 | 1d 默认 60s；5d 默认 300s；历史默认 24h |
| MySQL/SQLite 双缓存后端 | MySQL 可写优先；MySQL read_only/建表/写入失败时切 SQLite | RDS 被锁或只读时仍可服务 | SQLite 默认 `/root/.fin-data/yahoo_cache.db` |
| stale cache fallback | 上游失败时读取过期缓存并标记 `_stale=true` | 429/网络错误时保留可用快照 | 响应包含 `_note` 说明上游失败原因 |
| 预热任务 | `strategies/yahoo_preheat.py` 每 4 小时预热 `^GSPC/^NDX/^VIX` 的 1d/5y/10y | 避免用户请求触发多路冷启动 | `cron_store.py` source_id 为 `yahoo_cache_preheat` |

## 4. 优势对比表（vs yfinance 1.5.2）

| 维度 | 自研 Yahoo v8 chart 客户端 | yfinance 1.5.2 |
|------|----------------------------|----------------|
| 端点范围 | 只打 v8 chart，面小、可控 | 封装多类 Yahoo 端点，行为更复杂 |
| cookie/crumb 依赖 | 不依赖 crumb/cookie | 依赖 crumb/cookie 路径，状态脆弱 |
| 指数符号映射 | 项目内显式映射 `.INX/.NDX/.VIX` | 由库内部和 Yahoo 兼容性决定 |
| 429 处理 | 显式指数退避+jitter，并支持 stale cache | 由库内部实现决定，项目可控性弱 |
| 节流 | 服务端统一 2s throttle | 调用方需要额外约束 |
| 缓存 | `yahoo_cdn` cache-aside，可查、可预热、可落 SQLite | yfinance 自身缓存不等价于业务级可观测缓存 |
| 故障降级 | 上游失败可返回 stale cache 并标记 | 失败形态取决于库，业务标记需再包一层 |
| 字段丰富度 | 价格、previous close、OHLCV 历史为主 | 目标价、评级、forward PE、beta 等更丰富 |
| 适用位置 | 温度指数、指数行情、VIX 价格主链路 | 普通股票基本面补充和 fallback |
| 运维可观测性 | 可直接统计 `yahoo_cdn`、cron log、stale 标记 | 需要额外围绕库行为做观测 |

## 5. 不足与后续

当前方案解决了 Yahoo v8 的主要生产可用性问题，但还不是“完全抗封”的数据系统。

不足：

- 端点多样性不足：当前主力只覆盖 v8 chart，不能替代 quoteSummary、options、fundamentals 等端点。
- 出口单点：没有 IP 池，也没有多地区出口；如果 Yahoo 对出口 IP 做更严格限流，仍会受影响。
- 指标来源仍需采购补强：SPX/NDX 成分权重、Forward PE、授权 Put/Call 等不应长期依赖免费网页或 Yahoo 粗略字段。
- 429 观测还可以更细：当前可通过响应耗时、`_stale`、cron log 和缓存状态间接判断；后续应加入结构化计数器，如 `yahoo_429_count`、`backoff_wait_ms`、`stale_served_count`。
- 预热任务依赖 cron store：当 MySQL 实例被锁时，主 cron 无法登记/写日志；本轮已增加 `yahoo_cache_preheat` 的 SQLite fallback 手动触发路径，但生产调度仍应恢复 MySQL 写能力。

后续建议：

- 保持 `YAHOO_DATA_SERVER_SIDE_ONLY` 原则：前端永远不要直连 Yahoo。
- 为 Yahoo 客户端加结构化指标输出，至少记录 status code、symbol、range、cache hit、stale fallback 和 backoff 秒数。
- 将核心指数历史数据预热范围固定为 `^GSPC 10y/1d`、`^NDX 10y/1d`、`^VIX 5y/1d`，预热周期 4 小时。
- 采购或接入授权数据源后，把 SPX/NDX 宽度和 Forward PE 从代理口径升级为正式口径。
- 若免费 Yahoo 链路继续承担高频业务，再评估 IP 池、多出口和更严格的请求队列。
