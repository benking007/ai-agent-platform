/**
 * data_api 节点对 fin-data 的请求策略——后端 app/workflow/fin_policy.py 的同构镜像（ADR-0002）。
 *
 * 所有参数来自契约副本 workflowContract.js 的 data_api 节；判定结果用与后端一致的违规码
 * （prefix / traversal / template / segment / normalize / deny / post）表达，
 * services/invstbot/tests/test_workflow_catalog_drift.py 会用 fin-data 全部路由逐条比对两端结论。
 *
 * 与后端唯一的已知差异：后端还认 MYFUND_WORKFLOW_FIN_POST_ALLOW 环境变量临时放行的 POST；
 * 那是运维应急阀，前端目录不体现——要让端点可选，请写进契约 post_allow_exact。
 */
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { WORKFLOW_NODE_CONTRACT } from './workflowContract.js';

const POLICY = WORKFLOW_NODE_CONTRACT.data_api;
export const FIN_PATH_PREFIX = POLICY.path_prefix;
export const FIN_DENY_SEGMENTS = Object.freeze(new Set(POLICY.deny_segments));
export const FIN_POST_ALLOW_EXACT = Object.freeze(new Set(POLICY.post_allow_exact));
export const FIN_POST_ALLOW_PREFIXES = POLICY.post_allow_prefixes;
export const FIN_SECURITY_PARAM_NAMES = Object.freeze(new Set(POLICY.path_param_inference.security));
export const FIN_DATE_PARAM_NAMES = Object.freeze(new Set(POLICY.path_param_inference.date));
const SEGMENT_RE = new RegExp(POLICY.path_segment_pattern);
const PATH_PARAM_RE = new RegExp(POLICY.path_param_pattern);

export const FIN_VIOLATION_CODES = Object.freeze([
  'prefix', 'traversal', 'template', 'segment', 'normalize', 'deny', 'post',
]);

export function finPathHasTraversal(path) {
  const text = String(path ?? '');
  return text.includes('..') || text.slice(1).includes('//') || /\s/.test(text)
    || text.includes('?') || text.includes('#');
}

function normalizedPath(text) {
  try {
    return new URL(`http://fin-data${text}`).pathname;
  } catch {
    return '';
  }
}

/** 违规码或 null（放行）。与后端 fin_request_policy_violation 逐条同序。 */
const OPEN_WORKFLOW_DATASETS = new Set([
  'daily',
  'balancesheet',
  'block_trade',
  'cashflow',
  'cb_basic',
  'cb_call',
  'cb_daily',
  'cb_factor_pro',
  'cb_issue',
  'cb_price_chg',
  'cn_cpi',
  'cn_gdp',
  'cn_m',
  'cn_pmi',
  'cn_ppi',
  'cyq_chips',
  'cyq_perf',
  'daily_basic',
  'dividend',
  'fina_indicator',
  'ft_limit',
  'fund_basic',
  'fund_div',
  'fund_nav',
  'fund_portfolio',
  'fut_basic',
  'fut_daily',
  'fut_holding',
  'fut_mapping',
  'fut_settle',
  'fut_wsr',
  'fx_daily',
  'fx_obasic',
  'income',
  'limit_cpt_list',
  'limit_list_d',
  'limit_list_ths',
  'limit_step',
  'margin',
  'margin_detail',
  'margin_secs',
  'opt_basic',
  'repurchase',
  'sf_month',
  'share_float',
  'shibor',
  'shibor_lpr',
  'stk_limit',
  'stock_basic',
  'stock_company',
  'top_list',
  'yc_cb',
]);

function isOpenDatasetPath(text) {
  const prefix = '/v1/datasets/';
  const suffix = '/rows';
  if (!text.startsWith(prefix) || !text.endsWith(suffix)) return false;
  return OPEN_WORKFLOW_DATASETS.has(text.slice(prefix.length, -suffix.length));
}

export function finRequestPolicyViolation(path, method = 'GET') {
  const text = String(path ?? '').trim();
  if (text === '/v1/realtime/rt_k' || isOpenDatasetPath(text)) {
    if (String(method || 'GET').toUpperCase() !== 'GET') return 'post';
    return null;
  }
  if (!text.startsWith(FIN_PATH_PREFIX)) return 'prefix';
  if (finPathHasTraversal(text)) return 'traversal';
  if (text.includes('{') || text.includes('}')) return 'template';
  const segments = text.slice(1).split('/');
  if (segments.some((seg) => !SEGMENT_RE.test(seg))) return 'segment';
  if (normalizedPath(text) !== text) return 'normalize';
  if (segments.some((seg) => FIN_DENY_SEGMENTS.has(seg))) return 'deny';
  if (String(method || 'GET').toUpperCase() === 'POST'
    && !(FIN_POST_ALLOW_EXACT.has(text) || FIN_POST_ALLOW_PREFIXES.some((prefix) => text.startsWith(prefix)))) {
    return 'post';
  }
  return null;
}

/** 模板段参数名（按出现顺序）；含无法识别的 { } 形状时返回 []（不可绑定）。 */
export function pathTemplateParams(path) {
  const text = String(path ?? '');
  if (!text.includes('{') && !text.includes('}')) return [];
  const names = [];
  for (const segment of text.split('/')) {
    if (!segment.includes('{') && !segment.includes('}')) continue;
    const match = PATH_PARAM_RE.exec(segment);
    if (!match) return [];
    names.push(match[1]);
  }
  return names;
}

function substitute(path, values) {
  return String(path ?? '').split('/').map((segment) => {
    const match = segment.includes('{') ? PATH_PARAM_RE.exec(segment) : null;
    return match ? values[match[1]] : segment;
  }).join('/');
}

/** 「可运行面」判定：具体路径直接过策略；可绑定模板用占位值探测（与后端 fin_request_runnable_violation 一致）。 */
export function finRequestRunnableViolation(path, method = 'GET') {
  const text = String(path ?? '').trim();
  const names = pathTemplateParams(text);
  if (names.length === 0) return finRequestPolicyViolation(text, method);
  return finRequestPolicyViolation(substitute(text, Object.fromEntries(names.map((name) => [name, 'x']))), method);
}

/** 路径参数是否能在运行期由任务目标（标的代码）或当日日期推断出来。 */
export function isInferablePathParam(name) {
  return FIN_SECURITY_PARAM_NAMES.has(name) || FIN_DATE_PARAM_NAMES.has(name);
}

function slotText(value) {
  if (value === null || value === undefined) return null;
  if (typeof value === 'string') return value.trim() || null;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return '';
}

/**
 * 用节点 params 绑定模板段，镜像后端 bind_fin_path_template。
 * 返回 { path, template, bound, missing, invalid }；path 为空表示未绑定成功。
 */
export function bindFinPathTemplate(path, params) {
  const template = String(path ?? '').trim();
  const names = pathTemplateParams(template);
  if (names.length === 0) return { path: template, template, bound: {}, missing: [], invalid: [] };
  const source = params && typeof params === 'object' && !Array.isArray(params) ? params : {};
  const bound = {};
  const missing = [];
  const invalid = [];
  for (const name of names) {
    const text = slotText(source[name]);
    if (text === null) missing.push(name);
    else if (!SEGMENT_RE.test(text)) invalid.push(name);
    else bound[name] = text;
  }
  if (missing.length || invalid.length) return { path: '', template, bound, missing, invalid };
  return { path: substitute(template, bound), template, bound, missing, invalid };
}

/** 工作流画布可选的数据接口 = fin-data 全量目录中策略可运行的条目（含可绑定模板）。 */
export const WORKFLOW_DATA_INTERFACES = Object.freeze(
  DATA_INTERFACES.filter((item) => finRequestRunnableViolation(item.path, item.method) === null),
);
