import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { transformSync } from 'esbuild';
import * as React from 'react';
import { translate } from './i18n.js';

const require = createRequire(import.meta.url);
function mount(props, language = 'zh', strict = false) {
  const slots = [], effects = []; let cursor = 0;
  const hooks = { ...React,
    useState(initial) { const i = cursor++; if (!(i in slots)) slots[i] = initial;
      return [slots[i], value => { slots[i] = value; }]; },
    useRef(initial) { const i = cursor++; return slots[i] ||= { current: initial }; },
    useEffect(fn) { const i = cursor++; if (!(i in slots)) {
      slots[i] = true; effects.push(() => { if (strict) fn()?.(); slots[i] = fn(); });
    } },
  };
  const module = { exports: {} };
  const source = readFileSync(new URL('../components/DesktopGoogleLogin.jsx', import.meta.url), 'utf8');
  runInNewContext(transformSync(source, { loader: 'jsx', format: 'cjs', jsx: 'automatic' }).code, {
    module, exports: module.exports, window: {},
    require: id => id === 'react' ? hooks : id === '../lib/i18n.js'
      ? { useTranslation: () => ({ language, t: (key, values) => translate(key, values, language) }) } : require(id),
  });
  return { render() { cursor = 0; const tree = module.exports.default(props); effects.splice(0).forEach(fn => fn()); return tree; },
    unmount() { slots.forEach(value => { if (typeof value === 'function') value(); }); } };
}
function nodes(node) { return Array.isArray(node) ? node.flatMap(nodes) : React.isValidElement(node) ? [node, ...nodes(node.props.children)] : []; }
function text(node) { return Array.isArray(node) ? node.map(text).join(' ') : React.isValidElement(node) ? text(node.props.children) : node == null || typeof node === 'boolean' ? '' : String(node); }
function find(tree, predicate) { const node = nodes(tree).find(predicate); assert.ok(node); return node; }
const googleButton = tree => find(tree, node => node.props.className === 'btn-google');
const button = (tree, label) => find(tree, node => node.type === 'button' && text(node).trim() === label);
function fixture() {
  let resolve, reject; const calls = [], busy = [], successes = [];
  const result = new Promise((yes, no) => { resolve = yes; reject = no; });
  const props = { onSuccess: value => successes.push(value), onBusy: value => busy.push(value), desktopAuth: {
    loginGoogle: () => { calls.push('login'); return result; },
    reopenGoogleLogin: async () => { calls.push('reopen'); },
    cancelGoogleLogin: async () => { calls.push('cancel'); reject(new Error('Google 登录已取消')); },
  } };
  return { props, calls, busy, successes, resolve, reject };
}
test('Google label is translated and the pending state prevents duplicate clicks', async () => {
  for (const strict of [false, true]) {
    const f = fixture(), ui = mount(f.props, 'zh', strict);
    assert.match(text(ui.render()), /使用 Google 账户登录/);
    const pending = googleButton(ui.render()).props.onClick();
    const tree = ui.render(); assert.equal(googleButton(tree).props.disabled, true);
    assert.match(text(find(tree, node => node.props.role === 'status')), /系统浏览器/);
    await googleButton(tree).props.onClick(); assert.deepEqual(f.calls, ['login']);
    await button(tree, '重新打开浏览器').props.onClick();
    f.resolve({ token: 'desktop-session', username: 'sample' }); await pending;
    assert.deepEqual(f.busy, [true, false]); assert.equal(f.successes[0].token, 'desktop-session');
    assert.equal(googleButton(ui.render()).props.disabled, false);
  }
});
test('cancel, failure and retry restore the form without a successful login', async () => {
  const f = fixture(), ui = mount(f.props); ui.render();
  const pending = googleButton(ui.render()).props.onClick();
  await button(ui.render(), '取消登录').props.onClick(); await pending;
  assert.match(text(find(ui.render(), node => node.props.role === 'alert')), /已取消/);
  assert.equal(f.successes.length, 0); assert.deepEqual(f.busy, [true, false]);
  f.props.desktopAuth.loginGoogle = async () => { throw new Error('服务端尚未提供桌面 Google 登录'); };
  await googleButton(ui.render()).props.onClick();
  assert.match(text(ui.render()), /服务端尚未提供/); assert.equal(googleButton(ui.render()).props.disabled, false);
});
test('unmount cancels pending authorization and never applies its late result', async () => {
  const f = fixture(), ui = mount(f.props); ui.render();
  const pending = googleButton(ui.render()).props.onClick(); ui.unmount(); await pending;
  assert.deepEqual(f.calls, ['login', 'cancel']); assert.equal(f.successes.length, 0);
});
test('English, disabled form and browser-only development modes remain safe', async () => {
  const f = fixture(); f.props.disabled = true;
  const ui = mount(f.props, 'en'); assert.match(text(ui.render()), /Continue with Google/);
  await googleButton(ui.render()).props.onClick(); assert.equal(f.calls.length, 0);
  assert.equal(mount({ onSuccess() {} }).render(), null);
});
