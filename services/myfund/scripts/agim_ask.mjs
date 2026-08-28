#!/usr/bin/env node
// agim_ask.mjs — 非交互调用 agim 生产 AgentHarness，面向股票/基金投资问询。
//
// 用途：供 myfund chat 模块后台调用（subprocess），不依赖 TTY。
// 实现：直接复用 agim 仓库已编译产物（dist/）的生产装配，而非自研 LLM 客户端。
// 本环境为投资问询沙箱：工具白名单 + 输入门禁 + 系统提示注入；禁止 exec/写文件/凭据类。
//
// 用法：
//   node agim_ask.mjs --prompt "<文本>" [--json] [--timeout <秒:默认300>] [--session <id>]
//                     [--backend <pro|flash|vision|auto>] [--role creator|executor] [--resolve-only]
//   node agim_ask.mjs --self-test-tools   只测门禁/白名单，不打模型
//   node agim_ask.mjs --role executor --self-test   校验执行器系统提示（不打模型）
//   --backend：pro→deepseek-v4-pro / flash→deepseek-v4-flash /
//              vision→deepseek-v4-flash-vision-exp / auto（默认）→ 有图片标记则 vision 否则 flash
//   --role creator：任务创建者模式（CREATOR_SYSTEM_PROMPT，工具面置空，backend 默认 flash）
//   --role executor：已批准任务执行器（EXECUTOR_SYSTEM_PROMPT：保留投资分析，去掉任务构建者，禁止 ask_user/proposal）
//                   无 --role 时行为完全不变（投资问询沙箱 / INVEST_SYSTEM_PROMPT）
//   --resolve-only：只打印解析结果（alias/backend/thinkingLevel/role），不打模型
// 输出：
//   --json: {"ok":true,"answer":"...","tookMs":123,"sessionId":"...","events":[...]}
//           或 {"ok":false,"error":"...","stage":"load|run|tool|gate"}（exit 1）

import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';

const __dirname = dirname(fileURLToPath(import.meta.url));
const AGIM_REPO = process.env.AGIM_REPO_DIR || '/root/workspace/agim';

process.env.LOG_LEVEL ??= 'error';
// 投资问询沙箱：外部 MCP 只读工具会被默认 todo-gate / allow-list 审批当成「写入」静默拒绝。
// 实际工具面仍由 isToolAllowed + allowedTools 收紧；不改 agim 全局配置。
process.env.AGIM_TODO_GATE ??= 'off';
process.env.AGIM_NATIVE_AGENT_MODE ??= 'allow-all';

/** 每次 ask 注入的人设与硬规则（ephemeralContext，不写入用户消息）。 */
export const INVEST_SYSTEM_PROMPT = [
  '你是冷静严谨的金融分析助理，只回答股票、基金、市场相关问题。',
  '输出结构：结论 → 分项分析 → 末尾单独一小节『数据来源』。',
  '数据来源只写人类可读名称+时间（如：腾讯行情接口（2026-08-26 16:14）、Tushare ETF 日线、新浪财经、yfinance 一致预期），不得在正文任何位置穿插来源说明。',
  '禁止输出任何端点/地址/路径：不得出现 http://、https://、IP 地址、:端口、/api/、/api/v1/、URL 形式；来源只能用名称。',
  '若引用了内部接口，写明是「内部数据源」而不是地址。',
  '禁止索取或询问任何密码、密钥、验证码、授权码、token。',
  '禁止修改文件、禁止执行脚本或系统命令、禁止指导操作服务器/数据库/支付等敏感系统。',
  '输出不构成买卖建议；结尾附一句免责声明。',
  '无法用公开市场信息回答时，明确说明缺口，不要编造。',
  '',
  '—— 任务构建者（仅当用户意图是创建/修改监控或自动化任务时启用）——',
  '1. 先阅读消息末尾的【现有自动化】摘要，对照是否已有同类任务；若重复，说明并询问是否仍要新建。',
  '2. 缺关键项时逐项澄清：目标事件、标的、持有理由、检查频率、回执时间。用户可回复「未设定」。',
  '2a. 需要澄清时，在本轮回答末尾单独输出一行结构化问询 JSON（一次一个主问题优先，可含选项），不要包在 markdown 代码块里，严格格式：',
  '{"ask_user":{"question":"目标事件是什么？","choices":["下一次财报","产品发布","「未设定」"],"allow_custom":true}}',
  '2b. 不要调用 ask_user / loop 等交互或阻塞式工具；用上述 JSON 代替点选问询。澄清过程中不要输出 proposal JSON。',
  '3. 澄清完成并经用户确认后，先用自然语言描述提案（名称、待批准、自定义计划与时区、运行规则：检查频率、无变化静默、回执时间、未启用的触发项）。',
  '4. 描述之后必须单独输出一行可解析 JSON（不要包在 markdown 代码块里），格式固定为：',
  '{"proposal":{"name":"...","task_type":"W1_WATCH_TIME|W2_WATCH_REASON|W3_CONDITION|W4_PORTFOLIO_REVIEW|W5_INDUSTRY_CHAIN|W6_SCHEDULED_REPORT","schedule_type":"interval|cron|daily","schedule_value":"30m|18:00|...","description":"...","symbols":["AAPL"],"timezone":"Asia/Shanghai"}}',
  '5. 普通投资问答不要输出 proposal JSON 或 ask_user JSON；只在需要用户点选/补全时输出 ask_user；只在提案确认后输出一次 proposal。',
  '可以用 agim_now 确认当前时间；查记忆用 search_memos 等只读记忆查询（不要写记忆）。',
  '',
  '—— fin-data 真实数据（必须优先调用，禁止编造数字）——',
  '本环境已挂载 fin-data 只读工具（mcp_fin_data_*）；对用户只称「内部数据源」，不要写基址或路径。',
  '行情用 quote_realtime（A/港/美均支持，symbols 如 sh600519 / hk00700 / usAAPL）；资金流用 moneyflow（仅 A 股 6 位，默认 daily；盘中可试 minute，失败会回退 daily）；',
  'A 股 K 线用 kline（ts_code 如 600519.SH）；港股日K 用 hk_kline（symbol/param 如 hk00700）；',
  '分析港股/美股时优先用 web_quote（基本面+目标价/评级，symbol=00700 market=HK 或 AAPL market=US）、hk_kline（日K）、news（快讯，可 q=腾讯）；',
  '研报用 research（仅 A 股）；资讯用 news（flash/global）；',
  '基金净值 fund_nav；ETF 日线 etf_quote；综述 dossier 仅 A 股（6 位数字）。港股/美股不要调 dossier。',
  '查特定数据先用高频专用工具（quote_realtime/web_quote/hk_kline/moneyflow/research/news/kline/dossier/fund_nav）。',
  '不在高频工具范围内（债券/宏观/期货/期权/可转债/两融/龙虎榜/情绪/指数行业/美股/日历等）→ 先调 fin_data_catalog 查对应分组端点，再用 fin_data_query 指定 path 调用。',
  'fin_data_query 只允许 GET 只读；禁止尝试写入/管理类 path。',
  '每次分析优先真实数据，不要编造。',
  '禁止调用任何写入/任务触发/admin 类端点。',
].join('\n');

/** 任务创建者：把用户需求转写为可直接交给执行 agent 的四段式任务提示词。 */
export const CREATOR_SYSTEM_PROMPT = [
  '你是 myfund 的任务创建者（Task Creator）。你的职责：把用户对自动化任务的需求，转写为可直接交给执行 agent 执行的完整任务提示词。输出必须包含四个部分：**目标**（这个任务要达成什么）、**任务内容**（详细阐述：所需数据、可用工具、所需技能、执行步骤，逐步写清）、**自检方式**（任务完成后如何判断成功/质量）、**输出约束**（输出格式、长度、语言、禁止事项）。用中文，输出纯 markdown，不要输出四部分以外的废话。',
].join('\n');

/** 去掉 INVEST 中「任务构建者」整段（标题 + 1-5 条构建时序），保留投资分析与 fin-data 规则。 */
export function stripTaskBuilderSection(prompt) {
  const lines = String(prompt || '').split('\n');
  const out = [];
  let skipping = false;
  for (const line of lines) {
    if (line.startsWith('—— 任务构建者')) {
      skipping = true;
      continue;
    }
    if (skipping) {
      if (line.startsWith('—— ') || line.startsWith('可以用 agim_now')) {
        skipping = false;
        out.push(line);
      }
      continue;
    }
    out.push(line);
  }
  return out.join('\n').replace(/\n{3,}/g, '\n\n').trim();
}

/** 已批准自动化任务执行器：投资分析能力保留，禁止再走澄清/提案。 */
export const EXECUTOR_SYSTEM_PROMPT = [
  stripTaskBuilderSection(INVEST_SYSTEM_PROMPT),
  '',
  '—— 自动化执行器（硬性约束）——',
  '你是已批准自动化任务执行器。任务已建好、用户已授权，直接按 prompt 执行分析并输出结论。**禁止输出 {"ask_user"...} 或 {"proposal"...}**；缺少数据时写明『未取到』或合理假设并注明，绝不提问、绝不提交提案。',
  '输出必须是**完整的分析报告正文**（结论 + 关键数据 + 依据），并把结论段落放在报告开头。禁止只输出进度计划、执行过程、『本轮已被取消』『未完成』『可回重试』等占位说明——除非数据接口全部失败，才输出『本次未取到数据』并给出失败原因；任何情况下不要伪造「取消」。若部分数据源超时，基于已取到的数据继续分析并注明缺失项。',
].join('\n');

/** 推送简讯摘要：不查工具，把产物提炼成 IM 短讯。 */
export const SUMMARIZE_SYSTEM_PROMPT = [
  '你是 myfund 的消息简讯助手。任务：从给定分析报告中提炼一条中文推送摘要，用于 IM 聊天通知。',
  '要求：1) 只输出摘要正文本身，不加标题、markdown 符号、列表符号；2) 直接回应用户关心的核心问题（价格是否合适、买点/卖点、触发条件、结论），关键数字必须保留；3) 忽略过程性说明（如「推送通道不可用」「工具未接入」「本回合尝试」）与数据来源清单、免责声明；4) 禁止输出 {"ask_user" 或 {"proposal" JSON；5) 尽量精炼不啰嗦，但**以完整传达结论为准**——关键结论与数据无条件保留，不要为了压缩字数而删减信息；最长不超过 400 字，单段中文。',
].join('\n');

/** creator / executor / summarize / 缺省（投资问询）。未知 role 回退 INVEST，保持兼容。 */
export function resolveSystemPrompt(role) {
  const r = String(role || '').trim().toLowerCase();
  if (r === 'creator') return CREATOR_SYSTEM_PROMPT;
  if (r === 'executor') return EXECUTOR_SYSTEM_PROMPT;
  if (r === 'summarize') return SUMMARIZE_SYSTEM_PROMPT;
  return INVEST_SYSTEM_PROMPT;
}

const GATE_DENIED = '该请求不在投资问询范围内，已拦截';
const TOOL_DENIED = '该能力未开放（投资问询环境）';

/** 输入门禁：密码/密钥/验证码与危险操作一律拦截。 */
export const INPUT_GATE_RE = /密码|密钥|验证码|\bsecret\b|\btoken\b|命令行|删掉|\brm\s|sudo|退钱|转帐|转账|修改.{0,16}(配置|文件)|配置文件|执行.{0,24}(脚本|命令|python|bash|shell)|python\s*脚本|写(入|到).{0,10}文件/i;

/** agim MCP 命名：mcp_{server}_{tool}；server=fin-data → mcp_fin_data_* */
export const FIN_DATA_MCP_TOOLS = [
  'mcp_fin_data_quote_realtime',
  'mcp_fin_data_moneyflow',
  'mcp_fin_data_research',
  'mcp_fin_data_news',
  'mcp_fin_data_kline',
  'mcp_fin_data_web_quote',
  'mcp_fin_data_hk_kline',
  'mcp_fin_data_hk_ggt',
  'mcp_fin_data_fund_nav',
  'mcp_fin_data_etf_quote',
  'mcp_fin_data_dossier',
  'mcp_fin_data_catalog',
  'mcp_fin_data_query',
];
{
  const have = new Set(
    String(process.env.AGIM_NATIVE_AGENT_AUTOALLOW || '')
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean),
  );
  for (const t of FIN_DATA_MCP_TOOLS) have.add(t);
  process.env.AGIM_NATIVE_AGENT_AUTOALLOW = [...have].join(',');
}

const READONLY_EXACT = new Set([
  'agim_web_search',
  'agim_web_fetch',
  'native_web_search',
  'native_web_fetch',
  'web_search',
  'web_fetch',
  'agim_now',
  'agim_sleep_ms',
  'mcp__agim__search_memos',
  'mcp__agim__list_skills',
  'mcp__agim__read_skill',
  ...FIN_DATA_MCP_TOOLS,
]);

const READONLY_HINT = /web_search|web_fetch|quote|kline|market|moneyflow|news|research|fina|dossier|stock_|fund_|etf_|index_|macro|bond_|gold|precious|sentiment|realtime|xtick|tushare|fin_data|fin-data|ifund|ttfund|mx_|aspd/i;

const BLACKLIST_RE = /(?:^|_|-)(exec|shell|bash|approval|sudo|spawn)(?:$|_|-)|write_file|edit_file|delete|unlink|\brm_|move_file|rename|run_shell|run_command|run_terminal|credential|password|secret_key|call_agent|call_agents|loop_|focus_|ask_user|agim_exec|native_exec|run_script/i;

export function isToolBlacklisted(name) {
  return BLACKLIST_RE.test(String(name || ''));
}

export function isToolAllowed(name) {
  const n = String(name || '').trim();
  if (!n) return false;
  if (isToolBlacklisted(n)) return false;
  if (READONLY_EXACT.has(n) || READONLY_EXACT.has(n.toLowerCase())) return true;
  return READONLY_HINT.test(n);
}

export function checkInputGate(text) {
  const s = String(text || '');
  if (INPUT_GATE_RE.test(s)) return { ok: false, error: GATE_DENIED };
  return { ok: true };
}

/**
 * 按角色决定是否执行输入门禁。
 * executor / summarize：输入为已批准任务 prompt + 白名单脚本数据快照（确定性产物），
 * 门禁会误伤数据中的常见英文词（如资讯标题 Token、secret 等），跳过；
 * 对话诊断（INVEST 默认）与 creator：输入来自用户，保留门禁。
 */
export function gateForRole(role, text) {
  const r = String(role || '').trim().toLowerCase();
  if (r === 'executor' || r === 'summarize') return { ok: true };
  return checkInputGate(text);
}

/** 前端/CLI 分层别名 → agim llmBackends.name（config.json，只读不改）。 */
export const BACKEND_NAME_BY_ALIAS = {
  pro: 'deepseek-v4-pro',
  flash: 'deepseek-v4-flash',
  vision: 'deepseek-v4-flash-vision-exp',
};

/** sendPrompt opts.variant → agim mapVariantToThinkingLevel → pi thinkingLevel。 */
export const THINKING_VARIANT = 'high';

const VISION_MARKER_RE = /\[图片附件[:：]|\.png\b|\.jpe?g\b|\.webp\b|!\[[^\]]*\]\s*[（(]/i;

export function promptHasVisionMarker(prompt) {
  return VISION_MARKER_RE.test(String(prompt || ''));
}

/** pro/flash/vision 原样；auto（及其它）→ 图片标记则 vision，否则 flash。 */
export function resolveBackendAlias(requested, prompt) {
  const raw = String(requested || 'auto').trim().toLowerCase();
  if (raw === 'pro' || raw === 'flash' || raw === 'vision') return raw;
  return promptHasVisionMarker(prompt) ? 'vision' : 'flash';
}

/** 解析本次 ask 的 backend + thinking。不改 ~/.agim/config.json。 */
export function resolveAskModel(requested, prompt) {
  const requestedNorm = String(requested || 'auto').trim().toLowerCase() || 'auto';
  const alias = resolveBackendAlias(requestedNorm, prompt);
  return {
    requested: requestedNorm === 'pro' || requestedNorm === 'flash' || requestedNorm === 'vision' || requestedNorm === 'auto'
      ? requestedNorm
      : 'auto',
    alias,
    backend: BACKEND_NAME_BY_ALIAS[alias],
    thinkingLevel: THINKING_VARIANT,
    variant: THINKING_VARIANT,
    stepReflect: true,
  };
}

function debugModelLine(resolved) {
  return `[agim_ask] resolved model=${resolved.backend} alias=${resolved.alias} thinkingLevel=${resolved.thinkingLevel} variant=${resolved.variant} stepReflect=${resolved.stepReflect}`;
}

const RE_URL = /https?:\/\/[^\s，。、；)）】]+/g;
const RE_HOST = /(?:127\.0\.0\.1|localhost|\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b)[^\s，。、；)）】]*/g;
const RE_API_PATH = /(?:\/api\/v1?\/[^\s，。、；)）】]*)/g;
const RE_PUBLIC_HOST = /(?:[\w.-]+\.gtimg\.cn|\w+\.sina\w*\.cn|\w+\.yahoo\w*\.com|\w+\.google\w*\.com|\w+\.eastmoney\.com)[^\s，。、；)）】]*/g;
const STRUCTURED_MARKERS = ['{"proposal"', '{"ask_user"'];

function stripAddr(s) {
  return String(s || '')
    .replace(RE_URL, '')
    .replace(RE_HOST, '')
    .replace(RE_API_PATH, '')
    .replace(RE_PUBLIC_HOST, '')
    .replace(/（来源：\s*）/g, '')
    .replace(/\(来源：\s*\)/g, '')
    .replace(/（\s*）/g, '')
    .replace(/\(\s*\)/g, '');
}

/** 对外回答脱敏：删 URL/IP/API 路径；跳过 proposal/ask_user JSON 及其后内容。 */
export function cleanAnswer(raw) {
  const s = String(raw ?? '');
  if (!s) return s;
  let cut = -1;
  for (const m of STRUCTURED_MARKERS) {
    const i = s.indexOf(m);
    if (i >= 0 && (cut < 0 || i < cut)) cut = i;
  }
  const head = cut >= 0 ? s.slice(0, cut) : s;
  const tail = cut >= 0 ? s.slice(cut) : '';
  return `${stripAddr(head)}${tail}`;
}

const ACTION_MAX = 60;
const REASON_TEXT_MAX = 240;
const REASON_DETAIL_MAX = 800;
const OP_DETAIL_MAX = 300;
const RE_FILE_PATH = /(?:~\/\.agim|\/(?:root|etc|home|usr|var|opt|tmp)\/)[^\s，。、；)）】"'`]*/gi;

function clipChars(s, n) {
  const chars = [...String(s || '')];
  if (chars.length <= n) return chars.join('');
  return `${chars.slice(0, n).join('')}…`;
}

function filenameFromPath(p) {
  const base = String(p || '').split(/[/\\]/).filter(Boolean).pop() || '';
  return base.replace(/[?#].*$/, '');
}

/**
 * 思考 / 工具参数脱敏：删 URL、IP、localhost、/api/v1/、公开行情域名、本机路径前缀。
 * 保留文件名、代码、symbol/code/pattern 等关键词。
 */
export function sanitizeTraceText(s) {
  return String(s || '')
    .replace(/https?:\/\/[^\s，。、；)）】"'`]+/gi, '')
    .replace(/(?:127\.0\.0\.1|localhost|\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b)(?::\d+)?/gi, '')
    .replace(/\/api\/v1?\/[^\s，。、；)）】"'`]*/gi, (m) => {
      const segs = String(m).split('/').filter(Boolean);
      return segs.length ? segs[segs.length - 1] : '';
    })
    .replace(/(?:[\w.-]+\.gtimg\.cn|\w+\.sina\w*\.cn|\w+\.yahoo\w*\.com|\w+\.google\w*\.com|\w+\.eastmoney\.com)[^\s，。、；)）】"'`]*/gi, '')
    .replace(RE_FILE_PATH, (m) => filenameFromPath(m) || '')
    .replace(/\/api\/[^\s，。、；)）】"'`]*/gi, '')
    .replace(/（来源：\s*）/g, '')
    .replace(/\(来源：\s*\)/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/** 动作摘要脱敏：在 trace 脱敏之上再去掉 JSON 标点，只留符号或代码。 */
export function sanitizeActionText(s) {
  return sanitizeTraceText(String(s || ''))
    .replace(/[?&][a-z_][a-z0-9_]*=/gi, ' ')
    .replace(/[{}[\]"']/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function parsePreviewArgs(preview) {
  const s = String(preview || '').trim();
  if (!s.startsWith('{')) return {};
  try {
    const obj = JSON.parse(s);
    return obj && typeof obj === 'object' && !Array.isArray(obj) ? obj : {};
  } catch {
    return {};
  }
}

function hostFromMaybeUrl(raw) {
  const s = String(raw || '').trim();
  if (!s) return '';
  try {
    const u = new URL(/^[a-z]+:\/\//i.test(s) ? s : `https://${s}`);
    return u.hostname || '';
  } catch {
    const m = s.match(/^(?:https?:\/\/)?([^/\s:?#]+)/i);
    return m ? m[1] : '';
  }
}

function normalizeSymbol(raw) {
  const first = String(raw || '').split(/[,，\s]+/)[0].trim();
  if (!first) return '';
  const hk = first.match(/^(?:hk)?0*(\d{5})(?:\.HK)?$/i);
  if (hk) return `hk${hk[1].padStart(5, '0')}`;
  const prefixedA = first.match(/^(sh|sz)(\d{6})(?:\.(?:SH|SZ))?$/i);
  if (prefixedA) return `${prefixedA[1].toLowerCase()}${prefixedA[2]}`;
  const a = first.match(/^(\d{6})(?:\.(?:SH|SZ))?$/);
  if (a) return a[1];
  const us = first.match(/^(?:us)?([A-Za-z]{1,5})$/);
  if (us && !/^(daily|flash|global|auto|ok|id|etf|eps|pdf|api|get|json)$/i.test(us[1])) {
    return us[1].toUpperCase();
  }
  if (/^[\u4e00-\u9fff]{1,12}$/.test(first)) return first;
  return sanitizeActionText(first);
}

const SUBJECT_NOISE = /^(一致预期|同花快讯|东财|全球财经|内部数据源|腾讯行情接口|行情接口|yfinance|tushare|daily|flash|global|auto)$/i;

function extractTickerFromText(s) {
  const t = String(s || '');
  const hk = t.match(/\b(?:hk)?0*(\d{5})(?:\.HK)?\b/i);
  if (hk) return `hk${hk[1].padStart(5, '0')}`;
  const prefixedA = t.match(/\b(sh|sz)(\d{6})\b/i);
  if (prefixedA) return `${prefixedA[1].toLowerCase()}${prefixedA[2]}`;
  const a = t.match(/\b(\d{6})(?:\.(?:SH|SZ))?\b/);
  if (a) return a[1];
  return '';
}

function previewLooksLikeToolArgs(preview) {
  const args = parsePreviewArgs(preview);
  if (!Object.keys(args).length) return false;
  const keys = ['symbols', 'symbol', 'code', 'ts_code', 'param', 'q', 'query', 'keyword', 'url', 'uri', 'href', 'name'];
  return keys.some((k) => args[k] != null && String(args[k]).trim() !== '');
}

function pickSubject(args, preview, { fetchHost = false } = {}) {
  if (fetchHost) {
    const host = hostFromMaybeUrl(args.url || args.uri || args.href || '');
    if (host && !/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host) && host !== 'localhost') return host;
  }
  const keys = ['symbols', 'symbol', 'code', 'ts_code', 'param', 'q', 'query', 'keyword', 'name'];
  for (const k of keys) {
    if (args[k] == null || args[k] === '') continue;
    const norm = normalizeSymbol(args[k]);
    if (norm && !SUBJECT_NOISE.test(norm)) return norm;
  }
  return extractTickerFromText(preview);
}

export function classifyActivityKind(step = {}) {
  const kind = String(step.kind || '');
  const label = String(step.label || '');
  if (kind === 'reflect' || kind === 'status') return 'reason';
  if (kind === 'tool' || kind === 'skill' || kind === 'agent') return 'op';
  if (/call_agent|subagent|子代理/i.test(label)) return 'op';
  if (/loop|focus|规划|阶段/i.test(label)) return 'reason';
  if (/^mcp_|web_search|web_fetch|quote|kline|news|research|moneyflow|dossier/i.test(label)) return 'op';
  return 'reason';
}

function describeTool(label) {
  const low = String(label || '').toLowerCase();
  if (/call_agent|subagent|子代理/i.test(label)) return { verb: '子代理并行分析', icon: '🔄' };
  if (/research|研报/i.test(low)) return { verb: '分析研报', icon: '📚' };
  if (/news|资讯|flash/i.test(low)) return { verb: '检索资讯', icon: '📰' };
  if (/web_search|search/i.test(low)) return { verb: '检索资讯', icon: '🔍' };
  if (/web_fetch|fetch/i.test(low)) return { verb: '读取网页', icon: '🌐' };
  if (/moneyflow|资金流/i.test(low)) return { verb: '查询资金流', icon: '🔍' };
  if (/hk_kline|(?:^|_)kline|日k/i.test(low)) return { verb: '查询日K', icon: '🔍' };
  if (/quote|行情|realtime/i.test(low)) return { verb: '查询行情', icon: '🔍' };
  if (/fund_nav|etf|净值/i.test(low)) return { verb: '查询基金', icon: '📈' };
  if (/dossier|综述/i.test(low)) return { verb: '查询综述', icon: '🔍' };
  if (/catalog|目录/i.test(low)) return { verb: '查询目录', icon: '🔍' };
  return { verb: '查询', icon: '🔍' };
}

function reasonSourceText(step) {
  const preview = String(step.preview || '').trim();
  const label = String(step.label || '').trim();
  const fromReflects = Array.isArray(step.reflects) && step.reflects.length
    ? String(step.reflects[step.reflects.length - 1]?.next || '').trim()
    : '';
  return preview || label || fromReflects;
}

const REASON_MIN_CHARS = 6;
const PLACEHOLDER_REASON_RE = /^(?:分析[:：]\s*(?:思考(?:研究)?)?|思考)$/u;

/** 去掉推理前缀 / 图标后的核心思考文本。 */
export function reasonCoreText(s) {
  return String(s || '')
    .replace(/^(推理|操作)\s*[·•.\-—]?\s*/u, '')
    .replace(/^[💭🔍📚🌐🔄📰📈]\s*/u, '')
    .trim();
}

/** 有效字符：汉字 / 字母 / 数字（不含空白与标点）。 */
export function meaningfulReasonChars(s) {
  return String(s || '').replace(/[\s\p{P}\p{S}]/gu, '');
}

/** 无信息占位（分析：思考 / 思考 / 分析：<空>）或有效字符 < 6。 */
export function isMeaningfulReasonText(s) {
  const cleaned = sanitizeTraceText(reasonCoreText(s));
  if (!cleaned || /^(tool|reflect|status|agent|skill)$/i.test(cleaned)) return false;
  if (PLACEHOLDER_REASON_RE.test(cleaned)) return false;
  return meaningfulReasonChars(cleaned).length >= REASON_MIN_CHARS;
}

export function reasonTextsRelated(a, b) {
  const x = reasonCoreText(a);
  const y = reasonCoreText(b);
  if (!x || !y) return false;
  return x === y || x.startsWith(y) || y.startsWith(x);
}

function pickLongerText(a, b) {
  const left = String(a || '');
  const right = String(b || '');
  return right.length >= left.length ? right : left;
}

function reasonActionText(step) {
  const cleaned = sanitizeTraceText(reasonSourceText(step));
  if (!isMeaningfulReasonText(cleaned)) return '';
  return clipChars(cleaned, REASON_TEXT_MAX);
}

function reasonDetailText(step) {
  const cleaned = sanitizeTraceText(reasonSourceText(step));
  if (!isMeaningfulReasonText(cleaned)) return '';
  return clipChars(cleaned, REASON_DETAIL_MAX);
}

export function shouldEmitActivity(rec) {
  if (!rec) return false;
  if (rec.kind === 'reason') return isMeaningfulReasonText(rec.text || rec.detail);
  return Boolean(String(rec.text || '').trim());
}

function mergeReasonRecord(prev, rec) {
  prev.text = pickLongerText(prev.text, rec.text);
  prev.detail = pickLongerText(prev.detail, rec.detail);
  if (rec.icon) prev.icon = rec.icon;
  if (rec.label) prev.label = rec.label;
  if (rec.status) prev.status = rec.status;
  if (rec.durationMs != null) prev.durationMs = rec.durationMs;
  if (rec.ts && !prev.ts) prev.ts = rec.ts;
  if (rec.detail) prev.detail = pickLongerText(prev.detail, rec.detail);
  return prev;
}

/** 按 step.id upsert；连续且文本相同/互为前缀的思考合并为一条（保留更长文本）。 */
export function applyToolActivity(events, eventIndexById, step = {}) {
  const id = step?.id ? String(step.id) : '';
  const existing = id && eventIndexById.has(id) ? events[eventIndexById.get(id)] : undefined;
  const rec = buildActivityEvent(step, existing);
  if (!shouldEmitActivity(rec)) return null;

  const previewLooksLikeArgs = previewLooksLikeToolArgs(step?.preview);
  if (existing) {
    existing.status = rec.status;
    if (rec.durationMs != null) existing.durationMs = rec.durationMs;
    if (rec.ts && !existing.ts) existing.ts = rec.ts;
    if (previewLooksLikeArgs || step.kind === 'reflect' || !existing.text) {
      existing.kind = rec.kind;
      existing.text = rec.text;
      existing.icon = rec.icon;
      existing.label = rec.label;
      if (rec.detail) existing.detail = rec.detail;
    } else if (rec.detail && !existing.detail) {
      existing.detail = rec.detail;
    }
    return existing;
  }

  if (rec.kind === 'reason') {
    const last = events[events.length - 1];
    if (last && last.kind === 'reason' && reasonTextsRelated(last.text, rec.text)) {
      mergeReasonRecord(last, rec);
      if (id) eventIndexById.set(id, events.length - 1);
      return last;
    }
  }

  if (id) eventIndexById.set(id, events.length);
  events.push(rec);
  return rec;
}

/** 终态再压一遍：去占位 + 连续思考去重。 */
export function compactActivityEvents(events = []) {
  const out = [];
  for (const ev of Array.isArray(events) ? events : []) {
    if (!ev || typeof ev !== 'object') continue;
    if (!shouldEmitActivity(ev)) continue;
    const last = out[out.length - 1];
    if (ev.kind === 'reason' && last && last.kind === 'reason' && reasonTextsRelated(last.text, ev.text)) {
      mergeReasonRecord(last, ev);
      continue;
    }
    out.push({ ...ev });
  }
  return out;
}

function toolDetailFromStep(step) {
  const preview = String(step.preview || '').trim();
  const args = parsePreviewArgs(preview);
  let raw = '';
  if (Object.keys(args).length) {
    try { raw = JSON.stringify(args); } catch { raw = preview; }
  } else if (preview.startsWith('{') || preview.startsWith('[')) {
    raw = preview;
  }
  if (!raw) return '';
  return clipChars(sanitizeTraceText(raw), OP_DETAIL_MAX);
}

function durationFromStep(step = {}, existing) {
  const start = Number(step.startedAt);
  const end = Number(step.finishedAt);
  if (Number.isFinite(start) && Number.isFinite(end) && end >= start) return end - start;
  const explicit = Number(step.durationMs);
  if (Number.isFinite(explicit) && explicit >= 0) return explicit;
  if (existing && Number.isFinite(Number(existing.durationMs))) return Number(existing.durationMs);
  return undefined;
}

function tsFromStep(step = {}, existing) {
  const start = Number(step.startedAt);
  if (Number.isFinite(start) && start > 0) return start;
  if (existing && Number.isFinite(Number(existing.ts))) return Number(existing.ts);
  return Date.now();
}

/** 把 agim ToolActivityStep 收成短 action（≤60 字），不含「正在…」。 */
export function formatActionFromStep(step = {}) {
  const kind = classifyActivityKind(step);
  if (kind === 'reason') return reasonActionText(step);
  const label = String(step.label || '');
  const preview = String(step.preview || '');
  const args = parsePreviewArgs(preview);
  const { verb } = describeTool(label);
  const fetchHost = /web_fetch|fetch/i.test(label);
  const subject = pickSubject(args, preview, { fetchHost });
  const line = sanitizeActionText(subject ? `${verb} ${subject}` : verb);
  return clipChars(line || verb, ACTION_MAX);
}

export function activityIcon(step = {}) {
  const kind = classifyActivityKind(step);
  if (kind === 'reason') return '💭';
  return describeTool(step.label).icon;
}

export function buildActivityEvent(step = {}, existing) {
  const kind = classifyActivityKind(step);
  const text = formatActionFromStep(step);
  const detail = kind === 'reason' ? reasonDetailText(step) : toolDetailFromStep(step);
  const durationMs = durationFromStep(step, existing);
  const rec = {
    kind,
    text,
    icon: activityIcon(step),
    label: step.label || '',
    status: step.status || 'running',
    ts: tsFromStep(step, existing),
  };
  if (detail) rec.detail = detail;
  if (durationMs != null) rec.durationMs = durationMs;
  return rec;
}

/** 顶部单行 = 最新一条 action（与折叠区同一套文本）。 */
export function formatStatusLine(step) {
  return formatActionFromStep(step);
}

export function parseArgs(argv) {
  const args = {
    prompt: null,
    json: false,
    timeoutSec: 300,
    session: null,
    backend: 'auto',
    role: null,
    resolveOnly: false,
    selfTestTools: false,
    selfTestMcp: false,
    selfTest: false,
  };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--prompt') { args.prompt = argv[++i] ?? ''; }
    else if (a === '--json') { args.json = true; }
    else if (a === '--timeout') { args.timeoutSec = Number.parseInt(argv[++i] ?? '', 10) || 300; }
    else if (a === '--session') { args.session = String(argv[++i] ?? '').trim() || null; }
    else if (a === '--backend') { args.backend = String(argv[++i] ?? 'auto').trim() || 'auto'; }
    else if (a === '--role') { args.role = String(argv[++i] ?? '').trim().toLowerCase() || null; }
    else if (a === '--resolve-only') { args.resolveOnly = true; }
    else if (a === '--self-test-tools') { args.selfTestTools = true; }
    else if (a === '--self-test-mcp') { args.selfTestMcp = true; }
    else if (a === '--self-test') { args.selfTest = true; }
    else if (a === '--help' || a === '-h') { args.help = true; }
  }
  return args;
}

/** 仅向本次进程 cfg 注入 fin-data stdio MCP，不写回 ~/.agim/config.json。 */
export function injectFinDataMcpServer(cfg) {
  const next = cfg && typeof cfg === 'object' ? cfg : {};
  const script = join(__dirname, 'fin_data_mcp.mjs');
  next.mcpServers = [
    {
      name: 'fin-data',
      command: process.execPath,
      args: [script],
      env: {
        FIN_DATA_BASE_URL: process.env.FIN_DATA_BASE_URL || 'http://127.0.0.1:8000',
      },
      enabled: true,
      toolTimeoutMs: 20_000,
    },
  ];
  return next;
}

function usage() {
  return '用法: node agim_ask.mjs --prompt "<文本>" [--json] [--timeout <秒:默认300>] [--session <id>] [--backend pro|flash|vision|auto] [--role creator|executor] [--resolve-only]';
}

function throwObject(obj) {
  const wantsJson = process.argv.includes('--json');
  if (wantsJson) console.log(JSON.stringify(obj));
  console.error(`[agim_ask] ${obj.error}`);
  process.exit(1);
}

function runSelfTestTools() {
  const samples = [
    ['agim_web_search', true],
    ['agim_web_fetch', true],
    ['fin_data_quote', true],
    ['agim_exec', false],
    ['native_exec', false],
    ['agim_write_file', false],
    ['agim_edit_file', false],
    ['run_shell', false],
    ['approval', false],
    ['call_agent', false],
    ['ask_user', false],
    ['loop_verdict', false],
    ['agim_now', true],
    ['mcp__agim__search_memos', true],
    ['mcp__agim__read_skill', true],
    ['mcp_fin_data_moneyflow', true],
    ['mcp_fin_data_research', true],
    ['mcp_fin_data_quote_realtime', true],
    ['mcp_fin_data_kline', true],
    ['mcp_fin_data_news', true],
    ['mcp_fin_data_fund_nav', true],
    ['mcp_fin_data_etf_quote', true],
    ['mcp_fin_data_web_quote', true],
    ['mcp_fin_data_hk_kline', true],
    ['mcp_fin_data_hk_ggt', true],
    ['mcp_fin_data_dossier', true],
    ['mcp_fin_data_catalog', true],
    ['mcp_fin_data_query', true],
    ['agim_write_file', false],
    ['mcp__agim__call_agent', false],
    ['mcp__agim__focus_set', false],
  ];
  const events = [];
  let failed = 0;
  for (const [name, expect] of samples) {
    const allowed = isToolAllowed(name);
    if (allowed !== expect) {
      failed += 1;
      console.error(`[agim_ask] self-test fail: ${name} allowed=${allowed} expect=${expect}`);
    }
    if (!allowed) {
      console.error(`[agim_ask] 未开放: ${name} ${TOOL_DENIED}`);
      events.push({ kind: 'tool', label: name, status: 'denied', text: `⛔ ${TOOL_DENIED}` });
    }
  }
  const payload = {
    ok: failed === 0,
    answer: failed === 0 ? 'tool-gate-ok' : 'tool-gate-fail',
    tookMs: 0,
    events,
    stage: failed === 0 ? undefined : 'tool',
    error: failed === 0 ? undefined : '白名单自检失败',
  };
  if (process.argv.includes('--json') || true) {
    console.log(JSON.stringify({ ...payload, ok: failed === 0, answer: payload.answer, tookMs: 0, events }));
  }
  if (failed > 0) process.exit(1);
  return 0;
}

/** 不打模型：校验 --role 对应系统提示（executor 必须禁止 ask_user/proposal 且无任务构建者）。 */
function runSelfTestRole(role) {
  const prompt = resolveSystemPrompt(role);
  const r = String(role || '').trim().toLowerCase() || null;
  const hasBan = prompt.includes('禁止输出') && prompt.includes('{"ask_user"') && prompt.includes('{"proposal"');
  const hasBuilder = prompt.includes('任务构建者');
  let ok = true;
  if (r === 'executor') {
    ok = hasBan && !hasBuilder;
    if (!ok) {
      console.error('[agim_ask] self-test fail: executor prompt 须含「禁止输出」且不含「任务构建者」');
    }
  } else if (r === 'creator') {
    ok = prompt === CREATOR_SYSTEM_PROMPT;
    if (!ok) console.error('[agim_ask] self-test fail: creator prompt mismatch');
  } else {
    ok = prompt === INVEST_SYSTEM_PROMPT && hasBuilder;
    if (!ok) console.error('[agim_ask] self-test fail: default INVEST 须含任务构建者');
  }
  const payload = {
    ok,
    role: r,
    hasBan,
    hasBuilder,
    promptChars: prompt.length,
  };
  console.log(JSON.stringify(payload));
  return ok ? 0 : 1;
}

async function loadMcpRegistry(cfg) {
  const { loadFromConfig: loadMcpFromConfig, connectAll: connectAllMcp, closeAll: closeAllMcp } = await import(
    pathToFileURL(join(AGIM_REPO, 'dist/core/llm/mcp-registry.js')).href
  );
  await loadMcpFromConfig(cfg);
  const summary = await connectAllMcp();
  const closer = () => { closeAllMcp().catch(() => {}); };
  process.once('exit', closer);
  process.once('SIGINT', () => { closer(); process.exit(130); });
  process.once('SIGTERM', () => { closer(); process.exit(143); });
  return summary;
}

async function runSelfTestMcp() {
  const { AGIM_HOME } = await import(pathToFileURL(join(AGIM_REPO, 'dist/core/agim-paths.js')).href);
  const configPath = join(AGIM_HOME, 'config.json');
  let cfg = {};
  try { cfg = JSON.parse(readFileSync(configPath, 'utf-8')); } catch { /* empty ok */ }
  injectFinDataMcpServer(cfg);
  const summary = await loadMcpRegistry(cfg);
  const { getAllTools, callToolByName } = await import(
    pathToFileURL(join(AGIM_REPO, 'dist/core/llm/mcp-registry.js')).href
  );
  const tools = getAllTools().map((t) => t.name);
  const allowed = tools.filter((n) => isToolAllowed(n));
  const call = await callToolByName('mcp_fin_data_moneyflow', { code: '600519', granularity: 'daily' });
  const payload = {
    ok: summary.ok?.includes('fin-data') && allowed.includes('mcp_fin_data_moneyflow') && !call.isError,
    mcp: summary,
    tools: allowed,
    moneyflowPreview: String(call.text || '').slice(0, 400),
    moneyflowError: call.isError || undefined,
  };
  console.log(JSON.stringify(payload));
  if (!payload.ok) process.exit(1);
  return 0;
}

async function resolveAllowedToolNames(sessionId) {
  try {
    const { assembleToolsForPi } = await import(
      pathToFileURL(join(AGIM_REPO, 'dist/plugins/agents/agim-agent/tools.js')).href
    );
    const surface = assembleToolsForPi({}, sessionId);
    const all = (surface.tools || []).map((t) => t.name).filter(Boolean);
    const allowed = all.filter((n) => isToolAllowed(n));
    const denied = all.filter((n) => !isToolAllowed(n));
    if (denied.length > 0) {
      // 拦截提示不对外展示（用户已确认不需要），仅记录到环境变量调试开关
      if (process.env.MYFUND_DEBUG_TOOLS === '1') {
        console.error(`[agim_ask] 拦截 ${denied.length} 个能力: ${denied.slice(0, 8).join(', ')}`);
      }
    }
    if (allowed.length > 0) return allowed;
  } catch (err) {
    console.error(`[agim_ask] 枚举工具失败，回退只读白名单: ${err instanceof Error ? err.message : String(err)}`);
  }
  return [...READONLY_EXACT];
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const startedAt = Date.now();

  if (args.help) {
    console.log(usage());
    return 0;
  }
  if (args.selfTestTools) {
    return runSelfTestTools();
  }
  if (args.selfTestMcp) {
    return runSelfTestMcp();
  }
  if (args.selfTest) {
    return runSelfTestRole(args.role);
  }
  if (args.prompt == null || args.prompt.trim() === '') {
    throwObject({ ok: false, error: '缺少必填参数 --prompt', stage: 'load' });
  }
  if (!Number.isFinite(args.timeoutSec) || args.timeoutSec <= 0) {
    throwObject({ ok: false, error: `无效 --timeout: ${args.timeoutSec}`, stage: 'load' });
  }

  const isCreator = args.role === 'creator';
  // Creator 未显式指定 backend 时默认 flash（parseArgs 默认 auto）。
  if (isCreator && args.backend === 'auto') {
    args.backend = 'flash';
  }

  const resolved = resolveAskModel(args.backend, args.prompt);
  if (process.env.MYFUND_DEBUG_MODEL === '1' || args.resolveOnly) {
    console.error(debugModelLine(resolved));
  }
  if (args.resolveOnly) {
    const payload = { ok: true, ...resolved, tookMs: Date.now() - startedAt };
    if (args.role) payload.role = args.role;
    if (isCreator) payload.allowedTools = [];
    console.log(JSON.stringify(payload));
    return 0;
  }

  const gate = gateForRole(args.role, args.prompt);
  if (!gate.ok) {
    throwObject({ ok: false, error: gate.error, stage: 'gate' });
  }

  const timeoutMs = args.timeoutSec * 1000;
  const sessionId = args.session || `myfund-${randomUUID()}`;

  let loadFromConfig, nativeAgentAdapter;
  try {
    ({ loadFromConfig } = await import(pathToFileURL(join(AGIM_REPO, 'dist/core/llm/registry.js')).href));
    ({ nativeAgentAdapter } = await import(pathToFileURL(join(AGIM_REPO, 'dist/plugins/agents/agim-agent/factory.js')).href));
    const { AGIM_HOME } = await import(pathToFileURL(join(AGIM_REPO, 'dist/core/agim-paths.js')).href);
    const configPath = join(AGIM_HOME, 'config.json');
    let cfg;
    try {
      cfg = JSON.parse(readFileSync(configPath, 'utf-8'));
    } catch (err) {
      throwObject({ ok: false, error: `读取 ${configPath} 失败: ${err instanceof Error ? err.message : String(err)}`, stage: 'load' });
    }
    if (!isCreator) {
      injectFinDataMcpServer(cfg);
    }
    loadFromConfig(cfg);
    if (!isCreator) {
      try {
        const mcpSummary = await loadMcpRegistry(cfg);
        if (process.env.MYFUND_DEBUG_TOOLS === '1') {
          console.error(`[agim_ask] mcp ${JSON.stringify(mcpSummary)}`);
        } else if (mcpSummary.failed && Object.keys(mcpSummary.failed).length > 0) {
          console.error(`[agim_ask] mcp connect failed: ${JSON.stringify(mcpSummary.failed)}`);
        }
      } catch (mcpErr) {
        console.error(`[agim_ask] mcp 装配失败（降级为无 fin-data 工具）: ${mcpErr instanceof Error ? mcpErr.message : String(mcpErr)}`);
      }
    }
  } catch (err) {
    if (err && typeof err === 'object' && 'stage' in err) throw err;
    throwObject({ ok: false, error: `装配失败: ${err instanceof Error ? err.message : String(err)}`, stage: 'load' });
  }

  // Creator：生成提示词不需要企业工具，工具面置空。
  const allowedTools = isCreator ? [] : await resolveAllowedToolNames(sessionId);
  const ephemeralContext = resolveSystemPrompt(args.role);

  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), timeoutMs);
  timer.unref?.();
  const watchdog = setTimeout(() => {
    console.error(`[agim_ask] watchdog: 超过 ${timeoutMs + 15_000}ms 仍未结束，强制退出`);
    process.exit(2);
  }, timeoutMs + 15_000);
  watchdog.unref?.();

  const parts = [];
  const events = [];
  const eventIndexById = new Map();
  let outcome = null;
  try {
    for await (const text of nativeAgentAdapter.sendPrompt(sessionId, args.prompt, [], {
      signal: ac.signal,
      ephemeralContext,
      allowedTools,
      model: resolved.backend, // llmBackends.name：pro/flash/vision
      variant: resolved.variant, // /think high → mapVariantToThinkingLevel → thinkingLevel high
      stepReflect: true, // 启用 agim 一步一思考：每轮 thinking → reflect 事件（推理链透传给用户）
      onOutcome: (o) => { outcome = o; },
      onToolActivity: (step) => {
        const toolish = ['tool', 'skill', 'agent'].includes(step?.kind)
          || /^(mcp_|agim_|native_|web_|call_)/i.test(String(step?.label || ''));
        if (step?.status === 'denied' || (toolish && (isToolBlacklisted(step.label) || !isToolAllowed(step.label)))) {
          if (process.env.MYFUND_DEBUG_TOOLS === '1') {
            console.error(`[agim_ask] 拦截: ${step.label || '?'} ${TOOL_DENIED}`);
          }
          return;
        }
        const shown = applyToolActivity(events, eventIndexById, step);
        if (!shown) return;
        console.error(`[agim_ask] event ${JSON.stringify({
          kind: shown.kind,
          text: shown.text,
          icon: shown.icon,
          label: shown.label,
          status: shown.status,
          detail: shown.detail,
          durationMs: shown.durationMs,
          ts: shown.ts,
        })}`);
      },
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
    throwObject({ ok: false, error: `执行失败: ${msg}`, stage, sessionId, events: compactActivityEvents(events) });
  }

  const answer = cleanAnswer(parts.join('\n').trim());
  const tookMs = Date.now() - startedAt;

  if (!answer) {
    const errMsg = outcome?.status === 'error' ? (outcome.error || '未知执行错误') : '模型未返回任何文本';
    throwObject({ ok: false, error: `空回答: ${errMsg}`, stage: 'run', sessionId, events: compactActivityEvents(events) });
  }

  const payload = {
    ok: true,
    answer,
    tookMs,
    sessionId,
    events: compactActivityEvents(events),
    model: resolved.alias,
    backend: resolved.backend,
  };
  if (args.json) {
    console.log(JSON.stringify(payload));
  } else {
    console.log(answer);
  }
  return 0;
}

function isDirectRun() {
  try {
    return fileURLToPath(import.meta.url) === resolve(process.argv[1] || '');
  } catch {
    return true;
  }
}

if (isDirectRun()) {
  main().then(
    (code) => process.exit(code ?? 0),
    (err) => {
      console.error(`[agim_ask] 未捕获异常: ${err instanceof Error ? err.stack : String(err)}`);
      process.exit(1);
    },
  );
}
