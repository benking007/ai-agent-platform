import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const demo = readFileSync(new URL('./demoSession.js', import.meta.url), 'utf8');

test('demo session is development-only', () => {
  assert.match(demo, /import\.meta\.env\.DEV/);
  assert.match(demo, /params\.has\('demo'\)/);
  assert.match(demo, /贵州茅台深度分析/);
  assert.match(demo, /## 结论/);
  assert.match(demo, /exp_demo/);
  assert.match(demo, /deliveries/);
  assert.match(demo, /kind: 'readout'/);
  assert.ok(demo.includes('runs(?:\\?|$)'));
  assert.match(demo, /https:\/\/myfund\.work\/favicon\.svg/);
});

test('login preview mocks captcha and email delivery and cannot authenticate', async () => {
  const requests = [];
  const tokens = [];
  const window = {
    location: { search: '?demo=login' },
    fetch: async (...args) => { requests.push(args); throw new Error('Unexpected real request'); },
  };
  const source = demo.replace(/^import .*;\n/gm, '').replaceAll('import.meta.env.DEV', 'true').replace('export function installDemoSession', 'function installDemoSession');
  runInNewContext(`${source}\ninstallDemoSession();`, { window, setToken: (value) => tokens.push(value), URLSearchParams, Response });
  assert.deepEqual(tokens, ['']);
  const captcha = await (await window.fetch('/api/auth/captcha')).json();
  assert.equal(captcha.captcha_id, 'demo-only');
  assert.ok(captcha.captcha_image.startsWith('data:image/svg+xml,'));
  assert.equal((await window.fetch('/api/auth/login/code', { method: 'POST' })).status, 200);
  const pending = await (await window.fetch('/api/auth/register', { method: 'POST', body: JSON.stringify({ email: ' New@Example.com ' }) })).json();
  assert.equal(pending.sent, true);
  assert.equal(pending.email, 'new@example.com');
  assert.equal(pending.register_token, 'demo-registration-only');
  assert.equal(pending.token, undefined);
  for (const path of ['/api/auth/login', '/api/auth/login/code/verify', '/api/auth/register/verify']) {
    assert.equal((await window.fetch(path, { method: 'POST' })).status, 400);
  }
  assert.deepEqual(tokens, ['']);
  assert.equal(requests.length, 0);
});
