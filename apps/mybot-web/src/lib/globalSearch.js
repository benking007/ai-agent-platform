import { validProductTarget } from './instrumentMentions.js';

export const SEARCH_KINDS = ['bot', 'analysis', 'library', 'product'];

/** A bare code should surface product hits before analysis history. */
export function searchQueryPrefersProducts(query) {
  const text = String(query || '').trim().replace(/\s+/g, '');
  if (!text || text.length > 12) return false;
  return /^(?:\d{5,6}|[A-Za-z]{1,5}(?:[.-][A-Za-z])?|XAUUSD|XAGUSD)$/i.test(text);
}

export function searchResultOrder(query, kind = 'all') {
  if (kind !== 'all') return [kind];
  return searchQueryPrefersProducts(query) ? ['product', 'bot', 'analysis', 'library'] : SEARCH_KINDS;
}

/** Filter changes keep the current hits; only a new query replaces them. */
export function searchRequestKeepsGroups(previousQuery, nextQuery) {
  return String(previousQuery ?? '') === String(nextQuery ?? '');
}

const positiveId = (value) => Number.isSafeInteger(Number(value)) && Number(value) > 0;
export const searchItemKey = (item) => item?.category === 'product' ? JSON.stringify(validProductTarget(item) && [item.type, item.market || '', item.exchange || '', item.symbol || item.code]) : String(item?.id);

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
      if (!item || item.category !== kind || (kind === 'product' ? !validProductTarget(item) || !(positiveId(item.id) || /^product:[A-Z0-9.:_-]{1,100}$/i.test(String(item.id))) : !positiveId(item.id) || !positiveId(item.bot_id))) return false;
      const key = searchItemKey(item);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    }).slice(0, 20);
    const next = Number(raw?.next_offset);
    groups[kind] = { items, hasMore: Boolean(raw?.has_more && Number.isSafeInteger(next) && next > 0 && next <= 10000), nextOffset: next, pending: Boolean(raw?.pending) };
  }
  return groups;
}

export function mergeSearchGroups(previous, incoming, append = false) {
  const next = append ? { ...previous } : {};
  for (const [kind, group] of Object.entries(incoming)) {
    const rows = new Map((append ? previous?.[kind]?.items || [] : []).map((item) => [searchItemKey(item), item]));
    group.items.forEach((item) => rows.set(searchItemKey(item), item));
    next[kind] = { ...group, items: [...rows.values()] };
  }
  return next;
}

export function searchText(language = 'zh') {
  const en = language === 'en';
  return en ? {
    title: 'Search', placeholder: 'Search products by name or code, bots, analysis and library', all: 'All', bot: 'Bots', analysis: 'Analysis', library: 'Library', product: 'Products',
    close: 'Close', back: 'Back to search', loading: 'Searching…', empty: 'No results', recent: 'Recent items', failed: 'Unable to load. Please try again.', retry: 'Retry', more: 'Show more', open: 'Opening…',
  } : {
    title: '搜索', placeholder: '搜索产品名称或代码、机器人、分析、资料库', all: '全部', bot: '机器人', analysis: '分析历史', library: '资料库', product: '产品',
    close: '关闭', back: '返回搜索', loading: '正在搜索…', empty: '没有找到相关内容', recent: '最近内容', failed: '暂时无法加载，请重试。', retry: '重试', more: '查看更多', open: '正在打开…',
  };
}
