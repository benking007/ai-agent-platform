import { describe, it } from 'node:test';
import assert from 'assert/strict';
import { readFileSync } from 'node:fs';
import { eventsFromStatus } from './liveEvents.js';
import {
  answerFromDeltaEvents,
  answerPhaseFromEvents,
  applySubagentHint,
  getSubagentHintFragment,
  matchSubagentHints,
  moveSubagentHintSelection,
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

describe('chat answer humanizer phase', () => {
  it('reports drafting progress while the draft is hidden', () => {
    const events = [
      'chat.analyzing',
      { seq: 1, kind: 'thinking', text: '查行情' },
      { seq: 2, kind: 'answer_draft_progress', text: '', chars: 120 },
      { seq: 3, kind: 'answer_draft_progress', text: '', chars: 860 },
    ];
    assert.deepEqual(answerPhaseFromEvents(events), { phase: 'drafting', chars: 860 });
    assert.equal(answerFromDeltaEvents(events), '');
  });

  it('switches to humanizing on the humanize reset and streams only the polished text', () => {
    const events = [
      { seq: 1, kind: 'answer_draft_progress', text: '', chars: 400 },
      { seq: 2, kind: 'answer_reset', text: '', reason: 'humanize' },
      { seq: 3, kind: 'answer_delta', text: '润色后' },
      { seq: 4, kind: 'answer_delta', text: '正文' },
    ];
    assert.deepEqual(answerPhaseFromEvents(events), { phase: 'humanizing', chars: 400 });
    assert.equal(answerFromDeltaEvents(events), '润色后正文');
  });

  it('clears the phase when the server falls back to the draft', () => {
    const events = [
      { seq: 1, kind: 'answer_reset', text: '', reason: 'humanize' },
      { seq: 2, kind: 'answer_delta', text: '半截' },
      { seq: 3, kind: 'answer_reset', text: '', reason: 'humanize_fallback' },
      { seq: 4, kind: 'answer_delta', text: '初稿全文' },
    ];
    assert.equal(answerPhaseFromEvents(events).phase, null);
    assert.equal(answerFromDeltaEvents(events), '初稿全文');
  });

  it('keeps empty progress events through live-event filtering', () => {
    const status = {
      events: [{ seq: 7, kind: 'answer_draft_progress', text: '', chars: 42, stream_id: 'answer-1' }],
    };
    const live = eventsFromStatus(status);
    assert.equal(live.length, 1);
    assert.deepEqual(answerPhaseFromEvents(live), { phase: 'drafting', chars: 42 });
  });

  it('shows the phase above the live answer and hides progress from the trace', () => {
    const component = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
    assert.match(component, /answerPhaseFromEvents\(statusLines\)/);
    assert.match(component, /data-testid="chat-answer-phase"/);
    assert.match(component, /kind !== 'answer_draft_progress'/);
  });
});

describe('@ subagent hints', () => {
  const items = [{ name: 'data_fetcher' }, { name: 'news_sentinel' }];

  it('recognizes a trailing @ command fragment even when no subagent matches it', () => {
    assert.equal(getSubagentHintFragment('请 @'), '');
    assert.equal(getSubagentHintFragment('请 @UNKNOWN'), 'unknown');
    assert.equal(getSubagentHintFragment('普通问题'), null);
  });

  it('filters names case-insensitively and inserts the selected mention', () => {
    assert.deepEqual(matchSubagentHints('请 @', items), items);
    assert.deepEqual(matchSubagentHints('请 @DA', items), [{ name: 'data_fetcher' }]);
    assert.equal(applySubagentHint('请 @DA', 'data_fetcher'), '请 @data_fetcher ');
    assert.deepEqual(matchSubagentHints('请用：@NEWS', items), [{ name: 'news_sentinel' }]);
    assert.equal(applySubagentHint('请用：@NEWS', 'news_sentinel'), '请用：@news_sentinel ');
  });

  it('does not suggest away from an active @ fragment', () => {
    assert.deepEqual(matchSubagentHints('普通问题', items), []);
  });

  it('applies the fixed automation command with the same replacement semantics', () => {
    assert.equal(applySubagentHint('@au', 'auto'), '@auto ');
    assert.equal(applySubagentHint('请安排：@anything', 'auto'), '请安排：@auto ');
  });

  it('wraps keyboard navigation through the command options', () => {
    assert.equal(moveSubagentHintSelection(0, 'ArrowDown', 3), 1);
    assert.equal(moveSubagentHintSelection(2, 'ArrowDown', 3), 0);
    assert.equal(moveSubagentHintSelection(0, 'ArrowUp', 3), 2);
    assert.equal(moveSubagentHintSelection(1, 'Escape', 3), 1);
    assert.equal(moveSubagentHintSelection(0, 'ArrowDown', 0), -1);
  });

  it('wires the registry, listbox interactions, focus retention, and dismissal into the composer', () => {
    const component = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
    const menus = readFileSync(new URL('../components/ComposerMenus.jsx', import.meta.url), 'utf8');
    const hook = readFileSync(new URL('../hooks/useChatComposerMenus.js', import.meta.url), 'utf8');
    const commandBar = readFileSync(new URL('../components/CommandBar.jsx', import.meta.url), 'utf8');
    const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');
    assert.match(component, /useChatComposerMenus\(\{/);
    assert.match(component, /<ComposerMenus menus=\{composerMenus\}/);
    assert.match(hook, /chatApi\.subagents\(\)/);
    assert.match(menus, /data-testid="chat-at-command-menu"/);
    assert.match(menus, /role="listbox"/);
    assert.match(menus, /role="option"/);
    assert.match(menus, /onMouseDown=\{\(event\) => selectOnMouseDown/);
    assert.match(menus, /onClick=\{\(event\) => selectOnKeyboardClick/);
    assert.match(hook, /subagentHintFragment !== null/);
    assert.match(hook, /event\.key === 'ArrowDown'/);
    assert.match(hook, /event\.key === 'Enter'/);
    assert.match(hook, /event\.key === 'Escape'/);
    assert.match(hook, /document\.addEventListener\('pointerdown'/);
    assert.match(component, /onInputBlur=\{composerMenus\.dismissMenus\}/);
    assert.match(hook, /setDismissedCommandDraft\(draft\)[\s\S]*setDismissedFactorDraft\(draft\)/);
    assert.match(commandBar, /if \(e\.defaultPrevented\) return;/);
    assert.doesNotMatch(component, /chat-subagent-mentions/);
    assert.doesNotMatch(component, /showAutoHint/);
    assert.match(client, /subagents:\s*\(\)\s*=>\s*api\.get\('\/chat\/subagents'\)/);
  });

  it('styles the command panel as a scrollable bidirectional overlay with a mobile layout', () => {
    const css = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');
    assert.match(css, /\.chat-at-command-menu\s*\{[\s\S]*?position:\s*absolute;/);
    assert.match(css, /\.chat-at-command-menu\s*\{[\s\S]*?width:\s*min\(440px, calc\(100% - 32px\)\);/);
    assert.match(css, /\.chat-at-command-menu\.is-up\s*\{[\s\S]*?bottom:\s*calc\(100% - 2px\);/);
    assert.match(css, /\.chat-at-command-menu\.is-down\s*\{[\s\S]*?top:\s*calc\(100% - 2px\);/);
    assert.match(css, /--composer-menu-max-height/);
    assert.match(css, /\.chat-at-command-menu\s*\{[\s\S]*?overflow-y:\s*auto;/);
    assert.match(css, /\.chat-at-command-icon\s*\{[\s\S]*?flex:\s*0 0 30px;/);
    assert.match(css, /\.chat-at-command-icon\s*\{[\s\S]*?width:\s*30px;/);
    assert.match(css, /\.chat-at-command-icon\s*\{[\s\S]*?height:\s*30px;/);
    assert.match(css, /\.chat-at-command-icon svg\s*\{[\s\S]*?width:\s*16px;/);
    assert.match(css, /\.chat-at-command-icon svg\s*\{[\s\S]*?height:\s*16px;/);
    assert.match(css, /\.chat-at-command-title\s*\{[\s\S]*?font-size:\s*13px;/);
    assert.match(css, /\.chat-at-command-name\s*\{[\s\S]*?font-family:\s*var\(--font-family-code\);/);
    assert.match(css, /\.chat-at-command-description\s*\{[\s\S]*?font-size:\s*11\.5px;/);
    assert.match(css, /\.chat-at-command-description\s*\{[\s\S]*?text-overflow:\s*ellipsis;/);
    assert.match(css, /@media \(max-width: 767px\)[\s\S]*?\.chat-at-command-menu/);
  });
});
