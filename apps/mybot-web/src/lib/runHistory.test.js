import assert from 'node:assert/strict';
import test from 'node:test';

import {
  applyLatestPage,
  beginTailFetch,
  clearRunTails,
  isCurrentTailFetch,
  mergeRunRecord,
  prependOlderPage,
  readRunTail,
  reduceRunHistory,
  scrollAnchorAfterPrepend,
  shouldRequestOlderPage,
  writeRunTail,
} from './runHistory.js';

test('latest page replaces the tail until the user pages older', () => {
  const applied = applyLatestPage(
    [{ id: 8, answer: 'old' }, { id: 9 }, { id: 10 }],
    [{ id: 9, answer: 'new' }, { id: 10 }, { id: 11 }],
    true,
  );
  assert.deepEqual(applied.runs.map((run) => run.id), [9, 10, 11]);
  assert.equal(applied.runs[0].answer, 'new');
  assert.equal(applied.hasMore, true);
  assert.equal(applied.pagedOlder, false);
});

test('latest page merges when older history is loaded or in flight', () => {
  const applied = applyLatestPage(
    [{ id: 5 }, { id: 8, answer: 'old' }, { id: 9 }, { id: 10 }],
    [{ id: 9, answer: 'new' }, { id: 10 }, { id: 11 }],
    true,
    { preserveOlder: true },
  );
  assert.deepEqual(applied.runs.map((run) => run.id), [5, 8, 9, 10, 11]);
  assert.equal(applied.runs.find((run) => run.id === 9).answer, 'new');
  assert.equal(applied.runs.find((run) => run.id === 8).answer, 'old');
  assert.equal(applied.hasMore, undefined);
  assert.equal(applied.pagedOlder, true);
});

test('a stale or empty latest page does not wipe the open thread', () => {
  const state = reduceRunHistory(
    {
      runs: [
        { id: 2, status: 'succeeded', answer: '我是选股专家' },
        { id: 3, status: 'running', user_message: '你有什么技能？', answer: '' },
      ],
      hasMore: true,
      botId: '4',
    },
    {
      type: 'latest',
      botId: '4',
      runs: [{ id: 2, status: 'succeeded', answer: '我是选股专家' }],
      hasMore: false,
    },
  );
  assert.deepEqual(state.runs.map((run) => run.id), [2, 3]);
  assert.equal(state.runs[1].user_message, '你有什么技能？');
  assert.equal(state.runs[1].status, 'running');
  assert.equal(state.hasMore, true);

  const wiped = applyLatestPage(
    [{ id: 2, status: 'succeeded', answer: '我是选股专家' }],
    [],
    false,
  );
  assert.equal(wiped.runs.length, 1);
  assert.equal(wiped.runs[0].answer, '我是选股专家');
  assert.equal(wiped.retainHasMore, true);
});

test('latest page does not regress a settled answer or drop an in-flight run', () => {
  const regressed = applyLatestPage(
    [
      { id: 2, status: 'succeeded', answer: '我是选股专家' },
      { id: 3, status: 'succeeded', user_message: '你有什么技能？', answer: '技能列表' },
    ],
    [
      { id: 2, status: 'succeeded', answer: '我是选股专家' },
      { id: 3, status: 'running', user_message: '你有什么技能？', answer: '' },
      { id: 4, status: 'running', user_message: '下一句', answer: '' },
    ],
    false,
  );
  assert.deepEqual(regressed.runs.map((run) => run.id), [2, 3, 4]);
  assert.equal(regressed.runs[1].status, 'succeeded');
  assert.equal(regressed.runs[1].answer, '技能列表');
  assert.equal(regressed.runs[2].user_message, '下一句');

  const kept = applyLatestPage(
    [
      { id: 2, status: 'succeeded', answer: '简介' },
      { id: 3, status: 'running', user_message: '你有什么技能？', answer: '' },
    ],
    [
      { id: 2, status: 'succeeded', answer: '简介' },
      { id: 4, status: 'running', user_message: '别的', answer: '' },
    ],
    true,
  );
  assert.deepEqual(kept.runs.map((run) => run.id), [2, 3, 4]);
  assert.equal(kept.runs.find((run) => run.id === 3).user_message, '你有什么技能？');
  assert.equal(kept.hasMore, true);

  const blanked = mergeRunRecord(
    { id: 3, status: 'running', user_message: '你有什么技能？', answer: '' },
    { id: 3, status: 'running', user_message: '', answer: '' },
  );
  assert.equal(blanked.user_message, '你有什么技能？');
  assert.equal(blanked.status, 'running');
});

test('older pages prepend without dropping or reordering the tail', () => {
  const merged = prependOlderPage(
    [{ id: 8, answer: 'tail' }, { id: 9 }, { id: 10 }],
    [{ id: 5 }, { id: 6 }, { id: 7 }, { id: 8, answer: 'stale' }],
  );
  assert.deepEqual(merged.map((run) => run.id), [5, 6, 7, 8, 9, 10]);
  assert.equal(merged.find((run) => run.id === 8).answer, 'tail');
});

test('history reducer paints cache, refreshes the tail, then keeps prepended pages', () => {
  let state = reduceRunHistory(undefined, {
    type: 'reset',
    botId: 4,
    runs: [{ id: 8 }, { id: 9 }, { id: 10 }],
    hasMore: true,
  });
  state = reduceRunHistory(state, {
    type: 'latest',
    botId: 4,
    runs: [{ id: 9, answer: 'fresh' }, { id: 10 }, { id: 11 }],
    hasMore: true,
  });
  assert.deepEqual(state.runs.map((run) => run.id), [9, 10, 11]);
  assert.equal(state.hasMore, true);

  state = reduceRunHistory(state, {
    type: 'older',
    botId: 4,
    runs: [{ id: 6 }, { id: 7 }, { id: 8 }],
    hasMore: false,
  });
  assert.deepEqual(state.runs.map((run) => run.id), [6, 7, 8, 9, 10, 11]);
  assert.equal(state.hasMore, false);

  state = reduceRunHistory(state, {
    type: 'latest',
    botId: 4,
    runs: [{ id: 10, answer: 'done' }, { id: 11 }, { id: 12 }],
    hasMore: true,
    preserveOlder: true,
  });
  assert.deepEqual(state.runs.map((run) => run.id), [6, 7, 8, 9, 10, 11, 12]);
  assert.equal(state.runs.find((run) => run.id === 10).answer, 'done');
  assert.equal(state.hasMore, false);
  assert.equal(state.botId, '4');
});

test('a stale latest page from another bot does not clobber the open thread', () => {
  const state = reduceRunHistory(
    { runs: [{ id: 3 }], hasMore: false, botId: '9' },
    { type: 'latest', botId: '4', runs: [{ id: 1 }], hasMore: true },
  );
  assert.deepEqual(state.runs.map((run) => run.id), [3]);
  assert.equal(state.botId, '9');
});

test('scroll-up near the top asks for the next older page', () => {
  assert.equal(shouldRequestOlderPage({
    scrollTop: 20,
    previousTop: 80,
    hasMore: true,
  }), true);
  assert.equal(shouldRequestOlderPage({
    scrollTop: 400,
    previousTop: 480,
    hasMore: true,
  }), false);
  assert.equal(shouldRequestOlderPage({
    scrollTop: 10,
    previousTop: 0,
    hasMore: true,
  }), false);
  assert.equal(shouldRequestOlderPage({
    scrollTop: 0,
    previousTop: 40,
    hasMore: false,
  }), false);
  assert.equal(shouldRequestOlderPage({
    scrollTop: 0,
    previousTop: 40,
    hasMore: true,
    loading: true,
  }), false);
});

test('prepending keeps the same message under the viewport', () => {
  assert.equal(scrollAnchorAfterPrepend({
    scrollHeight: 900,
    previousHeight: 400,
    previousTop: 12,
  }), 512);
});

test('tail cache is per bot, copied, and cleared with fetch generations', () => {
  clearRunTails();
  writeRunTail(3, {
    runs: [{ id: 1, answer: 'a' }],
    hasMore: true,
    fetchedAt: 50,
  });
  writeRunTail(4, { runs: [{ id: 9 }], hasMore: false, fetchedAt: 60 });
  const hit = readRunTail(3);
  hit.runs[0].answer = 'mutated';
  hit.runs.push({ id: 2 });
  assert.equal(readRunTail(3).runs.length, 1);
  assert.equal(readRunTail(3).runs[0].answer, 'a');
  assert.equal(readRunTail(3).hasMore, true);
  assert.equal(readRunTail(3).fetchedAt, 50);
  assert.equal(readRunTail(4).runs[0].id, 9);
  assert.equal(readRunTail(5), null);

  const first = beginTailFetch(3);
  const second = beginTailFetch(3);
  const other = beginTailFetch(4);
  assert.equal(isCurrentTailFetch(3, first), false);
  assert.equal(isCurrentTailFetch(3, second), true);
  assert.equal(isCurrentTailFetch(4, other), true);

  clearRunTails();
  assert.equal(readRunTail(3), null);
  assert.equal(isCurrentTailFetch(3, second), false);
});

test('upsert keeps an optimistic wake run until the latest page replaces it', () => {
  let state = reduceRunHistory(undefined, {
    type: 'reset',
    botId: 4,
    runs: [{ id: 8, status: 'succeeded' }],
    hasMore: false,
  });
  state = reduceRunHistory(state, {
    type: 'upsert',
    botId: 4,
    run: { id: 9, status: 'running', origin: 'wake', user_message: '', answer: '' },
  });
  assert.deepEqual(state.runs.map((run) => run.id), [8, 9]);
  assert.equal(state.runs[1].origin, 'wake');
  state = reduceRunHistory(state, {
    type: 'upsert',
    botId: 4,
    run: { id: 9, status: 'running', origin: 'wake', user_message: '喝水', answer: '' },
  });
  assert.equal(state.runs.filter((run) => run.id === 9).length, 1);
  assert.equal(state.runs.find((run) => run.id === 9).user_message, '喝水');
  const foreign = reduceRunHistory(state, {
    type: 'upsert',
    botId: 5,
    run: { id: 1, status: 'running' },
  });
  assert.equal(foreign, state);
});
