#!/usr/bin/env node
/**
 * 从 factor_catalog.json ∪ screenable_fields.json 生成 src/data/dataFactors.js。
 * 谓词注册表（PREDICATE_FIELD_REGISTRY）由 screenable_fields.json 派生；同一 key
 * 同时出现在目录与可筛选表时以可筛选表为准（rsi 因此保留筛选能力）。
 *
 *   node scripts/generate-data-factors.mjs          # 重新生成
 *   node scripts/generate-data-factors.mjs --check  # 只校验，不一致时退出码 1
 */
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
export const CATALOG_JSON = path.resolve(here, '../../../services/invstbot/data/factors/factor_catalog.json');
export const SCREENABLE_JSON = path.resolve(here, '../../../services/invstbot/data/factors/screenable_fields.json');
export const FACTORS_MODULE = path.resolve(here, '../src/data/dataFactors.js');

const UNIT_ZH = {
  boolean: '布尔',
  count: '个',
  percent: '百分比',
  percentage_point: '百分点',
  percentile: '分位',
  ratio: '比值',
  score: '分数',
  yuan: '元',
  wan_yuan: '万元',
};

function unique(items) {
  const seen = new Set();
  const out = [];
  for (const item of items) {
    const text = typeof item === 'string' ? item.trim() : '';
    if (!text || seen.has(text)) continue;
    seen.add(text);
    out.push(text);
  }
  return out;
}

function stripHash(value) {
  return String(value || '').replace(/^#/, '').trim();
}

function catalogKeywords(item) {
  const key = String(item.factor_key || '');
  return unique([
    ...(item.intent_keywords || []),
    ...(item.aliases || []),
    ...(item.aliases_en || []),
    stripHash(item.display_name),
    stripHash(item.display_name_en),
    item.category,
    item.subcategory,
    item.factor_type,
    key,
    key.replace(/_/g, ' '),
  ]);
}

function catalogEntry(item) {
  const key = String(item.factor_key || '');
  return {
    key,
    labelZh: stripHash(item.display_name) || key,
    labelEn: stripHash(item.display_name_en) || stripHash(item.display_name) || key,
    keywords: catalogKeywords(item),
    window: item.coverage || undefined,
    unit: item.factor_type || undefined,
    source: `factor_catalog/${item.source || 'local'}`,
  };
}

function screenableEntry(item, catalogItem) {
  const key = String(item.factor_key || item.key || '');
  const source = String(item.source || '').trim();
  const windows = Array.isArray(item.windows) ? item.windows.map(String) : [];
  const units = Array.isArray(item.units) ? item.units.map(String) : [];
  const unitLabel = item.unit_label || units.map((unit) => UNIT_ZH[unit] || unit).filter(Boolean).join('/');
  const labelZh = item.labelZh || (catalogItem ? stripHash(catalogItem.display_name) : key);
  const labelEn = item.labelEn || (catalogItem ? stripHash(catalogItem.display_name_en) : key);
  const keywords = unique([
    ...(catalogItem ? catalogKeywords(catalogItem) : []),
    labelZh,
    labelEn,
    String(labelEn || '').toLowerCase(),
    ...windows,
    ...String(unitLabel || '').split('/'),
    source,
    '选股条件',
    '筛选字段',
  ]);
  const entry = {
    key,
    labelZh,
    labelEn,
    keywords,
    window: windows.join('/'),
    unit: unitLabel,
    source: `screen_spec/${source}`,
    ops: Array.isArray(item.ops) ? [...item.ops] : [],
    units,
    valueType: item.valueType || (units.includes('boolean') ? 'boolean' : 'number'),
  };
  if (Array.isArray(item.enumOptions) && item.enumOptions.length) entry.enumOptions = item.enumOptions;
  if (item.supported === false) entry.supported = false;
  if (Array.isArray(item.unsupportedWindows) && item.unsupportedWindows.length) {
    entry.unsupportedWindows = [...item.unsupportedWindows];
  }
  if (typeof item.unsupportedReason === 'string' && item.unsupportedReason.trim()) {
    entry.unsupportedReason = item.unsupportedReason.trim();
  }
  return entry;
}

function jsValue(value) {
  return JSON.stringify(value);
}

function renderEntry(entry) {
  const parts = [
    `key: ${jsValue(entry.key)}`,
    `labelZh: ${jsValue(entry.labelZh)}`,
    `labelEn: ${jsValue(entry.labelEn)}`,
    `keywords: ${jsValue(entry.keywords)}`,
  ];
  if (entry.window) parts.push(`window: ${jsValue(entry.window)}`);
  if (entry.unit) parts.push(`unit: ${jsValue(entry.unit)}`);
  parts.push(`source: ${jsValue(entry.source)}`);
  if (Array.isArray(entry.ops)) parts.push(`ops: ${jsValue(entry.ops)}`);
  if (Array.isArray(entry.units)) parts.push(`units: ${jsValue(entry.units)}`);
  if (entry.valueType) parts.push(`valueType: ${jsValue(entry.valueType)}`);
  if (entry.enumOptions) parts.push(`enumOptions: ${jsValue(entry.enumOptions)}`);
  if (entry.supported === false) parts.push('supported: false');
  if (entry.unsupportedWindows) parts.push(`unsupportedWindows: ${jsValue(entry.unsupportedWindows)}`);
  if (entry.unsupportedReason) parts.push(`unsupportedReason: ${jsValue(entry.unsupportedReason)}`);
  return `  { ${parts.join(', ')} }`;
}

export function renderDataFactorsModule(catalog, screenable) {
  const catalogItems = Array.isArray(catalog) ? catalog : [];
  const fields = Array.isArray(screenable?.fields) ? screenable.fields : [];
  const screenableByKey = new Map(
    fields.map((item) => [String(item.factor_key || item.key || ''), item]).filter(([key]) => key),
  );
  const catalogByKey = new Map(
    catalogItems.map((item) => [String(item.factor_key || ''), item]).filter(([key]) => key),
  );
  const seen = new Set();
  const entries = [];
  for (const item of catalogItems) {
    const key = String(item.factor_key || '');
    if (!key || seen.has(key)) continue;
    seen.add(key);
    const overlay = screenableByKey.get(key);
    entries.push(overlay ? screenableEntry(overlay, item) : catalogEntry(item));
  }
  for (const item of fields) {
    const key = String(item.factor_key || item.key || '');
    if (!key || seen.has(key)) continue;
    seen.add(key);
    entries.push(screenableEntry(item, catalogByKey.get(key)));
  }
  const header = [
    '/**',
    ' * 因子词表（由 scripts/generate-data-factors.mjs 生成，非手工编造）',
    ' *',
    ' * 数据来源：',
    ' *   services/invstbot/data/factors/factor_catalog.json',
    ' *   services/invstbot/data/factors/screenable_fields.json（谓词注册表由此派生）',
    ` * 生成时间：${new Date().toISOString().slice(0, 19).replace('T', ' ')}`,
    ` * 条目数：${entries.length}`,
    ' * 同一 key 同时出现在目录与可筛选表时以可筛选表为准。',
    ' * 重新生成：node scripts/generate-data-factors.mjs  （校验：--check）',
    ' */',
    '',
    'export const DATA_FACTORS = [',
  ];
  return `${header.join('\n')}\n${entries.map(renderEntry).join(',\n')},\n];\n`;
}

function loadSources() {
  return {
    catalog: JSON.parse(readFileSync(CATALOG_JSON, 'utf8')),
    screenable: JSON.parse(readFileSync(SCREENABLE_JSON, 'utf8')),
  };
}

function main(argv) {
  const check = argv.includes('--check');
  const { catalog, screenable } = loadSources();
  const expected = renderDataFactorsModule(catalog, screenable);
  let current = '';
  try { current = readFileSync(FACTORS_MODULE, 'utf8'); } catch { current = ''; }
  const normalize = (text) => text.replace(/ \* 生成时间：.*\n/, ' * 生成时间：<stamp>\n');
  if (normalize(current) === normalize(expected)) {
    console.log(`dataFactors.js is in sync with factor_catalog.json ∪ screenable_fields.json (${expected.split('\n').filter((line) => line.startsWith('  { key:')).length} entries)`);
    return 0;
  }
  if (check) {
    console.error('dataFactors.js is out of sync; run: node scripts/generate-data-factors.mjs');
    return 1;
  }
  writeFileSync(FACTORS_MODULE, expected);
  console.log(`wrote ${path.relative(process.cwd(), FACTORS_MODULE)}`);
  return 0;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exit(main(process.argv.slice(2)));
}
