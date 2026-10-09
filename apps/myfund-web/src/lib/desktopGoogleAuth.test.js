import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { transformSync } from 'esbuild';
import * as React from 'react';

const require = createRequire(import.meta.url);
function mount(page, { language = 'zh', query = '', response = {} } = {}) {
  let cursor = 0; const slots = [], calls = [], nav = [];
  const hooks = { ...React, useState(initial) { const i = cursor++; if (!(i in slots)) slots[i] = initial;
    return [slots[i], value => { slots[i] = value; }]; } };
  const module = { exports: {} };
  const code = transformSync(readFileSync(new URL(`../pages/${page}.jsx`, import.meta.url), 'utf8'), { loader: 'jsx', format: 'cjs', jsx: 'automatic' }).code;
  const imports = {
    react: hooks,
    'react-router-dom': { useNavigate: () => (url, options) => nav.push({ url, options }), useSearchParams: () => [new URLSearchParams(query)] },
    '../lib/i18n.js': { useTranslation: () => ({ language, t: key => key }) },
    '../components/AuthCard.jsx': { __esModule: true, default: 'auth-card' },
    '../api/client.js': { authApi: { googleBind: async body => { calls.push(body); return response; } },
      persistAuthSession: data => { calls.push('persist-browser-session'); return data.token; } },
  };
  runInNewContext(code, { module, exports: module.exports, URLSearchParams,
    require: id => imports[id] || require(id) });
  return { calls, nav, render() { cursor = 0; return module.exports.default(); } };
}
function nodes(node) { return Array.isArray(node) ? node.flatMap(nodes) : React.isValidElement(node) ? [node, ...nodes(node.props.children)] : []; }
const find = (root, predicate) => { const node = nodes(root).find(predicate); assert.ok(node); return node; };
test('desktop completion is informative only and never creates a browser session', () => {
  for (const language of ['zh', 'en']) {
    for (const result of ['complete', 'cancelled', 'error', 'untrusted']) {
      const ui = mount('DesktopGoogleComplete', { language, query: `result=${result}` }), tree = ui.render();
      assert.ok(tree.props.title);
      assert.equal(find(tree, node => node.props.role === 'status').type, 'p');
      assert.equal(nodes(tree).filter(node => node.type === 'form').length, 0);
      assert.equal(ui.calls.length, 0); assert.equal(ui.nav.length, 0);
    }
  }
});
test('desktop Google password binding returns to app without persisting credentials in browser', async () => {
  const ui = mount('GoogleBind', { query: 'email=test%40example.invalid&token=bind-test-only', response: { desktop_complete: true } });
  find(ui.render(), node => node.type === 'input').props.onChange({ target: { value: 'test-password' } });
  await find(ui.render(), node => node.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(ui.calls.length, 1); assert.equal(ui.calls[0].bind_token, 'bind-test-only');
  assert.equal(ui.nav[0].url, '/oauth/google/desktop/complete?result=complete');
});
test('ordinary Web Google password binding still persists its session and navigates home', async () => {
  const ui = mount('GoogleBind', { query: 'token=bind-test-only', response: { token: 'test-token', username: 'test' } });
  find(ui.render(), node => node.type === 'input').props.onChange({ target: { value: 'test-password' } });
  await find(ui.render(), node => node.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(ui.calls[1], 'persist-browser-session'); assert.equal(ui.nav[0].url, '/');
});
