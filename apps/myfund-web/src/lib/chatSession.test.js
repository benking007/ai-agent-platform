import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  normalizeSessionId,
  resolveSendSessionId,
  shouldApplyUrlSession,
  shouldShowConversation,
  shouldSyncNewTaskSession,
} from './chatSession.js';

describe('conversation layout before history loads', () => {
  it('keeps numeric and UUID historical URLs in the conversation at the first render', () => {
    assert.equal(shouldShowConversation({ urlSessionId: '12' }), true);
    assert.equal(shouldShowConversation({ urlSessionId: '550e8400-e29b-41d4-a716-446655440000' }), true);
  });
  it('keeps new tasks and invalid URLs on the home, regardless of cached ids', () => {
    for (const urlSessionId of [null, undefined, '', 'abc', '0', '-1']) {
      assert.equal(shouldShowConversation({ urlSessionId, sessionId: 12 }), false);
    }
  });
  it('does not flash back to the home on loading, failure, empty history or retry', () => {
    for (const state of ['loading', 'error', 'empty', 'retry', 'success']) {
      assert.equal(shouldShowConversation({ urlSessionId: 12, messageCount: state === 'success' ? 2 : 0 }), true);
    }
    assert.equal(shouldShowConversation({ messageCount: 1 }), true);
    assert.equal(shouldShowConversation({ diagnosing: true }), true);
    assert.equal(shouldShowConversation(), false);
  });
  it('keeps a sidebar-reserved UUID on the home until the first message', () => {
    const urlSessionId = '550e8400-e29b-41d4-a716-446655440000';
    assert.equal(shouldShowConversation({ urlSessionId, isNewTask: true }), false);
    assert.equal(shouldShowConversation({ urlSessionId, isNewTask: true, messageCount: 1 }), true);
    assert.equal(shouldShowConversation({ urlSessionId, isNewTask: true, diagnosing: true }), true);
    assert.equal(shouldShowConversation({ urlSessionId, isNewTask: false }), true);
  });
});

describe('new-task URL synchronization', () => {
  it('writes a newly created session but never reverses explicit home navigation', () => {
    assert.equal(shouldSyncNewTaskSession({ sessionId: 12, urlSessionId: null, previousUrlSessionId: null }), true);
    assert.equal(shouldSyncNewTaskSession({ sessionId: 12, urlSessionId: null, previousUrlSessionId: 12 }), false);
    assert.equal(shouldSyncNewTaskSession({ sessionId: 12, urlSessionId: 12, previousUrlSessionId: null }), false);
    assert.equal(shouldSyncNewTaskSession({ sessionId: 12, urlSessionId: 13, previousUrlSessionId: 12 }), false);
    assert.equal(shouldSyncNewTaskSession({ sessionId: null, urlSessionId: null, previousUrlSessionId: null }), false);
  });
});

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
