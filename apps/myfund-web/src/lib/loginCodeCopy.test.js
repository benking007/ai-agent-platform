import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const login = readFileSync(new URL('../pages/Login.jsx', import.meta.url), 'utf8');
const i18n = readFileSync(new URL('./i18n.js', import.meta.url), 'utf8');
const forgot = readFileSync(new URL('../pages/ForgotPassword.jsx', import.meta.url), 'utf8');

test('email-code login copy no longer says the account must already exist', () => {
  assert.match(login, /auth\.loginCodeSent/);
  assert.match(login, /auth\.loginCodeNewAccount/);
  assert.equal(login.includes("t('auth.codeSent')"), false);
  assert.match(login, /finishLogin\(data, email\.trim\(\)\)/);
  assert.match(i18n, /'auth\.loginCodeNewAccount': '未注册邮箱验证通过后会自动创建账号并登录'/);
  assert.match(i18n, /'auth\.loginCodeSent': '验证码已发送，请查收邮箱'/);
  assert.equal(i18n.includes('请先注册'), false);
});

test('forgot-password keeps the generic account-exists notice', () => {
  assert.match(forgot, /t\('auth\.codeSent'\)/);
  assert.match(i18n, /如果邮箱对应账户存在/);
});
