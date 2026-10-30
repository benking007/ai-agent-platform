import assert from 'node:assert/strict';
import test from 'node:test';
import { emptyMybotModel, mybotMaxOutputTokens, mybotModelPayload, mybotSamplingPolicy, withMybotEffort } from './mybotModelForm.js';

test('MyBot creates high effort without legacy sampling defaults', () => {
  const model = emptyMybotModel();
  assert.equal(model.max_tokens, 65536);
  assert.equal(model.thinking_level, 'high');
  for (const name of ['temperature', 'top_p', 'seed']) assert.equal(model[name], null);
});

test('effort switch follows standard output allowances in both directions', () => {
  const deep = withMybotEffort(emptyMybotModel(), 'max');
  assert.equal(deep.max_tokens, 131072);
  assert.equal(withMybotEffort(deep, 'high').max_tokens, 65536);
  assert.equal(withMybotEffort({ ...deep, max_tokens: '' }, 'max').max_tokens, 131072);
});

test('effort switch preserves a deliberately customized output cap', () => {
  assert.equal(withMybotEffort({ ...emptyMybotModel(), max_tokens: '4096' }, 'max').max_tokens, '4096');
});

test('payload preserves explicit zero sampling and clears blank optional values', () => {
  const payload = mybotModelPayload({ ...emptyMybotModel(), key: 'custom', temperature: '0', top_p: '', seed: 0, max_tokens: '' });
  assert.equal(payload.temperature, 0);
  assert.equal(payload.top_p, null);
  assert.equal(payload.seed, 0);
  assert.equal(payload.max_tokens, null);
  assert.equal(payload.extra_config, '{}');
  assert.equal('api_key' in payload, false);
});

test('editing never silently resubmits a masked API key or resets custom config', () => {
  const form = { ...emptyMybotModel(), id: 8, key: 'custom', max_tokens: 2222, extra_config: '{"custom":true}', api_key_masked: '***' };
  const payload = mybotModelPayload(form);
  assert.equal('api_key' in payload, false);
  assert.equal(payload.max_tokens, 2222);
  assert.equal(payload.extra_config, '{"custom":true}');
});

test('DeepSeek thinking disables non-effective controls while preserving stored values', () => {
  const form = { ...emptyMybotModel(), backend: 'deepseek-flash', temperature: 0.2, top_p: 0.9, seed: 42 };
  assert.deepEqual(mybotSamplingPolicy(form), { samplingDisabled: true, seedDisabled: true });
  const payload = mybotModelPayload(form);
  assert.equal(payload.temperature, 0.2);
  assert.equal(payload.top_p, 0.9);
  assert.equal(payload.seed, 42);
  assert.deepEqual(mybotSamplingPolicy({ ...form, extra_config: '{"thinking":{"type":"disabled"}}' }), { samplingDisabled: false, seedDisabled: true });
  assert.deepEqual(mybotSamplingPolicy({ ...form, provider: 'custom' }), { samplingDisabled: false, seedDisabled: false });
});

test('output input constrains DeepSeek without reducing other provider limits', () => {
  const model = { ...emptyMybotModel(), backend: 'deepseek-flash' };
  assert.equal(mybotMaxOutputTokens(model), 393216);
  assert.equal(mybotMaxOutputTokens({ ...model, provider: ' DEEPSEEK ', backend: ' DeepSeek-Pro ' }), 393216);
  assert.equal(mybotMaxOutputTokens({ ...model, provider: 'custom' }), 1000000);
  assert.equal(mybotMaxOutputTokens({ ...model, backend: 'custom-model' }), 1000000);
});
