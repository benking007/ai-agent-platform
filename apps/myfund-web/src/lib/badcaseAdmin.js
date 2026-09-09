const QUERY_PREVIEW_CHARS = 48;

export const FAIL_CODES = [
  'intent_unknown',
  'field_unsupported',
  'value_out_of_range',
  'composite_untranslatable',
  'upstream_reject',
  'empty_result',
  'policy_blocked',
];

export const FAIL_CODE_LABELS = {
  intent_unknown: '意图不明',
  field_unsupported: '字段不支持',
  value_out_of_range: '取值超范围',
  composite_untranslatable: '组合无法转译',
  upstream_reject: '上游拒绝',
  empty_result: '空结果',
  policy_blocked: '策略拦截',
};

export const DEFAULT_BADCASE_PAGE_SIZE = 20;

function stringValue(value) {
  return value == null ? '' : String(value);
}

export function failCodeLabel(code) {
  const key = stringValue(code).trim();
  if (!key) return '—';
  return FAIL_CODE_LABELS[key] || key;
}

export function isReviewedValue(value) {
  return value === true || value === 1 || value === '1' || value === 'true';
}

export function normalizeBadcase(item = {}) {
  return {
    id: item.id,
    created_at: item.created_at ?? '',
    user_id: item.user_id ?? '',
    surface: stringValue(item.surface).trim(),
    raw_query: stringValue(item.raw_query),
    stage: stringValue(item.stage).trim(),
    fail_code: stringValue(item.fail_code).trim(),
    reason: stringValue(item.reason),
    reviewed: isReviewedValue(item.reviewed),
    review_note: stringValue(item.review_note),
  };
}

export function readTotal(payload, fallback = 0) {
  if (payload == null || Array.isArray(payload) || payload.total == null || payload.total === '') {
    return fallback;
  }
  const total = Number(payload.total);
  return Number.isFinite(total) && total >= 0 ? Math.trunc(total) : fallback;
}

export function normalizeBadcases(payload, translateLabel) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) {
    throw new Error(
      translateLabel
        ? translateLabel('admin.badcasesResponseInvalid')
        : '选股复盘列表响应格式无效',
    );
  }
  const rows = items.map(normalizeBadcase);
  return { items: rows, total: readTotal(payload, rows.length) };
}

export function rawQueryPreview(value, maxChars = QUERY_PREVIEW_CHARS) {
  const chars = [...stringValue(value)];
  if (chars.length <= maxChars) return { text: chars.join(''), truncated: false };
  return { text: `${chars.slice(0, maxChars).join('')}…`, truncated: true };
}

export function buildBadcaseListQuery({
  reviewed,
  fail_code: failCode,
  from,
  to,
  limit,
  offset,
} = {}) {
  const params = new URLSearchParams();
  if (reviewed === true || reviewed === false) params.set('reviewed', String(reviewed));
  else if (reviewed === 'true' || reviewed === 'false') params.set('reviewed', reviewed);
  if (failCode) params.set('fail_code', String(failCode));
  if (from) params.set('from', String(from));
  if (to) params.set('to', String(to));
  if (limit != null && limit !== '') params.set('limit', String(limit));
  if (offset != null && offset !== '') params.set('offset', String(offset));
  return params.toString();
}
