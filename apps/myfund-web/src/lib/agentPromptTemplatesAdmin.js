const TYPE_RE = /^[a-z][a-z0-9_.-]{0,63}$/;
const PLACEHOLDER_RE = /\{\{\s*([a-z][a-z0-9_]*)\s*\}\}/gi;

export function findPlaceholders(body) {
  const names = [];
  const text = String(body || '');
  for (const match of text.matchAll(PLACEHOLDER_RE)) {
    const name = String(match[1] || '').toLowerCase();
    if (name && !names.includes(name)) names.push(name);
  }
  return names.sort();
}

export function normalizeTemplate(item) {
  if (!item || typeof item !== 'object') return null;
  const key = typeof item.key === 'string' ? item.key.trim() : '';
  if (!key) return null;
  const rawTypes = Array.isArray(item.applicable_types) ? item.applicable_types : [];
  const templateBody = typeof item.template_body === 'string' ? item.template_body : '';
  return {
    key,
    name: typeof item.name === 'string' && item.name.trim() ? item.name : key,
    template_body: templateBody,
    enabled: item.enabled === true || item.enabled === 1 || item.enabled === '1',
    version: Number.isFinite(Number(item.version)) ? Number(item.version) : 0,
    applicable_types: [...new Set(
      rawTypes.map((value) => String(value).trim().toLowerCase()).filter(Boolean),
    )],
    placeholders: Array.isArray(item.placeholders) && item.placeholders.length
      ? [...new Set(item.placeholders.map((value) => String(value).trim().toLowerCase()).filter(Boolean))].sort()
      : findPlaceholders(templateBody),
  };
}

export function normalizeTemplates(payload) {
  const items = Array.isArray(payload?.items) ? payload.items : [];
  return items.map((item) => normalizeTemplate(item)).filter(Boolean);
}

export function formatApplicableTypes(types) {
  return (Array.isArray(types) ? types : []).join(', ');
}

export function parseApplicableTypes(text) {
  const parts = String(text || '')
    .split(/[,，\s]+/)
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean);
  return [...new Set(parts)];
}

export function applicableTypesError(types) {
  if (!Array.isArray(types) || types.length === 0) return 'required';
  if (types.some((item) => !TYPE_RE.test(item))) return 'invalid';
  return '';
}

export function templateDraft(item) {
  return {
    name: item?.name || '',
    template_body: item?.template_body || '',
    enabled: Boolean(item?.enabled),
    applicable_types: formatApplicableTypes(item?.applicable_types),
  };
}

export function draftsEqual(left, right) {
  return Boolean(left)
    && Boolean(right)
    && left.name === right.name
    && left.template_body === right.template_body
    && left.enabled === right.enabled
    && left.applicable_types === right.applicable_types;
}
