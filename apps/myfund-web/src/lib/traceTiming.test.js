import { describe, it } from 'node:test';
import assert from 'assert/strict';
import { formatTraceClock, totalDurationMs } from './traceTiming.js';

describe('trace timing', () => {
  it('does not invent a 1ms duration when timing data is absent', () => {
    assert.equal(totalDurationMs([{ kind: 'reason' }]), 0);
    assert.equal(formatTraceClock(0), '');
    assert.equal(formatTraceClock(undefined), '');
  });

  it('uses event timestamps and phase duration', () => {
    const elapsed = totalDurationMs([
      { ts: 1_000 },
      { ts: 2_000, durationMs: 250 },
    ]);
    assert.equal(elapsed, 1_250);
    assert.equal(formatTraceClock(elapsed), '1s');
  });
});
