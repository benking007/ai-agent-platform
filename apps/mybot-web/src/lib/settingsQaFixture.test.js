// All account QA writes below are synthetic and development-only.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import test from 'node:test';

const demo = readFileSync(new URL('./demoSession.js', import.meta.url), 'utf8');
function install(search, { dev = true } = {}) {
  const realRequests = [], tokens = [];
  const window = { location: { search, origin: 'http://127.0.0.1:5196' }, fetch: async (...args) => { realRequests.push(args); return new Response('{}'); } };
  const source = demo.replace(/^import .*;\n/gm, '').replaceAll('import.meta.env.DEV', String(dev)).replace('export function installDemoSession', 'function installDemoSession');
  runInNewContext(`${source}\ninstallDemoSession();`, { window, setToken: (value) => tokens.push(value), URLSearchParams, URL, Response, FormData, DOMException, AbortController, setTimeout, clearTimeout });
  return { window, tokens, realRequests };
}

test('settings fixture requires development mode plus both demo and explicit QA flag', async () => {
  for (const [search, dev] of [['?demo&settings-qa', false], ['?settings-qa', true], ['?demo', true]]) {
    const { window, realRequests } = install(search, { dev });
    await window.fetch('/api/user/me');
    assert.equal(realRequests.length, 1);
    assert.equal(window.__mybotSettingsQa, undefined);
  }
});

test('explicit settings QA profile and timezone writes stay in synthetic memory', async () => {
  const { window, realRequests } = install('?demo&settings-qa&settings-google-only');
  const before = await (await window.fetch('/api/user/me')).json();
  assert.equal(before.has_password, false);
  const changed = await (await window.fetch('/api/user/me', { method: 'PATCH', body: JSON.stringify({ preferences: { timezone: 'Asia/Tokyo' } }) })).json();
  assert.equal(changed.email, before.email); assert.equal(changed.display_name, before.display_name); assert.equal(changed.preferences.timezone, 'Asia/Tokyo'); assert.equal(changed.has_password, false);
  await window.fetch('/api/user/email/request', { method: 'POST', body: JSON.stringify({ email: 'synthetic@example.invalid' }) });
  assert.equal(realRequests.length, 0);
  assert.equal(JSON.stringify(window.__mybotSettingsQa.requests).includes('synthetic@example.invalid'), false);
});

test('synthetic billing pagination and filters match the existing account API', async () => {
  const { window, realRequests } = install('?demo&layout-qa');
  const first = await (await window.fetch('/api/user/points/transactions?page=1&page_size=10&type=consume')).json();
  const second = await (await window.fetch('/api/user/points/transactions?page=2&page_size=10&type=consume')).json();
  assert.equal(first.items.length, 10); assert.equal(second.items.length, 9); assert.equal(first.total, 19); assert.equal(second.items.every((row) => row.type === 'consume'), true);
  const summary = await (await window.fetch('/api/user/points')).json(); assert.equal(summary.balance, 18542);
  assert.equal(realRequests.length, 0);
});

test('synthetic delayed and failed requests are abortable without external calls', async () => {
  const failed = install('?demo&settings-qa&settings-error=load');
  assert.equal((await failed.window.fetch('/api/user/me')).status, 503);
  const { window, realRequests } = install('?demo&settings-qa&settings-delay=1000');
  const controller = new AbortController(); const pending = window.fetch('/api/user/me', { signal: controller.signal }); controller.abort();
  await assert.rejects(pending, { name: 'AbortError' }); assert.equal(realRequests.length, 0);
});
