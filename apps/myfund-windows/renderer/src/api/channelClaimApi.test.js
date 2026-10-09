import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { generateChannelClaimCode } from './channelClaimApi.js';
import { ApiError, resetSessionExpiredGuardForTests, resetMaintenanceHandlerForTests, setMaintenanceHandler } from './client.js';
import { claimCodeErrorKey } from '../lib/channelClaimCode.js';
import { translate } from '../lib/i18n.js';

describe('channel claim API through the existing authenticated client', () => {
  const originalFetch = globalThis.fetch;
  const originalStorage = globalThis.localStorage;
  const originalWindow = globalThis.window;
  const data = { code: '012345', expires_in: 600, expires_at: '2026-09-24T08:10:00Z' };
  let requests;
  let redirects;

  beforeEach(() => {
    requests = [];
    redirects = [];
    const values = new Map([['myfund_token', 'test.jwt'], ['myfund_user', '{"id":1}']]);
    globalThis.localStorage = {
      get length() { return values.size; },
      key: (i) => [...values.keys()][i],
      getItem: (key) => values.get(key) ?? null,
      removeItem: (key) => values.delete(key),
    };
    globalThis.window = { location: { pathname: '/settings', assign: (url) => redirects.push(url) } };
    resetSessionExpiredGuardForTests();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    if (originalStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = originalStorage;
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
    resetSessionExpiredGuardForTests();
    resetMaintenanceHandlerForTests();
  });

  function respond(status, body) {
    globalThis.fetch = async (url, options) => {
      requests.push({ url, options });
      return new Response(JSON.stringify(body), { status, headers: { 'Cache-Control': 'no-store' } });
    };
  }

  it('POSTs with Bearer JWT and unwraps the success envelope without losing leading zeroes', async () => {
    respond(200, { code: 'ok', data });
    assert.deepEqual(await generateChannelClaimCode(), data);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].url, '/api/user/channel-claim-code');
    assert.equal(requests[0].options.method, 'POST');
    assert.equal(requests[0].options.headers.Authorization, 'Bearer test.jwt');
    assert.equal(requests[0].options.body, undefined);
  });

  it('preserves the 429 detail and supplies the required rate-limit message', async () => {
    respond(429, { code: 'RATE_LIMITED', detail: '操作过于频繁，请十分钟后再试' });
    await assert.rejects(generateChannelClaimCode(), (err) => {
      assert.equal(err.status, 429);
      assert.equal(err.data.detail, '操作过于频繁，请十分钟后再试');
      assert.equal(translate(claimCodeErrorKey(err), {}, 'zh'), '生成过于频繁，请稍后再试');
      return true;
    });
    assert.equal(requests.length, 1, 'generation must not automatically retry');
  });

  it('shows disabled for 503 without triggering global maintenance or returning a code', async () => {
    let maintenance = false;
    setMaintenanceHandler(() => { maintenance = true; });
    respond(503, { code: 'CHANNEL_IDENTITY_DISABLED', detail: '渠道身份认领尚未启用' });
    await assert.rejects(generateChannelClaimCode(), (err) => {
      assert.equal(err.status, 503);
      assert.equal(err.data.detail, '渠道身份认领尚未启用');
      assert.equal(claimCodeErrorKey(err), 'settings.claimCode.disabled');
      return true;
    });
    assert.equal(maintenance, false);
  });

  it('uses existing 401 session cleanup and login redirect', async () => {
    respond(401, { code: 'AUTH_REQUIRED', detail: '请先登录' });
    await assert.rejects(generateChannelClaimCode(), (err) => err.status === 401);
    assert.equal(globalThis.localStorage.getItem('myfund_token'), null);
    assert.deepEqual(redirects, ['/login?expired=1']);
  });

  for (const status of [403, 503]) {
    it(`distinguishes AUTH_UNAVAILABLE (${status}) from a disabled feature`, async () => {
      respond(status, { code: 'AUTH_UNAVAILABLE', detail: '鉴权服务暂时不可用' });
      await assert.rejects(generateChannelClaimCode(), (err) => {
        assert.equal(claimCodeErrorKey(err), 'settings.claimCode.authUnavailable');
        assert.equal(err.data.detail, '鉴权服务暂时不可用');
        return true;
      });
      assert.deepEqual(redirects, []);
    });
  }

  it('rejects malformed success payloads instead of showing a fake code', async () => {
    for (const invalid of [
      { ...data, code: 12345 }, { ...data, code: '12345' },
      { ...data, expires_at: 'invalid' }, { ...data, expires_in: 0 },
    ]) {
      respond(200, { code: 'ok', data: invalid });
      await assert.rejects(generateChannelClaimCode(), (err) => err instanceof ApiError
        && err.data.code === 'INVALID_CLAIM_CODE_RESPONSE');
    }
    respond(200, data);
    await assert.rejects(generateChannelClaimCode(), ApiError);
  });
});
