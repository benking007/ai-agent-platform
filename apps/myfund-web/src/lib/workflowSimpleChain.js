import { WORKFLOW_NODE_CONTRACT as CONTRACT } from './workflowContract.js';
import { METALS_SNAPSHOT_FIELDS } from '../data/metalsSnapshotFields.js';
import { TECH_SNAPSHOT_FIELDS } from '../data/techSnapshotFields.js';

export const DISPLAY_NODE_TYPES = Object.keys(CONTRACT.node_types).filter((key) => CONTRACT.node_types[key].lowering);
export const INDICATOR_GROUPS = ['price', 'average', 'volume', 'oscillator', 'channel', 'valuation'];
export function indicatorGroup(path) {
  if (/^(ma|price_vs|adj$)/.test(path)) return 'average';
  if (/^(vol|turnover)/.test(path)) return 'volume';
  if (/^(macd|kdj|rsi)/.test(path)) return 'oscillator';
  if (/^boll/.test(path)) return 'channel';
  if (/^(pe|pb|total_mv)/.test(path)) return 'valuation';
  return 'price';
}
export const INDICATOR_FIELDS = TECH_SNAPSHOT_FIELDS.map((field) => ({ ...field, group: indicatorGroup(field.path) }));
export const METAL_INDICATOR_FIELDS = METALS_SNAPSHOT_FIELDS.filter((field) => field.role !== 'meta').map((field) => ({ ...field, group: 'metal' }));
export const isMetalSymbol = (symbol) => ['XAUUSD', 'XAGUSD'].includes(String(symbol || '').trim().toUpperCase());
export const isMetalIndicatorField = (path) => METAL_INDICATOR_FIELDS.some((field) => field.path === path);
export const isStockIndicatorField = (path) => INDICATOR_FIELDS.some((field) => field.path === path);
export function indicatorFieldsForNode(node, graph) {
  const edge = graph?.edges?.find((item) => item.target === node.id);
  const product = graph?.nodes?.find((item) => item.id === edge?.source && item.type === 'product');
  return isMetalSymbol(product?.data?.symbol)
    ? [...METAL_INDICATOR_FIELDS, ...INDICATOR_FIELDS]
    : [...INDICATOR_FIELDS, ...METAL_INDICATOR_FIELDS];
}
export function indicatorFieldAllowed(path, symbol) {
  if (isMetalSymbol(symbol) && isStockIndicatorField(path)) return false;
  return isMetalIndicatorField(path) || isStockIndicatorField(path);
}
export function reconcileProductIndicators(graph) {
  return { ...graph, nodes: graph.nodes.map((node) => {
    if (node.type !== 'indicator') return node;
    const edge = graph.edges.find((item) => item.target === node.id);
    const product = graph.nodes.find((item) => item.id === edge?.source && item.type === 'product');
    if (!product) return node;
    if (indicatorFieldAllowed(node.data.field, product.data?.symbol)) return node;
    const fields = indicatorFieldsForNode(node, graph);
    const fallback = isMetalSymbol(product.data?.symbol)
      ? fields.find((field) => field.group === 'metal')
      : fields[0];
    return { ...node, data: indicatorSelection(fallback.path) };
  }) };
}
export const indicatorField = (path) => [...INDICATOR_FIELDS, ...METAL_INDICATOR_FIELDS].find((field) => field.path === path);
export function indicatorOps(field) {
  return field?.type === 'number' ? CONTRACT.sentinel.ops_by_value_type.number : ['eq', 'ne'];
}
export function indicatorSelection(path) {
  const field = indicatorField(path);
  return { field: path, op: field?.type === 'number' ? 'gte' : 'eq', value: field?.options?.[0]?.value ?? '' };
}
export function displayNodeData(type, data = {}) {
  const defaults = type === 'product' ? { symbol: '' }
    : type === 'indicator' ? indicatorSelection('last')
      : { intervalSec: CONTRACT.sentinel.watch.min_interval_sec, dailyLimit: 3, offHours: false };
  const props = CONTRACT.node_types[type].data_schema.properties;
  return { ...defaults, ...Object.fromEntries(Object.entries(data).filter(([key]) => Object.hasOwn(props, key))) };
}
const numeric = (value) => typeof value === 'number' && Number.isFinite(value);
export function displayDataValid(type, data) {
  const schema = CONTRACT.node_types[type]?.data_schema;
  if (!schema) return true;
  if (Object.keys(data).some((key) => !Object.hasOwn(schema.properties, key))) return false;
  if (schema.required.some((key) => !Object.hasOwn(data, key))) return false;
  for (const [key, spec] of Object.entries(schema.properties)) {
    if (!Object.hasOwn(data, key)) continue;
    const value = data[key];
    if (spec.type === 'string' && (typeof value !== 'string' || !value.trim())) return false;
    if (spec.type === 'integer' && (!Number.isInteger(value) || value < spec.minimum || value > (spec.maximum ?? Infinity))) return false;
    if (spec.type === 'boolean' && typeof value !== 'boolean') return false;
    if (spec.enum && !spec.enum.includes(value)) return false;
  }
  if (type !== 'indicator') return true;
  const field = indicatorField(data.field);
  if (!field || !indicatorOps(field).includes(data.op)) return false;
  if (field.type === 'number') return numeric(data.value)
    && (!['between', 'not_between'].includes(data.op) || (numeric(data.value2) && data.value <= data.value2));
  return typeof data.value === 'string' && Boolean(data.value.trim())
    && (!field.options || field.options.some((item) => item.value === data.value));
}
export function displayLinksValid(node, graph) {
  const incoming = graph.edges.filter((edge) => edge.target === node.id);
  const outgoing = graph.edges.filter((edge) => edge.source === node.id);
  return incoming.length === (node.type === 'product' ? 0 : 1) && outgoing.length === 1;
}
export function indicatorLabel(field, language) {
  return language === 'en' ? field?.labelEn : field?.label;
}
export function indicatorUnit(field, t) {
  const units = { '报价币种': 'currency', '%': 'percent', '倍': 'ratio', '万元（A股）': 'marketValue', '手（统一100股；港股非交易所每手）': 'volume' };
  if (['USD/oz', 't'].includes(field?.unit)) return field.unit;
  return field?.unit ? t(`flow.indicator.unit.${units[field.unit] || 'currency'}`) : '';
}
export function indicatorSummary(data, t, language) {
  const field = indicatorField(data.field);
  if (!field || data.value === '') return t('flow.indicator.hint');
  const option = field.options?.find((item) => item.value === data.value);
  const value = option ? indicatorLabel(option, language) : data.value;
  const symbols = { gt: '>', gte: '≥', lt: '<', lte: '≤', eq: '=', ne: '≠' };
  const op = symbols[data.op] || t(`flow.indicator.${data.op}`);
  const upper = ['between', 'not_between'].includes(data.op) ? ` ~ ${data.value2 ?? ''}` : '';
  return `${indicatorLabel(field, language)} ${op} ${value}${upper} ${indicatorUnit(field, t)}`.trim();
}
