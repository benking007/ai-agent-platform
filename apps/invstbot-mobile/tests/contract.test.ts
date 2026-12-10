import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';

import { changeTone, formatChange, formatPrice, formatQuoteTime, marketTimezone, scheduleLabel } from '../src/lib/format.ts';
import { paths } from '../src/lib/contract.ts';
import { bubblesFromRuns, mergeRuns, microAppCards } from '../src/lib/thread.ts';

const SRC = join(import.meta.dirname, '..', 'src');

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    return statSync(full).isDirectory() ? sources(full) : /\.(ts|tsx)$/.test(name) ? [full] : [];
  });
}

test('every API path is on the versioned InvstBot contract', () => {
  const samples = [
    paths.bots(),
    paths.runs(3, { limit: 20, beforeId: 9 }),
    paths.stream(3, 4, 12),
    paths.pushDevice('ExponentPushToken[x]'),
    paths.searchInstruments('茅台'),
    paths.microAppShare('a'.repeat(32)),
  ];
  for (const path of samples) assert.match(path, /^\/api\/v1\//);
  assert.equal(paths.runs(3, { limit: 20, beforeId: 9 }), '/api/v1/bots/3/runs?limit=20&before_id=9');
  assert.equal(paths.stream(3, 4, 0), '/api/v1/bots/3/runs/4/stream?after=0');
  assert.equal(paths.searchInstruments('茅台'), '/api/v1/search/local?q=%E8%8C%85%E5%8F%B0&limit=12');
});

test('no source file calls a legacy /api path or a myfund route', () => {
  for (const file of sources(SRC)) {
    const text = readFileSync(file, 'utf8');
    for (const match of text.matchAll(/['"`](\/api\/[^'"`\s]*)/g)) {
      assert.match(match[1], /^\/api\/v1\//, `${file} calls ${match[1]}`);
    }
    assert.doesNotMatch(text, /myfund/i, `${file} mentions myfund`);
  }
});

test('runs become user and bot bubbles; scheduled runs have no user bubble', () => {
  const bubbles = bubblesFromRuns([
    { id: 1, bot_id: 3, status: 'succeeded', user_message: '看看茅台', answer: '**茅台** 上涨' },
    { id: 2, bot_id: 3, status: 'succeeded', origin: 'schedule', user_message: '', answer: '早盘简报' },
    { id: 3, bot_id: 3, status: 'cancelled', user_message: '算了' },
    { id: 4, bot_id: 3, status: 'queued', user_message: '再看看' },
  ]);
  assert.deepEqual(bubbles.map((item) => item.key), ['u1', 'b1', 'b2', 'u3', 'b3', 'u4', 'b4']);
  const stopped = bubbles.find((item) => item.key === 'b3');
  assert.equal(stopped?.text, '已停止。');
});

test('older pages merge without duplicates and keep id order', () => {
  const merged = mergeRuns(
    [{ id: 5, bot_id: 1, status: 'succeeded' }, { id: 6, bot_id: 1, status: 'running' }],
    [{ id: 4, bot_id: 1, status: 'succeeded' }, { id: 6, bot_id: 1, status: 'succeeded', answer: 'ok' }],
  );
  assert.deepEqual(merged.map((run) => run.id), [4, 5, 6]);
  assert.equal(merged[2].status, 'succeeded');
});

test('micro app cards only expose a validated share path', () => {
  const app = { app_id: 'a'.repeat(32), title: '持仓跟踪', published_version: 2, share_path: '/micro-share/tok_1' };
  const cards = microAppCards({
    id: 1,
    bot_id: 1,
    status: 'succeeded',
    micro_apps: [
      { type: 'micro_app', card_id: 'c1', intent: 'show', app },
      { type: 'micro_app', card_id: 'c2', intent: 'show', app: { ...app, share_path: 'https://evil.example/x' } },
      { type: 'other', card_id: 'c3', app },
    ],
  });
  assert.deepEqual(cards.map((card) => [card.cardId, card.sharePath]), [['c1', '/micro-share/tok_1'], ['c2', '']]);
});

test('quote formatting follows red-up green-down tones', () => {
  assert.equal(formatPrice(1688.5), '1688.50');
  assert.equal(formatPrice(null), '--');
  assert.equal(formatChange(1.234), '+1.23%');
  assert.equal(formatChange(-0.5), '-0.50%');
  assert.equal(changeTone(2), 'up');
  assert.equal(changeTone(-2), 'down');
  assert.equal(changeTone(0), 'flat');
  assert.equal(scheduleLabel('daily', '09:00'), '每天 09:00');
  assert.equal(marketTimezone('US'), 'America/New_York');
  assert.equal(marketTimezone('GLOBAL'), 'America/New_York');
  assert.equal(marketTimezone('HK'), 'Asia/Hong_Kong');
  assert.equal(marketTimezone('CN'), 'Asia/Shanghai');
  assert.equal(formatQuoteTime('2026-12-09T07:00:00.000000Z', { market: 'CN' }), '2026-12-09 15:00:00');
  assert.equal(formatQuoteTime('2026-12-09T20:59:59.000000Z', { market: 'US' }), '2026-12-10 04:59:59 北京时间');
  assert.equal(formatQuoteTime('2026-12-10T05:23:39.500823Z', { compact: true }), '12-10 13:23');
  assert.equal(formatQuoteTime('20261209', { compact: true }), '2026-12-09');
});
