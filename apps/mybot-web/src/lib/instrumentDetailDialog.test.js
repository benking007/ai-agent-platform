import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');
const dialogSource = read('../features/investment/InstrumentDetailDialog.jsx');
const css = read('../features/investment/instrument-detail.css');

test('instrument detail footer no longer keeps an always-on watchlist group select', () => {
  const actions = dialogSource.slice(dialogSource.indexOf('const actions'), dialogSource.indexOf('const questions'));
  assert.match(actions, /＋ 加入自选/);
  assert.match(actions, /问 Bot/);
  assert.match(actions, /✓ 已在自选/);
  assert.match(actions, /暂不支持自选/);
  assert.match(actions, /onClick=\{\(\) => setPicker\(true\)\}/);
  assert.doesNotMatch(actions, /<select/);
  assert.doesNotMatch(actions, /默认分组/);
  assert.doesNotMatch(actions, /onClick=\{add\}/);
  assert.doesNotMatch(css, /\.instrument-action-content > \.instrument-select/);
  assert.match(dialogSource, /role="radiogroup"/);
  assert.match(dialogSource, /确认加入/);
  assert.match(dialogSource, /instrument-group-dialog/);
  assert.match(dialogSource, /picker \? <WatchlistGroupDialog/);
  assert.match(dialogSource, /group_id: Number\(group\)/);
  assert.match(dialogSource, /export function WatchlistGroupDialog/);
  assert.match(dialogSource, /默认分组/);
  assert.match(dialogSource, /watchlistGroupLabel/);
  assert.match(dialogSource, /preserveAspectRatio="xMidYMid meet"/);
  assert.match(dialogSource, /chartScale\(/);
  assert.match(dialogSource, /applyLiveCandle\(history\?\.points, quote, market\)/);
  assert.doesNotMatch(dialogSource, /同业估值参考/);
  assert.match(dialogSource, /peersHeading/);
  assert.match(css, /\.instrument-chart-plot \{ overflow: hidden/);
  assert.doesNotMatch(css, /\.instrument-chart-plot \{[^}]*overflow-x:\s*auto/);
  assert.match(css, /\.instrument-detail-dialog \.feature-body \{[^}]*padding-bottom: 84px/);
  assert.match(css, /\.instrument-chart-crosshair \{ display: none; \}/);
  assert.match(css, /\.instrument-chart-readout strong \{[^}]*white-space: nowrap/);
});
