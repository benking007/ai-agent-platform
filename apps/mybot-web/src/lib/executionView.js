import { isTurnPlanTerminal } from './turnPlan.js';

const PENDING_PHASES = new Set(['planning', 'running', 'finalizing', 'paused', 'waiting_user', 'queued']);
const LEGACY_PENDING = new Set(['running', 'queued', 'waiting_user']);

/** The modal belongs to the visible chat column, not to the whole app window. */
export function executionRegion(rect, viewport = {}) {
  const width = Number.isFinite(viewport.width) ? Math.max(0, viewport.width) : 0;
  const height = Number.isFinite(viewport.height) ? Math.max(0, viewport.height) : 0;
  const fallback = { left: 0, top: 0, width, height };
  if (!rect || ![rect.left, rect.top, rect.width, rect.height].every(Number.isFinite)
    || rect.width <= 0 || rect.height <= 0) return fallback;
  const left = Math.min(width, Math.max(0, rect.left));
  const top = Math.min(height, Math.max(0, rect.top));
  const right = Math.min(width, Math.max(0, rect.left + rect.width));
  const bottom = Math.min(height, Math.max(0, rect.top + rect.height));
  return { left, top, width: Math.max(0, right - left), height: Math.max(0, bottom - top) };
}

function planOf(turn) {
  return turn?.plan || turn?.turn_plan || turn?.run?.turn_plan || null;
}

function runOf(turn) {
  return turn?.run || turn || {};
}

function isPendingTurn(turn) {
  const plan = planOf(turn);
  return plan ? !isTurnPlanTerminal(plan) && PENDING_PHASES.has(plan.phase) : LEGACY_PENDING.has(runOf(turn).status);
}

/** Waiting/queued turns stay reachable, but the launcher animation is independent. */
export function isExecutionPending(plan, runs = [], pending = false) {
  if (pending) return true;
  if (plan && !isTurnPlanTerminal(plan) && PENDING_PHASES.has(plan.phase)) return true;
  return (Array.isArray(runs) ? runs : []).some(isPendingTurn);
}

function turnId(turn) {
  const value = runOf(turn).id ?? planOf(turn)?.run_id;
  return value == null ? null : String(value);
}

function timestamp(turn) {
  const value = runOf(turn).created_at ?? planOf(turn)?.created_at;
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  const parsed = typeof value === 'string' && value.trim() ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
}

function newestFirst(a, b) {
  const aTime = timestamp(a); const bTime = timestamp(b);
  if (aTime !== null && bTime !== null && aTime !== bTime) return bTime - aTime;
  const aId = Number(turnId(a)); const bId = Number(turnId(b));
  if (Number.isFinite(aId) && Number.isFinite(bId) && aId !== bId) return bId - aId;
  return String(turnId(b) || '').localeCompare(String(turnId(a) || ''));
}

function uniqueTurns(turns) {
  const unique = new Map();
  for (const turn of Array.isArray(turns) ? turns : []) {
    if (!turn || typeof turn !== 'object') continue;
    const id = turnId(turn);
    if (id === null) continue;
    const previous = unique.get(id);
    if (previous) {
      const currentPlan = planOf(previous); const candidatePlan = planOf(turn);
      // A duplicate poll entry must not replace a newer authoritative plan.
      if (currentPlan && !candidatePlan) continue;
      if (currentPlan && candidatePlan) {
        const fields = ['goal_revision', 'plan_version', 'task_state_version', 'seq'];
        const firstDifference = fields.find((key) => Number(currentPlan[key] || 0) !== Number(candidatePlan[key] || 0));
        if (firstDifference && Number(currentPlan[firstDifference] || 0) > Number(candidatePlan[firstDifference] || 0)) continue;
      }
    }
    unique.set(id, turn);
  }
  return [...unique.values()];
}

/** History never contains the active/queued work, even while its answer is empty. */
export function executionHistoryTurns(turns = []) {
  return uniqueTurns(turns).filter((turn) => {
    const plan = planOf(turn);
    if (plan) return isTurnPlanTerminal(plan);
    const status = runOf(turn).status;
    return Boolean(status) && !LEGACY_PENDING.has(status);
  }).sort(newestFirst);
}

/** An explicitly opened history item wins; otherwise prefer work over history. */
export function currentExecutionTurn(turns = [], { currentRunId, liveRunId, initialRunId } = {}) {
  const unique = uniqueTurns(turns);
  for (const id of [initialRunId, currentRunId, liveRunId]) {
    if (id == null || id === '') continue;
    const selected = unique.find((turn) => turnId(turn) === String(id));
    if (selected) return selected;
  }
  const pending = unique.filter(isPendingTurn).sort(newestFirst);
  return pending.find((turn) => ['planning', 'running', 'finalizing'].includes(planOf(turn)?.phase || runOf(turn).status))
    || pending.find((turn) => (planOf(turn)?.phase || runOf(turn).status) !== 'queued')
    || pending[0] || executionHistoryTurns(unique)[0] || null;
}
