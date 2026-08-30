#!/usr/bin/env node
// guides_mcp.mjs — 将五份分析框架以只读 MCP 工具按需暴露给 invest agent。
// 仅允许白名单 guide，避免把用户输入拼接成文件路径。

import { createInterface } from 'node:readline';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const SERVICE_DIR = join(__dirname, '..');
const PROTOCOL = '2024-11-05';
const GUIDE_FILES = Object.freeze({
  fund: 'FUND_ANALYSIS_GUIDE.md',
  stock: 'STOCK_ANALYSIS_GUIDE.md',
  gold: 'GOLD_ANALYSIS_GUIDE.md',
  bond: 'BOND_ANALYSIS_GUIDE.md',
  macro: 'MACRO_ANALYSIS_GUIDE.md',
});

const TOOLS = [
  {
    name: 'load_analysis_guide',
    description: '按需读取基金、个股、黄金、债券或宏观分析框架全文。',
    inputSchema: {
      type: 'object',
      properties: {
        guide: {
          type: 'string',
          enum: Object.keys(GUIDE_FILES),
          description: '必填：fund|stock|gold|bond|macro',
        },
      },
      required: ['guide'],
      additionalProperties: false,
    },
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

function clipJson(value, maxChars = 24_000) {
  const text = asText(value);
  if (text.length <= maxChars) return text;
  return `${text.slice(0, maxChars)}\n…(truncated, ${text.length} chars)`;
}

function toolResult(value, isError = false) {
  return { content: [{ type: 'text', text: clipJson(value) }], isError };
}

function loadGuide(guide) {
  const key = String(guide || '').trim().toLowerCase();
  const filename = GUIDE_FILES[key];
  if (!filename) return { ok: false, error: 'guide 必须是 fund|stock|gold|bond|macro' };
  try {
    const content = readFileSync(join(SERVICE_DIR, filename), 'utf-8');
    return { ok: true, guide: key, name: filename, content };
  } catch (error) {
    return {
      ok: false,
      error: `读取分析框架失败（${filename}）：${error instanceof Error ? error.message : String(error)}`,
    };
  }
}

async function callTool(name, args = {}) {
  if (name !== 'load_analysis_guide') {
    return toolResult({ ok: false, error: `unknown tool: ${name}` }, true);
  }
  const result = loadGuide(args.guide);
  return toolResult(result, !result.ok);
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
        serverInfo: { name: 'guides', version: '0.1.0' },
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

async function runSelfTest() {
  const result = loadGuide('fund');
  const okResult = result.ok && result.guide === 'fund' && result.name === GUIDE_FILES.fund
    && result.content.includes('核心结论');
  const payload = {
    ok: okResult,
    guide: result.guide,
    name: result.name,
    chars: result.content?.length || 0,
    hasCoreConclusion: result.content?.includes('核心结论') || false,
    error: result.error,
  };
  console.log(JSON.stringify(payload));
  process.exit(okResult ? 0 : 1);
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
      console.error(`[guides_mcp] bad json: ${error instanceof Error ? error.message : String(error)}`);
      return;
    }
    handle(message);
  });
  readline.on('close', () => process.exit(0));
}
