import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const source = readFileSync(new URL('./connectorIcons.jsx', import.meta.url), 'utf8');
const picker = readFileSync(new URL('../components/MentionPicker.jsx', import.meta.url), 'utf8');
const market = readFileSync(new URL('../components/ConnectorMarket.jsx', import.meta.url), 'utf8');

test('connector icons are vendored and shared', () => {
  const srcBlock = source.slice(
    source.indexOf('CONNECTOR_ICON_SRC'),
    source.indexOf('CONNECTOR_ICON_FALLBACK'),
  );
  for (const slug of ['gmail', 'gmailbox', 'qqmail', 'netease', 'outlook', 'sinamail', 'sohumail', 'google', 'gsheets', 'github', 'notion', 'tavily', 'docling', 'dingtalk', 'dingdoc', 'dingtable', 'fmp', 'yingmi', 'pandadata']) {
    assert.match(srcBlock, new RegExp(`\\b${slug}\\b`));
  }
  assert.match(source, /tushare:/);
  assert.match(source, /files:/);
  assert.match(source, /ledger:/);
  assert.equal(source.includes('cdn.simpleicons.org'), false);
  assert.doesNotMatch(picker, /ConnectorIcon/);
  assert.match(picker, /BotFace/);
  assert.equal(picker.includes('CONNECTOR_MARKS'), false);
  assert.match(market, /ConnectorIcon/);
});
