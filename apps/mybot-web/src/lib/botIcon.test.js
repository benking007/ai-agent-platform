import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import {
  ICON_COLORS,
  ICON_SHAPES,
  botBlurb,
  focusedBotReply,
  canonicalShape,
  compactIcon,
  fallbackIcon,
  inkOnColor,
  parseIcon,
  resolveIcon,
} from './botIcon.js';

const ORIGINAL_SHAPE_IDS = ['square', 'diamond', 'hexagon', 'circle', 'capsule'];
const NEW_SHAPE_IDS = ['triangle', 'pentagon'];
const RETIRED_SHAPE_IDS = [
  'blob',
  'star',
  'clover',
  'heart',
  'flower',
  'drop',
  'splat',
];
const ORIGINAL_COLORS = [
  '#F97316',
  '#EF4444',
  '#E11D48',
  '#A855F7',
  '#6366F1',
  '#3B82F6',
  '#0EA5E9',
  '#14B8A6',
  '#EAB308',
  '#111418',
];
const NEW_COLORS = ['#8D6B4A', '#22C55E', '#EC4899', '#9CA3AF'];

test('picker keeps the original five faces, triangle and pentagon without the seven retired options', () => {
  const ids = ICON_SHAPES.map((item) => item.id);
  assert.deepEqual(ids, [...ORIGINAL_SHAPE_IDS, ...NEW_SHAPE_IDS]);
  for (const id of RETIRED_SHAPE_IDS) assert.equal(ids.includes(id), false, id);
  assert.equal(new Set(ids).size, ids.length);
  assert.ok(ICON_SHAPES.every((item) => item.id && item.label));
  assert.deepEqual(
    ICON_SHAPES.filter((item) => ORIGINAL_SHAPE_IDS.includes(item.id)).map((item) => item.label),
    ['方形', '菱形', '六边形', '圆形', '胶囊'],
  );
});

test('retired saved avatars remain intact when displayed or saved again', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  for (const shape of RETIRED_SHAPE_IDS) {
    const icon = { shape, color: '#A855F7' };
    assert.equal(canonicalShape(shape), shape);
    assert.deepEqual(parseIcon(JSON.stringify(icon)), icon);
    assert.deepEqual(resolveIcon({ id: 7, icon }), icon);
    assert.deepEqual(compactIcon(icon), icon);
    assert.match(css, new RegExp(`\\.bot-face\\[data-shape="${shape}"\\]`), shape);
  }
});

test('existing unsaved fallback avatars stay stable when picker choices are retired', () => {
  for (const [id, shape] of [[1, 'clover'], [7, 'splat'], [9, 'diamond']]) {
    assert.equal(fallbackIcon({ id }).shape, shape);
  }
});

test('every catalog shape has a bot-face CSS rule', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  for (const shape of ICON_SHAPES) {
    assert.match(css, new RegExp(`\\.bot-face\\[data-shape="${shape.id}"\\]`), shape.id);
  }
});

test('boxed shapes use short soft eyes and capsule keeps the tall pill', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  const face = css.match(/^\.bot-face \{[^}]*\}/m)[0];
  assert.match(face, /--eye-w:\s*20%/);
  assert.match(face, /--eye-h:\s*22%/);
  assert.match(face, /--eye-min-w:\s*5px/);
  assert.match(face, /--eye-min-h:\s*5px/);
  const capsule = css.match(/\.bot-face\[data-shape="capsule"\] \{[^}]*\}/)[0];
  assert.match(capsule, /--eye-w:\s*15%/);
  assert.match(capsule, /--eye-h:\s*36%/);
  assert.match(capsule, /--eye-min-w:\s*4px/);
  assert.match(capsule, /--eye-min-h:\s*8px/);
  const eye = css.match(/\.bot-face \.eye \{[^}]*\}/)[0];
  assert.match(eye, /width:\s*var\(--eye-w\)/);
  assert.match(eye, /height:\s*var\(--eye-h\)/);
  assert.match(eye, /min-width:\s*var\(--eye-min-w\)/);
  assert.match(eye, /min-height:\s*var\(--eye-min-h\)/);
  assert.doesNotMatch(eye, /height:\s*36%/);
  assert.doesNotMatch(eye, /min-height:\s*8px/);
  const pointed = css.match(/\.bot-face\[data-shape="diamond"\],[\s\S]*?\{[^}]*\}/)[0];
  assert.match(pointed, /data-shape="triangle"/);
  assert.match(pointed, /data-shape="pentagon"/);
  assert.match(pointed, /data-shape="splat"/);
  assert.match(pointed, /--eye-shift-x:\s*4%/);
  assert.match(pointed, /--eye-shift-y:\s*-4%/);
  assert.doesNotMatch(pointed, /data-shape="capsule"/);
  assert.doesNotMatch(pointed, /data-shape="square"/);
});

test('parseIcon maps legacy shapes and drops unknown keys', () => {
  assert.deepEqual(parseIcon({ shape: 'squircle', color: '#f97316', extra: 1 }), {
    shape: 'square',
    color: '#F97316',
  });
  assert.equal(parseIcon('{"shape":"circle","color":"#3B82F6"}').color, '#3B82F6');
  assert.equal(parseIcon({ shape: 'hex', color: 'red' }).shape, 'circle');
  assert.equal(parseIcon({ shape: 'bean', color: '#ef4444' }).shape, 'capsule');
  assert.equal(parseIcon({ shape: 'pill', color: '#3B82F6' }).shape, 'capsule');
  assert.equal(parseIcon({ shape: 'soft-square', color: '#111418' }).shape, 'square');
  assert.equal(parseIcon({ shape: 'rounded', color: '#111418' }).shape, 'square');
  assert.equal(parseIcon({ shape: 'Hexagon', color: '#22C55E' }).shape, 'hexagon');
  assert.equal(compactIcon({ shape: 'bean', color: '#111418' }).shape, 'capsule');
  assert.equal(compactIcon({ shape: 'circle', color: '#111418' }).shape, 'circle');
  assert.equal(canonicalShape(''), '');
  assert.equal(canonicalShape('triangle'), 'triangle');
  assert.equal(canonicalShape('unknown-shape'), 'circle');
  assert.equal(canonicalShape('hex'), 'circle');
  for (const id of NEW_SHAPE_IDS) {
    assert.equal(canonicalShape(id), id);
    assert.equal(parseIcon({ shape: id, color: '#111418' }).shape, id);
  }
});

test('resolveIcon falls back to a stable color-block when icon is empty', () => {
  const first = fallbackIcon({ id: 7, name: '工程师' });
  const again = fallbackIcon({ id: 7, name: '工程师' });
  assert.equal(first.color, again.color);
  assert.equal(first.shape, again.shape);
  assert.match(first.color, /^#[0-9A-F]{6}$/);
  assert.ok([...ORIGINAL_SHAPE_IDS, ...NEW_SHAPE_IDS, ...RETIRED_SHAPE_IDS].includes(first.shape));
  const resolved = resolveIcon({ id: 7, name: '工程师', icon: { shape: 'rounded' } });
  assert.equal(resolved.shape, 'square');
  assert.equal(resolved.color, first.color);
  assert.equal(
    resolveIcon({ id: 3, name: '无脸', icon: { shape: 'unknown-shape', color: '#111418' } }).shape,
    'circle',
  );
  assert.equal(
    resolveIcon({ id: 3, name: '三角', icon: { shape: 'triangle', color: '#111418' } }).shape,
    'triangle',
  );
  assert.equal(resolveIcon({ id: 9, name: '豆', icon: { shape: 'bean' } }).shape, 'capsule');
});

function swatchHue(hex) {
  const r = Number.parseInt(hex.slice(1, 3), 16) / 255;
  const g = Number.parseInt(hex.slice(3, 5), 16) / 255;
  const b = Number.parseInt(hex.slice(5, 7), 16) / 255;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const delta = max - min;
  if (delta === 0 || max === 0) return { hue: 0, saturation: 0 };
  let hue;
  if (max === r) hue = ((g - b) / delta) % 6;
  else if (max === g) hue = (b - r) / delta + 2;
  else hue = (r - g) / delta + 4;
  return { hue: (hue * 60 + 360) % 360, saturation: delta / max };
}

test('picker palette keeps the original ten and adds grok-like extras', () => {
  assert.ok(ICON_COLORS.length > 10);
  assert.equal(new Set(ICON_COLORS).size, ICON_COLORS.length);
  for (const color of ORIGINAL_COLORS) {
    assert.ok(ICON_COLORS.includes(color), color);
  }
  for (const color of NEW_COLORS) {
    assert.ok(ICON_COLORS.includes(color), color);
  }
  for (const color of ICON_COLORS) {
    assert.match(color, /^#[0-9A-F]{6}$/);
  }
  const greens = ICON_COLORS.filter((color) => {
    const { hue, saturation } = swatchHue(color);
    return hue >= 85 && hue <= 155 && saturation >= 0.35;
  });
  assert.ok(greens.includes('#22C55E'));
  assert.equal(parseIcon({ shape: 'circle', color: '#22c55e' }).color, '#22C55E');
  assert.equal(parseIcon({ shape: 'circle', color: '#8d6b4a' }).color, '#8D6B4A');
  for (let id = 0; id < 40; id += 1) {
    const color = fallbackIcon({ id, name: `bot-${id}` }).color;
    assert.ok(ICON_COLORS.includes(color), color);
  }
});

test('inkOnColor keeps user-bubble text readable on light and dark faces', () => {
  assert.equal(inkOnColor('#EAB308'), '#111418');
  assert.equal(inkOnColor('#FFFFFF'), '#111418');
  assert.equal(inkOnColor('#F97316'), '#111418');
  assert.equal(inkOnColor('#14B8A6'), '#111418');
  assert.equal(inkOnColor('#111418'), '#FFFFFF');
  assert.equal(inkOnColor('#EF4444'), '#FFFFFF');
  assert.equal(inkOnColor('#3B82F6'), '#FFFFFF');
  assert.equal(inkOnColor('#8D6B4A'), '#FFFFFF');
  assert.equal(inkOnColor('#22C55E'), '#111418');
  assert.equal(inkOnColor('#EC4899'), '#FFFFFF');
  assert.equal(inkOnColor('#9CA3AF'), '#111418');
  assert.equal(inkOnColor('not-a-color'), '#FFFFFF');
});

test('botBlurb prefers the latest reply, then persona, then a fixed fallback', () => {
  assert.equal(
    botBlurb({
      name: '111',
      persona: '专门做技术分析',
      latest_reply: '可以是具体产品、业务线，或你想让我答疑的范围。',
    }),
    '可以是具体产品、业务线，或你想让我答疑的范围。',
  );
  assert.equal(
    botBlurb({ name: '技术派', persona: '专门做技术分析', latest_reply: '  ' }),
    '专门做技术分析',
  );
  assert.equal(botBlurb({ name: '工程师', greeting: '写代码' }), '写代码');
  assert.equal(botBlurb({ name: '工程师' }), '和bot聊一聊吧');
});

test('focusedBotReply uses the open bot answer and skips a newer blank', () => {
  assert.equal(focusedBotReply({
    runs: [
      { answer: '上一句' },
      { answer: '可以是具体产品、业务线，或你想让我答疑的范围。' },
      { answer: '   ' },
    ],
  }), '可以是具体产品、业务线，或你想让我答疑的范围。');
  assert.equal(focusedBotReply({
    runs: [{ answer: '旧的' }],
    liveAnswer: '刚写完',
    liveDone: true,
  }), '刚写完');
  assert.equal(focusedBotReply({
    runs: [{ answer: '旧的' }],
    liveAnswer: '还在流',
    liveDone: false,
  }), '旧的');
  assert.equal(focusedBotReply({ runs: [] }), '');
});
