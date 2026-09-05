#!/usr/bin/env node
// ifund_mcp.mjs — 轻量 stdio MCP 桥，把 iFund REST（:8003）暴露成基金工具。
// 除 fund_ai_analyze 会写 fund_ai_analysis 外，其余 11 个工具只读；写工具不得进入自动化 allowlist。
// 协议为 newline-delimited JSON-RPC 2.0，与 @modelcontextprotocol/sdk StdioClientTransport 对齐。
//
// 用法：
//   node ifund_mcp.mjs                 # MCP stdio server（被 agim mcpServers 拉起）
//   node ifund_mcp.mjs --self-test     # 探测健康检查与基金列表
//   node ifund_mcp.mjs --eval-tool fund_list '{"limit":1}'
//
// 环境：IFUND_BASE_URL（默认 http://127.0.0.1:8003）
//       IFUND_MCP_TIMEOUT_MS（默认 15000）

import { createInterface } from 'node:readline';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);

const BASE = (process.env.IFUND_BASE_URL || 'http://127.0.0.1:8003').replace(/\/+$/, '');
const configuredTimeout = Number(process.env.IFUND_MCP_TIMEOUT_MS || 15_000);
const FETCH_MS = Number.isFinite(configuredTimeout) && configuredTimeout > 0
  ? configuredTimeout
  : 15_000;
const PROTOCOL = '2024-11-05';
const SOURCE = 'iFund';
const HUMAN_LABEL = 'iFund 基金数据';

const TOOLS = [
  {
    name: 'fund_list',
    description: '查询 iFund 基金列表，支持关键词、基金类型、排序和分页。',
    inputSchema: {
      type: 'object',
      properties: {
        skip: { type: 'integer', minimum: 0, description: '跳过条数，默认 0' },
        limit: { type: 'integer', minimum: 1, description: '返回条数' },
        keyword: { type: 'string', description: '基金代码或名称关键词' },
        fund_types: { type: 'string', description: '逗号分隔的基金类型' },
        order: { type: 'string', description: '排序字段或排序表达式' },
      },
    },
  },
  {
    name: 'fund_search',
    description: '按基金代码或名称模糊搜索 iFund 基金。',
    inputSchema: {
      type: 'object',
      properties: {
        keyword: { type: 'string', description: '必填，基金代码或名称关键词' },
        limit: { type: 'integer', minimum: 1, description: '返回条数' },
      },
      required: ['keyword'],
    },
  },
  {
    name: 'fund_types',
    description: '查询 iFund 基金分类列表。',
    inputSchema: { type: 'object', properties: {} },
  },
  {
    name: 'fund_detail',
    description: '查询指定基金的完整详情。',
    inputSchema: {
      type: 'object',
      properties: { code: { type: 'string', description: '必填，基金代码，如 000001' } },
      required: ['code'],
    },
  },
  {
    name: 'fund_nav',
    description: '查询指定基金的净值时序。',
    inputSchema: {
      type: 'object',
      properties: {
        code: { type: 'string', description: '必填，基金代码，如 000001' },
        limit: { type: 'integer', minimum: 1, description: '返回条数' },
        start_date: { type: 'string', description: '开始日期，YYYY-MM-DD' },
        end_date: { type: 'string', description: '结束日期，YYYY-MM-DD' },
      },
      required: ['code'],
    },
  },
  {
    name: 'fund_holdings',
    description: '按持仓类型和报告期查询指定基金持仓；债券行不提供久期或信用评级。',
    inputSchema: {
      type: 'object',
      properties: {
        code: { type: 'string', description: '必填，基金代码，如 000001' },
        holding_type: {
          type: 'string',
          description: '持仓类型，默认 stock；债券持仓传 bond',
        },
        quarter: { type: 'string', description: '季度，如 2026Q2' },
        report_period: {
          type: 'string',
          description: '报告期别名，支持 2026Q2、20260630 或 2026-06-30',
        },
        limit: { type: 'integer', minimum: 1, maximum: 200, description: '返回条数' },
      },
      required: ['code'],
    },
  },
  {
    name: 'fund_industry_map',
    description: '查询股票代码、名称或行业关键词对应的行业映射。',
    inputSchema: {
      type: 'object',
      properties: { keyword: { type: 'string', description: '可选，股票或行业关键词' } },
    },
  },
  {
    name: 'trade_calendar',
    description: '查询 iFund 交易日历。',
    inputSchema: {
      type: 'object',
      properties: {
        limit: { type: 'integer', minimum: 1, description: '返回条数' },
        start_date: { type: 'string', description: '开始日期，YYYY-MM-DD' },
        end_date: { type: 'string', description: '结束日期，YYYY-MM-DD' },
      },
    },
  },
  {
    name: 'trade_dates_latest',
    description: '查询 iFund 最近交易日（单值）。',
    inputSchema: { type: 'object', properties: {} },
  },
  {
    name: 'fund_linkage',
    description: '查询基金到跟踪 ETF 的血缘（指数联接基金 → 场内 ETF）。',
    inputSchema: {
      type: 'object',
      properties: {
        code: { type: 'string', description: '必填，基金代码，如 011609；也可用 ts_code / symbol' },
        ts_code: { type: 'string', description: '兼容 Tushare 风格，如 011609.OF，归一为裸代码' },
        symbol: { type: 'string', description: '兼容 symbol，归一为裸代码' },
      },
      required: ['code'],
    },
  },
  {
    name: 'fund_ai_analyze',
    description:
      '非只读：会写入 fund_ai_analysis；自动化 executor/child 不可用。' +
      '触发指定基金的 AI 定性分析（LLM 生成 verdict/评分/风格/标签）。' +
      '分析耗时数秒至数十秒；完成后可用 fund_detail 工具读取完整 ai 字段。' +
      '若该基金已分析过则覆盖更新。',
    inputSchema: {
      type: 'object',
      properties: {
        codes: {
          type: 'string',
          description: '必填，基金代码，逗号分隔，如 000001,000051',
        },
      },
      required: ['codes'],
    },
  },
  {
    name: 'ifund_health',
    description: '检查 iFund 服务健康状态。',
    inputSchema: { type: 'object', properties: {} },
  },
];

function write(message) {
  process.stdout.write(`${JSON.stringify(message)}\n`);
}

function ok(id, result) {
  write({ jsonrpc: '2.0', id, result });
}

function fail(id, code, message) {
  write({ jsonrpc: '2.0', id, error: { code, message } });
}

function asText(value) {
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function toolResult(value, isError = false) {
  return { content: [{ type: 'text', text: asText(value) }], isError };
}

function clipJson(value, maxChars = 16_000) {
  const text = asText(value);
  if (text.length <= maxChars) return text;
  return `${text.slice(0, maxChars)}\n…(truncated, ${text.length} chars)`;
}

function queryValue(value) {
  return Array.isArray(value) ? value.join(',') : value;
}

function pickParams(args, names) {
  const out = {};
  for (const name of names) {
    if (args?.[name] !== undefined && args?.[name] !== null && args?.[name] !== '') {
      out[name] = queryValue(args[name]);
    }
  }
  return out;
}

function codePath(code) {
  const value = String(code || '').trim();
  return value ? encodeURIComponent(value) : '';
}

function pickFundCode(args = {}) {
  const raw = String(args.code || args.ts_code || args.symbol || '').trim();
  return raw ? raw.split('.')[0] : '';
}

function reportPeriodQuarter(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  if (/^\d{4}Q[1-4]$/i.test(raw)) return raw.toUpperCase();
  const compact = raw.replaceAll('-', '');
  if (!/^\d{8}$/.test(compact)) return '';
  const month = Number(compact.slice(4, 6));
  if (month < 1 || month > 12) return '';
  return `${compact.slice(0, 4)}Q${Math.ceil(month / 3)}`;
}

async function httpGet(path, params = {}, timeoutMs = FETCH_MS) {
  const url = new URL(path, `${BASE}/`);
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    url.searchParams.set(key, String(value));
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, {
      signal: controller.signal,
      headers: { Accept: 'application/json' },
    });
    const text = await response.text();
    let body = text;
    try {
      body = JSON.parse(text);
    } catch {
      // 保留非 JSON 响应体，交由错误包装处理。
    }
    return { status: response.status, body };
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    const timeout = error?.name === 'AbortError' || /abort/i.test(detail);
    return {
      status: timeout ? 504 : 502,
      body: { error: timeout ? 'timeout' : 'fetch_failed', detail },
    };
  } finally {
    clearTimeout(timer);
  }
}

function compactData(value, maxItems = 100) {
  if (Array.isArray(value)) return value.slice(0, maxItems);
  if (!value || typeof value !== 'object') return value;
  const out = {};
  for (const [key, item] of Object.entries(value)) {
    if (Array.isArray(item)) {
      const itemLimit = key === 'holdings' ? 10 : maxItems;
      out[key] = item.slice(0, itemLimit);
    } else {
      out[key] = item;
    }
  }
  return out;
}

function successPayload(body) {
  const data = compactData(body);
  const rows = Array.isArray(data)
    ? data
    : data && typeof data === 'object'
      ? (data.items || data.records || data.holdings || data.dates)
      : null;
  return {
    source: SOURCE,
    human_label: HUMAN_LABEL,
    count: Array.isArray(rows) ? rows.length : undefined,
    data,
  };
}

function errorDetail(body, status) {
  if (body && typeof body === 'object') {
    if (typeof body.detail === 'string' && body.detail) return body.detail;
    if (typeof body.message === 'string' && body.message) return body.message;
    if (typeof body.error === 'string' && body.error !== 'fetch_failed' && body.error !== 'timeout') {
      return body.error;
    }
    return clipJson(body, 4_000);
  }
  return String(body || `HTTP ${status}`);
}

function failedResult(response) {
  const timeout = response.body?.error === 'timeout';
  return toolResult({
    error: timeout ? 'timeout' : 'fetch_failed',
    detail: errorDetail(response.body, response.status),
    status: response.status,
  }, true);
}

function invalidResult(detail) {
  return toolResult({ error: 'fetch_failed', detail }, true);
}

async function callTool(name, args = {}) {
  let path;
  let params;
  switch (name) {
    case 'fund_list':
      path = '/api/fund/list';
      params = pickParams(args, ['skip', 'limit', 'keyword', 'fund_types', 'order']);
      break;
    case 'fund_search':
      if (!String(args.keyword || '').trim()) return invalidResult('keyword 必填');
      path = '/api/fund/search';
      params = pickParams(args, ['keyword', 'limit']);
      break;
    case 'fund_types':
      path = '/api/fund/types';
      params = {};
      break;
    case 'fund_detail': {
      const code = codePath(args.code);
      if (!code) return invalidResult('code 必填');
      path = `/api/fund/${code}`;
      params = {};
      break;
    }
    case 'fund_nav': {
      const code = codePath(args.code);
      if (!code) return invalidResult('code 必填');
      path = `/api/fund/${code}/nav`;
      params = pickParams(args, ['limit', 'start_date', 'end_date']);
      break;
    }
    case 'fund_holdings': {
      const code = codePath(args.code);
      if (!code) return invalidResult('code 必填');
      path = `/api/fund/${code}/holdings`;
      params = pickParams(args, ['holding_type', 'quarter', 'limit']);
      if (params.quarter) {
        params.quarter = reportPeriodQuarter(params.quarter);
        if (!params.quarter) return invalidResult('quarter 格式应为 YYYYQn');
      } else if (args.report_period) {
        params.quarter = reportPeriodQuarter(args.report_period);
        if (!params.quarter) return invalidResult('report_period 格式应为 YYYYQn、YYYYMMDD 或 YYYY-MM-DD');
      }
      break;
    }
    case 'fund_industry_map':
      path = '/api/stock_industry/list';
      params = pickParams(args, ['keyword']);
      break;
    case 'trade_calendar':
      path = '/api/trade_calendar/dates';
      params = pickParams(args, ['limit', 'start_date', 'end_date']);
      break;
    case 'trade_dates_latest':
      path = '/api/trade-dates/latest';
      params = {};
      break;
    case 'fund_linkage': {
      const code = codePath(pickFundCode(args));
      if (!code) return invalidResult('code 必填');
      path = `/api/fund/${code}/linkage`;
      params = {};
      break;
    }
    case 'fund_ai_analyze': {
      const raw = String(args.codes || '').trim();
      if (!raw) return invalidResult('codes 必填，逗号分隔基金代码');
      const codes = raw.split(',').map((s) => s.trim()).filter(Boolean);
      if (!codes.length) return invalidResult('codes 必填，逗号分隔基金代码');
      // ai-analyze HTTP 端点是 SSE 流式 + JWT，不适合 MCP 同步工具；
      // 走 ifund_cli 本地 CLI（直连 data.db，免认证，同步写完 fund_ai_analysis）。
      const backend = process.env.IFUND_BACKEND_DIR || '/root/workspace/ifund/backend';
      const python = `${backend}/venv/bin/python3.12`;
      const cli = `${backend}/ifund_cli.py`;
      try {
        const { stdout } = await execFileAsync(
          python,
          [cli, 'ai-analyze', 'batch', '--codes', codes.join(','), '--json'],
          { cwd: backend, timeout: FETCH_MS * 4, maxBuffer: 2 * 1024 * 1024 },
        );
        const lines = stdout.trim().split('\n');
        const lastLine = lines[lines.length - 1] || '';
        let parsed;
        try {
          parsed = JSON.parse(lastLine);
        } catch {
          return toolResult({
            error: 'fetch_failed',
            detail: `CLI 输出非预期 JSON：${stdout.slice(-500)}`,
          }, true);
        }
        return toolResult({ analyzed: parsed, note: '用 fund_detail 读取完整 ai 字段' });
      } catch (err) {
        return toolResult({
          error: 'fetch_failed',
          detail: `AI 分析失败：${err?.stderr || err?.message || String(err)}`.slice(0, 500),
        }, true);
      }
    }
    case 'ifund_health':
      path = '/api/health';
      params = {};
      break;
    default:
      return toolResult({ error: 'fetch_failed', detail: `unknown tool: ${name}` }, true);
  }

  const response = await httpGet(path, params);
  if (name === 'fund_linkage' && response.status === 404) {
    return toolResult({ error: '该基金无 ETF 血缘（非指数联接基金）' });
  }
  if (response.status >= 400) return failedResult(response);
  return toolResult(clipJson(successPayload(response.body)));
}

async function handle(message) {
  if (!message || typeof message !== 'object') return;
  const { id, method, params } = message;
  if (!method || id === undefined) return;
  try {
    if (method === 'initialize') {
      ok(id, {
        protocolVersion: params?.protocolVersion || PROTOCOL,
        capabilities: { tools: { listChanged: false } },
        serverInfo: { name: 'ifund', version: '0.1.0' },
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
      ok(id, await callTool(name, args));
      return;
    }
    fail(id, -32601, `Method not found: ${method}`);
  } catch (error) {
    fail(id, -32000, error instanceof Error ? error.message : String(error));
  }
}

function parseToolText(output) {
  const text = output.content?.[0]?.text || '';
  let parsed = null;
  try {
    parsed = JSON.parse(text);
  } catch {
    // 保留文本预览。
  }
  return { text, parsed };
}

async function runSelfTest() {
  const cases = [
    { name: 'ifund_health', args: {} },
    { name: 'fund_list', args: { limit: 1 } },
  ];
  const results = [];
  let failed = 0;
  for (const item of cases) {
    const started = Date.now();
    const output = await callTool(item.name, item.args);
    const { text, parsed } = parseToolText(output);
    const result = {
      name: item.name,
      isError: !!output.isError,
      ms: Date.now() - started,
      preview: text.slice(0, 280),
    };
    results.push(result);
    const data = parsed?.data;
    if (output.isError) failed += 1;
    if (item.name === 'ifund_health' && data?.status !== 'ok') failed += 1;
    if (item.name === 'fund_list' && !Array.isArray(data?.items)) failed += 1;
    console.error(`[ifund_mcp] self-test ${item.name} isError=${output.isError} ${result.ms}ms`);
  }
  console.log(JSON.stringify({ ok: failed === 0, failed, results }));
  process.exit(failed === 0 ? 0 : 1);
}

async function runEvalTool(argv) {
  const index = argv.indexOf('--eval-tool');
  const name = argv[index + 1];
  const raw = argv[index + 2] || '{}';
  let args;
  try {
    args = JSON.parse(raw);
  } catch (error) {
    console.log(JSON.stringify({ ok: false, error: `bad args json: ${error.message}` }));
    process.exit(1);
  }
  const output = await callTool(name, args);
  console.log(output.content?.[0]?.text || '');
  process.exit(output.isError ? 1 : 0);
}

if (process.argv.includes('--self-test')) {
  runSelfTest();
} else if (process.argv.includes('--eval-tool')) {
  runEvalTool(process.argv);
} else {
  const readline = createInterface({ input: process.stdin, crlfDelay: Infinity });
  readline.on('line', (line) => {
    const trimmed = String(line || '').trim();
    if (!trimmed) return;
    let message;
    try {
      message = JSON.parse(trimmed);
    } catch (error) {
      console.error(`[ifund_mcp] bad json: ${error instanceof Error ? error.message : String(error)}`);
      return;
    }
    handle(message);
  });
  readline.on('close', () => process.exit(0));
}
