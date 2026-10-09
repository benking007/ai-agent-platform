import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { factorsApi } from '../api/client.js';
import { dictionaries } from './i18n.js';
import {
  factorCategories,
  factorDescriptionPreview,
  filterFactors,
  normalizeFactors,
} from './factorsAdmin.js';

const catalog = normalizeFactors({ items: [
  {
    display_name: '#PEG5Y因子',
    factor_key: 'pegh5',
    description: '5年EPS复合增速PEG，用于观察估值与成长的匹配程度。',
    source: 'tushare',
    fallback_source: 'local',
    sources: ['tushare', 'local'],
    factor_type: 'Value',
    category: '价值',
    enabled: true,
    as_of_note: '因子库日更、非实时',
    local_fallback: { note: '本地没有同口径序列，不能混比。' },
  },
  {
    display_name: '#波动率',
    factor_key: 'return_std_21d',
    description: '近21个交易日日收益标准差，用于观察短期波动风险。',
    source: 'tushare',
    sources: ['tushare'],
    factor_type: 'Risk',
    category: '风险',
    enabled: false,
    as_of: '2026-09-07',
  },
] });

describe('factor admin catalog helpers', () => {
  it('normalizes catalog rows for rendering and combines methodology notes', () => {
    assert.equal(catalog[0].display_name, '#PEG5Y因子');
    assert.deepEqual(catalog[0].sources, ['tushare', 'local']);
    assert.match(catalog[0].methodology_note, /因子库日更、非实时\n本地没有同口径序列/);
    assert.equal(catalog[1].enabled, false);
    assert.equal(catalog[1].as_of, '2026-09-07');
    assert.throws(
      () => normalizeFactors({}, (key) => `translated:${key}`),
      /translated:admin\.factorResponseInvalid/,
    );
  });

  it('searches by display name, factor key, and description', () => {
    assert.deepEqual(filterFactors(catalog, { query: 'PEG5Y' }).map((item) => item.factor_key), ['pegh5']);
    assert.deepEqual(filterFactors(catalog, { query: 'return_std' }).map((item) => item.factor_key), ['return_std_21d']);
    assert.deepEqual(filterFactors(catalog, { query: '短期波动' }).map((item) => item.factor_key), ['return_std_21d']);
  });

  it('finds catalog rows by English name or abbreviation without dropping Chinese hits', () => {
    const bilingual = normalizeFactors({ items: [
      {
        display_name: '#布林带宽',
        display_name_en: '#Bollinger Band Width',
        factor_key: 'bb_width',
        description: '布林带宽',
        description_en: 'Width of the Bollinger Bands.',
        aliases_en: ['BB Width'],
        source: 'tushare',
        factor_type: 'Technical',
        category: '技术',
        enabled: true,
      },
    ] });
    assert.equal(bilingual[0].display_name_en, '#Bollinger Band Width');
    assert.deepEqual(filterFactors(bilingual, { query: 'bb width' }).map((item) => item.factor_key), ['bb_width']);
    assert.deepEqual(filterFactors(bilingual, { query: '布林带宽' }).map((item) => item.factor_key), ['bb_width']);
  });

  it('filters by source and category while keeping stable category options', () => {
    assert.deepEqual(filterFactors(catalog, { source: 'local' }).map((item) => item.factor_key), ['pegh5']);
    assert.deepEqual(filterFactors(catalog, { type: '风险' }).map((item) => item.factor_key), ['return_std_21d']);
    assert.deepEqual(filterFactors(catalog, { type: 'value' }).map((item) => item.factor_key), ['pegh5']);
    assert.deepEqual(factorCategories(catalog), ['风险', '价值']);
  });

  it('returns an expandable Unicode-safe description preview', () => {
    assert.deepEqual(factorDescriptionPreview('短介绍', 4), { text: '短介绍', truncated: false });
    assert.deepEqual(factorDescriptionPreview('甲乙丙丁戊', 4), { text: '甲乙丙丁…', truncated: true });
  });
});

describe('factor admin API and page wiring', () => {
  it('builds filtered list and encoded detail requests', async () => {
    const originalFetch = globalThis.fetch;
    const originalStorage = globalThis.localStorage;
    const urls = [];
    globalThis.localStorage = { getItem: () => null };
    globalThis.fetch = async (url) => {
      urls.push(String(url));
      return new Response('{"items":[]}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    };
    try {
      await factorsApi.list({ source: 'local', type: 'Risk', enabled: false });
      await factorsApi.detail('peg/key');
    } finally {
      globalThis.fetch = originalFetch;
      globalThis.localStorage = originalStorage;
    }
    assert.equal(urls[0], '/api/admin/factors?source=local&type=Risk&enabled=false');
    assert.equal(urls[1], '/api/admin/factors/peg%2Fkey');
  });

  it('renders the catalog columns, filters, empty state, and API failure state', () => {
    const page = readFileSync(new URL('../pages/FactorsAdmin.jsx', import.meta.url), 'utf8');
    const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
    const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');
    const styles = readFileSync(new URL('../styles/factors-admin.css', import.meta.url), 'utf8');

    assert.match(app, /path="\/admin\/factors"/);
    assert.match(sidebar, /to: '\/admin\/factors', labelKey: 'nav\.factors'/);
    assert.match(page, /factorsApi\.list\(\)/);
    assert.match(page, /filterFactors\(items, \{ query, source, type \}\)/);
    assert.match(page, /data-testid="factors-admin-table"/);
    for (const key of [
      'admin.factorName',
      'admin.factorDescription',
      'admin.factorSource',
      'admin.factorCategory',
      'admin.factorMethodology',
      'admin.factorAvailability',
      'admin.factorAsOf',
    ]) assert.match(page, new RegExp(key.replace('.', '\\.')));
    assert.match(page, /title=\{factor\.methodology_note\}/);
    assert.match(page, /data-testid="factors-empty-state"/);
    assert.match(page, /factor-error-state" role="alert"/);
    assert.match(page, /onClick=\{loadFactors\}/);
    assert.match(styles, /@media \(max-width: 720px\)[\s\S]*content: attr\(data-label\)/);
  });

  it('keeps all factor-management copy paired in Chinese and English', () => {
    const keys = Object.keys(dictionaries.zh).filter((key) => (
      key === 'nav.factors' || key.startsWith('admin.factor')
    ));
    assert.ok(keys.length >= 20);
    keys.forEach((key) => assert.equal(typeof dictionaries.en[key], 'string', key));
  });
});
