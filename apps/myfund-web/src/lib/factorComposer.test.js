import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { applySubagentHint, getSubagentHintFragment } from './chatAnswerStream.js';
import { serializeSegments } from '../data/templates.js';
import {
  FALLBACK_FACTORS,
  composerSegmentsToText,
  filterFactorCatalog,
  getCommonFactors,
  getFactorHintFragment,
  insertFactorSegment,
  matchFactorHints,
  normalizeFactorCatalog,
  removeFactorSegment,
  textToComposerSegments,
  updateTrailingTextSegment,
} from './factorComposer.js';

describe('# factor composer helpers', () => {
  const catalog = normalizeFactorCatalog({ items: FALLBACK_FACTORS });

  it('recognizes a trailing factor fragment and returns ten common factors for bare #', () => {
    assert.equal(getFactorHintFragment('分析 #'), '');
    assert.equal(getFactorHintFragment('分析 #PE'), 'pe');
    assert.equal(getFactorHintFragment('没有触发符'), null);
    assert.equal(matchFactorHints('#', catalog).length, 10);
    assert.equal(getCommonFactors(catalog)[0].factor_key, 'earnings_to_price');
  });

  it('searches the full catalog by display name, #key, and description', () => {
    const factors = normalizeFactorCatalog({ items: [
      { factor_key: 'earnings_to_price', display_name: 'EP因子', description: '盈利收益率' },
      { factor_key: 'return_std_21d', display_name: '#波动率', description: '短期风险' },
    ] });
    assert.equal(filterFactorCatalog(factors, '#earnings').length, 1);
    assert.equal(filterFactorCatalog(factors, '波动').length, 1);
    assert.equal(filterFactorCatalog(factors, '短期风险').length, 1);
    assert.equal(factors[0].display_name, '#EP因子');
  });

  it('inserts a removable factor chip while preserving pure-text serialization', () => {
    const initial = textToComposerSegments('比较 #ep');
    const next = insertFactorSegment(initial, catalog.find((item) => item.factor_key === 'earnings_to_price'));
    assert.deepEqual(next.map((item) => item.type), ['text', 'chip', 'text']);
    assert.equal(next[1].kind, 'factor');
    assert.equal(next[1].label, '#EP因子');
    assert.equal(composerSegmentsToText(next), '比较 #EP因子 ');
    assert.equal(serializeSegments(next), '比较 #EP因子');
    assert.equal(composerSegmentsToText(removeFactorSegment(next, next[1].id)), '比较 ');
  });

  it('keeps factor chips when applying an @ subagent hint to the trailing text segment', () => {
    const withFactor = insertFactorSegment(
      textToComposerSegments('#'),
      catalog.find((item) => item.factor_key === 'earnings_to_price'),
    );
    withFactor[2].value = ' 请 @DA';
    const next = updateTrailingTextSegment(
      withFactor,
      (value) => getSubagentHintFragment(value) !== null,
      (value) => applySubagentHint(value, 'data_fetcher'),
    );
    assert.equal(next[1].kind, 'factor');
    assert.equal(composerSegmentsToText(next), '#EP因子 请 @data_fetcher ');
  });

  it('rejects malformed catalogs and filters disabled factors', () => {
    assert.throws(() => normalizeFactorCatalog({}), /Invalid factor catalog response/);
    assert.deepEqual(normalizeFactorCatalog({ items: [
      { factor_key: 'rsi', enabled: false },
      { factor_key: 'rsrs', enabled: true },
    ] }).map((item) => item.factor_key), ['rsrs']);
  });
});
