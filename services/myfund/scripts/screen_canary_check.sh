#!/usr/bin/env bash
# breakout_20d 灰度检查工具：除 trigger 子命令外均为只读操作。
set -euo pipefail

SERVICE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BASE_URL="${MYFUND_BASE_URL:-http://127.0.0.1:8010}"
SERVICE_NAME="${MYFUND_SERVICE_NAME:-myfund}"
TASK_ID="${MYFUND_CANARY_TASK_ID:-80}"
EXPECTED_TASK_TYPE="${MYFUND_CANARY_TASK_TYPE:-breakout_20d}"
EXPECTED_TEMPLATE_ID="${MYFUND_CANARY_TEMPLATE_ID:-breakout_20d}"
EXPECTED_KIND="${MYFUND_CANARY_KIND:-screen_only}"
ARTIFACTS_ROOT="${MYFUND_ARTIFACTS_ROOT:-${SERVICE_DIR}/data/workspaces}"
OBSERVABILITY_FILE="${MYFUND_OBSERVABILITY_FILE:-${SERVICE_DIR}/data/observability/runs.jsonl}"
SCREEN_KEYS=(
  MYFUND_SCREEN_BARRIER_ENABLED
  MYFUND_SCREEN_CHAT_BINDING_ENABLED
  MYFUND_SCREEN_TASK_ALLOWLIST
  MYFUND_SCREEN_KIND_ALLOWLIST
)

usage() {
  cat <<'EOF'
用法：scripts/screen_canary_check.sh <command> [args]

只读命令：
  config-files       显示 .env 与 /etc/myfund-prod.env 中的 screen 配置
  active-env         显示当前 myfund 进程实际收到的 screen 配置
  health             检查 /api/health
  task               经 API 检查任务 80（需要 MYFUND_TOKEN）
  runs [limit]       经 API 列出任务 80 最近 runs（需要 MYFUND_TOKEN）
  db-task            经 MySQL SELECT 检查任务 80（需已导出 MYFUND_DB_*）
  db-run <run_id>    经 MySQL SELECT 检查指定 run（需已导出 MYFUND_DB_*）
  inspect <run_id>   校验快照、hash、终态、名单质量与无 generic partial
  metrics [limit]    聚合 runs.jsonl 中任务 80 最近 N 条，默认 20

运维命令（会创建一次业务 run，但不直接写业务库）：
  trigger            POST /api/automations/80/run（需要 MYFUND_TOKEN）

常用环境变量：
  MYFUND_TOKEN, MYFUND_BASE_URL, MYFUND_CANARY_TASK_ID,
  MYFUND_ARTIFACTS_ROOT, MYFUND_OBSERVABILITY_FILE, MYFUND_SERVICE_NAME
EOF
}

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "缺少命令：$1"
}

require_numeric() {
  [[ "$2" =~ ^[0-9]+$ ]] || die "$1 必须是非负整数，实际为：$2"
}

print_screen_file() {
  local file="$1"
  local key value
  printf '[%s]\n' "$file"
  if [[ ! -r "$file" ]]; then
    printf '  <missing or unreadable>\n'
    return
  fi
  for key in "${SCREEN_KEYS[@]}"; do
    if value="$(awk -v wanted="$key" '
      index($0, wanted "=") == 1 {
        found = 1
        value = substr($0, length(wanted) + 2)
      }
      END {
        if (found) print value
        else exit 1
      }
    ' "$file")"; then
      printf '  %s=%s\n' "$key" "$value"
    else
      printf '  %s=<unset>\n' "$key"
    fi
  done
}

config_files() {
  print_screen_file "${SERVICE_DIR}/.env"
  print_screen_file "/etc/myfund-prod.env"
  printf '%s\n' '注：myfund.service 后加载 /etc/myfund-prod.env；同名键以该文件为准。'
}

active_env() {
  require_command systemctl
  local pid env_text key value
  pid="$(systemctl show "$SERVICE_NAME" --property MainPID --value)"
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || die "${SERVICE_NAME}.service 没有活动 MainPID"
  [[ -r "/proc/${pid}/environ" ]] || die "无法读取 /proc/${pid}/environ"
  env_text="$(tr '\0' '\n' < "/proc/${pid}/environ")"
  printf '[%s.service MainPID=%s]\n' "$SERVICE_NAME" "$pid"
  for key in "${SCREEN_KEYS[@]}"; do
    if value="$(printf '%s\n' "$env_text" | awk -F= -v wanted="$key" '
      $1 == wanted {
        found = 1
        print substr($0, length(wanted) + 2)
      }
      END { if (!found) exit 1 }
    ')"; then
      printf '  %s=%s\n' "$key" "$value"
    else
      printf '  %s=<unset>\n' "$key"
    fi
  done
}

require_token() {
  [[ -n "${MYFUND_TOKEN:-}" ]] || die "请先导出 MYFUND_TOKEN"
}

api_request() {
  local method="$1"
  local path="$2"
  require_command curl
  require_token
  curl \
    --fail-with-body \
    --silent \
    --show-error \
    --connect-timeout 5 \
    --max-time 30 \
    --request "$method" \
    --header "Authorization: Bearer ${MYFUND_TOKEN}" \
    "${BASE_URL}${path}"
}

health() {
  require_command curl
  require_command jq
  curl \
    --fail-with-body \
    --silent \
    --show-error \
    --connect-timeout 5 \
    --max-time 10 \
    "${BASE_URL}/api/health" | jq .
}

api_task() {
  require_command jq
  api_request GET "/api/automations/${TASK_ID}" | jq '{
    id,
    name,
    task_type,
    status,
    enabled,
    source,
    template_id,
    definition_template_id: (.definition.template_id // null),
    execution_kind: (.definition.execution_profile.execution_kind // null)
  }'
}

api_runs() {
  local limit="${1:-20}"
  require_numeric limit "$limit"
  (( limit >= 1 && limit <= 200 )) || die "limit 必须在 1..200"
  require_command jq
  api_request GET "/api/automations/runs?task_id=${TASK_ID}&limit=${limit}" | jq '{
    total,
    runs: [.runs[] | {
      id,
      status,
      trigger,
      started_at,
      finished_at,
      outcome_status,
      warning,
      error
    }]
  }'
}

trigger_run() {
  require_command jq
  api_request POST "/api/automations/${TASK_ID}/run" | jq .
}

mysql_read() {
  local sql="$1"
  require_command mysql
  : "${MYFUND_DB_HOST:?请先导出 MYFUND_DB_HOST}"
  : "${MYFUND_DB_USER:?请先导出 MYFUND_DB_USER}"
  : "${MYFUND_DB_PASSWORD:?请先导出 MYFUND_DB_PASSWORD}"
  : "${MYFUND_DB_NAME:?请先导出 MYFUND_DB_NAME}"
  MYSQL_PWD="$MYFUND_DB_PASSWORD" mysql \
    --protocol=TCP \
    --host="$MYFUND_DB_HOST" \
    --port="${MYFUND_DB_PORT:-3306}" \
    --user="$MYFUND_DB_USER" \
    --database="$MYFUND_DB_NAME" \
    --batch \
    --raw \
    --execute="$sql"
}

db_task() {
  local sql
  sql="SELECT id,user_id,name,task_type,status,enabled,source,template_id,JSON_UNQUOTE(JSON_EXTRACT(definition, '$.template_id')) AS definition_template_id,JSON_UNQUOTE(JSON_EXTRACT(definition, '$.execution_profile.execution_kind')) AS execution_kind FROM automation_task WHERE id=${TASK_ID};"
  mysql_read "$sql"
}

db_run() {
  local run_id="${1:-}"
  require_numeric run_id "$run_id"
  local sql
  sql="SELECT id,task_id,user_id,status,started_at,finished_at,outcome_status,warning,error FROM automation_run WHERE id=${run_id} AND task_id=${TASK_ID};"
  mysql_read "$sql"
}

CHECK_FAILURES=0

pass_check() {
  printf 'PASS  %s\n' "$1"
}

fail_check() {
  printf 'FAIL  %s\n' "$1" >&2
  CHECK_FAILURES=$((CHECK_FAILURES + 1))
}

jq_check() {
  local label="$1"
  local filter="$2"
  local file="$3"
  if jq -e "$filter" "$file" >/dev/null; then
    pass_check "$label"
  else
    fail_check "$label"
  fi
}

inspect_run_checks() {
  # 所有检查执行后统一返回失败数，便于一次看到完整验收结果。
  local run_id="$1"
  local manifest="$2"
  local snapshot="$3"
  local finalization="$4"
  local report="$5"
  local expected_ref="automation:${run_id}:derived/orchestration/candidate_snapshot.json"

  if jq -e \
    --arg task_id "$TASK_ID" \
    --arg run_id "$run_id" \
    --arg task_type "$EXPECTED_TASK_TYPE" \
    --arg template_id "$EXPECTED_TEMPLATE_ID" \
    --arg kind "$EXPECTED_KIND" \
    '(.task_id | tostring) == $task_id
      and (.run_id | tostring) == $run_id
      and .task_definition.task_type == $task_type
      and .task_definition.template_id == $template_id
      and .task_definition.execution_profile.execution_kind == $kind' \
    "$manifest" >/dev/null; then
    pass_check "任务身份与 screen_only 灰度目标一致"
  else
    fail_check "任务身份与 screen_only 灰度目标一致"
  fi

  if jq -e \
    --arg expected_ref "$expected_ref" \
    '.orchestration.stage_state == "screen_only_completed"
      and .orchestration.screen_receipt_status == "complete"
      and .orchestration.final_action == "accept"
      and .orchestration.terminal_kind == null
      and .orchestration.candidate_snapshot_ref == $expected_ref
      and (.orchestration.usage_actual.calls // 0) == 0
      and (.files.children | length) == 0' \
    "$manifest" >/dev/null; then
    pass_check "确定性 screen_only 完成，且无 child/model 调用"
  else
    fail_check "确定性 screen_only 完成，且无 child/model 调用"
  fi

  jq_check \
    "finalization 为 deterministic_screen accept，无错误/partial" \
    '.method == "deterministic_screen"
      and .action == "accept"
      and .terminal_kind == null
      and (.errors | length) == 0
      and (.warning // "") == ""' \
    "$finalization"

  if jq -e \
    --arg run_id "$run_id" \
    --arg kind "$EXPECTED_KIND" \
    '(.run_id | tostring) == $run_id
      and .kind == $kind
      and (.candidates | length) > 0
      and (.coverage.scanned // 0) > 0
      and (.coverage.matched // 0) > 0
      and all(.coverage.per_predicate[];
        .executed == true and (.unsupported // false) == false)' \
    "$snapshot" >/dev/null; then
    pass_check "快照非空，所有谓词均完整执行"
  else
    fail_check "快照非空，所有谓词均完整执行"
  fi

  jq_check \
    "候选逐条满足 breakout_20d 三项阈值且无重复代码" \
    '([.candidates[].subject_key] | length) ==
       ([.candidates[].subject_key] | unique | length)
      and all(.candidates[];
        (.evidence.close_vs_high | type) == "number"
        and .evidence.close_vs_high >= 1.0
        and (.evidence.volume_ratio | type) == "number"
        and .evidence.volume_ratio > 1.5
        and (.evidence.amplitude_5d | type) == "number"
        and .evidence.amplitude_5d <= 10.0)' \
    "$snapshot"

  jq_check \
    "候选按 volume_ratio 降序呈现" \
    '[.candidates[].evidence.volume_ratio] as $actual
      | $actual == ($actual | sort | reverse)' \
    "$snapshot"

  jq_check \
    "matched、截断数与快照候选数守恒" \
    '(.candidates | length) as $count
      | if .coverage.truncated
        then $count + (.coverage.truncated_count // 0) == .coverage.matched
        else $count == .coverage.matched
        end' \
    "$snapshot"

  local actual_sha manifest_sha file_sha
  actual_sha="$(sha256sum "$snapshot" | awk '{print $1}')"
  manifest_sha="$(jq -r '.orchestration.candidate_snapshot_sha256 // empty' "$manifest")"
  file_sha="$(jq -r 'first(.files.derived[] | select(.path == "derived/orchestration/candidate_snapshot.json") | .sha256) // empty' "$manifest")"
  if [[ -n "$actual_sha" && "$actual_sha" == "$manifest_sha" && "$actual_sha" == "$file_sha" ]]; then
    pass_check "candidate_snapshot 文件 hash 与 manifest 双重声明一致"
  else
    fail_check "candidate_snapshot 文件 hash 与 manifest 双重声明一致"
  fi

  local candidate_count report_rows
  candidate_count="$(jq -r '.candidates | length' "$snapshot")"
  report_rows="$(grep -Ec '^\| [0-9]+ \|' "$report" || true)"
  if [[ "$report_rows" == "$candidate_count" ]]; then
    pass_check "最终报告名单行数与冻结快照一致"
  else
    fail_check "最终报告名单行数与冻结快照一致"
  fi

  if grep -Fq '次日开盘关注' "$report"; then
    pass_check "最终报告包含“次日开盘关注”标签"
  else
    fail_check "最终报告包含“次日开盘关注”标签"
  fi

  if [[ -r "$OBSERVABILITY_FILE" ]]; then
    local obs
    obs="$(jq -c --arg run_id "$run_id" 'select((.run_id | tostring) == $run_id)' "$OBSERVABILITY_FILE" | tail -n 1)"
    if [[ -n "$obs" ]] && jq -e \
      '.status == "success"
        and .fallback_used == false
        and .final_action == "accept"
        and .outcome_status != "emergency"
        and .orchestration.state == "screen_only_completed"
        and (.usage_breakdown.total.calls // 0) == 0' \
      <<<"$obs" >/dev/null; then
      pass_check "观测记录无 fallback/emergency/generic partial"
    else
      fail_check "观测记录无 fallback/emergency/generic partial"
    fi
  else
    fail_check "可读取 runs.jsonl 观测记录"
  fi

  printf '检查结果：%s 项失败\n' "$CHECK_FAILURES"
  (( CHECK_FAILURES == 0 )) || return 1
}

inspect() {
  local run_id="${1:-}"
  require_numeric run_id "$run_id"
  require_command find
  require_command jq
  require_command sha256sum
  require_command grep

  local -a manifests=()
  local path
  while IFS= read -r -d '' path; do
    manifests+=("$path")
  done < <(
    find "$ARTIFACTS_ROOT" \
      -type f \
      -path "*/automation/${TASK_ID}/${run_id}/manifest.json" \
      -print0
  )
  (( ${#manifests[@]} == 1 )) || die "期望唯一 manifest，实际找到 ${#manifests[@]} 个"

  local manifest="${manifests[0]}"
  local run_root snapshot finalization report
  run_root="$(dirname "$manifest")"
  snapshot="${run_root}/derived/orchestration/candidate_snapshot.json"
  finalization="${run_root}/derived/orchestration/finalization.json"
  report="${run_root}/final/report.md"
  [[ -f "$snapshot" ]] || die "缺少 candidate snapshot：$snapshot"
  [[ -f "$finalization" ]] || die "缺少 finalization：$finalization"
  [[ -f "$report" ]] || die "缺少最终报告：$report"

  printf 'run_root=%s\n' "$run_root"
  jq '{
    run_id,
    task_id,
    stage_state: .orchestration.stage_state,
    receipt_status: .orchestration.screen_receipt_status,
    final_action: .orchestration.final_action,
    terminal_kind: .orchestration.terminal_kind,
    candidate_snapshot_ref: .orchestration.candidate_snapshot_ref,
    candidate_snapshot_sha256: .orchestration.candidate_snapshot_sha256,
    model_calls: .orchestration.usage_actual.calls,
    child_count: (.files.children | length)
  }' "$manifest"
  jq '{
    kind,
    as_of,
    candidates: (.candidates | length),
    scanned: .coverage.scanned,
    matched: .coverage.matched,
    truncated: .coverage.truncated,
    truncated_count: .coverage.truncated_count,
    empty_reason
  }' "$snapshot"

  CHECK_FAILURES=0
  inspect_run_checks "$run_id" "$manifest" "$snapshot" "$finalization" "$report"
}

metrics() {
  local limit="${1:-20}"
  require_numeric limit "$limit"
  (( limit >= 1 )) || die "limit 必须大于 0"
  require_command jq
  [[ -r "$OBSERVABILITY_FILE" ]] || die "无法读取 $OBSERVABILITY_FILE"

  local records
  records="$(
    jq -c --arg task_id "$TASK_ID" \
      'select((.task_id | tostring) == $task_id)' \
      "$OBSERVABILITY_FILE" | tail -n "$limit"
  )"
  [[ -n "$records" ]] || die "未找到 task_id=${TASK_ID} 的观测记录"
  jq -s '{
    sample_size: length,
    status_distribution: (
      group_by(.status // "null")
      | map({key: (.[0].status // "null"), value: length})
      | from_entries
    ),
    typed_terminal_distribution: (
      group_by(.orchestration.terminal_kind // "none")
      | map({
          key: (.[0].orchestration.terminal_kind // "none"),
          value: length
        })
      | from_entries
    ),
    final_action_distribution: (
      group_by(.final_action // "null")
      | map({key: (.[0].final_action // "null"), value: length})
      | from_entries
    ),
    fallback_or_emergency_count: (
      map(select(
        .fallback_used == true
        or .outcome_status == "emergency"
        or ((.orchestration.finalization_method // "") | contains("emergency"))
      )) | length
    ),
    screen_only_completed_count: (
      map(select(.orchestration.state == "screen_only_completed")) | length
    ),
    model_call_count: (
      map(.usage_breakdown.total.calls // 0) | add
    ),
    latest_run_id: (last.run_id)
  }' <<<"$records"
}

require_numeric task_id "$TASK_ID"
command_name="${1:-}"
case "$command_name" in
  config-files)
    config_files
    ;;
  active-env)
    active_env
    ;;
  health)
    health
    ;;
  task)
    api_task
    ;;
  runs)
    api_runs "${2:-20}"
    ;;
  trigger)
    trigger_run
    ;;
  db-task)
    db_task
    ;;
  db-run)
    db_run "${2:-}"
    ;;
  inspect)
    inspect "${2:-}"
    ;;
  metrics)
    metrics "${2:-20}"
    ;;
  help|-h|--help|'')
    usage
    ;;
  *)
    usage >&2
    die "未知 command：$command_name"
    ;;
esac
