import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  AUTO_TIMEZONE,
  COMMON_TIMEZONES,
  CUSTOM_TIMEZONE,
  formatBeijingTime,
  formatUserTime,
  resolveUserTimezone,
  timezoneChoiceFor,
  timezoneFromUser,
} from './time.js';

describe('Timezone preferences', () => {
  it('maps empty choices to automatic detection', () => {
    assert.equal(timezoneChoiceFor(''), AUTO_TIMEZONE);
  });

  it('keeps common timezone choices', () => {
    assert.equal(timezoneChoiceFor('Asia/Shanghai'), 'Asia/Shanghai');
    assert.ok(COMMON_TIMEZONES.includes('Asia/Shanghai'));
  });

  it('maps custom timezone choices to manual input', () => {
    assert.equal(timezoneChoiceFor('Custom/Zone'), CUSTOM_TIMEZONE);
  });

  it('reads a non-empty timezone from the user preferences', () => {
    assert.equal(timezoneFromUser({ preferences: { timezone: 'Asia/Tokyo' } }), 'Asia/Tokyo');
  });

  it('returns an empty timezone when preferences are missing', () => {
    assert.equal(timezoneFromUser({}), '');
  });
});

describe('Beijing time formatting', () => {
  it('parses a timezone-less Beijing timestamp for compact output', () => {
    const output = formatBeijingTime('2026-09-01 09:16:00', { style: 'compact' });
    assert.match(output, /\d{4}[^\d]\d{2}[^\d]\d{2}[^\d]\d{2}:\d{2}/);
  });

  it('formats an offset timestamp as Beijing runtime time', () => {
    const output = formatBeijingTime('2026-08-27T10:05:00+08:00', { style: 'runtime' });
    assert.match(output, /^08-27 10:05$/);
  });

  it('returns an empty string for empty values', () => {
    assert.equal(formatBeijingTime(''), '');
  });

  it('does not apply a second timezone offset to ISO timestamps', () => {
    const output = formatBeijingTime('2026-08-27T10:05:00+08:00');
    assert.match(output, /10:05/);
  });
});

describe('User timezone formatting', () => {
  it('supports all existing display styles', () => {
    const value = '2026-09-01 09:16:00';
    const outputs = {
      medium: formatUserTime(value, { style: 'medium' }),
      compact: formatUserTime(value, { style: 'compact' }),
      full: formatUserTime(value, { style: 'full' }),
      runtime: formatUserTime(value, { style: 'runtime' }),
    };

    assert.match(outputs.medium, /09:16/);
    assert.match(outputs.compact, /2026[^\d]09[^\d]01[^\d]09:16/);
    assert.match(outputs.full, /2026.*09:16/);
    assert.match(outputs.runtime, /^09-01 09:16$/);
  });

  it('converts a timezone-less Beijing timestamp to New York time', () => {
    const output = formatUserTime('2026-09-01 09:16:00', {
      timezone: 'America/New_York',
      style: 'compact',
    });
    assert.match(output, /2026[^\d]08[^\d]31[^\d]21:16/);
  });

  it('falls back when the requested timezone is invalid', () => {
    assert.doesNotThrow(() => formatUserTime('2026-09-01 09:16:00', { timezone: 'Bad/Zone' }));
    assert.match(formatUserTime('2026-09-01 09:16:00', { timezone: 'Bad/Zone' }), /09:16/);
  });

  it('resolves only valid non-empty user timezones', () => {
    assert.equal(resolveUserTimezone(), 'Asia/Shanghai');
    assert.equal(resolveUserTimezone({ preferences: { timezone: '' } }), 'Asia/Shanghai');
    assert.equal(resolveUserTimezone({ preferences: { timezone: 'Bad/Zone' } }), 'Asia/Shanghai');
    assert.equal(resolveUserTimezone({ preferences: { timezone: 'America/New_York' } }), 'America/New_York');
  });
});
