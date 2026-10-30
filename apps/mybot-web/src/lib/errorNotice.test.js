import assert from 'node:assert/strict';
import test from 'node:test';
import { translate } from './i18n.js';
import { describeError, errorStatus } from './errorNotice.js';

const failure = (status, message = '<html>proxy failure</html>') => Object.assign(new Error(message), { status });

test('HTTP status survives structured errors and legacy localized request messages', () => {
  assert.equal(errorStatus(failure(502)), 502);
  assert.equal(errorStatus({ statusCode: 403 }), 403);
  for (const message of ['Request failed (502)', '请求失败（502）', 'HTTP 502', 'status code: 502']) {
    assert.equal(errorStatus(message), 502, message);
  }
  assert.equal(errorStatus('Invalid token 40101'), 0);
});

test('system errors select actionable categories without exposing response internals', () => {
  for (const [status, kind] of [[401, 'session'], [403, 'permission'], [404, 'missing'], [408, 'timeout'], [429, 'rate'], [500, 'server'], [502, 'server'], [504, 'timeout']]) {
    const copy = describeError(failure(status));
    assert.equal(copy.kind, kind);
    assert.equal(copy.detail, `HTTP ${status}`);
    assert.doesNotMatch(copy.description, /html|proxy/);
    assert.equal(copy.requiresLogin, status === 401);
  }
});

test('fetch failures, stalled streams and browser offline get connection guidance', () => {
  for (const error of [new TypeError('Failed to fetch'), new Error('Load failed'), new Error('NetworkError'), { recoverableNetwork: true }]) {
    assert.equal(describeError(error).kind, 'network');
  }
  assert.equal(describeError(new Error('request timed out')).kind, 'timeout');
  assert.equal(describeError(new Error('Internal Server Error')).kind, 'server');
  assert.equal(describeError(failure(401), 'zh', { offline: true }).kind, 'session');
  assert.equal(describeError('请输入机器人名称', 'zh', { offline: true }).description, '请输入机器人名称');
  assert.equal(describeError(new TypeError('Failed to fetch'), 'zh', { offline: true }).kind, 'offline');
});

test('known local validation copy remains useful, but internal JSON and traces never reach users', () => {
  assert.equal(describeError('请输入机器人名称').description, '请输入机器人名称');
  for (const raw of ['{"detail":"database password hidden"}', '[{"secret":"hidden"}]', 'TypeError: internal method', '<html>private upstream</html>', 'Traceback\n private.py']) {
    const copy = describeError(new Error(raw), 'en');
    assert.doesNotMatch(copy.description, /database|password|private|TypeError|secret|html/i);
    assert.equal(copy.detail, '');
  }
});

test('error chrome follows both language switches and never leaks untranslated backend copy', () => {
  const error = failure(502);
  assert.match(describeError(error, 'zh').title, /服务/);
  assert.equal(describeError(error, 'en').title, 'The service is temporarily unavailable');
  assert.equal(describeError(error, 'zh').title, describeError(error).title);
  assert.doesNotMatch(describeError('内部错误内容', 'en').description, /[\u3400-\u9fff]/);
  assert.match(describeError('Unknown internal detail', 'zh').description, /[\u3400-\u9fff]/);
  const chinese = translate('login.badEmail', {}, 'zh');
  const english = translate('login.badEmail', {}, 'en');
  assert.equal(describeError(chinese, 'en').description, english);
  assert.equal(describeError(english, 'zh').description, chinese);
});

test('incorrect login credentials do not send the login page into a session-expired loop', () => {
  const copy = describeError(failure(401, '邮箱或密码错误'), 'zh', { sessionRecovery: false });
  assert.equal(copy.kind, 'validation');
  assert.equal(copy.requiresLogin, false);
  assert.equal(copy.description, '邮箱或密码错误');
});
