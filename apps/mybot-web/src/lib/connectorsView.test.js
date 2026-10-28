import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
const page = readFileSync(new URL('../pages/Connectors.jsx', import.meta.url), 'utf8');
const api = readFileSync(new URL('../api.js', import.meta.url), 'utf8');

test('connector market sits between new bot and account', () => {
  const add = rail.indexOf('aria-label="新 bot"');
  const market = rail.indexOf('aria-label="连接应用"');
  const account = rail.indexOf('aria-label="账户"');
  assert.ok(add >= 0 && market > add && account > market);
  assert.match(rail, /to="\/connectors"/);
  assert.match(rail, /marketActive/);
  assert.match(rail, /rail-connect-count/);
  assert.match(rail, /connectorsApi\.connections/);
});

test('connector route is registered before the bot id route', () => {
  const market = app.indexOf('path="/connectors"');
  const bot = app.indexOf('path="/:id"');
  assert.ok(market >= 0 && bot > market);
  assert.match(app, /Connectors/);
});

test('market shell lists connections and the tushare token form', () => {
  assert.match(page, /连接应用/);
  assert.match(page, /我的连接/);
  assert.match(page, /应用市场/);
  assert.match(page, /已连接 \{connectedCount\} 个/);
  assert.match(page, /Tushare token/);
  assert.match(page, /type="password"/);
  assert.match(page, /断开/);
  assert.match(page, /即将推出/);
  assert.match(page, /notifyConnectionsChanged/);
  assert.match(api, /\/api\/connectors\/connections/);
  assert.match(api, /method: 'DELETE'/);
});
