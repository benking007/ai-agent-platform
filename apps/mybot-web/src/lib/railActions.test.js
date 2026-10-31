import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');

test('narrow and mobile rails mount search/create once in the footer, not before the bot list', () => {
  assert.match(rail, /const expanded = width >= 240 \|\| \(compact && open\)/);
  assert.match(rail, /const bottomActions = compact \|\| !expanded/);
  assert.equal((rail.match(/data-rail="search"/g) || []).length, 1);
  assert.equal((rail.match(/data-rail="new"/g) || []).length, 1);
  assert.match(rail, /\{!bottomActions \? railActions : null\}[\s\S]*className="rail-list"/);
  assert.match(rail, /className=\{`rail-foot[^\n]*\n\s*\{bottomActions \? railActions : null\}/);
  const footer = rail.slice(rail.indexOf('className={`rail-foot'));
  assert.ok(footer.indexOf('bottomActions ? railActions') < footer.indexOf('data-rail="connectors"'));
  assert.ok(footer.indexOf('data-rail="connectors"') < footer.indexOf('data-rail="account"'));
  assert.ok(rail.indexOf('data-rail="search"') < rail.indexOf('data-rail="new"'));
});

test('expanded mobile footer keeps bottom controls above the account/connect-app row', () => {
  assert.match(css, /\.rail-head, \.rail-bottom-actions\s*\{[^}]*flex-direction:\s*column/);
  assert.match(css, /\.rail-expanded \.rail-foot\.has-bottom-actions\s*\{[^}]*flex-wrap:\s*wrap/);
  assert.match(css, /\.rail-expanded \.rail-bottom-actions\s*\{[^}]*order:\s*-1[^}]*flex-basis:\s*100%[^}]*flex-direction:\s*row/);
  assert.match(css, /\.rail-expanded \.rail-head\s*\{[^}]*justify-content:\s*flex-end/);
  assert.match(css, /\.rail-foot \.rail-bottom-actions \.rail-btn\s*\{[^}]*width:\s*40px[^}]*height:\s*40px/);
  assert.match(rail, /data-rail="search"[^\n]*aria-haspopup="dialog"/);
  assert.match(rail, /data-rail="new"[\s\S]*?aria-haspopup="dialog"[\s\S]*?aria-expanded=\{createOpen\}/);
});
