# breakout_20d 小流量灰度运行手册

- 文档版本：v1.1（2026-09-09，运行态与重启前置修订）

## 目标与边界

本手册只针对 automation 任务 `80` 的 `breakout_20d` 确定性筛选链路。操作范围是配置、服务重启、手动触发和只读验证；不直接写业务数据库，不修改业务代码，不开启 chat 自由文本筛选。

脚本 [`scripts/screen_canary_check.sh`](../scripts/screen_canary_check.sh) 除 `trigger` 子命令会经现有 API 创建一次 manual run 外，其余子命令均为只读检查。

## allowlist 实际语义

> **运行态警示：**下述 fail-closed 语义只在 myfund 进程已经加载 allowlist 新代码后成立。
> 若生产进程早于该代码部署，活动环境为 `MYFUND_SCREEN_BARRIER_ENABLED=1` 且两个
> allowlist 未设置时，旧代码只判断主 flag，实际是 automation surface 广域开启；此时
> allowlist 不存在或不生效，不能把“环境变量为空”解释成关闭。进程重启并确认加载新代码
> 后，两个 allowlist 同时为空才表示全关；配置非空 allowlist 用于把范围收窄到命中项。

`app/screen_flags.py` 的门禁条件如下：

1. 对应主 flag 必须为真；automation 使用 `MYFUND_SCREEN_BARRIER_ENABLED`，chat 使用 `MYFUND_SCREEN_CHAT_BINDING_ENABLED`。
2. `MYFUND_SCREEN_TASK_ALLOWLIST` 与 `MYFUND_SCREEN_KIND_ALLOWLIST` 不能同时为空。两者同时为空时，即使主 flag 为 `1`，门禁仍关闭。
3. task allowlist 的每个值会与传入的 `task_type`、`template_id` 做精确字符串匹配；两种身份中任意一个命中即可通过 task 维度。匹配前只去首尾空白，不转换大小写。
4. kind allowlist 与 `execution_kind` 精确匹配。
5. 只配置 task allowlist 时，只要求 task 身份命中；只配置 kind allowlist 时，同 kind 的所有 task 都会命中。两份 allowlist 都非空时，必须同时满足“task 身份命中”和“kind 命中”。

automation 当前传入的是 `automation_task.task_type`、`definition.template_id` 和解析后的 `execution_kind`。任务 80 的三者分别为 `breakout_20d`、`breakout_20d`、`screen_only`，所以 `MYFUND_SCREEN_TASK_ALLOWLIST=breakout_20d` 同时能以 task_type 和 template_id 身份命中。对其他任务，如果只想按模板灰度，应填它的 `definition.template_id`；想让同一 task_type 下多个模板一起灰度，则填 `task_type`。

## 推荐生产配置

生产服务依次加载 `services/myfund/.env`、`/etc/myfund-prod.env`，后者的同名项覆盖前者。建议把灰度覆盖项集中写入权限为 `0600` 的 `/etc/myfund-prod.env`：

```dotenv
MYFUND_SCREEN_BARRIER_ENABLED=1
MYFUND_SCREEN_TASK_ALLOWLIST=breakout_20d
MYFUND_SCREEN_KIND_ALLOWLIST=screen_only
MYFUND_SCREEN_CHAT_BINDING_ENABLED=0
```

这里同时限制 task 与 kind，灰度面仅为 `breakout_20d AND screen_only`。chat 主 flag 明确设为 `0`：`breakout_20d` 是 automation 模板，不是 chat 自由文本入口；第一阶段不同时扩大到 D3 chat binding。两个消费者共享 task/kind allowlist，因此后续若要开 chat，必须另做 chat 场景验收后再把 chat flag 改为 `1`。

当前审计基线是：仓库 `.env` 只有 `MYFUND_SCREEN_BARRIER_ENABLED=1`，
`/etc/myfund-prod.env` 未定义四个 screen 变量，活动进程也只有该主 flag。该进程启动早于
allowlist 代码部署，必须按旧语义视为**可能广域开启**，不能宣称门禁已关闭。只有完成代码
部署、重启并确认新进程加载后，空 allowlist 才按新语义全关。

## 开前检查

在 `services/myfund` 目录执行：

```bash
git rev-parse HEAD
git status --short
rg -n 'MYFUND_SCREEN_(TASK|KIND)_ALLOWLIST' app/screen_flags.py
stat -c '%y %n' app/screen_flags.py
systemctl show myfund -p MainPID -p ExecMainStartTimestamp
./scripts/screen_canary_check.sh config-files
./scripts/screen_canary_check.sh active-env
./scripts/screen_canary_check.sh health
```

要求：HEAD 至少确认来自约定基线 `27a65f7`；允许已有在途改动，但不得回滚或覆盖。除
健康检查成功外，必须确认进程确实加载 allowlist 新代码：优先使用发布系统的构建版本/
制品摘要证明；没有版本端点时，至少核对代码包含 task/kind allowlist，且
`ExecMainStartTimestamp` 晚于该版本部署完成时间（可用 `screen_flags.py` 最终更新时间辅助
排查）。无法证明时一律按旧广域语义处理，不得触发任务，进入变更窗口重启。配置文件值与
活动进程值要分别记录，避免“文件已改、进程未重启”的误判。

使用现成 JWT 做 API 只读检查：

```bash
export MYFUND_TOKEN='<现有运维 JWT>'
./scripts/screen_canary_check.sh task
./scripts/screen_canary_check.sh runs 10
```

任务 80 应满足：`status=active`、`enabled=true`、`task_type=breakout_20d`、`definition_template_id=breakout_20d`、`execution_kind=screen_only`。

也可以直接执行只读 MySQL 检查。以下加载顺序与 systemd 的两个 EnvironmentFile 一致；命令不会显示密码：

```bash
set -a
source .env
source /etc/myfund-prod.env
set +a
./scripts/screen_canary_check.sh db-task
```

## 开启与触发

1. 用 `sudoedit /etc/myfund-prod.env` 写入“推荐生产配置”四行。不要在两份 env 中写不同灰度目标；若保留 `.env` 的既有主 flag，必须以 `/etc/myfund-prod.env` 为唯一生产覆盖源。
2. 复核待生效文件：

   ```bash
   ./scripts/screen_canary_check.sh config-files
   ```

3. 本批包含 fin-data C2 变更，变更窗口必须按 `fin-data → myfund` 顺序重启；先确认 C2
   健康，再重启消费者并验证它已加载 allowlist 新代码。以下是待执行命令，本次准备工作
   不得代执行：

   ```bash
   sudo systemctl restart fin-data
   systemctl is-active fin-data
   curl -fsS http://127.0.0.1:8000/health

   sudo systemctl restart myfund
   systemctl is-active myfund
   systemctl show myfund -p MainPID -p ExecMainStartTimestamp
   ./scripts/screen_canary_check.sh active-env
   ./scripts/screen_canary_check.sh health
   ```

   `active-env` 必须显示推荐的四个精确值，且新进程启动时间必须晚于本批部署完成时间；
   仅看到环境变量正确但不能确认代码版本，仍不得触发。

4. 触发任务 80。`trigger` 是脚本中唯一会创建业务 run 的命令：

   ```bash
   ./scripts/screen_canary_check.sh trigger
   ```

   应返回 HTTP 202。若返回 409，已有该任务 run 正在执行，不要重复触发。

5. 轮询最近 runs，记录新的 `run_id`，直至不再是 `running`：

   ```bash
   ./scripts/screen_canary_check.sh runs 10
   ```

6. 校验该 run 的冻结产物与观测记录：

   ```bash
   export RUN_ID='<新 run id>'
   ./scripts/screen_canary_check.sh db-run "$RUN_ID"
   ./scripts/screen_canary_check.sh inspect "$RUN_ID"
   ./scripts/screen_canary_check.sh metrics 20
   ```

## 观察点与验证口径

### run 与 typed terminal

- 正常非空筛选：DB `status=success`，manifest 为 `stage_state=screen_only_completed`、`screen_receipt_status=complete`、`final_action=accept`、`terminal_kind=null`。
- 安全空集：`terminal_kind=screen_empty`，允许生成空集报告，但这只能证明 fail-closed，不足以完成名单质量验收，应另选有效交易日重验。
- `terminal_kind=unsupported` 或 `screen_unavailable`、DB `failed`、长时间 `running` 均判灰度失败并回退。
- `metrics` 统计 `runs.jsonl` 中的 status、typed terminal、final_action、fallback/emergency 和 model calls 分布。灰度样本不应出现 fallback/emergency。

### candidate_snapshot 完整性

- 文件固定为 `data/workspaces/<user_id>/automation/80/<run_id>/derived/orchestration/candidate_snapshot.json`。
- 文件 SHA-256 必须同时等于 `manifest.orchestration.candidate_snapshot_sha256` 和 `manifest.files.derived[]` 中对应条目的 `sha256`。
- `candidate_snapshot_ref` 必须是 `automation:<run_id>:derived/orchestration/candidate_snapshot.json`，snapshot 内的 `run_id`、`kind` 必须分别等于新 run 和 `screen_only`。
- `coverage.scanned > 0`；三项 `per_predicate` 全部 `executed=true` 且 `unsupported=false`；有截断时必须满足 `候选数 + truncated_count = matched`，无截断时 `候选数 = matched`。

### 名单质量

- 代码去重；每条候选证据必须同时满足 `close_vs_high >= 1.0`、`volume_ratio > 1.5`、`amplitude_5d <= 10.0`。
- 候选应按 `evidence.volume_ratio` 降序；最终报告表格行数应与冻结候选数一致。
- 报告应明确带有“次日开盘关注”标签。若底层筛选与 hash 均正确但排序或标签失败，归为内容契约失败：不需要紧急关闭已验证的 fail-closed 机制，但不得扩大灰度。

### 禁止 generic partial

以下条件必须同时成立：

- `finalization.method=deterministic_screen`，不得是 `scripts_runner_emergency` 或其他 generic/emergency 成稿；
- `fallback_used=false`、`outcome_status != emergency`；
- `files.children=[]`、`usage_actual.calls=0`，screen_only 不应创建 child 或调用模型；
- 正常非空筛选的 `finalization.action=accept`，不得出现由通用 harness 产生的 `finalize_partial`。

注意：`automation_run.outcome_status=partial` 本身不能直接判定为 generic partial。报告质量 advisory 也会把 outcome 标成 partial；归因必须结合 `finalization.method`、`fallback_used`、`final_action` 和 model calls。run 904 就是这种情况：DB `status=success`、确定性 `accept`、无 fallback/model call，但因报告质量 `warn` 而 `outcome_status=partial`。

## 监控指标

首批建议只手工触发 1 次；通过后保持仅任务 80 灰度，至少观察后续 3 次调度运行。每次记录：

- DB status 与执行时长；目标是无 failed、无超时 running。
- typed terminal 分布；目标是 `unsupported=0`、`screen_unavailable=0`，`screen_empty` 单独复核数据日期。
- `screen_receipt_status` 与 predicate 执行率；目标是 complete 且 100% executed。
- matched、输出候选数、truncated_count；目标是数量守恒，异常突增/归零需与市场和数据源交叉核验。
- snapshot hash 校验失败数；目标为 0。
- fallback/emergency、child 数、model calls；目标均为 0。
- 名单阈值违规、重复、排序错误、报告漏标签；目标均为 0。

聚合命令：

```bash
./scripts/screen_canary_check.sh metrics 20
```

## 通过、待复核与失败判据

灰度通过要求同一非空 run 同时满足：run success、screen receipt complete、typed terminal 为空、snapshot hash/引用正确、三项条件逐条成立、数量守恒、无重复、排序与标签正确、deterministic_screen accept、无 child/model/fallback/emergency。之后 3 次调度样本也不得出现安全性或完整性失败。

`screen_empty` 是安全终态但名单验证证据不足，记为“待复核”，不直接通过；换有效交易日重验。单纯 advisory `outcome_status=partial` 可在确认不是 generic/emergency 后单独登记，不阻断门禁安全性结论，但应进入内容质量遗留。

出现以下任一项立即判失败并回退：目标外 task/kind 被开启；`unsupported`/`screen_unavailable`；hash 或 run/ref 身份不一致；任何谓词未执行；条件不满足的标的进入快照；generic/emergency partial；screen_only 产生 child 或模型调用；服务健康异常。只有排序/标签等展示质量失败时停止扩大灰度并登记缺口，是否关闭当前单任务灰度由值班负责人决定。

## 秒级回退

在 `/etc/myfund-prod.env` 把两个消费者主 flag 都明确设为 `0`，allowlist 可原样保留以便审计：

```dotenv
MYFUND_SCREEN_BARRIER_ENABLED=0
MYFUND_SCREEN_CHAT_BINDING_ENABLED=0
MYFUND_SCREEN_TASK_ALLOWLIST=breakout_20d
MYFUND_SCREEN_KIND_ALLOWLIST=screen_only
```

然后在变更窗口执行：

```bash
sudo systemctl restart myfund
systemctl is-active myfund
./scripts/screen_canary_check.sh active-env
./scripts/screen_canary_check.sh health
```

活动进程显示两个主 flag 均为 `0` 即完成回退。环境变量在进程启动时生效，修改文件但未重启不算回退完成。已经落盘的 run/snapshot 保留作审计，不删除、不改业务库。

## 已知基线与遗留

真实 run 904 可作为机制参考：扫描 5570、命中 124、快照保留 100、截断 24；快照 hash 与 manifest 一致；`deterministic_screen/accept`；无 child、无模型调用、无 fallback。它不能直接替代新配置生效后的灰度 run。

run 904 还暴露两项历史内容缺口：当时快照未按 `volume_ratio` 降序，最终报告没有“次日开盘关注”字样；报告质量为 `warn`（47），从而 DB `outcome_status=partial`。当前 overlay 已加入 sort/labels 运行时处理及独立单测，但旧 run 不能证明修复生效；必须在新代码进程上用新 run 重新验证排序与标签，未通过前不得扩大灰度。
