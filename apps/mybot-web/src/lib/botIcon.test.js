import assert from 'node:assert/strict';
import test from 'node:test';

import {
  ICON_COLORS,
  ICON_SHAPES,
  botBlurb,
  canonicalShape,
  compactIcon,
  fallbackIcon,
  inkOnColor,
  parseIcon,
  resolveIcon,
} from './botIcon.js';

test('picker exposes exactly five personality shapes', () => {
  assert.deepEqual(ICON_SHAPES.map((item) => item.id), [
    'square',
    'diamond',
    'hexagon',
    'circle',
    'capsule',
  ]);
  assert.deepEqual(ICON_SHAPES.map((item) => item.label), [
    '方形',
    '菱形',
    '六边形',
    '圆形',
    '胶囊',
  ]);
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
  assert.equal(canonicalShape('triangle'), 'circle');
});

test('resolveIcon falls back to a stable color-block when icon is empty', () => {
  const first = fallbackIcon({ id: 7, name: '工程师' });
  const again = fallbackIcon({ id: 7, name: '工程师' });
  assert.equal(first.color, again.color);
  assert.equal(first.shape, again.shape);
  assert.match(first.color, /^#[0-9A-F]{6}$/);
  assert.ok(ICON_SHAPES.some((item) => item.id === first.shape));
  const resolved = resolveIcon({ id: 7, name: '工程师', icon: { shape: 'rounded' } });
  assert.equal(resolved.shape, 'square');
  assert.equal(resolved.color, first.color);
  assert.equal(
    resolveIcon({ id: 3, name: '无脸', icon: { shape: 'triangle', color: '#111418' } }).shape,
    'circle',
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

test('picker palette drops green but stored green icons still parse', () => {
  assert.equal(ICON_COLORS.includes('#22C55E'), false);
  for (const color of ICON_COLORS) {
    const { hue, saturation } = swatchHue(color);
    const green = hue >= 85 && hue <= 155 && saturation >= 0.35;
    assert.equal(green, false, color);
  }
  assert.equal(parseIcon({ shape: 'circle', color: '#22c55e' }).color, '#22C55E');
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
  assert.equal(inkOnColor('not-a-color'), '#FFFFFF');
});

test('botBlurb prefers persona and has a name fallback', () => {
  assert.equal(
    botBlurb({ name: '答疑客服', persona: '你好！有白猪业务问题、或要把知识库发过来，直接说就行。' }),
    '你好！有白猪业务问题、或要把知识库发过来，直接说就行。',
  );
  assert.equal(botBlurb({ name: '工程师' }), '和工程师聊一聊');
});
