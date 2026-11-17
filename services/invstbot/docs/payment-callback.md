# 支付平台异步回调

## 路由与签名

无需登录，维护模式下仍放行此路径。响应均为 `text/plain; charset=utf-8`，正文无末尾换行。

- `GET /api/pay/callback`：HTTP 200，默认正文 `pay.1234500000.cn`。
- `POST /api/pay/callback`：`application/x-www-form-urlencoded`，字段为
  `money`、`title`、`ordernum`、`ex`、`sign`，均使用原始表单字符串。
- 签名为 `md5(token + money + title + ordernum + ex)` 的小写十六进制文本；
  使用 `hmac.compare_digest` 比较，不 trim、不重排、不先转换金额或用户 ID。
- 保留框架 `request.form()` 解析，并从百分号解码后的原始字节构造无损字符串，
  避免框架替换 GBK 字节后改变签名。用户查询单独将 `ex` 按 UTF-8、失败后按 GBK
  解码。`ex` 支持数字用户 ID 或用户名，例如 `ex=benking` 表示给用户名为
  `benking` 的用户充值；中文用户名支持 UTF-8 和 GBK。
- 全 ASCII 数字的 `ex` 优先且仅按用户 ID 查询：必须为 1–19 位、> 0、
  ≤ 9223372036854775807；ID 不存在、长度或数值越界均不回退用户名。
  即使存在同名的纯数字用户名，也只认数字 ID，避免到账歧义。
- 非全 ASCII 数字按 `user.username` 参数化查询，不 trim 或改写；沿用数据库
  用户名比较规则。空串、解码后超过 191 字符、含 Unicode 控制字符或无法解码，
  以及用户查询失败/不存在，均视为 `unknown_user`。解析仅用于查询，验签始终
  使用原始未解码的 `ex` 字符串及其原始字节，拼接顺序不变。

## 配置与换算

| 环境变量 | 默认值 | 含义 |
| --- | --- | --- |
| `MYFUND_PAY_TOKEN` | 无 | 支付平台签名 token；未配置或空字符串均拒绝验签 |
| `MYFUND_PAY_GATEWAY_PROBE` | `pay.1234500000.cn` | GET 探针原样正文 |
| `MYFUND_PAY_POINTS_PER_YUAN` | `200` | 每元点数，必须为正整数 |
| `MYFUND_PAY_MONEY_UNIT` | `yuan` | 仅允许 `yuan` 或 `fen` |

验签后按 PHP `intval` 的十进制数字前缀语义取整数金额（朝零截断，支持科学计数法）。
用 Decimal 换算：`yuan = intval(money)`；fen 模式则再除以 100；
`points = int(yuan × 每元点数)`，不足一个点的尾数舍去。

- 默认：50 元 → 10000 点。
- fen：5000 分 → 50 元 → 10000 点；1000 分 → 10 元 → 2000 点。
  需求测试列表中“5000 分 → 10 元”的示例与冻结公式冲突，实现以冻结公式为准。
- `intval(money) <= 0`、换算不足 1 点或超过存储上限，均为 `invalid_amount`。
  现有流水 `points` 列为 MySQL INT，单笔限制 2147483647 点；元金额限制为
  DECIMAL(12,2)，账户 balance/total_granted 更新另有 BIGINT 溢出保护。
- 单位或兑换比例配置错误：事务回滚，HTTP 503，正文 `处理失败，请重试`。

## 状态与幂等

| 情况 | 订单状态 | HTTP / 正文 | 到账 |
| --- | --- | --- | --- |
| 新订单、验签和金额及用户均有效 | `credited` | 200 / `操作成功` | 是 |
| 已到账订单再次收到有效签名回调 | `duplicate` | 200 / `操作成功` | 否 |
| 错签、缺签、缺必需字段、token 空或缺失 | `sign_failed` | 200 / `签名验证失败!` | 否 |
| 金额无效 | `invalid_amount` | 200 / `操作成功` | 否 |
| ex 无效、用户不存在或用户查询失败 | `unknown_user` | 200 / `操作成功` | 否 |

`payment_order.ordernum` 全局唯一，订单 upsert 首先获取写锁；订单处理、
`user_point_transaction(type='grant', ref_id=ordernum)` 插入、balance 与 total_granted
增加在同一连接、同一事务内提交。流水同时复用已有 `(user_id, type, ref_id)` 唯一键。
同步数据库工作在线程池执行，避免阻塞异步事件循环。

`credited → duplicate → duplicate`；重复回调即使改变 ex 或金额，也保留原到账用户、
金额、点数和原始 payload。未到账状态可由后续有效回调重新验证处理。
错签仅能新建 `sign_failed` 审计行，不能覆盖任何已有订单；因此伪造错签不会占号阻止
后续真实充值，也不会覆盖已到账证据。日志始终记当前回调结果。

用户解析以外的数据库/提交故障、余额容量不足：回滚，HTTP 503 `处理失败，请重试`，日志状态
`processing_error`，允许平台重试。InnoDB 死锁（1213）与 lock wait timeout（1205）在回调事务边界整笔重放最多 4 次，仍失败再 503。已判定错签的请求即使审计落库失败，仍返回 HTTP 200
`签名验证失败!`，并记录 `persistence_failed`。token 缺失/空值额外记 warning 原因。

## 输入与审计边界

- 请求体最多 16 KiB；仅支持 URL 编码表单，重复关键字段拒绝。格式不符或超限返回
  HTTP 200 `签名验证失败!`，记 warning。
- 订单号必须非空、最长 191 字符，无首尾空白、控制字符或损坏编码；无法安全标识的
  已验签订单先落 `payment_order` 审计行（`ordernum=invalid:{sha256}`，`status=invalid_payload`），
  返回 HTTP 503 `处理失败，请重试`，不入账。网关按失败重试；重复非法单号更新同一审计行。
  未通过验签的非法单号仍返回 HTTP 200 `签名验证失败!`，不落单。
  订单号沿用现有 MySQL 流水的大小写不敏感比较，平台应生成规范且唯一的订单编号。
- `money_raw` 最多保留 64 字符、title 最多 191 字符；完整原始签名字段保存在
  `raw_payload` JSON 中。未知额外字段不保存，不保存/记录 token。GBK 原始字节可由
  JSON 字符串的 surrogateescape 无损恢复。
- 每次 GET/POST 都有一条 JSON 结构化日志，含 event、ordernum、money_raw、status；
  失败时只记异常类名，避免数据库异常消息泄漏 SQL 参数。
- 订单 user_id 不设级联外键，用户删除后订单审计和全局防重记录仍保留。

## 建表与验证

MySQL `MYSQL_SCHEMA`、SQLite `SCHEMA` 均加入 `CREATE TABLE IF NOT EXISTS payment_order`。
`MYSQL_TABLES` 已加入该表，现有 init_db 和 `scripts/migrate_schema.py --table payment_order`
能够发现并创建它；本次没有运行生产迁移、修改生产 env 或重启服务。

仅本地测试库，使用现有受锁保护的测试入口：

```bash
cd /root/workspace/ai-agent-platform/services/invstbot
MYFUND_TEST_REMOTE=0 DB_ENGINE=mysql MYFUND_DB_HOST=127.0.0.1 MYFUND_DB_NAME=myfund_test_local \
  ./run_tests.sh tests/test_payment.py tests/test_points_models_admin.py tests/test_db_mysql.py tests/test_maintenance.py
.venv/bin/ruff check app/payment.py tests/test_payment.py
.venv/bin/ruff format --check app/payment.py tests/test_payment.py
```

支付测试含正常到账、并发/跨用户幂等、验签与编码、金额、配置、维护模式、故障回滚重试，
以及 SQLite 内存库的双次幂等建表和充值事务验证；不会创建持久化 SQLite 数据库。
