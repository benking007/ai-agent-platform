import { translate } from './i18n.js';

const WINDOW_WORD_KEYS = {
  daily: 'workflowNode.windowDaily',
  weekly: 'workflowNode.windowWeekly',
  quarterly: 'workflowNode.windowQuarterly',
  ttm: 'workflowNode.windowTtm',
  latest_quarter: 'workflowNode.windowLatestQuarter',
  realtime: 'workflowNode.windowRealtime',
};

function formatFactorWindowPart(part, language) {
  const value = String(part ?? '').trim();
  if (!value) return value;
  const day = value.match(/^(\d+)d$/i);
  if (day) return translate('workflowNode.windowDay', { n: day[1] }, language);
  const year = value.match(/^(\d+)y$/i);
  if (year) return translate('workflowNode.windowYear', { n: year[1] }, language);
  const key = WINDOW_WORD_KEYS[value.toLowerCase()];
  return key ? translate(key, {}, language) : value;
}

/** Localized display for a factor window token; stored values stay unchanged. */
export function formatFactorWindow(value, language) {
  if (value == null) return '';
  const raw = String(value);
  if (!raw.trim()) return raw;
  return raw.split('/').map((part) => formatFactorWindowPart(part, language)).join(' / ');
}

/** Every whitespace-separated term must match some searchable catalog field. */
export function matchesKeyword(item, query = '') {
  const terms = String(query ?? '').normalize('NFKC').toLowerCase().trim().split(/\s+/).filter(Boolean);
  const fields = [item?.labelZh, item?.labelEn, item?.key, ...(Array.isArray(item?.keywords) ? item.keywords : [])]
    .filter((value) => typeof value === 'string').map((value) => value.normalize('NFKC').toLowerCase());
  return terms.every((term) => fields.some((field) => field.includes(term)));
}

export function searchKeywords(items, query = '', limit = 20) {
  const list = (Array.isArray(items) ? items : []).filter((item) => matchesKeyword(item, query));
  return list.slice(0, limit);
}

export function factorWindows(item) {
  const values = Array.isArray(item?.window) ? item.window : String(item?.window ?? '').split('/');
  return [...new Set(values.map(String).map((value) => value.trim()).filter(Boolean))];
}
