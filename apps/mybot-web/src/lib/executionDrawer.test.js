import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';
import { currentExecutionTurn } from './executionView.js';

test('actual drawer shows only the current turn; the footer opens a separate read-only history dialog', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../..', import.meta.url)), server: { middlewareMode: true }, appType: 'custom' });
  try {
    const { default: ExecutionDrawer, ExecutionHistoryDialog } = await server.ssrLoadModule('/src/components/ExecutionDrawer.jsx');
    const base = { bot_id: 2, plan_version: 2, goal_revision: 1, tasks: [{ task_id: 'risk', title: '核查反证', status: 'blocked', blocker: { reason: '披露不足，不可验收' }, acceptance: ['原文齐备'] }] };
    const turns = [
      { run: { id: 6, user_message: '旧问题', status: 'succeeded' }, plan: { ...base, run_id: 6, phase: 'partial', outcome: 'partial' } },
      { run: { id: 7, user_message: '当前问题', status: 'running' }, plan: { ...base, run_id: 7, phase: 'running' } },
      { run: { id: 8, user_message: '排队问题', status: 'queued' }, plan: { ...base, run_id: 8, phase: 'queued' } },
    ];
    const props = { turns, currentRunId: 7, onClose() {}, onControl() {}, liveRunId: 7, legacySteps: ['读取合成公告', '核查期间口径'] };
    assert.equal(renderToStaticMarkup(React.createElement(ExecutionDrawer, { ...props, open: false })), '');
    const html = renderToStaticMarkup(React.createElement(ExecutionDrawer, { ...props, open: true }));
    assert.match(html, /role="dialog" aria-modal="true"/);
    assert.match(html, /aria-labelledby=/);
    assert.match(html, /关闭工作详情/);
    assert.doesNotMatch(html, /<select|<option|<optgroup|旧问题|排队问题/);
    assert.match(html, /当前问题/);
    assert.match(html, /<footer class="execution-footer"><button[^>]*class="execution-history-link"[^>]*>历史执行记录/);
    assert.match(html, /披露不足，不可验收/);
    assert.match(html, /读取合成公告/);
    assert.match(html, /补充本轮要求/);
    assert.doesNotMatch(html, /排队发送|新消息将排队/);
    const history = renderToStaticMarkup(React.createElement(ExecutionDrawer, { ...props, open: true, initialRunId: 6 }));
    assert.match(history, /旧问题/);
    assert.doesNotMatch(history, /当前问题|排队问题/);
    assert.doesNotMatch(history, /turn-plan-controls|execution-supplement/);
    const historyList = renderToStaticMarkup(React.createElement(ExecutionHistoryDialog, { turns: [turns[0]], titleId: 'history-title', onClose() {}, onSelect() {} }));
    assert.match(historyList, /id="work-turn-history"[^>]*role="dialog"/);
    assert.match(historyList, /aria-labelledby="history-title"/);
    assert.match(historyList, /旧问题/);
    assert.match(historyList, /已结束/);
    assert.doesNotMatch(historyList, /阶段性结果|未完成/);
    assert.doesNotMatch(historyList, /当前问题|排队问题|turn-plan-controls|execution-supplement|<select/);
    assert.match(renderToStaticMarkup(React.createElement(ExecutionHistoryDialog, { turns: [], titleId: 'history-empty', onClose() {}, onSelect() {} })), /暂无历史执行记录/);
  } finally { await server.close(); }
});

test('dialogs follow the right-side chat bounds, restore focus and leave the composer mode-free', () => {
  const drawer = readFileSync(new URL('../components/ExecutionDrawer.jsx', import.meta.url), 'utf8');
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  assert.match(drawer, /root\.inert = true/);
  assert.match(drawer, /root\.inert = priorInert/);
  assert.match(drawer, /document\.body\.style\.overflow = priorOverflow/);
  assert.match(drawer, /priorFocus\.focus\(\{ preventScroll: true \}\)/);
  assert.match(drawer, /createPortal\(content, document\.body\)/);
  assert.match(css, /\.execution-region \{[^}]*align-items: center; justify-content: center;/);
  assert.match(css, /\.execution-drawer \{[^}]*max-height: min\(100%, 860px\)/);
  assert.match(css, /\.execution-region \{ padding: 12px; \}/);
  assert.match(drawer, /anchorRef\?\.current\?\.getBoundingClientRect\(\)/);
  assert.match(drawer, /new ResizeObserver\(measure\)/);
  assert.match(chat, /ref=\{executionAnchorRef\}/);
  assert.match(chat, /anchorRef=\{executionAnchorRef\}/);
  assert.match(chat, /pending=\{turnInFlight && !scopedLive\?\.runId\}/);
  assert.doesNotMatch(drawer, /execution-run-select|<select/);
  assert.match(css, /prefers-reduced-motion: reduce.*execution-status-mark/s);
  assert.match(chat, /async function submitComposer\(\)/);
  assert.doesNotMatch(chat, /composeMode|setComposeMode|steerTargetRunId|turn-compose-actions/);
  assert.match(chat, /if \(!currentTurnPlan && shouldApplySendLive/);
});

test('legacy work can stop without a live stream, stays busy until confirmed, and never gives history live controls', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../..', import.meta.url)), server: { middlewareMode: true }, appType: 'custom' });
  try {
    const { default: ExecutionDrawer } = await server.ssrLoadModule('/src/components/ExecutionDrawer.jsx');
    const props = { open: true, currentRunId: 7, onClose() {}, onLegacyStop() {}, turns: [{ run: { id: 7, bot_id: 2, status: 'running', user_message: '正在执行的旧任务' } }] };
    const active = renderToStaticMarkup(React.createElement(ExecutionDrawer, props));
    assert.match(active, />停止<\/button>/);
    const busy = renderToStaticMarkup(React.createElement(ExecutionDrawer, { ...props, legacyStopping: true }));
    assert.match(busy, /disabled="" aria-busy="true"[^>]*>正在停止…/);
    const ended = renderToStaticMarkup(React.createElement(ExecutionDrawer, { ...props, turns: [{ run: { id: 7, status: 'cancelled', user_message: '已取消的旧任务' } }] }));
    assert.doesNotMatch(ended, />停止<\/button>|正在停止/);
    const source = readFileSync(new URL('../components/ExecutionDrawer.jsx', import.meta.url), 'utf8');
    assert.match(source, /onLegacyStop\(selected\.run\.id\)/);
    const queuedV2 = { run: { id: 8, status: 'queued', user_message: '新版排队任务' }, plan: { run_id: 8, phase: 'queued', tasks: [] } };
    const mixedTurns = [queuedV2, ...props.turns];
    const mixed = renderToStaticMarkup(React.createElement(ExecutionDrawer, { ...props, turns: mixedTurns, currentRunId: currentExecutionTurn(mixedTurns).run.id }));
    assert.match(mixed, /正在执行的旧任务/);
    assert.match(mixed, />停止<\/button>/);
    assert.doesNotMatch(mixed, /新版排队任务/);
  } finally { await server.close(); }
});
