import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { claimCodeDeadline, claimCodeErrorKey, claimCodeSecondsLeft, formatClaimCodeTime } from './channelClaimCode.js';
import { dictionaries, translate } from './i18n.js';

describe('pairing code countdown and messages', () => {
  const start = Date.parse('2026-09-24T08:00:00Z');
  const data = { expires_at: '2026-09-24T08:10:00Z', expires_in: 600 };

  it('counts down from 10:00, expires at the deadline, and never becomes negative', () => {
    const deadline = claimCodeDeadline(data, start);
    assert.equal(formatClaimCodeTime(claimCodeSecondsLeft(deadline, start)), '10:00');
    assert.equal(formatClaimCodeTime(claimCodeSecondsLeft(deadline, start + 1000)), '9:59');
    assert.equal(claimCodeSecondsLeft(deadline, deadline - 1), 1);
    assert.equal(claimCodeSecondsLeft(deadline, deadline), 0);
    assert.equal(claimCodeSecondsLeft(deadline, deadline + 60000), 0);
  });

  it('accounts for response delay and elapsed time while the tab is in the background', () => {
    const deadline = claimCodeDeadline(data, start + 5000);
    assert.equal(claimCodeSecondsLeft(deadline, start + 5000), 595);
    assert.equal(claimCodeSecondsLeft(deadline, start + 605000), 0);
  });

  it('caps the lifetime using expires_in when the local clock is behind the server', () => {
    const now = start - 120000;
    assert.equal(claimCodeSecondsLeft(claimCodeDeadline(data, now), now), 600);
  });

  it('maps remaining error states to explicit messages', () => {
    assert.equal(claimCodeErrorKey({ status: 401 }), 'settings.claimCode.authRequired');
    assert.equal(claimCodeErrorKey({ status: 503 }), 'settings.claimCode.unavailable');
    assert.equal(claimCodeErrorKey({ status: 0 }), 'settings.claimCode.failed');
  });

  it('provides both languages for every pairing-code message', () => {
    const keys = Object.keys(dictionaries.zh).filter((key) => key.startsWith('settings.claimCode.'));
    assert.ok(keys.length > 0);
    for (const key of keys) assert.ok(dictionaries.en[key], `Missing English: ${key}`);
    assert.equal(translate('settings.claimCode.remaining', { time: '10:00' }, 'zh'), '剩余有效期：10:00');
  });
});
