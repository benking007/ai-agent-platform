import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { connectorCategoryLabel, connectorErrorCopy, googlePickerRows, localizeConnector, marketEntries } from './connectorCopy.js';
import { dictionaries, setActiveLanguage } from './i18n.js';

const backend = readFileSync(new URL('../../../../services/invstbot/app/connector_market.py', import.meta.url), 'utf8');
const email = readFileSync(new URL('../../../../services/invstbot/app/connector_email.py', import.meta.url), 'utf8');
const seed = backend.slice(backend.indexOf('CATALOG_SEED:'), backend.indexOf('_CREDENTIAL_CODES ='));
const slugs = [
  ...Array.from(seed.matchAll(/"slug": "([^"]+)"/g), (match) => match[1]),
  ...Array.from(email.matchAll(/Mailbox\(\s*"([^"]+)"/g), (match) => match[1]),
];

test('every shipped app has bilingual names, summaries, and authorization hints', () => {
  assert.ok(slugs.length > 20);
  for (const slug of slugs) {
    for (const field of ['name', 'summary', 'credential_hint']) {
      const key = `connectors.catalog.${slug}.${field}`;
      assert.ok(dictionaries.zh[key]?.trim(), `${key}: missing Chinese copy`);
      assert.ok(dictionaries.en[key]?.trim(), `${key}: missing English copy`);
      // The exact Chinese filename marker is a required identifier, not untranslated UI.
      assert.doesNotMatch(dictionaries.en[key].replace('‘测试’', ''), /\p{Script=Han}/u, key);
    }
  }
});

test('all catalog category labels switch languages without changing filter identities', () => {
  const categories = new Set(Array.from(seed.matchAll(/"category": "([^"]+)"/g), (match) => match[1]));
  for (const category of categories) {
    const label = connectorCategoryLabel(category, 'en');
    assert.doesNotMatch(label, /\p{Script=Han}/u);
    assert.equal(connectorCategoryLabel(label, 'zh'), category);
  }
  assert.equal(connectorCategoryLabel('自定义分类', 'zh'), '自定义分类');
});

test('switching back restores catalog copy and preserves connection data', () => {
  const item = {
    slug: 'dingtalk', name: '钉钉办公', category: '办公协作', summary: '中文说明',
    credential_hint: '中文提示', auth: 'oauth', availability: 'available', connected: true,
    tool_count: 12, docs_url: 'https://mcp.dingtalk.com', paste_url: true,
  };
  const english = localizeConnector(item, 'en');
  assert.equal(english.name, 'DingTalk');
  assert.match(english.summary, /calendar/);
  assert.doesNotMatch(english.credential_hint, /\p{Script=Han}/u);
  for (const field of ['slug', 'category', 'auth', 'availability', 'connected', 'tool_count', 'docs_url', 'paste_url']) {
    assert.equal(english[field], item[field], field);
  }
  assert.equal(item.name, '钉钉办公');
  assert.equal(localizeConnector(english, 'zh').name, item.name);
  assert.equal(localizeConnector({ slug: 'custom-app', name: 'Custom', summary: 'Custom copy' }, 'en').summary, 'Custom copy');
});

test('mailbox help links and provider names localize without changing URLs or provider IDs', () => {
  const item = {
    slug: 'gmailbox',
    help_links: [{ label: '如何获取授权码', url: 'https://example.com/guide' }, { label: 'Gmail 应用专用密码', url: 'https://example.com/gmail' }],
    providers: [{ id: 'auto', label: '自动识别' }, { id: 'qq', label: 'QQ 邮箱' }],
  };
  const english = localizeConnector(item, 'en');
  assert.equal(english.help_links[0].label, 'How to get an app password');
  assert.equal(english.help_links[1].label, 'Gmail app passwords');
  assert.deepEqual(english.help_links.map((link) => link.url), item.help_links.map((link) => link.url));
  assert.deepEqual(english.providers, [{ id: 'auto', label: 'Detect automatically' }, { id: 'qq', label: 'QQ Mail' }]);
  assert.deepEqual(localizeConnector(english, 'zh').providers, item.providers);
});

test('Google group summaries and unavailable reasons follow both language switches', () => {
  const members = [{ slug: 'gmail', name: 'Gmail', category: '办公协作', availability: 'stub', credential_hint: '登录授权目前不可用。', install_group: 'google' }];
  try {
    setActiveLanguage('en');
    assert.match(marketEntries(members)[0].summary, /Install Gmail/);
    for (const row of googlePickerRows(members)) {
      assert.doesNotMatch(`${row.name} ${row.reason}`, /\p{Script=Han}/u);
    }
    setActiveLanguage('zh');
    assert.match(marketEntries(members)[0].summary, /选择 Gmail/);
    assert.match(googlePickerRows(members)[0].reason, /登录授权目前不可用/);
  } finally {
    setActiveLanguage(null);
  }
});

test('backend and OAuth errors display in the selected language, including after switching back', () => {
  const messages = [
    '授权已过期，请在连接应用里重新授权。',
    '授权校验失败，请重新发起连接。',
    '请粘贴个人 MCP 地址，路径以 /server/ 开头，并包含 ?key=。',
    '邮箱服务器暂时连不上，请稍后再试。',
    'API key 格式不正确。请到 tavily.com 复制完整 key。',
    '未处理的新错误',
  ];
  for (const message of messages) {
    const english = connectorErrorCopy(message, 'en');
    assert.doesNotMatch(english, /\p{Script=Han}/u, message);
    assert.match(connectorErrorCopy(english, 'zh'), /\p{Script=Han}/u);
  }
  assert.match(connectorErrorCopy('access_denied', 'en'), /declined/);
  assert.match(connectorErrorCopy('missing_token', 'en'), /MCP key/);
  assert.match(connectorErrorCopy('invalid_token', 'zh'), /无效/);
});
