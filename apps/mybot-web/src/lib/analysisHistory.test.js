import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { analysisHistoryPage, analysisHistoryReader, analysisHistoryStatus, analysisHistoryTitle, mergeAnalysisHistory } from './analysisHistory.js';

const run = (id, extra = {}) => ({ id, bot_id: 14, status: 'succeeded', answer: 'A grounded analysis.', user_message: `Question ${id}`, ...extra });

test('history is current-Bot only, newest-first and retains local as well as expert results', () => {
  const page = analysisHistoryPage({ runs: [run(10, { execution: 'local' }), run(11, { execution: 'expert' }), run(12, { bot_id: 99 }), run(13, { status: 'running', answer: '' })], has_more: true }, '14');
  assert.deepEqual(page.items.map((item) => item.id), [11, 10]);
  assert.equal(page.nextCursor, 10);
  assert.equal(page.hasMore, true);
  assert.deepEqual(analysisHistoryPage({ runs: [run(1)] }, 'bad').items, []);
  assert.deepEqual(analysisHistoryPage({ runs: [run(10), run(11), run(9)] }, 14, 10).items.map((item) => item.id), [9]);
});

test('pagination advances over non-result runs without dropping earlier usable partial answers', () => {
  const page = analysisHistoryPage({ runs: [run(4, { status: 'failed', answer: '' }), run(5, { status: 'queued', answer: '' }), run(6, { status: 'partial' })], has_more: true }, 14);
  assert.deepEqual(page.items.map((item) => item.id), [6]);
  assert.equal(page.nextCursor, 4);
  assert.equal(page.hasMore, true);
  const emptyResults = analysisHistoryPage({ runs: [run(3, { status: 'running', answer: '' })], has_more: true }, 14);
  assert.equal(emptyResults.items.length, 0);
  assert.equal(emptyResults.nextCursor, 3);
  assert.equal(emptyResults.hasMore, true);
  assert.equal(analysisHistoryPage({ runs: [], has_more: true }, 14).hasMore, false);
  assert.equal(analysisHistoryPage({ runs: [run(3)] }, 14).hasMore, false);
});

test('Reader prefers the actual Page and does not use expert delivery/session links', () => {
  const item = run(1, { cards: [{ type: 'reader', kind: 'library', library_item_id: 87, title: '600570', markdown: '' }], delivery: { agent: { open_url: 'https://example.invalid/private' } } });
  assert.equal(analysisHistoryTitle(item), '600570');
  const reader = analysisHistoryReader(item);
  assert.equal(reader.libraryItemId, 87);
  assert.equal(reader.markdown, '');
  assert.equal('open_url' in reader, false);
  const inline = analysisHistoryReader(run(2, { status: 'partial' }));
  assert.equal(inline.markdown, 'A grounded analysis.');
  assert.equal(analysisHistoryReader(run(3, { answer: '', error: 'Raw internal SQL error' })), null);
  assert.equal(analysisHistoryReader(run(4, { answer: '', cards: [{ type: 'reader', library_item_id: 1.5 }] })), null);
  assert.equal(analysisHistoryTitle(run(5, { user_message: 'Question\n[文件附件: /private/secret 名称:report.txt]' })), 'Question');
});

test('status keeps partial/failed/stopped outcomes distinct from completed', () => {
  assert.equal(analysisHistoryStatus(run(1)), '已完成');
  assert.equal(analysisHistoryStatus(run(1, { status: 'partial' })), '已结束');
  assert.equal(analysisHistoryStatus(run(1, { status: 'failed' })), '已结束');
  assert.equal(analysisHistoryStatus(run(1, { status: 'cancelled' }), 'en'), 'Stopped');
  assert.equal(analysisHistoryStatus(run(1, { outcome: 'partial' })), '已结束');
  assert.equal(analysisHistoryStatus(run(1, { turn_plan: { outcome: 'partial' } }), 'en'), 'Ended');
  assert.deepEqual(mergeAnalysisHistory([run(3), run(1)], [run(2), run(3, { answer: 'updated' })]).map((item) => item.id), [3, 2, 1]);
});

test('modal loads paginated own runs, cancels stale reads and preserves focus and right-column layout', () => {
  const source = readFileSync(new URL('../components/AnalysisHistoryDialog.jsx', import.meta.url), 'utf8');
  assert.match(source, /mybotsApi\.runs\(botId, \{ limit: 30, beforeId, signal: controller\.signal \}\)/);
  assert.match(source, /generation !== generationRef\.current/);
  assert.match(source, /requestRef\.current\?\.abort\(\)/);
  assert.match(source, /timedOut = true; controller\.abort\(\); \}, 15000/);
  assert.match(source, /window\.clearTimeout\(timeout\)/);
  assert.match(source, /String\(view\.botId\) === String\(botId\)/);
  assert.match(source, /closest\('\.chat-main'\)/);
  assert.match(source, /new ResizeObserver\(measure\)/);
  assert.match(source, /handleDialogKey/);
  assert.match(source, /root\.inert = true/);
  assert.match(source, /root\.inert = previousInert/);
  assert.match(source, /target\?\.focus/);
  assert.match(source, /data-analysis-run/);
  assert.match(source, /load\(retryCursorRef\.current\)/);
  assert.match(source, /<Reader reader=\{selected\.reader\} botId=\{botId\}/);
  assert.doesNotMatch(source, /expertCalls|peerThread|shareSessionId|run\.error|err\.message|setInterval/);
});

test('modal paper is opaque for light and dark themes, including every entrance frame', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  assert.match(css, /--surface: #ffffff/);
  assert.match(css, /--surface: #1a1c21/);
  assert.match(css, /\.execution-drawer \{[^}]*background: var\(--surface\)/);
  const animation = css.match(/@keyframes execution-slide-in \{[^\n]*\}/)?.[0] || '';
  assert.match(animation, /transform: translateY/);
  assert.doesNotMatch(animation, /opacity|rgba/);
});
