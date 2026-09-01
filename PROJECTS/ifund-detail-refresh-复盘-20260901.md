# iFund fetch detail 任务复盘（2026-09-01）

## 一、任务是什么

`ifund_cli.py fetch detail`（bgjob: 20260831-111820-ifund-detail-refresh-59de）
全量刷新 27408 只基金的**详情数据**（基本信息/持仓/分析/业绩），写入本地 `data.db` 的 `fund_details` 表。

## 二、程序结构（调用链）

```
ifund_cli.py (11行薄壳)
  └─ cli/__main__.py → cmd_detail()
      └─ cli/fetch.py::_run_per_fund()          # 通用并发框架
          ├─ worker_base.resolve_codes()        # 目标：全量 funds 表 or 类型过滤
          ├─ ThreadPoolExecutor(max_workers=并发) # 默认4，本次6
          ├─ 每只基金调 process_one(code)        # app/fund_detail/fetch/worker.py::_process_one
          │    ├─ calendar_crud.base_trade_date()    # 保守基准交易日
          │    ├─ detail_crud.is_expired(code)       # 跳过判据（见下）
          │    ├─ ak.fund_individual_basic_info_xq(code)     # ← 蛋卷基金
          │    ├─ ak.fund_individual_detail_hold_xq(code)
          │    ├─ ak.fund_individual_analysis_xq(code)
          │    ├─ ak.fund_individual_achievement_xq(code)
          │    ├─ mapper.map_all() → detail_crud.upsert()
          │    └─ return "success" / "skip" / "fail"
          ├─ 进度打印（每20只） + checkpoint_wal()
          └─ 汇总 {total, success, skip, fail, fails[:20]}
```

## 三、数据源真相：不是雪球，是蛋卷基金

worker 里 `ak.fund_individual_*_xq` 名字带 `_xq`（雪球），但 akshare 1.18.81 的实现
实际请求 **https://danjuanfunds.com/djapi/**（蛋卷基金，雪球旗下）：

| akshare 函数 | 实际 URL |
|---|---|
| fund_individual_basic_info_xq | `https://danjuanfunds.com/djapi/fund/{symbol}` |
| fund_individual_detail_hold_xq | `https://danjuanfunds.com/djapi/fund/detail/{symbol}` |
| fund_individual_analysis_xq | `https://danjuanfunds.com/djapi/fund/base/quote/data/index/analysis/{symbol}` |
| fund_individual_achievement_xq | `https://danjuanfunds.com/djapi/fundx/base/fund/achievement/{symbol}` |

`danjuanfunds.com` 解析到 **47.75.232.147**（阿里云香港）。

## 四、卡死根因（本次事故）

1. **akshare 的 timeout 默认 None**：`requests.get(url, timeout=None)` = 永不超时。
   47.75.232.147:443 间歇性 SYN 丢包（实测 5 次连 3 次通，60% 成功率）时，
   TCP 握手在 SYN-SENT 状态无限重试，**进程无任何应用层超时**。
2. **worker._try() 也不传 timeout**：`_try(func, code)` 直接裸调 akshare。
3. **并发槽被占满即全停**：6 个 worker 的请求全挂在 SYN-SENT → `as_completed` 永不返回
   → 进度冻结在 10260/27408（37.5%）。网络恢复后 TCP 重传成功又继续，断断续续。
4. **无失败重试/熔断**：fail 直接计数入 `fails` 列表，不重试；无指数退避。

## 五、其他设计点（复盘发现）

| 项 | 现状 | 评价 |
|---|---|---|
| 跳过判据 is_expired | 无记录 / fetch_time>7天 / trade_date≠基准日 / scale 缺失 → 重拉 | 合理；重启任务靠它去重 |
| 目标解析 resolve_codes | 全量 funds 表（27408 只）；支持类型过滤 / 增量 | 合理 |
| checkpoint | 每 CHECKPOINT_EVERY 次 checkpoint_wal() | 防崩溃丢数据 |
| 失败样例 | 只留 fails[:20] | 够用 |
| 单基金 4 接口串行 | basic→hold→analysis→achievement 顺序调 | 可并行但非瓶颈 |
| 网络异常处理 | 无超时/无重试/无熔断 | **主要缺陷** |
| 日志 | \r 覆盖进度，无时间戳 | 排查困难（本次靠 socket 状态定位） |

## 六、修复建议（按优先级）

1. **【P0】给所有 akshare 调用传 timeout**：worker._try 改为
   `func(symbol=code, timeout=8)`（akshare 雪球/蛋卷系接口签名支持 timeout）。
   单接口 8s、整只基金 4 接口合计约 32s 上限，网络故障时快速失败计入 fail，
   不卡死整个任务。改动最小（只动 worker.py）。
2. **【P1】失败重试 + 退避**：fail 后同一基金重试 2 次（间隔 1s/5s）；连续 N 只失败
   进入熔断（暂停 60s）。
3. **【P1】替代数据源**：danjuanfunds 不稳定时，可换 eastmoney（fund_xq 之外的
   `fund_individual_basic_info_em` 等）或本地 fin-data 已有数据兜底。
4. **【P2】日志加时间戳**：进度行加时间，便于事后定位卡死窗口。
5. **【P2】超时兜底（上层）**：`_run_per_fund` 对 `future.result()` 用
   `wait(timeout=)` 保护，超时任务取消——双保险。

## 七、当前任务处置

- 59de 仍在跑（会断断续续推进，靠 TCP 重传）。修复 timeout 后建议 kill 重启
  （重启靠 is_expired 跳过已完成，成本≈1 次全量扫描）。
- aa68（09:23）→ 被 kill（11:18）→ 59de（11:18 起）接替；根因相同。

## 八、修复执行记录（2026-09-01 08:42）

- **改动**：`app/fund_detail/fetch/worker.py` — `_try` 增加 `timeout=8`（单接口 8s 上限），
  4 个 akshare 蛋卷接口签名均支持 timeout 参数。语法检查 + 单只基金实测（000001 1.3s success）。
- **处置**：kill 卡死任务 `20260831-111820-ifund-detail-refresh-59de`（10260/27408）→
  bgjob restart 续跑 `20260901-084244-ifund-detail-refresh-r1-f58c`。
- **验证**：重启后 1 分钟推进 100 只，SYN-SENT 偶现但 8s 超时自动失败入 fail（不再冻结）。
  is_expired 去重生效（重启后「跳过」计数正常）。
- **剩余待办**：P1 失败重试+熔断、P1 换 eastmoney/fin-data 兜底源、P2 日志时间戳（未做，待用户确认）。
