import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  available,
  categoryPath,
  directoryEntries,
  groupedOperations,
  schemaFields,
  operationKey,
  callData,
  curlExample,
  dataRequest,
  dereference,
  operationPath,
  request,
  referenceRequestExample,
  requestExample,
  requestSchema,
  sameExample,
} from './api.js';

const operation = {
  operationId: 'fund_nav',
  method: 'POST',
  path: '/api/compat/v1/fund/nav/history',
  status: 'available',
};

test('online calls require a released same-origin operation and never send session cookies', () => {
  const result = dataRequest(operation, { fundCode: '110011' }, ' secret-key ');
  assert.equal(result.path, operation.path);
  assert.equal(result.options.credentials, 'omit');
  assert.equal(result.options.headers.apiKey, 'secret-key');
  assert.deepEqual(JSON.parse(result.options.body), { fundCode: '110011' });
  assert.throws(() => dataRequest({ ...operation, status: 'unavailable' }, {}, 'key'));
  assert.throws(() => dataRequest({ ...operation, method: 'DELETE' }, {}, 'key'));
  assert.throws(() => dataRequest(operation, {}, '  '));
  assert.throws(() => dataRequest(operation, [], 'key'));
});

test('operation paths cannot escape the configured data prefix', () => {
  for (const path of [
    'https://evil.example/api',
    '//evil.example',
    '/fund/../console',
    '/%2e%2e/console',
    '/fund?target=http',
    '/fund\\other',
    '/fund#fragment',
    '/fund/{code}',
  ]) {
    assert.throws(() => operationPath({ ...operation, path }), path);
  }
  assert.equal(operationPath({ ...operation, path: '/fund/nav/history' }), operation.path);
  assert.equal(available({ status: 'planned' }), false);
});

test('GET query encoding preserves array and scalar values without a body', () => {
  const result = dataRequest(
    { ...operation, method: 'GET' },
    { fundCode: ['110011', '000001'], pageSize: 10, exact: false, omitted: null },
    'key',
  );
  const url = new URL(result.path, 'https://api.example');
  assert.deepEqual(url.searchParams.getAll('fundCode'), ['110011', '000001']);
  assert.equal(url.searchParams.get('exact'), 'false');
  assert.equal(url.searchParams.get('omitted'), null);
  assert.equal(result.options.body, undefined);
  assert.throws(() => dataRequest({ ...operation, method: 'GET' }, { unexpected: {} }, 'key'));
});

test('curl examples shell-quote apostrophes and never incorporate the actual in-memory Key', () => {
  const sample = curlExample(operation, { name: "O'Reilly" }, 'https://api.example');
  assert.ok(sample.includes("O'\\''Reilly"));
  assert.ok(sample.includes('apiKey: <your-api-key>'));
  assert.ok(sample.includes('https://api.example/api/compat/v1/fund/nav/history'));
});

test('examples and fields are taken from catalog schemas and OpenAPI definitions', () => {
  const spec = {
    components: {
      schemas: {
        Query: {
          type: 'object',
          required: ['code'],
          properties: {
            code: { type: 'string', example: '110011' },
            page: { type: 'integer', default: 1 },
          },
        },
      },
    },
    paths: {
      [operation.path]: {
        post: {
          requestBody: {
            content: { 'application/json': { schema: { $ref: '#/components/schemas/Query' } } },
          },
        },
      },
    },
  };
  assert.deepEqual(requestExample(operation, spec), { code: '110011', page: 1 });
  assert.equal(requestSchema(operation, spec).type, 'object');
  assert.deepEqual(requestExample({ ...operation, example: { code: 'other' } }, spec), {
    code: 'other',
  });
  assert.deepEqual(
    requestExample({ ...operation, example: { code: '110011', stockCode: '600519' } }, spec),
    { code: '110011' },
  );
  const fundSchema = requestSchema(operation, spec);
  assert.deepEqual(
    referenceRequestExample(
      { fundCode: '600519', fundCodes: ['000001', '600519'], listStatus: '1' },
      { properties: { fundCode: { type: 'string' }, fundCodes: { type: 'array' } } },
      { fundCode: '110011' },
    ),
    { fundCode: '110011' },
  );
  assert.equal(sameExample({ b: 1, a: 2 }, { a: 2, b: 1 }), true);
  assert.equal(fundSchema.type, 'object');
  assert.deepEqual(dereference({ $ref: 'https://external.example/schema' }, spec), {});
});

test('console writes use session and CSRF header while preserving structured errors', async () => {
  const oldFetch = globalThis.fetch;
  try {
    let observed;
    globalThis.fetch = async (path, options) => {
      observed = { path, options };
      return new Response(JSON.stringify({ api_key: 'new-key' }), {
        headers: { 'Content-Type': 'application/json' },
      });
    };
    assert.deepEqual(
      await request('/console-api/keys', {
        method: 'POST',
        body: { name: 'App' },
        csrf: 'csrf-token',
      }),
      { api_key: 'new-key' },
    );
    assert.equal(observed.options.credentials, 'same-origin');
    assert.equal(observed.options.headers['X-CSRF-Token'], 'csrf-token');
    globalThis.fetch = async () =>
      new Response(JSON.stringify({ code: 40101, message: '请重新登录' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      });
    await assert.rejects(
      request('/console-api/keys'),
      (error) => error.status === 401 && error.code === 40101 && error.message === '请重新登录',
    );
  } finally {
    globalThis.fetch = oldFetch;
  }
});

test('trial returns failed HTTP and business code for user inspection', async () => {
  const oldFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () =>
      new Response(JSON.stringify({ code: 42902, message: '配额已用完' }), { status: 429 });
    const result = await callData(operation, {}, 'key');
    assert.equal(result.status, 429);
    assert.equal(result.body.code, 42902);
  } finally {
    globalThis.fetch = oldFetch;
  }
});

test('reference hierarchy and operation order remain exactly as supplied', () => {
  const entries = [
    { operationId: 'first', categoryPath: ['沪深京数据', '股票行情', '未复权行情'] },
    { operationId: 'second', categoryPath: ['沪深京数据', '股票行情', '复权行情'] },
    { operationId: 'third', category_path: ['基金', '基金资料'] },
  ];
  assert.deepEqual(categoryPath(entries[0]), ['沪深京数据', '股票行情', '未复权行情']);
  assert.deepEqual(
    directoryEntries(entries).map((entry) => entry.key),
    [
      '沪深京数据',
      '沪深京数据 / 股票行情',
      '沪深京数据 / 股票行情 / 未复权行情',
      '沪深京数据 / 股票行情 / 复权行情',
      '基金',
      '基金 / 基金资料',
    ],
  );
  assert.deepEqual(
    groupedOperations(entries).map((group) => group.items.map((entry) => entry.operationId)),
    [['first'], ['second'], ['third']],
  );
});

test('response field tables resolve schema-local defs and preserve array paths', () => {
  const schema = {
    type: 'object',
    required: ['data'],
    properties: { data: { type: 'array', items: { $ref: '#/$defs/Quote' } } },
    $defs: {
      Quote: {
        type: 'object',
        required: ['price'],
        properties: { price: { type: 'number' }, child: { $ref: '#/$defs/Quote' } },
      },
    },
  };
  const fields = schemaFields(schema, {});
  assert.deepEqual(
    fields.map((field) => field.name),
    ['data', 'data[].price', 'data[].child'],
  );
  assert.equal(fields[1].required, true);
});

test('duplicate reference tool IDs retain distinct navigation identities', () => {
  assert.notEqual(
    operationKey({ id: 'api-153', operationId: 'get_index_valuation' }),
    operationKey({ id: 'api-156', operationId: 'get_index_valuation' }),
  );
});

test('mixed POST places declared selectors in the URL and pagination in the JSON body', () => {
  const mixedOperation={...operation,path:'/api/compat/v1/stock/basic-info',queryFields:['stockCode']};
  const result=dataRequest(mixedOperation,{stockCode:'600519',pageSize:5},'test-key');
  assert.equal(result.path,'/api/compat/v1/stock/basic-info?stockCode=600519');
  assert.deepEqual(JSON.parse(result.options.body),{pageSize:5});
});
