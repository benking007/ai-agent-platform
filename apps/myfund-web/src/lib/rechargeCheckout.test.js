import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { dictionaries, translate } from './i18n.js';
import {
  PAYMENT_CHECKOUT_BASE,
  PAYMENT_GID,
  RECHARGE_TIERS,
  buildRechargeCheckoutUrl,
  openRechargeCheckout,
} from './rechargeCheckout.js';

const accountSource = readFileSync(new URL('../pages/Account.jsx', import.meta.url), 'utf8');

test('充值弹窗渲染 25/50/100 三档', () => {
  assert.deepEqual(RECHARGE_TIERS, [25, 50, 100]);
  assert.match(accountSource, /RECHARGE_TIERS\.map\(\(money\) =>/);
  assert.match(accountSource, /account\.rechargeTier/);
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
  assert.ok(!String(dictionaries.zh['account.rechargeDescription']).includes('联系管理员'));
  assert.ok(!String(dictionaries.en['account.rechargeDescription']).toLowerCase().includes('administrator'));
});

test('点击 50 元时 window.open 收到含 money=50&ex=<username> 的 URL', () => {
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
  assert.ok(openedUrl.includes('money=50&ex=benking') || openedUrl.includes('ex=benking') && openedUrl.includes('money=50'));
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
