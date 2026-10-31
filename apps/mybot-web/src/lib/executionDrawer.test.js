import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';

test('actual drawer SSR separates current, queued and historical turns without exposing details when closed', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../..', import.meta.url)), server: { middlewareMode: true }, appType: 'custom' });
  try {
    const { default: ExecutionDrawer } = await server.ssrLoadModule('/src/components/ExecutionDrawer.jsx');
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
    assert.match(html, /optgroup label="当前工作"/);
    assert.match(html, /optgroup label="排队"/);
    assert.match(html, /optgroup label="历史"/);
    assert.match(html, /option value="7" selected=""/);
    assert.match(html, /披露不足，不可验收/);
    assert.match(html, /读取合成公告/);
    assert.match(html, /补充本轮要求/);
    assert.doesNotMatch(html, /排队发送|新消息将排队/);
    const history = renderToStaticMarkup(React.createElement(ExecutionDrawer, { ...props, open: true, initialRunId: 6 }));
    assert.match(history, /option value="6" selected=""/);
    assert.doesNotMatch(history, /turn-plan-controls|execution-supplement/);
  } finally { await server.close(); }
});

test('drawer restores focus and scroll lock, uses a bounded mobile sheet, and leaves the composer mode-free', () => {
  const drawer = readFileSync(new URL('../components/ExecutionDrawer.jsx', import.meta.url), 'utf8');
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  assert.match(drawer, /root\.inert = true/);
  assert.match(drawer, /root\.inert = priorInert/);
  assert.match(drawer, /document\.body\.style\.overflow = priorOverflow/);
  assert.match(drawer, /priorFocus\.focus\(\{ preventScroll: true \}\)/);
  assert.match(drawer, /createPortal\(content, document\.body\)/);
  assert.match(css, /\.execution-drawer \{[^}]*max-height: min\(82dvh/s);
  assert.match(css, /\.execution-drawer \{ width: 100%; max-height: 88dvh;/);
  assert.match(css, /prefers-reduced-motion: reduce.*execution-status-mark/s);
  assert.match(chat, /async function submitComposer\(\)/);
  assert.doesNotMatch(chat, /composeMode|setComposeMode|steerTargetRunId|turn-compose-actions/);
  assert.match(chat, /if \(!currentTurnPlan && shouldApplySendLive/);
});
