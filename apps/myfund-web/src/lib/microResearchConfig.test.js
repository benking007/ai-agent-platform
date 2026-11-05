import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  MICRO_RESEARCH_FIELDS,
  microResearchConfigPayload,
  microResearchFormValues,
  normalizeMicroResearchDocument,
  normalizeMicroResearchQualityDocument,
  validateMicroResearchForm,
} from './microResearchConfig.js';

const defaults = {
  max_calls: 150,
  max_repairs: 8,
  max_seconds: 3600,
  max_total_tokens: 4000000,
  max_output_tokens: 512000,
  max_context_chars: 400000,
  max_reply_tokens: 32768,
  max_tool_calls: 12,
};
const bounds = Object.fromEntries(Object.entries({
  max_calls: [1, 1000],
  max_repairs: [0, 30],
  max_seconds: [60, 14400],
  max_total_tokens: [10000, 20000000],
  max_output_tokens: [1024, 2000000],
  max_context_chars: [10000, 2000000],
  max_reply_tokens: [1024, 65536],
  max_tool_calls: [1, 32],
}).map(([key, [min, max]]) => [key, { type: 'integer', min, max }]));
const t = (key, args = {}) => `${key}:${JSON.stringify(args)}`;

describe('Micro-research admin budget', () => {
  it('accepts only the closed server visual modes independently from numeric budgets', () => {
    for (const mode of ['off', 'advisory', 'required']) {
      const document = { config: { vision_mode: mode }, defaults: { vision_mode: 'advisory' }, source: 'db' };
      assert.equal(normalizeMicroResearchQualityDocument(document), document);
    }
    assert.throws(() => normalizeMicroResearchQualityDocument({ config: { vision_mode: 'auto' }, defaults: { vision_mode: 'advisory' } }), /invalid/);
    assert.throws(() => normalizeMicroResearchQualityDocument({ config: { vision_mode: 'required' } }), /invalid/);
  });
  it('uses the server document for every field, default, and bound', () => {
    const document = { config: { ...defaults, max_calls: 200 }, defaults, bounds, source: 'db' };
    assert.equal(normalizeMicroResearchDocument(document), document);
    assert.equal(MICRO_RESEARCH_FIELDS.length, 8);
    assert.throws(() => normalizeMicroResearchDocument({ ...document, bounds: {} }), /invalid/);
    assert.throws(() => normalizeMicroResearchDocument({
      ...document, config: { ...document.config, max_calls: '200' },
    }), /invalid/);
    assert.throws(() => normalizeMicroResearchDocument({
      ...document, defaults: { ...defaults, max_reply_tokens: 100000 },
    }), /invalid/);
  });

  it('shows default time in minutes and sends integer seconds with only changed fields', () => {
    const form = microResearchFormValues(defaults);
    assert.equal(form.max_seconds, 60);
    form.max_seconds = '90.5';
    form.max_calls = '180';
    const { errors, values } = validateMicroResearchForm(form, bounds, t);
    assert.deepEqual(errors, {});
    assert.deepEqual(microResearchConfigPayload(values, defaults), {
      max_calls: 180,
      max_seconds: 5430,
    });
    assert.deepEqual(microResearchConfigPayload({ ...defaults, unknown: 1 }, defaults), {});
  });

  it('round trips every supported whole-second duration without changing its budget', () => {
    for (let seconds = bounds.max_seconds.min; seconds <= bounds.max_seconds.max; seconds += 1) {
      const config = { ...defaults, max_seconds: seconds };
      const result = validateMicroResearchForm(microResearchFormValues(config), bounds, t);
      assert.deepEqual(result.errors, {});
      assert.equal(result.values.max_seconds, seconds);
    }
  });

  it('validates live bounds and refuses blank, fractional, and invalid values', () => {
    const form = microResearchFormValues(defaults);
    const changedBounds = { ...bounds, max_calls: { type: 'integer', min: 1, max: 175 } };
    const result = validateMicroResearchForm({
      ...form,
      max_calls: '176',
      max_repairs: '',
      max_seconds: '60.001',
      max_context_chars: false,
      max_tool_calls: '2.5',
    }, changedBounds, t);
    assert.deepEqual(Object.keys(result.errors), [
      'max_calls', 'max_repairs', 'max_seconds', 'max_context_chars', 'max_tool_calls',
    ]);
    assert.match(result.errors.max_calls, /175/);
    assert.match(result.errors.max_seconds, /microResearchMinutesError/);
    assert.equal(validateMicroResearchForm({ ...form, max_repairs: '0' }, bounds, t).values.max_repairs, 0);
  });

  it('validates cumulative and per-reply budgets together before sending sparse updates', () => {
    const result = validateMicroResearchForm({
      ...microResearchFormValues(defaults),
      max_total_tokens: '10000',
      max_output_tokens: '12000',
      max_reply_tokens: '16000',
    }, bounds, t);
    assert.match(result.errors.max_output_tokens, /microResearchOutputOrderError/);
    assert.match(result.errors.max_reply_tokens, /microResearchReplyOrderError/);
  });

  it('explicitly saves every backend default even when fallback config already matches it', () => {
    const config = { ...defaults, max_calls: 200, max_seconds: 7200, max_output_tokens: 600000 };
    const { errors, values } = validateMicroResearchForm(microResearchFormValues(defaults), bounds, t);
    assert.deepEqual(errors, {});
    assert.deepEqual(microResearchConfigPayload(values, config, { restoreDefaults: true }), defaults);
    assert.deepEqual(microResearchConfigPayload({ ...values, source: 'default' }, defaults, {
      restoreDefaults: true,
    }), defaults);
  });
});
