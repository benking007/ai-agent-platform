// Runs the real main-process controller against the real local FastAPI HTTP
// fixture. Only Google and OS browser launch are substituted. Never packaged.
const assert = require('node:assert/strict');
const { createGoogleLogin } = require('../../electron/google-login.cjs');
const base = new URL(process.argv[2] || 'http://127.0.0.1:5183');
if (base.protocol !== 'http:' || base.hostname !== '127.0.0.1') throw new Error('Local fixture only');
const store = { token: null, async save(token) { this.token = token; }, async clear() { this.token = null; } };
let opened = 0, focused = 0;
const fetchLocal = (url, options) => fetch(new URL(new URL(url).pathname, base), options);
const controller = createGoogleLogin({ vault: store, focus: () => { focused++; }, pollMs: 5, fetchImpl: fetchLocal,
  shell: { async openExternal(url) {
    opened++;
    const authorize = await fetch(new URL(new URL(url).pathname + new URL(url).search, base), { redirect: 'manual' });
    assert.equal(authorize.status, 307);
    const state = new URL(authorize.headers.get('location')).searchParams.get('state');
    const callback = await fetch(new URL(`/api/auth/oauth/google/callback?${new URLSearchParams({ state, code: 'fixture-only' })}`, base), { redirect: 'manual' });
    assert.equal(callback.status, 303);
    assert.equal(callback.headers.get('location'), 'https://myfund.work/oauth/google/desktop/complete?result=complete');
  } },
});
controller.login().then(result => {
  assert.equal(opened, 1); assert.equal(focused, 1);
  assert.equal(result.token, 'desktop-session'); assert.equal(result.username, 'desktop-smoke');
  assert.ok(store.token && store.token !== result.token);
  assert.equal(JSON.stringify(result).includes(store.token), false);
  console.log('PASS: real desktop controller → local HTTP API → fake Google callback → one-time proof-bound session → vault, sanitized renderer result');
}).catch(error => { console.error(error.message); process.exitCode = 1; });
