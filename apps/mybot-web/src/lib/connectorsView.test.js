import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  connectorAction,
  connectorActionLabel,
  connectorErrorCopy,
  connectorRecommendRank,
} from './connectorCopy.js';

const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
const page = readFileSync(new URL('../pages/Connectors.jsx', import.meta.url), 'utf8');
const market = readFileSync(new URL('../components/ConnectorMarket.jsx', import.meta.url), 'utf8');
const api = readFileSync(new URL('../api.js', import.meta.url), 'utf8');

test('connector market sits between new bot and account', () => {
  const add = rail.indexOf('aria-label="新 bot"');
  const marketBtn = rail.indexOf('aria-label="连接应用"');
  const account = rail.indexOf('aria-label="账户"');
  assert.ok(add >= 0 && marketBtn > add && account > marketBtn);
  assert.equal(rail.includes('to="/connectors"'), false);
  assert.match(rail, /aria-haspopup="dialog"/);
  assert.match(rail, /ConnectorMarket/);
  assert.match(rail, /rail-connect-count/);
  assert.match(rail, /connectorsApi\.connections/);
});

test('connector route is registered before the bot id route', () => {
  const marketRoute = app.indexOf('path="/connectors"');
  const bot = app.indexOf('path="/:id"');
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
  assert.match(marketDialog, /连接应用/);
  assert.match(marketDialog, /已连接 \{connectedCount\} 个/);
  assert.match(marketDialog, /搜索应用/);
  assert.match(marketDialog, /aria-label="关闭"/);
  assert.equal(marketDialog.includes('type="password"'), false);
  assert.equal(marketDialog.includes('placeholder='), true);
  assert.match(market, /createPortal/);
  assert.match(market, /data-testid="connector-credential"/);
  assert.match(market, /type="password"/);
  assert.match(market, /data-testid="connector-token"/);
  assert.match(market, /断开/);
  assert.match(market, /即将支持/);
  assert.match(market, /登录授权/);
  assert.match(market, /个人 MCP URL/);
  assert.match(market, /粘贴并连接/);
  assert.match(market, /data-testid="connector-authorize"/);
  assert.match(market, /data-testid="connector-enable"/);
  assert.match(market, /启用/);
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
  assert.equal(connectorAction({ auth: 'oauth', availability: 'stub', connected: false }), 'oauth');
  assert.equal(connectorAction({ auth: 'token', availability: 'stub', connected: false }), 'soon');
  assert.equal(connectorAction({ auth: 'token', availability: 'available', connected: true }), 'manage');
  assert.equal(connectorActionLabel({ auth: 'oauth', availability: 'stub' }), '连接');
  assert.equal(connectorActionLabel({ auth: 'token', availability: 'stub' }), '即将推出');
  assert.equal(connectorErrorCopy('access_denied').includes('已拒绝授权'), true);
  assert.ok(connectorRecommendRank({ slug: 'dingtalk' }) < connectorRecommendRank({ slug: 'google' }));
  assert.ok(connectorRecommendRank({ slug: 'gsheets' }) < connectorRecommendRank({ slug: 'tavily' }));
});
