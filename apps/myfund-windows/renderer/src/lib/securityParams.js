/** Security-code picker helpers. Keep this module free of React. */

export const SECURITY_PARAM_NAMES = Object.freeze([
  'symbol', 'symbols', 'ts_code', 'code', 'stock_code', 'codes',
]);

const SECURITY_NAME_SET = new Set(SECURITY_PARAM_NAMES);

export function isSecurityParam(spec) {
  if (!spec || typeof spec !== 'object') return false;
  if (String(spec.format || '').trim().toLowerCase() === 'security') return true;
  return SECURITY_NAME_SET.has(String(spec.name || '').trim().toLowerCase());
}

export function isMultiSecurityParam(spec) {
  if (!isSecurityParam(spec)) return false;
  if (spec.type === 'array') return true;
  return String(spec.name || '').trim().toLowerCase() === 'symbols';
}

export function isAutoMarketParam(spec) {
  if (!spec || typeof spec !== 'object') return false;
  if (String(spec.autoFrom || spec.auto_from || '').trim() === 'symbol') return true;
  return String(spec.name || '').trim().toLowerCase() === 'market';
}

export function parseSecurityCodes(value) {
  if (Array.isArray(value)) return value.map((item) => String(item).trim()).filter(Boolean);
  if (value == null) return [];
  return String(value).split(/[,，\s]+/).map((item) => item.trim()).filter(Boolean);
}

export function addSecurityCodes(current, next, { unique = true } = {}) {
  const result = parseSecurityCodes(current);
  for (const code of parseSecurityCodes(next)) {
    if (!unique || !result.includes(code)) result.push(code);
  }
  return result;
}

export function removeSecurityCode(current, code) {
  const target = String(code || '').trim();
  return parseSecurityCodes(current).filter((item) => item !== target);
}

export function resolveSecurityCode(item) {
  if (item == null) return '';
  if (typeof item === 'string' || typeof item === 'number') return String(item).trim();
  return String(item.ts_code || item.symbol || '').trim();
}

/** `.SH/.SZ/.BJ` → A, `.HK` → HK, letters-only → US. Empty when unknown. */
export function inferMarketFromCode(code) {
  const text = String(code || '').trim();
  if (!text) return '';
  const upper = text.toUpperCase();
  if (['XAUUSD', 'XAGUSD'].includes(upper)) return 'GLOBAL';
  const dotted = upper.match(/\.([A-Z]+)$/);
  if (dotted) {
    const suffix = dotted[1];
    if (suffix === 'SH' || suffix === 'SZ' || suffix === 'BJ') return 'A';
    if (suffix === 'HK') return 'HK';
    if (suffix === 'US') return 'US';
  }
  if (/^(SH|SZ|BJ)\d{6}$/.test(upper)) return 'A';
  if (/^HK\d{1,5}$/.test(upper)) return 'HK';
  if (/^US[A-Z]{1,5}$/.test(upper)) return 'US';
  if (/^[A-Z]{1,5}$/.test(upper) && !/\d/.test(upper)) return 'US';
  return '';
}

export function inferMarketFromSymbols(value) {
  const codes = parseSecurityCodes(value);
  for (let index = codes.length - 1; index >= 0; index -= 1) {
    const market = inferMarketFromCode(codes[index]);
    if (market) return market;
  }
  return '';
}

export function formatSecurityOption(item) {
  const name = String(item?.name || '').trim();
  const code = resolveSecurityCode(item);
  const market = String(item?.market || '').trim();
  return [name, code, market].filter(Boolean).join(' · ');
}

export function normalizeSearchItems(payload) {
  const raw = Array.isArray(payload?.items) ? payload.items
    : Array.isArray(payload) ? payload
      : [];
  const items = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const tsCode = resolveSecurityCode(item);
    if (!tsCode) continue;
    items.push({
      symbol: String(item.symbol || '').trim(),
      ts_code: tsCode,
      name: String(item.name || '').trim(),
      market: String(item.market || '').trim() || inferMarketFromCode(tsCode),
      type: String(item.type || '').trim(),
    });
  }
  return items;
}

export function collectSecurityCodes(form, declared = []) {
  const codes = [];
  for (const spec of declared) {
    if (!isSecurityParam(spec)) continue;
    codes.push(...parseSecurityCodes(form?.[spec.name]));
  }
  return codes;
}

/** Manual override wins; auto only writes when inference succeeds. */
export function nextMarketValue({ inferred, current, manual }) {
  if (manual) return current == null ? '' : current;
  return inferred || current || '';
}

export function linkedMarketUpdate({ form = {}, declared = [], changedName, manual = false } = {}) {
  if (manual) return form;
  const marketSpec = declared.find(isAutoMarketParam);
  if (!marketSpec) return form;
  const changed = declared.find((item) => item?.name === changedName);
  const source = isSecurityParam(changed)
    ? parseSecurityCodes(form?.[changedName])
    : collectSecurityCodes(form, declared);
  const inferred = inferMarketFromSymbols(source);
  const next = nextMarketValue({ inferred, current: form?.[marketSpec.name], manual: false });
  if (!next || form?.[marketSpec.name] === next) return form;
  return { ...form, [marketSpec.name]: next };
}

async function defaultSecuritySearchFetcher(q, limit) {
  const headers = { Accept: 'application/json' };
  try {
    const token = globalThis.localStorage?.getItem('myfund_token');
    if (token) headers.Authorization = `Bearer ${token}`;
  } catch {
    /* ignore storage access */
  }
  const response = await fetch(`/api/search?q=${encodeURIComponent(q)}&limit=${limit}`, { headers });
  if (!response.ok) return { q, source: '', items: [], count: 0 };
  return response.json();
}

export async function searchSecurities(q, limit = 10, fetcher = defaultSecuritySearchFetcher) {
  const query = String(q || '').trim();
  if (!query) return { q: '', source: '', items: [], count: 0 };
  try {
    const data = await fetcher(query, limit);
    const items = normalizeSearchItems(data);
    return {
      q: data?.q ?? query,
      source: data?.source ?? '',
      items,
      count: Number.isFinite(Number(data?.count)) ? Number(data.count) : items.length,
    };
  } catch {
    return { q: query, source: '', items: [], count: 0 };
  }
}
