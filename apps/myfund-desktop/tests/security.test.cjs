const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { apiTarget, assetPath, localUrl, externalUrl, trustedSender, redactAuth, CSP } = require('../electron/security.cjs');
test('only local app origin can call the API proxy', () => {
  assert.equal(apiTarget('app://myfund/api/user/me').href, 'https://myfund.work/api/user/me');
  for (const url of ['https://evil.com/api/user/me', 'app://evil/api/x', 'app://u@myfund/api/x', 'app://myfund:90/api/x', 'app://myfund/api/%2e%2e/x', 'app://myfund/api/%5c/evil', 'app://myfund/api/%00']) assert.throws(() => apiTarget(url));
});
test('asset paths cannot escape the bundle', () => {
  // A drive-relative root like "/bundle" is rewritten by path.win32.resolve, so the
  // containment check must use a real absolute root on every platform.
  const root = path.resolve('bundle');
  assert.equal(assetPath('app://myfund/assets/index.js', root), path.join(root, 'assets', 'index.js'));
  assert.throws(() => assetPath('app://myfund/%2e%2e%2fsecret', root));
  assert.throws(() => assetPath('app://myfund/%5csecret', root));
});
test('double encoding and URL delimiters cannot change the permitted API path', () => {
  for (const path of ['auth%252flogin', 'auth/login%3fother', 'auth/login%23other', '%252e%252e/x']) {
    assert.throws(() => apiTarget(`app://myfund/api/${path}`));
  }
});
test('external navigation is an HTTPS allowlist', () => {
  assert.equal(externalUrl('https://myfund.work/help'), true);
  for (const url of ['file:///x', 'javascript:alert(1)', 'http://myfund.work', 'https://myfund.work.evil.com', 'https://u:p@myfund.work', 'https://myfund.work:444']) assert.equal(externalUrl(url), false);
  assert.equal(localUrl('app://myfund/chat/1'), true);
});
test('only the local top-level frame gets privileged IPC', () => {
  const frame = { url: 'app://myfund/' }, contents = { mainFrame: frame }, window = { webContents: contents };
  assert.equal(trustedSender({ sender: contents, senderFrame: frame }, window), true);
  assert.equal(trustedSender({ sender: contents, senderFrame: { url: 'app://myfund/' } }, window), false);
  frame.url = 'https://myfund.work';
  assert.equal(trustedSender({ sender: contents, senderFrame: frame }, window), false);
});
test('authentication token never goes to renderer; no refresh token survives', () => {
  const result = redactAuth({ token: 'secret', access_token: 'secret', jwt: 'secret', refresh_token: 'refresh', username: 'user' });
  assert.equal(result.token, 'secret');
  assert.deepEqual(result.payload, { token: 'desktop-session', access_token: 'desktop-session', jwt: 'desktop-session', username: 'user' });
  assert.ok(!CSP.includes("script-src 'self' 'unsafe-inline'"));
});
