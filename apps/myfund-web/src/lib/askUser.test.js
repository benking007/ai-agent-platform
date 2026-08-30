import { describe, it } from 'node:test';
import assert from 'assert/strict';
import {
  extractAskUser,
  extractAskUserFromEvents,
  isAskUserAnswered,
  mergeAskUser,
} from './askUser.js';

const Q1 = {
  kind: 'clarification',
  question: '目标事件是什么？',
  choices: ['下一次财报', '「未设定」'],
  allow_custom: true,
  answered: true,
};

const Q2_FIELD = {
  question: '持有理由是什么？',
  choices: ['基本面', '「未设定」'],
  allow_custom: true,
  answered: true,
};

const Q2_EVENT = {
  kind: 'clarification',
  question: '持有理由是什么？',
  choices: ['基本面', '「未设定」'],
  allow_custom: true,
  answered: false,
};

describe('extractAskUser / isAskUserAnswered', () => {
  it('reads per-message events and ignores a leaked session-level field', () => {
    const msg = { role: 'assistant', ask_user: Q2_FIELD, events: [Q2_EVENT] };
    const clar = extractAskUser(msg);
    assert.equal(clar.question, '持有理由是什么？');
    assert.equal(clar.answered, false);
    assert.equal(isAskUserAnswered(msg, []), false);
  });

  it('does not treat session-level answered as answered when events are absent', () => {
    const msg = { role: 'assistant', ask_user: { ...Q2_FIELD, answered: true }, events: [] };
    assert.equal(extractAskUser(msg).answered, true);
    assert.equal(isAskUserAnswered(msg, []), false);
  });

  it('marks answered only when a later user message exists', () => {
    const msg = { role: 'assistant', events: [{ ...Q2_EVENT, answered: false }] };
    assert.equal(isAskUserAnswered(msg, []), false);
    assert.equal(isAskUserAnswered(msg, [{ role: 'user', content: '基本面' }]), true);
  });

  it('keeps first-card answered from its own events even if second card follows', () => {
    const first = { role: 'assistant', events: [Q1] };
    assert.equal(extractAskUserFromEvents(first).answered, true);
    assert.equal(isAskUserAnswered(first, [{ role: 'user', content: '下一次财报' }]), true);
  });

  it('prefers this message events when status field has a different question', () => {
    const msg = {
      role: 'assistant',
      ask_user: { question: '目标事件是什么？', answered: true, choices: [] },
      events: [Q2_EVENT],
    };
    const clar = extractAskUser(msg);
    assert.equal(clar.question, '持有理由是什么？');
    assert.equal(clar.answered, false);
  });
});

describe('mergeAskUser', () => {
  it('does not paste a previous answered question onto a new message', () => {
    const message = { events: [Q2_EVENT], ask_user: { ...Q2_FIELD, answered: false } };
    const merged = mergeAskUser({ question: '目标事件是什么？', answered: true, choices: ['x'] }, message);
    assert.equal(merged.question, '持有理由是什么？');
    assert.equal(merged.answered, false);
  });

  it('never promotes session-level answered onto a field-only new card', () => {
    const merged = mergeAskUser(Q2_FIELD, { events: [] });
    assert.equal(merged.question, '持有理由是什么？');
    assert.equal(merged.answered, false);
  });
});
