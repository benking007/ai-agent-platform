import assert from 'node:assert/strict';
import test from 'node:test';

import { buildProfilePatch } from './profilePayload.js';

test('邮箱不出现在提交体里（否则整表保存被后端拒绝）', () => {
  const payload = buildProfilePatch(
    {
      display_name: 'benking',
      email: 'ben.wangzj@gmail.com',
      avatar_type: 'text',
      avatar_text: 'BE',
      avatar_color: '#d64545',
    },
    { theme: 'dark', language: 'zh' },
  );
  assert.equal('email' in payload, false);
  assert.equal(JSON.stringify(payload).includes('@'), false);
  assert.deepEqual(payload, {
    display_name: 'benking',
    avatar_type: 'text',
    avatar_text: 'BE',
    avatar_color: '#d64545',
    preferences: { theme: 'dark', language: 'zh' },
  });
});

test('显示名去首尾空白，文字头像最多两位', () => {
  const payload = buildProfilePatch({
    display_name: '  benking  ',
    avatar_type: 'text',
    avatar_text: ' bEn ',
    avatar_color: '#000000',
  });
  assert.equal(payload.display_name, 'benking');
  assert.equal(payload.avatar_text, 'bE');
});

test('未知头像类型回退为文字头像', () => {
  assert.equal(buildProfilePatch({ avatar_type: 'weird' }).avatar_type, 'text');
});

test('未提供主题或语言时不发送 preferences 键', () => {
  assert.equal('preferences' in buildProfilePatch({ display_name: 'a' }), false);
  assert.deepEqual(buildProfilePatch({}, { language: 'en' }).preferences, {
    language: 'en',
  });
});

test('缺少字段时给出空串而不是 undefined', () => {
  const payload = buildProfilePatch();
  assert.equal(payload.display_name, '');
  assert.equal(payload.avatar_text, '');
  assert.equal(payload.avatar_type, 'text');
});
