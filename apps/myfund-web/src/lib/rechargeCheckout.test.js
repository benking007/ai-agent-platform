import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import { transformSync } from 'esbuild';
import * as React from 'react';
import { renderToString } from 'react-dom/server';

import { dictionaries, translate } from './i18n.js';
import * as rechargeCheckout from './rechargeCheckout.js';
import {
  PAYMENT_CHECKOUT_BASE,
  PAYMENT_GID,
  RECHARGE_IFRAME_READY_MS,
  RECHARGE_IFRAME_REFERRER_POLICY,
  POINTS_PER_YUAN,
  RECHARGE_TIERS,
  buildRechargeCheckoutUrl,
  openRechargeCheckout,
  yuanToPoints,
} from './rechargeCheckout.js';

const require = createRequire(import.meta.url);
const accountSource = readFileSync(new URL('../pages/Account.jsx', import.meta.url), 'utf8');
const modalSource = readFileSync(new URL('../components/RechargeCheckoutModal.jsx', import.meta.url), 'utf8');
const accountCss = readFileSync(new URL('../styles/account.css', import.meta.url), 'utf8');
const tokensCss = readFileSync(new URL('../styles/tokens.css', import.meta.url), 'utf8');
const t = (key, values) => translate(key, values, 'zh');

function extractAtMediaBlock(cssText, query) {
  const marker = `@media ${query}`;
  const idx = cssText.indexOf(marker);
  if (idx < 0) return '';
  const open = cssText.indexOf('{', idx);
  let depth = 0;
  for (let i = open; i < cssText.length; i += 1) {
    if (cssText[i] === '{') depth += 1;
    else if (cssText[i] === '}') {
      depth -= 1;
      if (depth === 0) return cssText.slice(open + 1, i);
    }
  }
  return '';
}

function mountRechargeModal({ strictEffects = false } = {}) {
  const states = [];
  let cursor = 0;
  const hooks = {
    ...React,
    useMemo: (fn) => fn(),
    useRef: (current) => {
      const index = cursor++;
      if (!(index in states)) states[index] = { current };
      return states[index];
    },
    useEffect: (fn, deps) => {
      if (strictEffects && deps.length === 0) { fn()?.(); fn(); }
    },
    useState: (initial) => {
      const index = cursor++;
      if (!(index in states)) states[index] = typeof initial === 'function' ? initial() : initial;
      return [states[index], (value) => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
    },
  };
  const { code } = transformSync(modalSource, { loader: 'jsx', format: 'cjs', jsx: 'automatic' });
  const module = { exports: {} };
  runInNewContext(code, {
    module,
    exports: module.exports,
    require: (id) => {
      if (id === 'react') return hooks;
      if (id === '../lib/rechargeCheckout.js') return rechargeCheckout;
      if (id.endsWith('.css')) return {};
      return require(id);
    },
  });
  const expand = (node) => {
    if (Array.isArray(node)) return node.map(expand);
    if (!React.isValidElement(node)) return node;
    if (typeof node.type === 'function') return expand(node.type(node.props));
    const children = node.props?.children;
    if (children == null) return node;
    const next = React.Children.toArray(children).map(expand);
    return React.cloneElement(node, undefined, ...next);
  };
  return {
    reset() {
      states.length = 0;
    },
    render(props) {
      cursor = 0;
      return expand(module.exports.default(props));
    },
  };
}

function elements(root) {
  if (!React.isValidElement(root)) return [];
  return [root, ...React.Children.toArray(root.props.children).flatMap(elements)];
}

test('desktop recharge opens isolated browser with amount/account only, never an iframe', async () => {
  for (const money of RECHARGE_TIERS) {
    const modal = mountRechargeModal(), calls = [];
    let closed = 0;
    const props = { username: 'qa-only', t, onClose: () => { closed++; }, desktopCheckout: async request => { calls.push(request); return { opened: true }; } };
    const tree = modal.render(props);
    await find(tree, node => node.type === 'button' && textOf(node).startsWith(`${money} 元`)).props.onClick();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].username, 'qa-only'); assert.equal(calls[0].money, money);
    assert.deepEqual(Object.keys(calls[0]).sort(), ['money', 'username']);
    assert.equal(closed, 1); assert.equal(find(modal.render(props), node => node.type === 'iframe'), undefined);
  }
});

test('pending desktop checkout disables tiers and suppresses repeated clicks', async () => {
  const modal = mountRechargeModal(); let resolveOpen, calls = 0, closed = 0;
  const props = { username: 'qa-only', t, onClose: () => { closed++; }, desktopCheckout: () => { calls++; return new Promise(resolve => { resolveOpen = resolve; }); } };
  const tree = modal.render(props), tier = find(tree, node => node.type === 'button' && textOf(node).startsWith('25 元'));
  const pending = tier.props.onClick(); await tier.props.onClick();
  const waiting = modal.render(props);
  assert.equal(calls, 1); assert.match(textOf(waiting), /正在打开内置充值浏览器/);
  assert.ok(elements(waiting).filter(node => String(node.props.className || '').includes('btn-secondary account-recharge-tier')).every(node => node.props.disabled));
  find(waiting, node => node.type === 'button' && node.props.className === 'modal-close').props.onClick();
  resolveOpen({ opened: true }); await pending; assert.equal(closed, 1);
});

test('desktop checkout rejection shows retry without insecure iframe fallback, including StrictMode effect replay', async () => {
  const modal = mountRechargeModal({ strictEffects: true }); let calls = 0, closed = 0;
  const props = { username: 'qa-only', t, onClose: () => { closed++; }, desktopCheckout: async () => { if (++calls === 1) throw new Error('blocked'); return { opened: true }; } };
  await find(modal.render(props), node => node.type === 'button' && textOf(node).startsWith('50 元')).props.onClick();
  const error = modal.render(props);
  assert.match(textOf(find(error, node => node.props.role === 'alert')), /请重试/);
  assert.equal(find(error, node => node.type === 'iframe'), undefined); assert.equal(closed, 0);
  await find(error, node => node.type === 'button' && textOf(node).startsWith('50 元')).props.onClick();
  assert.equal(calls, 2); assert.equal(closed, 1);
});

function find(root, predicate) {
  return elements(root).find(predicate);
}

function textOf(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (React.isValidElement(node)) return textOf(node.props?.children);
  return '';
}

function html(tree) {
  const sanitize = (node) => {
    if (Array.isArray(node)) return node.map(sanitize);
    if (!React.isValidElement(node)) return node;
    const type = typeof node.type === 'string' && node.type[0] === node.type[0].toUpperCase()
      ? 'div'
      : node.type;
    const { children, ...props } = node.props || {};
    return React.createElement(type, props, ...React.Children.toArray(children).map(sanitize));
  };
  const prev = console.error;
  console.error = () => {};
  try {
    return renderToString(sanitize(tree));
  } finally {
    console.error = prev;
  }
}

function withWindowOpenSpy(fn) {
  const opened = [];
  const previous = globalThis.window;
  globalThis.window = {
    ...(previous && typeof previous === 'object' ? previous : {}),
    open: (...args) => {
      opened.push(args);
      return null;
    },
    setTimeout: previous?.setTimeout?.bind(previous) || setTimeout,
    clearTimeout: previous?.clearTimeout?.bind(previous) || clearTimeout,
  };
  try {
    return fn(opened);
  } finally {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  }
}

test('充值弹窗渲染 25/50/100 三档', () => {
  assert.deepEqual(RECHARGE_TIERS, [25, 50, 100]);
  assert.match(accountSource, /RechargeCheckoutModal/);
  assert.match(modalSource, /RECHARGE_TIERS\.map\(\(money\) =>/);
  assert.match(modalSource, /account\.rechargeTier/);
  assert.equal(accountSource.includes('联系管理员'), false);
  assert.equal(accountSource.includes('请联系管理员'), false);
  for (const language of ['zh', 'en']) {
    const labels = RECHARGE_TIERS.map((amount) => translate('account.rechargeTier', { amount }, language));
    assert.equal(labels.length, 3);
    assert.match(labels[0], /25/);
    assert.match(labels[1], /50/);
    assert.match(labels[2], /100/);
  }
  assert.equal(dictionaries.zh['account.rechargeDescription'], '支付完成后点数自动到账');
  assert.equal(dictionaries.zh['account.rechargeIframeTitle'], '充值收银台');
  assert.equal(dictionaries.en['account.rechargeIframeTitle'], 'Payment checkout');
  assert.ok(dictionaries.zh['account.rechargeIframeFailed']);
  assert.ok(dictionaries.en['account.rechargeIframeFailed']);
  assert.ok(!String(dictionaries.zh['account.rechargeDescription']).includes('联系管理员'));
  assert.ok(!String(dictionaries.en['account.rechargeDescription']).toLowerCase().includes('administrator'));
  assert.equal(RECHARGE_IFRAME_READY_MS, 5000);
  assert.equal(RECHARGE_IFRAME_REFERRER_POLICY, 'no-referrer-when-downgrade');
});

test('充值三档分别渲染 5000/10000/20000 点且比例由 POINTS_PER_YUAN 计算', () => {
  assert.equal(POINTS_PER_YUAN, 200);
  assert.deepEqual(RECHARGE_TIERS.map(yuanToPoints), [5000, 10000, 20000]);
  assert.deepEqual(RECHARGE_TIERS.map((tier) => tier * POINTS_PER_YUAN), [5000, 10000, 20000]);
  assert.match(modalSource, /yuanToPoints\(/);
  assert.match(modalSource, /account\.rechargeTierPoints/);
  assert.equal(/\b5000\b/.test(modalSource), false);
  assert.equal(/\b10000\b/.test(modalSource), false);
  assert.equal(/\b20000\b/.test(modalSource), false);
  assert.equal(dictionaries.zh['account.rechargeTierPoints'], '{n} 点');
  assert.equal(dictionaries.en['account.rechargeTierPoints'], '{n} points');
  assert.match(accountCss, /\.account-recharge-tier-points\s*\{[^}]*color:\s*var\(--text-sub\)/);

  const modal = mountRechargeModal();
  const tree = modal.render({ username: 'benking', t, onClose() {} });
  const tiers = elements(tree).filter((element) => (
    element.type === 'button' && String(element.props.className || '').includes('account-recharge-tier')
  ));
  assert.equal(tiers.length, 3);
  const labels = tiers.map((element) => {
    const amount = textOf(find(element, (child) => (
      child.type === 'span' && String(child.props.className || '').includes('account-recharge-tier-amount')
    )));
    const points = textOf(find(element, (child) => (
      child.type === 'span' && String(child.props.className || '').includes('account-recharge-tier-points')
    )));
    return `${amount} / ${points}`;
  });
  RECHARGE_TIERS.forEach((tier, index) => {
    const points = tier * POINTS_PER_YUAN;
    assert.equal(labels[index], `${tier} 元 / ${points} 点`);
    assert.equal(translate('account.rechargeTier', { amount: tier }, 'zh'), `${tier} 元`);
    assert.equal(translate('account.rechargeTierPoints', { n: points }, 'zh'), `${points} 点`);
    assert.equal(translate('account.rechargeTierPoints', { n: points }, 'en'), `${points} points`);
  });
  assert.deepEqual(labels, ['25 元 / 5000 点', '50 元 / 10000 点', '100 元 / 20000 点']);
});

test('点击 50 元后弹窗出现 iframe[src*=money=50] 且 window.open 未被调用', () => {
  withWindowOpenSpy((opened) => {
    const modal = mountRechargeModal();
    const props = { username: 'benking', t, onClose() {} };
    let tree = modal.render(props);
    const tier50 = find(tree, (element) => (
      element.type === 'button'
      && String(element.props.className || '').includes('account-recharge-tier')
      && textOf(element).includes('50 元')
    ));
    assert.ok(tier50);
    tier50.props.onClick();
    assert.equal(opened.length, 0);
    tree = modal.render(props);
    const iframe = find(tree, (element) => element.type === 'iframe');
    assert.ok(iframe);
    assert.match(iframe.props.src, /money=50/);
    assert.match(iframe.props.src, /ex=benking/);
    assert.equal(iframe.props.referrerPolicy, 'no-referrer-when-downgrade');
    assert.equal(iframe.props.title, translate('account.rechargeIframeTitle', {}, 'zh'));
    assert.equal(iframe.props.sandbox, undefined);
    const markup = html(tree);
    assert.match(markup, /<iframe[^>]*src="[^"]*money=50/);
    assert.equal(opened.length, 0);
    assert.equal(accountSource.includes('window.open'), false);
    assert.equal(accountSource.includes('openRechargeCheckout'), false);
    assert.equal(modalSource.includes('window.open'), false);
    assert.equal(modalSource.includes('openRechargeCheckout'), false);
  });
});

test('收银台视图不再渲染跳转链接（弹窗内纯内嵌）', () => {
  const modal = mountRechargeModal();
  const props = { username: 'benking', t, onClose() {} };
  let tree = modal.render(props);
  find(tree, (element) => (
    element.type === 'button' && textOf(element).includes('50 元')
  )).props.onClick();
  tree = modal.render(props);
  assert.ok(find(tree, (element) => element.type === 'iframe'));
  assert.equal(find(tree, (element) => element.type === 'a'), undefined);
  const markup = html(tree);
  assert.equal(/<a[\s>]/.test(markup), false);
  assert.equal(markup.includes('target="_blank"'), false);
  assert.equal(modalSource.includes('account.rechargeOpenInNewWindow'), false);
  assert.equal(modalSource.includes('account-recharge-open-new'), false);
});

test('关闭弹窗复位回到三档列表', () => {
  const modal = mountRechargeModal();
  let closed = 0;
  const props = { username: 'benking', t, onClose() { closed += 1; } };
  let tree = modal.render(props);
  find(tree, (element) => (
    element.type === 'button' && textOf(element).includes('50 元')
  )).props.onClick();
  tree = modal.render(props);
  assert.ok(find(tree, (element) => element.type === 'iframe'));
  find(tree, (element) => (
    element.type === 'button' && String(element.props.className || '').includes('modal-close')
  )).props.onClick();
  assert.equal(closed, 1);
  tree = modal.render(props);
  assert.equal(find(tree, (element) => element.type === 'iframe'), undefined);
  const tiers = elements(tree).filter((element) => (
    element.type === 'button' && String(element.props.className || '').includes('account-recharge-tier')
  ));
  assert.equal(tiers.length, 3);
  modal.reset();
  tree = modal.render(props);
  assert.equal(find(tree, (element) => element.type === 'iframe'), undefined);
  assert.equal(elements(tree).filter((element) => (
    element.type === 'button' && String(element.props.className || '').includes('account-recharge-tier')
  )).length, 3);
});

test('点击 50 元时 window.open 收到含 money=50&ex=<username> 的 URL 仅用于兜底构造', () => {
  const username = 'benking';
  const calls = [];
  const url = openRechargeCheckout(username, 50, (...args) => {
    calls.push(args);
  });
  assert.equal(calls.length, 1);
  const [openedUrl, target, features] = calls[0];
  assert.equal(openedUrl, url);
  assert.equal(target, '_blank');
  assert.equal(features, 'noopener');
  assert.ok(openedUrl.startsWith(`${PAYMENT_CHECKOUT_BASE}?`));
  assert.match(openedUrl, /(?:\?|&)gid=20096(?:&|$)/);
  assert.match(openedUrl, /(?:\?|&)money=50(?:&|$)/);
  assert.match(openedUrl, /(?:\?|&)ex=benking(?:&|$)/);
  const parsed = new URL(openedUrl);
  assert.equal(parsed.searchParams.get('gid'), PAYMENT_GID);
  assert.equal(parsed.searchParams.get('money'), '50');
  assert.equal(parsed.searchParams.get('ex'), username);
});

test('直接拼 URL 函数对 username 做 encodeURIComponent', () => {
  const username = 'ben/king?x=1';
  const url = buildRechargeCheckoutUrl(username, 25);
  assert.ok(url.includes(`ex=${encodeURIComponent(username)}`));
  assert.equal(url.includes('ex=ben/king?x=1'), false);
  const parsed = new URL(url);
  assert.equal(parsed.searchParams.get('ex'), username);
  assert.equal(parsed.searchParams.get('money'), '25');
});

test('账户页弹窗相对右侧内容区偏移，窄屏复位全宽居中', () => {
  assert.match(accountCss, /\.account-page\s*\{[^}]*--account-sidebar-w:\s*248px/);
  assert.match(accountCss, /\.account-sidebar\s*\{[^}]*width:\s*var\(--account-sidebar-w\)/);
  assert.match(accountCss, /\.account-sidebar\s*\{[^}]*min-width:\s*var\(--account-sidebar-w\)/);
  assert.match(accountCss, /\.account-page\s+\.modal-overlay\s*\{[^}]*left:\s*var\(--account-sidebar-w\)/);
  assert.equal(accountCss.includes('transform:'), false);
  assert.equal(tokensCss.includes('.account-page .modal-overlay'), false);

  const narrow = extractAtMediaBlock(accountCss, '(max-width: 700px)');
  assert.ok(narrow, 'account.css 应保留 max-width: 700px 断点');
  assert.match(narrow, /\.account-page\s+\.modal-overlay\s*\{[^}]*left:\s*0/);
  assert.match(narrow, /\.account-sidebar\s*\{[^}]*width:\s*100%/);
  assert.match(modalSource, /className="modal-overlay"/);
});
