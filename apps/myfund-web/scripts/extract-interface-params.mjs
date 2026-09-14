#!/usr/bin/env node
/**
 * 从 fin-data OpenAPI 抽取 query/path 参数，生成 src/data/dataInterfaceParams.js。
 * 用法：node scripts/extract-interface-params.mjs
 * 可选：FIN_DATA_OPENAPI_URL=http://127.0.0.1:8000/openapi.json
 */
import { writeFileSync } from 'node:fs';

const OPENAPI_URL = process.env.FIN_DATA_OPENAPI_URL || 'http://127.0.0.1:8000/openapi.json';
const OUT = new URL('../src/data/dataInterfaceParams.js', import.meta.url);
const METHODS = new Set(['get', 'put', 'post', 'delete', 'patch', 'head', 'options']);

function resolveRef(spec, ref) {
  if (typeof ref !== 'string' || !ref.startsWith('#/')) return null;
  let current = spec;
  for (const part of ref.slice(2).split('/')) current = current?.[part];
  return current ?? null;
}

function unwrapSchema(schema, spec, seen = new Set()) {
  if (!schema || typeof schema !== 'object') return {};
  if (schema.$ref) {
    if (seen.has(schema.$ref)) return {};
    seen.add(schema.$ref);
    return unwrapSchema(resolveRef(spec, schema.$ref), spec, seen);
  }
  const variants = schema.anyOf || schema.oneOf;
  if (Array.isArray(variants)) {
    const unwrapped = variants.map((item) => unwrapSchema(item, spec, seen));
    const nonNull = unwrapped.filter((item) => item.type !== 'null');
    const picked = nonNull[0] || unwrapped[0] || {};
    return {
      ...picked,
      enum: picked.enum || schema.enum,
      default: schema.default !== undefined ? schema.default : picked.default,
      description: schema.description || picked.description,
    };
  }
  return schema;
}

function normalizeType(schema, enums) {
  if (enums) return 'enum';
  const type = schema?.type;
  if (type === 'integer' || type === 'number') return 'number';
  if (type === 'boolean') return 'boolean';
  return 'string';
}

function normalizeParam(spec, raw) {
  let param = raw;
  if (param?.$ref) param = resolveRef(spec, param.$ref);
  if (!param || typeof param !== 'object') return null;
  if (param.in !== 'query' && param.in !== 'path') return null;
  if (typeof param.name !== 'string' || !param.name) return null;
  const schema = unwrapSchema(param.schema || {
    type: param.type, enum: param.enum, default: param.default, description: param.description,
  }, spec);
  const enums = Array.isArray(schema.enum) && schema.enum.length
    ? schema.enum
    : (Array.isArray(param.enum) && param.enum.length ? param.enum : null);
  const description = typeof (param.description || schema.description) === 'string'
    ? (param.description || schema.description) : '';
  return {
    name: param.name,
    in: param.in,
    type: normalizeType(schema, enums),
    required: Boolean(param.required),
    default: schema.default !== undefined ? schema.default : (param.default !== undefined ? param.default : null),
    enum: enums,
    description,
  };
}

function collectParams(spec, pathItem, operation) {
  const list = [...(pathItem.parameters || []), ...(operation.parameters || [])];
  const byName = new Map();
  for (const raw of list) {
    const param = normalizeParam(spec, raw);
    if (param) byName.set(param.name, param);
  }
  return [...byName.values()];
}

function stamp() {
  return new Date().toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai' });
}

const response = await fetch(OPENAPI_URL);
if (!response.ok) throw new Error(`openapi ${response.status} ${response.statusText} from ${OPENAPI_URL}`);
const spec = await response.json();

const entries = [];
for (const [path, pathItem] of Object.entries(spec.paths || {})) {
  if (!pathItem || typeof pathItem !== 'object') continue;
  for (const [method, operation] of Object.entries(pathItem)) {
    if (!METHODS.has(method) || !operation || typeof operation !== 'object') continue;
    entries.push([`${method.toUpperCase()} ${path}`, collectParams(spec, pathItem, operation)]);
  }
}
entries.sort(([left], [right]) => left.localeCompare(right));

const lines = [
  '/**',
  ' * 数据接口参数表（自动抽取，非手工编造）',
  ' *',
  ' * 数据来源：',
  ` *   ${OPENAPI_URL}`,
  ' *   抽取脚本：scripts/extract-interface-params.mjs',
  ' *   仅保留 OpenAPI in=query/path 参数，丢弃 header。',
  ` * 生成时间：${stamp()}`,
  ` * 条目数：${entries.length}`,
  ' * 字段：name / in / type / required / default / enum / description',
  ' * type 归一：integer|number→number，boolean→boolean，enum 有值→enum，其它→string',
  ' */',
  '',
  'export const DATA_INTERFACE_PARAMS = {',
];
for (const [key, params] of entries) {
  lines.push(`  ${JSON.stringify(key)}: ${JSON.stringify(params)},`);
}
lines.push('};');
lines.push('');

writeFileSync(OUT, lines.join('\n'));
const withParams = entries.filter(([, params]) => params.length).length;
console.log(`wrote ${entries.length} ops (${withParams} with query/path params) → ${OUT.pathname}`);
