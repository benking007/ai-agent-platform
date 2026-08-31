import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  normalizeSessionId,
  resolveSendSessionId,
  shouldApplyUrlSession,
} from './chatSession.js';

describe('resolveSendSessionId', () => {
  it('prefers forceSessionId over global state', () => {
    assert.equal(resolveSendSessionId(113, 112), 112);
    assert.equal(resolveSendSessionId(null, 112), 112);
    assert.equal(resolveSendSessionId(undefined, '112'), 112);
    const sid = '550e8400-e29b-41d4-a716-446655440000';
    assert.equal(resolveSendSessionId(113, sid), sid);
  });

  it('falls back to state when force is missing', () => {
    assert.equal(resolveSendSessionId(112, null), 112);
    assert.equal(resolveSendSessionId(112, undefined), 112);
    assert.equal(resolveSendSessionId('112', ''), 112);
  });

  it('returns undefined when both are missing or invalid', () => {
    assert.equal(resolveSendSessionId(null, undefined), undefined);
    assert.equal(resolveSendSessionId(0, ''), undefined);
    assert.equal(resolveSendSessionId('abc', '0'), undefined);
    assert.equal(resolveSendSessionId(-1, NaN), undefined);
  });
});

describe('normalizeSessionId', () => {
  it('coerces valid ids to positive integers', () => {
    assert.equal(normalizeSessionId(12), 12);
    assert.equal(normalizeSessionId('12'), 12);
  });

  it('keeps uuid strings', () => {
    const sid = '550e8400-e29b-41d4-a716-446655440000';
    assert.equal(normalizeSessionId(sid), sid);
    assert.equal(normalizeSessionId(sid.toUpperCase()), sid);
  });

  it('treats empty or invalid values as null', () => {
    assert.equal(normalizeSessionId(null), null);
    assert.equal(normalizeSessionId(undefined), null);
    assert.equal(normalizeSessionId(''), null);
    assert.equal(normalizeSessionId(0), null);
    assert.equal(normalizeSessionId(-3), null);
    assert.equal(normalizeSessionId('abc'), null);
  });
});

describe('shouldApplyUrlSession', () => {
  it('skips when URL is catching up to an already-set session', () => {
    assert.equal(shouldApplyUrlSession(null, null), false);
    assert.equal(shouldApplyUrlSession('88', 88), false);
    assert.equal(shouldApplyUrlSession(88, '88'), false);
  });

  it('applies when URL session actually changes', () => {
    assert.equal(shouldApplyUrlSession(null, 88), true);
    assert.equal(shouldApplyUrlSession('89', 88), true);
    assert.equal(shouldApplyUrlSession(88, null), true);
  });
});
