import { describe, it, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { handleAuthExpired, resetSessionExpiredGuardForTests } from './client.js';

function memoryStorage(initial = {}) {
  const data = { ...initial };
  return {
    get length() {
      return Object.keys(data).length;
    },
    key(i) {
      return Object.keys(data)[i] ?? null;
    },
    getItem(k) {
      return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null;
    },
    setItem(k, v) {
      data[k] = String(v);
    },
    removeItem(k) {
      delete data[k];
    },
  };
}

describe('handleAuthExpired', () => {
  beforeEach(() => {
    resetSessionExpiredGuardForTests();
  });

  it('clears myfund_* keys and redirects to login once', () => {
    const storage = memoryStorage({
      myfund_token: 'stale.jwt',
      myfund_user: '{"id":15}',
      other_app: 'keep',
    });
    const redirects = [];
    const first = handleAuthExpired({ storage, assign: (url) => redirects.push(url) });
    const second = handleAuthExpired({ storage, assign: (url) => redirects.push(url) });
    assert.equal(first, true);
    assert.equal(second, false);
    assert.equal(storage.getItem('myfund_token'), null);
    assert.equal(storage.getItem('myfund_user'), null);
    assert.equal(storage.getItem('other_app'), 'keep');
    assert.deepEqual(redirects, ['/login?expired=1']);
  });
});
