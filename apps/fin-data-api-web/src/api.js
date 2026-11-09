export const DATA_PREFIX = '/api/compat/v1';

export async function request(path, { method = 'GET', body, csrf, signal } = {}) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (csrf) headers['X-CSRF-Token'] = csrf;
  const response = await fetch(path, {
    method,
    headers,
    credentials: 'same-origin',
    signal,
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
  const contentType = response.headers.get('content-type') || '';
  const payload = contentType.includes('application/json') ? await response.json() : null;
  if (!response.ok) {
    const message =
      typeof payload?.message === 'string'
        ? payload.message
        : typeof payload?.detail === 'string'
          ? payload.detail
          : `请求暂未完成（HTTP ${response.status}）`;
    throw Object.assign(new Error(message), { status: response.status, code: payload?.code });
  }
  if (payload === null) throw new Error('服务未返回有效的 JSON，请稍后重试。');
  return payload;
}

export function operationPath(operation) {
  const path = operation.path;
  if (
    typeof path !== 'string' ||
    !path.startsWith('/') ||
    path.includes('..') ||
    /[?#\\\s]/.test(path)
  )
    throw new Error('接口路径不可用。');
  const full = path.startsWith(`${DATA_PREFIX}/`) ? path : `${DATA_PREFIX}${path}`;
  if (!/^\/api\/compat\/v1\/[a-z0-9/_-]+$/.test(full)) throw new Error('该接口暂不支持在线试调。');
  return full;
}

export function operationKey(operation) {
  return operation.id || operation.operation_id || operation.operationId || operation.op || '';
}

export function available(operation) {
  return operation.status === 'available';
}

export function dereference(schema, spec) {
  if (!schema?.$ref) return schema || {};
  if (!schema.$ref.startsWith('#/')) return {};
  const pointer = schema.$ref
    .slice(2)
    .split('/')
    .map((part) => part.replace(/~1/g, '/').replace(/~0/g, '~'));
  return pointer.reduce((value, key) => value?.[key], spec) || {};
}

export function schemaType(schema, spec) {
  const resolved = dereference(schema, spec);
  const variants = resolved.anyOf || resolved.oneOf;
  if (variants) return variants.map((variant) => schemaType(variant, spec)).join(' | ');
  return resolved.type || (resolved.properties ? 'object' : '—');
}

export function openapiOperation(operation, spec) {
  try {
    return spec?.paths?.[operationPath(operation)]?.[operation.method?.toLowerCase()] || {};
  } catch {
    return {};
  }
}

export function requestSchema(operation, spec) {
  if (operation.requestSchema) return dereference(operation.requestSchema, spec);
  const contract = openapiOperation(operation, spec);
  const body = contract.requestBody?.content?.['application/json']?.schema;
  const resolvedBody = body ? dereference(body, spec) : null;
  const parameters = (contract.parameters || []).filter((parameter) => parameter.in === 'query');
  return {
    type: 'object',
    ...(resolvedBody || {}),
    properties: {...(resolvedBody?.properties || {}), ...Object.fromEntries(
      parameters.map((parameter) => [
        parameter.name,
        {
          ...dereference(parameter.schema, spec),
          description: parameter.description || parameter.schema?.description,
        },
      ]),
    )},
    required: [...(resolvedBody?.required || []), ...parameters
      .filter((parameter) => parameter.required)
      .map((parameter) => parameter.name)],
  };
}

function acceptedNames(schema) {
  return new Set(Object.keys(schema?.properties || {}));
}

function clipExample(value, names) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  if (!names.size) return { ...value };
  return Object.fromEntries(Object.entries(value).filter(([name]) => names.has(name)));
}

const SINGLE_SELECTORS = [
  'stockCode',
  'fundCode',
  'indexCode',
  'industryCode',
  'cbCode',
  'bondCode',
  'futureCode',
  'tsCode',
];

export function requestExample(operation, spec) {
  const schema = requestSchema(operation, spec);
  const names = acceptedNames(schema);
  const clip = (value) => clipExample(value, names);
  if (operation.example && typeof operation.example === 'object' && !Array.isArray(operation.example)) {
    return clip(operation.example);
  }
  const contract = openapiOperation(operation, spec);
  const published = contract['x-request-example'];
  if (published && typeof published === 'object' && !Array.isArray(published)) return clip(published);
  const jsonBody = contract.requestBody?.content?.['application/json'];
  if (jsonBody?.example && typeof jsonBody.example === 'object') return clip(jsonBody.example);
  const mediaExample = Object.values(jsonBody?.examples || {})[0]?.value;
  if (mediaExample && typeof mediaExample === 'object') return clip(mediaExample);
  if (schema.example && typeof schema.example === 'object') return clip(schema.example);
  const fromParameters = Object.fromEntries(
    (contract.parameters || []).flatMap((parameter) =>
      parameter.example !== undefined && (!names.size || names.has(parameter.name))
        ? [[parameter.name, parameter.example]]
        : [],
    ),
  );
  if (Object.keys(fromParameters).length) return fromParameters;
  return Object.fromEntries(
    Object.entries(schema.properties || {}).flatMap(([name, raw]) => {
      const field = dereference(raw, spec);
      const value = field.example ?? field.examples?.[0] ?? field.default ?? field.enum?.[0];
      if (value !== undefined) return [[name, value]];
      return schema.required?.includes(name) ? [[name, '']] : [];
    }),
  );
}

export function sameExample(left, right) {
  const pairs = (value) =>
    Object.keys(value || {})
      .sort()
      .map((key) => [key, value[key]]);
  return JSON.stringify(pairs(left)) === JSON.stringify(pairs(right));
}

export function referenceRequestExample(sample, schema, contractExample) {
  if (!sample || typeof sample !== 'object' || Array.isArray(sample)) return null;
  const names = acceptedNames(schema);
  const projected = {};
  for (const [key, value] of Object.entries(sample)) {
    if (!names.has(key)) continue;
    projected[key] = Object.prototype.hasOwnProperty.call(contractExample, key)
      ? contractExample[key]
      : value;
  }
  for (const single of SINGLE_SELECTORS) {
    const plural = `${single}s`;
    if (!(single in projected) || !(plural in projected)) continue;
    if (plural in contractExample && !(single in contractExample)) delete projected[single];
    else delete projected[plural];
  }
  return Object.keys(projected).length ? projected : null;
}

export function dataRequest(operation, parameters, key) {
  if (!available(operation)) throw new Error('该接口尚未开放。');
  if (!key.trim()) throw new Error('请输入 API Key。');
  if (!parameters || Array.isArray(parameters) || typeof parameters !== 'object')
    throw new Error('请求参数须为 JSON 对象。');
  const method = String(operation.method).toUpperCase();
  if (!['GET', 'POST'].includes(method)) throw new Error('该方法暂不支持在线试调。');
  const path = operationPath(operation);
  const headers = { Accept: 'application/json', apiKey: key.trim() };
  if (method === 'GET') {
    const query = new URLSearchParams();
    for (const [name, value] of Object.entries(parameters)) {
      if (value === undefined || value === null) continue;
      for (const item of Array.isArray(value) ? value : [value]) {
        if (typeof item === 'object')
          throw new Error('GET 参数须为字符串、数字、布尔值或它们的数组。');
        query.append(name, String(item));
      }
    }
    return {
      path: `${path}${query.size ? `?${query}` : ''}`,
      options: { method, headers, credentials: 'omit' },
    };
  }
  headers['Content-Type'] = 'application/json';
  const query = new URLSearchParams();
  const body = {...parameters};
  for (const name of operation.queryFields || []) {
    const value = body[name];
    delete body[name];
    if (value === undefined || value === null) continue;
    if (typeof value === 'object') throw new Error('查询参数须为单个字符串、数字或布尔值。');
    query.set(name, String(value));
  }
  return {
    path: `${path}${query.size ? `?${query}` : ''}`,
    options: { method, headers, credentials: 'omit', body: JSON.stringify(body) },
  };
}

export function curlExample(operation, parameters, origin) {
  const { path, options } = dataRequest(operation, parameters, '<your-api-key>');
  const quote = (value) => `'${String(value).replaceAll("'", "'\\''")}'`;
  const lines = [
    `curl -sS -X ${options.method} ${quote(`${origin}${path}`)}`,
    "  -H 'apiKey: <your-api-key>'",
  ];
  if (options.body)
    lines.push("  -H 'Content-Type: application/json'", `  -d ${quote(options.body)}`);
  return lines.join(' \\\n');
}

export async function callData(operation, parameters, key, signal) {
  const { path, options } = dataRequest(operation, parameters, key);
  const started = performance.now();
  const response = await fetch(path, { ...options, signal });
  const text = await response.text();
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    body = '服务未返回 JSON 响应。';
  }
  return { status: response.status, body, duration: Math.round(performance.now() - started) };
}

export function categoryPath(operation) {
  const raw = operation.categoryPath || operation.category_path || operation.category;
  return (Array.isArray(raw) ? raw : String(raw || '').split('/'))
    .map((part) => String(part).trim())
    .filter(Boolean);
}

export function directoryEntries(operations) {
  const entries = new Map();
  for (const operation of operations) {
    const parts = categoryPath(operation);
    for (let level = 1; level <= parts.length; level += 1) {
      const path = parts.slice(0, level);
      const key = path.join(' / ');
      if (!entries.has(key)) entries.set(key, { key, path, label: path.at(-1), count: 0 });
      entries.get(key).count += 1;
    }
  }
  return [...entries.values()];
}

export function groupedOperations(operations) {
  const groups = new Map();
  for (const operation of operations) {
    const path = categoryPath(operation).join(' / ');
    if (!groups.has(path)) groups.set(path, []);
    groups.get(path).push(operation);
  }
  return [...groups].map(([path, items]) => ({ path, items }));
}

export function schemaFields(schema, spec) {
  const document = { ...spec, $defs: { ...spec?.$defs, ...schema?.$defs } };
  const rows = [];
  function visit(raw, prefix, ancestors, depth) {
    if (!raw || depth > 6 || (raw.$ref && ancestors.includes(raw.$ref))) return;
    const resolved = dereference(raw, document);
    const branch = (resolved.anyOf || resolved.oneOf || []).find((entry) => entry.type !== 'null');
    if (branch) {
      visit(branch, prefix, ancestors, depth + 1);
      return;
    }
    const nextAncestors = raw.$ref ? [...ancestors, raw.$ref] : ancestors;
    if (resolved.type === 'array') {
      visit(resolved.items, `${prefix}[]`, nextAncestors, depth + 1);
      return;
    }
    for (const [name, value] of Object.entries(resolved.properties || {})) {
      const field = dereference(value, document);
      const path = prefix ? `${prefix}.${name}` : name;
      rows.push({
        name: path,
        schema: field,
        required: resolved.required?.includes(name) || false,
      });
      visit(value, path, nextAncestors, depth + 1);
    }
  }
  visit(schema, '', [], 0);
  return rows;
}
