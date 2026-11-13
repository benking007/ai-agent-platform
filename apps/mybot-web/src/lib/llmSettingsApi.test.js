import assert from 'node:assert/strict';
import test, { afterEach, beforeEach } from 'node:test';
import { setToken } from '../api.js';
import { llmSettingsApi, normalizeLlmSettings, providerPayload, selectableModels, validateModelForm, validateProviderForm } from './llmSettingsApi.js';
import { modelSettingsText } from './modelSettingsStrings.js';

let previous;
beforeEach(() => {
  previous = { fetch: globalThis.fetch, localStorage: globalThis.localStorage };
  const store = new Map(); globalThis.localStorage = { getItem: (key) => store.get(key) || null, setItem: (key, value) => store.set(key, String(value)), removeItem: (key) => store.delete(key) };
  setToken('synthetic-llm-user');
});
afterEach(() => { globalThis.fetch = previous.fetch; globalThis.localStorage = previous.localStorage; });
function json(data, status = 200) { return new Response(JSON.stringify(data), { status, headers: { 'content-type': 'application/json' } }); }

test('settings API hits the user-scoped BYOK endpoints with the bearer token', async () => {
  const requests = [];
  globalThis.fetch = async (path, options) => {
    requests.push({ path, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : null, auth: options.headers.Authorization });
    return json(path === '/api/user/llm' ? { providers: [], default_model_id: null, bots: [] } : { ok: true });
  };
  await llmSettingsApi.get();
  await llmSettingsApi.createProvider({ name: 'p', kind: 'openai_compatible', base_url: 'https://api.example.com/v1', api_key: 'sk-12345678' });
  await llmSettingsApi.probeProvider(3);
  await llmSettingsApi.createModel(3, { label: 'X', model_name: 'gpt-x' });
  await llmSettingsApi.testModel(9);
  await llmSettingsApi.setDefault(9);
  await llmSettingsApi.setBotModel(4, null);
  await llmSettingsApi.deleteProvider(3);
  assert.deepEqual(requests.map(({ path, method }) => [path, method]), [
    ['/api/user/llm', 'GET'], ['/api/user/llm/providers', 'POST'], ['/api/user/llm/providers/3/probe', 'POST'],
    ['/api/user/llm/providers/3/models', 'POST'], ['/api/user/llm/models/9/test', 'POST'], ['/api/user/llm/default', 'PUT'],
    ['/api/user/llm/bots/4', 'PUT'], ['/api/user/llm/providers/3', 'DELETE'],
  ]);
  assert.ok(requests.every((item) => item.auth === 'Bearer synthetic-llm-user'));
  assert.deepEqual(requests[5].body, { model_id: 9 });
  assert.deepEqual(requests[6].body, { model_id: null });
});

test('server error detail is surfaced to the form', async () => {
  globalThis.fetch = async () => json({ detail: 'Base URL 不能指向本机或内网地址' }, 422);
  await assert.rejects(llmSettingsApi.createProvider({}), { message: 'Base URL 不能指向本机或内网地址', status: 422 });
});

test('normalize and selectable models keep only enabled models', () => {
  const settings = normalizeLlmSettings({
    providers: [{ id: 1, name: 'OpenAI', models: [{ id: 5, label: 'GPT', enabled: true }, { id: 6, label: 'Old', enabled: false }] }, { id: 2, name: 'Empty' }],
    default_model_id: 5,
    bots: [{ bot_id: 11, model_id: 5 }, { bot_id: null, model_id: 3 }],
  });
  assert.equal(settings.defaultModelId, 5);
  assert.deepEqual(settings.bots, { 11: 5 });
  assert.deepEqual(selectableModels(settings.providers), [{ id: 5, label: 'GPT · OpenAI' }]);
  assert.deepEqual(normalizeLlmSettings(null), { providers: [], defaultModelId: null, bots: {} });
});

test('provider form validation mirrors server rules', () => {
  const ok = { name: 'Mine', kind: 'openai_compatible', base_url: 'https://api.example.com/v1', api_key: 'sk-12345678' };
  assert.equal(validateProviderForm(ok), '');
  assert.equal(validateProviderForm({ ...ok, base_url: 'http://api.example.com' }), 'baseUrlInvalid');
  assert.equal(validateProviderForm({ ...ok, base_url: 'https://u:p@api.example.com' }), 'baseUrlInvalid');
  assert.equal(validateProviderForm({ ...ok, base_url: 'https://api.example.com/?k=1' }), 'baseUrlInvalid');
  assert.equal(validateProviderForm({ ...ok, kind: 'other' }), 'providerKindInvalid');
  assert.equal(validateProviderForm({ ...ok, api_key: 'short' }), 'apiKeyInvalid');
  assert.equal(validateProviderForm({ ...ok, api_key: '' }, { requireKey: false }), '');
  assert.equal(validateModelForm({ label: 'X', model_name: 'gpt 4' }), 'modelNameInvalid');
  assert.equal(validateModelForm({ label: 'X', model_name: 'gpt-4.1' }), '');
});

test('editing without a new key never sends an empty api_key', () => {
  assert.deepEqual(providerPayload({ name: ' Mine ', kind: 'deepseek', base_url: ' https://api.deepseek.com ', api_key: '' }), { name: 'Mine', kind: 'deepseek', base_url: 'https://api.deepseek.com' });
  assert.equal(providerPayload({ name: 'a', kind: 'glm', base_url: 'https://x', api_key: ' sk-abcdefgh ' }).api_key, 'sk-abcdefgh');
});

test('model settings copy interpolates and falls back to Chinese', () => {
  assert.equal(modelSettingsText('en', 'probeOk', { count: 3 }), 'Connected, 3 models available.');
  assert.equal(modelSettingsText('fr', 'models'), '模型');
});
