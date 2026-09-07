import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { dictionaries } from './i18n.js';

const component = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
const styles = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');

describe('assistant trace UI contract', () => {
  it('uses flat rows without rendering params or payload details', () => {
    assert.match(component, /className={`msg-trace-row msg-trace-enter is-\$\{stepState\}`}/);
    assert.match(component, /data-trace-category=\{category\}/);
    assert.doesNotMatch(component, /trace-op-payload|opRowPayload|formatCompactParams/);
    assert.match(styles, /grid-template-columns: auto auto minmax\(0, 1fr\) auto auto/);
    assert.doesNotMatch(styles, /msg-trace-op-payload|msg-trace-op-params/);
  });

  it('keeps only live status, latest text, and elapsed time in the collapsed head', () => {
    assert.match(component, /trace-live-dot/);
    assert.match(component, /className="trace-clock"/);
    assert.doesNotMatch(component, /trace-topics|trace-counts|reasoningCount|operationCount|data-op-count/);
    assert.doesNotMatch(styles, /trace-topics|trace-counts|trace-count-pulse/);
  });

  it('animates live work subtly and disables motion when requested', () => {
    assert.match(styles, /\.trace-live-dot[\s\S]*animation: trace-live-breathe 1\.1s ease-in-out infinite/);
    assert.match(styles, /@media \(prefers-reduced-motion: reduce\)[\s\S]*\.trace-live-dot/);
  });

  it('pauses auto-follow on trace toggles and exposes paired category copy', () => {
    assert.match(component, /onInteraction\?\.\(\)/);
    assert.match(component, /autoFollowMessagesRef\.current = false/);
    for (const key of ['chat.traceReason', 'chat.traceInject', 'chat.traceToolUse']) {
      assert.equal(typeof dictionaries.zh[key], 'string');
      assert.equal(typeof dictionaries.en[key], 'string');
    }
  });
});
