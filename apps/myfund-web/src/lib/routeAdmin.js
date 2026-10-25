export const ROUTE_ADMIN_TABS = [
  { id: 'keywords', labelKey: 'admin.routeTabKeywords' },
  { id: 'triggers', labelKey: 'admin.routeTabTriggers' },
  { id: 'bank', labelKey: 'admin.routeTabBank' },
  { id: 'examples', labelKey: 'admin.routeTabExamples' },
];

export const DEFAULT_EXAMPLE_STATUS = 'pending_review';

export function normalizeRouteRow(item = {}) {
  return {
    id: item.id,
    group_name: String(item.group_name ?? ''),
    pattern: String(item.pattern ?? ''),
    match_type: item.match_type === 'regex' ? 'regex' : 'contains',
    destination: String(item.destination ?? ''),
    intent: String(item.intent ?? ''),
    reason: String(item.reason ?? ''),
    gold_route: String(item.gold_route ?? ''),
    source: String(item.source ?? ''),
    enabled: item.enabled !== false && item.enabled !== 0 && item.enabled !== '0',
    priority: Number.isFinite(Number(item.priority)) ? Number(item.priority) : 0,
    created_at: item.created_at ?? '',
    updated_at: item.updated_at ?? '',
  };
}

export function rowsFromResponse(payload, translateLabel, emptyKey) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) {
    throw new Error(translateLabel ? translateLabel(emptyKey) : '路由词表响应格式无效');
  }
  return items.map(normalizeRouteRow);
}

export function banksFromResponse(payload, translateLabel) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) {
    throw new Error(translateLabel ? translateLabel('admin.routeBankResponseInvalid') : '题库列表响应格式无效');
  }
  return items.map((item) => ({
    id: item.id,
    version: String(item.version ?? ''),
    status: String(item.status ?? ''),
    source: String(item.source ?? ''),
    created_by: item.created_by ?? null,
    created_at: item.created_at ?? '',
    bank: item.bank && typeof item.bank === 'object' ? item.bank : null,
  }));
}

export function examplesFromResponse(payload, translateLabel) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) {
    throw new Error(translateLabel ? translateLabel('admin.routeExampleResponseInvalid') : '样例列表响应格式无效');
  }
  return {
    total: Number.isFinite(Number(payload?.total)) ? Number(payload.total) : items.length,
    items: items.map((item) => ({
      id: item.id,
      text: String(item.text ?? ''),
      gold_route: String(item.gold_route ?? ''),
      source: String(item.source ?? ''),
      status: String(item.status ?? ''),
      created_at: item.created_at ?? '',
    })),
  };
}

export function routeCriteriaRows(bank) {
  const questions = Array.isArray(bank?.questions) ? bank.questions : [];
  const route = questions.find((item) => item?.id === 'route');
  const options = Array.isArray(route?.options) ? route.options : [];
  return options.map((opt) => ({
    id: String(opt.id ?? ''),
    label: String(opt.label ?? ''),
    destination: String(opt.destination ?? ''),
    criteria: String(opt.criteria ?? ''),
    examples: Array.isArray(opt.examples) ? opt.examples.map((item) => String(item)) : [],
  }));
}

export function applyCriteriaPatches(bank, patches) {
  const next = structuredClone(bank || {});
  const questions = Array.isArray(next.questions) ? next.questions : [];
  const route = questions.find((item) => item?.id === 'route');
  if (!route || !Array.isArray(route.options)) return next;
  route.options = route.options.map((opt) => {
    const patch = patches?.[opt.id];
    if (patch == null) return opt;
    return { ...opt, criteria: String(patch) };
  });
  return next;
}

export function keywordQuery(filters = {}) {
  const params = new URLSearchParams();
  if (filters.group_name) params.set('group_name', String(filters.group_name));
  if (filters.enabled === true || filters.enabled === false) {
    params.set('enabled', String(filters.enabled));
  }
  const query = params.toString();
  return `/admin/route-keywords${query ? `?${query}` : ''}`;
}

export function triggerQuery(filters = {}) {
  const params = new URLSearchParams();
  if (filters.group_name) params.set('group_name', String(filters.group_name));
  if (filters.enabled === true || filters.enabled === false) {
    params.set('enabled', String(filters.enabled));
  }
  const query = params.toString();
  return `/admin/route-triggers${query ? `?${query}` : ''}`;
}

export function exampleQuery(filters = {}) {
  const params = new URLSearchParams();
  if (filters.status) params.set('status', String(filters.status));
  if (filters.gold_route) params.set('gold_route', String(filters.gold_route));
  if (filters.limit != null) params.set('limit', String(filters.limit));
  if (filters.offset != null) params.set('offset', String(filters.offset));
  const query = params.toString();
  return `/admin/route-examples${query ? `?${query}` : ''}`;
}
