/** One server-owned plan per run. Never infer completion from tool counts. */

const TASK_STATES = new Set(['pending', 'in_progress', 'running', 'completed', 'done', 'blocked', 'waiting_user', 'failed', 'not_applicable', 'cancelled', 'interrupted']);
const TERMINAL = new Set(['completed', 'partial', 'failed', 'cancelled', 'expired']);

function integer(value, fallback = 0) {
  const number = Number(value);
  return Number.isSafeInteger(number) && number >= 0 ? number : fallback;
}

export function normalizeTurnPlan(payload, { botId, runId } = {}) {
  const raw = payload?.plan ?? payload?.turn_plan ?? payload;
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const id = integer(raw.run_id || String(raw.turn_id || '').replace(/^run:/, ''));
  if (!id || (runId != null && String(id) !== String(runId))) return null;
  const ownerBot = raw.bot_id ?? botId;
  if (ownerBot == null || (botId != null && String(ownerBot) !== String(botId))) return null;
  const version = integer(raw.plan_version);
  const goal = integer(raw.goal_revision, 1);
  if (!version || !goal || !Array.isArray(raw.tasks)) return null;
  const ids = new Set();
  const tasks = [];
  for (const task of raw.tasks) {
    if (!task || typeof task !== 'object') return null;
    const taskId = String(task.task_id || '').trim();
    if (!taskId || ids.has(taskId)) return null;
    ids.add(taskId);
    tasks.push({ ...task, task_id: taskId, title: String(task.title || taskId), status: TASK_STATES.has(task.status) ? task.status : 'unknown' });
  }
  return {
    ...raw,
    run_id: id,
    bot_id: String(ownerBot),
    turn_id: String(raw.turn_id || `run:${id}`),
    plan_version: version,
    goal_revision: goal,
    task_state_version: integer(raw.task_state_version),
    seq: integer(raw.seq),
    phase: String(raw.phase || ''),
    outcome: String(raw.outcome || ''),
    tasks,
  };
}

export function isTurnPlanTerminal(plan) {
  return Boolean(plan && (TERMINAL.has(plan.outcome) || TERMINAL.has(plan.phase)));
}

/** Only observed execution moves; queued/waiting work is not execution. */
export function isExecutionRunning(plan, runs = []) {
  if (plan) return !isTurnPlanTerminal(plan) && ['planning', 'running', 'finalizing'].includes(plan.phase);
  return runs.some((run) => run.turn_plan ? isExecutionRunning(run.turn_plan) : run.status === 'running');
}

export function mergeTurnPlan(previous, candidate, scope = {}) {
  const next = normalizeTurnPlan(candidate, scope);
  if (!next) return previous || null;
  if (!previous) return next;
  if (String(previous.run_id) !== String(next.run_id) || String(previous.bot_id) !== String(next.bot_id)) return previous;
  if (next.goal_revision < previous.goal_revision || next.plan_version < previous.plan_version) return previous;
  if (next.goal_revision === previous.goal_revision && next.plan_version === previous.plan_version) {
    if (next.task_state_version < previous.task_state_version) return previous;
    if (next.task_state_version === previous.task_state_version && next.seq <= previous.seq) return previous;
  }
  // Late polling/SSE may not resurrect an immutable terminal run.
  if (isTurnPlanTerminal(previous) && !isTurnPlanTerminal(next)) return previous;
  return next;
}

export function emptyTurnPlans(botId = null) {
  return { botId: botId == null ? null : String(botId), byRun: {} };
}

export function reduceTurnPlans(state, action) {
  if (action?.type === 'reset') return emptyTurnPlans(action.botId);
  const current = state || emptyTurnPlans(action?.botId);
  if (action?.botId == null || String(current.botId) !== String(action.botId)) return current;
  const plan = normalizeTurnPlan(action.plan, { botId: current.botId, runId: action.runId });
  if (!plan) return current;
  const previous = current.byRun[plan.run_id];
  const next = mergeTurnPlan(previous, plan, { botId: current.botId });
  if (next === previous) return current;
  return { ...current, byRun: { ...current.byRun, [plan.run_id]: next } };
}

export function planForRun(run, plans, botId) {
  const stored = String(plans?.botId) === String(botId) ? plans?.byRun?.[run?.id] : null;
  return mergeTurnPlan(stored, run?.turn_plan, { botId, runId: run?.id });
}

export function addTurnPlanItems(items, runs, plans, botId) {
  const byId = new Map((Array.isArray(runs) ? runs : []).map((run) => [Number(run.id), planForRun(run, plans, botId)]));
  const seen = new Set();
  const result = [];
  for (const item of Array.isArray(items) ? items : []) {
    const runId = Number(item.runId);
    const plan = byId.get(runId);
    if (plan && !seen.has(runId) && item.role !== 'user') {
      result.push({ role: 'turn_plan', runId, plan });
      seen.add(runId);
    }
    if (item.role !== 'status' || !plan) result.push(item);
    if (plan && !seen.has(runId) && item.role === 'user') {
      result.push({ role: 'turn_plan', runId, plan });
      seen.add(runId);
    }
  }
  // Empty/pending background turns still have one authoritative plan card.
  for (const [runId, plan] of byId) {
    if (plan && !seen.has(runId)) result.push({ role: 'turn_plan', runId, plan });
  }
  return result;
}

export function turnPlanProgress(plan) {
  const tasks = Array.isArray(plan?.tasks) ? plan.tasks : [];
  return {
    completed: tasks.filter((task) => task.status === 'completed' || task.status === 'done').length,
    total: tasks.length,
    blocked: tasks.filter((task) => ['blocked', 'failed', 'waiting_user', 'interrupted'].includes(task.status)).length,
  };
}

export function activeTurnPlan(runs, plans, botId) {
  const active = (Array.isArray(runs) ? runs : [])
    .map((run) => planForRun(run, plans, botId))
    .filter((plan) => plan && !isTurnPlanTerminal(plan));
  return active.find((plan) => !['queued', 'paused', 'waiting_user'].includes(plan.phase))
    || active.find((plan) => ['paused', 'waiting_user'].includes(plan.phase)) || active[0] || null;
}

export function turnControlRequest(action, plan, text, clientRequestId) {
  if (!['pause', 'resume', 'steer', 'cancel'].includes(action)) throw new Error('不支持的回合操作');
  const body = { action, expected_plan_version: plan.plan_version, goal_revision: plan.goal_revision, client_request_id: clientRequestId };
  if (action === 'steer') {
    const value = String(text || '').trim();
    if (!value) throw new Error('请填写要补充的内容');
    body.text = value;
  }
  return body;
}

/** A 200 transport response alone is not a usable server acknowledgement. */
export function confirmedTurnControlPlan(response, requestedPlan) {
  const plan = normalizeTurnPlan(response?.plan, { botId: requestedPlan?.bot_id, runId: requestedPlan?.run_id });
  if (!plan) throw Object.assign(new Error('操作结果尚未确认：服务器未返回可核对的工作计划'), { controlUnconfirmed: true });
  return plan;
}

/** A server failure may occur after commit. Replay the same request ID/body. */
export function turnControlOutcomeUnknown(error) {
  return Boolean(error?.controlUnconfirmed || error?.recoverableNetwork || Number(error?.status) >= 500);
}
