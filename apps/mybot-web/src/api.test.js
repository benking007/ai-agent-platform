import assert from 'node:assert/strict';
import test from 'node:test';

import { authApi } from './api.js';

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function withFetch(handler) {
  const original = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options });
    return handler(url, options);
  };
  return {
    calls,
    restore() {
      globalThis.fetch = original;
    },
  };
}

test('login posts email, password and captcha fields', async () => {
  const mock = withFetch(() => jsonResponse({ token: 'tok' }));
  try {
    const data = await authApi.login({
      email: 'ben@example.com',
      password: 'secret',
      captcha_id: 'cid-1',
      captcha_text: 'AB12',
    });
    assert.equal(data.token, 'tok');
    assert.equal(mock.calls.length, 1);
    assert.equal(mock.calls[0].url, '/api/auth/login');
    assert.equal(mock.calls[0].options.method, 'POST');
    assert.deepEqual(JSON.parse(mock.calls[0].options.body), {
      email: 'ben@example.com',
      password: 'secret',
      captcha_id: 'cid-1',
      captcha_text: 'AB12',
    });
  } finally {
    mock.restore();
  }
});

test('captcha, loginCode and loginCodeVerify hit the auth endpoints', async () => {
  const mock = withFetch((url) => {
    if (url === '/api/auth/captcha') {
      return jsonResponse({ captcha_id: 'c', captcha_image: 'abc' });
    }
    if (url === '/api/auth/login/code') return jsonResponse({ sent: true });
    if (url === '/api/auth/login/code/verify') return jsonResponse({ token: 'jwt' });
    return jsonResponse({ detail: 'unexpected' }, 500);
  });
  try {
    const captcha = await authApi.captcha();
    assert.equal(captcha.captcha_id, 'c');
    assert.equal(mock.calls[0].url, '/api/auth/captcha');

    const sent = await authApi.loginCode({
      email: 'ben@example.com',
      captcha_id: 'cid-2',
      captcha_text: 'XY9',
    });
    assert.deepEqual(sent, { sent: true });
    assert.equal(mock.calls[1].url, '/api/auth/login/code');
    assert.deepEqual(JSON.parse(mock.calls[1].options.body), {
      email: 'ben@example.com',
      captcha_id: 'cid-2',
      captcha_text: 'XY9',
    });

    const verified = await authApi.loginCodeVerify({
      email: 'ben@example.com',
      code: '12345678',
    });
    assert.equal(verified.token, 'jwt');
    assert.equal(mock.calls[2].url, '/api/auth/login/code/verify');
    assert.deepEqual(JSON.parse(mock.calls[2].options.body), {
      email: 'ben@example.com',
      code: '12345678',
    });
  } finally {
    mock.restore();
  }
});
