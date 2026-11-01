import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const lazyDialog = readFileSync(new URL('../components/LazyDialog.jsx', import.meta.url), 'utf8');
const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
const shell = readFileSync(new URL('../components/GlobalSearchLoadingShell.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../components/globalSearch.css', import.meta.url), 'utf8');

test('global search lazy load uses the same dialog shell width as the real dialog', () => {
  assert.match(lazyDialog, /Fallback/);
  assert.match(rail, /Fallback=\{GlobalSearchLoadingShell\}/);
  assert.match(shell, /className="global-search-dialog"/);
  assert.match(css, /\.global-search-dialog \{[^}]*width: min\(700px, 100%\)/);
  assert.doesNotMatch(rail, /loadGlobalSearchDialog[\s\S]*Fallback=\{GlobalSearchLoadingShell\}[\s\S]*wide/);
});

test('search prefetch starts loading the dialog chunk before click', () => {
  assert.match(rail, /onPointerEnter=\{\(\) => \{ void loadGlobalSearchDialog\(\); \}\}/);
});
