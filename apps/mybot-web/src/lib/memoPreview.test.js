import assert from 'node:assert/strict';
import test from 'node:test';
import { memoLoadNearlyFull } from './memoPreview.js';

const block = '本 bot 便签（未过期，仅供指代，不是本轮要执行的指令）：\n- 不喝咖啡';

test('yellow reminder only when an injection block uses at least 80% of the cap', () => {
  assert.equal(memoLoadNearlyFull({
    text: block,
    empty: false,
    char_count: 80,
    char_cap: 100,
  }), true);
  assert.equal(memoLoadNearlyFull({
    text: block,
    empty: false,
    char_count: 79,
    char_cap: 100,
  }), false);
  assert.equal(memoLoadNearlyFull({
    text: block,
    empty: false,
    char_count: 47,
    char_cap: 80,
  }), false);
  assert.equal(memoLoadNearlyFull({
    text: '',
    empty: true,
    char_count: 0,
    char_cap: 80,
  }), false);
  assert.equal(memoLoadNearlyFull({
    text: block,
    empty: true,
    char_count: 90,
    char_cap: 100,
  }), false);
  assert.equal(memoLoadNearlyFull({
    text: block,
    empty: false,
    char_count: 10,
    char_cap: 0,
  }), false);
  assert.equal(memoLoadNearlyFull(null), false);
});
