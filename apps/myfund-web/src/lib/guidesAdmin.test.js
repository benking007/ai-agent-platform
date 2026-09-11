import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { GUIDE_NAMES, normalizeItems } from './guidesAdmin.js';

test('guide names include gold_silver_analysis immediately after gold', () => {
  assert.deepEqual(GUIDE_NAMES, [
    'fund',
    'stock',
    'gold',
    'gold_silver_analysis',
    'bond',
    'macro',
  ]);
});

test('normalizeItems prefers backend file and does not invent ANALYSIS_GUIDE names', () => {
  const items = normalizeItems({
    items: [
      { name: 'gold', file: 'GOLD_ANALYSIS_GUIDE.md', bytes: 12 },
      { name: 'gold_silver_analysis', file: 'GOLD_SILVER_ANALYSIS_GUIDE.md', bytes: 88 },
    ],
  });
  assert.equal(items.length, GUIDE_NAMES.length);

  const gold = items.find((item) => item.name === 'gold');
  assert.equal(gold.file, 'GOLD_ANALYSIS_GUIDE.md');
  assert.equal(gold.bytes, 12);

  const pair = items.find((item) => item.name === 'gold_silver_analysis');
  assert.equal(pair.file, 'GOLD_SILVER_ANALYSIS_GUIDE.md');
  assert.equal(pair.bytes, 88);

  const missing = items.find((item) => item.name === 'macro');
  assert.equal(missing.file, '');
  assert.equal(missing.bytes, 0);
  assert.doesNotMatch(missing.file, /ANALYSIS_ANALYSIS_GUIDE/);

  const invented = normalizeItems({ items: [] }).find(
    (item) => item.name === 'gold_silver_analysis',
  );
  assert.equal(invented.file, '');
  assert.equal(invented.bytes, 0);
  assert.notEqual(invented.file, 'GOLD_SILVER_ANALYSIS_ANALYSIS_GUIDE.md');
});

test('guides admin page wires gold_silver_analysis labels, GET/PUT and save echo', () => {
  const page = readFileSync(new URL('../pages/GuidesAdmin.jsx', import.meta.url), 'utf8');
  const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');
  const i18n = readFileSync(new URL('./i18n.js', import.meta.url), 'utf8');

  assert.match(page, /import\s*\{[^}]*GUIDE_NAMES[^}]*\}\s*from\s+'\.\.\/lib\/guidesAdmin\.js'/s);
  assert.match(page, /normalizeItems/);
  assert.doesNotMatch(page, /\$\{name\.toUpperCase\(\)\}_ANALYSIS_GUIDE\.md/);

  assert.match(page, /guidesFilesApi\.update\(selectedName, draft\)/);
  assert.match(page, /const content = typeof result\?\.content === 'string' \? result\.content : draft;/);
  assert.match(page, /setSavedContent\(content\)/);

  assert.match(client, /get: \(name\) => api\.get\(`\/admin\/guides-files\/\$\{encodeURIComponent\(name\)\}`\)/);
  assert.match(client, /update: \(name, content\) => api\.put\(`\/admin\/guides-files\/\$\{encodeURIComponent\(name\)\}`, \{ content \}\)/);
  assert.equal(
    `/admin/guides-files/${encodeURIComponent('gold_silver_analysis')}`,
    '/admin/guides-files/gold_silver_analysis',
  );

  assert.match(i18n, /'admin\.guide\.gold_silver_analysis': '金银综合分析'/);
  assert.match(i18n, /'admin\.guide\.gold_silver_analysis': 'Gold–Silver analysis'/);
});
