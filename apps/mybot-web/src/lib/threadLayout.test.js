import assert from 'node:assert/strict';
import test from 'node:test';

import {
  STREAM_STICK_PX,
  applyRelayedWheelDelta,
  isStreamNearBottom,
  shouldPinThreadEnd,
  shouldShowScrollToBottom,
} from './threadLayout.js';

test('empty hero stays centered', () => {
  assert.equal(shouldPinThreadEnd({ itemCount: 0 }), false);
  assert.equal(shouldPinThreadEnd({ itemCount: 0, fromEmpty: true }), false);
  assert.equal(shouldPinThreadEnd({ itemCount: 0, hadHistory: true }), false);
});

test('first send in an empty chat keeps the hero slot until the thread overflows', () => {
  assert.equal(shouldPinThreadEnd({
    itemCount: 2,
    fromEmpty: true,
    hadHistory: false,
    overflows: false,
  }), false);
  assert.equal(shouldPinThreadEnd({
    itemCount: 3,
    fromEmpty: true,
    overflows: true,
  }), true);
});

test('a thread that already has history stays bottom-aligned', () => {
  assert.equal(shouldPinThreadEnd({
    itemCount: 2,
    fromEmpty: false,
    hadHistory: true,
    overflows: false,
  }), true);
  assert.equal(shouldPinThreadEnd({
    itemCount: 4,
    fromEmpty: true,
    hadHistory: true,
    overflows: false,
  }), true);
});

test('messages that did not start from the empty hero pin to the end', () => {
  assert.equal(shouldPinThreadEnd({ itemCount: 2 }), true);
});

test('scroll-to-bottom shows only when the thread overflows and leaves the stick zone', () => {
  assert.equal(STREAM_STICK_PX, 96);
  const metrics = (scrollTop, clientHeight, scrollHeight) => ({
    scrollTop,
    clientHeight,
    scrollHeight,
  });
  // 距离正好 96 不算贴底（和原来的 `< 96` 一致）；95 以内继续贴底。
  assert.equal(isStreamNearBottom(metrics(704, 200, 1000)), false);
  assert.equal(isStreamNearBottom(metrics(705, 200, 1000)), true);
  assert.equal(isStreamNearBottom(metrics(0, 600, 500)), true);
  assert.equal(isStreamNearBottom(metrics('bad', 200, 1000)), false);
  assert.equal(shouldShowScrollToBottom(metrics(0, 600, 500)), false);
  assert.equal(shouldShowScrollToBottom(metrics(0, 400, 1000)), true);
  assert.equal(shouldShowScrollToBottom(metrics(900, 100, 1000)), false);
  assert.equal(shouldShowScrollToBottom(metrics(704, 200, 1000)), true);
  assert.equal(shouldShowScrollToBottom(metrics(705, 200, 1000)), false);
  assert.equal(shouldShowScrollToBottom(metrics('bad', 100, 1000)), false);
});

test('wheel relay applies stream delta and respects scroll edges', () => {
  const stream = { scrollTop: 100, clientHeight: 200, scrollHeight: 800 };
  assert.equal(applyRelayedWheelDelta(stream, 40), true);
  assert.equal(stream.scrollTop, 140);
  stream.scrollTop = 0;
  assert.equal(applyRelayedWheelDelta(stream, -20), false);
  assert.equal(stream.scrollTop, 0);
  stream.scrollTop = 600;
  assert.equal(applyRelayedWheelDelta(stream, 40), false);
  assert.equal(stream.scrollTop, 600);
  assert.equal(applyRelayedWheelDelta({ scrollTop: 0, clientHeight: 400, scrollHeight: 400 }, 10), false);
});
