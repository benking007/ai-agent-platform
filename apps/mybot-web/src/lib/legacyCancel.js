const LIVE_STATES = new Set(['running', 'queued', 'waiting_user']);
const SETTLED_STATES = new Set(['cancelled', 'succeeded', 'failed', 'partial', 'expired']);

function positiveId(value) {
  if (typeof value !== 'string' && typeof value !== 'number') return null;
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

function isV2(run) { return Boolean(run?.turn_plan || run?.turnPlan); }

function newestFirst(a, b) {
  const aTime = Date.parse(a.created_at || ''); const bTime = Date.parse(b.created_at || '');
  if (Number.isFinite(aTime) && Number.isFinite(bTime) && aTime !== bTime) return bTime - aTime;
  return positiveId(b.id) - positiveId(a.id);
}

/** Stop one observed legacy turn, never every queued turn for this Bot. */
export function legacyCancelTarget(runs = [], live = null) {
  const records = (Array.isArray(runs) ? runs : []).filter((run) => run && positiveId(run.id));
  // Terminal records cannot be resurrected by a stale SSE/history duplicate.
  const excluded = new Set(records.filter((run) => isV2(run) || SETTLED_STATES.has(run.status) || run.status === 'completed').map((run) => positiveId(run.id)));
  const liveId = positiveId(live?.runId);
  if (liveId && (isV2(live) || SETTLED_STATES.has(live.status) || live.status === 'completed')) excluded.add(liveId);
  const record = liveId ? records.find((run) => positiveId(run.id) === liveId) : null;
  if (liveId && !excluded.has(liveId) && !isV2(live) && !live.done
    && (!live.status || LIVE_STATES.has(live.status))
    && (!record || LIVE_STATES.has(record.status))) {
    return { id: liveId, answer: typeof live.answer === 'string' ? live.answer : String(record?.answer || '') };
  }
  const eligible = records.filter((run) => !excluded.has(positiveId(run.id)) && ['running', 'queued'].includes(run.status)).sort(newestFirst);
  const selected = eligible.find((run) => run.status === 'running') || eligible.find((run) => run.status === 'queued');
  return selected ? { id: positiveId(selected.id), answer: String(selected.answer || '') } : null;
}

function unconfirmed() {
  return Object.assign(new Error('停止结果尚未确认，请重新核对任务状态。'), { outcomeUnknown: true });
}

/** Transport success is not cancellation: require the exact owner/run receipt. */
export function confirmedLegacyCancellation(response, { botId, runId } = {}) {
  const run = response?.run;
  const expectedBot = positiveId(botId); const expectedRun = positiveId(runId);
  if (!run || !expectedBot || !expectedRun || positiveId(run.id) !== expectedRun
    || positiveId(run.bot_id) !== expectedBot || !SETTLED_STATES.has(run.status)) throw unconfirmed();
  return run;
}

/** A timeout/abort may happen after the server committed; never infer success. */
export function isLegacyCancelUnknown(error) {
  return Boolean(error && (error.outcomeUnknown || error.controlUnconfirmed || error.recoverableNetwork
    || Number(error.status) >= 500 || Number(error.status) === 408 || ['AbortError', 'TimeoutError', 'NetworkError'].includes(error.name)
    || ['ETIMEDOUT', 'ECONNRESET', 'ECONNREFUSED', 'ERR_NETWORK'].includes(error.code)
    || /Load failed|Failed to fetch|NetworkError|Network request failed|The Internet connection appears to be offline|ERR_NETWORK|ECONNRESET|ECONNREFUSED|network error|fetch failed|timed?\s*out/i.test(String(error.message || ''))));
}
