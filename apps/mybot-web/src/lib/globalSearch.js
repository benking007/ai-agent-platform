export const SEARCH_KINDS = ['bot', 'analysis', 'library', 'product'];
const positiveId = (value) => Number.isSafeInteger(Number(value)) && Number(value) > 0;

export function searchFocusTarget(previous, candidates = [], viewport = {}) {
  const visible = (node) => {
    if (!node?.isConnected || node.tagName === 'BODY' || node.closest('[inert], .global-search-shade, [data-feature-overlay]') || !node.getClientRects().length) return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && rect.right > 0 && rect.bottom > 0 && rect.left < (viewport.width || Infinity) && rect.top < (viewport.height || Infinity);
  };
  return [previous, ...candidates].find(visible) || null;
}

/** Accept only actionable server identities, never arbitrary URLs/routes. */
export function searchPage(data, expectedKind = 'all') {
  const groups = {};
  for (const kind of expectedKind === 'all' ? SEARCH_KINDS : [expectedKind]) {
    if (!SEARCH_KINDS.includes(kind)) continue;
    const raw = data?.groups?.[kind];
    const seen = new Set();
    const items = (Array.isArray(raw?.items) ? raw.items : []).filter((item) => {
      if (!item || item.category !== kind || !positiveId(item.id) || (kind !== 'product' && !positiveId(item.bot_id))) return false;
      if (seen.has(Number(item.id))) return false;
      seen.add(Number(item.id));
      return true;
    }).slice(0, 20);
    const next = Number(raw?.next_offset);
    groups[kind] = { items, hasMore: Boolean(raw?.has_more && Number.isSafeInteger(next) && next > 0 && next <= 10000), nextOffset: next };
  }
  return groups;
}

export function mergeSearchGroups(previous, incoming, append = false) {
  const next = append ? { ...previous } : {};
  for (const [kind, group] of Object.entries(incoming)) {
    const rows = new Map((append ? previous?.[kind]?.items || [] : []).map((item) => [Number(item.id), item]));
    group.items.forEach((item) => rows.set(Number(item.id), item));
    next[kind] = { ...group, items: [...rows.values()] };
  }
  return next;
}

export function searchText(language = 'zh') {
  const en = language === 'en';
  return en ? {
    title: 'Search', placeholder: 'Search bots, analysis, library and watchlist', all: 'All', bot: 'Bots', analysis: 'Analysis', library: 'Library', product: 'Watchlist',
    close: 'Close', back: 'Back to search', loading: 'Searching…', empty: 'No results', recent: 'Recent items', failed: 'Unable to load. Please try again.', retry: 'Retry', more: 'Show more', open: 'Opening…',
  } : {
    title: '搜索', placeholder: '搜索机器人、分析历史、资料库、自选产品', all: '全部', bot: '机器人', analysis: '分析历史', library: '资料库', product: '自选产品',
    close: '关闭', back: '返回搜索', loading: '正在搜索…', empty: '没有找到相关内容', recent: '最近内容', failed: '暂时无法加载，请重试。', retry: '重试', more: '查看更多', open: '正在打开…',
  };
}
