/** 应用侧边栏布局：桌面窄条 + 移动端抽屉状态机（与产物页左树独立）。 */

export const SIDEBAR_COLLAPSED_KEY = 'myfund.sidebar.collapsed';
export const SIDEBAR_WIDTH_KEY = 'myfund.sidebar.width';
export const SIDEBAR_ADMIN_OPEN_KEY = 'myfund_sidebar_admin_open';
export const SIDEBAR_MOBILE_MQ = '(max-width: 767px)';
export const SIDEBAR_RAIL_W = 64;
export const SIDEBAR_MIN = 240;
export const SIDEBAR_MAX = 400;
export const SIDEBAR_DEFAULT = 288;

/** 桌面窄条可见 / 隐藏（CSS 隐藏，保持 DOM）。 */
export const RAIL_VISIBLE = ['logo-mark', 'nav-icons', 'collapse-btn', 'avatar'];
export const RAIL_HIDDEN = [
  'logo-text',
  'search',
  'nav-labels',
  'sessions',
  'user-meta',
  'logout',
  'build',
];

export function readSidebarCollapsedPref(storage) {
  try {
    const v = storage?.getItem?.(SIDEBAR_COLLAPSED_KEY);
    if (v === '1' || v === 'true') return true;
    if (v === '0' || v === 'false') return false;
  } catch {
    /* private mode / disabled storage */
  }
  return false;
}

export function writeSidebarCollapsedPref(storage, collapsed) {
  try {
    storage?.setItem?.(SIDEBAR_COLLAPSED_KEY, collapsed ? '1' : '0');
  } catch {
    /* ignore quota / private mode */
  }
}

export function clampSidebarWidth(width) {
  const n = Number(width);
  if (!Number.isFinite(n)) return SIDEBAR_DEFAULT;
  return Math.min(SIDEBAR_MAX, Math.max(SIDEBAR_MIN, Math.round(n)));
}

/** pointermove：以 pointerdown 时的宽度 + Δx 计算，再夹到 240–400。 */
export function sidebarWidthFromDrag({ startWidth, startX, clientX }) {
  return clampSidebarWidth(Number(startWidth) + (Number(clientX) - Number(startX)));
}

export function readSidebarWidthPref(storage) {
  try {
    const v = storage?.getItem?.(SIDEBAR_WIDTH_KEY);
    if (v == null || v === '') return SIDEBAR_DEFAULT;
    return clampSidebarWidth(v);
  } catch {
    /* private mode / disabled storage */
  }
  return SIDEBAR_DEFAULT;
}

export function writeSidebarWidthPref(storage, width) {
  try {
    storage?.setItem?.(SIDEBAR_WIDTH_KEY, String(clampSidebarWidth(width)));
  } catch {
    /* ignore quota / private mode */
  }
}

/** 管理分组默认收起；仅 '1' / 'true' 视为展开。 */
export function readSidebarAdminOpenPref(storage) {
  try {
    const v = storage?.getItem?.(SIDEBAR_ADMIN_OPEN_KEY);
    return v === '1' || v === 'true';
  } catch {
    /* private mode / disabled storage */
  }
  return false;
}

export function writeSidebarAdminOpenPref(storage, open) {
  try {
    storage?.setItem?.(SIDEBAR_ADMIN_OPEN_KEY, open ? '1' : '0');
  } catch {
    /* ignore quota / private mode */
  }
}

export function shouldShowSidebarResizeHandle({ collapsed, isMobile }) {
  return Boolean(!collapsed && !isMobile);
}

/** 桌面展开用夹取宽度；收起 / 手机交给 CSS（64px / 抽屉宽）。 */
export function sidebarWidthPx({ collapsed, isMobile, width }) {
  if (isMobile) return undefined;
  if (collapsed) return undefined;
  return clampSidebarWidth(width);
}

/** 初始态：视口 < 768 强制收起且不写 storage；桌面读 localStorage。 */
export function initialSidebarCollapsed({ isMobile, storage }) {
  if (isMobile) return true;
  return readSidebarCollapsedPref(storage);
}

/** matchMedia 切换：进入移动端强制收起；回到桌面恢复保存偏好。 */
export function sidebarCollapsedAfterViewportChange({ isMobile, storage }) {
  if (isMobile) return true;
  return readSidebarCollapsedPref(storage);
}

export function shouldPersistSidebarCollapsed({ isMobile }) {
  return !isMobile;
}

export function shouldShowSidebarFab({ isMobile, collapsed }) {
  return Boolean(isMobile && collapsed);
}

export function shouldShowSidebarMask({ isMobile, collapsed }) {
  return Boolean(isMobile && !collapsed);
}

export function shouldShowDesktopRail({ isMobile, collapsed }) {
  return Boolean(!isMobile && collapsed);
}

export function sidebarShellClassNames({ isMobile, collapsed }) {
  return [
    'app-shell',
    isMobile ? 'is-mobile' : '',
    collapsed ? 'is-sidebar-collapsed' : '',
    isMobile && !collapsed ? 'is-drawer-open' : '',
  ].filter(Boolean).join(' ');
}

export function sidebarAsideClassNames({ isMobile, collapsed }) {
  return [
    'sidebar',
    collapsed && !isMobile ? 'is-collapsed' : '',
    isMobile ? 'is-mobile' : '',
    isMobile && !collapsed ? 'is-drawer-open' : '',
  ].filter(Boolean).join(' ');
}
