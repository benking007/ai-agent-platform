import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dictionaries } from './i18n.js';
import { mergeLiveEvents } from './liveEvents.js';
import {
  mergeSpecialistEvents,
  specialistWaitingCount,
  toolStepState,
} from './subagentLive.js';

const base = {
  dispatch_id: 'specialist-1-news_sentinel',
  subagent: 'news_sentinel',
  display_name: '新闻哨兵',
  description: '核验当日新闻与公告',
};

test('specialist cards transition queued to running to completed without duplicates', () => {
  const cards = mergeSpecialistEvents([
    { ...base, kind: 'subagent_queued' },
    { ...base, kind: 'subagent_started', trace_id: 'trace-child-1', run_id: 'run-child-1' },
    { ...base, kind: 'subagent_terminal', trace_id: 'trace-child-1', status: 'success', text: '双源核验完成', duration_ms: 24, tool_calls: ['news'] },
  ]);
  assert.equal(cards.length, 1);
  assert.equal(cards[0].status, 'completed');
  assert.equal(cards[0].summary, '双源核验完成');
  assert.equal(specialistWaitingCount(cards), 0);
});

test('parallel specialist cards keep active count and failed terminal state', () => {
  const cards = mergeSpecialistEvents([
    { ...base, kind: 'subagent_started' },
    { ...base, dispatch_id: 'specialist-2-data_fetcher', subagent: 'data_fetcher', display_name: '数据采集员', kind: 'subagent_queued' },
    { ...base, kind: 'subagent_terminal', status: 'failed', text: '数据源超时' },
  ]);
  assert.equal(cards.length, 2);
  assert.equal(cards[0].status, 'failed');
  assert.equal(cards[1].status, 'queued');
  assert.equal(specialistWaitingCount(cards), 1);
});

test('poll snapshots merge specialist lifecycle into one live event slot', () => {
  const queued = mergeLiveEvents([], [{ ...base, kind: 'subagent_queued', seq: 1 }]);
  const running = mergeLiveEvents(queued, [{ ...base, kind: 'subagent_started', seq: 2 }]);
  const terminal = mergeLiveEvents(running, [{ ...base, kind: 'subagent_terminal', seq: 3, status: 'partial' }]);
  assert.equal(terminal.length, 1);
  assert.equal(terminal[0].kind, 'subagent_terminal');
  assert.equal(mergeSpecialistEvents(terminal)[0].status, 'completed');
});

test('tool steps trust explicit status before inspecting output text', () => {
  assert.equal(toolStepState({ status: 'completed', text: 'dossier 失败改用原子端点' }), 'completed');
  assert.equal(toolStepState({ status: 'running' }), 'running');
});

test('tool steps use a conservative text fallback when status is absent', () => {
  assert.equal(toolStepState({ text: '上游请求超时，请稍后重试' }), 'failed');
  const guide = `# STOCK_ANALYSIS_GUIDE\n\n${'dossier 失败改用原子端点；超时降级。'.repeat(30)}`;
  assert.ok(guide.length > 400);
  assert.equal(toolStepState({ text: guide }), 'completed');
});

test('chat status component renders lifecycle cards, waiting copy, and mobile layout', () => {
  const component = readFileSync(new URL('../components/SubagentStatusCards.jsx', import.meta.url), 'utf8');
  const styles = readFileSync(new URL('../styles/subagents.css', import.meta.url), 'utf8');
  assert.match(component, /data-subagent-status=\{card\.status\}/);
  assert.match(component, /chat\.mainAgentWaiting/);
  assert.match(component, /chat\.mainAgentDrafting/);
  assert.match(styles, /@media \(max-width: 720px\)/);
  assert.match(styles, /\.subagent-status-grid \{ grid-template-columns: 1fr; \}/);
  for (const key of ['chat.subagentQueued', 'chat.subagentRunning', 'chat.subagentCompleted', 'chat.subagentFailed']) {
    assert.equal(typeof dictionaries.zh[key], 'string');
    assert.equal(typeof dictionaries.en[key], 'string');
  }
});
