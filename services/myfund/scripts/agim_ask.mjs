#!/usr/bin/env node
// agim_ask.mjs — 非交互调用 agim 生产 AgentHarness 完成单轮诊断。
//
// 用途：供 myfund chat 模块后台调用（subprocess），不依赖 TTY。
// 实现：直接复用 agim 仓库已编译产物（dist/）的生产装配，而非自研 LLM 客户端：
//   - <AGIM_REPO_DIR>/dist/core/llm/registry.js     → loadFromConfig（config.json + llm-secrets.json → 角色/后端注册表）
//   - <AGIM_REPO_DIR>/dist/plugins/agents/agim-agent/factory.js → nativeAgentAdapter（provider 解析 + 工具面 + approval gate + 系统提示词）
//   - <AGIM_REPO_DIR>/dist/core/agim-paths.js       → AGIM_HOME 解析（$AGIM_HOME 或 ~/.agim）
// 单轮执行入口：adapter.sendPrompt(sessionId, prompt, [], opts)（async generator，yield 每轮回答文本）。
//
// 用法：
//   node agim_ask.mjs --prompt "<文本>" [--json] [--timeout <秒:默认300>]
// 输出：
//   --json: {"ok":true,"answer":"...","tookMs":123} 或 {"ok":false,"error":"...","stage":"load|run|tool"}（exit 1）
//   默认: 纯文本回答到 stdout。
// 任何情况不静默：异常同时写 stderr。
//
// 环境变量：
//   AGIM_REPO_DIR  agim 仓库根目录（默认 /root/workspace/agim）
//   AGIM_HOME      agim 状态目录（默认 ~/.agim，与 agim 本体一致）

import { readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, dirname } from 'node:path';
import { pathToFileURL } from 'node:url';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';

const __dirname = dirname(fileURLToPath(import.meta.url));
const AGIM_REPO = process.env.AGIM_REPO_DIR || '/root/workspace/agim';

// 非交互单轮诊断：默认只留 error 级日志（避免 pino info 噪音混入 stdout 干扰 --json 解析）。
// 调用方可用 LOG_LEVEL 环境变量覆盖。必须在动态 import agim dist 模块之前设置。
process.env.LOG_LEVEL ??= 'error';

function parseArgs(argv) {
  const args = { prompt: null, json: false, timeoutSec: 300 };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--prompt') { args.prompt = argv[++i] ?? ''; }
    else if (a === '--json') { args.json = true; }
    else if (a === '--timeout') { args.timeoutSec = Number.parseInt(argv[++i] ?? '', 10) || 300; }
    else if (a === '--help' || a === '-h') { args.help = true; }
    // 未知参数忽略，不打断既有调用方式
  }
  return args;
}

function usage() {
  return '用法: node agim_ask.mjs --prompt "<文本>" [--json] [--timeout <秒:默认300>]';
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const startedAt = Date.now();

  if (args.help) {
    console.log(usage());
    return 0;
  }
  if (args.prompt == null || args.prompt.trim() === '') {
    throwObject({ ok: false, error: '缺少必填参数 --prompt', stage: 'load' });
  }
  if (!Number.isFinite(args.timeoutSec) || args.timeoutSec <= 0) {
    throwObject({ ok: false, error: `无效 --timeout: ${args.timeoutSec}`, stage: 'load' });
  }

  const timeoutMs = args.timeoutSec * 1000;

  // ---- stage: load — 装配生产 LLM 注册表 + NativeAgentAdapter ----
  let loadFromConfig, nativeAgentAdapter;
  try {
    ({ loadFromConfig } = await import(pathToFileURL(join(AGIM_REPO, 'dist/core/llm/registry.js')).href));
    // factory.js 内部已创建生产单例（provider 解析 + 工具面 + approval gate + 系统提示词）
    ({ nativeAgentAdapter } = await import(pathToFileURL(join(AGIM_REPO, 'dist/plugins/agents/agim-agent/factory.js')).href));
    // 复用 agim 自身的 AGIM_HOME 解析（$AGIM_HOME → ~/.agim）
    const { AGIM_HOME } = await import(pathToFileURL(join(AGIM_REPO, 'dist/core/agim-paths.js')).href);
    const configPath = join(AGIM_HOME, 'config.json');
    let cfg;
    try {
      cfg = JSON.parse(readFileSync(configPath, 'utf-8'));
    } catch (err) {
      throwObject({ ok: false, error: `读取 ${configPath} 失败: ${err instanceof Error ? err.message : String(err)}`, stage: 'load' });
    }
    loadFromConfig(cfg);
  } catch (err) {
    if (err && typeof err === 'object' && 'stage' in err) throw err;
    throwObject({ ok: false, error: `装配失败: ${err instanceof Error ? err.message : String(err)}`, stage: 'load' });
  }

  // ---- stage: run — 单轮执行（复用生产装配的 sendPrompt） ----
  const sessionId = `myfund-${randomUUID()}`;
  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), timeoutMs);
  timer.unref?.();
  // 兜底看门狗：abort 未生效（如工具调用/网络挂死）时强制退出
  const watchdog = setTimeout(() => {
    console.error(`[agim_ask] watchdog: 超过 ${timeoutMs + 15_000}ms 仍未结束，强制退出`);
    process.exit(2);
  }, timeoutMs + 15_000);
  watchdog.unref?.();

  const parts = [];
  let outcome = null;
  try {
    for await (const text of nativeAgentAdapter.sendPrompt(sessionId, args.prompt, [], {
      signal: ac.signal,
      onOutcome: (o) => { outcome = o; },
    })) {
      if (typeof text === 'string' && text.trim()) parts.push(text);
    }
    clearTimeout(timer);
    clearTimeout(watchdog);
  } catch (err) {
    clearTimeout(timer);
    clearTimeout(watchdog);
    const msg = err instanceof Error ? err.message : String(err);
    const stage = /tool|工具/i.test(msg) ? 'tool' : 'run';
    throwObject({ ok: false, error: `执行失败: ${msg}`, stage });
  }

  const answer = parts.join('\n').trim();
  const tookMs = Date.now() - startedAt;

  if (!answer) {
    const errMsg = outcome?.status === 'error' ? (outcome.error || '未知执行错误') : '模型未返回任何文本';
    throwObject({ ok: false, error: `空回答: ${errMsg}`, stage: 'run' });
  }

  if (args.json) {
    console.log(JSON.stringify({ ok: true, answer, tookMs }));
  } else {
    console.log(answer);
  }
  return 0;
}

function throwObject(obj) {
  // 保证任何路径都不静默：stdout 输出 JSON（若调用方要 --json），stderr 兜底人类可读
  const wantsJson = process.argv.includes('--json');
  if (wantsJson) console.log(JSON.stringify(obj));
  console.error(`[agim_ask] ${obj.error}`);
  process.exit(1);
}

main().then(
  (code) => process.exit(code ?? 0),
  (err) => {
    console.error(`[agim_ask] 未捕获异常: ${err instanceof Error ? err.stack : String(err)}`);
    process.exit(1);
  },
);
