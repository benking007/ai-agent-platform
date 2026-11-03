import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  registrationChallenge, registrationCode, registrationEmail, registrationErrorKey,
  validateRegistration,
} from './registrationFlow.js';
import { dictionaries } from './i18n.js';

const valid = { email: ' User@Example.com ', password: 'a1234567', passwordConfirm: 'a1234567',
  captchaId: 'graphic-id', captchaText: 'AB12' };

test('registration validates the shared email, password and graphic-code contract', () => {
  assert.equal(validateRegistration(valid), '');
  assert.equal(registrationEmail(valid.email), 'user@example.com');
  for (const [fields, expected] of [
    [{ email: '' }, 'login.missingEmail'],
    [{ email: 'not-an-email' }, 'login.badEmail'],
    [{ email: `${'x'.repeat(180)}@example.com` }, 'login.badEmail'],
    [{ password: '12345678' }, 'registration.passwordPolicy'],
    [{ password: 'abcdefgh' }, 'registration.passwordPolicy'],
    [{ password: 'a123456' }, 'registration.passwordPolicy'],
    [{ password: `a${'1'.repeat(128)}` }, 'registration.passwordPolicy'],
    [{ passwordConfirm: 'a1234568' }, 'registration.passwordMismatch'],
    [{ captchaText: ' ' }, 'login.missingCaptcha'],
    [{ captchaId: '' }, 'registration.captchaUnavailable'],
  ]) assert.equal(validateRegistration({ ...valid, ...fields }), expected);
});

test('passwords are compared exactly rather than trimmed or normalized', () => {
  const password = ' a1234567 ';
  assert.equal(validateRegistration({ ...valid, password, passwordConfirm: password }), '');
  assert.equal(validateRegistration({ ...valid, password, passwordConfirm: password.trim() }), 'registration.passwordMismatch');
});

test('only a sent challenge for the requested email can proceed to verification', () => {
  const data = { sent: true, email: 'user@example.com', register_token: 'pending-token-123' };
  assert.deepEqual(registrationChallenge(data, valid.email), { email: 'user@example.com', token: 'pending-token-123' });
  for (const invalid of [null, { ...data, sent: false }, { ...data, email: 'someone@example.com' },
    { ...data, register_token: '' }, { ...data, register_token: 'short' }, { ...data, register_token: ' '.repeat(10) },
    { ...data, register_token: 'x'.repeat(129) }]) assert.equal(registrationChallenge(invalid, valid.email), null);
});

test('email verification accepts an eight-digit input without carrying whitespace or letters', () => {
  assert.equal(registrationCode('12 34 ab56-7890'), '12345678');
  assert.equal(registrationCode('00001234'), '00001234');
  assert.equal(registrationCode(null), '');
});

test('known server failures have concise recoverable copy in both languages', () => {
  const cases = [
    [{ status: 409 }, 1, 'registration.emailExists'],
    [{ status: 429 }, 1, 'registration.tooMany'],
    [{ status: 400, message: '图形验证码错误或已过期' }, 1, 'registration.captchaInvalid'],
    [{ status: 400, message: '注册会话已过期，请重新注册' }, 2, 'registration.sessionExpired'],
    [{ status: 400, message: '注册令牌无效' }, 2, 'registration.sessionExpired'],
    [{ status: 400, message: '邮箱验证码错误或已过期' }, 2, 'registration.codeInvalid'],
    [{ status: 503, message: 'private upstream config' }, 1, 'registration.requestFailed'],
  ];
  for (const [error, step, expected] of cases) {
    assert.equal(registrationErrorKey(error, step), expected);
    assert.ok(dictionaries.zh[expected]);
    assert.ok(dictionaries.en[expected]);
  }
});

test('registration keeps pending credentials in memory and uses the existing login completion chain', () => {
  const form = readFileSync(new URL('../pages/RegistrationForm.jsx', import.meta.url), 'utf8');
  const login = readFileSync(new URL('../pages/Login.jsx', import.meta.url), 'utf8');
  assert.doesNotMatch(form, /localStorage|sessionStorage|URLSearchParams|window\.location/);
  assert.match(form, /pending = useRef\(null\)/);
  assert.match(form, /authApi\.register\(/);
  assert.match(form, /authApi\.registerVerify\(/);
  assert.doesNotMatch(form, /authApi\.loginCode/);
  assert.match(login, /onLogin=\{finishLogin\}/);
  assert.match(form, /if \(locked\.current/);
  assert.match(form, /request\.current !== attempt/);
});
