import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { accountAvatarSrc, accountTransactionsQuery, AUTO_TIMEZONE, buildAccountCheckoutUrl, buildAccountProfilePatch, CUSTOM_TIMEZONE, formatAccountTime, normalizeAccountProfile, normalizePointSummary, normalizePointTransactions, resolveTimezoneSelection, timezoneChoiceFor, validTimezone, validateAccountPassword } from './accountSettings.js';
import { accountSettingsText } from './accountSettingsStrings.js';

test('profile normalization uses actual account identity and safe fields', () => {
  const profile = normalizeAccountProfile({ username: 'owner', email: 'owner@example.invalid', has_password: false, avatar_color: 'invalid', preferences: null });
  assert.equal(profile.display_name, 'owner');
  assert.equal(profile.email, 'owner@example.invalid');
  assert.equal(profile.has_password, false);
  assert.equal(profile.avatar_text, 'ow');
  assert.equal(profile.avatar_color, '#111111');
  assert.deepEqual(profile.preferences, {});
});

test('profile update never mutates email, password, Google binding or unrelated preferences', () => {
  assert.deepEqual(buildAccountProfilePatch({ display_name: ' Alice ', email: 'new@example.invalid', avatar_text: ' A ', avatar_color: '#123456', preferences: { timezone: 'UTC' }, google_sub: 'not-editable', password: 'private' }), {
    display_name: 'Alice', avatar_type: 'text', avatar_text: 'A', avatar_color: '#123456',
  });
  assert.throws(() => buildAccountProfilePatch({ display_name: ' ' }), /profile_required/);
});

test('image avatar uses only purpose-bound server signature, never tokens or filesystem paths', () => {
  const profile = { avatar_type: 'image', avatar_url: '/api/user/avatar', avatar_file_qs: 'uid=4&exp=999&sig=synthetic&p=avatar&token=NEVER&path=private', avatar_updated_at: 42 };
  assert.equal(accountAvatarSrc(profile), '/api/user/avatar?uid=4&exp=999&sig=synthetic&p=avatar&v=42');
  for (const avatar_url of ['/tmp/avatar.png', 'https://evil.invalid/a.png', '//evil.invalid/a.png', 'javascript:alert(1)', '/api/user/avatar-other']) assert.equal(accountAvatarSrc({ ...profile, avatar_url }), '');
  assert.equal(accountAvatarSrc({ ...profile, avatar_file_qs: 'uid=4&exp=9&sig=x&p=artifact' }), '');
  assert.equal(accountAvatarSrc({ ...profile, avatar_file_qs: '' }), '');
});

test('password policy matches backend 8–128 characters with letters and digits', () => {
  const valid = { old_password: 'old', new_password: 'Password123', confirm: 'Password123' };
  assert.equal(validateAccountPassword(valid), '');
  assert.equal(validateAccountPassword({ ...valid, old_password: '' }), 'passwordRequired');
  assert.equal(validateAccountPassword({ ...valid, old_password: '' }, false), '');
  for (const new_password of ['Short12', '123456789', 'OnlyLetters', 'A1'.repeat(65)]) assert.equal(validateAccountPassword({ ...valid, new_password, confirm: new_password }), 'passwordPolicy');
  assert.equal(validateAccountPassword({ ...valid, confirm: 'Other123' }), 'passwordMismatch');
});

test('timezone selection supports common, device, custom and rejects invalid names', () => {
  assert.equal(timezoneChoiceFor(''), AUTO_TIMEZONE);
  assert.equal(timezoneChoiceFor('UTC'), 'UTC');
  assert.equal(timezoneChoiceFor('Asia/Kolkata'), CUSTOM_TIMEZONE);
  assert.equal(resolveTimezoneSelection(AUTO_TIMEZONE, '', 'Asia/Tokyo'), 'Asia/Tokyo');
  assert.equal(resolveTimezoneSelection(CUSTOM_TIMEZONE, ' Asia/Kolkata '), 'Asia/Kolkata');
  assert.equal(validTimezone('Not/AZone'), false);
  assert.throws(() => resolveTimezoneSelection(CUSTOM_TIMEZONE, 'Not/AZone'), /timezoneInvalid/);
});

test('transaction query is explicit and preserves all MyFund filters and pagination', () => {
  const query = accountTransactionsQuery({ type: 'consume', date_from: '2026-10-01', date_to: '2026-10-31', min_points: 0, max_points: 100, page: 2, page_size: 10, user_id: 4, token: 'never' });
  const params = new URLSearchParams(query);
  assert.equal(params.get('min_points'), '0'); assert.equal(params.get('page'), '2');
  assert.equal(params.get('date_from'), '2026-10-01'); assert.equal(params.has('user_id'), false); assert.equal(params.has('token'), false);
  assert.deepEqual(normalizePointTransactions({ items: [{ id: 1 }], total: 25 }), { items: [{ id: 1 }], total: 25 });
  assert.deepEqual(normalizePointSummary({ balance: -2, total_consumed: '10', total_granted: 'invalid' }), { balance: -2, total_granted: 0, total_consumed: 10, recharge_total: 0 });
});

test('checkout is the existing fixed merchant with validated amounts and encoded account', () => {
  const url = new URL(buildAccountCheckoutUrl('测试&money=1', 25));
  assert.equal(url.origin, 'https://by.1234500000.com'); assert.equal(url.searchParams.get('money'), '25'); assert.equal(url.searchParams.get('ex'), '测试&money=1');
  assert.throws(() => buildAccountCheckoutUrl('', 25)); assert.throws(() => buildAccountCheckoutUrl('owner', 1));
});

test('account timestamps preserve MyFund Beijing SQL contract and timezone preference', () => {
  assert.equal(formatAccountTime('invalid', 'UTC'), '—');
  assert.match(formatAccountTime('2026-10-31 08:00:00', 'UTC', 'en'), /12:00 AM/);
  assert.match(formatAccountTime('2026-10-31T00:00:00Z', 'Asia/Shanghai', 'en'), /8:00 AM/);
});

test('general owns timezone and appearance, account management has no timezone editor', () => {
  const settings = readFileSync(new URL('../components/SettingsDialog.jsx', import.meta.url), 'utf8');
  const account = readFileSync(new URL('../components/AccountManagementDialog.jsx', import.meta.url), 'utf8');
  assert.match(settings, /accountApi\.patch\(\{ preferences: \{ timezone \} \}\)/);
  assert.match(settings, /setThemePreference\(event\.target\.value\)/);
  assert.match(settings, /setLanguage\(event\.target\.value\)/);
  assert.match(settings, /profile\.email/);
  assert.equal(account.includes('timezoneChoice'), false);
  assert.match(account, /accountApi\.password/); assert.match(account, /accountApi\.emailRequest/); assert.match(account, /accountApi\.emailVerify/);
  const recharge = readFileSync(new URL('../components/RechargeDialog.jsx', import.meta.url), 'utf8');
  assert.match(account, /accountApi\.transactions/); assert.match(account, /<RechargeDialog/); assert.match(recharge, /bridge\.openCheckout/);
  assert.equal(accountSettingsText('zh', 'general'), '通用'); assert.equal(accountSettingsText('en', 'general'), 'General');
});
