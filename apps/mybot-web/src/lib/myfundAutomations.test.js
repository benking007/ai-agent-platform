import assert from 'node:assert/strict';
import test from 'node:test';

import { MYFUND_AUTOMATIONS_ORIGIN, myfundAutomationsUrl } from './myfundAutomations.js';

test('advanced edit opens myfund Automations in a stable production path', () => {
  assert.equal(MYFUND_AUTOMATIONS_ORIGIN, 'https://myfund.work');
  assert.equal(myfundAutomationsUrl(), 'https://myfund.work/automations');
  assert.equal(myfundAutomationsUrl(44), 'https://myfund.work/automations/44/edit');
  assert.equal(myfundAutomationsUrl('a/b'), 'https://myfund.work/automations/a%2Fb/edit');
});
