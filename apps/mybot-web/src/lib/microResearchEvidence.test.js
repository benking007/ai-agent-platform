import assert from 'node:assert/strict';
import test from 'node:test';
import { microSourceWasRead } from './microResearchEvidence.js';

const receipt = (method, source) => ({ method, source, result_fingerprint: 'a'.repeat(64), scope: 'read_only_source' });
test('only actual matching read receipts resolve conditional source capability', () => {
  const need = { kind: 'public_web', status: 'unverified', method: 'web_read', source: { url: 'https://example.com/report' } };
  assert.equal(microSourceWasRead(need, { sources: [receipt('web_read', need.source)] }), true);
  assert.equal(microSourceWasRead(need, { sources: [receipt('web_read', { url: 'https://elsewhere.test/' })] }), false);
  assert.equal(microSourceWasRead(need, { sources: [{ ...receipt('web_read', need.source), scope: 'mock' }] }), false);
  assert.equal(microSourceWasRead(need, { sources: [{ ...receipt('web_read', need.source), result_fingerprint: '' }] }), false);
  assert.equal(microSourceWasRead({ ...need, kind: 'video_ocr', status: 'unsupported' }, { sources: [receipt('web_read', need.source)] }), false);
});
test('MCP receipt matches exact declared arguments while allowing undeclared argument details', () => {
  const need = { kind: 'admin_mcp', status: 'unverified', source: { server: 'public', tool: 'quote' } };
  const source = { ...need.source, arguments: { symbol: 'AAPL', market: 'US' } };
  const report = { sources: [receipt('mcp_read', source)] };
  assert.equal(microSourceWasRead(need, report), true);
  assert.equal(microSourceWasRead({ ...need, source: { ...need.source, tool: 'news' } }, report), false);
  assert.equal(microSourceWasRead({ ...need, source: { ...need.source, arguments: { market: 'US', symbol: 'AAPL' } } }, report), true);
  assert.equal(microSourceWasRead({ ...need, source: { ...need.source, arguments: { symbol: 'MSFT', market: 'US' } } }, report), false);
});
