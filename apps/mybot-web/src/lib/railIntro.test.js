import assert from 'node:assert/strict';
import test from 'node:test';

import { applyRailIntro, hoverFromTouch } from './railIntro.js';

const card = (id, top = 10, left = 80) => ({ id, top, left });

test('selecting a rail bot dismisses the open intro and does not reopen it', () => {
  const open = { intro: card('tech'), suppressId: null };
  const selected = applyRailIntro(open, { type: 'select', id: 'other' });
  assert.equal(selected.intro, null);
  assert.equal(selected.suppressId, 'other');

  const afterRoute = applyRailIntro(selected, { type: 'route' });
  assert.equal(afterRoute.intro, null);
  assert.equal(afterRoute.suppressId, 'other');

  const stuck = applyRailIntro(afterRoute, {
    type: 'show',
    id: 'other',
    top: 40,
    left: 90,
    touch: false,
  });
  assert.equal(stuck, afterRoute);

  const left = applyRailIntro(afterRoute, { type: 'hide', id: 'other' });
  assert.equal(left.suppressId, null);
  const nextHover = applyRailIntro(left, {
    type: 'show',
    id: 'tech',
    top: 12,
    left: 84,
    touch: false,
  });
  assert.deepEqual(nextHover.intro, card('tech', 12, 84));
});

test('a touch tap never pins an intro card', () => {
  const open = { intro: card('tech'), suppressId: null };
  const tapped = applyRailIntro(open, {
    type: 'show',
    id: 'other',
    top: 20,
    left: 90,
    touch: true,
  });
  assert.equal(tapped.intro, null);

  const fresh = applyRailIntro({ intro: null, suppressId: null }, {
    type: 'show',
    id: 'other',
    top: 20,
    left: 90,
    touch: true,
  });
  assert.equal(fresh.intro, null);
  assert.equal(fresh, applyRailIntro(fresh, { type: 'touch' }));
});

test('closing the mobile drawer clears a leftover intro', () => {
  const open = { intro: card('tech'), suppressId: 'tech' };
  assert.equal(applyRailIntro(open, { type: 'drawer', open: true }), open);
  const closed = applyRailIntro(open, { type: 'drawer', open: false });
  assert.equal(closed.intro, null);
  assert.equal(closed.suppressId, 'tech');
});

test('pointer moving between bots does not drop the newly shown intro', () => {
  const shown = applyRailIntro(
    { intro: null, suppressId: null },
    { type: 'show', id: '2', top: 30, left: 84, touch: false },
  );
  const raced = applyRailIntro(shown, { type: 'hide', id: '1' });
  assert.equal(raced, shown);
  assert.equal(shown.intro.id, '2');
});

test('hoverFromTouch treats a touch lock and synthetic mouse events as touch', () => {
  assert.equal(hoverFromTouch({ type: 'mouseenter' }, true), true);
  assert.equal(hoverFromTouch({ sourceCapabilities: { firesTouchEvents: true } }), true);
  assert.equal(hoverFromTouch({ nativeEvent: { pointerType: 'touch' } }), true);
  assert.equal(hoverFromTouch({ pointerType: 'mouse' }), false);
  assert.equal(hoverFromTouch(null), false);
});
