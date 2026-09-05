import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { isAccessibleAvatarUrl, resolveAvatarImageSrc } from '../api/client.js';

describe('isAccessibleAvatarUrl', () => {
  it('accepts public API path and http(s)', () => {
    assert.equal(isAccessibleAvatarUrl('/api/user/avatar'), true);
    assert.equal(isAccessibleAvatarUrl('https://cdn.example/a.png'), true);
  });

  it('rejects filesystem absolute paths used by old uploads', () => {
    assert.equal(isAccessibleAvatarUrl('/root/workspace/ai-agent-platform/data/uploads/1/avatar.png'), false);
    assert.equal(isAccessibleAvatarUrl('/home/user/data/uploads/1/avatar.png'), false);
    assert.equal(isAccessibleAvatarUrl('C:\\data\\uploads\\avatar.png'), false);
    assert.equal(isAccessibleAvatarUrl(null), false);
    assert.equal(isAccessibleAvatarUrl(''), false);
  });
});

describe('resolveAvatarImageSrc', () => {
  it('never places the long-lived JWT in an avatar URL', () => {
    assert.equal(
      resolveAvatarImageSrc('/api/user/avatar', { token: 'jwt.token', version: 123 }),
      '/api/user/avatar?v=123',
    );
  });

  it('appends a short-lived signature only to a local avatar path', () => {
    assert.equal(
      resolveAvatarImageSrc('/api/user/avatar', {
        fileQs: 'uid=7&exp=9999999999&sig=signed&p=avatar',
      }),
      '/api/user/avatar?uid=7&exp=9999999999&sig=signed&p=avatar',
    );
    assert.equal(
      resolveAvatarImageSrc('https://cdn.example/a.png', {
        fileQs: 'uid=7&exp=9999999999&sig=signed&p=avatar',
      }),
      'https://cdn.example/a.png',
    );
  });

  it('omits token when logged out and still adds version', () => {
    assert.equal(
      resolveAvatarImageSrc('/api/user/avatar', { version: 99 }),
      '/api/user/avatar?v=99',
    );
  });

  it('returns empty string for legacy absolute paths so UI falls back to text', () => {
    assert.equal(
      resolveAvatarImageSrc('/root/workspace/data/uploads/1/avatar.png', {
        token: 'jwt.token',
        version: 1,
      }),
      '',
    );
  });
});
