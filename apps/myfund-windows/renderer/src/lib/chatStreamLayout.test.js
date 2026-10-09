import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  CURRENT_TURN_STICKY_TOP_PX,
  MESSAGE_AUTO_SCROLL_THRESHOLD_PX,
  USER_MESSAGE_COLLAPSE_LINE_THRESHOLD,
  getCurrentUserMessageIndex,
  isMessageListNearBottom,
  isUserMessageOverflowing,
} from './chatStreamLayout.js';

describe('chat stream layout', () => {
  it('keeps the pinned current turn close to the scrollport top', () => {
    assert.equal(CURRENT_TURN_STICKY_TOP_PX, 8);
  });

  it('selects only the latest user message as the current turn', () => {
    const messages = [
      { role: 'user', content: 'first' },
      { role: 'assistant', content: 'answer' },
      { role: 'user', content: 'current' },
      { role: 'assistant', content: 'streaming' },
    ];

    assert.equal(getCurrentUserMessageIndex(messages), 2);
    assert.equal(getCurrentUserMessageIndex([{ role: 'assistant' }]), -1);
  });

  it('folds only when rendered content exceeds the configured line threshold', () => {
    const lineHeight = 24;
    const thresholdHeight = lineHeight * USER_MESSAGE_COLLAPSE_LINE_THRESHOLD;

    assert.equal(isUserMessageOverflowing(thresholdHeight, lineHeight), false);
    assert.equal(isUserMessageOverflowing(thresholdHeight + 2, lineHeight), true);
    assert.equal(isUserMessageOverflowing(200, 0), false);
  });

  it('follows updates only while the message list remains near the bottom', () => {
    assert.equal(MESSAGE_AUTO_SCROLL_THRESHOLD_PX, 96);
    assert.equal(isMessageListNearBottom(804, 100, 1000), true);
    assert.equal(isMessageListNearBottom(803, 100, 1000), false);
    assert.equal(isMessageListNearBottom(0, 600, 500), true);
    assert.equal(isMessageListNearBottom('bad', 100, 1000), false);
  });
});
