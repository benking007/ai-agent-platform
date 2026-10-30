import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { dictionaries } from './i18n.js';
import {
  connectorAction,
  connectorActionLabel,
  connectorErrorCopy,
  connectorRecommendRank,
  defaultGoogleSelection,
  googleInstallButton,
  googlePickerRows,
  googleSelectionPlan,
  marketEntries,
} from './connectorCopy.js';

const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
const page = readFileSync(new URL('../pages/Connectors.jsx', import.meta.url), 'utf8');
const market = readFileSync(new URL('../components/ConnectorMarket.jsx', import.meta.url), 'utf8');
const api = readFileSync(new URL('../api.js', import.meta.url), 'utf8');

test('connector market sits between new bot and account', () => {
  const add = rail.indexOf('data-rail="new"');
  const marketBtn = rail.indexOf('data-rail="connectors"');
  const account = rail.indexOf('data-rail="account"');
  assert.ok(add >= 0 && marketBtn > add && account > marketBtn);
  assert.equal(rail.includes('to="/connectors"'), false);
  assert.match(rail, /aria-haspopup="dialog"/);
  assert.match(rail, /ConnectorMarket/);
  assert.match(rail, /aria-label=\{connectedCount > 0 \? t\('rail.connectorsCount'/);
  assert.match(rail, /connectorsApi\.connections/);
});

test('connector route is registered before the bot id route', () => {
  const marketRoute = app.indexOf('path="/connectors"');
  const bot = app.indexOf('path="/:id?"');
  assert.ok(marketRoute >= 0 && bot > marketRoute);
  assert.match(app, /Connectors/);
  const done = app.indexOf('path="/connectors/oauth/done"');
  assert.ok(done >= 0 && bot > done);
  assert.match(app, /ConnectorOAuthDone/);
});

test('market is a modal and secrets stay in the second dialog', () => {
  assert.match(page, /marketInitial/);
  assert.equal(page.includes('type="password"'), false);
  assert.equal(page.includes('Tushare token'), false);
  const marketDialog = market.slice(
    market.indexOf('function MarketDialog'),
    market.indexOf('function DetailDialog'),
  );
  assert.match(marketDialog, /connectors\.title/);
  assert.equal(dictionaries.zh['connectors.title'], '连接应用');
  assert.match(marketDialog, /connectors\.connectedLead/);
  assert.equal(dictionaries.zh['connectors.connectedLead'].includes('已连接 {count} 个'), true);
  assert.match(marketDialog, /connectors\.search/);
  assert.match(marketDialog, /common\.close/);
  assert.equal(marketDialog.includes('type="password"'), false);
  assert.equal(marketDialog.includes('placeholder='), true);
  assert.match(market, /createPortal/);
  assert.match(market, /data-testid="connector-credential"/);
  assert.match(market, /type="password"/);
  assert.match(market, /data-testid="connector-token"/);
  assert.match(market, /data-testid="connector-email"/);
  assert.match(market, /data-testid="connector-authcode"/);
  assert.match(market, /data-testid="connector-provider"/);
  assert.match(market, /connectors\.email/);
  assert.equal(dictionaries.zh['connectors.email'], '邮箱地址');
  assert.match(market, /connectors\.authCode/);
  assert.equal(dictionaries.zh['connectors.authCode'], '授权码');
  assert.match(market, /credential_form === 'email_authcode'/);
  assert.match(market, /connectors\.replaceAuthCode/);
  assert.match(market, /connectors\.disconnect/);
  assert.match(market, /connectors\.soonShort/);
  assert.match(market, /connectors\.loginAuth/);
  assert.match(market, /connectors\.mcpUrl/);
  assert.match(market, /connectors\.pasteConnect/);
  assert.match(market, /data-testid="connector-authorize"/);
  assert.match(market, /data-testid="connector-enable"/);
  assert.match(market, /connectors\.enable/);
  assert.equal(dictionaries.zh['connectors.enable'], '启用');
  assert.match(market, /connector-oauth/);
  assert.match(market, /notifyConnectionsChanged/);
  assert.match(api, /\/api\/connectors\/connections/);
  assert.match(api, /\/api\/connectors\/oauth\/start/);
  assert.match(api, /method: 'DELETE'/);
});

test('connector errors become Chinese and actions branch by auth', () => {
  const missing = connectorErrorCopy('连接失败：{"error": "missing_token"}');
  assert.match(missing, /MCP key/);
  assert.equal(missing.includes('missing_token'), false);
  assert.equal(missing.includes('{'), false);
  const invalid = connectorErrorCopy('tushare API 错误 [40101]: 您的token不对，请确认。');
  assert.match(invalid, /MCP key 无效/);
  assert.equal(invalid.includes('40101'), false);
  assert.equal(
    connectorErrorCopy('没有收到 MCP key。请到 tushare.pro 个人中心 → MCP Server 复制 key，粘贴后再连接。').includes('个人中心'),
    true,
  );
  assert.equal(connectorAction({ auth: 'token', availability: 'available', connected: false }), 'credential');
  assert.equal(connectorAction({ auth: 'platform', availability: 'available', connected: false }), 'platform');
  assert.equal(connectorAction({ auth: 'platform', availability: 'stub', connected: false }), 'soon');
  assert.equal(connectorAction({ auth: 'api_key', availability: 'available', connected: false }), 'credential');
  assert.equal(connectorAction({ auth: 'authcode', availability: 'available', connected: false }), 'mailbox');
  assert.equal(connectorAction({ auth: 'authcode', availability: 'stub', connected: false }), 'soon');
  assert.equal(connectorAction({ auth: 'oauth', availability: 'stub', connected: false }), 'oauth');
  assert.equal(connectorAction({ auth: 'token', availability: 'stub', connected: false }), 'soon');
  assert.equal(connectorAction({ auth: 'token', availability: 'available', connected: true }), 'manage');
  assert.equal(connectorActionLabel({ auth: 'oauth', availability: 'stub' }), '连接');
  assert.equal(connectorActionLabel({ auth: 'token', availability: 'stub' }), '即将推出');
  assert.equal(connectorErrorCopy('access_denied').includes('已拒绝授权'), true);
  assert.ok(connectorRecommendRank({ slug: 'dingtalk' }) < connectorRecommendRank({ slug: 'google' }));
  assert.ok(connectorRecommendRank({ slug: 'gsheets' }) < connectorRecommendRank({ slug: 'tavily' }));
  assert.equal(
    connectorRecommendRank({ slug: 'google-apps' }),
    connectorRecommendRank({ slug: 'google' }),
  );
});

test('google market is one install entry and the picker only offers wired apps', () => {
  assert.match(market, /connectors\.googleTitle/);
  assert.equal(dictionaries.zh['connectors.googleTitle'], '选择要安装的 Google 插件');
  assert.match(market, /connectors\.googleReselect/);
  assert.match(market, /connectors\.installSelected/);
  assert.equal(dictionaries.zh['connectors.installSelected'], '安装所选插件');
  assert.match(market, /marketEntries/);
  assert.match(market, /data-testid="google-install"/);
  assert.equal(market.includes('ChatGPT'), false);
  assert.equal(market.includes('OpenAI'), false);
  assert.equal(market.includes('calendarmcp'), false);
  assert.match(market, /connectors\.loginAuth/);
  const items = [
    { slug: 'dingtalk', name: '钉钉办公', summary: '日历', category: '办公协作', auth: 'oauth', availability: 'available', connected: false },
    { slug: 'google', name: 'Google Drive', summary: '硬盘', category: '办公协作', auth: 'oauth', availability: 'available', connected: false, install_group: 'google' },
    { slug: 'docling', name: 'Docling', summary: '解析', category: '文档解析', auth: 'platform', availability: 'available', connected: true },
    { slug: 'gmail', name: 'Gmail', summary: '邮件', category: '办公协作', auth: 'oauth', availability: 'available', connected: false, install_group: 'google' },
    { slug: 'gsheets', name: 'Google Sheets', summary: '表格', category: '办公协作', auth: 'oauth', availability: 'available', connected: true, install_group: 'google' },
    { slug: 'notion', name: 'Notion', summary: '页面', category: '办公协作', auth: 'oauth', availability: 'available', connected: false },
  ];
  const entries = marketEntries(items);
  assert.deepEqual(entries.map((item) => item.slug), ['dingtalk', 'google-apps', 'docling', 'notion']);
  assert.equal(entries[1].name, 'Google');
  assert.equal(entries[1].connected, true);
  assert.deepEqual(entries[1].members.map((item) => item.slug), ['gmail', 'google', 'gsheets']);
  const freshMembers = entries[1].members.map((item) => ({ ...item, connected: false }));
  const freshRows = googlePickerRows(freshMembers);
  assert.deepEqual(defaultGoogleSelection(freshRows), ['gmail', 'google', 'gsheets']);
  assert.equal(freshRows.some((row) => row.name.includes('日历')), false);
  const contacts = freshRows.find((row) => row.slug === 'gcontacts');
  assert.equal(contacts.available, false);
  assert.match(contacts.reason, /官方远程 MCP/);
  const rows = googlePickerRows(entries[1].members);
  assert.deepEqual(defaultGoogleSelection(rows), ['gsheets']);
  const plan = googleSelectionPlan(entries[1].members, ['gmail', 'gcontacts']);
  assert.deepEqual(plan.connect, ['gmail']);
  assert.deepEqual(plan.disconnect, ['gsheets']);
  assert.equal(googleInstallButton(plan).label, '安装所选插件');
  assert.equal(googleInstallButton(plan).disabled, false);
  assert.equal(googleInstallButton({ connect: [], disconnect: [] }).disabled, true);
  assert.equal(googleInstallButton({ connect: [], disconnect: ['gmail'] }).label, '安装所选插件');
});
