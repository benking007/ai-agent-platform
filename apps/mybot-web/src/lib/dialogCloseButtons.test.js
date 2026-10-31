import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const source = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');

test('ordinary modal close buttons reuse the connector control without changing labels, refs or busy guards', () => {
  const files = [
    '../components/ConnectorMarket.jsx', '../components/GlobalSearchDialog.jsx',
    '../components/SettingsModalFrame.jsx', '../components/ExecutionDrawer.jsx',
    '../components/AnalysisHistoryDialog.jsx', '../components/BotPageShareDialog.jsx',
    '../components/ShareDialog.jsx', '../pages/NewBot.jsx',
    '../features/automations/components/FeatureDialog.jsx',
    '../features/automations/components/WorkflowDesigner.jsx',
  ];
  for (const file of files) {
    const buttons = source(file).match(/<button\b[^>]*className="wl-close-circle"[^>]*>/g) || [];
    assert.ok(buttons.length, file);
    for (const button of buttons) {
      assert.match(button, /type="button"/, file);
      assert.match(button, /onClick=\{/, file);
      assert.match(button, /aria-label=\{/, file);
    }
  }
  for (const file of ['../components/SettingsModalFrame.jsx', '../components/BotPageShareDialog.jsx']) {
    assert.match(source(file), /className="wl-close-circle"[^>]*disabled=\{busy\}/);
  }
  for (const file of ['../components/ExecutionDrawer.jsx', '../components/AnalysisHistoryDialog.jsx']) {
    assert.match(source(file), /ref=\{closeRef\}[^>]*className="wl-close-circle"/);
  }
});

test('one shared close style supplies transparent 32px control, hover, focus and disabled states', () => {
  const shared = source('../styles/share-dialog.css');
  const base = shared.match(/\.wl-close-circle\s*\{([^}]+)\}/)?.[1] || '';
  for (const rule of [/width: 32px/, /height: 32px/, /padding: 0/, /background: transparent/, /font-size: 18px/, /color: var\(--thread-secondary\)/]) assert.match(base, rule);
  assert.match(shared, /\.wl-close-circle:hover:not\(:disabled\)\s*\{[^}]*background: var\(--soft\)/);
  assert.match(shared, /\.wl-close-circle:focus-visible\s*\{[^}]*outline: 2px solid/);
  assert.match(shared, /\.wl-close-circle:disabled\s*\{[^}]*opacity: \.5/);
  const search = source('../components/globalSearch.css');
  assert.match(search, /\.global-search-dialog button:not\(\.wl-close-circle\), \.global-search-dialog input \{ font: inherit; \}/);
  const overrides = [search, source('../settings.css'), source('../styles.css'), source('../styles/bot-page-shares.css')].join('\n');
  assert.doesNotMatch(overrides, /\.(?:global-search-close|settings-close|execution-close)\b|\.bot-page-share-header\s*>\s*button\s*\{/);
  assert.match(source('../main.jsx'), /import '\.\/styles\/share-dialog\.css'/);
  const workflow = source('../features/automations/styles/feature.css');
  assert.match(workflow, /\.workflow-node-edit-modal > \.wl-close-circle \{ display: flex; margin-left: auto; \}/);
  assert.doesNotMatch(workflow, /\.modal-close\b/);
});
