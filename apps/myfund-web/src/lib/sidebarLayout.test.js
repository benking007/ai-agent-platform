import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { ART_COLLAPSED_KEY } from './artifactsLayout.js';
import {
  RAIL_HIDDEN,
  RAIL_VISIBLE,
  SIDEBAR_ADMIN_OPEN_KEY,
  SIDEBAR_COLLAPSED_KEY,
  SIDEBAR_DEFAULT,
  SIDEBAR_MAX,
  SIDEBAR_MIN,
  SIDEBAR_MOBILE_MQ,
  SIDEBAR_RAIL_W,
  SIDEBAR_WIDTH_KEY,
  clampSidebarWidth,
  initialSidebarCollapsed,
  readSidebarAdminOpenPref,
  readSidebarCollapsedPref,
  readSidebarWidthPref,
  shouldPersistSidebarCollapsed,
  shouldShowDesktopRail,
  shouldShowSidebarFab,
  shouldShowSidebarMask,
  shouldShowSidebarResizeHandle,
  sidebarAsideClassNames,
  sidebarCollapsedAfterViewportChange,
  sidebarShellClassNames,
  sidebarWidthFromDrag,
  sidebarWidthPx,
  writeSidebarAdminOpenPref,
  writeSidebarCollapsedPref,
  writeSidebarWidthPref,
} from './sidebarLayout.js';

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

describe('sidebar storage key isolation', () => {
  it('uses dedicated key, independent from artifacts tree', () => {
    assert.equal(SIDEBAR_COLLAPSED_KEY, 'myfund.sidebar.collapsed');
    assert.equal(ART_COLLAPSED_KEY, 'myfund.artifacts.collapsed');
    assert.notEqual(SIDEBAR_COLLAPSED_KEY, ART_COLLAPSED_KEY);
  });

  it('does not clobber artifacts key when writing', () => {
    const storage = memStorage({ [ART_COLLAPSED_KEY]: '0' });
    writeSidebarCollapsedPref(storage, true);
    assert.equal(storage.getItem(ART_COLLAPSED_KEY), '0');
    assert.equal(storage.getItem(SIDEBAR_COLLAPSED_KEY), '1');
  });

  it('width key is dedicated and does not clobber collapsed / artifacts', () => {
    assert.equal(SIDEBAR_WIDTH_KEY, 'myfund.sidebar.width');
    assert.notEqual(SIDEBAR_WIDTH_KEY, SIDEBAR_COLLAPSED_KEY);
    assert.notEqual(SIDEBAR_WIDTH_KEY, ART_COLLAPSED_KEY);
    const storage = memStorage({
      [ART_COLLAPSED_KEY]: '0',
      [SIDEBAR_COLLAPSED_KEY]: '1',
    });
    writeSidebarWidthPref(storage, 360);
    assert.equal(storage.getItem(ART_COLLAPSED_KEY), '0');
    assert.equal(storage.getItem(SIDEBAR_COLLAPSED_KEY), '1');
    assert.equal(storage.getItem(SIDEBAR_WIDTH_KEY), '360');
  });

  it('admin group defaults collapsed and uses a dedicated persist key', () => {
    assert.equal(SIDEBAR_ADMIN_OPEN_KEY, 'myfund_sidebar_admin_open');
    assert.notEqual(SIDEBAR_ADMIN_OPEN_KEY, SIDEBAR_COLLAPSED_KEY);
    assert.equal(readSidebarAdminOpenPref(memStorage()), false);
    assert.equal(readSidebarAdminOpenPref(memStorage({ [SIDEBAR_ADMIN_OPEN_KEY]: '0' })), false);
    assert.equal(readSidebarAdminOpenPref(memStorage({ [SIDEBAR_ADMIN_OPEN_KEY]: '1' })), true);
    const storage = memStorage({ [SIDEBAR_COLLAPSED_KEY]: '1' });
    writeSidebarAdminOpenPref(storage, true);
    assert.equal(storage.getItem(SIDEBAR_ADMIN_OPEN_KEY), '1');
    assert.equal(storage.getItem(SIDEBAR_COLLAPSED_KEY), '1');
    writeSidebarAdminOpenPref(storage, false);
    assert.equal(storage.getItem(SIDEBAR_ADMIN_OPEN_KEY), '0');
  });
});

describe('sidebar resize clamp + persist', () => {
  it('clamps to 240–400 inclusive', () => {
    assert.equal(clampSidebarWidth(239), SIDEBAR_MIN);
    assert.equal(clampSidebarWidth(240), 240);
    assert.equal(clampSidebarWidth(288), 288);
    assert.equal(clampSidebarWidth(400), 400);
    assert.equal(clampSidebarWidth(401), SIDEBAR_MAX);
    assert.equal(clampSidebarWidth(9999), SIDEBAR_MAX);
  });

  it('falls back to default on non-finite', () => {
    assert.equal(clampSidebarWidth(NaN), SIDEBAR_DEFAULT);
    assert.equal(clampSidebarWidth(undefined), SIDEBAR_DEFAULT);
    assert.equal(clampSidebarWidth('x'), SIDEBAR_DEFAULT);
    assert.equal(SIDEBAR_DEFAULT, 288);
  });

  it('pointer delta is clamped to 240–400', () => {
    assert.equal(sidebarWidthFromDrag({ startWidth: 288, startX: 300, clientX: 350 }), 338);
    assert.equal(sidebarWidthFromDrag({ startWidth: 288, startX: 300, clientX: 0 }), SIDEBAR_MIN);
    assert.equal(sidebarWidthFromDrag({ startWidth: 288, startX: 300, clientX: 900 }), SIDEBAR_MAX);
  });

  it('reads stored width, default 288, clamps out-of-range', () => {
    assert.equal(readSidebarWidthPref(memStorage()), SIDEBAR_DEFAULT);
    assert.equal(readSidebarWidthPref(memStorage({ [SIDEBAR_WIDTH_KEY]: '360' })), 360);
    assert.equal(readSidebarWidthPref(memStorage({ [SIDEBAR_WIDTH_KEY]: '180' })), SIDEBAR_MIN);
    assert.equal(readSidebarWidthPref(memStorage({ [SIDEBAR_WIDTH_KEY]: '999' })), SIDEBAR_MAX);
    assert.equal(readSidebarWidthPref(memStorage({ [SIDEBAR_WIDTH_KEY]: 'nope' })), SIDEBAR_DEFAULT);
  });

  it('hides handle when collapsed or mobile; expanded desktop uses clamped width', () => {
    assert.equal(shouldShowSidebarResizeHandle({ collapsed: false, isMobile: false }), true);
    assert.equal(shouldShowSidebarResizeHandle({ collapsed: true, isMobile: false }), false);
    assert.equal(shouldShowSidebarResizeHandle({ collapsed: false, isMobile: true }), false);
    assert.equal(sidebarWidthPx({ collapsed: false, isMobile: false, width: 180 }), SIDEBAR_MIN);
    assert.equal(sidebarWidthPx({ collapsed: false, isMobile: false, width: 500 }), SIDEBAR_MAX);
    assert.equal(sidebarWidthPx({ collapsed: true, isMobile: false, width: 360 }), undefined);
    assert.equal(sidebarWidthPx({ collapsed: false, isMobile: true, width: 360 }), undefined);
  });
});

describe('sidebar collapsed state machine', () => {
  it('mobile initial is always collapsed (storage ignored, not written)', () => {
    const storage = memStorage({ [SIDEBAR_COLLAPSED_KEY]: '0' });
    assert.equal(initialSidebarCollapsed({ isMobile: true, storage }), true);
    assert.equal(shouldPersistSidebarCollapsed({ isMobile: true }), false);
  });

  it('desktop initial reads storage, default expanded', () => {
    assert.equal(initialSidebarCollapsed({ isMobile: false, storage: memStorage() }), false);
    assert.equal(
      initialSidebarCollapsed({ isMobile: false, storage: memStorage({ [SIDEBAR_COLLAPSED_KEY]: '1' }) }),
      true,
    );
    assert.equal(
      initialSidebarCollapsed({ isMobile: false, storage: memStorage({ [SIDEBAR_COLLAPSED_KEY]: '0' }) }),
      false,
    );
  });

  it('viewport change: mobile forces collapse; desktop restores pref', () => {
    const storage = memStorage({ [SIDEBAR_COLLAPSED_KEY]: '0' });
    assert.equal(sidebarCollapsedAfterViewportChange({ isMobile: true, storage }), true);
    assert.equal(sidebarCollapsedAfterViewportChange({ isMobile: false, storage }), false);
    writeSidebarCollapsedPref(storage, true);
    assert.equal(readSidebarCollapsedPref(storage), true);
    assert.equal(sidebarCollapsedAfterViewportChange({ isMobile: false, storage }), true);
  });

  it('persists only on desktop', () => {
    assert.equal(shouldPersistSidebarCollapsed({ isMobile: true }), false);
    assert.equal(shouldPersistSidebarCollapsed({ isMobile: false }), true);
  });
});

describe('sidebar chrome visibility', () => {
  it('FAB only when mobile + collapsed; mask only when mobile drawer open', () => {
    assert.equal(shouldShowSidebarFab({ isMobile: true, collapsed: true }), true);
    assert.equal(shouldShowSidebarFab({ isMobile: true, collapsed: false }), false);
    assert.equal(shouldShowSidebarFab({ isMobile: false, collapsed: true }), false);
    assert.equal(shouldShowSidebarMask({ isMobile: true, collapsed: false }), true);
    assert.equal(shouldShowSidebarMask({ isMobile: true, collapsed: true }), false);
    assert.equal(shouldShowSidebarMask({ isMobile: false, collapsed: false }), false);
  });

  it('desktop rail is 64px collapsed, not used on mobile', () => {
    assert.equal(SIDEBAR_RAIL_W, 64);
    assert.equal(shouldShowDesktopRail({ isMobile: false, collapsed: true }), true);
    assert.equal(shouldShowDesktopRail({ isMobile: false, collapsed: false }), false);
    assert.equal(shouldShowDesktopRail({ isMobile: true, collapsed: true }), false);
  });

  it('rail shows icons/avatar only; sessions/labels/build hidden', () => {
    assert.deepEqual(RAIL_VISIBLE, ['logo-mark', 'nav-icons', 'collapse-btn', 'avatar']);
    assert.ok(RAIL_HIDDEN.includes('sessions'));
    assert.ok(RAIL_HIDDEN.includes('nav-labels'));
    assert.ok(RAIL_HIDDEN.includes('build'));
    assert.ok(RAIL_HIDDEN.includes('logo-text'));
  });
});

describe('sidebar class names', () => {
  it('desktop collapsed → rail class, no drawer', () => {
    assert.equal(
      sidebarAsideClassNames({ isMobile: false, collapsed: true }),
      'sidebar is-collapsed',
    );
    assert.equal(
      sidebarShellClassNames({ isMobile: false, collapsed: true }),
      'app-shell is-sidebar-collapsed',
    );
  });

  it('mobile closed → hidden sidebar + FAB surface; open → drawer + mask', () => {
    assert.equal(
      sidebarAsideClassNames({ isMobile: true, collapsed: true }),
      'sidebar is-mobile',
    );
    assert.equal(
      sidebarShellClassNames({ isMobile: true, collapsed: true }),
      'app-shell is-mobile is-sidebar-collapsed',
    );
    assert.equal(
      sidebarAsideClassNames({ isMobile: true, collapsed: false }),
      'sidebar is-mobile is-drawer-open',
    );
    assert.equal(
      sidebarShellClassNames({ isMobile: true, collapsed: false }),
      'app-shell is-mobile is-drawer-open',
    );
  });

  it('uses the same mobile breakpoint as artifacts', () => {
    assert.equal(SIDEBAR_MOBILE_MQ, '(max-width: 767px)');
  });
});
