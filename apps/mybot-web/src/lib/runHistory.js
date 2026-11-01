import { networkStallError, STREAM_IDLE_MS } from './liveStream.js';

/**
 * 会话尾页：进 bot 先画最新一页，上滑再补更早的页。
 * 缓存只留每个 bot 的最新一页，切换回来先画缓存再静默刷新。
 */

export const TAIL_LIMIT = 30;
export const OLDER_SCROLL_PX = 64;

const tails = new Map();
const tailFetchGen = new Map();

/** Coalesce refreshes, with one bounded request and independently cancellable callers. */
export function createRunPageCoordinator({
  timeoutMs = STREAM_IDLE_MS,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
} = {}) {
  const pending = new Map();
  const abortReason = (signal) => signal.reason || new DOMException('Aborted', 'AbortError');
  return {
    run(key, load, { signal } = {}) {
      if (signal?.aborted) return Promise.reject(abortReason(signal));
      let entry = pending.get(key);
      if (!entry || entry.controller.signal.aborted) {
        const controller = new AbortController();
        entry = { controller, subscribers: new Set(), promise: null, cancel: null };
        const current = entry;
        const interrupted = new Promise((resolve, reject) => {
          current.cancel = (error) => {
            controller.abort(error);
            reject(error);
          };
        });
        const timer = setTimer(() => current.cancel(networkStallError()), timeoutMs);
        const request = Promise.resolve().then(() => {
          if (controller.signal.aborted) throw abortReason(controller.signal);
          return load(controller.signal);
        });
        current.promise = Promise.race([request, interrupted]).finally(() => {
          clearTimer(timer);
          if (pending.get(key) === current) pending.delete(key);
        });
        pending.set(key, current);
      }
      const current = entry;
      return new Promise((resolve, reject) => {
        const subscriber = {};
        current.subscribers.add(subscriber);
        let settled = false;
        const finish = (complete, value) => {
          if (settled) return;
          settled = true;
          signal?.removeEventListener('abort', onAbort);
          current.subscribers.delete(subscriber);
          complete(value);
        };
        const onAbort = () => {
          const reason = abortReason(signal);
          finish(reject, reason);
          if (!current.subscribers.size) current.cancel(reason);
        };
        signal?.addEventListener('abort', onAbort, { once: true });
        current.promise.then((value) => finish(resolve, value), (error) => finish(reject, error));
      });
    },
  };
}

export function mergeRunPages(current, incoming) {
  const byId = new Map();
  for (const run of current || []) {
    if (run == null || run.id == null) continue;
    byId.set(Number(run.id), run);
  }
  for (const run of incoming || []) {
    if (run == null || run.id == null) continue;
    byId.set(Number(run.id), run);
  }
  return [...byId.values()].sort((left, right) => Number(left.id) - Number(right.id));
}

function hasRunText(value) {
  return String(value || '').trim().length > 0;
}

function isInFlight(run) {
  const status = String(run?.status || '').trim().toLowerCase();
  return status === 'running' || status === 'queued';
}

function isTerminal(run) {
  const status = String(run?.status || '').trim().toLowerCase();
  return status === 'succeeded' || status === 'failed' || status === 'partial';
}

function maxRunId(runs) {
  let max = null;
  for (const run of runs || []) {
    if (run == null || run.id == null || run.id === '') continue;
    const id = Number(run.id);
    if (!Number.isFinite(id)) continue;
    if (max == null || id > max) max = id;
  }
  return max;
}

/**
 * 同一条 run 的服务端更新。终态不能被进行中的空页盖回去；
 * 用户句和回答已经在屏幕上时，空白字段也不能把它们抹掉。
 */
export function mergeRunRecord(current, incoming) {
  if (!incoming) return current ? { ...current } : incoming;
  if (!current) return { ...incoming };
  if (isTerminal(current) && isInFlight(incoming)) return { ...current };
  const next = { ...current, ...incoming };
  if (!hasRunText(incoming.user_message) && hasRunText(current.user_message)) {
    next.user_message = current.user_message;
  }
  if (!hasRunText(incoming.answer) && hasRunText(current.answer)) {
    next.answer = current.answer;
  }
  if (!hasRunText(incoming.error) && hasRunText(current.error) && !hasRunText(incoming.answer)) {
    next.error = current.error;
  }
  if (!String(incoming.failure_code || '').trim() && String(current.failure_code || '').trim()) {
    next.failure_code = current.failure_code;
  }
  if (isTerminal(current) && !isTerminal(incoming) && !isInFlight(incoming)) {
    next.status = current.status;
  }
  return next;
}

function mergePreferStable(current, incoming) {
  const byId = new Map();
  for (const run of current || []) {
    if (run == null || run.id == null) continue;
    byId.set(Number(run.id), run);
  }
  for (const run of incoming || []) {
    if (run == null || run.id == null) continue;
    const id = Number(run.id);
    const prev = byId.get(id);
    byId.set(id, prev ? mergeRunRecord(prev, run) : { ...run });
  }
  return [...byId.values()].sort((left, right) => Number(left.id) - Number(right.id));
}

export function prependOlderPage(current, older) {
  return mergeRunPages(older, current);
}

/**
 * 还没往上翻过时，最新一页替换尾部窗口（窗口会随新消息前移）。
 * 已经补过更早的页时合并，避免把已加载的历史丢掉。
 * 同一会话里，更旧或空白的一页不能把屏幕上的回合抹掉，也不能把已落地的回答退回「正在思考」。
 */
export function applyLatestPage(current, latest, hasMore, { preserveOlder = false } = {}) {
  const cur = Array.isArray(current) ? current : [];
  const next = Array.isArray(latest) ? latest : [];
  if (preserveOlder) {
    return {
      runs: mergePreferStable(cur, next),
      hasMore: undefined,
      pagedOlder: true,
    };
  }
  const currentMax = maxRunId(cur);
  const incomingMax = maxRunId(next);
  const staleWindow = currentMax != null && (incomingMax == null || incomingMax < currentMax);
  if (staleWindow) {
    const known = new Set();
    cur.forEach((run) => {
      if (run?.id == null || run.id === '') return;
      known.add(Number(run.id));
    });
    const folded = next.filter((run) => run && known.has(Number(run.id)));
    return {
      runs: mergePreferStable(cur, folded),
      hasMore: undefined,
      pagedOlder: false,
      retainHasMore: true,
    };
  }
  const incomingIds = new Set();
  next.forEach((run) => {
    if (run?.id != null && run.id !== '') incomingIds.add(Number(run.id));
  });
  const extras = cur.filter((run) => {
    if (run?.id == null || run.id === '') return false;
    const id = Number(run.id);
    if (incomingIds.has(id)) return false;
    if (incomingMax != null && id > incomingMax) return true;
    return isInFlight(run);
  });
  const windowRuns = next.map((run) => {
    const local = cur.find((item) => Number(item?.id) === Number(run?.id));
    return local ? mergeRunRecord(local, run) : { ...run };
  });
  return {
    runs: mergePreferStable(windowRuns, extras),
    hasMore: Boolean(hasMore),
    pagedOlder: false,
  };
}

export function reduceRunHistory(state, action) {
  const current = state && Array.isArray(state.runs)
    ? state
    : { runs: [], hasMore: false, botId: null };
  if (!action || !action.type) return current;
  if (action.type === 'reset') {
    const runs = Array.isArray(action.runs) ? action.runs.map((run) => ({ ...run })) : [];
    return {
      runs,
      hasMore: Boolean(action.hasMore),
      botId: action.botId == null ? null : String(action.botId),
    };
  }
  if (
    action.botId != null
    && current.botId != null
    && String(action.botId) !== String(current.botId)
  ) {
    return current;
  }
  if (action.type === 'latest') {
    const applied = applyLatestPage(current.runs, action.runs, action.hasMore, {
      preserveOlder: Boolean(action.preserveOlder),
    });
    return {
      runs: applied.runs,
      hasMore: applied.pagedOlder || applied.retainHasMore
        ? Boolean(current.hasMore)
        : Boolean(applied.hasMore),
      botId: current.botId,
    };
  }
  if (action.type === 'older') {
    return {
      runs: prependOlderPage(current.runs, action.runs),
      hasMore: Boolean(action.hasMore),
      botId: current.botId,
    };
  }
  if (action.type === 'upsert') {
    const run = action.run;
    if (!run || run.id == null) return current;
    return {
      runs: mergeRunPages(current.runs, [run]),
      hasMore: current.hasMore,
      botId: current.botId,
    };
  }
  return current;
}

export function shouldLoadOlder({
  scrollTop = 0,
  hasMore = false,
  loading = false,
  threshold = OLDER_SCROLL_PX,
} = {}) {
  if (!hasMore || loading) return false;
  return Number(scrollTop) <= Number(threshold);
}

export function shouldRequestOlderPage({
  scrollTop = 0,
  previousTop = 0,
  hasMore = false,
  loading = false,
  threshold = OLDER_SCROLL_PX,
} = {}) {
  const movingUp = Number(scrollTop) < Number(previousTop) - 1;
  if (!movingUp) return false;
  return shouldLoadOlder({ scrollTop, hasMore, loading, threshold });
}

export function scrollAnchorAfterPrepend({
  scrollHeight = 0,
  previousHeight = 0,
  previousTop = 0,
} = {}) {
  const delta = Number(scrollHeight) - Number(previousHeight);
  const top = Number(previousTop) + (Number.isFinite(delta) ? delta : 0);
  return top < 0 ? 0 : top;
}

function snapshotRuns(runs) {
  return (Array.isArray(runs) ? runs : []).map((run) => ({ ...run }));
}

export function readRunTail(botId) {
  const hit = tails.get(String(botId));
  if (!hit) return null;
  return {
    runs: snapshotRuns(hit.runs),
    hasMore: Boolean(hit.hasMore),
    fetchedAt: hit.fetchedAt,
  };
}

export function writeRunTail(botId, { runs, hasMore, fetchedAt = Date.now() } = {}) {
  tails.set(String(botId), {
    runs: snapshotRuns(runs),
    hasMore: Boolean(hasMore),
    fetchedAt,
  });
  return readRunTail(botId);
}

export function beginTailFetch(botId) {
  const key = String(botId);
  const next = (tailFetchGen.get(key) || 0) + 1;
  tailFetchGen.set(key, next);
  return next;
}

export function isCurrentTailFetch(botId, token) {
  return tailFetchGen.get(String(botId)) === token;
}

export function clearRunTails() {
  tails.clear();
  tailFetchGen.clear();
}

export function forgetRunTail(botId) {
  const key = String(botId);
  tails.delete(key);
  // An already pending history request must not repopulate the deleted cache.
  beginTailFetch(key);
}
