import { describe, it } from 'node:test';
import assert from 'assert/strict';
import {
  extractTodoItems,
  parseTodoItems,
  resolveTodoStepStates,
} from './todoPlan.js';

const PLAN = {
  kind: 'todo',
  text: '["查现价","核对比价","写结论"]',
  items: ['查现价', '核对比价', '写结论'],
};

describe('parseTodoItems / extractTodoItems', () => {
  it('reads items array and JSON text fallback', () => {
    assert.deepEqual(parseTodoItems(PLAN), ['查现价', '核对比价', '写结论']);
    assert.deepEqual(parseTodoItems({ text: '["A","B"]' }), ['A', 'B']);
    assert.deepEqual(extractTodoItems([{ kind: 'tool' }, PLAN]), PLAN.items);
  });
});

describe('resolveTodoStepStates', () => {
  it('keeps static display when no todo_step events (legacy)', () => {
    assert.deepEqual(
      resolveTodoStepStates(PLAN.items, [PLAN], { live: true }),
      ['static', 'static', 'static'],
    );
    assert.deepEqual(
      resolveTodoStepStates(PLAN.items, [PLAN, { kind: 'answer', text: 'ok' }], { live: false }),
      ['static', 'static', 'static'],
    );
  });

  it('marks index<k done, =k running, rest pending', () => {
    const events = [PLAN, { kind: 'todo_step', index: 2, total: 3 }];
    assert.deepEqual(
      resolveTodoStepStates(PLAN.items, events, { live: true }),
      ['done', 'running', 'pending'],
    );
  });

  it('marks first step running on index=1', () => {
    const events = [PLAN, { kind: 'todo_step', index: 1, total: 3 }];
    assert.deepEqual(
      resolveTodoStepStates(PLAN.items, events, { live: true }),
      ['running', 'pending', 'pending'],
    );
  });

  it('completes all steps when index=N+1', () => {
    const events = [PLAN, { kind: 'todo_step', index: 4, total: 3 }];
    assert.deepEqual(
      resolveTodoStepStates(PLAN.items, events, { live: true }),
      ['done', 'done', 'done'],
    );
  });

  it('falls back to all done on answer or stream end after progress', () => {
    const mid = [PLAN, { kind: 'todo_step', index: 1, total: 3 }];
    assert.deepEqual(
      resolveTodoStepStates(PLAN.items, [...mid, { kind: 'answer', text: '终答' }], { live: true }),
      ['done', 'done', 'done'],
    );
    assert.deepEqual(
      resolveTodoStepStates(PLAN.items, mid, { live: false }),
      ['done', 'done', 'done'],
    );
  });

  it('keeps gray/partial state when this message still has an unanswered ask', () => {
    const ask = {
      kind: 'clarification',
      question: '持有理由是什么？',
      choices: ['基本面'],
      answered: false,
    };
    assert.deepEqual(
      resolveTodoStepStates(
        PLAN.items,
        [PLAN, { kind: 'answer', text: '先确认' }, ask],
        { live: false },
      ),
      ['static', 'static', 'static'],
    );
    assert.deepEqual(
      resolveTodoStepStates(
        PLAN.items,
        [PLAN, { kind: 'todo_step', index: 1, total: 3 }, { kind: 'answer', text: '先确认' }, ask],
        { live: false },
      ),
      ['running', 'pending', 'pending'],
    );
    assert.deepEqual(
      resolveTodoStepStates(
        PLAN.items,
        [PLAN, { kind: 'todo_step', index: 4, total: 3 }, { kind: 'answer', text: '先确认' }, ask],
        { live: false },
      ),
      ['static', 'static', 'static'],
    );
  });
});
