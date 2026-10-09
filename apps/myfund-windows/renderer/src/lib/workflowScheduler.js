/** Scheduler / sentinel workflow helpers. Field names are frozen with the backend contract. */

import { WORKFLOW_NODE_CONTRACT as CONTRACT } from './workflowContract.js';

// Sentinel vocabulary derives from the shared contract (ADR-0001); only UI-side defaults live here.
const SENTINEL = CONTRACT.sentinel;
export const SENTINEL_NODE_TYPES = Object.freeze([...SENTINEL.types]);
export const GATE_OPS = Object.freeze([...SENTINEL.ops]);
export const WATCH_ACTIONS = Object.freeze([...SENTINEL.watch_actions]);
export const GATE_ON_MISS = SENTINEL.gate_on_miss;
export const FIELD_ROLES = Object.freeze([...SENTINEL.field_roles]);
export const DEFAULT_COMPARE_LAST_FIELD = 'last';
export const FIELD_ROLE_GROUP_ORDER = Object.freeze(
  Object.fromEntries(FIELD_ROLES.map((role, index) => [role, index])),
);
export const MIN_WATCH_INTERVAL_SEC = SENTINEL.watch.min_interval_sec;
export const DEFAULT_WATCH_INTERVAL_SEC = SENTINEL.watch.default_interval_sec;
export const DEFAULT_WATCH_COOLDOWN_SEC = SENTINEL.watch.default_cooldown_sec;
export const MAX_WATCH_DAILY_LIMIT = SENTINEL.watch.daily_limit_max;
export const DEFAULT_WATCH_ACTION = SENTINEL.watch.default_action;
export const DEFAULT_WATCH_OFF_HOURS = false;

const GATE_OP_SET = new Set(GATE_OPS);
const WATCH_ACTION_SET = new Set(WATCH_ACTIONS);
const NO_HIT_STATUSES = new Set(['no_hit', 'nohit', 'silent']);

const record = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const text = (value, fallback = '') => typeof value === 'string' ? value : fallback;

function jsonValue(value, seen = new Set(), depth = 0) {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return value;
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'object' || seen.has(value) || depth > 40) return null;
  seen.add(value);
  const result = Array.isArray(value)
    ? value.map((item) => jsonValue(item, seen, depth + 1))
    : Object.fromEntries(Object.entries(value)
      .filter(([key]) => !['__proto__', 'constructor', 'prototype'].includes(key))
      .map(([key, item]) => [key, jsonValue(item, seen, depth + 1)]));
  seen.delete(value);
  return result;
}

export function isSentinelNodeType(type) {
  return SENTINEL_NODE_TYPES.includes(type);
}

export function isGateOp(op) {
  return GATE_OP_SET.has(String(op || '').trim());
}

export function gateOpOf(raw) {
  const op = text(raw).trim();
  return GATE_OP_SET.has(op) ? op : '';
}

export function watchActionOf(raw) {
  const action = text(raw).trim();
  return WATCH_ACTION_SET.has(action) ? action : DEFAULT_WATCH_ACTION;
}

export function watchOffHoursOf(raw) {
  return raw === true;
}

export function optionalPositiveInt(raw) {
  if (raw == null || raw === '') return undefined;
  const number = typeof raw === 'number' ? raw : Number(String(raw).trim());
  if (!Number.isFinite(number) || number <= 0) return undefined;
  return Math.trunc(number);
}

export function intOrDefault(raw, fallback) {
  if (raw == null || raw === '') return fallback;
  const number = typeof raw === 'number' ? raw : Number(String(raw).trim());
  if (!Number.isFinite(number)) return fallback;
  return Math.trunc(number);
}

function paramsOf(raw) {
  return record(raw) ? jsonValue(raw) || {} : {};
}

function gateValueOf(raw, op) {
  if (op === 'truthy') {
    if (raw === undefined || raw === null || raw === '') return undefined;
    return jsonValue(raw);
  }
  if (raw === undefined || raw === null) return '';
  if (typeof raw === 'number' && Number.isFinite(raw)) return raw;
  if (typeof raw === 'boolean') return raw;
  if (typeof raw === 'string') return raw;
  const next = jsonValue(raw);
  return next == null ? '' : next;
}

export function hasGateValue(data) {
  const op = gateOpOf(data?.op);
  if (op === 'truthy') return true;
  if (text(data?.compareField ?? data?.compare_field).trim()) return true;
  const value = data?.value;
  if (value === undefined || value === null) return false;
  if (typeof value === 'string') return value.trim() !== '';
  return true;
}

export function normalizeDataScriptData(input) {
  const d = record(input) ? input : {};
  const timeoutSec = optionalPositiveInt(d.timeoutSec ?? d.timeout_sec);
  const note = text(d.note).trim();
  return {
    scriptKey: text(d.scriptKey ?? d.script_key).trim(),
    scriptLabel: text(d.scriptLabel ?? d.script_label),
    scriptLabelEn: text(d.scriptLabelEn ?? d.script_label_en),
    params: paramsOf(d.params),
    ...(timeoutSec != null ? { timeoutSec } : {}),
    ...(note ? { note } : {}),
  };
}

function compareFieldOf(raw) {
  return text(raw?.compareField ?? raw?.compare_field).trim();
}

export function normalizeGateData(input) {
  const d = record(input) ? input : {};
  const op = gateOpOf(d.op);
  const compareField = compareFieldOf(d);
  if (compareField) {
    const sourceNodeId = text(d.sourceNodeId).trim();
    return {
      field: text(d.field).trim(),
      op,
      compareField,
      onMiss: GATE_ON_MISS,
      ...(sourceNodeId ? { sourceNodeId } : {}),
    };
  }
  const value = gateValueOf(d.value, op);
  const sourceNodeId = text(d.sourceNodeId).trim();
  return {
    field: text(d.field).trim(),
    op,
    ...(value === undefined ? {} : { value }),
    ...(['between', 'not_between'].includes(op) && d.value2 !== undefined ? { value2: d.value2 } : {}),
    onMiss: GATE_ON_MISS,
    ...(sourceNodeId ? { sourceNodeId } : {}),
  };
}

export function normalizeWatchData(input) {
  const d = record(input) ? input : {};
  const script = normalizeDataScriptData(d);
  const op = gateOpOf(d.op);
  const compareField = compareFieldOf(d);
  const value = compareField ? undefined : gateValueOf(d.value, op);
  const intervalPresent = d.intervalSec != null || d.interval_sec != null;
  const intervalSec = intervalPresent
    ? intOrDefault(d.intervalSec ?? d.interval_sec, Number.NaN)
    : DEFAULT_WATCH_INTERVAL_SEC;
  return {
    scriptKey: script.scriptKey,
    scriptLabel: script.scriptLabel,
    scriptLabelEn: script.scriptLabelEn,
    params: script.params,
    intervalSec: Number.isFinite(intervalSec) ? intervalSec : DEFAULT_WATCH_INTERVAL_SEC,
    field: text(d.field).trim(),
    op,
    ...(compareField ? { compareField } : {}),
    ...(value === undefined ? {} : { value }),
    ...(['between', 'not_between'].includes(op) && d.value2 !== undefined ? { value2: d.value2 } : {}),
    cooldownSec: intOrDefault(d.cooldownSec ?? d.cooldown_sec, DEFAULT_WATCH_COOLDOWN_SEC),
    dailyLimit: Math.min(MAX_WATCH_DAILY_LIMIT, Math.max(0, intOrDefault(d.dailyLimit, 0))),
    action: watchActionOf(d.action),
    offHours: watchOffHoursOf(d.offHours ?? d.off_hours),
  };
}

export function scriptLabelOf(data, lang = 'zh') {
  const d = record(data) ? data : {};
  if (lang === 'en') return text(d.scriptLabelEn).trim() || text(d.scriptLabel).trim() || text(d.scriptKey).trim();
  return text(d.scriptLabel).trim() || text(d.scriptLabelEn).trim() || text(d.scriptKey).trim();
}

export function preferEnglishUi(language) {
  return language === 'en';
}

function distinctText(value, other) {
  const next = text(value).trim();
  return next && next !== text(other).trim() ? next : '';
}

/** Primary/secondary bilingual names. Empty sides are omitted; both missing → fallback. */
export function bilingualNames({ zh, en, fallback } = {}, language = 'zh') {
  const zhName = text(zh).trim();
  const enName = text(en).trim();
  const key = text(fallback).trim();
  const distinctZh = distinctText(zhName, enName);
  const distinctEn = distinctText(enName, zhName);
  if (preferEnglishUi(language)) {
    const primary = distinctEn || enName || key || zhName;
    const secondary = distinctZh && distinctZh !== primary
      ? distinctZh
      : (!distinctEn && key && key !== primary ? key : '');
    return { primary, secondary };
  }
  const primary = distinctZh || zhName || key || enName;
  const secondary = distinctEn && distinctEn !== primary
    ? distinctEn
    : (!distinctEn && key && key !== primary ? key : '');
  return { primary, secondary };
}

export function scriptPickerDisplay(script, language = 'zh') {
  return bilingualNames({
    zh: script?.labelZh ?? script?.title,
    en: script?.labelEn ?? script?.titleEn,
    fallback: script?.key ?? script?.scriptKey,
  }, language);
}

export function formatScriptOptionLabel(script, language = 'zh', t) {
  const { primary, secondary } = scriptPickerDisplay(script, language);
  if (!secondary) return primary;
  return typeof t === 'function'
    ? String(t('workflowNode.bilingualPair', { primary, secondary })).trim()
    : `${primary} ${secondary}`;
}

export function gateFieldPickerDisplay(field, language = 'zh') {
  const path = text(field?.path).trim();
  const names = bilingualNames({
    zh: field?.label,
    en: field?.labelEn,
    fallback: '',
  }, language);
  const primary = names.primary || path;
  const secondary = names.secondary && names.secondary !== path ? names.secondary : '';
  const pathText = path && path !== primary && path !== secondary ? path : '';
  return { primary, secondary, path: pathText };
}

/** Closed picker echo: human name when the stored path matches a known field. */
export function gateFieldPickerEcho(value, options, language = 'zh') {
  const path = typeof value === 'string' ? value : '';
  const field = findGateField(path, options);
  if (!field) return path;
  return gateFieldPickerDisplay(field, language).primary || path;
}

export function formatGateFieldOptionLabel(field, language = 'zh', t) {
  const { primary, secondary } = gateFieldPickerDisplay(field, language);
  if (!secondary) return primary;
  return typeof t === 'function'
    ? String(t('workflowNode.bilingualPair', { primary, secondary })).trim()
    : `${primary} ${secondary}`;
}

const OP_I18N = Object.freeze({
  eq: 'opEq',
  ne: 'opNe',
  gt: 'opGt',
  gte: 'opGte',
  lt: 'opLt',
  lte: 'opLte',
  contains: 'opContains',
  truthy: 'opTruthy',
});

export function gateOpLabelKey(op) {
  if (['between', 'not_between'].includes(op)) return `flow.indicator.${op}`;
  return OP_I18N[op] ? `workflowNode.${OP_I18N[op]}` : '';
}

const CONDITION_COMPARE_OP_I18N = Object.freeze({
  lt: 'conditionOpBelow',
  lte: 'conditionOpBelowEq',
  gt: 'conditionOpAbove',
  gte: 'conditionOpAboveEq',
});

export function conditionOpLabelKey(op, { compare = false } = {}) {
  if (compare && CONDITION_COMPARE_OP_I18N[op]) return `workflowNode.${CONDITION_COMPARE_OP_I18N[op]}`;
  return gateOpLabelKey(op);
}

export function formatGateExpression(data, t) {
  const d = record(data) ? data : {};
  const field = text(d.field).trim() || '—';
  const op = gateOpOf(d.op);
  const opLabel = op && typeof t === 'function' && gateOpLabelKey(op)
    ? t(gateOpLabelKey(op))
    : (op || '—');
  if (op === 'truthy') return `${field} ${opLabel}`;
  const compareField = compareFieldOf(d);
  if (compareField) return `${field} ${opLabel} ${compareField}`;
  const value = d.value == null || d.value === '' ? '' : String(d.value)
    + (['between', 'not_between'].includes(op) ? ` ~ ${d.value2 ?? ''}` : '');
  return value ? `${field} ${opLabel} ${value}` : `${field} ${opLabel}`;
}

export function formatWatchSummary(data, t, lang = 'zh') {
  const d = normalizeWatchData(data);
  const name = scriptLabelOf(d, lang) || (typeof t === 'function' ? t('autoEditor.nodeSummaryEmpty') : '');
  const dailyLimit = d.dailyLimit > 0
    ? (lang === 'en' ? ` · daily ${d.dailyLimit}` : ` · 日限 ${d.dailyLimit} 次`)
    : '';
  return `${name} · ${d.intervalSec}s / ${d.cooldownSec}s${dailyLimit}`;
}

export function scriptParamType(raw) {
  if (Array.isArray(raw)) {
    const first = raw.find((item) => item != null && String(item).toLowerCase() !== 'null');
    return scriptParamType(first);
  }
  const type = String(raw || '').trim().toLowerCase();
  if (type === 'number' || type === 'int' || type === 'integer' || type === 'float') return 'number';
  if (type === 'boolean' || type === 'bool') return 'boolean';
  if (type === 'array') return 'array';
  if (type === 'enum') return 'enum';
  return 'string';
}

function tryParseJsonValue(value) {
  if (typeof value !== 'string') return value;
  const trimmed = value.trim();
  if (!trimmed || (trimmed[0] !== '{' && trimmed[0] !== '[')) return value;
  try { return JSON.parse(trimmed); } catch { return value; }
}

function pickParamDeclaration(d) {
  let emptyArray = null;
  for (const key of ['params', 'paramsSchema', 'paramSchema', 'param_schema', 'schema']) {
    const value = tryParseJsonValue(d[key]);
    if (Array.isArray(value)) {
      if (value.length > 0) return value;
      if (emptyArray == null) emptyArray = value;
      continue;
    }
    if (record(value)) return value;
  }
  return emptyArray || [];
}

function constraintHint(prop) {
  const parts = [];
  if (prop.minimum != null) parts.push(`≥${prop.minimum}`);
  if (prop.maximum != null) parts.push(`≤${prop.maximum}`);
  if (prop.minLength != null) parts.push(`minLength ${prop.minLength}`);
  if (prop.maxLength != null) parts.push(`maxLength ${prop.maxLength}`);
  return parts.join(' ');
}

function normalizeOneParamSpec(spec) {
  if (!record(spec)) return null;
  const name = text(spec.name ?? spec.key ?? spec.id).trim();
  if (!name) return null;
  const enums = Array.isArray(spec.enum) ? spec.enum.filter((item) => item !== undefined) : [];
  const item = {
    name,
    type: enums.length ? 'enum' : scriptParamType(spec.type),
    required: spec.required === true,
    description: text(spec.description ?? spec.hint ?? spec.help),
  };
  if (enums.length) item.enum = enums;
  for (const key of ['title', 'titleEn']) {
    if (typeof spec[key] === 'string' && spec[key].trim()) item[key] = spec[key].trim();
  }
  for (const key of ['enumNames', 'enumNamesEn']) {
    const names = spec[key];
    if (enums.length && Array.isArray(names) && names.length === spec.enum.length
      && [...names].every((label) => typeof label === 'string')) {
      // Keep labels aligned when the enum's existing normalization drops undefined values.
      item[key] = names.filter((_, index) => spec.enum[index] !== undefined).map((label) => label.trim());
    }
  }
  const showWhen = spec.showWhen;
  if (record(showWhen)
    && [Object.prototype, null].includes(Object.getPrototypeOf(showWhen))
    && Object.values(showWhen).every((values) => Array.isArray(values) && values.length > 0
      && [...values].every((value) => typeof value === 'string' && value.trim().length > 0))) {
    item.showWhen = Object.fromEntries(Object.entries(showWhen).map(([dep, values]) => [dep, [...values]]));
  }
  if (spec.default !== undefined) item.default = spec.default;
  if (spec.minimum != null) item.minimum = spec.minimum;
  if (spec.maximum != null) item.maximum = spec.maximum;
  if (spec.maxLength != null) item.maxLength = spec.maxLength;
  const format = text(spec.format).trim();
  if (format) item.format = format;
  const autoFrom = text(spec.autoFrom ?? spec.auto_from).trim();
  if (autoFrom) item.autoFrom = autoFrom;
  return item;
}

function normalizeJsonSchemaParams(schema) {
  const properties = record(schema.properties) ? schema.properties : {};
  const required = new Set(
    (Array.isArray(schema.required) ? schema.required : [])
      .filter((name) => typeof name === 'string' && name.trim()),
  );
  const specs = [];
  for (const [name, raw] of Object.entries(properties)) {
    if (!name || ['__proto__', 'constructor', 'prototype'].includes(name)) continue;
    const prop = record(raw) ? raw : {};
    const description = [text(prop.description ?? prop.title ?? prop.hint ?? prop.help), constraintHint(prop)]
      .filter(Boolean)
      .join(' · ');
    const spec = normalizeOneParamSpec({
      name,
      type: prop.type,
      enum: prop.enum,
      title: prop.title,
      titleEn: prop.titleEn,
      enumNames: prop.enumNames,
      enumNamesEn: prop.enumNamesEn,
      showWhen: prop.showWhen,
      required: required.has(name),
      description,
      default: prop.default,
      minimum: prop.minimum,
      maximum: prop.maximum,
      maxLength: prop.maxLength,
      format: prop.format,
      autoFrom: prop.autoFrom ?? prop.auto_from,
    });
    if (spec) specs.push(spec);
  }
  return specs;
}

/** Array specs stay as-is; object `paramsSchema` / `schema` is treated as JSON Schema. */
export function normalizeParamSpecs(input) {
  const value = tryParseJsonValue(input);
  if (Array.isArray(value)) return value.map(normalizeOneParamSpec).filter(Boolean);
  if (!record(value)) return [];
  if (record(value.properties) || value.type === 'object' || Array.isArray(value.required)) {
    return normalizeJsonSchemaParams(value);
  }
  const single = normalizeOneParamSpec(value);
  return single ? [single] : [];
}

export function scriptOutputType(raw) {
  const type = String(raw || '').trim().toLowerCase();
  if (type === 'number' || type === 'int' || type === 'integer' || type === 'float' || type === 'double') return 'number';
  if (type === 'string' || type === 'text') return 'string';
  if (type === 'boolean' || type === 'bool') return 'bool';
  return 'unknown';
}

export function scriptOutputRole(raw) {
  const role = String(record(raw) ? raw.role : raw || '').trim().toLowerCase();
  return FIELD_ROLES.includes(role) ? role : 'threshold';
}

export function isBaseField(field) {
  return scriptOutputRole(field) === 'base';
}

export function isStateField(field) {
  return scriptOutputRole(field) === 'state';
}

export function isThresholdField(field) {
  return scriptOutputRole(field) === 'threshold';
}

export function isMetaField(field) {
  return scriptOutputRole(field) === 'meta';
}

export function normalizeStateOptions(input) {
  if (!Array.isArray(input)) return [];
  const out = [];
  const seen = new Set();
  for (const item of input) {
    if (!record(item)) continue;
    const value = item.value;
    if (value === undefined || value === null || value === '') continue;
    const key = String(value);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({
      value,
      label: text(item.label).trim(),
      labelEn: text(item.labelEn ?? item.label_en).trim(),
    });
  }
  return out;
}

export function normalizeScriptOutput(input) {
  if (typeof input === 'string') {
    const path = input.trim();
    return path
      ? { path, type: 'unknown', label: path, labelEn: '', unit: '', example: '', role: 'threshold', options: [] }
      : null;
  }
  if (!record(input)) return null;
  const path = text(input.path ?? input.field ?? input.key ?? input.name).trim();
  if (!path) return null;
  const role = scriptOutputRole(input);
  return {
    path,
    type: scriptOutputType(input.type),
    label: text(input.label ?? input.title).trim() || path,
    labelEn: text(input.labelEn ?? input.label_en ?? input.titleEn ?? input.title_en).trim(),
    unit: text(input.unit).trim(),
    example: input.example == null ? '' : input.example,
    role,
    options: role === 'state' ? normalizeStateOptions(input.options) : [],
  };
}

export const GATE_OPS_BY_TYPE = Object.freeze(Object.fromEntries(
  Object.entries(SENTINEL.ops_by_value_type).map(([valueType, ops]) => [valueType, Object.freeze([...ops])]),
));

export function gateOpsForFieldType(type) {
  return GATE_OPS_BY_TYPE[scriptOutputType(type)] || GATE_OPS;
}

export function defaultGateOpForFieldType(type) {
  const normalized = scriptOutputType(type);
  if (normalized === 'number') return 'gt';
  if (normalized === 'string') return 'contains';
  if (normalized === 'bool') return 'truthy';
  return 'eq';
}

export function resolveGateOps(type, currentOp) {
  const allowed = [...gateOpsForFieldType(type)];
  const op = text(currentOp).trim();
  const stale = Boolean(op && !allowed.includes(op));
  if (stale) allowed.push(op);
  return { ops: allowed, stale };
}

export function gateOpsForField(field, currentOp) {
  if (isStateField(field)) {
    const allowed = ['eq', 'ne'];
    const op = text(currentOp).trim();
    const stale = Boolean(op && !allowed.includes(op));
    if (stale) return { ops: [...allowed, op], stale: true };
    return { ops: allowed, stale: false };
  }
  return resolveGateOps(field?.type, currentOp);
}

export function defaultGateOpForField(field) {
  if (isStateField(field)) return 'eq';
  return defaultGateOpForFieldType(field?.type);
}

function isEmptyGateValue(value) {
  return value === undefined || value === null || value === '';
}

export function isGateValueTypeConflict(value, type) {
  if (isEmptyGateValue(value)) return false;
  const kind = scriptOutputType(type);
  if (kind === 'number') {
    if (typeof value === 'number') return !Number.isFinite(value);
    if (typeof value === 'boolean') return true;
    return !Number.isFinite(Number(String(value).trim()));
  }
  if (kind === 'bool') {
    if (typeof value === 'boolean') return false;
    const token = String(value).trim().toLowerCase();
    return !['true', 'false', '1', '0', 'yes', 'no'].includes(token);
  }
  return false;
}

export function applyTestFieldToGateData(data, field) {
  const current = record(data) ? { ...data } : {};
  const nextField = normalizeScriptOutput(field) || {
    path: '', type: 'unknown', label: '', labelEn: '', unit: '', example: '', role: 'threshold', options: [],
  };
  current.field = nextField.path;
  current.op = defaultGateOpForField(nextField);
  delete current.compareField;
  if (isGateValueTypeConflict(current.value, nextField.type) || isStateField(nextField)) {
    if (current.op === 'truthy') delete current.value;
    else current.value = '';
  }
  return current;
}

export function mergeGateFieldOptions({ outputs = [], testFields = [] } = {}) {
  const byPath = new Map();
  for (const item of Array.isArray(outputs) ? outputs : []) {
    const normalized = normalizeScriptOutput(item);
    if (!normalized) continue;
    byPath.set(normalized.path, { ...normalized, fromTest: false });
  }
  for (const item of Array.isArray(testFields) ? testFields : []) {
    const normalized = normalizeScriptOutput(item);
    if (!normalized) continue;
    const existing = byPath.get(normalized.path);
    byPath.set(normalized.path, {
      ...(existing || normalized),
      type: existing && existing.type !== 'unknown' ? existing.type : normalized.type,
      label: existing?.label || normalized.label,
      labelEn: existing?.labelEn || normalized.labelEn,
      unit: existing?.unit || normalized.unit,
      example: existing && existing.example !== '' && existing.example != null ? existing.example : normalized.example,
      role: existing ? scriptOutputRole(existing) : scriptOutputRole(normalized),
      options: (existing?.options?.length ? existing.options : normalized.options) || [],
      fromTest: true,
    });
  }
  return [...byPath.values()];
}

export function searchGateFieldOptions(options, query = '') {
  const list = Array.isArray(options) ? options : [];
  const terms = String(query ?? '').normalize('NFKC').toLowerCase().trim().split(/\s+/).filter(Boolean);
  if (!terms.length) return list;
  return list.filter((item) => {
    const fields = [item?.path, item?.label, item?.labelEn, item?.type, item?.unit]
      .filter((value) => value != null)
      .map((value) => String(value).normalize('NFKC').toLowerCase());
    return terms.every((term) => fields.some((field) => field.includes(term)));
  });
}

export function pinCurrentGateFieldOption(options, currentPath = '') {
  const list = (Array.isArray(options) ? options : []).map((item) => ({ ...item, current: false }));
  const path = String(currentPath ?? '').trim();
  if (!path) return list;
  const index = list.findIndex((item) => item?.path === path);
  if (index < 0) return list;
  const current = { ...list[index], current: true };
  return [current, ...list.filter((_, offset) => offset !== index)];
}

export function selectableGateFieldOptions(options, currentPath = '') {
  const list = Array.isArray(options) ? options : [];
  const current = String(currentPath ?? '').trim();
  return list.filter((item) => !isMetaField(item) || item?.path === current);
}

export function sortGateFieldOptionsByRole(options) {
  const list = Array.isArray(options) ? options.slice() : [];
  return list.sort((left, right) => (
    (FIELD_ROLE_GROUP_ORDER[scriptOutputRole(left)] ?? 0)
    - (FIELD_ROLE_GROUP_ORDER[scriptOutputRole(right)] ?? 0)
  ));
}

export function pinCurrentInRoleGroup(options, currentPath = '') {
  const list = (Array.isArray(options) ? options : []).map((item) => ({ ...item, current: false }));
  const path = String(currentPath ?? '').trim();
  if (!path) return list;
  const index = list.findIndex((item) => item?.path === path);
  if (index < 0) return list;
  const current = { ...list[index], current: true };
  const role = scriptOutputRole(current);
  const without = list.filter((_, offset) => offset !== index);
  const start = without.findIndex((item) => scriptOutputRole(item) === role);
  if (start < 0) {
    const order = FIELD_ROLE_GROUP_ORDER[role] ?? 0;
    const insertAt = without.findIndex((item) => (
      (FIELD_ROLE_GROUP_ORDER[scriptOutputRole(item)] ?? 0) > order
    ));
    if (insertAt < 0) return [...without, current];
    return [...without.slice(0, insertAt), current, ...without.slice(insertAt)];
  }
  return [...without.slice(0, start), current, ...without.slice(start)];
}

export function fieldRoleGroupKey(field) {
  return scriptOutputRole(field);
}

export function fieldRoleGroupLabelKey(role) {
  const key = scriptOutputRole(role);
  if (key === 'base') return 'workflowNode.fieldRoleGroupBase';
  if (key === 'state') return 'workflowNode.fieldRoleGroupState';
  if (key === 'meta') return 'workflowNode.fieldRoleGroupMeta';
  return 'workflowNode.fieldRoleGroupThreshold';
}

export function fieldRoleBadgeLabelKey(role) {
  const key = scriptOutputRole(role);
  if (key === 'base') return 'workflowNode.fieldRoleBadgeBase';
  if (key === 'state') return 'workflowNode.fieldRoleBadgeState';
  return '';
}

export function findGateField(path, options) {
  const target = text(path).trim();
  if (!target) return null;
  return (Array.isArray(options) ? options : []).find((item) => item?.path === target) || null;
}

export function baseFieldOptions(options) {
  return (Array.isArray(options) ? options : []).filter((item) => isBaseField(item));
}

export function rewriteBaseFieldAsLastCompare(basePath, lastPath = DEFAULT_COMPARE_LAST_FIELD) {
  return {
    field: text(lastPath).trim() || DEFAULT_COMPARE_LAST_FIELD,
    op: 'lt',
    compareField: text(basePath).trim(),
  };
}

export function applyBaseFieldRewrite(data, basePath, lastPath = DEFAULT_COMPARE_LAST_FIELD) {
  const current = record(data) ? { ...data } : {};
  const next = rewriteBaseFieldAsLastCompare(basePath, lastPath);
  current.field = next.field;
  current.op = next.op;
  current.compareField = next.compareField;
  delete current.value;
  return current;
}

export function applyCompareMode(data, mode, compareField = '') {
  const current = record(data) ? { ...data } : {};
  if (mode === 'field') {
    const path = text(compareField || current.compareField).trim();
    if (path) current.compareField = path;
    else delete current.compareField;
    delete current.value;
    return current;
  }
  delete current.compareField;
  if (current.value === undefined) current.value = '';
  return current;
}

export function fieldSubjectLabel(field, language = 'zh') {
  const path = text(field?.path).trim();
  if (!field) return path;
  return gateFieldPickerDisplay(field, language).primary || path;
}

export function stateOptionLabel(field, value, language = 'zh') {
  const options = Array.isArray(field?.options) ? field.options : [];
  const hit = options.find((item) => String(item?.value) === String(value));
  if (!hit) return value == null || value === '' ? '' : String(value);
  if (preferEnglishUi(language)) {
    return text(hit.labelEn).trim() || text(hit.label).trim() || String(hit.value);
  }
  return text(hit.label).trim() || text(hit.labelEn).trim() || String(hit.value);
}

function hasCompareFieldKey(raw) {
  return Boolean(raw) && (Object.prototype.hasOwnProperty.call(raw, 'compareField')
    || Object.prototype.hasOwnProperty.call(raw, 'compare_field'));
}

function conditionPlaceholder(t, key, fallback) {
  return typeof t === 'function' ? String(t(key)) : fallback;
}

export function describeCondition(data, options = [], t, language = 'zh') {
  const d = record(data) ? data : {};
  const fieldPath = text(d.field).trim();
  if (!fieldPath) return '';
  const fields = Array.isArray(options) ? options : [];
  const field = findGateField(fieldPath, fields) || { path: fieldPath, label: fieldPath, labelEn: '', role: 'threshold' };
  const subject = fieldSubjectLabel(field, language);
  const op = gateOpOf(d.op);
  const comparePath = compareFieldOf(d);
  const compareMode = !isStateField(field) && (Boolean(comparePath) || hasCompareFieldKey(d));
  const opKey = conditionOpLabelKey(op, { compare: compareMode });
  const opLabel = op && typeof t === 'function' && opKey
    ? t(opKey)
    : op;
  if (!opLabel) {
    return typeof t === 'function'
      ? String(t('workflowNode.conditionHitPending', { subject })).trim()
      : subject;
  }
  let target = '';
  if (comparePath) {
    const compare = findGateField(comparePath, fields) || { path: comparePath, label: comparePath, labelEn: '' };
    const names = gateFieldPickerDisplay(compare, language);
    target = names.primary || comparePath;
  } else if (op !== 'truthy') {
    if (compareMode) {
      target = conditionPlaceholder(t, 'workflowNode.conditionCompareUnchosen', '（未选基准）');
    } else if (isStateField(field)) {
      target = stateOptionLabel(field, d.value, language)
        || conditionPlaceholder(t, 'workflowNode.conditionValueUnchosen', '（未选）');
    } else {
      target = (d.value == null || d.value === '')
        ? conditionPlaceholder(t, 'workflowNode.conditionValueUnset', '（未填）')
        : String(d.value);
    }
  }
  if (typeof t === 'function') {
    if (!target) return String(t('workflowNode.conditionHitNoTarget', { subject, op: opLabel })).trim();
    return String(t('workflowNode.conditionHit', { subject, op: opLabel, target })).trim();
  }
  return target ? `当 ${subject} ${opLabel} ${target} 时命中` : `当 ${subject} ${opLabel} 时命中`;
}

/** Open lists every option; filter only after the typed text leaves the open-time snapshot. */
export function listGateFieldPickerOptions(options, query = '', openQuery = query) {
  const queryText = String(query ?? '');
  const list = selectableGateFieldOptions(options, queryText);
  const filtering = queryText !== String(openQuery ?? '');
  const shown = filtering ? searchGateFieldOptions(list, queryText) : list.slice();
  return pinCurrentInRoleGroup(sortGateFieldOptionsByRole(shown), queryText);
}

export function fieldTypeOf(path, options) {
  const target = text(path).trim();
  if (!target) return 'unknown';
  const hit = (Array.isArray(options) ? options : []).find((item) => item?.path === target);
  return hit ? scriptOutputType(hit.type) : 'unknown';
}

export function normalizeScriptFieldsMap(input) {
  if (!record(input)) return {};
  const out = {};
  for (const [nodeId, fields] of Object.entries(input)) {
    if (!nodeId || ['__proto__', 'constructor', 'prototype'].includes(nodeId)) continue;
    const list = (Array.isArray(fields) ? fields : []).map(normalizeScriptOutput).filter(Boolean);
    if (list.length) out[nodeId] = list;
  }
  return out;
}

export function flattenScriptFields(scriptFields) {
  const map = record(scriptFields) && !Array.isArray(scriptFields)
    ? normalizeScriptFieldsMap(scriptFields)
    : {};
  const rows = [];
  const seen = new Set();
  for (const [nodeId, fields] of Object.entries(map)) {
    for (const field of fields) {
      if (!field.path || seen.has(field.path)) continue;
      seen.add(field.path);
      rows.push({ ...field, nodeId });
    }
  }
  return rows;
}

export function upstreamScriptNodes(graph, nodeId) {
  const nodes = Array.isArray(graph?.nodes) ? graph.nodes : [];
  const edges = Array.isArray(graph?.edges) ? graph.edges : [];
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const incoming = new Map(nodes.map((node) => [node.id, []]));
  for (const edge of edges) {
    if (!incoming.has(edge.target)) incoming.set(edge.target, []);
    incoming.get(edge.target).push(edge.source);
  }
  const seen = new Set();
  const queue = [...(incoming.get(nodeId) || [])];
  const found = [];
  while (queue.length) {
    const id = queue.shift();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    const node = byId.get(id);
    if (!node) continue;
    if (node.type === 'data_script' || node.type === 'watch') found.push(node);
    queue.push(...(incoming.get(id) || []));
  }
  return found;
}

export function scriptOutputsForNode(node, graph, scripts) {
  const list = Array.isArray(scripts) ? scripts : [];
  const byKey = new Map(list.map((script) => [script.key, script]));
  const keys = [];
  if (node?.type === 'watch' || node?.type === 'data_script') {
    const key = text(node.data?.scriptKey).trim();
    if (key) keys.push(key);
  }
  if (node?.type === 'gate') {
    for (const upstream of upstreamScriptNodes(graph, node.id)) {
      const key = text(upstream.data?.scriptKey).trim();
      if (key) keys.push(key);
    }
  }
  const outputs = [];
  const seen = new Set();
  for (const key of keys) {
    for (const item of byKey.get(key)?.outputs || []) {
      const output = normalizeScriptOutput(item);
      if (!output || seen.has(output.path)) continue;
      seen.add(output.path);
      outputs.push(output);
    }
  }
  return outputs;
}

export function collectGateFieldOptions({ node, graph, scripts, scriptFields } = {}) {
  return mergeGateFieldOptions({
    outputs: scriptOutputsForNode(node, graph, scripts),
    testFields: flattenScriptFields(scriptFields),
  });
}

export function normalizeScriptEntry(input) {
  const d = record(input) ? input : {};
  const key = text(d.key ?? d.scriptKey ?? d.script_key ?? d.id).trim();
  if (!key) return null;
  const labelZh = text(d.title ?? d.labelZh ?? d.label_zh ?? d.nameZh ?? d.name ?? d.label).trim() || key;
  const labelEn = text(d.titleEn ?? d.title_en ?? d.labelEn ?? d.label_en ?? d.nameEn ?? d.name_en).trim();
  const note = text(d.note ?? d.description);
  const noteEn = text(d.noteEn ?? d.note_en ?? d.descriptionEn ?? d.description_en);
  const params = normalizeParamSpecs(pickParamDeclaration(d));
  const keywords = [key, labelZh, labelEn, note, noteEn]
    .concat(Array.isArray(d.keywords) ? d.keywords : [])
    .filter((item) => typeof item === 'string' && item.trim());
  const outputsRaw = Array.isArray(d.outputs) ? d.outputs : [];
  const outputs = outputsRaw.map(normalizeScriptOutput).filter(Boolean);
  const watchVisibleRaw = d.watchVisible ?? d.watch_visible;
  return {
    key,
    labelZh,
    labelEn,
    label: labelZh,
    keywords,
    params,
    outputs,
    metadataMissing: d.metadataMissing === true || d.metadata_missing === true,
    internal: d.internal === true,
    timeoutSec: optionalPositiveInt(d.timeoutSec ?? d.timeout_sec),
    note,
    noteEn,
    ...(typeof watchVisibleRaw === 'boolean' ? { watchVisible: watchVisibleRaw } : {}),
  };
}

const SCRIPT_LIBRARY_GROUP_ORDER = Object.freeze({ available: 0, other: 1, internal: 2 });

/** Canvas-ready: documented outputs exist and the catalog did not flag metadata as missing. */
export function scriptHasFieldMetadata(script) {
  if (!script || script.metadataMissing === true) return false;
  return Array.isArray(script.outputs) && script.outputs.length > 0;
}

export function scriptLibraryGroup(script) {
  if (script?.internal === true) return 'internal';
  if (scriptHasFieldMetadata(script)) return 'available';
  return 'other';
}

/** available (field metadata) → other non-internal → internal. Does not drop entries. */
export function sortScriptLibraryOptions(scripts) {
  const list = Array.isArray(scripts) ? scripts.slice() : [];
  return list.sort((left, right) => (
    (SCRIPT_LIBRARY_GROUP_ORDER[scriptLibraryGroup(left)] ?? 1)
    - (SCRIPT_LIBRARY_GROUP_ORDER[scriptLibraryGroup(right)] ?? 1)
  ));
}

function scriptEntryKey(entry) {
  return text(entry?.key ?? entry?.scriptKey ?? entry?.script_key ?? entry?.id).trim();
}

function watchVisibleFlag(entry) {
  if (!record(entry)) return undefined;
  const raw = entry.watchVisible ?? entry.watch_visible;
  return typeof raw === 'boolean' ? raw : undefined;
}

/**
 * Watch-node script picker.
 * - If any entry has a boolean `watchVisible`, keep only `true`.
 * - If the field is absent on every entry (backend not rolled out), do not filter.
 * - Current selection outside the visible list is retained (legacy graphs).
 */
export function filterWatchScripts(entries, currentKey) {
  const list = Array.isArray(entries) ? entries.filter((item) => item != null) : [];
  const current = text(currentKey).trim();
  const fieldPresent = list.some((item) => watchVisibleFlag(item) !== undefined);
  const visible = fieldPresent
    ? list.filter((item) => watchVisibleFlag(item) === true)
    : list.slice();
  if (!fieldPresent || !current) return visible;
  if (visible.some((item) => scriptEntryKey(item) === current)) return visible;
  const retained = list.find((item) => scriptEntryKey(item) === current);
  const closed = retained
    ? { ...retained, key: scriptEntryKey(retained) || current, watchClosed: true }
    : {
      key: current,
      labelZh: current,
      labelEn: '',
      label: current,
      keywords: [current],
      params: [],
      outputs: [],
      metadataMissing: false,
      internal: false,
      watchClosed: true,
    };
  return [closed, ...visible];
}

export function normalizeScriptLibrary(input) {
  const list = Array.isArray(input) ? input
    : Array.isArray(input?.scripts) ? input.scripts
      : Array.isArray(input?.items) ? input.items
        : Array.isArray(input?.data) ? input.data
          : [];
  const seen = new Set();
  const scripts = [];
  for (const item of list) {
    const script = normalizeScriptEntry(item);
    if (!script || seen.has(script.key)) continue;
    seen.add(script.key);
    scripts.push(script);
  }
  return scripts;
}

export function scriptParamSpecs(script) {
  return Array.isArray(script?.params) ? script.params : [];
}

async function defaultScriptLibraryFetcher() {
  const headers = { Accept: 'application/json' };
  try {
    const token = globalThis.localStorage?.getItem('myfund_token');
    if (token) headers.Authorization = `Bearer ${token}`;
  } catch {
    /* ignore storage access */
  }
  const response = await fetch('/api/automations/script-library', { headers });
  if (!response.ok) {
    const error = new Error(String(response.status));
    error.status = response.status;
    throw error;
  }
  return response.json();
}

export async function fetchScriptLibrary(fetcher = defaultScriptLibraryFetcher) {
  try {
    const data = await fetcher();
    return { scripts: normalizeScriptLibrary(data), unavailable: false };
  } catch {
    return { scripts: [], unavailable: true };
  }
}

export function runStatusOf(run) {
  if (run == null) return '';
  if (typeof run === 'string' || typeof run === 'number') return String(run).trim().toLowerCase();
  if (!record(run)) return '';
  return String(run.outcome_status || run.status || '').trim().toLowerCase();
}

export function isNoHitRun(run) {
  return NO_HIT_STATUSES.has(runStatusOf(run));
}

export function partitionRunsByHit(runs) {
  const list = Array.isArray(runs) ? runs : [];
  const hits = [];
  const noHits = [];
  for (const run of list) {
    if (isNoHitRun(run)) noHits.push(run);
    else hits.push(run);
  }
  return { hits, noHits };
}

export function formatDurationMs(ms) {
  const number = Number(ms);
  if (!Number.isFinite(number) || number < 0) return '';
  if (number < 1000) return `${Math.round(number)}ms`;
  const seconds = number / 1000;
  return `${seconds >= 10 ? Math.round(seconds) : seconds.toFixed(1)}s`;
}

function firstText(...values) {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) return value.trim();
    if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  }
  return '';
}

export function runSentinelReason(run) {
  const d = record(run) ? run : {};
  return firstText(
    d.reason,
    d.sentinel_reason,
    d.decision_reason,
    d.gate_reason,
    d.message,
    d.detail,
    record(d.sentinel) ? d.sentinel.reason : '',
  );
}

export function runHitMessage(run) {
  const d = record(run) ? run : {};
  return firstText(d.hit_message, d.hitMessage, d.hit_text, record(d.sentinel) ? d.sentinel.message : '');
}

export function runDurationMs(run) {
  const d = record(run) ? run : {};
  return optionalPositiveInt(d.duration_ms ?? d.elapsed_ms ?? d.latency_ms ?? d.durationMs) ?? 0;
}

export function normalizeSentinelDecision(input) {
  const d = record(input) ? input : {};
  const nodeType = text(d.node_type ?? d.nodeType ?? d.type).trim();
  const reason = firstText(d.reason, d.message, d.detail, d.explanation);
  const hit = d.hit === true || d.matched === true || String(d.status || '').toLowerCase() === 'hit';
  const durationMs = optionalPositiveInt(d.duration_ms ?? d.elapsed_ms ?? d.latency_ms ?? d.durationMs) ?? 0;
  if (!reason && !nodeType && !d.node_id && !d.nodeId && !d.node) return null;
  return {
    nodeId: firstText(d.node_id, d.nodeId, d.id),
    nodeType,
    nodeName: firstText(d.node_name, d.nodeName, d.node, d.name, nodeType),
    hit,
    reason,
    durationMs,
    message: firstText(d.hit_message, d.hitMessage, d.message),
  };
}

export function extractSentinelDecisions(detail) {
  const root = record(detail) ? detail : {};
  const buckets = [
    root.sentinel,
    root.sentinels,
    root.watch,
    root.watches,
    root.decisions,
    root.sentinel_trace,
    record(root.run) ? root.run.sentinel : null,
    record(root.run) ? root.run.sentinels : null,
    record(root.run) ? root.run.watch : null,
    record(root.orchestrator) ? root.orchestrator.sentinel : null,
    record(root.orchestrator) ? root.orchestrator.sentinels : null,
  ];
  const items = [];
  for (const bucket of buckets) {
    if (Array.isArray(bucket)) items.push(...bucket);
    else if (record(bucket)) items.push(bucket);
  }
  if (Array.isArray(root.gates)) {
    for (const gate of root.gates) {
      if (record(gate) && (gate.reason || gate.hit === true || gate.hit === false || gate.node_type === 'gate')) {
        items.push(gate);
      }
    }
  }
  const seen = new Set();
  const decisions = [];
  for (const item of items) {
    const decision = normalizeSentinelDecision(item);
    if (!decision) continue;
    const key = `${decision.nodeId}|${decision.nodeType}|${decision.reason}|${decision.durationMs}`;
    if (seen.has(key)) continue;
    seen.add(key);
    decisions.push(decision);
  }
  return decisions;
}

export function normalizeSignal(input) {
  const d = record(input) ? input : {};
  const time = firstText(d.time, d.ts, d.created_at, d.createdAt, d.at, d.timestamp);
  const node = firstText(d.node, d.node_name, d.nodeName, d.node_id, d.nodeId, d.node_type, d.nodeType);
  const reason = firstText(d.reason, d.message, d.detail);
  const count = optionalPositiveInt(d.count ?? d.hits ?? d.hit_count) ?? 1;
  if (!time && !node && !reason) return null;
  return { time, node, reason, count };
}

export function normalizeSignals(input) {
  const list = Array.isArray(input) ? input
    : Array.isArray(input?.signals) ? input.signals
      : Array.isArray(input?.items) ? input.items
        : Array.isArray(input?.data) ? input.data
          : Array.isArray(input?.hits) ? input.hits
            : [];
  return list.map(normalizeSignal).filter(Boolean);
}

export async function fetchAutomationSignals(taskId, fetcher) {
  if (!taskId || typeof fetcher !== 'function') return { signals: [], unavailable: true };
  try {
    return { signals: normalizeSignals(await fetcher(taskId)), unavailable: false };
  } catch {
    return { signals: [], unavailable: true };
  }
}

export function normalizeWatchTestResult(input) {
  const root = record(input) ? input : {};
  const d = record(root.result) ? root.result : root;
  const hit = d.hit === true || d.matched === true || String(d.status || '').toLowerCase() === 'hit';
  return {
    hit,
    reason: firstText(d.reason, d.message, d.detail, d.explanation),
    durationMs: optionalPositiveInt(d.duration_ms ?? d.elapsed_ms ?? d.latency_ms ?? d.durationMs) ?? 0,
    message: firstText(d.hit_message, d.hitMessage, d.message),
    field: firstText(d.field),
    value: d.value == null ? '' : String(d.value),
    scriptFields: normalizeScriptFieldsMap(d.scriptFields ?? d.script_fields ?? root.scriptFields ?? root.script_fields),
  };
}

export async function runWatchTest(taskId, fetcher) {
  if (!taskId || typeof fetcher !== 'function') return { unavailable: true, result: null, error: '' };
  try {
    return { unavailable: false, result: normalizeWatchTestResult(await fetcher(taskId)), error: '' };
  } catch (err) {
    const status = Number(err?.status);
    if (status === 404 || status === 501) return { unavailable: true, result: null, error: '' };
    return { unavailable: false, result: null, error: text(err?.message) };
  }
}

export function schedulerOwnReasons(node) {
  const type = node?.type;
  const data = record(node?.data) ? node.data : {};
  const reasons = [];
  if (type === 'data_script') {
    if (!text(data.scriptKey).trim()) reasons.push('missingScript');
  }
  if (type === 'gate') {
    if (!text(data.field).trim()) reasons.push('missingGateField');
    if (!gateOpOf(data.op)) reasons.push('missingGateOp');
    else if (!hasGateValue(data)) reasons.push('missingGateValue');
  }
  if (type === 'watch') {
    if (!text(data.scriptKey).trim()) reasons.push('missingScript');
    if (!text(data.field).trim()) reasons.push('missingWatchField');
    if (!gateOpOf(data.op)) reasons.push('missingWatchOp');
    else if (!hasGateValue(data)) reasons.push('missingWatchValue');
    const interval = data.intervalSec ?? data.interval_sec;
    if (interval == null || interval === '') reasons.push('missingWatchInterval');
    else if (!Number.isFinite(Number(interval)) || Number(interval) < MIN_WATCH_INTERVAL_SEC) {
      reasons.push('invalidWatchInterval');
    }
    if (data.action != null && text(data.action).trim() && !WATCH_ACTION_SET.has(text(data.action).trim())) {
      reasons.push('missingWatchAction');
    }
  }
  return reasons;
}

export function schedulerLinkReasons(node, topology) {
  const type = node?.type;
  const id = node?.id;
  const reasons = [];
  if (!id || (!isSentinelNodeType(type) && type !== 'branch')) return reasons;
  const incoming = (topology?.edges || []).some((edge) => edge.target === id);
  const outgoing = (topology?.edges || []).some((edge) => edge.source === id);
  if (type === 'gate' && !incoming) reasons.push('missingUpstream');
  if ((type === 'gate' || type === 'watch' || type === 'branch') && !outgoing) reasons.push('missingDownstream');
  return reasons;
}
