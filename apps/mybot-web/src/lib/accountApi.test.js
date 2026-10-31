import assert from 'node:assert/strict';
import test, { afterEach, beforeEach } from 'node:test';
import { setToken } from '../api.js';
import { accountApi, readAccountProfile } from './accountApi.js';

let previous;
beforeEach(() => {
  previous = { fetch: globalThis.fetch, localStorage: globalThis.localStorage };
  const store = new Map(); globalThis.localStorage = { getItem: (key) => store.get(key) || null, setItem: (key, value) => store.set(key, String(value)), removeItem: (key) => store.delete(key) };
  setToken('synthetic-account-a');
});
afterEach(() => { globalThis.fetch = previous.fetch; globalThis.localStorage = previous.localStorage; });
function json(data, status = 200) { return new Response(JSON.stringify(data), { status, headers: { 'content-type': 'application/json' } }); }

test('account API uses the active MyBot bearer token and profile snapshot cannot cross accounts', async () => {
  globalThis.fetch = async (path, options) => { assert.equal(path, '/api/user/me'); assert.equal(options.headers.Authorization, 'Bearer synthetic-account-a'); return json({ id: 1, username: 'owner', email: 'owner@example.invalid' }); };
  const profile = await accountApi.profile(); assert.equal(profile.id, 1); assert.equal(readAccountProfile().id, 1);
  setToken('synthetic-account-b'); assert.equal(readAccountProfile(), null);
});

test('late previous-account response does not replace current profile snapshot', async () => {
  let release;
  globalThis.fetch = () => new Promise((resolve) => { release = resolve; });
  const pending = accountApi.profile();
  setToken('synthetic-account-b');
  release(json({ id: 1, username: 'old' })); await assert.rejects(pending, { name: 'AbortError' });
  assert.equal(readAccountProfile(), null);
});

test('profile writes and password requests preserve exact existing endpoint contracts', async () => {
  const requests = [];
  globalThis.fetch = async (path, options) => { requests.push({ path, method: options.method, body: options.body ? JSON.parse(options.body) : null }); return json(path.endsWith('/me') ? { id: 1, username: 'owner', has_password: false } : { ok: true }); };
  await accountApi.patch({ display_name: 'Alice' });
  await accountApi.password({ new_password: 'Synthetic123' });
  await accountApi.emailRequest({ email: 'new@example.invalid', captcha_id: 'id', captcha_text: 'text' });
  await accountApi.emailVerify({ email: 'new@example.invalid', code: '12345678' });
  assert.deepEqual(requests.map(({ path, method }) => [path, method]), [['/api/user/me', 'PATCH'], ['/api/user/password', 'PUT'], ['/api/user/email/request', 'POST'], ['/api/user/email/verify', 'POST']]);
  assert.deepEqual(requests[1].body, { new_password: 'Synthetic123' });
  assert.equal(readAccountProfile().has_password, false);
});

test('points requests forward only filter fields and abort on caller cancellation', async () => {
  let captured;
  globalThis.fetch = async (path, options) => { captured = { path, options }; return json({ items: [], total: 0 }); };
  await accountApi.transactions({ page: 2, page_size: 10, type: 'consume', user_id: 999 });
  assert.equal(captured.path, '/api/user/points/transactions?type=consume&page=2&page_size=10');
  const controller = new AbortController();
  globalThis.fetch = (path, options) => new Promise((resolve, reject) => { options.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError'))); });
  const pending = accountApi.points({ signal: controller.signal }); controller.abort();
  await assert.rejects(pending, { name: 'AbortError' });
});

test('avatar upload uses multipart then refreshes signed profile instead of bearer URL', async () => {
  const requests = [];
  globalThis.fetch = async (path, options) => { requests.push({ path, options }); return json(path.endsWith('/avatar') ? { ok: true, avatar_url: '/api/user/avatar' } : { id: 1, username: 'owner', avatar_type: 'image', avatar_url: '/api/user/avatar', avatar_file_qs: 'uid=1&exp=9&sig=s&p=avatar' }); };
  const profile = await accountApi.uploadAvatar(new File(['synthetic'], 'avatar.png', { type: 'image/png' }));
  assert.equal(requests[0].path, '/api/user/avatar'); assert.equal(requests[0].options.body instanceof FormData, true);
  assert.equal(requests[0].options.headers['Content-Type'], undefined); assert.equal(requests[1].path, '/api/user/me');
  assert.match(profile.avatar_file_qs, /p=avatar/);
});
