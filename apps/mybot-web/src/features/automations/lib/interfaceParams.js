import { DATA_INTERFACE_PARAMS } from '../data/dataInterfaceParams.js';

const record = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);

export function interfaceParamsKey(api) {
  if (!api || typeof api.method !== 'string' || typeof api.path !== 'string') return '';
  return `${api.method} ${api.path}`;
}

/** Declared query/path specs for a catalog interface; unknown / missing keys → []. */
export function interfaceParamSpecs(api) {
  const key = interfaceParamsKey(api);
  if (!key) return [];
  const list = DATA_INTERFACE_PARAMS[key];
  return Array.isArray(list) ? list : [];
}

/** Split stored params into declared form values vs undeclared extras. Non-objects yield empty sides. */
export function splitInterfaceParams(params, declared = []) {
  const source = record(params) ? params : {};
  const names = new Set(declared.map((item) => item?.name).filter(Boolean));
  const form = {};
  const extra = {};
  for (const spec of declared) {
    if (spec?.name && Object.hasOwn(source, spec.name)) form[spec.name] = source[spec.name];
  }
  for (const [key, value] of Object.entries(source)) {
    if (!names.has(key)) extra[key] = value;
  }
  return { form, extra };
}

/** Widget display string. Empty means “do not send”. */
export function formValueFromParam(spec, value) {
  if (value === undefined || value === null) return '';
  if (spec?.type === 'boolean') {
    if (value === true || value === 'true') return 'true';
    if (value === false || value === 'false') return 'false';
    return '';
  }
  if (spec?.type === 'array') {
    if (Array.isArray(value)) return value.map((item) => String(item)).join(',');
    return String(value);
  }
  return String(value);
}

/** Coerce a widget value back to a JSON param. Empty / blank → omit (undefined). */
export function paramValueFromForm(spec, raw) {
  if (raw === undefined || raw === null) return undefined;
  if (typeof raw === 'string' && raw.trim() === '') return undefined;
  const type = spec?.type;
  if (type === 'boolean') {
    if (raw === true || raw === 'true') return true;
    if (raw === false || raw === 'false') return false;
    return undefined;
  }
  if (type === 'number') {
    if (typeof raw === 'number' && Number.isFinite(raw)) return raw;
    const number = Number(String(raw).trim());
    return Number.isFinite(number) ? number : String(raw);
  }
  if (type === 'enum') {
    const options = Array.isArray(spec?.enum) ? spec.enum : [];
    const match = options.find((option) => option === raw || String(option) === String(raw));
    return match !== undefined ? match : (typeof raw === 'string' ? raw : String(raw));
  }
  if (type === 'array') {
    if (Array.isArray(raw)) return raw.length ? raw : undefined;
    const parts = String(raw).split(',').map((item) => item.trim()).filter(Boolean);
    return parts.length ? parts : undefined;
  }
  return typeof raw === 'string' ? raw : String(raw);
}

function parseExtraObject(extraText, fallback) {
  if (typeof extraText !== 'string') return fallback;
  const trimmed = extraText.trim();
  if (!trimmed) return {};
  try {
    const parsed = JSON.parse(trimmed);
    if (record(parsed)) return parsed;
    return fallback;
  } catch {
    return fallback;
  }
}

/**
 * Merge declared form values with the advanced JSON object.
 * Rules (predictable, declared-wins):
 *  - Form values for declared names always overwrite the same key from custom JSON.
 *  - Empty form value omits that declared name (does not fall back to custom JSON).
 *  - Custom JSON supplies only undeclared keys.
 *  - extraText omitted → keep previous undeclared keys.
 *  - extraText empty → drop undeclared keys.
 *  - extraText invalid / non-object (array, scalar) → keep previous undeclared keys.
 *  - previousParams non-object → treat as {}.
 */
export function mergeInterfaceParams({ form = {}, extraText, previousParams = {}, declared = [] } = {}) {
  const names = new Set(declared.map((item) => item?.name).filter(Boolean));
  const previous = record(previousParams) ? previousParams : {};
  const previousExtra = {};
  for (const [key, value] of Object.entries(previous)) {
    if (!names.has(key)) previousExtra[key] = value;
  }
  const extra = extraText === undefined ? previousExtra : parseExtraObject(extraText, previousExtra);
  const result = {};
  for (const [key, value] of Object.entries(extra)) {
    if (!names.has(key)) result[key] = value;
  }
  for (const spec of declared) {
    if (!spec?.name) continue;
    const raw = Object.hasOwn(form, spec.name) ? form[spec.name] : undefined;
    const value = paramValueFromForm(spec, raw);
    if (value !== undefined) result[spec.name] = value;
  }
  return result;
}
