import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { sessionIndicatorKind } from './sessionStatus.js';

describe('sessionIndicatorKind', () => {
  it('keeps automation sessions as hollow regardless of status', () => {
    assert.equal(sessionIndicatorKind({ is_automation: true, status: 'running' }), 'hollow');
    assert.equal(sessionIndicatorKind({ is_automation: true, status: 'done' }), 'hollow');
    assert.equal(sessionIndicatorKind({ is_automation: true, status: 'failed' }), 'hollow');
  });

  it('maps running / done / failed to status icons', () => {
    assert.equal(sessionIndicatorKind({ status: 'running' }), 'running');
    assert.equal(sessionIndicatorKind({ status: 'done' }), 'done');
    assert.equal(sessionIndicatorKind({ status: 'failed' }), 'failed');
  });

  it('maps stopped to its own kind, distinct from failed', () => {
    assert.equal(sessionIndicatorKind({ status: 'stopped' }), 'stopped');
    assert.notEqual(sessionIndicatorKind({ status: 'stopped' }), 'failed');
    assert.equal(sessionIndicatorKind({ is_automation: true, status: 'stopped' }), 'hollow');
  });

  it('falls back to the default dot when status is missing or unknown', () => {
    assert.equal(sessionIndicatorKind({}), 'dot');
    assert.equal(sessionIndicatorKind({ status: null }), 'dot');
    assert.equal(sessionIndicatorKind({ status: 'pending' }), 'dot');
    assert.equal(sessionIndicatorKind({ status: '' }), 'dot');
  });
});
