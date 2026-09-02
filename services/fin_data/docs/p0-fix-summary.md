# fin-data P0 正确性修复

日期：2026-09-02

## P0-1 环境注入

\`fin-data.service\` 同时加载项目 \`.env\` 和 \`/etc/fin-data-prod.env\`；后者权限为
\`600\`，包含 \`DB_*\` 和 \`FIN_DATA_ALLOW_PROD_DB_NAME=1\`。项目 \`.env\` 不含生产
数据库键，因此只 source 项目 \`.env\` 的 root cron 会让 \`core.db_config\` 回落到
SQLite 默认值。

本次在 \`core/db_config.py\` 增加 \`require_mysql_production()\`，Google/Yahoo 两个
US 脚本在建表或请求前调用。缺少 MySQL、生产放行标志或必要凭据时立即失败，
不建立连接、不写 SQLite；脚本不会自行读取生产凭据，仍要求调度器显式注入。

root crontab 未直接修改。建议将原 US 两行替换为以下绝对路径版本，避免依赖
未 export 的 \`ENV_FILE\`/\`FIN_DATA_DIR\` shell 变量：

\`\`\`cron
10 6 * * 2-6 /bin/bash -lc 'set -a; . /root/workspace/ai-agent-platform/services/fin_data/.env; . /etc/fin-data-prod.env; set +a; cd /root/workspace/ai-agent-platform/services/fin_data; export PYTHONPATH=/root/workspace/ai-agent-platform/services/fin_data; .venv/bin/python3 scripts/backfill_us_daily_google.py >> /root/workspace/ai-agent-platform/services/fin_data/logs/us_daily_google.log 2>&1'
*/30 * * * * /bin/bash -lc 'set -a; . /root/workspace/ai-agent-platform/services/fin_data/.env; . /etc/fin-data-prod.env; set +a; cd /root/workspace/ai-agent-platform/services/fin_data; export PYTHONPATH=/root/workspace/ai-agent-platform/services/fin_data; .venv/bin/python3 scripts/retry_us_daily_yahoo.py >> /root/workspace/ai-agent-platform/services/fin_data/logs/us_daily_yahoo.log 2>&1'
\`\`\`

## P0-3 失败语义

- \`jobs/handlers.py\`：统一校验空、越界、stale、非法日期和非法记录；A 股
  daily/basic/adj 以及港美 kline 在校验/映射通过前不落库。任何标的、接口或
  兜底失败都会保存运行前游标并抛异常，worker 不再把 \`ctx.job["error"]\`
  配合 \`"done"\` 当成成功。
- \`scripts/retry_us_daily_yahoo.py\`：探针失败、下载失败、空结果、解析失败、
  写入 0 行均返回非 0；只有全量成功才写完成 marker。
- \`scripts/backfill_us_daily_google.py\`：单标的空结果或写入 0 行记失败，最终
  返回非 0。
- \`crawl/crawl_sentiment_popular.py\`：空响应或缺少代码/名称的响应不写库并返回
  非 0；解析阶段也不再静默丢弃非对象项。
- \`crawl/crawl_yp_topic.py\`：只接受 \`effectiveTime\` 等于目标日期的数据；先抓完
  并校验所有题材个股后再写，空个股不再触发 DELETE+空覆盖；单日期失败会使
  CLI 返回非 0。

## 验证

\`\`\`text
.venv/bin/python -m pytest tests/test_sync_failure_semantics.py \
  tests/test_jobs_handlers.py tests/test_db.py tests/test_dual_write.py -q
34 passed

.venv/bin/python -m pytest tests/ -q
552 passed, 3 failed
\`\`\`

全量的 3 个失败均为未改动的既有测试：ETF 增量窗口断言，以及两个 query CLI
测试在默认 SQLite 中直接查询不存在的 \`ths_flash\` 表；两个失败分别单独运行
仍可复现。P0 相关测试和 DB/dual-write 重点测试均通过。

## 边界

未修改 root crontab，未运行抓取/回填/迁移/repair，未连接生产 MySQL；未做
US/HK canonical 链路、命名重排或水位架构重构。
