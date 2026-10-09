import test from 'node:test';
import assert from 'node:assert/strict';
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { DATA_INTERFACE_PARAMS } from '../data/dataInterfaceParams.js';
import {
  formValueFromParam, interfaceParamSpecs, interfaceParamsKey, mergeInterfaceParams,
  paramValueFromForm, splitInterfaceParams,
} from './interfaceParams.js';

const declared = [
  { name: 'codes', in: 'query', type: 'string', required: false, default: null, enum: null, description: 'codes' },
  { name: 'limit', in: 'query', type: 'number', required: true, default: 50, enum: null, description: 'limit' },
  { name: 'refresh', in: 'query', type: 'boolean', required: false, default: false, enum: null, description: 'refresh' },
  { name: 'freq', in: 'query', type: 'enum', required: false, default: null, enum: ['D', 'W', 1], description: 'freq' },
];

test('catalog realtime interface maps to generated OpenAPI params', () => {
  const api = DATA_INTERFACES.find((item) => item.key === 'aspd_quote_realtime');
  assert.ok(api);
  assert.equal(interfaceParamsKey(api), 'GET /api/v1/aspd/quote/realtime');
  const specs = interfaceParamSpecs(api);
  assert.ok(specs.length >= 1);
  assert.ok(specs.every((item) => item.in === 'query' || item.in === 'path'));
  assert.ok(specs.some((item) => item.name === 'codes' && item.type === 'string'));
  assert.equal(interfaceParamSpecs(undefined).length, 0);
  assert.equal(interfaceParamSpecs({ method: 'GET', path: '/no/such/api' }).length, 0);
  assert.ok(Object.hasOwn(DATA_INTERFACE_PARAMS, 'GET /api/v1/aspd/quote/realtime'));
});

test('split fills declared keys and keeps undeclared extras', () => {
  const { form, extra } = splitInterfaceParams({
    codes: '600519', limit: 20, extraFlag: true, nested: { n: 1 },
  }, declared);
  assert.deepEqual(form, { codes: '600519', limit: 20 });
  assert.deepEqual(extra, { extraFlag: true, nested: { n: 1 } });
  assert.deepEqual(splitInterfaceParams(['not-an-object'], declared), { form: {}, extra: {} });
  assert.deepEqual(splitInterfaceParams(null, declared), { form: {}, extra: {} });
});

test('empty form omits declared params (clear) without dropping extras', () => {
  const previous = { codes: '600519', extraFlag: 1 };
  const merged = mergeInterfaceParams({
    form: { codes: '', extraFlag: 1 },
    extraText: JSON.stringify({ extraFlag: 1 }),
    previousParams: previous,
    declared,
  });
  assert.equal(Object.hasOwn(merged, 'codes'), false);
  assert.equal(merged.extraFlag, 1);
  const cleared = mergeInterfaceParams({
    form: { codes: '   ' }, extraText: undefined, previousParams: previous, declared,
  });
  assert.equal(Object.hasOwn(cleared, 'codes'), false);
  assert.equal(cleared.extraFlag, 1);
});

test('type conversion covers enum, number and boolean', () => {
  assert.equal(paramValueFromForm(declared[1], '20'), 20);
  assert.equal(paramValueFromForm(declared[1], 8), 8);
  assert.equal(paramValueFromForm(declared[1], '  '), undefined);
  assert.equal(paramValueFromForm(declared[1], 'abc'), 'abc');
  assert.equal(paramValueFromForm(declared[2], 'true'), true);
  assert.equal(paramValueFromForm(declared[2], 'false'), false);
  assert.equal(paramValueFromForm(declared[2], ''), undefined);
  assert.equal(paramValueFromForm(declared[3], 'D'), 'D');
  assert.equal(paramValueFromForm(declared[3], '1'), 1);
  assert.equal(paramValueFromForm(declared[3], 'custom'), 'custom');
  assert.equal(formValueFromParam(declared[2], true), 'true');
  assert.equal(formValueFromParam(declared[2], false), 'false');
  assert.equal(formValueFromParam(declared[1], 50), '50');
  assert.equal(formValueFromParam(declared[0], null), '');
  const typed = mergeInterfaceParams({
    form: { limit: '12', refresh: 'true', freq: '1', codes: '600519.SH' },
    extraText: '{}',
    previousParams: {},
    declared,
  });
  assert.deepEqual(typed, { codes: '600519.SH', limit: 12, refresh: true, freq: 1 });
});

test('custom JSON merge is declared-wins and preserves extras on bad JSON', () => {
  const previous = { codes: 'aaa', extraFlag: 1, stale: true };
  const merged = mergeInterfaceParams({
    form: { codes: 'bbb' },
    extraText: JSON.stringify({ codes: 'from-json', extraFlag: 2, extraOnly: 'keep' }),
    previousParams: previous,
    declared,
  });
  assert.equal(merged.codes, 'bbb');
  assert.equal(merged.extraFlag, 2);
  assert.equal(merged.extraOnly, 'keep');
  assert.equal(Object.hasOwn(merged, 'stale'), false);

  const emptyFormDropsDeclaredEvenIfJsonHasIt = mergeInterfaceParams({
    form: { codes: '' },
    extraText: '{"codes":"from-json","extraFlag":9}',
    previousParams: previous,
    declared,
  });
  assert.equal(Object.hasOwn(emptyFormDropsDeclaredEvenIfJsonHasIt, 'codes'), false);
  assert.equal(emptyFormDropsDeclaredEvenIfJsonHasIt.extraFlag, 9);

  const invalid = mergeInterfaceParams({
    form: { codes: 'ccc' },
    extraText: '{not json',
    previousParams: previous,
    declared,
  });
  assert.equal(invalid.codes, 'ccc');
  assert.equal(invalid.extraFlag, 1);
  assert.equal(invalid.stale, true);

  const arrayJson = mergeInterfaceParams({
    form: { codes: 'ddd' },
    extraText: '["nope"]',
    previousParams: previous,
    declared,
  });
  assert.equal(arrayJson.extraFlag, 1);
  assert.equal(arrayJson.codes, 'ddd');

  const scalar = mergeInterfaceParams({
    form: {}, extraText: '1', previousParams: previous, declared,
  });
  assert.equal(scalar.extraFlag, 1);

  const clearedExtras = mergeInterfaceParams({
    form: { codes: 'eee' }, extraText: '   ', previousParams: previous, declared,
  });
  assert.deepEqual(clearedExtras, { codes: 'eee' });

  const omitExtraTextKeepsPrevious = mergeInterfaceParams({
    form: { codes: 'fff' }, previousParams: previous, declared,
  });
  assert.equal(omitExtraTextKeepsPrevious.extraFlag, 1);
  assert.equal(omitExtraTextKeepsPrevious.codes, 'fff');

  const nonObjectPrevious = mergeInterfaceParams({
    form: { codes: 'ggg' }, extraText: '{', previousParams: ['x'], declared,
  });
  assert.deepEqual(nonObjectPrevious, { codes: 'ggg' });
});

test('array params coerce from comma-separated form values', () => {
  const spec = { name: 'tags', type: 'array', required: false };
  assert.equal(formValueFromParam(spec, ['a', 'b']), 'a,b');
  assert.equal(formValueFromParam(spec, null), '');
  assert.deepEqual(paramValueFromForm(spec, 'a, b, ,c'), ['a', 'b', 'c']);
  assert.deepEqual(paramValueFromForm(spec, ['x']), ['x']);
  assert.equal(paramValueFromForm(spec, '   '), undefined);
  assert.equal(paramValueFromForm(spec, ''), undefined);
  const merged = mergeInterfaceParams({
    form: { tags: 'gold, silver' }, extraText: '{}', previousParams: {}, declared: [spec],
  });
  assert.deepEqual(merged, { tags: ['gold', 'silver'] });
});

test('interfaces without declared params keep every key in extras', () => {
  const params = { codes: '600519', foo: 1 };
  assert.deepEqual(splitInterfaceParams(params, []), { form: {}, extra: params });
  assert.deepEqual(splitInterfaceParams(params, undefined), { form: {}, extra: params });
  const merged = mergeInterfaceParams({
    form: { codes: 'ignored' },
    extraText: JSON.stringify(params),
    previousParams: params,
    declared: [],
  });
  assert.deepEqual(merged, params);
  assert.deepEqual(interfaceParamSpecs({ method: 'GET', path: '/api/v1/aspd/health' }), []);
  assert.ok(Object.hasOwn(DATA_INTERFACE_PARAMS, 'GET /api/v1/aspd/health'));
});
