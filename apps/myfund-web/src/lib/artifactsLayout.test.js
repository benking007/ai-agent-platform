import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  ART_COLLAPSED_KEY,
  ART_TREE_DEFAULT,
  ART_TREE_MAX,
  ART_TREE_MIN,
  ART_TREE_RAIL,
  ancestorDirPaths,
  clampTreeWidth,
  collapsedAfterViewportChange,
  initialCollapsed,
  readArtifactsPathQuery,
  readCollapsedPref,
  shouldPersistCollapsed,
  shouldShowResizeHandle,
  stripPathQuery,
  treeWidthFromDrag,
  treeWidthPx,
  writeCollapsedPref,
} from './artifactsLayout.js';

function memStorage(seed = {}) {
  const map = { ...seed };
  return {
    getItem: (k) => (k in map ? map[k] : null),
    setItem: (k, v) => {
      map[k] = String(v);
    },
    _map: map,
  };
}

describe('clampTreeWidth', () => {
  it('clamps to 200–420 inclusive', () => {
    assert.equal(clampTreeWidth(199), ART_TREE_MIN);
    assert.equal(clampTreeWidth(200), 200);
    assert.equal(clampTreeWidth(300), 300);
    assert.equal(clampTreeWidth(420), 420);
    assert.equal(clampTreeWidth(421), ART_TREE_MAX);
    assert.equal(clampTreeWidth(9999), ART_TREE_MAX);
  });

  it('falls back to default on non-finite', () => {
    assert.equal(clampTreeWidth(NaN), ART_TREE_DEFAULT);
    assert.equal(clampTreeWidth(undefined), ART_TREE_DEFAULT);
    assert.equal(clampTreeWidth('x'), ART_TREE_DEFAULT);
  });

  it('pointer delta is clamped to 200–420', () => {
    assert.equal(treeWidthFromDrag({ startWidth: 300, startX: 400, clientX: 450 }), 350);
    assert.equal(treeWidthFromDrag({ startWidth: 300, startX: 400, clientX: 100 }), ART_TREE_MIN);
    assert.equal(treeWidthFromDrag({ startWidth: 300, startX: 400, clientX: 900 }), ART_TREE_MAX);
  });
});

describe('collapsed state machine', () => {
  it('uses dedicated localStorage key', () => {
    assert.equal(ART_COLLAPSED_KEY, 'myfund.artifacts.collapsed');
    assert.equal(ART_COLLAPSED_KEY.startsWith('myfund_'), false);
  });

  it('mobile initial is always collapsed (storage ignored)', () => {
    const storage = memStorage({ [ART_COLLAPSED_KEY]: '0' });
    assert.equal(initialCollapsed({ isMobile: true, storage }), true);
  });

  it('desktop initial reads storage, default false', () => {
    assert.equal(initialCollapsed({ isMobile: false, storage: memStorage() }), false);
    assert.equal(
      initialCollapsed({ isMobile: false, storage: memStorage({ [ART_COLLAPSED_KEY]: '1' }) }),
      true,
    );
    assert.equal(
      initialCollapsed({ isMobile: false, storage: memStorage({ [ART_COLLAPSED_KEY]: '0' }) }),
      false,
    );
  });

  it('viewport change: mobile forces collapse; desktop restores pref', () => {
    const storage = memStorage({ [ART_COLLAPSED_KEY]: '0' });
    assert.equal(collapsedAfterViewportChange({ isMobile: true, storage }), true);
    assert.equal(collapsedAfterViewportChange({ isMobile: false, storage }), false);
    writeCollapsedPref(storage, true);
    assert.equal(readCollapsedPref(storage), true);
    assert.equal(collapsedAfterViewportChange({ isMobile: false, storage }), true);
  });

  it('persists only on desktop', () => {
    assert.equal(shouldPersistCollapsed({ isMobile: true }), false);
    assert.equal(shouldPersistCollapsed({ isMobile: false }), true);
  });
});

describe('resize handle + rail width', () => {
  it('hides handle when collapsed or mobile', () => {
    assert.equal(shouldShowResizeHandle({ collapsed: false, isMobile: false }), true);
    assert.equal(shouldShowResizeHandle({ collapsed: true, isMobile: false }), false);
    assert.equal(shouldShowResizeHandle({ collapsed: false, isMobile: true }), false);
  });

  it('desktop expanded uses clamped width; rail is 44; mobile defers to CSS', () => {
    assert.equal(treeWidthPx({ collapsed: false, isMobile: false, width: 180 }), 200);
    assert.equal(treeWidthPx({ collapsed: false, isMobile: false, width: 500 }), 420);
    assert.equal(treeWidthPx({ collapsed: true, isMobile: false, width: 300 }), ART_TREE_RAIL);
    assert.equal(treeWidthPx({ collapsed: false, isMobile: true, width: 300 }), undefined);
  });
});

describe('artifacts ?path= query', () => {
  it('reads / strips path and lists ancestor dirs', () => {
    assert.equal(readArtifactsPathQuery('?path=reports/w6.md'), 'reports/w6.md');
    assert.equal(readArtifactsPathQuery('path=a.md&x=1'), 'a.md');
    assert.equal(readArtifactsPathQuery(''), '');
    assert.equal(stripPathQuery('?path=a.md&tab=1'), '?tab=1');
    assert.equal(stripPathQuery('?path=a.md&run_id=12'), '?run_id=12');
    assert.equal(stripPathQuery('?path=a.md'), '');
    assert.deepEqual(ancestorDirPaths('reports/2026/w6.md'), ['reports', 'reports/2026']);
    assert.deepEqual(ancestorDirPaths('w6.md'), []);
  });
});
