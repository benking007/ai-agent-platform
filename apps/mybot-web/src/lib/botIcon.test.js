import assert from 'node:assert/strict';
import test from 'node:test';

import {
  botBlurb,
  compactIcon,
  fallbackIcon,
  parseIcon,
  resolveIcon,
} from './botIcon.js';

test('parseIcon accepts compact JSON and drops unknown keys', () => {
  assert.deepEqual(parseIcon({ shape: 'squircle', color: '#f97316', extra: 1 }), {
    shape: 'squircle',
    color: '#F97316',
  });
  assert.equal(parseIcon('{"shape":"circle","color":"#3B82F6"}').color, '#3B82F6');
  assert.equal(parseIcon({ shape: 'hex', color: 'red' }), null);
  assert.equal(parseIcon({ shape: 'bean', color: '#ef4444' }).shape, 'bean');
  assert.equal(compactIcon({ shape: 'circle', color: '#111418' }).shape, 'circle');
});

test('resolveIcon falls back to a stable color-block when icon is empty', () => {
  const first = fallbackIcon({ id: 7, name: '工程师' });
  const again = fallbackIcon({ id: 7, name: '工程师' });
  assert.equal(first.color, again.color);
  assert.equal(first.shape, again.shape);
  assert.match(first.color, /^#[0-9A-F]{6}$/);
  const resolved = resolveIcon({ id: 7, name: '工程师', icon: { shape: 'rounded' } });
  assert.equal(resolved.shape, 'rounded');
  assert.equal(resolved.color, first.color);
});

test('botBlurb prefers persona and has a name fallback', () => {
  assert.equal(
    botBlurb({ name: '答疑客服', persona: '你好！有白猪业务问题、或要把知识库发过来，直接说就行。' }),
    '你好！有白猪业务问题、或要把知识库发过来，直接说就行。',
  );
  assert.equal(botBlurb({ name: '工程师' }), '和工程师聊一聊');
});
