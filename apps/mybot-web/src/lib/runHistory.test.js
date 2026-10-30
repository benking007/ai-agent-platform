import assert from 'node:assert/strict';
import test from 'node:test';

import {
  applyLatestPage,
  beginTailFetch,
  clearRunTails,
  createRunPageCoordinator,
  forgetRunTail,
  isCurrentTailFetch,
  mergeRunRecord,
  prependOlderPage,
  readRunTail,
  reduceRunHistory,
  scrollAnchorAfterPrepend,
  shouldRequestOlderPage,
  writeRunTail,
} from './runHistory.js';

test('deleting a bot forgets its transcript and invalidates pending loads without clearing other bots', () => {
  clearRunTails();
  writeRunTail('deleted', { runs: [{ id: 1, answer: 'private' }] });
  writeRunTail('kept', { runs: [{ id: 2, answer: 'keep' }] });
  const pending = beginTailFetch('deleted');
  forgetRunTail('deleted');
  assert.equal(readRunTail('deleted'), null);
  assert.equal(isCurrentTailFetch('deleted', pending), false);
  assert.equal(readRunTail('kept').runs[0].answer, 'keep');
  clearRunTails();
});

function deferredPage() {
  let resolve;
  let reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

test('slow history response survives repeated polling and event refreshes', async () => {
  clearRunTails();
  const coordinator = createRunPageCoordinator();
  const page = deferredPage();
  let requests = 0;
  let applied = 0;
  const load = async () => {
    requests += 1;
    const token = beginTailFetch('slow');
    const runs = await page.promise;
    if (isCurrentTailFetch('slow', token)) {
      writeRunTail('slow', { runs, hasMore: false });
      applied += 1;
    }
    return runs;
  };
  const first = coordinator.run('slow:1', load);
  await Promise.resolve(); // request is in flight at each subsequent poll tick
  const polls = Array.from({ length: 5 }, () => coordinator.run('slow:1', load));
  assert.equal(requests, 1);
  page.resolve([{ id: 9, status: 'succeeded', answer: 'finished' }]);
  await Promise.all([first, ...polls]);
  assert.equal(applied, 1);
  assert.equal(readRunTail('slow').runs[0].answer, 'finished');
  await coordinator.run('slow:1', load);
  assert.equal(requests, 2); // a settled request does not block the next refresh
});

test('history request errors release the single-flight slot', async () => {
  const coordinator = createRunPageCoordinator();
  await assert.rejects(coordinator.run('1:1', async () => { throw new Error('offline'); }), /offline/);
  assert.deepEqual(await coordinator.run('1:1', async () => [{ id: 2 }]), [{ id: 2 }]);
});

test('switching bot or returning in a new view generation starts an independent page', async () => {
  const coordinator = createRunPageCoordinator();
  const first = deferredPage();
  const old = coordinator.run('1:1', () => first.promise);
  const other = coordinator.run('2:2', async () => 'B');
  const returned = coordinator.run('1:3', async () => 'fresh A');
  assert.equal(await other, 'B');
  assert.equal(await returned, 'fresh A');
  first.resolve('old A');
  assert.equal(await old, 'old A');
});

test('the last cancelled subscriber aborts the request and cannot evict its replacement', async () => {
  const coordinator = createRunPageCoordinator();
  const controller = new AbortController();
  const first = deferredPage();
  const second = deferredPage();
  let oldSignal;
  const old = coordinator.run('1:1', (signal) => { oldSignal = signal; return first.promise; }, { signal: controller.signal });
  await Promise.resolve();
  const rejected = assert.rejects(old, { name: 'AbortError' });
  controller.abort();
  assert.equal(oldSignal.aborted, true);
  const replacement = coordinator.run('1:1', () => second.promise);
  first.resolve('old');
  await rejected;
  const joined = coordinator.run('1:1', () => assert.fail('replacement must stay in flight'));
  second.resolve('new');
  assert.equal(await replacement, 'new');
  assert.equal(await joined, 'new');
});

function fakeClock() {
  let nextId = 0;
  let now = 0;
  const timers = new Map();
  return {
    setTimer(callback, delay) {
      const id = ++nextId;
      timers.set(id, { callback, at: now + delay });
      return id;
    },
    clearTimer(id) { timers.delete(id); },
    advance(ms) {
      now += ms;
      for (const [id, timer] of [...timers]) {
        if (timer.at > now) continue;
        timers.delete(id);
        timer.callback();
      }
    },
    pending() { return timers.size; },
  };
}

test('a permanently hung poll with no caller signal times out and permits a fresh retry', async () => {
  const clock = fakeClock();
  const coordinator = createRunPageCoordinator({ ...clock, timeoutMs: 45_000 });
  let requestSignal;
  const hung = coordinator.run('1:1', (signal) => {
    requestSignal = signal;
    return new Promise(() => {}); // deliberately ignores abort, as a hung transport could
  });
  const joined = coordinator.run('1:1', () => assert.fail('must reuse the live poll'));
  const rejected = [hung, joined].map((promise) => assert.rejects(promise, (error) => (
    error.name === 'TimeoutError' && error.recoverableNetwork === true
  )));
  await Promise.resolve();
  clock.advance(44_999);
  assert.equal(requestSignal.aborted, false);
  clock.advance(1);
  await Promise.all(rejected);
  assert.equal(requestSignal.aborted, true);
  assert.equal(clock.pending(), 0);
  assert.equal(await coordinator.run('1:1', async () => 'retry finished'), 'retry finished');
  assert.equal(clock.pending(), 0);
});

test('cancelling a joined retry rejects it immediately without cancelling the active poll', async () => {
  const coordinator = createRunPageCoordinator();
  const page = deferredPage();
  let requestSignal;
  const poll = coordinator.run('1:1', (signal) => { requestSignal = signal; return page.promise; });
  const retryController = new AbortController();
  const joinedRetry = coordinator.run('1:1', () => assert.fail('must not start a second fetch'), {
    signal: retryController.signal,
  });
  await Promise.resolve();
  const cancelled = assert.rejects(joinedRetry, /retry stopped/);
  retryController.abort(new Error('retry stopped'));
  await cancelled; // does not need the underlying fetch to settle
  assert.equal(requestSignal.aborted, false);
  page.resolve('page loaded');
  assert.equal(await poll, 'page loaded');
});

test('cancelling the first caller does not abort another subscriber of the shared request', async () => {
  const coordinator = createRunPageCoordinator();
  const page = deferredPage();
  const firstController = new AbortController();
  let requestSignal;
  const first = coordinator.run('1:1', (signal) => { requestSignal = signal; return page.promise; }, {
    signal: firstController.signal,
  });
  const another = coordinator.run('1:1', () => assert.fail('must share the request'));
  await Promise.resolve();
  const cancelled = assert.rejects(first, { name: 'AbortError' });
  firstController.abort();
  await cancelled;
  assert.equal(requestSignal.aborted, false);
  page.resolve('shared page');
  assert.equal(await another, 'shared page');
});

test('an already cancelled caller cannot start a request or timer', async () => {
  const clock = fakeClock();
  const coordinator = createRunPageCoordinator(clock);
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(coordinator.run('1:1', () => assert.fail('must not load'), {
    signal: controller.signal,
  }), { name: 'AbortError' });
  assert.equal(clock.pending(), 0);
});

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
