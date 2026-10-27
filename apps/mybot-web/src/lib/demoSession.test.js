import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const demo = readFileSync(new URL('./demoSession.js', import.meta.url), 'utf8');

test('demo session is development-only and does not add auth endpoints', () => {
  assert.match(demo, /import\.meta\.env\.DEV/);
  assert.match(demo, /params\.has\('demo'\)/);
  assert.equal(demo.includes('/api/auth'), false);
  assert.match(demo, /贵州茅台深度分析/);
  assert.match(demo, /## 结论/);
  assert.match(demo, /exp_demo/);
  assert.match(demo, /deliveries/);
  assert.match(demo, /kind: 'readout'/);
  assert.ok(demo.includes('runs(?:\\?|$)'));
  assert.match(demo, /https:\/\/myfund\.work\/favicon\.svg/);
});
