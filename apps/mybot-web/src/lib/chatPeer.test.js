import assert from 'node:assert/strict';
import test from 'node:test';
import { peerForFocus } from './chatPeer.js';

test('opening A expert thread then switching to B cannot present or request A call', () => {
  const delivery = { call_id: 'expert-A', status: 'succeeded' };
  const selection = { botId: '1', delivery };
  assert.equal(peerForFocus(selection, '1'), delivery);
  // The first render with B params is already safe before the reset layout effect.
  const peerOnB = peerForFocus(selection, '2');
  assert.equal(peerOnB, null);
  const requested = [];
  if (peerOnB) requested.push({ botId: '2', callId: peerOnB.call_id });
  assert.deepEqual(requested, []);
  assert.equal(Boolean(peerOnB), false); // main thread remains visible, composer stays mounted
  assert.equal(peerForFocus(null, '1'), null);
  assert.equal(peerForFocus(selection, null), null);
});
