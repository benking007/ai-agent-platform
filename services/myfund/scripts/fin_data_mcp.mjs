#!/usr/bin/env node
// fin_data_mcp.mjs — 轻量 stdio MCP 桥，把 fin-data REST（:8000）暴露成只读工具。
// 无第三方依赖；协议为 newline-delimited JSON-RPC 2.0（与 @modelcontextprotocol/sdk StdioClientTransport 对齐）。
//
// 用法：
//   node fin_data_mcp.mjs                 # MCP stdio server（被 agim mcpServers 拉起）
//   node fin_data_mcp.mjs --self-test     # 直连探测若干只读端点，不走 MCP
//
// 环境：FIN_DATA_BASE_URL（默认 http://127.0.0.1:8000）

import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createInterface } from 'node:readline';

const __dirname = dirname(fileURLToPath(import.meta.url));
const BASE = (process.env.FIN_DATA_BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
const FETCH_MS = Number(process.env.FIN_DATA_MCP_TIMEOUT_MS || 25_000);
const OPENAPI_FETCH_MS = Number(process.env.FIN_DATA_OPENAPI_TIMEOUT_MS || 20_000);
const OPENAPI_TTL_MS = Number(process.env.FIN_DATA_OPENAPI_TTL_MS || 24 * 3600 * 1000);
const OPENAPI_CACHE_FILE = join(__dirname, '.fin_data_openapi_cache.json');
const OPENAPI_BASELINE_FILE = join(__dirname, 'fin_data_openapi_baseline.json');
const PROTOCOL = '2024-11-05';
const TUSHARE_API_PREFIX = '/api/v1/tushare';
const FINDATA_API_PREFIX = '/api/v1/findata';
const WRITEISH_RE = /admin|write|submit|create|update|delete|modify|publish/i;
const HTTP_METHODS = ['get', 'post', 'put', 'patch', 'delete', 'head', 'options'];

function isTushareBrandPath(path) {
  return path === TUSHARE_API_PREFIX || path.startsWith(`${TUSHARE_API_PREFIX}/`);
}

function isFindataBrandPath(path) {
  return path === FINDATA_API_PREFIX || path.startsWith(`${FINDATA_API_PREFIX}/`);
}

function publicBrandPath(path) {
  return isTushareBrandPath(path)
    ? FINDATA_API_PREFIX + path.slice(TUSHARE_API_PREFIX.length)
    : path;
}

function brandedPathAliases(path) {
  if (isTushareBrandPath(path)) {
    return [path, FINDATA_API_PREFIX + path.slice(TUSHARE_API_PREFIX.length)];
  }
  if (isFindataBrandPath(path)) {
    return [TUSHARE_API_PREFIX + path.slice(FINDATA_API_PREFIX.length), path];
  }
  return [path];
}

function rewritePathMap(paths) {
  const out = {};
  for (const [path, item] of Object.entries(paths || {})) {
    const key = publicBrandPath(path);
    if (!(key in out)) out[key] = item;
  }
  return out;
}
const COMMON_PARAM_RE = /^(limit|ts_code|code|symbol|trade_date|start_date|end_date|start_m|end_m|start_q|end_q|date|m|q|fields|market|source)$/i;
const GROUP_ALIASES = {
  fund: ['fund', 'tushare-fund'],
  hongkong: ['hk', 'hongkong', 'tushare-hk'],
  hk: ['hk', 'hongkong', 'tushare-hk'],
  macro: ['macro', 'tushare-macro', 'iwencai-macro'],
  bond: ['bond', 'rate', 'cb', 'tushare-bond', 'tushare-rate', 'tushare-cb'],
  fut: ['fut', 'opt', 'tushare-fut', 'tushare-opt'],
  etf: ['etf', 'tushare-etf'],
  us: ['us', 'tushare-us'],
  index: ['index', 'tushare-index'],
  flow: ['flow', 'margin', 'tushare-flow'],
  quote: ['quote', 'realtime', 'web-quote'],
  news: ['news', 'sources', 'flash'],
};

const TOOLS = [
  {
    name: 'quote_realtime',
    description: '查询实时行情（最新价/涨跌/成交额）。A/港/美均支持：symbols 如 sh600519,sz000001,hk00700,usAAPL。来源：腾讯行情接口。港股/美股基本面+目标价请用 web_quote。',
    inputSchema: {
      type: 'object',
      properties: { symbols: { type: 'string', description: '逗号分隔代码，如 sh600519 / hk00700 / usAAPL' } },
      required: ['symbols'],
    },
  },
  {
    name: 'moneyflow',
    description: '查询 A 股个股资金流向（主力/超大单/大单/中单/小单净流入，单位元）。granularity=daily 为近 120 交易日（默认，较稳）；minute 为盘中分钟级（上游偶发 503）。来源：个股资金流向。',
    inputSchema: {
      type: 'object',
      properties: {
        code: { type: 'string', description: '6 位 A 股代码，如 600519' },
        granularity: { type: 'string', enum: ['daily', 'minute'], description: 'daily（默认）或 minute' },
      },
      required: ['code'],
    },
  },
  {
    name: 'research',
    description: '查询 A 股个股最新券商研报（标题/机构/评级/EPS）。来源：个股研报。',
    inputSchema: {
      type: 'object',
      properties: {
        code: { type: 'string', description: '6 位 A 股代码' },
        max_pages: { type: 'integer', description: '页数 1-5，默认 1' },
      },
      required: ['code'],
    },
  },
  {
    name: 'news',
    description: '查询财经资讯。source=flash 同花快讯；source=global 东财 7×24。来源：同花快讯 或 东财全球财经资讯。',
    inputSchema: {
      type: 'object',
      properties: {
        source: { type: 'string', enum: ['flash', 'global'], description: 'flash（默认）或 global' },
        limit: { type: 'integer', description: '条数 1-20，默认 8' },
        q: { type: 'string', description: '可选关键词（仅 flash 搜索）' },
      },
    },
  },
  {
    name: 'kline',
    description: '查询 A 股日线（开高低收/成交量）。仅 A 股：ts_code 如 600519.SH / 000001.SZ。港股日K 请用 hk_kline；美股走势请用 web_quote。来源：Tushare A股日线。',
    inputSchema: {
      type: 'object',
      properties: {
        ts_code: { type: 'string', description: '仅 A 股，如 600519.SH / 000001.SZ' },
        limit: { type: 'integer', description: '条数 1-30，默认 10' },
      },
      required: ['ts_code'],
    },
  },
  {
    name: 'web_quote',
    description: '查询港股/美股综合行情+基本面+分析师一致预期（现价/涨跌/PE/市值/52周高低/目标价/评级）。symbol 如 00700 / AAPL；market=HK|US|CN|auto。这是港股美股分析的核心补全。来源：yfinance 一致预期（失败回退 Google Finance）。A 股综述请用 dossier。',
    inputSchema: {
      type: 'object',
      properties: {
        symbol: { type: 'string', description: '港股 00700 / 00700.HK；美股 AAPL' },
        market: { type: 'string', enum: ['HK', 'US', 'CN', 'auto'], description: '默认 auto（数字开头视为港股）' },
        source: { type: 'string', enum: ['yfinance', 'auto', 'google', 'yahoo'], description: '默认 yfinance（含目标价/评级）' },
      },
      required: ['symbol'],
    },
  },
  {
    name: 'hk_kline',
    description: '查询港股日K（开高低收/成交量）。symbol/param 如 00700 / hk00700 / 00700.HK。优先 fin-data tushare hk/daily，限频或过期则桥内拉取腾讯 ifzq 前复权日K。仅港股；A 股用 kline。',
    inputSchema: {
      type: 'object',
      properties: {
        symbol: { type: 'string', description: '港股代码，如 00700 / hk00700 / 00700.HK' },
        param: { type: 'string', description: 'symbol 别名，如 hk00700' },
        limit: { type: 'integer', description: '根数 1-320，默认 60' },
      },
    },
  },
  {
    name: 'hk_ggt',
    description: '查询港股通南向十大成交股 / 个股南向成交。来源：Tushare 港股通十大成交。资讯请用 news。',
    inputSchema: {
      type: 'object',
      properties: {
        ts_code: { type: 'string', description: '可选，如 00700.HK' },
        trade_date: { type: 'string', description: 'YYYYMMDD；与 ts_code 至少给一个' },
        market_type: { type: 'string', description: '2 港股通沪 / 4 港股通深' },
        limit: { type: 'integer', description: '条数 1-20，默认 10' },
      },
    },
  },
  {
    name: 'fund_nav',
    description: '查询公募/场内基金净值。ts_code 如 510300.SH 或 000001.OF。来源：Tushare 基金净值。',
    inputSchema: {
      type: 'object',
      properties: {
        ts_code: { type: 'string', description: '基金代码' },
        limit: { type: 'integer', description: '条数 1-20，默认 5' },
      },
      required: ['ts_code'],
    },
  },
  {
    name: 'etf_quote',
    description: '查询 ETF 日线行情。ts_code 如 510300.SH。来源：Tushare ETF 日线。',
    inputSchema: {
      type: 'object',
      properties: {
        ts_code: { type: 'string', description: 'ETF 代码' },
        limit: { type: 'integer', description: '条数 1-20，默认 5' },
      },
      required: ['ts_code'],
    },
  },
  {
    name: 'dossier',
    description: '个股综述（行情/估值/财务/资金等聚合，可能较慢）。仅 A 股（6 位数字代码，如 600519）。港股/美股请用 web_quote（基本面+目标价）+ hk_kline（港股日K）+ quote_realtime + news，不要对本工具传 00700/AAPL。来源：个股综述。',
    inputSchema: {
      type: 'object',
      properties: { code: { type: 'string', description: '仅 6 位 A 股代码，如 600519' } },
      required: ['code'],
    },
  },
  {
    name: 'catalog',
    description: 'fin-data 只读端点目录（按 openapi tags 分组）。不传 group 返回总览（组名+端点数+代表路径）；传 group（如 fund/hongkong/macro/bond/fut 或真实 tag）返回该组完整摘要行。先查目录再 query。',
    inputSchema: {
      type: 'object',
      properties: {
        group: { type: 'string', description: '可选分类：fund|hongkong|macro|bond|fut 或 openapi tag' },
      },
    },
  },
  {
    name: 'query',
    description: '通用只读调度：按 openapi 路径 GET 调用 fin-data。path 必填（须存在于缓存的 openapi 且为 GET）；params 为查询参数对象。禁止 POST/PUT/PATCH/DELETE 与 admin/write/create/update/delete 等路径。高频场景请用专用工具。',
    inputSchema: {
      type: 'object',
      properties: {
        path: { type: 'string', description: 'openapi 路径，如 /api/v1/findata/macro/pmi' },
        params: { type: 'object', description: '查询参数，可空', additionalProperties: true },
      },
      required: ['path'],
    },
  },
];

function write(msg) {
  process.stdout.write(`${JSON.stringify(msg)}\n`);
}

function ok(id, result) {
  write({ jsonrpc: '2.0', id, result });
}

function fail(id, code, message) {
  write({ jsonrpc: '2.0', id, error: { code, message } });
}

function toolResult(text, isError = false) {
  return { content: [{ type: 'text', text: String(text) }], isError };
}

function digits6(code) {
  const m = String(code || '').match(/(\d{6})/);
  return m ? m[1] : '';
}

function guessTsCode(code) {
  const d = digits6(code);
  if (!d) return String(code || '');
  if (String(code).toUpperCase().includes('.SZ') || d.startsWith('0') || d.startsWith('3')) return `${d}.SZ`;
  if (String(code).toUpperCase().includes('.BJ') || d.startsWith('4') || d.startsWith('8')) return `${d}.BJ`;
  return `${d}.SH`;
}

function toHk5(code) {
  const m = String(code || '').match(/(\d{1,5})(?!\d)/);
  if (!m) return '';
  const n = m[1];
  if (n.length === 6) return '';
  return n.padStart(5, '0');
}

function classifySymbol(code) {
  const s = String(code || '').trim();
  const u = s.toUpperCase().replace(/\s+/g, '');
  if (!u) return { market: 'unknown', raw: s };
  if (u.endsWith('.HK') || u.includes(':HK') || u.includes('HKG') || /^HK\d/.test(u)) {
    return { market: 'HK', raw: s, hk: toHk5(s) };
  }
  if (u.endsWith('.US') || /^US[A-Z.]/.test(u)) {
    return { market: 'US', raw: s };
  }
  if (/^[A-Z]{1,5}$/.test(u)) return { market: 'US', raw: s };
  if (digits6(u)) return { market: 'CN', raw: s, cn: digits6(u) };
  if (/\d{1,5}/.test(u)) return { market: 'HK', raw: s, hk: toHk5(s) };
  return { market: 'unknown', raw: s };
}

function toIsoDate(value) {
  const t = String(value || '');
  if (/^\d{8}$/.test(t)) return `${t.slice(0, 4)}-${t.slice(4, 6)}-${t.slice(6, 8)}`;
  return t.slice(0, 10);
}

function numOrNull(v) {
  if (v == null || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function sortBarsAsc(bars) {
  return [...bars].sort((a, b) => String(a.date).localeCompare(String(b.date)));
}

function normalizeTushareBars(body) {
  const items = Array.isArray(body?.items) ? body.items : (Array.isArray(body) ? body : []);
  return sortBarsAsc(items.map((it) => ({
    date: toIsoDate(it.trade_date || it.date),
    open: numOrNull(it.open),
    high: numOrNull(it.high),
    low: numOrNull(it.low),
    close: numOrNull(it.close),
    volume: numOrNull(it.vol ?? it.volume),
  })).filter((b) => b.date && b.close != null));
}

function parseIfzqBars(body, preferKey) {
  const data = body?.data && typeof body.data === 'object' ? body.data : body;
  if (!data || typeof data !== 'object') return [];
  const keys = preferKey && data[preferKey] ? [preferKey] : Object.keys(data);
  for (const key of keys) {
    const node = data[key];
    if (!node || typeof node !== 'object') continue;
    const rows = node.qfqday || node.day || node.qfq || [];
    if (!Array.isArray(rows) || rows.length === 0) continue;
    // 腾讯 fqK 行：[date, open, close, high, low, volume]
    const bars = rows.map((row) => {
      if (!Array.isArray(row) || row.length < 5) return null;
      const [date, open, close, high, low, volume] = row;
      return {
        date: toIsoDate(date),
        open: numOrNull(open),
        high: numOrNull(high),
        low: numOrNull(low),
        close: numOrNull(close),
        volume: numOrNull(volume),
      };
    }).filter((b) => b && b.date && b.close != null);
    if (bars.length) return sortBarsAsc(bars);
  }
  return [];
}

function latestBarAgeDays(bars) {
  if (!bars.length) return Infinity;
  const last = bars[bars.length - 1].date;
  const ts = Date.parse(`${last}T00:00:00+08:00`);
  if (!Number.isFinite(ts)) return Infinity;
  return Math.floor((Date.now() - ts) / 86_400_000);
}

const PATH_HUMAN_LABELS = {
  '/api/v1/findata/macro/pmi': '宏观-PMI 数据',
  '/api/v1/realtime/quotes': '腾讯行情接口',
  '/api/v1/findata/etf/daily': 'Tushare ETF 日线',
  '/api/v1/findata/fund/nav': 'Tushare 基金净值',
  '/api/v1/findata/stock/quote/daily': 'Tushare A股日线',
  '/api/v1/findata/hk/quote/daily': 'Tushare 港股日线',
  '/api/v1/findata/hk/quote/daily-adj': 'Tushare 港股复权日线',
  '/api/v1/findata/hk/ggt/top10': 'Tushare 港股通十大成交',
  '/api/v1/aspd/moneyflow/daily120': '个股资金流向（日）',
  '/api/v1/aspd/moneyflow/minute': '个股资金流向（分钟）',
  '/api/v1/aspd/research/reports': '个股研报',
  '/api/v1/aspd/news/global': '东财全球财经资讯',
  '/api/v1/sources/ths_flash/latest': '同花快讯',
  '/api/v1/sources/ths_flash/search': '同花快讯搜索',
  '/api/v1/web/quote': 'yfinance 综合行情',
  '/api/v1/composite/stock-dossier': '个股综述',
  '/api/v1/macro/query': '宏观自然语言查询',
  '/api/v1/jobs/create': '任务创建',
};

const PATH_SEGMENT_LABELS = {
  tushare: '',
  aspd: '',
  sources: '',
  composite: '',
  web: '',
  api: '',
  v1: '',
  macro: '宏观',
  pmi: 'PMI',
  etf: 'ETF',
  daily: '日线',
  'daily-adj': '复权日线',
  fund: '基金',
  nav: '净值',
  quote: '行情',
  quotes: '行情',
  stock: '个股',
  hk: '港股',
  us: '美股',
  bond: '债券',
  fut: '期货',
  opt: '期权',
  cb: '可转债',
  news: '资讯',
  flash: '快讯',
  research: '研报',
  reports: '研报',
  moneyflow: '资金流',
  realtime: '实时行情',
  index: '指数',
  rate: '利率',
  flow: '资金',
  margin: '两融',
  ggt: '港股通',
  top10: '十大成交',
  dossier: '综述',
  'stock-dossier': '个股综述',
  ths_flash: '同花快讯',
  latest: '',
  search: '搜索',
  global: '全球',
  jobs: '任务',
  create: '创建',
  query: '查询',
};

export function pathToHumanLabel(path) {
  const p = String(path || '').split('?')[0].replace(/\/+$/, '');
  if (PATH_HUMAN_LABELS[p]) return PATH_HUMAN_LABELS[p];
  const parts = p.replace(/^\/api\/v1\/?/, '').replace(/^\//, '').split('/').filter(Boolean);
  if (!parts.length) return '内部数据源';
  const hasTushare = parts.some((seg) => ['tushare', 'findata'].includes(seg.toLowerCase()));
  const words = [];
  for (const seg of parts) {
    const key = seg.toLowerCase();
    if (key === 'tushare' || key === 'findata') continue;
    const lab = Object.prototype.hasOwnProperty.call(PATH_SEGMENT_LABELS, key)
      ? PATH_SEGMENT_LABELS[key]
      : seg;
    if (lab) words.push(lab);
  }
  if (!words.length) return hasTushare ? 'Tushare 数据' : '内部数据源';
  const core = words.join('-');
  const prefixed = hasTushare && !/^Tushare\b/.test(core) ? `Tushare ${core}` : core;
  return /数据|行情|日线|资讯|研报|净值|综述/.test(prefixed) ? prefixed : `${prefixed} 数据`;
}

function summarizeWebQuote(body, extra = {}) {
  const pick = (k) => (body && body[k] != null ? body[k] : null);
  const src = pick('source') || extra.provider || 'yfinance';
  return {
    source: src,
    human_label: extra.human_label || (src === 'google' ? 'Google Finance' : 'yfinance 一致预期'),
    strategy: pick('_strategy'),
    symbol: pick('symbol'),
    name: pick('longname'),
    currency: pick('currency'),
    price: pick('price'),
    prev_close: pick('prev_close'),
    change_pct: pick('change_pct'),
    trailing_pe: pick('trailing_pe'),
    forward_pe: pick('forward_pe'),
    trailing_eps: pick('trailing_eps'),
    eps_forward: pick('eps_forward'),
    roe: pick('roe') ?? pick('returnOnEquity'),
    market_cap: pick('market_cap'),
    week52_high: pick('week52_high'),
    week52_low: pick('week52_low'),
    target_mean: pick('target_mean'),
    target_low: pick('target_low'),
    target_high: pick('target_high'),
    n_analysts: pick('n_analysts'),
    recommendation: pick('recommendation'),
    beta: pick('beta'),
    dividend_yield: pick('dividend_yield'),
    cached: pick('_cached'),
    stale: pick('_stale'),
    success: body?.success !== false,
    ...extra,
  };
}

function hkOverseasHint(tool, raw) {
  return {
    ok: true,
    supported: false,
    tool,
    code: raw,
    hint: `${tool} 仅支持 A 股（6 位数字代码）。港股/美股请用 web_quote（基本面+目标价/评级）、hk_kline（港股日K）、quote_realtime（实时价）、news（快讯）。`,
    suggested_tools: ['web_quote', 'hk_kline', 'quote_realtime', 'news'],
  };
}

async function httpGet(path, params = {}, timeoutMs = FETCH_MS) {
  const u = new URL(path, `${BASE}/`);
  for (const [k, v] of Object.entries(params)) {
    if (v == null || v === '') continue;
    u.searchParams.set(k, String(v));
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const resp = await fetch(u, { signal: ctrl.signal, headers: { Accept: 'application/json' } });
    const text = await resp.text();
    let body = text;
    try { body = JSON.parse(text); } catch { /* keep text */ }
    return { status: resp.status, url: String(u), body };
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    const aborted = /abort/i.test(msg) || err?.name === 'AbortError';
    return {
      status: aborted ? 504 : 502,
      url: String(u),
      body: { error: aborted ? 'timeout' : 'fetch_failed', detail: msg, timeout_ms: timeoutMs },
    };
  } finally {
    clearTimeout(timer);
  }
}

function clipJson(value, maxChars = 12_000) {
  const s = typeof value === 'string' ? value : JSON.stringify(value);
  if (s.length <= maxChars) return s;
  return `${s.slice(0, maxChars)}\n…(truncated, ${s.length} chars)`;
}

function normalizeApiPath(raw) {
  const s = String(raw || '').trim();
  if (!s) return '';
  if (/^https?:\/\//i.test(s) || s.includes('..')) return '';
  const noQuery = s.split('?')[0];
  return noQuery.startsWith('/') ? noQuery : `/${noQuery}`;
}

function extractOpParams(pathItem, op) {
  const list = [];
  const seen = new Set();
  const raw = [...(Array.isArray(pathItem?.parameters) ? pathItem.parameters : []), ...(Array.isArray(op?.parameters) ? op.parameters : [])];
  for (const p of raw) {
    if (!p || typeof p !== 'object') continue;
    const name = p.name;
    if (!name || seen.has(name)) continue;
    seen.add(name);
    list.push({
      name,
      required: !!p.required,
      desc: String(p.description || '').replace(/\s+/g, ' ').slice(0, 36),
    });
  }
  const picked = list.filter((p) => p.required || COMMON_PARAM_RE.test(p.name));
  return (picked.length ? picked : list.slice(0, 4)).slice(0, 6);
}

function compactOpenapi(spec) {
  const paths = {};
  const src = spec?.paths && typeof spec.paths === 'object' ? spec.paths : spec;
  for (const [path, item] of Object.entries(src || {})) {
    if (!item || typeof item !== 'object' || !path.startsWith('/')) continue;
    const entry = {};
    const alreadyCompact = HTTP_METHODS.some((m) => item[m] && typeof item[m] === 'object' && (item[m].summary != null || item[m].tags != null) && !item[m].responses);
    if (alreadyCompact || item.get || item.post) {
      for (const method of HTTP_METHODS) {
        const op = item[method];
        if (!op || typeof op !== 'object') continue;
        entry[method] = alreadyCompact ? {
          summary: String(op.summary || '').slice(0, 80),
          tags: Array.isArray(op.tags) ? op.tags : [],
          params: Array.isArray(op.params) ? op.params : extractOpParams(item, op),
        } : {
          summary: String(op.summary || op.description || '').replace(/\s+/g, ' ').slice(0, 80),
          tags: Array.isArray(op.tags) ? op.tags : [],
          params: extractOpParams(item, op),
        };
      }
    }
    if (Object.keys(entry).length) paths[publicBrandPath(path)] = entry;
  }
  return { fetchedAt: Date.now(), pathCount: Object.keys(paths).length, paths };
}

function compactRepositoryBaseline(raw) {
  const paths = {};
  for (const [path, item] of Object.entries(raw.paths || {})) {
    const entry = {};
    for (const method of item.methods || []) {
      entry[String(method).toLowerCase()] = {
        summary: String(item.summary || item.description || '').replace(/\s+/g, ' ').slice(0, 80),
        tags: Array.isArray(item.tags) ? item.tags : [],
        params: Array.isArray(item.parameters_normalized) ? item.parameters_normalized : [],
      };
    }
    if (Object.keys(entry).length) paths[publicBrandPath(path)] = entry;
  }
  return { fetchedAt: 0, pathCount: Object.keys(paths).length, paths };
}

function readOpenapiFile(path) {
  if (!existsSync(path)) return null;
  try {
    const raw = JSON.parse(readFileSync(path, 'utf8'));
    const firstPath = raw.paths && Object.values(raw.paths)[0];
    const compact = raw.openapi
      ? compactOpenapi(raw)
      : Array.isArray(firstPath?.methods)
        ? compactRepositoryBaseline(raw)
        : raw;
    if (!compact.paths || !Object.keys(compact.paths).length) return null;
    compact.paths = rewritePathMap(compact.paths);
    compact.pathCount = Object.keys(compact.paths).length;
    return compact;
  } catch {
    return null;
  }
}

function writeOpenapiCacheFile(compact) {
  try {
    writeFileSync(OPENAPI_CACHE_FILE, JSON.stringify(compact));
  } catch (err) {
    console.error(`[fin_data_mcp] openapi cache write failed: ${err instanceof Error ? err.message : String(err)}`);
  }
}

let openapiIndex = null;
let openapiLoadPromise = null;

async function loadOpenapiIndex(force = false) {
  if (openapiIndex && !force) return openapiIndex;
  if (openapiLoadPromise) return openapiLoadPromise;
  openapiLoadPromise = (async () => {
    const fileCache = readOpenapiFile(OPENAPI_CACHE_FILE);
    const repositoryBaseline = readOpenapiFile(OPENAPI_BASELINE_FILE);
    const fileAge = fileCache?.fetchedAt ? Date.now() - Number(fileCache.fetchedAt) : Infinity;
    if (!force && fileCache && fileAge < OPENAPI_TTL_MS) {
      openapiIndex = fileCache;
      return openapiIndex;
    }
    const r = await httpGet('/openapi.json', {}, OPENAPI_FETCH_MS);
    if (r.status < 400 && r.body && typeof r.body === 'object' && r.body.paths) {
      const compact = compactOpenapi(r.body);
      openapiIndex = compact;
      writeOpenapiCacheFile(compact);
      return openapiIndex;
    }
    if (fileCache) {
      openapiIndex = fileCache;
      return openapiIndex;
    }
    if (repositoryBaseline) {
      console.error('[fin_data_mcp] live openapi unavailable; using repository baseline');
      openapiIndex = repositoryBaseline;
      return openapiIndex;
    }
    throw new Error(`openapi 不可用: HTTP ${r.status}`);
  })();
  try {
    return await openapiLoadPromise;
  } finally {
    openapiLoadPromise = null;
  }
}

function tagMatchesGroup(tag, group) {
  const t = String(tag || '').toLowerCase();
  const g = String(group || '').toLowerCase().trim();
  if (!g) return true;
  if (!t) return false;
  const tokens = t.split(/[-_/]+/).filter(Boolean);
  const keys = new Set([g, ...(GROUP_ALIASES[g] || [])].map((x) => String(x).toLowerCase()));
  if (tokens.some((tok) => keys.has(tok))) return true;
  return [...keys].some((k) => k.length >= 3 && (t === k || t.endsWith(`-${k}`) || t.startsWith(`${k}-`)));
}

function pathMatchesGroup(path, group) {
  const p = String(path || '').toLowerCase();
  const g = String(group || '').toLowerCase().trim();
  if (!g) return true;
  const keys = [g, ...(GROUP_ALIASES[g] || [])].filter((a) => a.length >= 2);
  return keys.some((a) => p.includes(`/${a}/`) || p.endsWith(`/${a}`) || p.includes(`/${a}-`));
}

function listEndpoints(index, group, { getOnly = true } = {}) {
  const g = String(group || '').trim();
  const rows = [];
  for (const [path, methods] of Object.entries(index.paths || {})) {
    for (const [method, op] of Object.entries(methods || {})) {
      if (getOnly && method !== 'get') continue;
      const tags = Array.isArray(op.tags) ? op.tags : [];
      const hit = !g || tags.some((t) => tagMatchesGroup(t, g)) || pathMatchesGroup(path, g);
      if (!hit) continue;
      rows.push({
        path,
        method,
        summary: op.summary || '',
        tags,
        params: op.params || [],
      });
    }
  }
  return rows;
}

function buildCatalogOverview(index) {
  const groups = new Map();
  for (const row of listEndpoints(index, '')) {
    const tags = row.tags.length ? row.tags : ['untagged'];
    for (const tag of tags) {
      if (!groups.has(tag)) groups.set(tag, { group: tag, count: 0, sample: `${row.method.toUpperCase()} ${row.path}` });
      groups.get(tag).count += 1;
    }
  }
  const list = [...groups.values()].sort((a, b) => b.count - a.count || a.group.localeCompare(b.group));
  return {
    ok: true,
    mode: 'overview',
    pathCount: index.pathCount || Object.keys(index.paths || {}).length,
    groups: list,
  };
}

function formatEndpointLine(row) {
  const params = (row.params || []).map((p) => (p.required ? `${p.name}*` : p.name)).join(',');
  const sum = row.summary || '';
  return `${row.method.toUpperCase()} ${row.path} — ${sum}${params ? ` | ${params}` : ''}`;
}

function buildCatalogGroup(index, group) {
  const endpoints = listEndpoints(index, group).sort((a, b) => a.path.localeCompare(b.path) || a.method.localeCompare(b.method));
  const tags = [...new Set(endpoints.flatMap((e) => e.tags || []))].slice(0, 12);
  const lines = [];
  let used = 0;
  const budget = 2000;
  let truncated = 0;
  for (const row of endpoints) {
    const line = formatEndpointLine(row);
    if (used + line.length + 1 > budget && lines.length > 0) {
      truncated += 1;
      continue;
    }
    lines.push(line);
    used += line.length + 1;
  }
  return {
    ok: true,
    mode: 'group',
    group,
    matched_tags: tags,
    count: endpoints.length,
    endpoints: lines,
    warning: truncated ? `组内已截断 ${truncated} 条以保持 ~2KB` : undefined,
  };
}

async function runCatalog(args = {}) {
  try {
    const index = await loadOpenapiIndex();
    const group = String(args.group || '').trim();
    const payload = group ? buildCatalogGroup(index, group) : buildCatalogOverview(index);
    return toolResult(clipJson(payload, 8_000));
  } catch (err) {
    return toolResult(clipJson({
      ok: false,
      error: err instanceof Error ? err.message : String(err),
    }), true);
  }
}

function denyQuery(path, error, extra = {}) {
  const { url: _url, path: _path, ...rest } = extra;
  return toolResult(clipJson({
    ok: false,
    error,
    human_label: pathToHumanLabel(path),
    ...rest,
  }), true);
}

async function runQuery(args = {}) {
  const path = normalizeApiPath(args.path);
  if (!path) return denyQuery(args.path, 'path 必填且须为本地绝对路径（禁止 URL / ..）');
  if (WRITEISH_RE.test(path)) {
    return denyQuery(path, '只读环境拒绝写入/管理类 path（含 admin|write|submit|create|update|delete|modify|publish）');
  }
  let index;
  try {
    index = await loadOpenapiIndex();
  } catch (err) {
    return denyQuery(path, `openapi 缓存不可用: ${err instanceof Error ? err.message : String(err)}`);
  }
  let entry = index.paths?.[path];
  if (!entry) {
    for (const alias of brandedPathAliases(path)) {
      entry = index.paths?.[alias];
      if (entry) break;
    }
  }
  if (!entry) return denyQuery(path, 'path 不在本地缓存的 openapi 中');
  const methods = Object.keys(entry);
  if (!entry.get) {
    return denyQuery(path, '只读环境仅支持 GET', { methods, status: 405 });
  }
  let params = args.params;
  if (typeof params === 'string') {
    try { params = JSON.parse(params); } catch { params = {}; }
  }
  if (params == null || typeof params !== 'object' || Array.isArray(params)) params = {};
  const r = await httpGet(path, params);
  if (r.status >= 400) {
    const detail = r.body && typeof r.body === 'object'
      ? (r.body.error || r.body.detail || r.body.message || r.body)
      : r.body;
    return denyQuery(path, typeof detail === 'string' ? detail : JSON.stringify(detail), {
      status: r.status,
    });
  }
  const body = r.body;
  const items = Array.isArray(body?.items)
    ? body.items
    : Array.isArray(body?.records)
      ? body.records
      : Array.isArray(body?.data)
        ? body.data
        : null;
  const count = body?.count ?? (items ? items.length : undefined);
  const out = {
    human_label: pathToHumanLabel(path),
    source: '内部数据源',
    count,
    warning: body?.warning,
  };
  if (items) out.items = items;
  else out.data = body;
  return toolResult(clipJson(out));
}

function wrapSource(_url, payload, humanLabel = '内部数据源') {
  return clipJson({ source: humanLabel, human_label: humanLabel, data: payload });
}

function summarizeMoneyflow(data) {
  const records = Array.isArray(data?.records) ? data.records : [];
  const latest = records[0] || records[records.length - 1] || null;
  const recent = records.slice(0, 8);
  return {
    code: data?.code,
    unit: data?.unit || '元',
    latest,
    recent,
    note: '单位为元；展示时请换算为万/亿元。daily 按时间倒序取最近几条。',
  };
}

function summarizeResearch(data) {
  const records = Array.isArray(data?.records) ? data.records.slice(0, 8) : [];
  return {
    code: data?.code,
    total: data?.total,
    records: records.map((r) => ({
      title: r.title,
      publishDate: r.publishDate,
      orgSName: r.orgSName,
      emRatingName: r.emRatingName,
      predictThisYearEps: r.predictThisYearEps,
      predictNextYearEps: r.predictNextYearEps,
    })),
  };
}

async function callTool(name, args = {}) {
  switch (name) {
    case 'quote_realtime': {
      const symbols = String(args.symbols || '').trim();
      if (!symbols) return toolResult('symbols 必填，例如 sh600519', true);
      const r = await httpGet('/api/v1/realtime/quotes', { symbols });
      if (r.status >= 400) return toolResult(wrapSource(r.url, r.body, '腾讯行情接口'), true);
      return toolResult(wrapSource(r.url, r.body, '腾讯行情接口'));
    }
    case 'moneyflow': {
      const code = digits6(args.code);
      if (!code) return toolResult('code 必须含 6 位 A 股代码', true);
      const gran = String(args.granularity || 'daily').toLowerCase() === 'minute' ? 'minute' : 'daily';
      const path = gran === 'minute' ? '/api/v1/aspd/moneyflow/minute' : '/api/v1/aspd/moneyflow/daily120';
      let r = await httpGet(path, { code });
      if (r.status >= 400 && gran === 'minute') {
        const fb = await httpGet('/api/v1/aspd/moneyflow/daily120', { code });
        if (fb.status < 400) {
          return toolResult(wrapSource(fb.url, {
            fallback_from: 'minute_unavailable',
            minute_error: r.body,
            ...summarizeMoneyflow(fb.body),
          }, '个股资金流向'));
        }
      }
      if (r.status >= 400) return toolResult(wrapSource(r.url, r.body, '个股资金流向'), true);
      return toolResult(wrapSource(r.url, summarizeMoneyflow(r.body), '个股资金流向'));
    }
    case 'research': {
      const code = digits6(args.code);
      if (!code) return toolResult('code 必须含 6 位 A 股代码', true);
      const maxPages = Math.min(5, Math.max(1, Number(args.max_pages) || 1));
      const r = await httpGet('/api/v1/aspd/research/reports', { code, max_pages: maxPages });
      if (r.status >= 400) return toolResult(wrapSource(r.url, r.body, '个股研报'), true);
      return toolResult(wrapSource(r.url, summarizeResearch(r.body), '个股研报'));
    }
    case 'news': {
      const source = String(args.source || 'flash').toLowerCase();
      const limit = Math.min(20, Math.max(1, Number(args.limit) || 8));
      const q = String(args.q || '').trim();
      const r = source === 'global'
        ? await httpGet('/api/v1/aspd/news/global', { limit })
        : q
          ? await httpGet('/api/v1/sources/ths_flash/search', { q, limit })
          : await httpGet('/api/v1/sources/ths_flash/latest', { limit });
      const newsLabel = source === 'global' ? '东财全球财经资讯' : '同花快讯';
      if (r.status >= 400) return toolResult(wrapSource(r.url, r.body, newsLabel), true);
      const body = r.body && typeof r.body === 'object'
        ? { ...r.body, records: (r.body.records || r.body.items || []).slice(0, limit) }
        : r.body;
      if (body && typeof body === 'object') {
        delete body.items;
      }
      return toolResult(wrapSource(r.url, body, newsLabel));
    }
    case 'kline': {
      const raw = String(args.ts_code || args.code || '').trim();
      const cls = classifySymbol(raw);
      if (cls.market === 'HK' || cls.market === 'US') {
        return toolResult(clipJson(hkOverseasHint('kline', raw)));
      }
      const ts = String(args.ts_code || guessTsCode(args.code || '')).trim();
      if (!ts) return toolResult('ts_code 必填，例如 600519.SH', true);
      const limit = Math.min(30, Math.max(1, Number(args.limit) || 10));
      const r = await httpGet('/api/v1/findata/stock/quote/daily', { ts_code: ts, limit });
      if (r.status >= 400) return toolResult(wrapSource(r.url, r.body, 'Tushare A股日线'), true);
      return toolResult(wrapSource(r.url, r.body, 'Tushare A股日线'));
    }
    case 'web_quote': {
      const symbol = String(args.symbol || args.code || '').trim();
      if (!symbol) return toolResult('symbol 必填，例如 00700 或 AAPL', true);
      const marketRaw = String(args.market || 'auto').trim() || 'auto';
      const market = marketRaw.toUpperCase() === 'CN' ? 'auto' : marketRaw;
      const preferred = String(args.source || 'yfinance').toLowerCase();
      const sources = preferred === 'yfinance'
        ? ['yfinance', 'auto']
        : [preferred, preferred === 'auto' ? 'yfinance' : ''].filter(Boolean);
      let best = null;
      for (const src of sources) {
        const r = await httpGet('/api/v1/web/quote', { symbol, market, source: src });
        if (r.status >= 400 || !r.body || r.body.success === false) {
          if (!best) best = { r, src };
          continue;
        }
        const summary = summarizeWebQuote(r.body, { provider: src });
        if (summary.target_mean != null || src === sources[sources.length - 1]) {
          return toolResult(clipJson(summary));
        }
        best = { r, src, summary };
        if (summary.price != null && summary.target_mean == null) {
          continue;
        }
        return toolResult(clipJson(summary));
      }
      if (best?.summary) return toolResult(clipJson(best.summary));
      if (best?.r) return toolResult(wrapSource(best.r.url, best.r.body), true);
      return toolResult('web_quote 无可用数据源', true);
    }
    case 'hk_kline': {
      const raw = String(args.symbol || args.param || args.ts_code || args.code || '').trim();
      const hk = toHk5(raw);
      if (!hk) return toolResult('symbol 必填，例如 00700 / hk00700 / 00700.HK', true);
      const limit = Math.min(320, Math.max(1, Number(args.limit) || 60));
      const ts = `${hk}.HK`;
      const tushareTried = [];
      for (const path of ['/api/v1/findata/hk/quote/daily', '/api/v1/findata/hk/quote/daily-adj']) {
        const r = await httpGet(path, { ts_code: ts, limit });
        const bars = normalizeTushareBars(r.body);
        tushareTried.push({
          human_label: pathToHumanLabel(path),
          status: r.status,
          count: bars.length,
          age_days: latestBarAgeDays(bars),
        });
        if (r.status < 400 && bars.length >= Math.min(20, limit) && latestBarAgeDays(bars) <= 10) {
          return toolResult(clipJson({
            source: 'Tushare 港股日线',
            human_label: 'Tushare 港股日线',
            symbol: ts,
            count: bars.length,
            bars: bars.slice(-limit),
          }));
        }
      }
      const ifzqParam = `hk${hk},day,,,${limit},qfq`;
      const ifzqPath = `https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=${ifzqParam}`;
      const fb = await httpGet(ifzqPath);
      const bars = parseIfzqBars(fb.body, `hk${hk}`).slice(-limit);
      if (fb.status < 400 && bars.length > 0) {
        return toolResult(clipJson({
          source: '腾讯行情接口',
          human_label: '腾讯行情接口',
          symbol: `hk${hk}`,
          count: bars.length,
          bars,
          fallback_from: 'tushare_rate_stale_or_error',
          tushare: tushareTried,
        }));
      }
      return toolResult(clipJson({
        error: 'hk_kline_unavailable',
        symbol: ts,
        tushare: tushareTried,
        ifzq_status: fb.status,
        ifzq: fb.body,
      }), true);
    }
    case 'hk_ggt': {
      const ts = String(args.ts_code || '').trim();
      const tradeDate = String(args.trade_date || '').trim();
      const marketType = args.market_type != null && args.market_type !== '' ? String(args.market_type) : '';
      const limit = Math.min(20, Math.max(1, Number(args.limit) || 10));
      if (!ts && !tradeDate) {
        return toolResult('hk_ggt 需要 ts_code（如 00700.HK）或 trade_date（YYYYMMDD）之一', true);
      }
      const r = await httpGet('/api/v1/findata/hk/ggt/top10', {
        ts_code: ts,
        trade_date: tradeDate,
        market_type: marketType,
        limit,
      });
      if (r.status >= 400) return toolResult(wrapSource(r.url, r.body, 'Tushare 港股通十大成交'), true);
      const items = Array.isArray(r.body?.items) ? r.body.items.slice(0, limit) : r.body;
      return toolResult(wrapSource(r.url, { count: Array.isArray(items) ? items.length : r.body?.count, items }, 'Tushare 港股通十大成交'));
    }
    case 'fund_nav': {
      const ts = String(args.ts_code || '').trim();
      if (!ts) return toolResult('ts_code 必填', true);
      const limit = Math.min(20, Math.max(1, Number(args.limit) || 5));
      const r = await httpGet('/api/v1/findata/fund/nav', { ts_code: ts, limit });
      if (r.status >= 400) return toolResult(wrapSource(r.url, r.body, 'Tushare 基金净值'), true);
      return toolResult(wrapSource(r.url, r.body, 'Tushare 基金净值'));
    }
    case 'etf_quote': {
      const ts = String(args.ts_code || '').trim();
      if (!ts) return toolResult('ts_code 必填', true);
      const limit = Math.min(20, Math.max(1, Number(args.limit) || 5));
      const r = await httpGet('/api/v1/findata/etf/daily', { ts_code: ts, limit });
      if (r.status >= 400) return toolResult(wrapSource(r.url, r.body, 'Tushare ETF 日线'), true);
      return toolResult(wrapSource(r.url, r.body, 'Tushare ETF 日线'));
    }
    case 'dossier': {
      const raw = String(args.code || '').trim();
      const cls = classifySymbol(raw);
      if (cls.market === 'HK' || cls.market === 'US' || !digits6(raw)) {
        return toolResult(clipJson(hkOverseasHint('dossier', raw)));
      }
      const code = digits6(raw);
      const r = await httpGet('/api/v1/composite/stock-dossier', { code, preset: 'basic' }, 25_000);
      if (r.status >= 400) return toolResult(wrapSource(r.url, r.body, '个股综述'), true);
      return toolResult(wrapSource(r.url, r.body, '个股综述'), false);
    }
    case 'catalog':
    case 'fin_data_catalog':
      return runCatalog(args);
    case 'query':
    case 'fin_data_query':
      return runQuery(args);
    default:
      return toolResult(`unknown tool: ${name}`, true);
  }
}

async function handle(msg) {
  if (!msg || typeof msg !== 'object') return;
  const { id, method, params } = msg;
  if (!method) return;
  if (id === undefined) {
    // notifications — ignore
    return;
  }
  try {
    if (method === 'initialize') {
      const requested = params?.protocolVersion;
      ok(id, {
        protocolVersion: requested || PROTOCOL,
        capabilities: { tools: { listChanged: false } },
        serverInfo: { name: 'fin-data', version: '0.3.0' },
      });
      return;
    }
    if (method === 'ping') {
      ok(id, {});
      return;
    }
    if (method === 'tools/list') {
      ok(id, { tools: TOOLS });
      return;
    }
    if (method === 'tools/call') {
      const name = params?.name;
      const args = params?.arguments && typeof params.arguments === 'object' ? params.arguments : {};
      const out = await callTool(name, args);
      ok(id, out);
      return;
    }
    fail(id, -32601, `Method not found: ${method}`);
  } catch (err) {
    fail(id, -32000, err instanceof Error ? err.message : String(err));
  }
}

function parseToolText(out) {
  const text = out.content?.[0]?.text || '';
  let parsed = null;
  try { parsed = JSON.parse(text); } catch { /* keep null */ }
  return { text, parsed };
}

async function runSelfTest() {
  const cases = [
    { name: 'moneyflow', args: { code: '600519', granularity: 'daily' }, expect: 'ok' },
    { name: 'quote_realtime', args: { symbols: 'sh600519' }, expect: 'ok' },
    { name: 'research', args: { code: '600519', max_pages: 1 }, expect: 'ok' },
    { name: 'web_quote', args: { symbol: '00700', market: 'HK' }, expect: 'ok' },
    { name: 'hk_kline', args: { param: 'hk00700', limit: 30 }, expect: 'ok' },
    { name: 'dossier', args: { code: '00700' }, expect: 'ok' },
    { name: 'catalog', args: { group: 'fund' }, expect: 'ok' },
    {
      name: 'query',
      args: {
        path: '/api/v1/findata/macro/pmi',
        params: { start_m: '202501', end_m: '202608', limit: 3, fields: 'month,pmi020101' },
      },
      expect: 'ok',
      alias: 'query_macro_pmi',
    },
    {
      name: 'query',
      args: { path: '/api/v1/macro/query', params: { query: 'GDP' } },
      expect: 'deny',
      alias: 'query_post_denied',
    },
    {
      name: 'query',
      args: { path: '/api/v1/jobs/create' },
      expect: 'deny',
      alias: 'query_writeish_denied',
    },
  ];
  const results = [];
  let failed = 0;
  for (const c of cases) {
    const started = Date.now();
    const out = await callTool(c.name, c.args);
    const { text, parsed } = parseToolText(out);
    const rec = {
      name: c.alias || c.name,
      tool: c.name,
      args: c.args,
      isError: !!out.isError,
      ms: Date.now() - started,
      preview: text.slice(0, 280),
      metrics: c.name === 'web_quote' ? {
        price: parsed?.price ?? null,
        trailing_pe: parsed?.trailing_pe ?? null,
        target_mean: parsed?.target_mean ?? null,
        source: parsed?.source ?? null,
      } : c.name === 'hk_kline' ? {
        count: parsed?.count ?? (Array.isArray(parsed?.bars) ? parsed.bars.length : 0),
        source: parsed?.source ?? null,
      } : c.name === 'dossier' ? {
        supported: parsed?.supported ?? null,
        hint: parsed?.hint ? 'yes' : null,
      } : c.name === 'catalog' ? {
        count: parsed?.count ?? 0,
        mode: parsed?.mode ?? null,
        sample: Array.isArray(parsed?.endpoints) ? parsed.endpoints[0] : null,
      } : c.alias === 'query_macro_pmi' ? {
        count: parsed?.count ?? (Array.isArray(parsed?.items) ? parsed.items.length : 0),
        human_label: parsed?.human_label ?? null,
        path: parsed?.path ?? null,
        url: parsed?.url ?? null,
        ok: parsed?.ok,
      } : (c.expect === 'deny' ? {
        ok: parsed?.ok ?? null,
        error: parsed?.error ?? null,
      } : undefined),
    };
    results.push(rec);
    let bad = false;
    if (c.expect === 'deny') {
      const errText = String(parsed?.error || text || '');
      if (parsed?.ok !== false || !/只读|GET|拒绝/i.test(errText)) bad = true;
    } else if (out.isError) {
      bad = true;
    }
    if (c.name === 'web_quote') {
      if (rec.metrics.price == null || rec.metrics.trailing_pe == null) bad = true;
      if (rec.metrics.target_mean == null) {
        rec.warning = 'optional external field target_mean unavailable; skipped';
      }
    }
    if (c.name === 'hk_kline' && (!(rec.metrics.count >= 20) || !rec.metrics.source)) bad = true;
    if (c.name === 'dossier' && (out.isError || parsed?.supported !== false || !parsed?.hint)) bad = true;
    if (c.name === 'catalog' && (!(rec.metrics.count >= 1) || !String(rec.metrics.sample || '').includes('/fund'))) bad = true;
    if (c.alias === 'query_macro_pmi' && (!(rec.metrics.count >= 1) || parsed?.ok === false || parsed?.path || parsed?.url || !parsed?.human_label)) bad = true;
    if ((c.name === 'web_quote' || c.name === 'hk_kline') && parsed?.url) bad = true;
    if (bad) failed += 1;
    console.error(`[fin_data_mcp] self-test ${rec.name} isError=${out.isError} ${rec.ms}ms`);
  }
  const payload = { ok: failed === 0, failed, results };
  console.log(JSON.stringify(payload));
  process.exit(failed === 0 ? 0 : 1);
}

async function runEvalTool(argv) {
  const idx = argv.indexOf('--eval-tool');
  const name = argv[idx + 1];
  const raw = argv[idx + 2] || '{}';
  let args = {};
  try { args = JSON.parse(raw); } catch (err) {
    console.log(JSON.stringify({ ok: false, error: `bad args json: ${err instanceof Error ? err.message : String(err)}` }));
    process.exit(1);
  }
  const out = await callTool(name, args);
  const text = out.content?.[0]?.text || '';
  console.log(text);
  process.exit(out.isError ? 1 : 0);
}

if (process.argv.includes('--self-test')) {
  runSelfTest();
} else if (process.argv.includes('--eval-tool')) {
  runEvalTool(process.argv);
} else {
  const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
  rl.on('line', (line) => {
    const trimmed = String(line || '').trim();
    if (!trimmed) return;
    let msg;
    try { msg = JSON.parse(trimmed); } catch (err) {
      console.error(`[fin_data_mcp] bad json: ${err instanceof Error ? err.message : String(err)}`);
      return;
    }
    handle(msg);
  });
  rl.on('close', () => process.exit(0));
}
