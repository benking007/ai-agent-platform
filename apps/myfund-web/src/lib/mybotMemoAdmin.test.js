import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const page = readFileSync(new URL('../pages/MemoAdmin.jsx', import.meta.url), 'utf8');
const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');
const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');

test('mybot memo admin is in the admin section before settings', () => {
  assert.match(app, /path="\/admin\/mybot-memo"/);
  assert.match(sidebar, /to: '\/admin\/mybot-memo', labelKey: 'nav\.mybotMemo'/);
  const adminPaths = [...sidebar.matchAll(
    /\{ to: '([^']+)'[^\n]+section: 'admin' \}/g,
  )].map((match) => match[1]);
  assert.equal(adminPaths.at(-1), '/admin/settings');
  assert.ok(adminPaths.indexOf('/admin/mybot-memo') < adminPaths.indexOf('/admin/settings'));
  assert.ok(adminPaths.indexOf('/admin/mybot-memo') > adminPaths.indexOf('/admin/route'));
});

test('memo admin saves global and per-bot limits', () => {
  assert.match(page, /mybotMemoAdminApi\.get/);
  assert.match(page, /mybotMemoAdminApi\.save/);
  assert.match(page, /mybotMemoAdminApi\.removeBot/);
  assert.match(page, /scope: 'global'/);
  assert.match(page, /scope: 'bot'/);
  assert.match(page, /inject_limit/);
  assert.match(page, /char_cap/);
  assert.match(client, /\/admin\/mybot-memo-config/);
});
