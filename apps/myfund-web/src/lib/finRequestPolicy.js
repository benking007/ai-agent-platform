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
  'adj_factor',
  'anns_d',
  'bak_daily',
  'balancesheet',
  'bc_bestotcqt',
  'bc_otcqt',
  'bis_policy_rate',
  'block_trade',
  'bls_release_calendar',
  'bls_u6',
  'bond_blk',
  'bond_blk_detail',
  'broker_recommend',
  'bse_mapping',
  'cashflow',
  'cb_basic',
  'cb_call',
  'cb_daily',
  'cb_factor_pro',
  'cb_issue',
  'cb_price_chg',
  'cb_rate',
  'cb_rating',
  'cb_share',
  'cctv_news',
  'cftc_comex_gold',
  'cftc_futures_cot',
  'ci_daily',
  'ci_index_member',
  'ci_index_weight_d',
  'cn_annual_release',
  'cn_bop_bpm6',
  'cn_budget_exp',
  'cn_budget_rev',
  'cn_cb_assets',
  'cn_cfets_valuation',
  'cn_cpi',
  'cn_credit_curve',
  'cn_dev_inv',
  'cn_fai',
  'cn_gdp',
  'cn_goods_trade',
  'cn_gov_fund',
  'cn_house_sales',
  'cn_m',
  'cn_pmi',
  'cn_ppi',
  'cn_retail',
  'cn_rmb_credit',
  'cn_schedule',
  'cn_sf_flow',
  'csrc_fund_new',
  'cyq_chips',
  'cyq_perf',
  'daily',
  'daily_basic',
  'daily_info',
  'dc_daily',
  'dc_hot',
  'dc_index',
  'dc_member',
  'disclosure_date',
  'dividend',
  'dol_ui_claims',
  'ecb_fx',
  'ecb_key_rate',
  'ecb_yield_curve',
  'eco_cal',
  'eia_monthly_supply',
  'eia_weekly_petroleum',
  'eia_weekly_stocks',
  'etf_auction',
  'etf_basic',
  'etf_bs_sh_detail',
  'etf_bs_sz_detail',
  'etf_index',
  'etf_limit',
  'etf_mins',
  'etf_sh_cons',
  'etf_share_size',
  'etf_sz_cons',
  'express',
  'factor_list',
  'factor_value',
  'fed_h10_fx',
  'fed_h6_money',
  'fina_audit',
  'fina_indicator',
  'fina_mainbz',
  'fintech_award',
  'forecast',
  'fred_us_macro',
  'fred_us_series',
  'ft_limit',
  'ft_mins',
  'fund_adj',
  'fund_aum_amc_kofia',
  'fund_aum_type_kofia',
  'fund_basic',
  'fund_company',
  'fund_daily',
  'fund_div',
  'fund_factor_pro',
  'fund_flow_kofia',
  'fund_manager',
  'fund_mmf_kofia',
  'fund_nav',
  'fund_overseas_kofia',
  'fund_portfolio',
  'fund_sales_kofia',
  'fund_share',
  'fut_adjfactor',
  'fut_basic',
  'fut_daily',
  'fut_daily_adj',
  'fut_holding',
  'fut_index_daily',
  'fut_inv_weekly',
  'fut_mapping',
  'fut_rcpt_mat',
  'fut_settle',
  'fut_tick',
  'fut_trade_cal',
  'fut_trade_param',
  'fut_trade_param_cfx',
  'fut_trade_param_dce',
  'fut_trade_param_gfe',
  'fut_weekly_detail',
  'fut_weekly_monthly',
  'fut_wsr',
  'fx_daily',
  'fx_midrate',
  'fx_obasic',
  'fx_reserves',
  'gold_reserves',
  'gz_index',
  'hb_labor_ss',
  'hibor',
  'hk_adjfactor',
  'hk_balancesheet',
  'hk_basic',
  'hk_cashflow',
  'hk_daily',
  'hk_daily_adj',
  'hk_fina_indicator',
  'hk_income',
  'hk_mins',
  'hk_tradecal',
  'hm_detail',
  'hm_list',
  'hsgt_top10',
  'idx_anns',
  'idx_factor_pro',
  'idx_mins',
  'income',
  'index_basic',
  'index_classify',
  'index_daily',
  'index_dailybasic',
  'index_global',
  'index_member_all',
  'index_monthly',
  'index_weekly',
  'index_weight',
  'irm_qa_sh',
  'irm_qa_sz',
  'issuer_bullion_holding',
  'kpl_concept_cons',
  'kpl_list',
  'libor',
  'limit_cpt_list',
  'limit_list_d',
  'limit_list_ths',
  'limit_step',
  'lme_closing_stock',
  'major_news',
  'margin',
  'margin_detail',
  'margin_secs',
  'mkt_idx_bmk',
  'monetary_policy',
  'moneyflow',
  'moneyflow_cnt_ths',
  'moneyflow_dc',
  'moneyflow_ind_dc',
  'moneyflow_ind_ths',
  'moneyflow_mkt_dc',
  'moneyflow_ths',
  'monthly',
  'namechange',
  'new_share',
  'news',
  'npr',
  'nyfed_reference_rate',
  'opt_basic',
  'opt_daily',
  'opt_mins',
  'pledge_detail',
  'pledge_stat',
  'repo_daily',
  'report_rc',
  'repurchase',
  'research_report',
  'sdr_reserves',
  'sec_13f_holding',
  'sec_company_facts',
  'sec_filing_index',
  'sec_form4_trade',
  'sf_month',
  'sge_basic',
  'sge_daily',
  'share_float',
  'shibor',
  'shibor_lpr',
  'shibor_quote',
  'slb_len',
  'slb_len_mm',
  'slb_sec',
  'slb_sec_detail',
  'st',
  'stk_account',
  'stk_account_old',
  'stk_ah_comparison',
  'stk_alert',
  'stk_auction',
  'stk_auction_c',
  'stk_auction_o',
  'stk_factor',
  'stk_factor_pro',
  'stk_funding_kofia',
  'stk_high_shock',
  'stk_holdernumber',
  'stk_holdertrade',
  'stk_limit',
  'stk_managers',
  'stk_mins',
  'stk_nineturn',
  'stk_premarket',
  'stk_rewards',
  'stk_seasoned',
  'stk_shock',
  'stk_surv',
  'stk_trend_kofia',
  'stk_week_month_adj',
  'stk_weekly_monthly',
  'stock_basic',
  'stock_basic_history',
  'stock_company',
  'stock_hsgt',
  'stock_st',
  'suspend_d',
  'sw_daily',
  'sw_mins',
  'sz_daily_info',
  'tdx_daily',
  'tdx_index',
  'tdx_member',
  'ths_daily',
  'ths_hot',
  'ths_index',
  'ths_member',
  'top10_cb_holders',
  'top10_floatholders',
  'top10_holders',
  'top_inst',
  'top_list',
  'trade_cal',
  'treasury_auction',
  'treasury_avg_rate',
  'us_adjfactor',
  'us_balancesheet',
  'us_basic',
  'us_bp',
  'us_cashflow',
  'us_daily',
  'us_daily_adj',
  'us_etf_basic',
  'us_etf_constituent',
  'us_etf_daily',
  'us_fina_indicator',
  'us_hs',
  'us_income',
  'us_job_offers',
  'us_pce',
  'us_pmi',
  'us_ppi',
  'us_rs',
  'us_tbr',
  'us_tic_ltn',
  'us_tltr',
  'us_tradecal',
  'us_trltr',
  'us_trycr',
  'us_tycr',
  'us_unemployment',
  'vix_index',
  'weekly',
  'wz_index',
  'yc_cb',
]);

const OPEN_REALTIME_DATASETS = new Set([
  'rt_cb_k',
  'rt_etf_k',
  'rt_etf_min',
  'rt_etf_sz_iopv',
  'rt_fut_min',
  'rt_hk_k',
  'rt_idx_k',
  'rt_idx_min',
  'rt_k',
  'rt_min',
  'rt_sw_k',
]);

function isOpenDatasetPath(text) {
  const prefix = '/v1/datasets/';
  const suffix = '/rows';
  if (!text.startsWith(prefix) || !text.endsWith(suffix)) return false;
  return OPEN_WORKFLOW_DATASETS.has(text.slice(prefix.length, -suffix.length));
}

export function finRequestPolicyViolation(path, method = 'GET') {
  const text = String(path ?? '').trim();
  if (OPEN_REALTIME_DATASETS.has(text.startsWith('/v1/realtime/') ? text.slice('/v1/realtime/'.length) : '') || isOpenDatasetPath(text)) {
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
