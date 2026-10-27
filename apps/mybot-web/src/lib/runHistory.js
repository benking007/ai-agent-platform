/**
 * 会话尾页：进 bot 先画最新一页，上滑再补更早的页。
 * 缓存只留每个 bot 的最新一页，切换回来先画缓存再静默刷新。
 */

export const TAIL_LIMIT = 30;
export const OLDER_SCROLL_PX = 64;

const tails = new Map();
const tailFetchGen = new Map();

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

export function prependOlderPage(current, older) {
  return mergeRunPages(older, current);
}

/**
 * 还没往上翻过时，最新一页直接替换（窗口会随新消息前移）。
 * 已经补过更早的页，或更早一页还在路上时，合并进现有列表，避免把已加载的历史丢掉。
 */
export function applyLatestPage(current, latest, hasMore, { preserveOlder = false } = {}) {
  const cur = Array.isArray(current) ? current : [];
  const next = Array.isArray(latest) ? latest : [];
  if (preserveOlder) {
    return {
      runs: mergeRunPages(cur, next),
      hasMore: undefined,
      pagedOlder: true,
    };
  }
  return {
    runs: next.map((run) => ({ ...run })),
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
      hasMore: applied.pagedOlder ? Boolean(current.hasMore) : Boolean(applied.hasMore),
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
