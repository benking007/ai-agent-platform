import assert from 'node:assert/strict';
import test from 'node:test';

import { groupLibraryByDay, libraryDayLabel, libraryHoverTime } from './libraryDays.js';

const NOW = new Date('2026-10-27T08:00:00Z');

test('library days use Asia/Shanghai labels', () => {
  assert.equal(libraryDayLabel('2026-10-27 01:00:00', NOW), '今天');
  assert.equal(libraryDayLabel('2026-10-27 16:59:07+08:00', NOW), '今天');
  assert.equal(libraryDayLabel('2026-10-26 10:00:00', NOW), '昨天');
  assert.equal(libraryDayLabel('2026-10-25 01:00:00', NOW), '2026-10-25');
  const groups = groupLibraryByDay([
    { id: 1, created_at: '2026-10-27 01:00:00' },
    { id: 2, created_at: '2026-10-26 10:00:00' },
    { id: 3, created_at: '2026-10-27 00:30:00' },
  ], NOW);
  assert.deepEqual(groups.map((group) => group.label), ['今天', '昨天']);
  assert.deepEqual(groups[0].items.map((item) => item.id), [1, 3]);
  assert.deepEqual(groups[1].items.map((item) => item.id), [2]);
});

test('library hover time uses Shanghai month, weekday, and clock', () => {
  assert.equal(libraryHoverTime('2026-10-24 09:49:00'), '10月24日周六 17:49');
  assert.equal(libraryHoverTime('2026-10-24 16:06:00'), '10月25日周日 0:06');
  assert.equal(libraryHoverTime(''), '');
});
