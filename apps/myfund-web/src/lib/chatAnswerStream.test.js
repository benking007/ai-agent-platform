import { describe, it } from 'node:test';
import assert from 'assert/strict';
import { readFileSync } from 'node:fs';
import {
  answerFromDeltaEvents,
  applySubagentHint,
  matchSubagentHints,
  nextTypewriterText,
} from './chatAnswerStream.js';

describe('chat answer delta stream', () => {
  it('appends ordered deltas once and honors generation resets', () => {
    const events = [
      { seq: 1, kind: 'answer_delta', text: '旧稿' },
      { seq: 1, kind: 'answer_delta', text: '旧稿' },
      { seq: 2, kind: 'answer_reset', text: '', generation: 2 },
      { seq: 3, kind: 'answer_delta', text: '最终' },
      { seq: 4, kind: 'answer_delta', text: '正文' },
    ];
    assert.equal(answerFromDeltaEvents(events), '最终正文');
  });

  it('advances smoothly and restarts when the server resets the target', () => {
    assert.equal(nextTypewriterText('abc', 'abcdef', 2), 'abcd');
    assert.equal(nextTypewriterText('旧稿', '新稿', 1), '新');
  });
});

describe('@ subagent hints', () => {
  const items = [{ name: 'data_fetcher' }, { name: 'news_sentinel' }];

  it('filters names case-insensitively and inserts the selected mention', () => {
    assert.deepEqual(matchSubagentHints('请 @DA', items), [{ name: 'data_fetcher' }]);
    assert.equal(applySubagentHint('请 @DA', 'data_fetcher'), '请 @data_fetcher ');
    assert.deepEqual(matchSubagentHints('请用：@NEWS', items), [{ name: 'news_sentinel' }]);
    assert.equal(applySubagentHint('请用：@NEWS', 'news_sentinel'), '请用：@news_sentinel ');
  });

  it('does not suggest away from an active @ fragment', () => {
    assert.deepEqual(matchSubagentHints('普通问题', items), []);
  });

  it('wires the authenticated registry endpoint into the composer', () => {
    const component = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
    const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');
    assert.match(component, /chatApi\.subagents\(\)/);
    assert.match(component, /data-testid="chat-subagent-mentions"/);
    assert.match(client, /subagents:\s*\(\)\s*=>\s*api\.get\('\/chat\/subagents'\)/);
  });
});
