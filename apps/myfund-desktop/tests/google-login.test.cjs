const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { createGoogleLogin, authorizeUrl } = require('../electron/google-login.cjs');
const id = 'a'.repeat(43), url = 'https://myfund.work/api/auth/oauth/google?desktop_flow=' + id;
function fixture({ poll, start, open, vault, timeoutMs, delay } = {}) {
  const calls = [], external = []; let focus = 0;
  vault ||= { token: null, async save(token) { this.token = token; }, async clear() { this.token = null; } };
  const auth = createGoogleLogin({ vault, focus: () => focus++, timeoutMs, pollMs: 1, delay,
    shell: { openExternal: async target => { external.push(target); await open?.(); } },
    fetchImpl: async (target, options) => {
      const body = JSON.parse(options.body); calls.push({ target, options, body });
      if (target.endsWith('/start')) return start ? start() : Response.json({ flow_id: id, authorize_url: url });
      if (target.endsWith('/cancel')) return Response.json({ cancelled: true });
      return poll ? poll(options) : Response.json({ status: 'complete', session: { token: 'test-secret', username: 'qa', id: 1 } });
    } });
  return { auth, vault, calls, external, focused: () => focus };
}
test('browser URL is fixed to MyFund start, with only the current flow id', () => {
  assert.equal(authorizeUrl(url, id), url);
  for (const bad of ['https://evil.test/api/auth/oauth/google?desktop_flow='+id, url+'&return=https://evil.test', url+'#x', 'https://u:p@myfund.work/api/auth/oauth/google?desktop_flow='+id, 'http://myfund.work/api/auth/oauth/google?desktop_flow='+id, 'https://myfund.work/api/auth/login?desktop_flow='+id]) assert.throws(() => authorizeUrl(bad, id));
  assert.throws(() => authorizeUrl(url, 'b'.repeat(43)));
});
test('only system browser opens; verifier stays in POST body; JWT saved only in vault', async () => {
  const f = fixture(); const result = await f.auth.login();
  assert.equal(f.vault.token, 'test-secret'); assert.equal(result.token, 'desktop-session'); assert.equal(f.focused(), 1);
  assert.deepEqual(f.external, [url]);
  const verifier = f.calls[1].body.code_verifier;
  assert.equal(f.calls[0].body.code_challenge, createHash('sha256').update(verifier).digest('base64url'));
  for (const c of f.calls) {
    assert.equal(c.options.redirect, 'error'); assert.equal(c.options.credentials, 'omit');
    assert.equal(c.options.headers.Authorization, undefined); assert.ok(!c.target.includes(verifier));
  }
});
test('repeated clicks coalesce one flow, pending polls do not create a session', async () => {
  let resolve; const f = fixture({ poll: () => new Promise(done => { resolve = done; }) });
  const a = f.auth.login(), b = f.auth.login(); assert.equal(a, b);
  await new Promise(done => setImmediate(done)); assert.equal(f.external.length, 1); assert.equal(f.vault.token, null);
  resolve(Response.json({ status: 'complete', session: { token: 'secret', username: 'qa' } })); await a;
  await assert.rejects(f.auth.login(), /先退出登录/);
});
test('cancel aborts polling, cannot persist a late result, and allows a fresh attempt', async () => {
  const f = fixture({ poll: options => new Promise((resolve, reject) => options.signal.addEventListener('abort', () => reject(options.signal.reason), { once: true })) });
  const result = f.auth.login(); const rejected = assert.rejects(result, /取消/);
  await new Promise(done => setImmediate(done)); await f.auth.cancel(); await rejected;
  assert.equal(f.vault.token, null); await assert.rejects(f.auth.reopen());
});
test('cancel during storage commit clears the cancelled session', async () => {
  let commit; const vault = { token: null, save: token => new Promise(resolve => { commit = () => { vault.token = token; resolve(); }; }), async clear() { this.token = null; } };
  const f = fixture({ vault }); const result = f.auth.login(); const rejected = assert.rejects(result, /取消/);
  await new Promise(done => setImmediate(done)); const cancel = f.auth.cancel(); commit(); await cancel; await rejected;
  assert.equal(vault.token, null);
});
test('timeout and rejected consent leave the app signed out', async () => {
  const f = fixture({ timeoutMs: 5, poll: () => Response.json({ status: 'pending' }) });
  await assert.rejects(f.auth.login(), /超时/); assert.equal(f.vault.token, null);
  const denied = fixture({ poll: () => Response.json({ status: 'error', error: 'cancelled' }) });
  await assert.rejects(denied.auth.login(), /取消/); assert.equal(denied.vault.token, null);
});
test('server not deployed, bad URL, bad response and unavailable secure storage are actionable failures', async () => {
  for (const opts of [
    { start: () => new Response('', { status: 404 }) },
    { start: () => Response.json({ flow_id: id, authorize_url: 'https://evil.test/' }) },
    { poll: () => Response.json({ status: 'complete', session: { username: 'qa' } }) },
    { poll: () => Response.json({ status: 'unexpected' }) },
    { poll: () => new Response('<html>invalid response</html>', { headers: { 'content-type': 'text/html' } }) },
    { vault: { token: null, save: async () => { throw new Error('系统安全存储不可用'); } } },
    { open: () => { throw new Error('浏览器无法打开'); } },
  ]) await assert.rejects(fixture(opts).auth.login());
  const unavailable = fixture({ vault: { token: null, available: () => false } });
  await assert.rejects(unavailable.auth.login(), /安全存储/);
  assert.equal(unavailable.calls.length, 0); assert.equal(unavailable.external.length, 0);
});
test('transient poll failures retry; reopening the browser uses only the validated original URL', async () => {
  let polls = 0, complete;
  const f = fixture({ poll: () => ++polls === 1 ? new Response('', { status: 503 }) : new Promise(done => { complete = done; }) });
  const result = f.auth.login();
  while (!complete) await new Promise(done => setTimeout(done, 1));
  await f.auth.reopen(); assert.deepEqual(f.external, [url, url]);
  complete(Response.json({ status: 'complete', session: { token: 'test', username: 'qa' } })); await result;
});
