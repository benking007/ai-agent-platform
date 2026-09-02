# Phase 1 第一批：MySQL 有界连接池

## 设计

- `core.db_connection.MySQLConnectionPool` 是进程内、线程安全的有界池，默认最多 8 条连接。
- `get_connection()` 是统一 checkout 入口；返回的租约支持 `with`，`close()` 与 `with` 退出都会归还连接。
- 归还前总是执行 `rollback()`，避免未提交事务跨请求泄漏；回滚失败或 checkout 健康检查失败时，坏连接会被关闭并在后续 checkout 重建。
- 池按 `(connect_timeout, read_timeout, write_timeout)` 保存空闲连接，但所有 profile 共享同一个总上限；池满时 checkout 最多等待配置的超时时间。
- 进程退出由 `atexit` 调用 `close_connection_pool()`，关闭空闲和仍在使用的底层连接。fork 后子进程会丢弃继承连接并建立自己的池。

## 配置

以下环境变量按进程读取，因此 Web 与同步进程可在各自的 systemd/env 配置中设置不同值：

- `FIN_DATA_DB_POOL_MAX_SIZE`：池上限，默认 `8`。
- `FIN_DATA_DB_POOL_CHECKOUT_TIMEOUT`：池满等待秒数，默认 `30`。
- `FIN_DATA_DB_CONNECT_TIMEOUT`：默认建连超时，默认 `10`。
- `FIN_DATA_DB_READ_TIMEOUT`：默认读超时，默认 `30`。
- `FIN_DATA_DB_WRITE_TIMEOUT`：默认写超时，默认 `30`。

旧 migration/backfill 的显式 PyMySQL 参数暂由 `get_connection()` 校验并兼容；实际建连仍只在 `core/db_connection.py` 内发生。旧脚本显式传入 `cursorclass` 时保留原始 SQL 行为，避免 DDL 被 SQLite/MySQL 兼容改写器改变。

## 调用约束

优先写法：

```python
with get_connection() as conn:
    cur = conn.cursor()
    cur.execute(sql, params)
    conn.commit()
```

不能使用 `with` 时，必须在 `finally` 中调用 `conn.close()`。网络抓取应在 checkout 之前完成；如需数据库映射，先短暂读取并归还连接，再发起网络请求，最后为写入阶段重新 checkout。

SQLite 测试库、Yahoo 本地缓存及外部只读 SQLite 数据源不进入 MySQL 池。
