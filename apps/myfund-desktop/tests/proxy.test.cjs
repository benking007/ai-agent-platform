const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createApiProxy } = require('../electron/api-proxy.cjs');
const vault = () => ({ token: 'main-only', async save(token) { this.token = token; }, async clear() { this.token = null; } });
test('renderer authorization cannot override vault; proxy refuses redirects', async () => {
  const proxy = createApiProxy(vault(), async (url, opts) => {
    assert.equal(url.origin, 'https://myfund.work');
    assert.equal(opts.headers.get('authorization'), 'Bearer main-only');
    assert.equal(opts.headers.get('cookie'), null);
    assert.equal(opts.redirect, 'error');
    return new Response('{"ok":true}', { headers: { 'content-type': 'application/json', 'set-cookie': 'secret' } });
  });
  const response = await proxy(new Request('app://myfund/api/user/me', { headers: { authorization: 'Bearer forged', cookie: 'evil' } }));
  assert.equal(response.headers.get('set-cookie'), null);
  assert.deepEqual(await response.json(), { ok: true });
});
test('login seals credentials and only returns marker', async () => {
  const store = vault();
  const proxy = createApiProxy(store, async (_url, opts) => {
    assert.equal(opts.headers.get('authorization'), null);
    return Response.json({ token: 'new-secret', username: 'test' });
  });
  const result = await proxy(new Request('app://myfund/api/auth/login', { method: 'POST', body: '{}' }));
  assert.equal(store.token, 'new-secret');
  assert.equal((await result.json()).token, 'desktop-session');
});
test('protected 401 clears session, public login failure does not', async () => {
  const store = vault(), proxy = createApiProxy(store, async () => Response.json({ detail: 'expired' }, { status: 401 }));
  await proxy(new Request('app://myfund/api/auth/login'));
  assert.equal(store.token, 'main-only');
  await proxy(new Request('app://myfund/api/user/me'));
  assert.equal(store.token, null);
});
test('SSE remains a stream and cancellation reaches upstream', async () => {
  let cancelled = false, signal;
  const proxy = createApiProxy(vault(), async (_url, opts) => {
    signal = opts.signal;
    return new Response(new ReadableStream({ start(controller) { controller.enqueue(new TextEncoder().encode('data: hello\n\n')); }, cancel() { cancelled = true; } }), { headers: { 'content-type': 'text/event-stream' } });
  });
  const response = await proxy(new Request('app://myfund/api/chat/stream'));
  const reader = response.body.getReader();
  assert.equal(new TextDecoder().decode((await reader.read()).value), 'data: hello\n\n');
  await reader.cancel();
  assert.equal(cancelled, true); assert.equal(signal.aborted, true);
});
test('transport error is safe and retryable', async () => {
  const response = await createApiProxy(vault(), async () => { throw new Error('secret detail'); })(new Request('app://myfund/api/user/me'));
  assert.equal(response.status, 502); assert.ok(!(await response.text()).includes('secret detail'));
});
test('renderer cannot obtain desktop OAuth JWTs through the API proxy', async () => {
  const proxy = createApiProxy(vault(), () => { throw new Error('must not call upstream'); });
  for (const endpoint of ['start', 'poll', 'cancel']) {
    const result = await proxy(new Request(`app://myfund/api/auth/oauth/google/desktop/${endpoint}`, { method: 'POST', body: '{}' }));
    assert.equal(result.status, 403);
  }
  for (const path of ['oauth/google/desktop%2fpoll', '%6fauth/google/desktop/poll', 'oauth%2Fgoogle%2Fdesktop%2Fpoll']) {
    const result = await proxy(new Request(`app://myfund/api/auth/${path}`, { method: 'POST', body: '{}' }));
    assert.equal(result.status, 403);
  }
});
test('encoded ordinary auth routes still redact credentials and save only to vault', async () => {
  const store = vault();
  const proxy = createApiProxy(store, async url => {
    assert.equal(url.pathname, '/api/auth/login'); return Response.json({ token: 'test-only-secret' });
  });
  for (const path of ['auth/%6cogin', 'auth%2flogin', '%61uth/login']) {
    const result = await proxy(new Request(`app://myfund/api/${path}`, { method: 'POST', body: '{}' }));
    assert.equal((await result.json()).token, 'desktop-session');
    assert.equal(store.token, 'test-only-secret');
  }
});
test('other successful sign-ins cancel pending Google before sealing their own session', async () => {
  const store = vault(), order = [];
  store.save = async token => { order.push('save'); store.token = token; };
  const proxy = createApiProxy(store, async () => Response.json({ token: 'password-session' }), {
    beforeAuthSave: async () => { order.push('cancel-google'); store.token = null; },
  });
  const response = await proxy(new Request('app://myfund/api/auth/login', { method: 'POST', body: '{}' }));
  assert.deepEqual(order, ['cancel-google', 'save']);
  assert.equal(store.token, 'password-session');
  assert.equal((await response.json()).token, 'desktop-session');
});
