import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';

test('actual launcher SSR animates the real avatar inner wrapper only for observed active execution', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../..', import.meta.url)), server: { middlewareMode: true }, appType: 'custom' });
  try {
    const { default: ExecutionLauncher } = await server.ssrLoadModule('/src/components/ExecutionLauncher.jsx');
    const { default: BotFace } = await server.ssrLoadModule('/src/components/BotFace.jsx');
    const avatar = React.createElement(BotFace, { bot: { name: '本地样本', icon: { shape: 'heart', color: '#14b8a6' } }, size: 'sm', animated: false });
    const render = (phase, outcome = '') => renderToStaticMarkup(React.createElement(ExecutionLauncher, { plan: { phase, outcome }, turns: [], expanded: false }, avatar));
    for (const phase of ['planning', 'running', 'finalizing']) {
      const html = render(phase);
      assert.match(html, /class="execution-avatar is-working" aria-hidden="true"><span class="bot-face bot-face-sm"/);
      assert.match(html, /class="execution-status-mark is-running"/);
      assert.match(html, /class="execution-launcher"/);
    }
    for (const phase of ['queued', 'paused', 'waiting_user', 'completed', 'partial', 'failed', 'cancelled']) {
      assert.doesNotMatch(render(phase), /is-working|is-running/);
    }
    for (const phase of ['completed', 'partial', 'failed', 'cancelled', 'expired']) assert.equal(render(phase), '');
    assert.equal(render('running', 'completed'), '');
    assert.equal(renderToStaticMarkup(React.createElement(ExecutionLauncher, { turns: [] }, avatar)), '');
    assert.equal(renderToStaticMarkup(React.createElement(ExecutionLauncher, { turns: [{ run: { id: 3, status: 'succeeded' } }] }, avatar)), '');
    assert.match(renderToStaticMarkup(React.createElement(ExecutionLauncher, { turns: [], pending: true }, avatar)), /is-working/);
    assert.match(renderToStaticMarkup(React.createElement(ExecutionLauncher, { turns: [{ run: { id: 3, status: 'running' } }] }, avatar)), /is-working/);
    for (const status of ['queued', 'waiting_user']) {
      const waiting = renderToStaticMarkup(React.createElement(ExecutionLauncher, { turns: [{ run: { id: 3, status } }], pending: true }, avatar));
      assert.match(waiting, /execution-launcher/);
      assert.doesNotMatch(waiting, /is-working|is-running/);
    }
  } finally { await server.close(); }
});

test('avatar sway is subtle, layout-neutral, inside the existing button hit target and respects reduced motion', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  assert.match(css, /\.execution-avatar \{[^}]*width: 28px; height: 28px; flex: 0 0 28px; pointer-events: none;/);
  assert.match(css, /\.execution-avatar\.is-working \{ animation: execution-avatar-sway 1\.85s ease-in-out infinite;/);
  assert.match(css, /@keyframes execution-avatar-sway \{[^\n]*translateX\(-1px\) rotate\(-2\.5deg\)[^\n]*translateX\(1px\) rotate\(2\.5deg\)/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{ \.execution-avatar\.is-working, \.execution-status-mark\.is-running, \.execution-drawer \{ animation: none;/);
  assert.doesNotMatch(css, /\.execution-launcher[^}]*animation:/);
  assert.match(css, /\.execution-launcher \{[^}]*margin: 0 0 8px 36px;/);
});
