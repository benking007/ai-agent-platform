import assert from 'node:assert/strict';
import test from 'node:test';
import { QUOTE_REFRESH_MS, startQuotePolling } from './quotePolling.js';

function environment() {
  const events = new EventTarget();
  const visibility = new EventTarget();
  visibility.visibilityState = 'visible';
  let tick, interval, cleared = false;
  const clock = {
    setInterval(fn, ms) { tick = fn; interval = ms; return 1; },
    clearInterval(id) { assert.equal(id, 1); cleared = true; },
  };
  return { events, visibility, clock, tick: () => tick(), interval: () => interval, cleared: () => cleared };
}
const settle = () => new Promise((resolve) => setImmediate(resolve));

test('quotes load immediately and every 15 seconds without overlapping slow requests', async () => {
  const env = environment();
  let calls = 0, complete;
  const stop = startQuotePolling(() => { calls++; return new Promise((resolve) => { complete = resolve; }); }, env);
  assert.equal(calls, 1);
  assert.equal(env.interval(), 15_000);
  assert.equal(QUOTE_REFRESH_MS, 15_000);
  await env.tick();
  env.events.dispatchEvent(new Event('focus'));
  assert.equal(calls, 1);
  complete(); await settle();
  void env.tick();
  assert.equal(calls, 2);
  complete(); stop();
});

test('hidden views pause; returning to the page or reconnecting refreshes immediately', async () => {
  const env = environment();
  env.visibility.visibilityState = 'hidden';
  let calls = 0;
  const stop = startQuotePolling(async () => { calls++; }, env);
  await env.tick();
  assert.equal(calls, 0);
  env.visibility.visibilityState = 'visible';
  env.visibility.dispatchEvent(new Event('visibilitychange'));
  await settle(); assert.equal(calls, 1);
  env.events.dispatchEvent(new Event('online'));
  await settle(); assert.equal(calls, 2);
  stop();
});

test('errors do not stop future refreshes and disposal aborts and detaches all triggers', async () => {
  const env = environment();
  let calls = 0, signal;
  const errors = [];
  const stop = startQuotePolling(async (nextSignal) => {
    signal = nextSignal;
    if (++calls === 1) throw new Error('offline');
    return new Promise(() => {});
  }, { ...env, onError: (error) => errors.push(error.message) });
  await settle();
  assert.deepEqual(errors, ['offline']);
  void env.tick();
  assert.equal(calls, 2);
  stop();
  assert.equal(signal.aborted, true);
  assert.equal(env.cleared(), true);
  env.events.dispatchEvent(new Event('focus'));
  env.events.dispatchEvent(new Event('online'));
  env.visibility.dispatchEvent(new Event('visibilitychange'));
  await env.tick();
  assert.equal(calls, 2);
});
