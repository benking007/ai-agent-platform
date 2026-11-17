import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  FUND_EDITABLE_FIELDS,
  FUND_READ_ONLY_GROUPS,
  FUND_STRATEGY_SECTIONS,
  fundStrategyPolicyPayload,
  validateFundStrategyPolicy,
} from './fundStrategyPolicyConfig.js';
import { setValueAtPath, valueAtPath } from './settingsAdminConfig.js';

const defaultPolicy = JSON.parse(readFileSync(
  new URL('../../../../services/invstbot/fund_strategy_policy.v1.json', import.meta.url),
  'utf8',
));
const t = (key, params = {}) => `${key}:${params.min ?? ''}:${params.max ?? ''}`;

describe('Fund strategy policy field metadata', () => {
  it('covers all ten strategies with a position and confidence control', () => {
    assert.deepEqual(
      FUND_STRATEGY_SECTIONS.map(({ id }) => id),
      ['etf_linkage', 'passive', 'enhanced', 'sector', 'equity', 'gold', 'qdii', 'fof', 'bond', 'money'],
    );
    FUND_STRATEGY_SECTIONS.forEach(({ fields }) => {
      assert.ok(fields.some(({ path }) => path.includes('.default_positions.')));
      assert.ok(fields.some(({ path }) => path.includes('confidence')));
    });
    FUND_EDITABLE_FIELDS.forEach(({ path, labelKey, min, max, step }) => {
      assert.notEqual(valueAtPath(defaultPolicy, path), undefined, path);
      assert.match(labelKey, /^admin\.fund/);
      assert.equal(Number.isFinite(min), true);
      assert.equal(Number.isFinite(max), true);
      assert.equal(Number.isFinite(step), true);
    });
  });

  it('keeps the requested complex policy groups read-only', () => {
    assert.deepEqual(
      FUND_READ_ONLY_GROUPS.map(({ path }) => path),
      [
        'classification_rules.keywords',
        'benchmark_proxy_registry',
        'underlying_assets',
        'trading_calendar',
        'statistical_policy',
        'nav_source_policy',
      ],
    );
  });

  it('validates ranges and converts numeric inputs while preserving the full policy', () => {
    const edited = setValueAtPath(
      defaultPolicy,
      'fund_strategy_policy.strategies.enhanced.theta',
      '0.42',
    );
    assert.deepEqual(validateFundStrategyPolicy(edited, t), {});
    const payload = fundStrategyPolicyPayload(edited);
    assert.equal(
      payload.fund_strategy_policy.strategies.enhanced.theta,
      0.42,
    );
    assert.equal(payload.benchmark_proxy_registry.aliases.length, 18);
    assert.equal(payload.classification_rules.keywords.gold[0], '黄金');

    const invalid = setValueAtPath(
      edited,
      'fund_strategy_policy.strategies.enhanced.theta',
      '1.5',
    );
    assert.match(
      validateFundStrategyPolicy(invalid, t)
        ['fund_strategy_policy.strategies.enhanced.theta'],
      /NumberRangeError/,
    );
  });
});

describe('Fund strategy settings tab wiring', () => {
  const page = readFileSync(new URL('../pages/SettingsAdmin.jsx', import.meta.url), 'utf8');
  const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');

  it('renders the fund tab, grouped editors, and read-only policy cards', () => {
    assert.match(page, /\{ id: 'fund', labelKey: 'admin\.settingsFundTab' \}/);
    assert.match(page, /FUND_STRATEGY_SECTIONS\.map/);
    assert.match(page, /FUND_CLASSIFICATION_FIELDS\.map/);
    assert.match(page, /FUND_READ_ONLY_GROUPS\.map/);
  });

  it('loads a snapshot and saves the full coerced policy through the admin API', () => {
    assert.match(page, /fundStrategyAdminApi\.get\(\)/);
    assert.match(
      page,
      /fundStrategyAdminApi\.update\(\s*fundStrategyPolicyPayload\(fundPolicy\)/,
    );
    assert.match(client, /get: \(\) => api\.get\('\/admin\/fund-strategy-policy'\)/);
    assert.match(client, /update: \(payload\) => api\.put\('\/admin\/fund-strategy-policy', payload\)/);
  });
});
