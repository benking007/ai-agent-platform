import assert from 'node:assert/strict';
import test from 'node:test';
import { authorizationReturn } from '../../../shared/data-platform/authorization.js';

test('login only resumes a fresh same-origin data authorization path', () => {
  const now = 1000000;
  const read = (path, createdAt = now) => authorizationReturn({ getItem: () => JSON.stringify({ path, createdAt }) }, now);
  assert.equal(read('/data-platform/authorize?state=proof'), '/data-platform/authorize?state=proof');
  for (const path of ['https://evil.example', '//evil.example', '/data-platform/authorize\\evil?x=1', '/other']) assert.equal(read(path), '');
  assert.equal(read('/data-platform/authorize?state=old', now - 300001), '');
  assert.equal(read('/data-platform/authorize?state=future', now + 1), '');
});
