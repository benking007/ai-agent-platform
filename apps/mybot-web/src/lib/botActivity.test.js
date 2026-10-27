import assert from 'node:assert/strict';
import test from 'node:test';

import {
  clearBusy,
  clearUnread,
  emptyBotActivity,
  isBotBusy,
  isBotUnread,
  isRailBusy,
  noteEventCursor,
  optimisticRunFromStarted,
  planDeferredFollow,
  planRunStartedFollow,
  reduceBotActivity,
  shouldApplySendLive,
  shouldSignalBrowserNotification,
} from './botActivity.js';

function start(botId, runId, source = 'schedule') {
  return {
    kind: 'run_started',
    bot_id: botId,
    run_id: runId,
    source,
    created_at: '2026-10-27 09:00:00',
    status: 'running',
  };
}

function finish(botId, runId, status = 'succeeded') {
  return { kind: 'run_finished', bot_id: botId, run_id: runId, status };
}

test('two bots stay busy together and a finish only dots the idle one', () => {
  let state = emptyBotActivity();
  state = reduceBotActivity(state, start(1, 10), { focusBotId: '1' });
  state = reduceBotActivity(state, start(2, 11), { focusBotId: '1' });
  assert.equal(isBotBusy(state, 1), true);
  assert.equal(isBotBusy(state, 2), true);
  assert.equal(isBotUnread(state, 2), false);

  state = reduceBotActivity(state, finish(2, 11), { focusBotId: '1' });
  assert.equal(isBotBusy(state, 1), true);
  assert.equal(isBotBusy(state, 2), false);
  assert.equal(isBotUnread(state, 2), true);
  assert.equal(isBotUnread(state, 1), false);

  state = clearUnread(state, 2);
  assert.equal(isBotUnread(state, 2), false);
  assert.equal(isBotBusy(state, 1), true);
  state = reduceBotActivity(state, finish(2, 11), { focusBotId: '1' });
  assert.equal(isBotUnread(state, 2), false);
});

test('a bot with another open run stays busy and still gets an unread dot', () => {
  let state = reduceBotActivity(emptyBotActivity(), start(2, 11));
  state = reduceBotActivity(state, start(2, 12));
  state = reduceBotActivity(state, finish(2, 11), { focusBotId: '1' });
  assert.equal(isBotBusy(state, 2), true);
  assert.equal(isBotUnread(state, 2), true);
  state = reduceBotActivity(state, finish(2, 12), { focusBotId: '2' });
  assert.equal(isBotBusy(state, 2), false);
  assert.equal(isBotUnread(state, 2), true);
});

test('duplicate started is a no-op and a focused finish does not unread', () => {
  let state = reduceBotActivity(emptyBotActivity(), start(4, 8), { focusBotId: 4 });
  const again = reduceBotActivity(state, start(4, 8), { focusBotId: 4 });
  assert.equal(again, state);
  state = reduceBotActivity(state, finish(4, 8, 'failed'), { focusBotId: 4 });
  assert.equal(isBotBusy(state, 4), false);
  assert.equal(isBotUnread(state, 4), false);
});

test('gap reseed restores busy without treating ping as activity', () => {
  let state = reduceBotActivity(emptyBotActivity(), start(3, 30));
  state = clearBusy(state);
  assert.equal(isBotBusy(state, 3), false);
  state = reduceBotActivity(state, start(3, 30));
  assert.equal(isBotBusy(state, 3), true);
  const pinged = reduceBotActivity(state, { kind: 'ping', bot_id: 0, seq: 9 });
  assert.equal(pinged, state);
});

test('a restarted server cursor pulls the resume point back', () => {
  assert.deepEqual(noteEventCursor(40, { gap: true, cursor: 0 }), {
    after: 0,
    resetBusy: true,
  });
  assert.deepEqual(noteEventCursor(4, { gap: true, cursor: 20 }), {
    after: 4,
    resetBusy: true,
  });
  assert.deepEqual(noteEventCursor(4, { gap: false, cursor: 9 }), {
    after: 4,
    resetBusy: false,
  });
});

test('local send keeps the open avatar busy before the event arrives', () => {
  const state = emptyBotActivity();
  assert.equal(isRailBusy(state, 7, 7), true);
  assert.equal(isRailBusy(state, 8, 7), false);
});

test('current bot follows a new wake run and ignores one already streaming', () => {
  const wake = start(5, 50, 'wake');
  const idle = planRunStartedFollow({
    focusBotId: 5,
    event: wake,
    live: null,
    knownRunIds: [],
  });
  assert.equal(idle.follow, true);
  assert.equal(idle.insert, true);
  assert.equal(idle.defer, false);
  assert.equal(optimisticRunFromStarted(wake).origin, 'wake');
  assert.equal(optimisticRunFromStarted(wake).status, 'running');
  assert.equal(optimisticRunFromStarted(wake).user_message, '');

  const same = planRunStartedFollow({
    focusBotId: '5',
    event: wake,
    live: { runId: 50, done: false },
    knownRunIds: [50],
  });
  assert.equal(same.follow, false);
  assert.equal(same.defer, false);
  assert.equal(same.insert, false);

  const other = planRunStartedFollow({
    focusBotId: 5,
    event: start(5, 51, 'schedule'),
    live: { runId: 50, done: false },
    knownRunIds: [50],
  });
  assert.equal(other.follow, false);
  assert.equal(other.defer, true);
  assert.equal(other.insert, true);

  const elsewhere = planRunStartedFollow({
    focusBotId: 5,
    event: start(6, 60, 'schedule'),
    live: null,
  });
  assert.equal(elsewhere.follow, false);
  assert.equal(elsewhere.insert, false);

  const message = planRunStartedFollow({
    focusBotId: 5,
    event: start(5, 52, 'message'),
    live: null,
    knownRunIds: [],
  });
  assert.equal(message.follow, true);
  assert.equal(message.insert, false);
});

test('send result and deferred follow stay on the bot that started them', () => {
  assert.equal(shouldApplySendLive({ sentBotId: '1', focusBotId: '1', runId: 42 }), true);
  assert.equal(shouldApplySendLive({ sentBotId: 1, focusBotId: '1', runId: 42 }), true);
  assert.equal(shouldApplySendLive({ sentBotId: '1', focusBotId: '2', runId: 42 }), false);
  assert.equal(shouldApplySendLive({ sentBotId: '1', focusBotId: '1', runId: 0 }), false);
  assert.equal(shouldApplySendLive({ sentBotId: '1', focusBotId: '', runId: 42 }), false);

  const waiting = planDeferredFollow({
    deferred: { botId: '1', runId: 10 },
    focusBotId: '1',
    live: { runId: 9, botId: '1', done: false },
  });
  assert.equal(waiting.attach, false);
  assert.equal(waiting.drop, false);

  const ready = planDeferredFollow({
    deferred: { botId: '1', runId: 10 },
    focusBotId: '1',
    live: { runId: 9, botId: '1', done: true },
  });
  assert.equal(ready.attach, true);
  assert.equal(ready.drop, true);
  assert.equal(ready.runId, 10);

  const switched = planDeferredFollow({
    deferred: { botId: '1', runId: 10 },
    focusBotId: '2',
    live: null,
  });
  assert.equal(switched.attach, false);
  assert.equal(switched.drop, true);

  const idleWake = planRunStartedFollow({
    focusBotId: 2,
    event: start(2, 70, 'wake'),
    live: null,
    knownRunIds: [],
  });
  assert.equal(idleWake.follow, true);
  assert.equal(idleWake.defer, false);
});

test('browser notification stays off unless hidden, granted, and not the open bot', () => {
  const event = finish(2, 11);
  assert.equal(shouldSignalBrowserNotification(event, {
    hidden: true,
    permission: 'granted',
    focusBotId: 1,
  }), true);
  assert.equal(shouldSignalBrowserNotification(event, {
    hidden: false,
    permission: 'granted',
    focusBotId: 1,
  }), false);
  assert.equal(shouldSignalBrowserNotification(event, {
    hidden: true,
    permission: 'default',
    focusBotId: 1,
  }), false);
  assert.equal(shouldSignalBrowserNotification(event, {
    hidden: true,
    permission: 'granted',
    focusBotId: 2,
  }), false);
  assert.equal(shouldSignalBrowserNotification(start(2, 11), {
    hidden: true,
    permission: 'granted',
    focusBotId: 1,
  }), false);
});
